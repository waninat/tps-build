"""Servidor local da interface do TPS (FastAPI). Abre no navegador em http://127.0.0.1:8770.

    python -m tps.app.servidor [--porta 8770] [--rede]

Por padrão só aceita conexões do próprio computador. Toda a física roda aqui; o navegador só desenha.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
import threading
import traceback
from pathlib import Path

from fastapi import Body, Depends, FastAPI, File, Header, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from tps import paths
from tps.app.banco import PAPEIS, PODE_APROVAR, PODE_EXPORTAR, Banco, ErroAcesso
from tps.app.sessao import ErroUsuario, Sessao, maquinas_disponiveis, mover_para_lixeira
from tps.version import __version__

ESTATICOS = Path(__file__).parent / "estatico"
class _JSONSeguro(JSONResponse):
    """Resposta JSON sem inf/NaN (o navegador não lê "Infinity"): valores não finitos viram null."""

    def render(self, content) -> bytes:
        import json
        import math
        try:
            return json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except ValueError:
            def limpar(x):
                if isinstance(x, float):
                    return x if math.isfinite(x) else None
                if isinstance(x, dict):
                    return {k: limpar(v) for k, v in x.items()}
                if isinstance(x, (list, tuple)):
                    return [limpar(v) for v in x]
                return x
            return json.dumps(limpar(content), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


app = FastAPI(title="TPS", version=__version__, default_response_class=_JSONSeguro)
SESSOES: dict[str, Sessao] = {}
class _Travas:
    """Uma trava por sessão: o cálculo de um paciente não bloqueia o trabalho em outro (outra janela). Operações sem
    sessão (abrir um caso) não esperam ninguém. As linhas de cálculo do numba (OpenMP) aceitam cálculos simultâneos."""

    def __init__(self):
        self._m = threading.Lock()
        self._por: dict[str, threading.RLock] = {}

    def __call__(self, sid: str | None):
        if sid is None:
            return threading.RLock()
        with self._m:
            return self._por.setdefault(sid, threading.RLock())

    def esquecer(self, sid: str):
        with self._m:
            self._por.pop(sid, None)


TRAVA = _Travas()
MAX_CALCULOS = 3                          # cálculos pesados ao mesmo tempo (uma por janela, até 3 janelas)
_CALCULOS = threading.BoundedSemaphore(MAX_CALCULOS)


class _vaga_de_calculo:
    """Até MAX_CALCULOS cálculos pesados ao mesmo tempo; além disso, avisa em vez de enfileirar."""

    def __enter__(self):
        if not _CALCULOS.acquire(blocking=False):
            raise ErroUsuario(f"Já há {MAX_CALCULOS} cálculos em andamento. Espere um terminar (cada cálculo usa "
                              "todos os núcleos; vários ao mesmo tempo ficam mais lentos).")

    def __exit__(self, *a):
        _CALCULOS.release()
_BANCO: Banco | None = None


def banco() -> Banco:
    global _BANCO
    if _BANCO is None:                      # um banco por processo, na pasta de dados do TPS
        _BANCO = Banco(paths.home() / "tps.db")
    return _BANCO


def usuario(x_token: str | None = Header(default=None), t: str | None = Query(default=None)) -> dict:
    return banco().usuario_do_token(x_token or t)


def auditar(u: dict, acao: str, s: Sessao | None = None, **det):
    caso = f"{s.paciente.get('id', '')}/{s.id}" if s else None
    if s is not None:                                  # de que imagem e de que plano é o registro (para o histórico)
        try:
            if getattr(s, "pasta_ct", None):
                det.setdefault("_pasta", str(s.pasta_ct))
            if getattr(s, "plano", None) is not None:
                det.setdefault("_plano", s.plano.rotulo)
        except Exception:  # noqa: BLE001
            pass
    banco().auditar(u["login"], acao, caso, det)


@app.exception_handler(ErroUsuario)
async def _erro_usuario(_: Request, e: ErroUsuario):
    return JSONResponse({"erro": str(e)}, status_code=400)


@app.exception_handler(PermissionError)
async def _bloqueado(_: Request, e: PermissionError):
    return JSONResponse({"erro": str(e), "login": isinstance(e, ErroAcesso) and str(e) == "Faça login"},
                        status_code=401 if isinstance(e, ErroAcesso) else 400)


@app.exception_handler(Exception)
async def _erro(req: Request, e: Exception):
    traceback.print_exc()
    txt = "".join(traceback.format_exception(type(e), e, e.__traceback__))
    try:                                         # registro para o suporte (a janela preta pode ser fechada)
        import datetime as _dt
        with open(paths.home() / "erros.log", "a", encoding="utf-8") as f:
            f.write(f"\n===== {_dt.datetime.now():%Y-%m-%d %H:%M:%S}  TPS {__version__}  {req.method} {req.url.path}\n{txt}")
    except Exception:  # noqa: BLE001
        pass
    tb = traceback.extract_tb(e.__traceback__)
    onde = next((f"{Path(q.filename).name}:{q.lineno}" for q in reversed(tb) if "tps" in q.filename), "")
    return JSONResponse({"erro": f"Erro interno: {type(e).__name__}: {e}" + (f" [{onde}]" if onde else "")
                         + " — detalhes em erros.log na pasta de dados do TPS"}, status_code=500)


def _s(sid: str) -> Sessao:
    s = SESSOES.get(sid)
    if s is None:
        raise ErroUsuario("Sessão expirada: abra o caso de novo")
    return s


def _versao_estaticos() -> str:
    """Muda a cada versão e a cada mudança nos arquivos: a janela (WebView2, que guarda cache entre aberturas) nunca
    mistura o HTML novo com o CSS/JS antigos."""
    import hashlib
    h = hashlib.sha1(__version__.encode())
    for n in ("app.js", "estilo.css"):
        f = ESTATICOS / n
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:12]


@app.get("/", response_class=HTMLResponse)
def inicio():
    v = _versao_estaticos()
    html = (ESTATICOS / "index.html").read_text(encoding="utf-8")
    html = html.replace('/estatico/estilo.css"', f'/estatico/estilo.css?v={v}"').replace(
        '/estatico/app.js"', f'/estatico/app.js?v={v}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def _sem_cache_estatico(request, call_next):
    r = await call_next(request)
    if request.url.path.startswith("/estatico/"):
        r.headers["Cache-Control"] = "no-cache"          # revalida sempre (ETag); evita CSS/JS de versão antiga
    return r


app.mount("/estatico", StaticFiles(directory=ESTATICOS), name="estatico")


@app.get("/api/info")
def info():
    return {"versao": __version__, "maquinas": maquinas_disponiveis(), "home": str(paths.home()),
            "configurar": not banco().tem_usuarios(), "papeis": PAPEIS, "ia": _estado_ia()}


def _estado_ia():
    try:
        from tps.ia.segmentacao import estado
        return estado()
    except Exception as e:  # noqa: BLE001
        return {"disponivel": False, "motivo": str(e), "orgaos": []}


@app.get("/api/perfis")
def perfis_planejamento(u: dict = Depends(usuario)):
    from tps.planejamento import perfil_sistema
    return perfil_sistema.perfis()


@app.get("/api/objetivos_sitio")
def objetivos_sitio(u: dict = Depends(usuario)):
    from tps.planejamento import assistente
    return assistente.lista()


@app.get("/api/claude")
def claude_estado(u: dict = Depends(usuario)):
    from tps.planejamento import assistente_claude as C
    return C.estado()


@app.post("/api/claude")
def claude_configurar(d: dict = Body(...), u: dict = Depends(usuario)):
    """Chave da API da Anthropic e modelo do assistente (físico/administrador; fica na pasta de dados)."""
    from tps.planejamento import assistente_claude as C
    banco().assinar(u, d.get("senha", ""), {"admin", "fisico"}, "configurar o assistente de IA")
    try:
        if d.get("apagar_chave"):
            r = C.apagar_chave()
        else:
            r = C.salvar_config(d.get("chave"), d.get("modelo"), d.get("ativo"), d.get("revisao_imagens"))
    except ValueError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "claude_configurado", None, modelo=r["modelo"], ativo=r["ativo"], revisao_imagens=r["revisao_imagens"], chave_apagada=bool(d.get("apagar_chave")))
    return r


@app.post("/api/claude/testar")
def claude_testar(u: dict = Depends(usuario)):
    from tps.planejamento import assistente_claude as C
    try:
        return C.testar()
    except Exception as e:  # noqa: BLE001
        raise ErroUsuario(f"Falhou: {C.mensagem_erro(e)}") from e


@app.get("/api/ia/instalacao")
def ia_instalacao(u: dict = Depends(usuario)):
    from tps.ia import instalador
    return instalador.estado()


@app.post("/api/ia/instalar")
def ia_instalar(d: dict = Body(...), u: dict = Depends(usuario)):
    """Instala o TotalSegmentator em <dados>/ia/venv (em segundo plano; ~2 GB, precisa de internet)."""
    from tps.ia import instalador
    banco().assinar(u, d.get("senha", ""), {"admin", "fisico"}, "instalar o contorno por IA")
    try:
        r = instalador.instalar(bool(d.get("gpu")))
    except RuntimeError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "ia_instalacao_iniciada", None, gpu=bool(d.get("gpu")))
    return r


@app.post("/api/ia/dispositivo")
def ia_dispositivo(d: dict = Body(...), u: dict = Depends(usuario)):
    """Onde a segmentação automática roda: auto | gpu | cpu (o cálculo de dose é sempre na CPU, multinúcleo)."""
    from tps.ia import segmentacao
    try:
        v = segmentacao.definir_dispositivo(str(d.get("dispositivo", "auto")))
    except ValueError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "ia_dispositivo", None, dispositivo=v)
    return {"dispositivo": v}


@app.post("/api/ia/apontar")
def ia_apontar(d: dict = Body(...), u: dict = Depends(usuario)):
    from tps.ia import instalador
    banco().assinar(u, d.get("senha", ""), {"admin", "fisico"}, "configurar o contorno por IA")
    try:
        r = instalador.apontar(str(d.get("executavel", "")))
    except RuntimeError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "ia_executavel", None, executavel=str(d.get("executavel", "")))
    return r


# ---------------------------------------------------------------- acesso pela rede
SERVINDO = {"host": "127.0.0.1", "porta": 8770}     # como o servidor desta execução está ouvindo


def config_rede() -> dict:
    """{"ativo", "porta"}: se o TPS aceita outros computadores da rede (vale a partir da próxima vez que abrir)."""
    import yaml
    c = {"ativo": False, "porta": 8770}
    try:
        d = yaml.safe_load((paths.home() / "rede.yaml").read_text(encoding="utf-8")) or {}
        c["ativo"] = bool(d.get("ativo", False))
        c["porta"] = int(d.get("porta", 8770))
    except Exception:  # noqa: BLE001
        pass
    return c


def host_do_servidor(pela_linha_de_comando: bool = False) -> str:
    return "0.0.0.0" if pela_linha_de_comando or config_rede()["ativo"] else "127.0.0.1"


def enderecos_da_rede() -> list[str]:
    """Endereços IPv4 deste computador na rede local (sem o 127.0.0.1)."""
    import socket
    ips = []
    try:
        ips += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    try:                                            # o endereço da interface que sai para a rede
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
            so.connect(("10.255.255.255", 1))
            ips.append(so.getsockname()[0])
    except OSError:
        pass
    return sorted({i for i in ips if i and not i.startswith("127.")})


def _so_deste_computador(req: Request, o_que: str):
    cli = req.client.host if req.client else ""
    if cli not in ("127.0.0.1", "::1", "localhost", "testclient", ""):
        raise ErroAcesso(f"{o_que}: só no próprio computador do TPS (este acesso vem de {cli})")


_PS_FIREWALL = r"""
$ErrorActionPreference='SilentlyContinue'
$perfis = @(Get-NetConnectionProfile | ForEach-Object { @{nome=$_.Name; categoria="$($_.NetworkCategory)"; interface=$_.InterfaceAlias} })
$regras = @(Get-NetFirewallRule -Direction Inbound | Where-Object { $_.DisplayName -like 'TPS*' } | ForEach-Object {
  $f = $_ | Get-NetFirewallApplicationFilter; $p = $_ | Get-NetFirewallPortFilter
  @{nome=$_.DisplayName; ligada="$($_.Enabled)"; acao="$($_.Action)"; perfis="$($_.Profile)"; programa=$f.Program; porta="$($p.LocalPort)"} })
$fw = @(Get-NetFirewallProfile | ForEach-Object { @{perfil="$($_.Name)"; ligado="$($_.Enabled)"} })
@{perfis=$perfis; regras=$regras; firewall=$fw} | ConvertTo-Json -Depth 4 -Compress
"""


def _powershell(script: str, espera: float = 20.0) -> str:
    import subprocess
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                       capture_output=True, text=True, timeout=espera, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout or ""


def avaliar_firewall(d: dict, programa: str, porta: int) -> dict:
    """Do que o Windows informou (perfis de rede, regras 'TPS*', firewall ligado por perfil), diz se a entrada
    pela rede está liberada para este programa nesta porta e, se não, por quê. Função pura (testável sem Windows)."""
    def lista(x):
        return x if isinstance(x, list) else ([x] if x else [])
    categorias = sorted({str(p.get("categoria", "")) for p in lista(d.get("perfis")) if p.get("categoria")})
    nomes = {"Public": "Pública", "Private": "Privada", "DomainAuthenticated": "de domínio"}
    fw_ligado = {str(f.get("perfil", "")): str(f.get("ligado", "")).lower() in ("true", "1") for f in lista(d.get("firewall"))}
    perfil_fw = {"Public": "Public", "Private": "Private", "DomainAuthenticated": "Domain"}
    prog = (programa or "").replace("/", "\\").lower()
    serve, bloqueia = [], []
    for r in lista(d.get("regras")):
        if str(r.get("ligada", "")).lower() not in ("true", "1"):
            continue
        rp = str(r.get("programa") or "").lower()
        do_programa = rp in ("", "any") or rp == prog
        rporta = str(r.get("porta") or "").lower()
        da_porta = rporta in ("", "any") or str(porta) in [x.strip() for x in rporta.split(",")]
        if not (do_programa and da_porta):
            continue
        (bloqueia if str(r.get("acao", "")).lower() == "block" else serve).append(r)
    faltam = []
    for c in categorias:
        if not fw_ligado.get(perfil_fw.get(c, c), True):
            continue                                        # firewall desligado nesse perfil: passa
        chave = perfil_fw.get(c, c).lower()
        if not any(str(r.get("perfis", "")).lower() in ("any", "") or chave in str(r.get("perfis", "")).lower() for r in serve):
            faltam.append(nomes.get(c, c))
    problemas = []
    if bloqueia:
        problemas.append("há uma regra do firewall BLOQUEANDO o TPS (" + ", ".join(str(r.get("nome")) for r in bloqueia) + ")")
    if faltam:
        problemas.append("a rede deste computador está classificada como " + " e ".join(faltam)
                         + " no Windows e não há regra do firewall liberando o TPS nesse tipo de rede")
    return {"redes": [nomes.get(c, c) for c in categorias], "regras": len(serve), "liberado": not problemas,
            "problemas": problemas}


def diagnostico_do_firewall() -> dict | None:
    """Estado do firewall do Windows para o TPS (None fora do Windows ou se não deu para consultar)."""
    import json
    import sys
    if os.name != "nt":
        return None
    try:
        d = json.loads(_powershell(_PS_FIREWALL) or "{}")
        return avaliar_firewall(d, sys.executable, SERVINDO["porta"])
    except Exception:  # noqa: BLE001
        return None


@app.get("/api/rede")
def rede_ver(u: dict = Depends(usuario)):
    import socket
    c = config_rede()
    aberto = SERVINDO["host"] == "0.0.0.0"
    return {"configurado": c["ativo"], "porta_configurada": c["porta"], "servindo_na_rede": aberto,
            "porta": SERVINDO["porta"], "computador": socket.gethostname(),
            "enderecos": [f"http://{ip}:{SERVINDO['porta']}" for ip in enderecos_da_rede()],
            "reiniciar": c["ativo"] != aberto,
            "porta_trocada": aberto and c["ativo"] and SERVINDO["porta"] != c["porta"]}


@app.get("/api/rede/firewall")
def rede_firewall(u: dict = Depends(usuario)):
    """Consulta separada (o PowerShell leva 1–3 s): a janela abre na hora e este pedaço chega depois."""
    return {"firewall": diagnostico_do_firewall(), "windows": os.name == "nt"}


@app.post("/api/rede/firewall")
def rede_liberar_firewall(req: Request, u: dict = Depends(usuario)):
    """Cria a regra do firewall para este programa em todos os tipos de rede. O Windows pede a confirmação de
    administrador (UAC) na tela deste computador."""
    import sys
    _so_deste_computador(req, "Liberar o TPS no firewall")
    if os.name != "nt":
        raise ErroUsuario("Só no Windows")
    exe = sys.executable.replace("'", "''")
    args = (f'advfirewall firewall add rule name="TPS (acesso pela rede)" dir=in action=allow program="{exe}" '
            f'enable=yes profile=any').replace("'", "''")
    _powershell(f"Start-Process -FilePath netsh.exe -ArgumentList '{args}' -Verb RunAs -WindowStyle Hidden -Wait", espera=120.0)
    banco().auditar(u["login"], "acesso_rede_firewall", None, {"programa": sys.executable})
    return rede_firewall(u)


@app.post("/api/rede")
def rede_mudar(req: Request, d: dict = Body(...), u: dict = Depends(usuario)):
    """Liga ou desliga o acesso pela rede (pede a senha de um físico/administrador; só no computador do TPS)."""
    import yaml
    _so_deste_computador(req, "Mudar o acesso pela rede")
    banco().assinar(u, d.get("senha", ""), {"admin", "fisico"}, "mudar o acesso pela rede")
    porta = int(d.get("porta") or 8770)
    if not 1024 <= porta <= 65535:
        raise ErroUsuario("Porta entre 1024 e 65535")
    (paths.home() / "rede.yaml").write_text(yaml.safe_dump({"ativo": bool(d.get("ativo")), "porta": porta}),
                                            encoding="utf-8")
    banco().auditar(u["login"], "acesso_rede", None, {"ativo": bool(d.get("ativo")), "porta": porta})
    return rede_ver(u)


@app.post("/api/configurar")
def configurar(req: Request, d: dict = Body(...)):
    """Primeiro uso: cria o primeiro usuário (físico, com direito de gerenciar usuários)."""
    _so_deste_computador(req, "A configuração inicial")
    if banco().tem_usuarios():
        raise ErroAcesso("O TPS já tem usuários")
    banco().criar_usuario(d["login"], d["nome"], "fisico", d["senha"])
    token, u = banco().entrar(d["login"], d["senha"])
    return {"token": token, "usuario": u}


@app.post("/api/login")
def login(d: dict = Body(...)):
    token, u = banco().entrar(d.get("login", ""), d.get("senha", ""))
    return {"token": token, "usuario": u}


@app.post("/api/logout")
def logout(x_token: str | None = Header(default=None)):
    banco().sair(x_token or "")
    return {}


@app.get("/api/eu")
def eu(u: dict = Depends(usuario)):
    return u


@app.get("/api/usuarios")
def usuarios(u: dict = Depends(usuario)):
    return banco().usuarios()


@app.post("/api/usuarios")
def criar_usuario(d: dict = Body(...), u: dict = Depends(usuario)):
    banco().assinar(u, d.get("senha_admin", ""), {"admin", "fisico"}, "gerenciar usuários")
    banco().criar_usuario(d["login"], d["nome"], d["papel"], d["senha"], por=u["login"])
    return banco().usuarios()


@app.post("/api/senha")
def trocar_senha(d: dict = Body(...), u: dict = Depends(usuario)):
    banco().trocar_senha(u["login"], d["atual"], d["nova"])
    return {}


@app.get("/api/auditoria")
def auditoria(caso: str | None = None, u: dict = Depends(usuario)):
    return {"registros": banco().auditoria(300, caso), "verificacao": banco().verificar_auditoria()}


@app.get("/api/planos")
def planos(u: dict = Depends(usuario)):
    return banco().planos()


def _registrar_tc(pasta, confirmado: bool, mover: bool = False):
    """Paciente da pasta já está no sistema? Sem confirmação devolve o aviso (para a tela perguntar); com ela, ou
    se é novo, a TC vira um caso (aparece na lista de pacientes) e devolve a pasta do caso."""
    from tps.app import automacao
    if automacao.caso_da_pasta(pasta):
        return None, Path(pasta)
    try:
        info = automacao.identificar_pasta(pasta)
    except OSError as e:
        raise ErroUsuario(f"Pasta não encontrada: {pasta}") from e
    if (info["mesma_serie"] or info["casos"]) and not confirmado:
        return {"ja_existe": True, **info, "pasta": str(pasta)}, None
    try:
        cid = automacao.adotar_pasta(pasta, mover=mover)
    except ValueError:
        return None, Path(pasta)                          # sem TC legível: o carregamento explica o erro
    return None, Path(automacao.caso(cid)["pasta"])


@app.post("/api/caso/ct")
def caso_ct(d: dict = Body(...), u: dict = Depends(usuario)):
    pasta = d["pasta"]
    if d.get("registrar"):
        aviso, pasta = _registrar_tc(d["pasta"], bool(d.get("confirmado")), mover=bool(d.get("mover")))
        if aviso:
            return aviso
    s = Sessao()
    with TRAVA(None):
        s.carregar_ct(pasta, d.get("curva", "siemens_spirit_oncomed"), float(d.get("voxel_mm", 3.0)),
                      sem_rtstruct=not d.get("exigir_rtstruct"))
    SESSOES[s.id] = s
    auditar(u, "caso_aberto", s, pasta=str(pasta))
    return s.resumo()


@app.get("/api/pacientes")
def pacientes_lista(u: dict = Depends(usuario)):
    """Todos os pacientes do sistema, com as TCs e os planos de cada um."""
    from tps.app import automacao
    return automacao.pacientes(banco().planos())


def _apagar_casos(cids: list[str], u: dict, pid: str | None = None) -> dict:
    """Apaga TCs (casos) e os planos salvos que dependem delas; tudo vai para a lixeira da pasta de dados."""
    from tps.app import automacao
    pastas = {cid: str((automacao._pasta_casos() / cid).resolve()) for cid in cids}
    abertas = [s.nome or s.id for s in SESSOES.values()
               if getattr(s, "pasta_ct", None) and str(Path(s.pasta_ct).resolve()) in pastas.values()]
    if abertas:
        raise ErroUsuario(f"Feche o paciente antes de apagar ({', '.join(sorted(set(abertas)))} está aberto em alguma janela)")
    dependentes = []
    for r in banco().planos():
        arq = Path(str(r.get("arquivo") or ""))
        do_paciente = pid is not None and str(r.get("paciente_id") or "") == pid
        na_tc = False
        try:
            if arq.exists():
                pc = json.loads(arq.read_text(encoding="utf-8")).get("pasta_ct")
                na_tc = bool(pc) and str(Path(pc).resolve()) in pastas.values()
        except Exception:  # noqa: BLE001
            na_tc = False
        if na_tc or do_paciente:
            dependentes.append(r)
    aprovados = [r["rotulo"] for r in dependentes if r.get("estado") != "RASCUNHO"]
    if aprovados:
        raise ErroUsuario("Há plano aprovado que depende disso (" + ", ".join(aprovados) + "): abra, desaprove (fica na "
                          "auditoria) e tente de novo")
    feitos = []
    for cid in cids:
        try:
            feitos.append(automacao.apagar_caso(cid))
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
    for r in dependentes:
        mover_para_lixeira(Path(r["arquivo"]))
        banco().apagar_plano(r["chave"])
    return {"ok": True, "casos": [f["caso"] for f in feitos], "planos": [r["rotulo"] for r in dependentes]}


@app.post("/api/casos/{cid}/apagar")
def caso_apagar(cid: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    """Apaga uma TC do sistema (com as estruturas e os planos dela). Pede a senha; vai para a lixeira."""
    banco().assinar(u, d.get("senha", ""), set(PAPEIS) - {"medico"}, "apagar TCs")
    r = _apagar_casos([cid], u)
    auditar(u, "tc_apagada", None, caso=cid, planos=r["planos"])
    return r


@app.post("/api/pacientes/apagar")
def paciente_apagar(d: dict = Body(default={}), u: dict = Depends(usuario)):
    """Apaga o paciente: todas as TCs e todos os planos salvos dele. Pede a senha; vai para a lixeira."""
    from tps.app import automacao
    banco().assinar(u, d.get("senha", ""), set(PAPEIS) - {"medico"}, "apagar pacientes")
    pid, nome = str(d.get("id") or ""), str(d.get("nome") or "")
    if not pid and not nome:
        raise ErroUsuario("Diga qual paciente")
    r = _apagar_casos(automacao.casos_do_paciente(pid, nome), u, pid or None)
    if not r["casos"] and not r["planos"]:
        raise ErroUsuario("Nada encontrado para esse paciente")
    auditar(u, "paciente_apagado", None, paciente=pid or nome, casos=r["casos"], planos=r["planos"])
    return r


@app.get("/api/tarefas")
def tarefas_lista(u: dict = Depends(usuario)):
    """O que roda em segundo plano (contorno e plano automáticos) e o que está na fila."""
    from tps.app import automacao
    return automacao.tarefas()


@app.post("/api/tarefas/cancelar")
def tarefas_cancelar(d: dict = Body(default={}), u: dict = Depends(usuario)):
    from tps.app import automacao
    r = automacao.cancelar(d.get("caso"), d.get("tipo"), bool(d.get("atual")))
    auditar(u, "tarefa_cancelada", None, caso=d.get("caso"), tipo=d.get("tipo"), atual=bool(d.get("atual")))
    return r


@app.post("/api/caso/upload")
async def caso_upload(arquivos: list[UploadFile] = File(...), registrar: int = 0, voxel_mm: float = 3.0,
                      u: dict = Depends(usuario)):
    pasta = Path(tempfile.mkdtemp(prefix="tps_caso_", dir=paths.home()))
    for f in arquivos:
        destino = pasta / Path(f.filename or "x").name
        with open(destino, "wb") as out:
            shutil.copyfileobj(f.file, out)
    if registrar:
        aviso, nova = _registrar_tc(pasta, False, mover=True)
        if aviso:
            return {**aviso, "enviada": True}         # a tela pergunta e confirma por /api/caso/ct (mover)
        pasta = nova
    s = Sessao()
    with TRAVA(None):
        s.carregar_ct(pasta, voxel_mm=float(voxel_mm or 3.0))
    SESSOES[s.id] = s
    auditar(u, "caso_enviado", s, arquivos=len(arquivos))
    return s.resumo()


@app.post("/api/caso/fantoma")
def caso_fantoma(d: dict = Body(...), u: dict = Depends(usuario)):
    s = Sessao()
    s.criar_fantoma(d.get("tipo", "caixa"), float(d.get("largura", 300)), float(d.get("espessura", 200)),
                    float(d.get("comprimento", 300)), d.get("contorno"), float(d.get("voxel_mm", 3.0)),
                    d.get("paciente_id", ""), d.get("paciente_nome", ""))
    SESSOES[s.id] = s
    auditar(u, "fantoma_criado", s, tipo=d.get("tipo"))
    return s.resumo()


# ------------------------------------------------------------------------------------------ automação (SRS-AUT)
@app.on_event("startup")
def _iniciar_automacao():
    try:
        from tps.app import automacao
        automacao.iniciar()
    except Exception as e:  # noqa: BLE001
        print(f"Automação não iniciou: {e}", flush=True)


@app.get("/api/automacao")
def automacao_estado(u: dict = Depends(usuario)):
    from tps.app import automacao
    return automacao.estado()


@app.post("/api/automacao")
def automacao_config(d: dict = Body(...), u: dict = Depends(usuario)):
    from tps.app import automacao
    banco().assinar(u, d.pop("senha", ""), {"admin", "fisico"}, "configurar a automação")
    try:
        r = automacao.salvar_config(d)
    except ValueError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "automacao_configurada", None, ativo=r["config"]["ativo"], plano=r["config"]["plano"]["ativo"])
    return r


@app.get("/api/casos")
def casos_lista(u: dict = Depends(usuario)):
    from tps.app import automacao
    return automacao.casos()


@app.get("/api/casos/{cid}")
def caso_detalhe(cid: str, u: dict = Depends(usuario)):
    from tps.app import automacao
    try:
        return automacao.caso(cid)
    except ValueError as e:
        raise ErroUsuario(str(e)) from e


@app.post("/api/casos/{cid}/abrir")
def caso_abrir_recebido(cid: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    """Abre o caso recebido: o plano automático indicado (ou só a TC com as estruturas mais recentes)."""
    from tps.app import automacao
    try:
        c = automacao.caso(cid)
    except ValueError as e:
        raise ErroUsuario(str(e)) from e
    s = Sessao()
    arq = next((p.get("arquivo") for p in c.get("planos") or [] if p.get("rotulo") == d.get("plano") and p.get("arquivo")),
               None)
    with TRAVA(None):
        if arq:
            s.abrir(arq)
        else:
            s.carregar_ct(c["pasta"], voxel_mm=float(d.get("voxel_mm") or 3.0), sem_rtstruct=True)
    SESSOES[s.id] = s
    automacao.marcar_importado(cid, u.get("login", "?"))       # sai de "recebidos" e passa a "em andamento"
    auditar(u, "caso_recebido_aberto", s, caso=cid, plano=d.get("plano"))
    return s.resumo()


@app.post("/api/casos/{cid}/{etapa}")
def caso_etapa(cid: str, etapa: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    from tps.app import automacao
    opc = {}
    if etapa == "planejar" and d.get("tecnicas"):
        opc = {"tecnicas": [str(t).upper() for t in d["tecnicas"] if str(t).upper() in ("3D", "VMAT", "IMRT")],
               "forcar": bool(d.get("forcar"))}
    try:
        automacao.enfileirar(etapa, cid, opc or None)
    except ValueError as e:
        raise ErroUsuario(str(e)) from e
    auditar(u, "caso_etapa", None, caso=cid, etapa=etapa)
    return automacao.estado()


@app.post("/api/{sid}/estruturas/desaprovar")
def estruturas_desaprovar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Desaprova as estruturas (com senha; fica registrado quem e o motivo) para poder alterá-las."""
    from tps.app import automacao
    s = _s(sid)
    a = banco().assinar(u, d.get("senha", ""), PODE_APROVAR, "desaprovar estruturas")
    with TRAVA(sid):
        try:
            r = automacao.desaprovar_estruturas(s, a["login"], PAPEIS[a["papel"]], str(d.get("motivo", ""))[:300])
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
    auditar(u, "estruturas_desaprovadas", s, motivo=d.get("motivo", ""))
    return {**r, "resumo": s.resumo()}


@app.post("/api/{sid}/estruturas/aprovar")
def estruturas_aprovar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Aprovação das estruturas (médico/físico, com senha): grava o RTSTRUCT aprovado no caso e dispara o plano
    automático, se ligado."""
    from tps.app import automacao
    s = _s(sid)
    a = banco().assinar(u, d.get("senha", ""), PODE_APROVAR, "aprovar estruturas")
    with TRAVA(sid):
        try:
            r = automacao.aprovar_estruturas(s, a["login"], PAPEIS[a["papel"]])
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        s._registrar(f"Estruturas aprovadas por {a['login']}" + (" — plano automático na fila" if r["plano_na_fila"] else ""))
    auditar(u, "estruturas_aprovadas", s, caso=r["caso"], ptvs=[p["nome"] for p in r["ptvs"]])
    return {**r, "resumo": s.resumo()}


@app.post("/api/caso/abrir")
def caso_abrir(d: dict = Body(...), u: dict = Depends(usuario)):
    s = Sessao()
    with TRAVA(None):
        s.abrir(d["arquivo"])
    SESSOES[s.id] = s
    auditar(u, "plano_aberto", s, arquivo=d["arquivo"])
    return s.resumo()


@app.get("/api/modelos_plano")
def modelos_plano(u: dict = Depends(usuario)):
    from tps.planejamento import modelos_plano as MP
    return MP.lista()


@app.get("/api/{sid}")
def resumo(sid: str, u: dict = Depends(usuario)):
    return _s(sid).resumo()


@app.delete("/api/{sid}")
def fechar_sessao(sid: str, u: dict = Depends(usuario)):
    """Fecha o paciente: a sessão sai da memória (o que foi salvo continua salvo)."""
    s = SESSOES.pop(sid, None)
    TRAVA.esquecer(sid)
    if s is not None:
        auditar(u, "caso_fechado", s)
    return {"fechado": s is not None}


@app.post("/api/{sid}/plano_automatico")
def plano_automatico(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Plano automático de uma técnica (3D ou VMAT) na sessão aberta, sem o gatilho da aprovação das estruturas."""
    from tps.app import automacao
    s = _s(sid)
    with _vaga_de_calculo(), TRAVA(sid):
        try:
            r = automacao.planejar_na_sessao(s, str(d.get("tecnica", "3D")), str(d.get("alvo", "")),
                                             float(d.get("dose_total") or 0), int(d.get("fracoes") or 0),
                                             d.get("sitio") or None, str(d.get("rotulo") or "").strip() or None,
                                             d.get("prioridade") or None)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        finally:
            s.progresso = None
    auditar(u, "plano_automatico_na_sessao", s, tecnica=d.get("tecnica"), alvo=d.get("alvo"), plano=r["rotulo"])
    return {**r, "resumo": s.resumo()}


@app.post("/api/{sid}/maquina")
def maquina(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.definir_maquina(d["id"], d.get("energia", "6MV"))
    return s.resumo()


@app.post("/api/{sid}/plano")
def plano(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.novo_plano(d.get("rotulo", "PLANO1"), float(d["dose_total"]), int(d["fracoes"]), d.get("alvo", ""),
                 d.get("metodo", "media_alvo"), d.get("ponto"), float(d.get("isodose", 100)),
                 (d.get("cobertura_volume_pct", 95), d.get("cobertura_dose_pct", 100)))
    auditar(u, "plano_criado", s, **{k: d.get(k) for k in ("rotulo", "dose_total", "fracoes", "alvo", "metodo")})
    return s.resumo()


@app.delete("/api/modelos_plano/{mid}")
def modelo_plano_apagar(mid: str, u: dict = Depends(usuario)):
    from tps.planejamento import modelos_plano as MP
    try:
        MP.apagar(mid)
    except ValueError as e:
        raise ErroUsuario(str(e))
    auditar(u, "template_apagado", None, modelo=mid)
    return MP.lista()


@app.post("/api/modelos_plano/restaurar")
def modelos_plano_restaurar(u: dict = Depends(usuario)):
    from tps.planejamento import modelos_plano as MP
    n = MP.restaurar_de_fabrica()
    auditar(u, "templates_restaurados", None, n=n)
    return MP.lista()


@app.post("/api/{sid}/modelo_plano/salvar")
def modelo_plano_salvar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        try:
            r = s.modelo_do_plano(str(d.get("nome", "")), str(d.get("sitio", "")), str(d.get("descricao", "")),
                                  d.get("objetivos"), d.get("opcoes"), d.get("margem"))
        except ValueError as e:
            raise ErroUsuario(str(e))
    auditar(u, "template_gravado", s, modelo=r["id"], tecnica=r["tecnica"])
    from tps.planejamento import modelos_plano as MP
    return {"gravado": r, "modelos": MP.lista()}


@app.post("/api/{sid}/modelo_plano")
def aplicar_modelo(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.aplicar_modelo(str(d.get("modelo", "")), str(d.get("rotulo", "PLANO1")), d.get("dose_total"),
                             d.get("fracoes"), d.get("alvo") or None, bool(d.get("calcular", True)))
    auditar(u, "plano_de_modelo", s, modelo=d.get("modelo"), rotulo=d.get("rotulo"))
    return r


@app.get("/api/{sid}/ct/metal")
def ct_metal(sid: str, limiar: float = 2500.0, u: dict = Depends(usuario)):
    """Quanto metal há na TC acima do limiar, e se a redução de artefato já foi aplicada."""
    return _s(sid).metal_na_tc(limiar)


@app.post("/api/{sid}/ct/mar")
def ct_mar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Reduz (ou desfaz) o artefato metálico da TC. Recusa se já há planos salvos nesta TC: a dose deles foi
    calculada na imagem como estava."""
    from tps.app import workflow as WF
    s = _s(sid)
    pasta = WF._res(s.pasta_ct) if getattr(s, "pasta_ct", None) else None
    salvos = [p.get("rotulo") for p in banco().planos() if p.get("arquivo") and WF.pasta_do_plano(p["arquivo"]) == pasta]
    if salvos:
        raise ErroUsuario(f"Há plano(s) salvo(s) nesta TC ({', '.join(str(x) for x in salvos[:5])}): a dose deles "
                                 "foi calculada na imagem como está. Apague-os (ou trabalhe numa cópia do caso) antes de "
                          "mudar a imagem")
    with TRAVA(sid):
        if d.get("desfazer"):
            r = s.desfazer_artefato_metal()
        else:
            r = s.reduzir_artefato_metal(float(d.get("limiar", 2500.0)),
                                         cortes=[int(k) for k in d["cortes"]] if d.get("cortes") is not None else None)
    auditar(u, "artefato_metal_desfeito" if d.get("desfazer") else "artefato_metal_reduzido", s,
            limiar=d.get("limiar"), cortes=(r.get("mar") or {}).get("cortes"))
    return r


@app.post("/api/{sid}/ct/estender")
def ct_estender(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Acrescenta cortes à TC (cabeça, pés ou os dois), repetindo o último corte de cada extremidade."""
    s = _s(sid)
    with TRAVA(sid):
        r = s.estender_ct(int(d.get("cabeca") or 0), int(d.get("pes") or 0))
    auditar(u, "tc_estendida", s, cabeca=int(d.get("cabeca") or 0), pes=int(d.get("pes") or 0))
    return r


@app.post("/api/{sid}/plano/renomear")
def plano_renomear(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        antigo = s.plano.rotulo if s.plano else None
        r = s.renomear_plano(str(d.get("rotulo", "")))
        # o arquivo salvo acompanha o nome novo; o antigo vai para a lixeira (senão ficariam dois planos na lista)
        from tps.app.sessao import mover_para_lixeira
        velho = paths.home() / "planos" / f"{s.paciente.get('id') or 'sem_id'}_{antigo}.json"
        if antigo and s.plano.rotulo != antigo and velho.exists():
            _salvar_e_registrar(s, u)
            if mover_para_lixeira(velho):
                banco().apagar_plano(velho.stem)
            r = s.resumo()
    auditar(u, "plano_renomeado", s, de=antigo, para=d.get("rotulo"))
    return r


@app.post("/api/{sid}/referencia")
def referencia(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Ponto de referência (marcas/BB) do posicionamento: na cruz, automático (marcadores) ou removido."""
    s = _s(sid)
    with TRAVA(sid):
        r = s.definir_referencia(d.get("xyz"), bool(d.get("automatico")))
    auditar(u, "referencia_definida", s, **r)
    return {**r, "resumo": s.resumo()}


@app.post("/api/{sid}/isocentro")
def isocentro(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        s.definir_isocentro(d.get("xyz"), d.get("estrutura") or None, float(d.get("arredondar_mm") or 0))
        return s.resumo()


@app.post("/api/{sid}/campos/todos")
def campos_todos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Mesmo ajuste (margem, blindagens, colimador…) em todos os campos 3D."""
    s = _s(sid)
    with TRAVA(sid):
        r = s.aplicar_a_todos(d.get("spec") or {}, d.get("campos") or None)
    auditar(u, "campos_ajustados", s, campos=r["campos"])
    return {**s.resumo(), "ajuste_todos": r}


@app.post("/api/{sid}/campo")
def campo(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.salvar_campo(d)
    auditar(u, "campo_salvo", s, campo=r["campo"]["nome"], gantry=r["campo"]["gantry"])
    return {**s.resumo(), "campo_salvo": r}


@app.post("/api/{sid}/campo/{nome}/laminas")
def laminas(sid: str, nome: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.editar_laminas(nome, d["mlc_a"], d["mlc_b"], d.get("jaw_x"), d.get("jaw_y"))
    auditar(u, "laminas_editadas", s, campo=nome)
    return s.resumo()


@app.post("/api/{sid}/campo/{nome}/lamina")
def mover_lamina(sid: str, nome: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        if d.get("jaw"):
            s.mover_jaw(nome, str(d["jaw"]), float(d["pos"]))
        elif d.get("laminas") and d.get("ajustar_a"):     # as selecionadas, ajustadas à projeção de uma estrutura
            r = s.ajustar_laminas_selecionadas(nome, list(d["laminas"]), str(d["ajustar_a"]),
                                               float(d.get("margem", 0) or 0), d.get("proteger") or None,
                                               float(d.get("margem_protecao", 0) or 0),
                                               bool(d.get("prioridade_alvo", False)))
            auditar(u, "laminas_ajustadas", s, campo=nome, alvo=d.get("ajustar_a"))
            return {**s.resumo(), "ajuste_laminas": r.get("ajuste_laminas")}
        elif d.get("laminas"):                            # várias lâminas selecionadas, movidas juntas
            s.mover_laminas(nome, list(d["laminas"]))
        else:
            s.mover_lamina(nome, int(d["par"]), str(d["banco"]), float(d["pos"]))
    auditar(u, "laminas_editadas", s, campo=nome)
    return s.resumo()


@app.post("/api/{sid}/campo/{nome}/desenho")
def desenho_laminas(sid: str, nome: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.desenhar_laminas(nome, d.get("pontos") or [], str(d.get("modo", "abrir")), d.get("encontro", "fora"))
    auditar(u, "laminas_desenhadas", s, campo=nome, modo=d.get("modo"))
    return {**s.resumo(), "desenho_avisos": r.get("avisos", [])}


@app.delete("/api/{sid}/campo/{nome}")
def remover(sid: str, nome: str, u: dict = Depends(usuario)):
    s = _s(sid)
    s.remover_campo(nome)
    auditar(u, "campo_removido", s, campo=nome)
    return s.resumo()


@app.post("/api/{sid}/calcular")
def calcular(sid: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    s = _s(sid)
    ev = s.__dict__.setdefault("_cancelar", threading.Event())
    with _vaga_de_calculo(), TRAVA(sid):
        ev.clear()
        try:
            r = s.calcular(d)
        finally:
            ev.clear()
    auditar(u, "dose_calculada", s, opcoes=d, hi=r.get("resultado", {}).get("hi"))
    return r


@app.post("/api/{sid}/imrt/campos")
def imrt_campos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.campos_imrt(int(d.get("n", 7)), float(d.get("inicio", 0)), d.get("alvo") or None,
                          float(d.get("margem_mm", 5)), float(d.get("colimador", 0)))
    auditar(u, "imrt_campos", s, n=d.get("n"), inicio=d.get("inicio"))
    return r


@app.post("/api/{sid}/dca/arcos")
def dca_arcos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Arcos conformacionais dinâmicos (DCA) — arco 3D sem modulação."""
    col = d.get("colimadores", "auto")
    if isinstance(col, str) and col not in ("", "auto"):
        col = [float(x) for x in col.replace(";", ",").split(",") if x.strip()]
    with TRAVA(sid):
        return _s(sid).campos_dca(int(d.get("n", 1)), float(d.get("inicio", 181)), float(d.get("fim", 179)),
                                  str(d.get("sentido", "CW")), d.get("alvo") or None, float(d.get("margem_mm", 5)),
                                  col if isinstance(col, list) else "auto", float(d.get("passo_cp", 5)),
                                  d.get("oars") or None, float(d.get("max_bloqueio_pct", 25)), d.get("mesas") or None)


@app.get("/api/{sid}/cq_calculo")
def cq_calculo(sid: str, u: dict = Depends(usuario)):
    with TRAVA(sid):
        return _s(sid).cq_por_calculo()


@app.post("/api/{sid}/vmat/arcos")
def vmat_arcos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    cols = d.get("colimadores")
    if isinstance(cols, str):
        cols = [float(x) for x in cols.replace(";", ",").split(",") if x.strip()]
    with TRAVA(sid):
        r = s.campos_vmat(int(d.get("n", 1)), float(d.get("inicio", 181)), float(d.get("fim", 179)),
                          d.get("sentido", "CW"), d.get("alvo") or None, float(d.get("margem_mm", 5)), cols)
    auditar(u, "vmat_arcos", s, n=d.get("n"), inicio=d.get("inicio"), fim=d.get("fim"), sentido=d.get("sentido"))
    return r


@app.get("/api/{sid}/imrt/objetivos")
def imrt_objetivos(sid: str, refazer: bool = False, sitio: str = "", u: dict = Depends(usuario)):
    with TRAVA(sid):
        return _s(sid).objetivos_imrt_sugeridos(refazer, sitio or None)


@app.get("/api/{sid}/workflow")
def workflow_arvore(sid: str, u: dict = Depends(usuario)):
    """Árvore do paciente aberto: estudos, imagens, conjunto de estruturas, planos e imagens fundidas."""
    from tps.app import workflow as WF
    return WF.arvore(_s(sid), banco().planos())


@app.get("/api/{sid}/historico")
def historico(sid: str, plano: str = "", pasta: str = "", arquivo: str = "", u: dict = Depends(usuario)):
    """Histórico de uma imagem (pasta) ou de um plano (rótulo) do paciente aberto: quem criou, editou, aprovou e
    quando, pela trilha de auditoria e pelo que está gravado no plano e no caso."""
    from tps.app import workflow as WF
    s = _s(sid)
    nomes = {x["login"]: x["nome"] for x in banco().usuarios()}
    return WF.historico(s, banco().auditoria_do_paciente(str(s.paciente.get("id") or "")), nomes,
                        plano=plano or None, pasta=pasta or None, arquivo=arquivo or None)


@app.get("/api/{sid}/fusao")
def fusao_estado(sid: str, u: dict = Depends(usuario)):
    from tps.app import fusao as FU
    return FU.estado(_s(sid))


@app.post("/api/{sid}/fusao/{acao}")
def fusao_acao(sid: str, acao: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    """TC secundária: carregar, registrar (rígido/deformável), propagar estruturas, remover. SRS-IMG-040."""
    from tps.app import fusao as FU
    s = _s(sid)

    def prog(msg):
        s.progresso = msg
    with TRAVA(sid):
        try:
            if acao == "carregar":
                r = FU.carregar(s, str(d.get("pasta", "")))
                try:
                    from tps.app import workflow as WF
                    WF.lembrar_fusao(s.pasta_ct, str(d.get("pasta", "")))
                except Exception:  # noqa: BLE001  (a ligação na árvore é conveniência; a fusão já está carregada)
                    pass
                return r
            if acao == "registrar":
                try:
                    r = FU.registrar(s, d.get("modo", "deformavel"), bool(d.get("rigido_inicial", True)),
                                     d.get("niveis_mm"), d.get("iteracoes"), float(d.get("sigma_campo_mm", 4.0)), prog)
                finally:
                    s.progresso = None
                auditar(u, "fusao_registro", s, modo=d.get("modo", "deformavel"))
                return r
            if acao == "propagar":
                r = FU.propagar(s, d.get("nomes") or None, str(d.get("sufixo", "_def"))[:8] or "_def",
                                float(d.get("suavizar_mm", 1.5)))
                return {**r, "resumo": s.resumo()}
            if acao == "remover":
                s.secundaria = None
                return FU.estado(s)
        except FU.ErroFusao as e:
            raise ErroUsuario(str(e)) from e
    raise ErroUsuario(f"Ação de fusão desconhecida: {acao}")


@app.get("/api/{sid}/fusao_corte/{vista}/{idx}.png")
def fusao_corte(sid: str, vista: str, idx: int, modo: str = "mistura", alfa: float = 0.5, janela: float = 400,
                nivel: float = 40, u: dict = Depends(usuario)):
    from tps.app import fusao as FU
    if vista not in ("axial", "coronal", "sagital") or modo not in ("mistura", "xadrez", "diferenca", "secundaria"):
        raise ErroUsuario("vista ou modo inválido")
    try:
        png = FU.imagem(_s(sid), vista, idx, modo, alfa, janela, nivel)
    except FU.ErroFusao as e:
        raise ErroUsuario(str(e)) from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/{sid}/copiloto")
def copiloto(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Copiloto com o Claude: conversa sobre o plano e usa as ferramentas do TPS (só no rascunho)."""
    from tps.app import copiloto as CP
    from tps.planejamento import assistente_claude as C
    s = _s(sid)
    texto = str(d.get("texto", "")).strip()[:4000]
    if not texto:
        raise ErroUsuario("Escreva o pedido para o copiloto")
    if not C.estado()["ativo"]:
        raise ErroUsuario("Copiloto de IA não configurado (Ferramentas › Assistente de IA)")

    def prog(msg):
        s.progresso = msg
    with TRAVA(sid):
        try:
            r = CP.conversar(s, texto, prog, novo=bool(d.get("novo")))
        except ErroUsuario:
            raise
        except Exception as e:  # noqa: BLE001
            raise ErroUsuario(f"Copiloto indisponível: {C.mensagem_erro(e)}") from e
        finally:
            s.progresso = None
        resumo = s.resumo()
    auditar(u, "copiloto_claude", s, modelo=r.get("modelo"), tokens=r.get("uso_tokens"), acoes=len(r["acoes"]))
    return {**r, "resumo": resumo}


@app.post("/api/{sid}/copiloto/desfazer")
def copiloto_desfazer(sid: str, u: dict = Depends(usuario)):
    from tps.app import copiloto as CP
    s = _s(sid)
    with TRAVA(sid):
        try:
            CP.desfazer(s)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        s._registrar("Alterações do copiloto desfeitas")
        return s.resumo()


@app.post("/api/{sid}/imrt/assistente")
def imrt_assistente(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Lê a descrição do caso + TC/estruturas e propõe os objetivos pelo protocolo do sítio (com a explicação)."""
    s = _s(sid)
    motor = d.get("motor") or "regras"
    if motor not in ("regras", "claude", "auto"):
        raise ErroUsuario("Motor do assistente inválido")
    with TRAVA(sid):
        r = s.assistente_objetivos(str(d.get("texto", ""))[:2000], d.get("sitio") or None, bool(d.get("aplicar")),
                                   motor, d.get("proposta") if d.get("aplicar") else None)
    if r.get("motor") == "claude":
        auditar(u, "assistente_claude", s, modelo=r.get("modelo"), tokens=r.get("uso_tokens"))
    if d.get("aplicar"):
        auditar(u, "assistente_objetivos", s, sitio=r.get("sitio"), texto=str(d.get("texto", ""))[:300])
    return r




@app.post("/api/{sid}/cancelar")
def cancelar_calculo(sid: str, u: dict = Depends(usuario)):
    """Cancela o cálculo em andamento desta sessão: ele para na próxima etapa (sem a trava do cálculo)."""
    s = _s(sid)
    s.__dict__.setdefault("_cancelar", threading.Event()).set()
    auditar(u, "calculo_cancelado", s)
    return {"cancelando": True}


@app.get("/api/{sid}/progresso")
def progresso(sid: str, u: dict = Depends(usuario)):
    """Etapa de um cálculo longo em andamento (sem a trava do cálculo)."""
    return {"progresso": getattr(_s(sid), "progresso", None)}


@app.post("/api/{sid}/densidade")
def densidade(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.definir_densidade(d["estrutura"], d.get("valor"), d.get("modo") or "forcar")
    auditar(u, "densidade_definida", s, estrutura=d["estrutura"], valor=d.get("valor"))
    return s.resumo()


@app.post("/api/{sid}/bolus")
def bolus(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        nome = s.criar_bolus(float(d.get("espessura_mm", 5)), d.get("campos") or [])
    auditar(u, "bolus_criado", s, nome=nome, espessura_mm=d.get("espessura_mm"), campos=d.get("campos"))
    return s.resumo()


@app.delete("/api/{sid}/bolus/{nome}")
def remover_bolus(sid: str, nome: str, u: dict = Depends(usuario)):
    s = _s(sid)
    s.remover_bolus(nome)
    auditar(u, "bolus_removido", s, nome=nome)
    return s.resumo()


@app.post("/api/{sid}/plano/trocar")
def plano_trocar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        return s.trocar_plano(str(d.get("rotulo", "")))


@app.post("/api/{sid}/plano/copiar")
def plano_copiar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        origem = s.plano.rotulo if s.plano else None
        r = s.copiar_plano(str(d.get("rotulo", "")))
        if d.get("salvar"):                               # “Salvar como”: a cópia já fica gravada com o nome novo
            _salvar_e_registrar(s, u)
    auditar(u, "plano_copiado", s, de=origem, para=d.get("rotulo"), salvo=bool(d.get("salvar")))
    return r


@app.delete("/api/{sid}/plano/{rotulo}")
def plano_remover(sid: str, rotulo: str, u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.remover_plano(rotulo)
    auditar(u, "plano_removido_da_sessao", s, rotulo=rotulo)
    return r


@app.post("/api/{sid}/plano/apagar")
def plano_apagar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Apaga um plano (rascunho): sai da sessão, o arquivo vai para a lixeira e sai do índice. Pede a senha."""
    s = _s(sid)
    banco().assinar(u, d.get("senha", ""), set(PAPEIS) - {"medico"}, "apagar planos")
    rotulo = str(d.get("rotulo", ""))
    with TRAVA(sid):
        r, chaves = s.apagar_plano(rotulo)
    for c in chaves:
        banco().apagar_plano(c)
    auditar(u, "plano_apagado", s, rotulo=rotulo, arquivos=chaves)
    return r


@app.post("/api/planos/apagar")
def planos_apagar_salvo(d: dict = Body(...), u: dict = Depends(usuario)):
    """Apaga um plano salvo que não está aberto (lista de planos): arquivo para a lixeira, sai do índice."""
    banco().assinar(u, d.get("senha", ""), set(PAPEIS) - {"medico"}, "apagar planos")
    chave = str(d.get("chave", ""))
    reg = next((r for r in banco().planos() if r["chave"] == chave), None)
    if reg is None:
        raise ErroUsuario("Plano não encontrado no índice")
    if reg["estado"] != "RASCUNHO":
        raise ErroUsuario("Plano aprovado não é apagado: abra, desaprove (fica na auditoria) e apague")
    mover_para_lixeira(Path(reg["arquivo"]))
    banco().apagar_plano(chave)
    auditar(u, "plano_apagado", None, chave=chave, rotulo=reg["rotulo"], paciente=reg["paciente_id"])
    return {"ok": True}


@app.post("/api/{sid}/setup")
def setup(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.adicionar_setup(d.get("nome", ""), float(d.get("gantry", 0)), float(d.get("x_cm", 20)), float(d.get("y_cm", 20)),
                      float(d.get("colimador", 0)), float(d.get("mesa", 0)))
    auditar(u, "campo_setup", s, **{k: d.get(k) for k in ("nome", "gantry", "x_cm", "y_cm")})
    return s.resumo()


@app.delete("/api/{sid}/setup/{nome}")
def remover_setup(sid: str, nome: str, u: dict = Depends(usuario)):
    s = _s(sid)
    s.remover_setup(nome)
    auditar(u, "campo_setup_removido", s, nome=nome)
    return s.resumo()


@app.post("/api/{sid}/importar_plano")
def importar_plano(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.importar_plano(str(d.get("arquivo", "")))
    auditar(u, "plano_importado", s, arquivo=d.get("arquivo"))
    return r


@app.post("/api/{sid}/contorno/{acao}")
def contorno(sid: str, acao: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        if acao == "nova":
            r = s.nova_estrutura(d.get("nome", ""), d.get("tipo", "ORGAN"), d.get("cor"))
        elif acao == "editar":
            r = s.editar_contorno(d.get("nome", ""), int(d.get("idx", -1)), d.get("ferramenta", ""), d.get("pontos"),
                                  float(d.get("raio_mm", 5.0)), bool(d.get("apagar", False)), d.get("origem"),
                                  evitar=list(d.get("evitar") or []),
                                  borda_hu=float(d["borda_hu"]) if d.get("borda_hu") else None,
                                  preencher=bool(d.get("preencher", False)))
        elif acao == "interpolar":
            r = s.interpolar_contorno(d.get("nome", ""))
        elif acao == "corpo":
            r = s.corpo_automatico(d.get("nome", "BODY") or "BODY", float(d.get("limiar", -350)), d.get("voi") or None,
                                   float(d.get("suavizar_mm", 2.0) or 0.0))
        elif acao == "corpo_voi":
            return s.corpo_voi(float(d.get("limiar", -350)))
        elif acao == "desfazer":
            r = s.desfazer_contorno()
        elif acao == "operar":
            r = s.operar_contorno(d.get("nome", ""), d.get("operacao", ""), d.get("outra", ""),
                                  float(d.get("margem_mm", 0) or 0))
        elif acao == "orgaos":
            r = s.orgaos_automaticos(list(d.get("orgaos") or []))
        elif acao == "ia":
            z = d.get("reto_zmax_mm")
            try:
                r = s.segmentar_ia(list(d.get("orgaos") or []), float(z) if z not in (None, "") else None,
                                   float(d.get("suavizar_mm", 2.0) or 0.0), d.get("revisar", True))
            except MemoryError as e:
                raise ErroUsuario("Memória insuficiente no contorno por IA: feche outros programas e peça menos órgãos "
                                  "por vez") from e
            finally:
                s.progresso = None
        elif acao == "pos":
            r = s.pos_processar_contorno(d.get("nome", ""), float(d.get("suavizar_mm", 0) or 0),
                                         float(d.get("fechar_mm", 0) or 0), float(d.get("abrir_mm", 0) or 0),
                                         bool(d.get("preencher", False)), float(d.get("ilhas_cc", 0) or 0),
                                         bool(d.get("so_maior", False)))
        else:
            raise ErroUsuario(f"Ação de contorno desconhecida: {acao}")
    if acao != "editar":
        auditar(u, f"contorno_{acao}", s, **{k: v for k, v in r.items() if k != "pontos"})
    return {**s.resumo(), "contorno": r}


@app.post("/api/{sid}/estrutura")
def estrutura(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.criar_estrutura(d.get("nome", ""), d.get("operacao", ""), d.get("a", ""), d.get("b"),
                              d.get("margens"), bool(d.get("contrair", False)), float(d.get("interno_mm", 0) or 0),
                              float(d.get("externo_mm", 0) or 0), d.get("nivel_gy"), d.get("cor"),
                              None if d.get("recortar_pele_mm") in (None, "") else float(d["recortar_pele_mm"]),
                              itens=d.get("itens"), substituir=bool(d.get("substituir")))
    auditar(u, "estrutura_criada", s, **{k: v for k, v in d.items() if k != "cor"}, volume_cc=r["volume_cc"])
    return s.resumo()


@app.post("/api/{sid}/estrutura/{nome}/editar")
def editar_estrutura(sid: str, nome: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.editar_estrutura(nome, d.get("nome"), d.get("cor"))
    auditar(u, "estrutura_editada", s, nome=nome, novo_nome=d.get("nome"), cor=d.get("cor"))
    return r


@app.delete("/api/{sid}/estrutura/{nome}")
def remover_estrutura(sid: str, nome: str, u: dict = Depends(usuario)):
    s = _s(sid)
    s.remover_estrutura(nome)
    auditar(u, "estrutura_removida", s, nome=nome)
    return s.resumo()


@app.post("/api/{sid}/ponto")
def ponto(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    s.adicionar_ponto(d.get("nome", ""), d["xyz"])
    return s.resumo()


@app.delete("/api/{sid}/ponto/{nome}")
def remover_ponto(sid: str, nome: str, u: dict = Depends(usuario)):
    s = _s(sid)
    s.remover_ponto(nome)
    return s.resumo()


@app.get("/api/{sid}/ponto")
def ponto_cursor(sid: str, x: float, y: float, z: float, u: dict = Depends(usuario)):
    """HU, densidade e dose no ponto do cursor (sem trava: leitura rápida)."""
    return _s(sid).ponto((x, y, z))


@app.get("/api/{sid}/malha/{nome}")
def malha_3d(sid: str, nome: str, passo: float = 4.0, u: dict = Depends(usuario)):
    """Superfície da estrutura (triângulos, mm) para a vista 3D."""
    return _s(sid).malha_3d(nome, max(1.5, min(15.0, passo)))


@app.get("/api/{sid}/cena3d")
def cena_3d(sid: str, u: dict = Depends(usuario)):
    return _s(sid).cena_3d()


@app.get("/api/{sid}/estrutura_info/{nome}")
def estrutura_info(sid: str, nome: str, u: dict = Depends(usuario)):
    return _s(sid).info_estrutura(nome)


@app.get("/api/{sid}/dose")
def dose_ponto(sid: str, x: float, y: float, z: float, u: dict = Depends(usuario)):
    return _s(sid).dose_em((x, y, z))


@app.get("/api/{sid}/relatorio_medico.pdf")
def relatorio_medico(sid: str, u: dict = Depends(usuario)):
    from tps.app.relatorio_pdf import relatorio_medico_pdf
    s = _s(sid)
    with TRAVA(sid):
        try:
            pdf = relatorio_medico_pdf(s, u)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
    auditar(u, "relatorio_medico_pdf", s)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="medico_{s.plano.rotulo}.pdf"'})


@app.get("/api/{sid}/relatorio.pdf")
def relatorio_pdf(sid: str, u: dict = Depends(usuario)):
    from tps.app.relatorio_pdf import relatorio_pdf as gerar
    s = _s(sid)
    with TRAVA(sid):
        dados = gerar(s, u)
    auditar(u, "relatorio_pdf", s)
    nome = f"Relatorio_{s.plano.rotulo if s.plano else 'plano'}.pdf"
    return Response(dados, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{nome}"'})


@app.get("/api/{sid}/checkfilm.pdf")
def checkfilm_pdf(sid: str, u: dict = Depends(usuario)):
    from tps.app.checkfilm import folha_pdf
    s = _s(sid)
    if not s.plano or not s.plano.campos:
        raise ErroUsuario("Plano sem campos")
    with TRAVA(sid):
        dados = folha_pdf(s)
    auditar(u, "checkfilm_pdf", s)
    return Response(dados, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="CheckFilm_{s.plano.rotulo}.pdf"'})


@app.post("/api/{sid}/restricao")
def restricao_nova(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    na_clinica = bool(d.get("na_clinica"))
    if na_clinica and u["papel"] not in PODE_EXPORTAR:
        raise ErroUsuario("Só o físico pode alterar o protocolo da clínica")
    r = s.adicionar_restricao(d, na_clinica)
    auditar(u, "restricao_clinica" if na_clinica else "restricao_plano", s,
            **{k: d.get(k) for k in ("estrutura", "metrica", "op", "valor", "tipo")})
    return r


@app.delete("/api/{sid}/restricao/{indice}")
def restricao_remover(sid: str, indice: int, u: dict = Depends(usuario)):
    s = _s(sid)
    r = s.remover_restricao(indice)
    auditar(u, "restricao_removida", s, indice=indice)
    return r


@app.get("/api/{sid}/restricoes/conjuntos")
def restricoes_conjuntos(sid: str, sitio: str = "", u: dict = Depends(usuario)):
    """Conjuntos de restrições (por sítio e fracionamento) para associar ao plano; os que combinam vêm primeiro."""
    return _s(sid).conjuntos_de_restricoes(sitio)


@app.post("/api/{sid}/restricoes/conjunto")
def restricoes_conjunto(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.definir_conjunto_de_restricoes(d.get("id") or None)
    auditar(u, "restricoes_conjunto", s, conjunto=d.get("id") or "clinica")
    return r


@app.get("/api/{sid}/restricoes")
def restricoes(sid: str, u: dict = Depends(usuario)):
    return _s(sid).restricoes_json()


@app.post("/api/{sid}/dose/consulta")
def dose_consulta(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    """Quanto de cada estrutura recebe uma dose, ou que dose chega a um volume (lista de consultas)."""
    return _s(sid).consultar_dose(d.get("itens") or [])


@app.get("/api/{sid}/dvh")
def dvh(sid: str, u: dict = Depends(usuario)):
    return _s(sid).dvh_json()


@app.get("/api/{sid}/corte/{vista}/{idx}.png")
def corte(sid: str, vista: str, idx: int, janela: float = 400, nivel: float = 40, u: dict = Depends(usuario)):
    return Response(_s(sid).imagem_corte(vista, idx, janela, nivel), media_type="image/png",
                    headers={"Cache-Control": "max-age=600"})


@app.get("/api/{sid}/dose_corte/{vista}/{idx}.png")
def dose_corte(sid: str, vista: str, idx: int, minimo: float = 20.0, maximo: float = 0.0, fonte: str = "plano",
               unidade: str = "pct", u: dict = Depends(usuario)):
    if vista not in ("axial", "coronal", "sagital"):
        raise ErroUsuario("vista inválida")
    fonte = fonte if fonte in ("plano", "soma", "dif") else "plano"
    return Response(_s(sid).imagem_dose(vista, idx, minimo, maximo, fonte=fonte,
                                        unidade="gy" if unidade == "gy" else "pct"), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/{sid}/sobreposicao/{vista}/{idx}")
def sobreposicao(sid: str, vista: str, idx: int, isodoses: bool = True, niveis: str = "", ref: str = "rx",
                 unidade: str = "pct", fonte: str = "plano", niveis_gy: str = "", u: dict = Depends(usuario)):
    try:
        lista = [float(x) for x in niveis.replace(";", ",").split(",") if x.strip()] or None
        extras = [float(x) for x in niveis_gy.replace(";", ",").split(",") if x.strip()]
    except ValueError as e:
        raise ErroUsuario("Níveis de isodose inválidos") from e
    return _s(sid).sobreposicao(vista, idx, None, isodoses, lista, "max" if ref == "max" else "rx",
                                "gy" if unidade == "gy" else "pct",
                                fonte if fonte in ("plano", "soma", "dif") else "plano", extras)


@app.get("/api/{sid}/checklist")
def checklist(sid: str, u: dict = Depends(usuario)):
    from tps.app.checklist import checklist as chk
    with TRAVA(sid):
        return chk(_s(sid))


@app.post("/api/{sid}/soma_planos")
def soma_planos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        r = s.soma_planos(list(d.get("rotulos") or []), str(d.get("modo", "fisica")),
                          float(d.get("ab_alvo", 10)), float(d.get("ab_oar", 3)), d.get("ab_estruturas") or {})
    auditar(u, "soma_planos", s, rotulos=r["rotulos"], modo=r["modo"])
    return r


@app.post("/api/{sid}/comparar_planos")
def comparar_planos(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    with TRAVA(sid):
        return s.comparar_planos(str(d.get("a", "")), str(d.get("b", "")))


@app.get("/api/{sid}/bev/{nome}")
def bev(sid: str, nome: str, u: dict = Depends(usuario)):
    with TRAVA(sid):
        return _s(sid).bev(nome)


@app.get("/api/{sid}/bev_dose/{nome}.png")
def bev_dose(sid: str, nome: str, modo: str = "max", minimo: float = 95.0, maximo: float = 0.0, estrutura: str = "",
             u: dict = Depends(usuario)):
    """Dose em colorwash no BEV (máxima no raio ou no plano do isocentro)."""
    with TRAVA(sid):
        return Response(_s(sid).bev_dose(nome, modo, minimo, maximo, estrutura or None), media_type="image/png",
                        headers={"Cache-Control": "no-store"})


@app.get("/api/{sid}/drr/{nome}.png")
def drr(sid: str, nome: str, u: dict = Depends(usuario)):
    with TRAVA(sid):
        return Response(_s(sid).drr(nome), media_type="image/png")


@app.post("/api/{sid}/aprovar")
def aprovar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    a = banco().assinar(u, d.get("senha", ""), PODE_APROVAR, "aprovar planos")
    s.aprovar(a["login"], PAPEIS[a["papel"]], d.get("justificativa", ""), a["papel"] in PODE_EXPORTAR)
    auditar(u, "plano_aprovado", s, hash=s.plano.aprovacao["hash"],
            justificativa_um=(s.plano.aprovacao.get("conferencia_um_justificativa") or {}).get("justificativa"))
    _caso_aprovado(s, a["login"], True)
    return s.resumo()


def _caso_aprovado(s, por: str, aprovado: bool) -> None:
    """Plano aprovado: o caso sai das listas de trabalho (recebidos / em andamento) e fica só nos pacientes."""
    try:
        from tps.app import automacao
        automacao.marcar_plano_aprovado(getattr(s, "pasta_ct", None), s.plano.rotulo, por, aprovado)
    except Exception:  # noqa: BLE001  (a lista de casos não pode impedir a aprovação)
        pass


@app.post("/api/{sid}/desaprovar")
def desaprovar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    a = banco().assinar(u, d.get("senha", ""), PODE_APROVAR, "desaprovar planos")
    s.desaprovar(a["login"], d.get("motivo", ""))
    auditar(u, "plano_desaprovado", s, motivo=d.get("motivo", ""))
    _caso_aprovado(s, a["login"], False)
    return s.resumo()


@app.post("/api/{sid}/exportar")
def exportar(sid: str, d: dict = Body(...), u: dict = Depends(usuario)):
    s = _s(sid)
    banco().assinar(u, d.get("senha", ""), PODE_EXPORTAR, "exportar planos")
    destino = d.get("pasta") or str(paths.home() / "exportados" / s.id)
    r = s.exportar(destino, d.get("modo_segmentos"), d.get("incluir_imagens"), bool(d.get("rtstruct", True)),
                   sem_aprovar=bool(d.get("sem_aprovar")))
    auditar(u, "plano_exportado", s, arquivos=r["arquivos"], hash=(s.plano.aprovacao or {}).get("hash"),
            aprovado=bool(s.plano.aprovacao))
    if d.get("enviar"):
        e = d["enviar"]
        r["envio"] = s.enviar_dicom(r["arquivos"], e["host"], int(e["porta"]), e["ae_destino"], e.get("ae_local", "TPS"))
        auditar(u, "plano_enviado", s, destino=f"{e['ae_destino']}@{e['host']}:{e['porta']}")
    return r


@app.post("/api/{sid}/qa_paciente")
def qa_paciente(sid: str, d: dict = Body(default={}), u: dict = Depends(usuario)):
    s = _s(sid)
    destino = d.get("pasta") or str(paths.home() / "exportados" / s.id / "QA")
    pr = d.get("profundidade_iso_mm")
    with TRAVA(sid):
        r = s.gerar_qa(destino, str(d.get("fantoma", "cubo30")), str(d.get("modo", "real")),
                       float(pr) if pr not in (None, "") else None)
    auditar(u, "qa_paciente", s, modo=r["modo"], arquivos=r["arquivos"])
    return r


@app.get("/api/{sid}/arquivo")
def baixar(sid: str, caminho: str, u: dict = Depends(usuario)):
    p = Path(caminho).resolve()
    base = paths.home().resolve()
    if base not in p.parents or not p.is_file():
        raise ErroUsuario("Arquivo fora da pasta do TPS")
    return FileResponse(p, filename=p.name)


def _salvar_e_registrar(s, u):
    f = s.salvar()
    p = s.plano
    banco().registrar_plano(f.stem, s.paciente.get("id", ""), s.paciente.get("nome", ""), p.rotulo, p.estado,
                            s.maquina.id, str(f), u["login"], (p.aprovacao or {}).get("hash"))
    return f


@app.post("/api/{sid}/salvar")
def salvar(sid: str, u: dict = Depends(usuario)):
    s = _s(sid)
    f = _salvar_e_registrar(s, u)
    auditar(u, "plano_salvo", s, arquivo=str(f))
    return {"arquivo": str(f)}


@app.get("/api/{sid}/relatorio", response_class=HTMLResponse)
def relatorio(sid: str, u: dict = Depends(usuario)):
    return _s(sid).relatorio_html()


def argumentos(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--porta", type=int, default=None)
    ap.add_argument("--rede", action="store_true", help="aceita conexões de outros computadores da rede")
    ap.add_argument("--home", help="pasta de dados do TPS (padrão: ~/TPS ou %%ProgramData%%\\TPS)")
    ap.add_argument("--sem-navegador", action="store_true", help="só o servidor (sem janela nem navegador)")
    ap.add_argument("--navegador", action="store_true", help="abre no navegador em vez da janela própria")
    ap.add_argument("--teste-janela", action="store_true", help="abre a janela, confere a página e fecha")
    a, _ = ap.parse_known_args(argv)
    return a


def escolher_porta(porta: int) -> int:
    import socket
    for _ in range(10):                      # porta ocupada (outro TPS aberto?): tenta a seguinte
        with socket.socket() as so:
            if so.connect_ex(("127.0.0.1", porta)) != 0:
                return porta
        print(f"A porta {porta} já está em uso; tentando {porta + 1}.", flush=True)
        porta += 1
    return porta


def servidor_em_paralelo(host: str, porta: int):
    """Servidor uvicorn numa linha paralela (para a janela própria ficar na linha principal)."""
    import uvicorn
    srv = uvicorn.Server(uvicorn.Config(app, host=host, port=porta, log_level="warning"))
    srv.install_signal_handlers = lambda: None
    threading.Thread(target=srv.run, daemon=True, name="servidor").start()
    return srv


def main(argv=None):
    a = argumentos(argv)
    if a.home:
        paths.set_home(a.home)
    paths.ensure_home()
    import socket

    import uvicorn
    host = host_do_servidor(a.rede)
    porta = escolher_porta(a.porta or config_rede()["porta"])
    SERVINDO.update(host=host, porta=porta)
    url = f"http://127.0.0.1:{porta}"
    if host == "0.0.0.0":
        print("Acesso pela rede ligado: " + ", ".join(f"http://{ip}:{porta}" for ip in enderecos_da_rede()), flush=True)

    def abrir_quando_pronto():
        """Só abre o navegador quando o servidor já aceita conexões (a 1ª execução pode demorar)."""
        import time
        t0 = time.time()
        while time.time() - t0 < 300:
            with socket.socket() as so:
                so.settimeout(1)
                if so.connect_ex(("127.0.0.1", porta)) == 0:
                    print(f"Pronto: {url}  (feche esta janela para encerrar o TPS)", flush=True)
                    if not a.sem_navegador:
                        import webbrowser
                        webbrowser.open(url)
                    return
            time.sleep(0.5)
        print(f"O servidor não respondeu em 5 minutos. Tente abrir {url} no navegador.", flush=True)

    print(f"TPS {__version__}: iniciando em {url} … (a primeira execução pode levar 1–2 minutos)", flush=True)
    threading.Thread(target=abrir_quando_pronto, daemon=True).start()
    uvicorn.run(app, host=host, port=porta, log_level="warning")


if __name__ == "__main__":
    main()
