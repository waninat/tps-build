"""Rodada de dezembro: DRR na resolução do CT, rasterização por varredura, salvar como / renomear com arquivo,
várias lâminas de uma vez, TC estendida e relatórios com a isodose de prescrição de cada alvo."""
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
    return c, caso, home


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def test_varredura_igual_ao_teste_ponto_a_ponto():
    from matplotlib.path import Path

    from tps import raster as R
    rng = np.random.default_rng(3)
    x = np.arange(-120, 120, 0.9765625)
    y = np.arange(-90, 150, 0.9765625)
    X, Y = np.meshgrid(x, y)
    pts = np.c_[X.ravel(), Y.ravel()]
    for k in range(8):
        n = int(rng.integers(4, 200))
        th = np.sort(rng.uniform(0, 2 * np.pi, n))
        r = rng.uniform(15, 85, n)
        c = np.c_[r * np.cos(th) + 5, r * np.sin(th) + 30]
        if k % 3 == 0:
            c = c[rng.permutation(n)]                     # polígono que se cruza: regra par-ímpar
        ref = Path(c).contains_points(pts).reshape(X.shape)
        m = np.zeros(X.shape, bool)
        R.xor_poligono(m, c, x, y)
        assert (m != ref).sum() <= 2                      # só empates exatos na borda poderiam diferir


def test_drr_enxerga_osso_e_ignora_o_que_esta_fora_do_corpo():
    from types import SimpleNamespace

    from tps.app.drr import drr, volume_de_atenuacao
    hu = np.full((40, 80, 80), -1000.0, np.float32)
    zz, yy, xx = np.mgrid[:40, :80, :80]
    corpo = (xx - 40) ** 2 + (yy - 40) ** 2 < 30 ** 2
    hu[corpo] = 0.0
    osso = (xx - 40) ** 2 + (yy - 40) ** 2 < 5 ** 2
    hu[osso] = 900.0
    hu[:, 75:, :] = 200.0                                 # “mesa” fora do corpo
    ct = SimpleNamespace(hu=hu, origin=np.array([-80.0, -80.0, -60.0]), spacing=np.array([2.0, 2.0, 3.0]))
    campo = SimpleNamespace(gantry=0.0, colimador=0.0, mesa=0.0, isocentro_mm=(0.0, 0.0, 0.0))
    mu = volume_de_atenuacao(hu, corpo)
    assert mu[0, 78, 40] == 0.0 and mu[20, 40, 40] > 2.0 * mu[20, 40, 60] > 0
    img = drr(ct, campo, 100.0, n=200, mu=mu)
    assert img.shape == (200, 200) and 0.0 <= img.min() and img.max() <= 1.0
    meio = img[100]
    assert meio[100] > meio[130] + 0.15                   # a coluna de osso aparece mais clara que o tecido ao lado
    assert img[100, 5] == 0.0                             # fora do paciente: preto


def test_salvar_como_renomear_e_varias_laminas(cli):
    c, caso, home = cli
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(caso)}))
    sid = s["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "BASE", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    s = _ok(c.post(f"/api/{sid}/campo", json={"gantry": 0, "alvo": "PTV_fantoma", "margem": 8}))
    campo = s["plano"]["campos"][0]
    # várias lâminas juntas: o mesmo deslocamento em todas
    pares = [i for i in range(len(campo["mlc_a"])) if campo["mlc_b"][i] - campo["mlc_a"][i] > 10][:3]
    assert len(pares) == 3
    lam = [{"par": i, "banco": "a", "pos": campo["mlc_a"][i] - 6.0} for i in pares]
    s = _ok(c.post(f"/api/{sid}/campo/{campo['nome']}/lamina", json={"laminas": lam}))
    novo = s["plano"]["campos"][0]
    for i in pares:
        assert abs(novo["mlc_a"][i] - (campo["mlc_a"][i] - 6.0)) < 0.26
    assert c.post(f"/api/{sid}/campo/{campo['nome']}/lamina", json={"laminas": [{"par": 999, "banco": "a", "pos": 0}]}).status_code == 400
    # salvar como: a cópia fica gravada e vira o plano atual; o original continua na sessão
    _ok(c.post(f"/api/{sid}/salvar"))
    home = paths.home()                                   # cada teste tem a sua pasta de dados (conftest)
    s = _ok(c.post(f"/api/{sid}/plano/copiar", json={"rotulo": "COPIA", "salvar": True}))
    assert s["plano"]["rotulo"] == "COPIA" and s["plano"]["estado"] == "RASCUNHO"
    pid = s["paciente"]["id"] or "sem_id"
    assert (home / "planos" / f"{pid}_COPIA.json").exists() and (home / "planos" / f"{pid}_BASE.json").exists()
    # renomear: o arquivo acompanha o nome novo e o antigo vai para a lixeira
    s = _ok(c.post(f"/api/{sid}/plano/renomear", json={"rotulo": "FINAL"}))
    assert s["plano"]["rotulo"] == "FINAL"
    assert (home / "planos" / f"{pid}_FINAL.json").exists() and not (home / "planos" / f"{pid}_COPIA.json").exists()
    assert list((home / "planos" / "lixeira").glob(f"{pid}_COPIA_*.json"))
    rotulos = {p["rotulo"] for p in _ok(c.get("/api/planos")) if p.get("paciente_id", pid) == pid}
    assert "FINAL" in rotulos and "COPIA" not in rotulos
    # DRR e check film continuam saindo
    r = c.get(f"/api/{sid}/drr/{campo['nome']}.png")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    r = c.get(f"/api/{sid}/checkfilm.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"


def test_estender_a_tc(cli, tmp_path):
    import shutil

    c, caso, home = cli
    pasta = tmp_path / "caso_ext"
    shutil.copytree(caso, pasta)
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(pasta), "voxel_mm": 4.0}))
    sid = s["id"]
    n0, z0, z1 = s["ct"]["z"][2], s["ct"]["z"][0], s["ct"]["z"][1]
    dz = (z1 - z0) / (n0 - 1)
    ext = next(e for e in s["estruturas"] if e["tipo"].upper() == "EXTERNAL")
    assert c.post(f"/api/{sid}/ct/estender", json={"cabeca": 0, "pes": 0}).status_code == 400
    s = _ok(c.post(f"/api/{sid}/ct/estender", json={"cabeca": 4, "pes": 6}))
    assert s["ct"]["z"][2] == n0 + 10
    assert abs(s["ct"]["z"][0] - (z0 - 6 * dz)) < 1e-3 and abs(s["ct"]["z"][1] - (z1 + 4 * dz)) < 1e-3
    ext2 = next(e for e in s["estruturas"] if e["nome"] == ext["nome"])
    assert ext2["volume_cc"] > ext["volume_cc"] * 1.02     # o externo foi junto
    from tps.imaging.ct import MARCA_ESTENDIDO, read_ct_series
    ct = read_ct_series(pasta)
    assert ct.hu.shape[0] == n0 + 10
    assert np.array_equal(ct.hu[0], ct.hu[6]) and np.array_equal(ct.hu[-1], ct.hu[-5])
    import pydicom
    marcados = [f for f in pasta.iterdir() if f.name.startswith("CT_estendido_")]
    assert len(marcados) == 10 and pydicom.dcmread(str(marcados[0]), stop_before_pixels=True).ImageComments == MARCA_ESTENDIDO
    # reabrindo, o externo do RTSTRUCT acompanha os cortes novos
    s2 = _ok(c.post("/api/caso/ct", json={"pasta": str(pasta), "voxel_mm": 4.0}))
    e3 = next(e for e in s2["estruturas"] if e["nome"] == ext["nome"])
    assert abs(e3["volume_cc"] - ext2["volume_cc"]) < 0.01 * ext2["volume_cc"]
    # com plano aberto, recusa
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "P", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    r = c.post(f"/api/{sid}/ct/estender", json={"cabeca": 1})
    assert r.status_code == 400 and "antes de criar o plano" in r.json()["erro"]


def test_relatorios_com_dois_alvos(cli):
    c, caso, home = cli
    from tps.app.relatorio_pdf import alvos_com_dose, relatorio_medico_pdf, relatorio_pdf
    from tps.app.sessao import Sessao
    s = Sessao()
    s.carregar_ct(str(caso), voxel_mm=5.0)
    s.definir_maquina("radioserra_precise")
    s.editar_estrutura("PTV_fantoma", "PTV50")
    s.criar_estrutura("PTV45", "composta", "", itens=[{"estrutura": "PTV50", "op": "add", "margens": {
        "superior": 30, "inferior": 0, "esquerda": 10, "direita": 10, "anterior": 8, "posterior": 8}}])
    s.novo_plano("DOIS", 50, 25, "PTV50")
    for g in (0, 90, 180, 270):
        s.salvar_campo({"gantry": g, "modo": "conformado", "alvo": "PTV45", "margem": 7})
    s.calcular({"algoritmo": "CCC"})
    alvos = alvos_com_dose(s)
    assert [(n, round(d)) for n, d in alvos] == [("PTV50", 50), ("PTV45", 45)]
    fis = relatorio_pdf(s, {"nome": "Físico Teste"})
    med = relatorio_medico_pdf(s, {"nome": "Físico Teste"})
    assert fis[:4] == b"%PDF" and med[:4] == b"%PDF"
    import re
    assert len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", med)) == 1      # o do médico cabe em uma página
    try:                                                    # a ordem das seções, quando há leitor de PDF
        from pypdf import PdfReader
    except ImportError:
        return
    import io
    assert len(PdfReader(io.BytesIO(med)).pages) == 1
    txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(fis)).pages)
    assert "NÃO APROVADO" in txt.upper() and "Cobertura dos alvos" in txt
    assert txt.index("Conferência independente") > txt.index("Cobertura dos alvos")

def _nifti_de_rotulos(arq, vol_zyx, x, y, z, nomes):
    """Volume de rótulos como o TotalSegmentator grava: uint8, RAS, tabela de nomes em XML na extensão."""
    import gzip
    import struct
    nz, ny, nx = vol_zyx.shape
    dx, dy, dz = x[1] - x[0], y[1] - y[0], z[1] - z[0]
    xml = "<CaretExtension><LabelTable>" + "".join(
        f'<Label Key="{k}" Red="1" Green="0" Blue="0" Alpha="1"><![CDATA[{n}]]></Label>\n' for k, n in nomes.items()) \
        + "</LabelTable></CaretExtension>"
    corpo_ext = xml.encode()
    tam = 8 + len(corpo_ext)
    tam += (-tam) % 16
    ext = struct.pack("<2i", tam, 0) + corpo_ext.ljust(tam - 8, b" ")
    h = bytearray(348)
    struct.pack_into("<i", h, 0, 348)
    struct.pack_into("<8h", h, 40, 3, nx, ny, nz, 1, 1, 1, 1)
    struct.pack_into("<h", h, 70, 2)
    struct.pack_into("<h", h, 72, 8)
    struct.pack_into("<f", h, 108, float(352 + len(ext)))
    struct.pack_into("<2h", h, 252, 0, 1)
    struct.pack_into("<4f", h, 280, -dx, 0, 0, -x[0])
    struct.pack_into("<4f", h, 296, 0, -dy, 0, -y[0])
    struct.pack_into("<4f", h, 312, 0, 0, dz, z[0])
    h[344:348] = b"n+1\0"
    with gzip.open(arq, "wb") as f:
        f.write(bytes(h) + b"\x01\x00\x00\x00" + ext + vol_zyx.astype(np.uint8).tobytes())


def test_volume_de_rotulos_vira_contornos_no_lugar_certo(tmp_path):
    from tps.ia import segmentacao as IA
    from tps.planejamento.contorno import mascara_de_poligonos
    x = -60.0 + 1.5 * np.arange(80)
    y = -200.0 + 1.5 * np.arange(70)
    z = 10.0 + 3.0 * np.arange(12)
    vol = np.zeros((12, 70, 80), np.uint8)
    vol[3:9, 20:40, 10:30] = 51                           # "heart": x de −45 a −16,5; y de −170 a −141,5
    vol[2:5, 50:60, 60:75] = 79                           # "spinal_cord"
    arq = tmp_path / "rot.nii.gz"
    _nifti_de_rotulos(arq, vol, x, y, z, {51: "heart", 79: "spinal_cord", 5: "liver"})
    v2, xs, ys, zs, nomes = IA.ler_rotulos(arq)
    assert np.array_equal(v2, vol) and np.allclose(xs, x) and np.allclose(ys, y) and np.allclose(zs, z)
    assert nomes == {51: "heart", 79: "spinal_cord", 5: "liver"}
    cont = IA.contornos_de_rotulos(arq, ["heart", "liver"])
    assert set(cont) == {"heart"}                          # medula não foi pedida; fígado está vazio
    zc = sorted({float(c[0, 2]) for c in cont["heart"]})
    assert zc == [float(v) for v in z[3:9]]
    m = mascara_de_poligonos([c for c in cont["heart"] if c[0, 2] == z[5]], x, y)
    assert np.array_equal(m, vol[5] == 51)                 # o contorno devolve exatamente a máscara da rede
    # sem a tabela de nomes: avisa para cair no caminho por RTSTRUCT
    bruto = __import__("gzip").decompress(arq.read_bytes())
    (tmp_path / "sem.nii").write_bytes(bruto[:348] + b"\x00\x00\x00\x00" + bruto[int(np.frombuffer(bruto[108:112], "<f4")[0]):])
    b2 = bytearray((tmp_path / "sem.nii").read_bytes())
    b2[108:112] = np.float32(352).tobytes()
    (tmp_path / "sem.nii").write_bytes(bytes(b2))
    with pytest.raises(IA.FormatoDeRotulos):
        IA.ler_rotulos(tmp_path / "sem.nii")


def test_nifti_gravado_pelo_tps_e_recortes(tmp_path):
    import gzip
    import struct

    from tps.ia import segmentacao as IA
    x = -100.0 + 2.0 * np.arange(100)
    y = -150.0 + 2.0 * np.arange(110)
    z = -30.0 + 3.0 * np.arange(40)
    hu = np.full((40, 110, 100), -1000.0, np.float32)
    hu[:, 20:90, 15:85] = 20.0                            # paciente
    sj, si = IA.recorte_do_corpo(hu, x, y, None, margem_mm=20.0)
    assert (sj.start, sj.stop, si.start, si.stop) == (10, 100, 5, 95)
    arq = tmp_path / "ct.nii.gz"
    IA.gravar_nifti(arq, hu[:, sj, si], x[si], y[sj], z)
    b = gzip.decompress(arq.read_bytes())
    assert struct.unpack("<8h", b[40:56])[:4] == (3, 90, 90, 40) and b[344:348] == b"n+1\0"
    assert struct.unpack("<4f", b[280:296]) == (-2.0, 0.0, 0.0, -float(x[5]))      # RAS: x com sinal trocado
    dados = np.frombuffer(b, "<i2", offset=352).reshape(40, 90, 90)
    assert dados[0, 0, 0] == -1000 and dados[5, 45, 45] == 20
    # região das mamas: pulmões de x −50..50, y −90..−10, z 0..60
    pul = np.array([[xx, yy, zz] for xx in (-50.0, 50.0) for yy in (-90.0, -10.0) for zz in (0.0, 30.0, 60.0)] * 2)
    sk, sj2, si2 = IA.caixa_das_mamas(pul, x, y, z, (sj, si))
    assert y[sj2][-1] <= -50.0 + 50.0 + 1e-6 and y[sj2][0] == y[sj.start]          # só a parte anterior
    assert z[sk][0] == z[0]                                                         # folga abaixo dos pulmões
    assert z[sk][-1] >= 60.0 + 20.0 and x[si2][0] == x[si.start] and x[si2][-1] == x[si.stop - 1]


def test_segmentador_nao_envia_estatisticas(tmp_path, monkeypatch):
    import json

    from tps.ia import segmentacao as IA
    monkeypatch.setenv("TOTALSEG_HOME_DIR", str(tmp_path / "ts"))
    assert IA.desligar_estatisticas()
    cfg = json.loads((tmp_path / "ts" / "config.json").read_text())
    assert cfg["send_usage_stats"] is False and cfg["totalseg_id"].startswith("totalseg_") and cfg["prediction_counter"] == 0
    (tmp_path / "ts" / "config.json").write_text(json.dumps({"totalseg_id": "totalseg_ABC", "send_usage_stats": True,
                                                             "prediction_counter": 7, "license_number": "x"}))
    assert IA.desligar_estatisticas()
    cfg = json.loads((tmp_path / "ts" / "config.json").read_text())
    assert cfg == {"totalseg_id": "totalseg_ABC", "send_usage_stats": False, "prediction_counter": 7, "license_number": "x"}


def test_workflow_em_arvore_com_fusao(cli, tmp_path):
    """Estudo › imagem › estruturas › planos; a imagem fundida fica ligada e a ligação é lembrada no caso."""
    import shutil

    import pydicom
    from pydicom.uid import generate_uid
    c, caso, home = cli
    a, b = tmp_path / "plan", tmp_path / "diag"
    shutil.copytree(caso, a)
    b.mkdir()
    st, se = generate_uid(), generate_uid()
    for f in a.iterdir():
        ds = pydicom.dcmread(str(f), force=True)
        if getattr(ds, "Modality", "") != "CT":
            continue
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.StudyID = st, se, "777"
        ds.StudyDate = ds.SeriesDate = "20250102"
        ds.SeriesDescription = "TC diagnostica"
        ds.SOPInstanceUID = generate_uid()
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.save_as(str(b / f.name))
    _ok(c.post("/api/caso/ct", json={"pasta": str(b), "registrar": True, "confirmado": True, "voxel_mm": 5}))
    s = _ok(c.post("/api/caso/ct", json={"pasta": str(a), "registrar": True, "confirmado": True, "voxel_mm": 5}))
    sid = s["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "P1", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    _ok(c.post(f"/api/{sid}/campo", json={"gantry": 0, "alvo": "PTV_fantoma", "margem": 8}))
    _ok(c.post(f"/api/{sid}/salvar"))
    _ok(c.post(f"/api/{sid}/plano/copiar", json={"rotulo": "P2", "salvar": True}))
    arv = _ok(c.get(f"/api/{sid}/workflow"))
    # (o banco de planos é o mesmo da bateria inteira: outros testes deixam planos do fantoma em outras pastas,
    # que aparecem como outras imagens; aqui interessam as duas deste teste)
    assert arv["fusoes"] == []
    diag = next(e for e in arv["estudos"] if e["id"] == "777")
    plan = next(e for e in arv["estudos"] if any(im["aberta"] for im in e["imagens"]))
    assert arv["estudos"].index(diag) < arv["estudos"].index(plan)          # em ordem de data
    assert diag["id"] == "777" and [n["serie"] for n in diag["imagens"]] == ["TC diagnostica"]
    assert diag["imagens"][0]["planos"] == [] and not diag["imagens"][0]["aberta"]
    n = next(im for im in plan["imagens"] if im["aberta"])
    assert n["aberta"] and n["modalidade"] == "TC" and n["estruturas"]["n"] >= 2
    assert [(x["rotulo"], x["origem"], x.get("atual")) for x in n["planos"]] == [("P1", "sessao", False), ("P2", "sessao", True)]
    # fusão: liga as duas imagens e a ligação fica no caso
    _ok(c.post(f"/api/{sid}/fusao/carregar", json={"pasta": diag["imagens"][0]["pasta"]}))
    arv = _ok(c.get(f"/api/{sid}/workflow"))
    assert arv["fusoes"] == [{"a": n["chave"], "b": diag["imagens"][0]["chave"]}] or \
        arv["fusoes"] == [{"a": diag["imagens"][0]["chave"], "b": n["chave"]}]
    _ok(c.post(f"/api/{sid}/fusao/remover"))
    assert len(_ok(c.get(f"/api/{sid}/workflow"))["fusoes"]) == 1          # lembrada no caso
    # reabrindo só a imagem: os planos salvos aparecem debaixo dela, como salvos
    s2 = _ok(c.post(f"/api/casos/{n['caso']}/abrir", json={"voxel_mm": 5}))
    arv = _ok(c.get(f"/api/{s2['id']}/workflow"))
    pl = [x for e in arv["estudos"] for im in e["imagens"] if im["caso"] == n["caso"] for x in im["planos"]]
    assert sorted((x["rotulo"], x["origem"]) for x in pl) == [("P1", "salvo"), ("P2", "salvo")] and all(x["chave"] for x in pl)
