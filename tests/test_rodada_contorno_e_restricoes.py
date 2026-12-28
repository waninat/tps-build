"""Rodada de 28/12: pincel que evita estrutura / para na borda / preenche, lâminas selecionadas ajustadas a uma
estrutura, conjuntos de restrições por sítio e fracionamento."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from tps import fantoma, paths


@pytest.fixture(scope="module")
def cli(tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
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
    return c, caso


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def _sessao(caso):
    from tps.app.sessao import Sessao
    s = Sessao()
    s.carregar_ct(str(caso), voxel_mm=4.0)
    s.definir_maquina("radioserra_precise")
    return s


def _mascara_ct(s, nome, k):
    from tps.planejamento import contorno as K
    cx, cy, cz = s.ct.axes()
    tol = float(s.ct.spacing[2]) / 2 + 0.01
    return K.mascara_de_poligonos(K.poligonos_do_corte(s.estruturas[nome].contornos, float(cz[k]), tol), cx, cy)


def test_pincel_evita_estrutura_preenche_e_para_na_borda(cli):
    _, caso = cli
    s = _sessao(caso)
    cx, cy, cz = s.ct.axes()
    k = len(cz) // 2
    osso = _mascara_ct(s, "Osso_inserto", k)
    assert osso.any()
    jj, ii = np.nonzero(osso)
    centro = [float(cx[ii].mean()), float(cy[jj].mean())]
    raio = float(max(np.ptp(cx[ii]), np.ptp(cy[jj])) / 2 + 12)
    # 1) evitar: um disco grande em cima do osso não entra nele
    s.nova_estrutura("EV", "ORGAN")
    s.editar_contorno("EV", k, "pincel", [centro], raio_mm=raio, evitar=["Osso_inserto"])
    ev = _mascara_ct(s, "EV", k)
    assert ev.sum() > 20 and (ev & osso).sum() <= 0.05 * osso.sum()          # só a borda de meio pixel
    # 2) borda: o mesmo disco, parando na borda da imagem, fica só no osso (HU bem diferente da água em volta)
    s.nova_estrutura("BD", "ORGAN")
    s.editar_contorno("BD", k, "pincel", [centro], raio_mm=raio, borda_hu=150)
    bd = _mascara_ct(s, "BD", k)
    assert bd.sum() > 0.8 * osso.sum() and (bd & ~osso).sum() < 0.15 * osso.sum()
    # sem a borda, o disco inteiro
    s.nova_estrutura("LIV", "ORGAN")
    s.editar_contorno("LIV", k, "pincel", [centro], raio_mm=raio)
    assert _mascara_ct(s, "LIV", k).sum() > 1.5 * bd.sum()
    # 3) preencher: um anel desenhado com Ctrl fica cheio; sem Ctrl fica oco
    th = np.linspace(0, 2 * np.pi, 60)
    anel = [[centro[0] + 25 * np.cos(a), centro[1] + 25 * np.sin(a)] for a in th]
    s.nova_estrutura("OCO", "ORGAN")
    s.editar_contorno("OCO", k, "pincel", anel, raio_mm=3)
    oco = _mascara_ct(s, "OCO", k)
    s.nova_estrutura("CHEIO", "ORGAN")
    s.editar_contorno("CHEIO", k, "pincel", anel, raio_mm=3, preencher=True)
    cheio = _mascara_ct(s, "CHEIO", k)
    jc, ic = int(np.argmin(abs(cy - centro[1]))), int(np.argmin(abs(cx - centro[0])))
    assert not oco[jc, ic] and cheio[jc, ic] and cheio.sum() > 2 * oco.sum()
    # o preenchimento também respeita o que é para evitar
    s.nova_estrutura("CHEIO2", "ORGAN")
    s.editar_contorno("CHEIO2", k, "pincel", anel, raio_mm=3, preencher=True, evitar=["Osso_inserto"])
    c2 = _mascara_ct(s, "CHEIO2", k)
    assert (c2 & osso).sum() <= 0.05 * osso.sum() and c2.sum() < cheio.sum()


def test_laminas_selecionadas_ajustadas_a_estrutura(cli):
    c, caso = cli
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(caso)}))
    sid = s["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "LAM", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    s = _ok(c.post(f"/api/{sid}/campo", json={"gantry": 0, "alvo": "PTV_fantoma", "margem": 0}))
    justo = s["plano"]["campos"][0]
    nome = justo["nome"]
    abertos = [i for i in range(len(justo["mlc_a"])) if justo["mlc_b"][i] - justo["mlc_a"][i] > 10]
    # abre tudo 15 mm e pede de volta só três lâminas do banco A, com 5 mm de margem
    lam = [{"par": i, "banco": b, "pos": (justo["mlc_a"][i] - 15 if b == "a" else justo["mlc_b"][i] + 15)} for i in abertos for b in "ab"]
    aberto = _ok(c.post(f"/api/{sid}/campo/{nome}/lamina", json={"laminas": lam}))["plano"]["campos"][0]
    sel = abertos[1:4]
    r = _ok(c.post(f"/api/{sid}/campo/{nome}/lamina", json={"laminas": [{"par": i, "banco": "a"} for i in sel],
                                                           "ajustar_a": "PTV_fantoma", "margem": 5}))
    assert r["ajuste_laminas"]["laminas"] == 3 and r["ajuste_laminas"]["alvo"] == "PTV_fantoma"
    novo = r["plano"]["campos"][0]
    for i in range(len(novo["mlc_a"])):
        if i in sel:
            assert abs(novo["mlc_a"][i] - (justo["mlc_a"][i] - 5)) <= 2.6         # borda do alvo − 5 mm (grade de 3 mm)
        else:
            assert novo["mlc_a"][i] == aberto["mlc_a"][i]
        assert novo["mlc_b"][i] == aberto["mlc_b"][i]                              # o banco B não foi selecionado
    assert novo["jaw_y"] == aberto["jaw_y"]
    # protegendo o osso (com prioridade para a proteção), as lâminas selecionadas não ficam mais abertas
    r2 = _ok(c.post(f"/api/{sid}/campo/{nome}/lamina", json={"laminas": [{"par": i, "banco": b} for i in abertos for b in "ab"],
                                                            "ajustar_a": "PTV_fantoma", "margem": 5, "proteger": "Osso_inserto",
                                                            "margem_protecao": 2}))
    p = r2["plano"]["campos"][0]
    area = lambda cp: sum(cp["mlc_b"][i] - cp["mlc_a"][i] for i in abertos)        # noqa: E731
    assert area(p) <= area(novo) + 1e-6
    assert c.post(f"/api/{sid}/campo/{nome}/lamina", json={"laminas": [{"par": 1, "banco": "a"}], "ajustar_a": "NAO_EXISTE"}).status_code == 400


def test_conjuntos_de_restricoes_por_fracionamento(cli):
    from tps.planejamento import restricoes as R
    ids = {c["id"] for c in R.conjuntos()}
    assert {"mama_40gy_15fx", "mama_26gy_5fx", "prostata_60gy_20fx", "prostata_36gy25_5fx"} <= ids
    sug = R.sugerir(26.0, 5, texto="PTV_MAMA_E")
    assert sug[0]["id"] == "mama_26gy_5fx" and sug[0]["sugerido"] and sug[0]["combina"]
    sug = R.sugerir(60.0, 20, sitio="Pelve")
    assert sug[0]["id"] == "prostata_60gy_20fx" and sug[0]["sugerido"]
    sug = R.sugerir(50.0, 25, sitio="Pelve")
    assert not any(c["combina"] for c in sug) and not any(c.get("sugerido") for c in sug)
    # avaliação com o conjunto: pulmão do lado do alvo, métricas do protocolo, aviso se o fracionamento não é o dele
    prot = R.carregar_conjunto("mama_26gy_5fx")
    rng = np.random.default_rng(0)
    doses = {"PTV_MAMA_E": np.full(1000, 26.0), "Pulmao_E": np.r_[np.full(100, 9.0), np.zeros(900)],
             "Pulmao_D": np.full(1000, 9.0), "Coracao": np.r_[np.full(40, 7.5), np.full(960, 0.5)]}
    av = R.avaliar(doses, 0.064, 26.0, 5, "PTV_MAMA_E", protocolo=prot, lados={"Lung_Ipsi": "Lung_L"}).json()
    por = {(r["estrutura"], r["metrica"]): r for r in av["resultados"]}
    assert por[("Pulmao_E", "V8Gy")]["ok"] and por[("Pulmao_E", "V8Gy")]["valor"] == 10.0 and "ipsilateral" in por[("Pulmao_E", "V8Gy")]["obs"]
    assert ("Pulmao_D", "V8Gy") not in por                                     # o contralateral não entra no limite
    assert por[("Coracao", "V7Gy")]["ok"] and por[("Coracao", "V1.5Gy")]["ok"]
    assert por[("PTV_MAMA_E", "Dmax")]["valor"] == 100.0 and not av["avisos"]
    av2 = R.avaliar(doses, 0.064, 50.0, 25, "PTV_MAMA_E", protocolo=prot, lados={"Lung_Ipsi": "Lung_L"}).json()
    assert any("outro fracionamento" in a for a in av2["avisos"])
    # no plano: associa, aparece no resumo, não muda o hash do tratamento, e volta ao da clínica
    c, caso = cli
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(caso)}))
    sid = s["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "SBRT", "dose_total": 36.25, "fracoes": 5, "alvo": "PTV_fantoma"}))
    lista = _ok(c.get(f"/api/{sid}/restricoes/conjuntos"))
    assert lista["atual"] is None and lista["conjuntos"][0]["id"] == "prostata_36gy25_5fx" and lista["conjuntos"][0]["combina"]
    r = _ok(c.post(f"/api/{sid}/restricoes/conjunto", json={"id": "prostata_36gy25_5fx"}))
    assert r["plano"]["protocolo_restricoes"] == "prostata_36gy25_5fx"
    assert c.post(f"/api/{sid}/restricoes/conjunto", json={"id": "nao_existe"}).status_code == 400
    _ok(c.post(f"/api/{sid}/campo", json={"gantry": 0, "alvo": "PTV_fantoma", "margem": 8}))
    r = _ok(c.post(f"/api/{sid}/calcular", json={}))
    rr = r["resultado"]["restricoes"]
    assert rr["conjunto"] == "prostata_36gy25_5fx" and "PACE-B" in rr["protocolo"]
    assert any(q["metrica"] == "V100%" for q in rr["resultados"])
    r = _ok(c.post(f"/api/{sid}/restricoes/conjunto", json={"id": None}))
    assert r["plano"]["protocolo_restricoes"] is None and r["resultado"]["restricoes"]["conjunto"] is None
