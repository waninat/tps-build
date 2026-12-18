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
    from pypdf import PdfReader
    import io
    assert len(PdfReader(io.BytesIO(med)).pages) == 1      # o do médico cabe em uma página
    txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(fis)).pages)
    assert "NÃO APROVADO" in txt.upper() and "Cobertura dos alvos" in txt
    assert txt.index("Conferência independente") > txt.index("Cobertura dos alvos")
