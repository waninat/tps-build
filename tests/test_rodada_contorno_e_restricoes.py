"""Rodada de 28/12: pincel que evita estrutura / para na borda / preenche, lâminas selecionadas ajustadas a uma
estrutura, conjuntos de restrições por sítio e fracionamento."""
import os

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
    # consulta de dose: volume que recebe uma dose (Gy ou % da prescrição) e dose num volume (cc ou %)
    est = r["resultado"]["estatisticas"]["PTV_fantoma"]
    q = _ok(c.post(f"/api/{sid}/dose/consulta", json={"itens": [
        {"estrutura": "PTV_fantoma", "tipo": "D", "valor": 95, "unidade": "pct"},
        {"estrutura": "PTV_fantoma", "tipo": "V", "valor": 100, "unidade": "pct"},
        {"estrutura": "PTV_fantoma", "tipo": "V", "valor": 36.25, "unidade": "gy"},
        {"estrutura": "PTV_fantoma", "tipo": "V", "valor": 0, "unidade": "gy"},
        {"estrutura": "PTV_fantoma", "tipo": "D", "valor": 1.2, "unidade": "cc"},
        {"estrutura": "PTV_fantoma", "tipo": "D", "valor": 1e6, "unidade": "cc"},
        {"estrutura": "nao_existe", "tipo": "V", "valor": 5, "unidade": "gy"}]}))
    d95, v100, v100gy, v0, d12, grande, falta = q["itens"]
    assert abs(d95["dose_gy"] - est["D95"]) < 0.02 and abs(d95["dose_pct"] - 100 * d95["dose_gy"] / 36.25) < 0.1
    assert v100["volume_pct"] == v100gy["volume_pct"] and v100["dose_gy"] == 36.25 and 0 < v100["volume_pct"] < 100
    assert abs(v100["volume_cc"] - v100["volume_pct"] / 100 * v100["volume_total_cc"]) < 0.02
    assert v0["volume_pct"] == 100.0 and abs(v0["volume_cc"] - v0["volume_total_cc"]) < 0.01
    assert est["D95"] < d12["dose_gy"] <= est["Dmax"] and d12["volume_cc"] == 1.2
    assert "erro" in grande and "erro" in falta


def test_reducao_de_artefato_metalico(cli, tmp_path):
    """NMAR numa imagem sintética com duas hastes de metal e artefato simulado no sinograma; e o caminho pela sessão:
    grava ao lado da TC, reaplica ao reabrir, desfaz."""
    import shutil

    from scipy import ndimage

    from tps.imaging import mar as M
    n = 192
    yy, xx = np.mgrid[:n, :n]
    c = (n - 1) / 2
    hu = np.full((n, n), -1000.0, np.float32)
    corpo = ((xx - c) / 75) ** 2 + ((yy - c) / 52) ** 2 <= 1
    hu[corpo] = 30
    hu[((xx - c) / 10) ** 2 + ((yy - c - 26) / 10) ** 2 <= 1] = 700
    metal = np.zeros((n, n), bool)
    for sx in (-1, 1):
        metal |= ((xx - c - sx * 45) / 5) ** 2 + ((yy - c) / 5) ** 2 <= 1
    verdade = hu.copy()
    verdade[metal] = 3071
    mu = np.clip((verdade + 1000) / 1000, 0, None)
    mu[metal] = 9.0
    cos, sen = M._angulos(n)
    nd = int(np.ceil(n * np.sqrt(2))) + 2
    p = M._radon(mu.astype(np.float32), cos, sen, nd)
    # a reprojeção seguida da retroprojeção filtrada devolve a imagem (escala certa)
    ida_volta = M._retroprojetar(M._filtrar(p), cos, sen, n)
    longe = corpo & ~ndimage.binary_dilation(metal, iterations=8)
    assert np.abs(ida_volta - mu)[longe].mean() < 0.05
    pm = M._radon(metal.astype(np.float32), cos, sen, nd)
    p_art = np.where(pm > 0, np.minimum(p - 0.035 * pm ** 2, p.max() * 0.55), p)
    art = mu + M._retroprojetar(M._filtrar((p_art - p).astype(np.float32)), cos, sen, n)
    hu_art = np.clip(art * 1000 - 1000, -1024, 3071).astype(np.float32)
    hu_art[metal] = 3071
    fora = corpo & ~ndimage.binary_dilation(metal, iterations=3)
    antes = np.abs(hu_art - verdade)[fora].mean()
    m3 = M.mascara_do_metal(hu_art[None], 2500)[0]
    assert (m3 & metal).sum() == metal.sum() and not (m3 & ~ndimage.binary_dilation(metal, iterations=4)).any()
    # brilho encostado na borda do campo de reconstrução (braço truncado) não é metal; e os grupos ao longo de z
    vol = np.full((12, n, n), -1000.0, np.float32)
    vol[2:5, 90:96, 90:96] = 3071
    vol[9, 100:104, 100:104] = 3071
    vol[6, 94:98, 2:5] = 3071                                       # na borda do campo
    mm = M.mascara_do_metal(vol, 2500)
    assert not mm[6].any() and mm[2].sum() == 36
    assert [(g["de"], g["ate"]) for g in M.grupos_de_metal(mm, folga=3)] == [(2, 4), (9, 9)]
    assert [(g["de"], g["ate"]) for g in M.grupos_de_metal(mm, folga=4)] == [(2, 9)]
    cor = M.corrigir_corte(hu_art, m3)
    depois = np.abs(cor - verdade)[fora].mean()
    assert antes > 40 and depois < 0.35 * antes                     # o artefato cai para menos de um terço
    miolo = ndimage.binary_erosion(metal, iterations=2)             # o miolo do metal fica como estava;
    assert np.array_equal(cor[miolo], hu_art[miolo])                # a borda ganha média de volume, mas segue metal
    assert cor[metal].min() > 1500
    assert np.allclose(M.corrigir_corte(verdade * 0 + 30, np.zeros((n, n), bool)), 30)   # sem metal, nada muda
    # pela sessão, numa cópia do fantoma com "metal" posto em 3 cortes
    import pydicom
    _, caso = cli
    pasta = tmp_path / "metal"
    shutil.copytree(caso, pasta)
    arqs = sorted(f for f in pasta.iterdir() if f.name.startswith("CT"))
    for f in arqs[len(arqs) // 2 - 1:len(arqs) // 2 + 2]:
        ds = pydicom.dcmread(str(f))
        a = ds.pixel_array.copy()
        cj, ci = a.shape[0] // 2, a.shape[1] // 2
        a[cj - 1:cj + 2, ci - 8:ci - 5] = int((3000 - float(ds.RescaleIntercept)) / float(ds.RescaleSlope))
        ds.PixelData = a.astype(a.dtype).tobytes()
        ds.save_as(str(f))
    s = _sessao(pasta)
    info = s.metal_na_tc(2500)
    assert info["cortes"] == 3 and info["aplicada"] is None
    assert len(info["grupos"]) == 1 and info["grupos"][0]["cortes"] == 3 and info["grupos"][0]["indices"] == info["indices"]
    with pytest.raises(Exception, match="escolhidos"):
        s.reduzir_artefato_metal(2500, cortes=[0, 1])
    orig = s.ct.hu.copy()
    eta0 = s.grade.eta.copy()
    r = s.reduzir_artefato_metal(2500)
    assert r["mar"]["cortes"] == 3 and r["ct"]["mar"]["cortes"] == 3 and (pasta / "mar_tps.npz").exists()
    ks = info["indices"]
    outros = [k for k in range(orig.shape[0]) if k not in ks]
    assert np.array_equal(s.ct.hu[outros], orig[outros])            # só os cortes com metal mudam
    assert s.grade.eta.shape == eta0.shape
    with pytest.raises(Exception, match="já foi aplicada"):
        s.reduzir_artefato_metal(2500)
    s2 = _sessao(pasta)                                             # reabrindo: a correção volta
    assert s2.mar_info["cortes"] == 3 and np.array_equal(s2.ct.hu, s.ct.hu)
    s2.desfazer_artefato_metal()
    assert s2.mar_info is None and np.array_equal(s2.ct.hu, orig) and not (pasta / "mar_tps.npz").exists()
    s2.novo_plano("P", 50, 25, "PTV_fantoma")
    with pytest.raises(Exception, match="antes de criar o plano"):
        s2.reduzir_artefato_metal(2500)


def test_acesso_pela_rede_e_historico(cli):
    from fastapi.testclient import TestClient

    from tps.app import servidor
    c, caso = cli
    r = _ok(c.get("/api/rede"))
    assert _ok(c.get("/api/rede/firewall")) == {"firewall": None, "windows": False} or os.name == "nt"
    assert r["configurado"] is False and r["servindo_na_rede"] is False and servidor.host_do_servidor() == "127.0.0.1"
    assert c.post("/api/rede", json={"ativo": True, "porta": 8770, "senha": "errada"}).status_code in (400, 401, 403)
    r = _ok(c.post("/api/rede", json={"ativo": True, "porta": 8790, "senha": "senha-forte-1"}))
    assert r["configurado"] and r["porta_configurada"] == 8790 and r["reiniciar"]
    assert servidor.host_do_servidor() == "0.0.0.0" and servidor.config_rede() == {"ativo": True, "porta": 8790}
    # de outro computador: entra com login, mas não configura o primeiro usuário nem muda o acesso pela rede
    fora = TestClient(servidor.app, raise_server_exceptions=False, client=("192.168.0.50", 50000))
    assert fora.post("/api/configurar", json={"login": "x", "nome": "X", "senha": "senha-forte-9"}).status_code in (401, 403)
    tok = _ok(fora.post("/api/login", json={"login": "fisico.teste", "senha": "senha-forte-1"}))["token"]
    fora.headers["X-Token"] = tok
    assert fora.get("/api/rede").status_code == 200
    assert fora.post("/api/rede", json={"ativo": False, "senha": "senha-forte-1"}).status_code in (401, 403)
    _ok(c.post("/api/rede", json={"ativo": False, "porta": 8770, "senha": "senha-forte-1"}))
    assert servidor.host_do_servidor() == "127.0.0.1" and servidor.host_do_servidor(True) == "0.0.0.0"
    # histórico: o plano e a imagem, cada um com o que é seu
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(caso)}))
    sid = s["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "HIST1", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    _ok(c.post(f"/api/{sid}/campo", json={"gantry": 0, "alvo": "PTV_fantoma", "margem": 8}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "HIST2", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    _ok(c.post(f"/api/{sid}/campo", json={"gantry": 90, "alvo": "PTV_fantoma", "margem": 8}))
    _ok(c.post(f"/api/{sid}/contorno/nova", json={"nome": "NOVA_H", "tipo": "ORGAN"}))
    h1 = _ok(c.get(f"/api/{sid}/historico", params={"plano": "HIST1"}))
    assert h1["tipo"] == "plano" and h1["criado"]["acao"] == "plano_criado" and h1["criado"]["usuario"] == "Físico Teste"
    assert [x["acao"] for x in h1["itens"]] == ["campo_salvo", "plano_criado"] and h1["ultima_edicao"]["acao"] == "campo_salvo"
    assert h1["aprovado"] is None
    h2 = _ok(c.get(f"/api/{sid}/historico", params={"plano": "HIST2"}))
    assert [x["acao"] for x in h2["itens"]] == ["campo_salvo", "plano_criado"]
    hi = _ok(c.get(f"/api/{sid}/historico", params={"pasta": str(caso)}))
    acoes = [x["acao"] for x in hi["itens"]]
    assert hi["tipo"] == "imagem" and "caso_aberto" in acoes and "contorno_nova" in acoes and "plano_criado" not in acoes
    assert hi["ultima_edicao"]["acao"] == "contorno_nova" and hi["itens"][0]["texto"] == "criou estrutura"


def test_avaliacao_do_firewall():
    """O diagnóstico do firewall a partir do que o Windows informa (função pura)."""
    from tps.app.servidor import avaliar_firewall
    exe = r"C:\Program Files\TPS\TPS.exe"
    regra = {"nome": "TPS", "ligada": "True", "acao": "Allow", "perfis": "Private, Domain", "programa": exe, "porta": "Any"}
    fw = [{"perfil": p, "ligado": "True"} for p in ("Domain", "Private", "Public")]
    # rede Pública com a regra só em privada/domínio (o instalador até a 0.9.25): não liberado
    r = avaliar_firewall({"perfis": {"categoria": "Public"}, "regras": regra, "firewall": fw}, exe, 8770)
    assert not r["liberado"] and "Pública" in r["problemas"][0] and r["redes"] == ["Pública"]
    # rede privada com a mesma regra: liberado
    assert avaliar_firewall({"perfis": [{"categoria": "Private"}], "regras": [regra], "firewall": fw}, exe, 8770)["liberado"]
    # regra em todos os perfis: liberado na Pública; regra de outro programa não conta
    assert avaliar_firewall({"perfis": [{"categoria": "Public"}], "regras": [dict(regra, perfis="Any")], "firewall": fw}, exe, 8770)["liberado"]
    assert not avaliar_firewall({"perfis": [{"categoria": "Public"}], "regras": [dict(regra, perfis="Any", programa=r"C:\outro.exe")],
                                 "firewall": fw}, exe, 8770)["liberado"]
    # regra de bloqueio do Windows (alguém clicou "Cancelar" no aviso): problema, mesmo com a de liberar
    r = avaliar_firewall({"perfis": [{"categoria": "Private"}], "regras": [regra, dict(regra, nome="TPS.exe", acao="Block")],
                          "firewall": fw}, exe, 8770)
    assert not r["liberado"] and "BLOQUEANDO" in r["problemas"][0]
    # firewall desligado no perfil: passa sem regra
    assert avaliar_firewall({"perfis": [{"categoria": "Public"}], "regras": [],
                             "firewall": [{"perfil": "Public", "ligado": "False"}]}, exe, 8770)["liberado"]
