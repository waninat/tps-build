"""0.9.15: exportar sem aprovar, cancelar o cálculo da sessão, limite de cálculos simultâneos (uma trava por sessão),
grade de cálculo ao abrir o caso, dose final padrão por collapsed cone e reotimização do VMAT. SRS-UI/VMT."""
import pydicom
import pytest
from fastapi.testclient import TestClient

from tps import fantoma, paths

SENHA = "senha-forte-1"


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="module")
def cli(tmp_path_factory):
    home = tmp_path_factory.mktemp("home_v0915")
    paths.set_home(home)
    paths.ensure_home()
    from tps.app.servidor import app
    caso = home / "fantoma"
    fantoma.gerar_exportacao(caso, calcular_dose=False)
    for f in ("RP.dcm", "RD.dcm"):
        (caso / f).unlink(missing_ok=True)
    c = TestClient(app, raise_server_exceptions=False)
    if c.get("/api/info").json()["configurar"]:
        r = c.post("/api/configurar", json={"login": "fisico.teste", "nome": "Físico Teste", "senha": SENHA})
    else:
        r = c.post("/api/login", json={"login": "fisico.teste", "senha": SENHA})
    c.headers["X-Token"] = r.json()["token"]
    sid = _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "voxel_mm": 4.0}))["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "T", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    for g in (0, 180):
        _ok(c.post(f"/api/{sid}/campo", json={"gantry": g, "modo": "conformado", "alvo": "PTV_fantoma",
                                              "margem": {"x1": 7, "x2": 7, "y1": 7, "y2": 7}}))
    return c, sid, home


def test_grade_de_calculo_escolhida_ao_abrir(cli):
    c, sid, _ = cli
    from tps.app.servidor import SESSOES
    g = SESSOES[sid].grade
    assert abs(g.x[1] - g.x[0]) == pytest.approx(4.0, abs=0.6)


def test_dose_final_padrao_e_collapsed_cone_tambem_no_vmat(cli):
    c, sid, _ = cli
    from tps.app.servidor import SESSOES
    s = SESSOES[sid]
    ant = s.plano.tecnica
    try:
        for t in ("3D", "IMRT", "VMAT"):
            s.plano.tecnica = t
            assert s._algoritmo({})["algoritmo"] == "CCC"
        a = s._algoritmo({"algoritmo": "MC"})
        assert a["algoritmo"] == "MC" and a["incerteza_pct"] == 2.0
    finally:
        s.plano.tecnica = ant


def test_limite_de_calculos_ao_mesmo_tempo(cli):
    c, sid, _ = cli
    from tps.app import servidor as S
    for _ in range(S.MAX_CALCULOS):
        assert S._CALCULOS.acquire(blocking=False)
    try:
        r = c.post(f"/api/{sid}/calcular", json={"algoritmo": "CCC"})
        assert r.status_code == 400 and "cálculos em andamento" in r.text
    finally:
        for _ in range(S.MAX_CALCULOS):
            S._CALCULOS.release()
    assert S.TRAVA(sid) is S.TRAVA(sid) and S.TRAVA(sid) is not S.TRAVA("outra")   # uma trava por sessão


def test_cancelar_nao_estraga_o_calculo_seguinte(cli):
    c, sid, _ = cli
    assert _ok(c.post(f"/api/{sid}/cancelar"))["cancelando"]
    r = _ok(c.post(f"/api/{sid}/calcular", json={"algoritmo": "CCC"}))     # o pedido antigo não vale para o novo
    assert r["resultado"]["estatisticas"]["PTV_fantoma"]["Dmean"] > 0


def test_cancelar_interrompe_no_proximo_passo(cli):
    c, sid, _ = cli
    from tps.app.servidor import SESSOES
    from tps.app.sessao import ErroUsuario
    s = SESSOES[sid]
    s._cancelar.set()
    try:
        with pytest.raises(ErroUsuario, match="Cancelado"):
            s.progresso = "etapa qualquer"
    finally:
        s._cancelar.clear()


def test_exportar_sem_aprovar_sai_como_nao_aprovado(cli):
    c, sid, home = cli
    assert c.post(f"/api/{sid}/exportar", json={"senha": SENHA, "pasta": str(home / "exp0")}).status_code == 400
    r = _ok(c.post(f"/api/{sid}/exportar", json={"senha": SENHA, "pasta": str(home / "exp1"), "sem_aprovar": True}))
    rp = [a for a in r["arquivos"] if "RP" in str(a).replace("\\", "/").split("/")[-1]]
    assert rp
    assert pydicom.dcmread(rp[0]).ApprovalStatus == "UNAPPROVED"


def test_reotimizar_pede_o_plano_otimizado(cli):
    c, sid, _ = cli
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "V", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    _ok(c.post(f"/api/{sid}/vmat/arcos", json={"n": 1, "inicio": 181, "fim": 179, "sentido": "CW", "margem_mm": 5}))
    obj = [{"estrutura": "PTV_fantoma", "tipo": "alvo", "dose_gy": 50, "peso": 5}]
    r = c.post(f"/api/{sid}/calcular", json={"metodo": "media_alvo", "vmat": {"objetivos": obj, "reotimizar": True}})
    assert r.status_code == 400 and "Reotimizar" in r.text


def test_estrutura_composta_varias_operacoes_de_uma_vez(cli):
    """Como no Monaco: soma, subtrai e intercepta várias estruturas, cada uma com a sua margem. SRS-CON-060."""
    c, sid, _ = cli
    from tps.app.servidor import SESSOES
    s = SESSOES[sid]
    ptv = s.estruturas["PTV_fantoma"].mascara
    corpo = next(n for n, e in s.estruturas.items() if e.tipo.upper() == "EXTERNAL" or n.lower() in ("body", "corpo"))
    r = _ok(c.post(f"/api/{sid}/estrutura", json={"nome": "anel", "operacao": "composta", "itens": [
        {"estrutura": "PTV_fantoma", "op": "add", "margens": 12},
        {"estrutura": "PTV_fantoma", "op": "sub", "margens": {"superior": 4, "inferior": 4, "esquerda": 4, "direita": 4, "anterior": 4, "posterior": 4}},
        {"estrutura": corpo, "op": "int", "margens": -4}]}))
    anel = s.estruturas["anel"].mascara
    assert anel.any() and not (anel & ptv).any()                 # anel de 4 a 12 mm em volta do alvo, dentro do corpo
    assert any(e["nome"] == "anel" for e in r["estruturas"])
    menor = _ok(c.post(f"/api/{sid}/estrutura", json={"nome": "ptv_menos5", "operacao": "composta",
                                                       "itens": [{"estrutura": "PTV_fantoma", "op": "add", "margens": -5}]}))
    assert 0 < s.estruturas["ptv_menos5"].mascara.sum() < ptv.sum() and menor
    assert c.post(f"/api/{sid}/estrutura", json={"nome": "anel", "operacao": "composta",
                                                 "itens": [{"estrutura": "PTV_fantoma", "op": "add"}]}).status_code == 400
    _ok(c.post(f"/api/{sid}/estrutura", json={"nome": "anel", "operacao": "composta", "substituir": True,
                                              "itens": [{"estrutura": "PTV_fantoma", "op": "add"}]}))
    assert (s.estruturas["anel"].mascara == ptv).all()
    r = c.post(f"/api/{sid}/estrutura", json={"nome": "x", "operacao": "composta", "itens": [{"estrutura": "PTV_fantoma", "op": "sub"}]})
    assert r.status_code == 400 and "primeira" in r.text


def test_templates_de_plano_criar_usar_apagar(cli):
    """Criar plano: do zero ou de template. Os arranjos e modelos viram templates (3D, IMRT, VMAT); dá para apagar
    (os de fábrica ficam ocultos e voltam em restaurar) e gravar o plano atual como template novo. SRS-PLN-088."""
    c, sid, _ = cli
    ms = {m["id"]: m for m in _ok(c.get("/api/modelos_plano"))}
    assert ms["arranjo_caixa4"]["tecnica"] == "3D" and ms["vmat_2arcos"]["tecnica"] == "VMAT" and ms["imrt_7campos"]["tecnica"] == "IMRT"
    assert not ms["prostata"]["proprio"]
    # template 3D de arranjo: 4 campos conformados, com a dose do pedido
    r = _ok(c.post(f"/api/{sid}/modelo_plano", json={"modelo": "arranjo_caixa4", "rotulo": "TPL3D", "dose_total": 45, "fracoes": 25, "calcular": False}))
    assert sorted(x["gantry"] for x in r["plano"]["campos"]) == [0, 90, 180, 270] and r["plano"]["prescricao"]["dose_total_gy"] == 45
    # template VMAT: arcos prontos e objetivo do alvo na dose do plano; não calcula
    r = _ok(c.post(f"/api/{sid}/modelo_plano", json={"modelo": "vmat_2arcos", "rotulo": "TPLVM", "dose_total": 60, "fracoes": 30}))
    mi = r["modelo_aplicado"]
    assert mi["tecnica"] == "VMAT" and len(r["plano"]["campos"]) == 2 and all(x["arco_fim"] is not None for x in r["plano"]["campos"])
    assert mi["objetivos"] == [{"estrutura": "PTV_fantoma", "tipo": "alvo", "dose_gy": 60.0, "volume_pct": "", "peso": 5}]
    # grava o plano VMAT atual como template da clínica, com um objetivo de órgão em % da prescrição
    corpo = next(e["nome"] for e in r["estruturas"] if e["nome"] != "PTV_fantoma")
    g = _ok(c.post(f"/api/{sid}/modelo_plano/salvar", json={"nome": "Meu VMAT ção", "sitio": "Teste", "objetivos": [
        {"estrutura": "PTV_fantoma", "tipo": "alvo", "dose_gy": 60, "peso": 5},
        {"estrutura": corpo, "tipo": "max", "dose_gy": "30", "volume_pct": "", "peso": 2}], "opcoes": {"vm-het": "6"}}))
    mid = g["gravado"]["id"]
    assert mid == "meu_vmat_cao" and g["gravado"]["tecnica"] == "VMAT"
    novo = next(m for m in g["modelos"] if m["id"] == mid)
    assert novo["proprio"] and novo["tecnica"] == "VMAT"
    r = _ok(c.post(f"/api/{sid}/modelo_plano", json={"modelo": mid, "rotulo": "TPLVM2", "dose_total": 40, "fracoes": 20}))
    objs = {o["estrutura"]: o for o in r["modelo_aplicado"]["objetivos"]}
    assert objs["PTV_fantoma"]["dose_gy"] == 40.0 and objs[corpo]["dose_gy"] == 20.0          # 50% da prescrição
    assert r["modelo_aplicado"]["opcoes_inverso"] == {"vm-het": "6"}
    # apagar: o da clínica some de vez; o de fábrica some da lista e volta em restaurar
    ids = [m["id"] for m in _ok(c.delete(f"/api/modelos_plano/{mid}"))]
    assert mid not in ids
    ids = [m["id"] for m in _ok(c.delete("/api/modelos_plano/arranjo_appa"))]
    assert "arranjo_appa" not in ids and "arranjo_caixa4" in ids
    assert c.post(f"/api/{sid}/modelo_plano", json={"modelo": "arranjo_appa", "rotulo": "X"}).status_code == 400
    assert "arranjo_appa" in [m["id"] for m in _ok(c.post("/api/modelos_plano/restaurar", json={}))]
    assert c.delete("/api/modelos_plano/nao_existe").status_code == 400


def test_renomear_e_trocar_cor_da_estrutura(cli):
    """Nome e cor pela janela da estrutura; o nome novo vai para o plano; aprovada não muda. SRS-CON-061."""
    c, sid, _ = cli
    from tps.app.servidor import SESSOES
    s = SESSOES[sid]
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "REN", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    r = _ok(c.post(f"/api/{sid}/estrutura/PTV_fantoma/editar", json={"nome": "PTV50", "cor": "#ff8000"}))
    e = next(x for x in r["estruturas"] if x["nome"] == "PTV50")
    assert list(e["cor"]) == [255, 128, 0] and not any(x["nome"] == "PTV_fantoma" for x in r["estruturas"])
    assert r["plano"]["prescricao"]["estrutura_alvo"] == "PTV50"
    outra = next(x["nome"] for x in r["estruturas"] if x["nome"] != "PTV50")
    assert c.post(f"/api/{sid}/estrutura/PTV50/editar", json={"nome": outra}).status_code == 400       # nome em uso
    assert c.post(f"/api/{sid}/estrutura/nao_existe/editar", json={"cor": "#000000"}).status_code == 400
    s.estruturas_aprovadas = {"nomes": ["PTV50"], "por": "x", "quando": "agora"}
    try:
        assert c.post(f"/api/{sid}/estrutura/PTV50/editar", json={"nome": "X"}).status_code == 400
    finally:
        s.estruturas_aprovadas = None
    _ok(c.post(f"/api/{sid}/estrutura/PTV50/editar", json={"nome": "PTV_fantoma"}))                    # volta
