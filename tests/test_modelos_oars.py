"""Restrições próprias, operação booleana no contorno, órgãos por limiar, modelos de plano por sítio, proteção de
OARs e ajuste fino depois do filtro. SRS-PLN-070..086."""
import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient

from tps import fantoma, paths
from tps.planejamento import contorno as K
from tps.planejamento import modelos_plano as MP


@pytest.fixture(scope="module")
def cli(tmp_path_factory):
    home = tmp_path_factory.mktemp("home_modelos")
    paths.set_home(home)
    paths.ensure_home()
    from tps.app.servidor import app
    caso = home / "fantoma"
    fantoma.gerar_exportacao(caso, calcular_dose=False)
    for f in ("RP.dcm", "RD.dcm"):
        (caso / f).unlink(missing_ok=True)
    c = TestClient(app, raise_server_exceptions=False)
    if c.get("/api/info").json()["configurar"]:
        r = c.post("/api/configurar", json={"login": "fisico.teste", "nome": "Físico Teste", "senha": "senha-forte-1"})
    else:
        r = c.post("/api/login", json={"login": "fisico.teste", "senha": "senha-forte-1"})
    c.headers["X-Token"] = r.json()["token"]
    s = c.post("/api/caso/ct", json={"pasta": str(caso)}).json()
    c.post(f"/api/{s['id']}/maquina", json={"id": "radioserra_precise"})
    return c, s["id"], home


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def test_modelos_carregam_e_acham_estruturas():
    mods = MP.carregar()
    assert {"colo_uterino", "reto", "prostata", "mama_e", "mama_d", "pulmao", "esofago"} <= set(mods)
    nomes = ["BODY", "PTV_45", "BEXIGA", "Reto", "Cabeca femoral esq", "CTV"]
    assert MP.achar_estrutura(nomes, mods["colo_uterino"]["alvo"]) == "PTV_45"
    assert MP.achar_todas(nomes, mods["colo_uterino"]["oars"]) == ["BEXIGA", "Reto", "Cabeca femoral esq"]


def test_modelo_box_com_filtro_e_cobertura(cli):
    c, sid, _ = cli
    assert any(m["id"] == "colo_uterino" for m in _ok(c.get("/api/modelos_plano")))
    r = _ok(c.post(f"/api/{sid}/modelo_plano", json={"modelo": "colo_uterino", "rotulo": "COLO"}))
    p = r["plano"]
    assert p["prescricao"]["metodo"] == "cobertura" and p["prescricao"]["dose_total_gy"] == 45
    principais = [q for q in p["campos"] if not q["campo_pai"]]
    assert sorted(round(q["gantry"]) for q in principais) == [0, 90, 180, 270]
    subs = [q for q in p["campos"] if q["campo_pai"]]
    assert subs and {q["campo_pai"] for q in subs} <= {"LE", "LD"}
    dv = _ok(c.get(f"/api/{sid}/dvh"))["PTV_fantoma"]
    assert np.interp(-95.0, -np.array(dv["volume"]), np.array(dv["dose"])) == pytest.approx(45, rel=0.01)


def test_tangentes_poupam_pulmao():
    # fantoma: "mama" à esquerda, anterior; "pulmão" posterior a ela
    x = y = np.arange(-150, 151, 4.0)
    z = np.arange(-40, 41, 4.0)
    Z, Y, X = np.meshgrid(z, y, x, indexing="ij")
    mama = ((X - 60) ** 2 / 50 ** 2 + (Y + 60) ** 2 / 30 ** 2 <= 1) & (np.abs(Z) < 30)
    pulmao = ((X - 60) ** 2 / 60 ** 2 + (Y - 20) ** 2 / 40 ** 2 <= 1) & (np.abs(Z) < 40)
    t = MP.tangentes(mama, pulmao, (x, y, z), (60.0, -60.0, 0.0), "E")
    assert 290 <= t["medial"] <= 330
    assert abs(((t["lateral"] - t["medial"]) % 360) - 180) < 10
    ruim = MP.tangentes(mama, pulmao, (x, y, z), (60.0, -60.0, 0.0), "E", passo=40)   # só os extremos
    assert t["fracao_pulmao"] <= ruim["fracao_pulmao"]


def test_restricao_propria_e_protocolo(cli):
    c, sid, home = cli
    _ok(c.post(f"/api/{sid}/plano/trocar", json={"rotulo": "COLO"}))
    r = c.post(f"/api/{sid}/restricao", json={"estrutura": "Osso_inserto", "metrica": "D2xx", "op": "<=", "valor": 40})
    assert r.status_code == 400
    r = _ok(c.post(f"/api/{sid}/restricao", json={"estrutura": "Osso_inserto", "metrica": "Dmean", "op": "<=",
                                                   "valor": "30,5", "tipo": "objetivo"}))
    rr = r["resultado"]["restricoes"]["resultados"]
    propria = [q for q in rr if q.get("extra") == 0]
    assert propria and propria[0]["limite"] == 30.5 and propria[0]["metrica"] == "Dmean"
    r = _ok(c.delete(f"/api/{sid}/restricao/0"))
    assert not any(q.get("extra") is not None for q in r["resultado"]["restricoes"]["resultados"])
    # no protocolo da clínica: só com nome TG-263 reconhecido
    r = c.post(f"/api/{sid}/restricao", json={"estrutura": "Osso_inserto", "metrica": "Dmax", "valor": 50,
                                               "na_clinica": True})
    assert r.status_code == 400 and "TG-263" in r.json()["erro"]


def test_operar_contorno_subtrair_com_margem(cli):
    c, sid, _ = cli
    _ok(c.post(f"/api/{sid}/contorno/nova", json={"nome": "CAIXA_OAR"}))
    s = _ok(c.get(f"/api/{sid}"))
    k0 = s["ct"]["z"][2] // 2
    for k in range(k0 - 6, k0 + 7):
        _ok(c.post(f"/api/{sid}/contorno/editar", json={"nome": "CAIXA_OAR", "idx": k, "ferramenta": "poligono",
                                                        "pontos": [[-80, -60], [80, -60], [80, 60], [-80, 60]]}))
    v0 = next(e["volume_cc"] for e in _ok(c.get(f"/api/{sid}"))["estruturas"] if e["nome"] == "CAIXA_OAR")
    r = _ok(c.post(f"/api/{sid}/contorno/operar", json={"nome": "CAIXA_OAR", "operacao": "subtrair",
                                                        "outra": "PTV_fantoma", "margem_mm": 5}))
    v1 = r["contorno"]["volume_cc"]
    assert v1 < v0
    vptv = next(e["volume_cc"] for e in r["estruturas"] if e["nome"] == "PTV_fantoma")
    assert v0 - v1 > 0.3 * min(vptv, v0)
    _ok(c.post(f"/api/{sid}/contorno/desfazer", json={}))
    v2 = next(e["volume_cc"] for e in _ok(c.get(f"/api/{sid}"))["estruturas"] if e["nome"] == "CAIXA_OAR")
    assert v2 == pytest.approx(v0, rel=0.02)


def test_pulmoes_por_limiar():
    x = y = np.arange(-160, 161, 2.0)
    nz = 10
    hu = np.full((nz, len(y), len(x)), -1000.0)
    Y, X = np.meshgrid(y, x, indexing="ij")
    corpo2 = X ** 2 / 150 ** 2 + Y ** 2 / 110 ** 2 <= 1
    hu[:, corpo2] = 30
    for xc in (-70, 70):
        hu[:, (X - xc) ** 2 / 45 ** 2 + Y ** 2 / 70 ** 2 <= 1] = -800
    hu[:, (X ** 2 + (Y + 60) ** 2) <= 8 ** 2] = -950          # traqueia na linha média
    corpo = K.corpo_3d(hu)
    esq, dire = K.pulmoes_automaticos(hu, corpo, x, y, 3.0)
    v = 2 * 2 * 3 / 1000
    ref = np.pi * 45 * 70 * 30 / 1000
    assert esq.sum() * v == pytest.approx(ref, rel=0.1) and dire.sum() * v == pytest.approx(ref, rel=0.1)
    assert X[esq[0]].min() > 0 and X[dire[0]].max() < 0
    assert not esq[:, (X ** 2 + (Y + 60) ** 2) <= 6 ** 2].any()


def test_protecao_de_oar_baixa_a_dose_do_orgao(cli):
    c, sid, _ = cli
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "OAR", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    for g in (0, 90, 180, 270):
        _ok(c.post(f"/api/{sid}/campo", json={"gantry": g}))
    r0 = _ok(c.post(f"/api/{sid}/calcular", json={"metodo": "media_alvo"}))
    m0 = r0["resultado"]["estatisticas"]["CAIXA_OAR"]["Dmean"]
    r = _ok(c.post(f"/api/{sid}/calcular", json={"metodo": "media_alvo", "proteger_oars": {
        "oars": [{"estrutura": "CAIXA_OAR", "metrica": "Dmean", "valor": None, "prioridade": 8}]}}))
    info = r["resultado"]["info"]["protecao_oars"]
    m1 = r["resultado"]["estatisticas"]["CAIXA_OAR"]["Dmean"]
    assert m1 < m0
    assert info["oars"]["CAIXA_OAR"]["depois"]["Dmean"] < info["oars"]["CAIXA_OAR"]["antes"]["Dmean"]
    assert r["resultado"]["estatisticas"]["PTV_fantoma"]["D95"] > 0.9 * 50


def test_filtro_com_ajuste_fino_nao_piora(cli):
    c, sid, _ = cli
    _ok(c.post(f"/api/{sid}/plano/trocar", json={"rotulo": "COLO"}))
    p = _ok(c.get(f"/api/{sid}"))["plano"]
    lat = [q["nome"] for q in p["campos"] if not q["campo_pai"] and round(q["gantry"]) in (90, 270)]
    r = _ok(c.post(f"/api/{sid}/calcular", json={"field_in_field": {"modo": "filtro", "campos": lat,
                                                                       "ajuste_fino": True}}))
    i = r["resultado"]["info"]["field_in_field"]
    assert "ajuste_fino" in i and i["ajuste_fino"]["hi_depois"] <= i["ajuste_fino"]["hi_antes"] + 1e-9


def test_segmentacao_ia_le_o_rtstruct_da_rede(cli, monkeypatch, tmp_path):
    """Sem a rede instalada: simula o TotalSegmentator devolvendo um RTSTRUCT com a classe urinary_bladder."""
    import pydicom
    from tps.app.servidor import SESSOES
    from tps.ia import segmentacao as IA
    c, sid, _ = cli
    s = SESSOES[sid]
    polys = list(s.estruturas["PTV_fantoma"].contornos)
    monkeypatch.setattr(IA, "segmentar", lambda arqs, orgaos, **k: {"urinary_bladder": polys})
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga", "rim_e"]}))
    assert r["contorno"]["criadas"] == ["Bexiga"] and r["contorno"]["nao_encontrados"] == ["Rim_E"]
    v = {e["nome"]: e["volume_cc"] for e in r["estruturas"]}
    assert v["Bexiga"] == pytest.approx(v["PTV_fantoma"], rel=0.08)          # caixa: cantos arredondados
    assert _ok(c.get("/api/info"))["ia"]["orgaos"]


def test_revisao_cria_estrutura_ia_sem_mexer_na_original(cli, monkeypatch):
    """Depois da segmentação a revisão confere cada estrutura; a que precisa de ajuste ganha uma cópia corrigida
    com _IA no fim do nome e a original fica como veio. SRS-CON-055."""
    from tps.app.servidor import SESSOES
    from tps.ia import segmentacao as IA
    c, sid, _ = cli
    s = SESSOES[sid]
    polys = list(s.estruturas["PTV_fantoma"].contornos)
    zs = sorted({round(float(p[0, 2]), 2) for p in polys})
    falta = zs[len(zs) // 2]
    furado = [p for p in polys if round(float(p[0, 2]), 2) != falta]          # um corte sem contorno no meio
    monkeypatch.setattr(IA, "segmentar", lambda arqs, orgaos, **k: {"urinary_bladder": furado, "prostate": polys})
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga", "prostata"], "suavizar_mm": 0}))["contorno"]
    rev = {x["estrutura"]: x for x in r["revisao"]}
    assert rev["Bexiga"]["situacao"] == "corrigida" and rev["Bexiga"]["corrigida"] == "Bexiga_IA"
    assert any("faltando" in t for t in rev["Bexiga"]["corrigidos"])
    assert r["corrigidas"] == ["Bexiga_IA"] and "Prostata_IA" not in s.estruturas
    assert any("sobrepõe" in t for t in rev["Prostata"]["atencao"])           # mesma forma nas duas: sobreposição
    assert s.estruturas["Bexiga_IA"].mascara.sum() > s.estruturas["Bexiga"].mascara.sum()
    r2 = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["prostata"], "revisar": False}))["contorno"]
    assert "revisao" not in r2


def test_revisao_pela_ia_com_imagens_confirma_antes_de_criar(cli, monkeypatch, tmp_path):
    """Revisão por IA: recebe uma imagem por estrutura, escolhe as correções, o TPS aplica numa cópia e a IA confere
    o antes/depois; só correção aceita vira _IA. Sem a autorização de enviar imagens, vale a revisão por regras.
    SRS-CON-056."""
    from types import SimpleNamespace
    from tps.app.servidor import SESSOES
    from tps.ia import segmentacao as IA
    from tps.planejamento import assistente_claude as C
    c, sid, _ = cli
    s = SESSOES[sid]
    polys = list(s.estruturas["PTV_fantoma"].contornos)
    zs = sorted({round(float(p[0, 2]), 2) for p in polys})
    furado = [p for p in polys if round(float(p[0, 2]), 2) != zs[len(zs) // 2]]
    monkeypatch.setattr(IA, "segmentar", lambda arqs, orgaos, **k: {"urinary_bladder": furado, "prostate": polys})

    class Falso:
        def __init__(self, roteiro):
            self.roteiro, self.chamadas, self.messages = list(roteiro), [], self

        def create(self, **kw):
            self.chamadas.append(kw)
            nome, est = self.roteiro.pop(0)
            return SimpleNamespace(usage=SimpleNamespace(input_tokens=900, output_tokens=80),
                                   content=[{"type": "tool_use", "id": "t", "name": nome, "input": {"estruturas": est}}])

    monkeypatch.setattr(C, "config", lambda: {"chave": "sk-x", "modelo": "claude-opus-5-5", "ativo": True,
                                              "revisao_imagens": False, "da_variavel": False})
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga", "prostata"], "suavizar_mm": 0, "revisar": "ia"}))["contorno"]
    assert r["revisao_por"] == "regras" and "não está ligada" in r["revisao_aviso"]      # sem autorização: nada sai
    monkeypatch.setattr(C, "config", lambda: {"chave": "sk-x", "modelo": "claude-opus-5-5", "ativo": True,
                                              "revisao_imagens": True, "da_variavel": False})
    falso = Falso([
        ("parecer_estruturas", [
            {"estrutura": "Bexiga", "situacao": "ajustar", "problemas": ["quadro COR: um corte sem contorno no meio"],
             "correcoes": [{"op": "regras"}]},
            {"estrutura": "Prostata", "situacao": "conferir", "problemas": ["mesma forma da bexiga: órgão errado?"]}]),
        ("confirmar_correcoes", [{"estrutura": "Bexiga", "aceitar": True, "comentario": "corte preenchido"}])])
    monkeypatch.setattr(C, "_cliente", lambda chave: falso)
    s.estruturas.pop("Bexiga_IA", None)
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga", "prostata"], "suavizar_mm": 0}))["contorno"]
    rev = {x["estrutura"]: x for x in r["revisao"]}
    assert r["revisao_por"] == "ia" and r["corrigidas"] == ["Bexiga_IA"]
    assert rev["Bexiga"]["situacao"] == "corrigida" and "quadro COR" in rev["Bexiga"]["corrigidos"][0]
    assert rev["Prostata"]["situacao"] == "atencao" and "órgão errado" in rev["Prostata"]["atencao"][0]
    assert s.estruturas["Bexiga_IA"].mascara.sum() > s.estruturas["Bexiga"].mascara.sum()
    enviado = falso.chamadas[0]["messages"][0]["content"]
    imgs = [b for b in enviado if b["type"] == "image"]
    assert len(imgs) == 2 and imgs[0]["source"]["media_type"] == "image/png"
    texto = " ".join(b["text"] for b in enviado if b["type"] == "text")
    assert "FANTOMA" not in texto.upper().replace("PTV_FANTOMA", "") and "achados_das_regras" in texto   # sem nome/ID
    assert len([b for b in falso.chamadas[1]["messages"][0]["content"] if b["type"] == "image"]) == 1
    # correção recusada na conferência não vira estrutura
    falso2 = Falso([("parecer_estruturas", [{"estrutura": "Bexiga", "situacao": "ajustar", "correcoes": [{"op": "regras"}]},
                                            {"estrutura": "Prostata", "situacao": "ok"}]),
                    ("confirmar_correcoes", [{"estrutura": "Bexiga", "aceitar": False, "comentario": "ficou pior"}])])
    monkeypatch.setattr(C, "_cliente", lambda chave: falso2)
    s.remover_estrutura("Bexiga_IA")
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga", "prostata"], "suavizar_mm": 0}))["contorno"]
    assert r["corrigidas"] == [] and "Bexiga_IA" not in s.estruturas
    assert any("recusada" in t for t in {x["estrutura"]: x for x in r["revisao"]}["Bexiga"]["atencao"])
    # falha da API: cai nas regras, com aviso
    def quebra(chave):
        raise RuntimeError("Connection error")
    monkeypatch.setattr(C, "_cliente", quebra)
    r = _ok(c.post(f"/api/{sid}/contorno/ia", json={"orgaos": ["bexiga"], "suavizar_mm": 0}))["contorno"]
    assert r["revisao_por"] == "regras" and "falhou" in r["revisao_aviso"] and r["corrigidas"] == ["Bexiga_IA"]


def test_reto_do_colon_corta_na_retossigmoide():
    from tps.ia import posprocessamento as P
    x = y = np.arange(-100, 101, 2.0)
    z = np.arange(-120, 121, 3.0)
    Z, Y, X = np.meshgrid(z, y, x, indexing="ij")
    tubo = ((X ** 2 + (Y - 40) ** 2) <= 15 ** 2) & (Z <= 30)                  # reto: posterior, até z = 30
    sigm = (((X - 10) ** 2 + (Y + 10) ** 2) <= 25 ** 2) & (Z > 30) & (Z < 90)  # sigmoide: anterior e largo
    ponte = (np.abs(X) <= 15) & (Y > -10) & (Y < 40) & (np.abs(Z - 33) < 2)
    colon = tubo | sigm | ponte
    r, zf = P.reto_do_colon(colon, x, y, z)
    assert 25 <= zf <= 36
    assert r[(z > 40)].sum() == 0 and r[z < 0].sum() == tubo[z < 0].sum()
    r2, zf2 = P.reto_do_colon(colon, x, y, z, zmax_mm=0.0)
    assert zf2 <= 0 and r2[z > 0].sum() == 0
    w = P.parede(r, x, y, 3.0)
    assert 0 < w.sum() < 0.5 * r.sum()
    ca = P.inferior(r, z, 30.0)
    assert ca[z > z[np.nonzero(r.any(axis=(1, 2)))[0]].min() + 30].sum() == 0


def test_sitio_pelos_orgaos_contornados():
    """O nome do PTV e o cabeçalho nem sempre dizem o sítio: os órgãos contornados dizem. SRS-AUT-012."""
    from types import SimpleNamespace as NS
    from tps.app.automacao import sitio_das_estruturas as S
    assert S(NS(estruturas={"PTV26_EVAL": 0, "CORACAO": 0, "MAMA CONTRA": 0, "PULMAO DIREITO": 0})) == "mama"
    assert S(NS(estruturas={"PTV60": 0, "PROSTATA": 0, "BEXIGA": 0, "RETO": 0})) == "prostata"
    assert S(NS(estruturas={"PTV50": 0, "BEXIGA": 0, "RETO": 0})) == "pelve"
    assert S(NS(estruturas={"PTV": 0, "PULMOES": 0, "CORACAO": 0})) == "torax"
    assert S(NS(estruturas={"PTV": 0, "Body": 0})) is None


def test_projecao_com_soma_da_a_espessura_por_raio():
    """bev_da_estrutura(soma=True): integral ao longo do raio (mm) — base do field-in-field compensador. SRS-PLN-046."""
    from tps.planejamento.ajuste_mlc import bev_da_estrutura, grade_bev
    from tps.planejamento.modelo import Campo
    ax = (np.arange(61) - 30) * 2.0
    Z, Y, X = np.meshgrid(ax, ax, ax, indexing="ij")
    cubo = ((np.abs(X) <= 20) & (np.abs(Y) <= 30) & (np.abs(Z) <= 20)).astype(np.float32)   # 60 mm ao longo de y
    u, v = grade_bev(40, 4.0)
    c = Campo(nome="A", gantry=0.0, isocentro_mm=(0.0, 0.0, 0.0))
    esp = bev_da_estrutura(cubo, (ax, ax, ax), c, u, v, soma=True)
    centro = esp[len(v) // 2, len(u) // 2]
    assert 55 <= centro <= 67 and esp[0, 0] == 0                     # ~60 mm no eixo; nada fora da sombra
    sombra = bev_da_estrutura(cubo > 0, (ax, ax, ax), c, u, v)
    assert sombra.m[len(v) // 2, len(u) // 2] and (esp > 30).sum() <= sombra.m.sum()


def test_modelos_de_mama_usam_compensador_e_cobertura_95_95():
    mods = MP.carregar()
    for k in ("mama_e", "mama_d"):
        assert mods[k]["field_in_field"]["modo"] == "compensador"
        assert mods[k]["normalizacao"] == {"metodo": "cobertura", "volume_pct": 95, "dose_pct": 95}


def test_compensador_pela_sessao_em_campos_opostos(cli):
    """Alvo central e homogêneo: o compensador roda pelo cálculo da sessão e não piora o plano. SRS-PLN-046."""
    c, sid, _ = cli
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "CMP", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    for g in (90, 270):
        _ok(c.post(f"/api/{sid}/campo", json={"gantry": g, "modo": "conformado", "alvo": "PTV_fantoma",
                                              "margem": {"x1": 7, "x2": 7, "y1": 7, "y2": 7}}))
    r = _ok(c.post(f"/api/{sid}/calcular", json={"algoritmo": "CCC", "field_in_field": {"modo": "compensador"}}))
    f = r["resultado"]["info"]["field_in_field"]
    assert f["modo"] == "compensador" and f["hi_depois"] <= f["hi_antes"] + 0.01
