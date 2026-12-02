"""Fluxo automático: TC na pasta → caso + BODY/órgãos → PTV com prescrição no nome + aprovação → plano pronto.
Também a dose em colorwash no BEV. SRS-AUT-001..010."""
import shutil

import numpy as np
import pydicom
import pytest
from fastapi.testclient import TestClient

from tps import fantoma, paths

SENHA = "senha-forte-1"


def test_prescricao_do_nome():
    from tps.app.automacao import grupos_de_ptv, prescricao_do_nome as P
    assert P("PTVPelve45@25") == {"nome": "PTVPelve45@25", "sitio_txt": "Pelve", "dose_gy": 45.0, "fracoes": 25}
    assert P("PTV_Mama_50@25")["sitio_txt"] == "Mama"
    assert P("PTV 50,4@28")["dose_gy"] == 50.4
    assert P("PTV5040@28")["dose_gy"] == 50.4
    assert P("PTV70@35")["sitio_txt"] == "" and P("PTV70@35")["fracoes"] == 35
    assert P("PTV_45") is None and P("CTV45@25") is None and P("PTV45@99") is None
    g = grupos_de_ptv(["PTV70@35", "PTV56@35", "PTVBoost10@5", "Reto", "BODY"])
    assert [x["rotulo"] for x in g] == ["PTVBoost10@5", "PTV70@35"]
    assert [a["nome"] for a in g[1]["alvos"]] == ["PTV70@35", "PTV56@35"]


@pytest.fixture(scope="module")
def amb(tmp_path_factory):
    home = tmp_path_factory.mktemp("home_auto")
    paths.set_home(home)
    paths.ensure_home()
    from tps.app.servidor import app
    origem = home / "fantoma"
    fantoma.gerar_exportacao(origem, calcular_dose=False)
    entrada = home / "entrada" / "exame1"
    entrada.mkdir(parents=True)
    rs_original = None
    for f in origem.iterdir():
        ds = pydicom.dcmread(str(f), stop_before_pixels=True, force=True)
        if ds.Modality == "CT":
            shutil.copy2(f, entrada / f.name)
        elif ds.Modality == "RTSTRUCT":
            rs_original = f
    c = TestClient(app, raise_server_exceptions=False)
    if c.get("/api/info").json()["configurar"]:
        r = c.post("/api/configurar", json={"login": "fisico.teste", "nome": "Físico Teste", "senha": SENHA})
    else:
        r = c.post("/api/login", json={"login": "fisico.teste", "senha": SENHA})
    c.headers["X-Token"] = r.json()["token"]
    return c, home, entrada, rs_original


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def test_fluxo_automatico(amb, monkeypatch):
    from tps.app import automacao as AU
    c, home, entrada, rs_original = amb
    monkeypatch.setattr(AU, "iniciar", lambda: None)            # sem threads no teste: as etapas rodam aqui
    cfg = {"ativo": True, "pasta_entrada": str(entrada.parent), "estabilizar_s": 0,
           "plano": {"ativo": True, "gatilho": "aprovacao", "tecnica_por_sitio": {"reto": "3D"},
                     "variantes": [], "tentativas": 1, "parecer_claude": False}}
    assert c.post("/api/automacao", json={**cfg, "senha": "errada"}).status_code in (400, 401, 403)
    e = _ok(c.post("/api/automacao", json={**cfg, "senha": SENHA}))
    assert e["config"]["plano"]["tecnica_por_sitio"]["reto"] == "3D"
    # 1. a série de TC chega na pasta
    assert AU.varrer(entrada.parent, 3600) == ([], [])          # série ainda chegando (não estabilizou)
    _ok(c.get("/api/automacao"))                                # o estado continua virando JSON com a série pendente
    assert not any(k.startswith("_") for k in AU.estado())
    prontas, rts = AU.varrer(entrada.parent, 0)
    assert len(prontas) == 1 and not rts
    cid = AU.receber_serie(*prontas[0])
    assert AU.receber_serie(*prontas[0]) == cid                 # a mesma série não vira outro caso
    tipo, cid_f = AU._fila.get_nowait()
    assert (tipo, cid_f) == ("contornar", cid)
    # 2. contorno automático (sem IA instalada: BODY)
    d = AU.contornar(cid)
    assert d["estado"].startswith("contornado") and "BODY" in d["estruturas_auto"]
    assert list((AU._pasta_casos() / cid).glob("RS_auto_*.dcm"))
    lista = _ok(c.get("/api/casos"))
    assert lista[0]["id"] == cid
    # 3. o médico desenha o PTV com a prescrição no nome (em outro sistema) e o RTSTRUCT aprovado chega
    ds = pydicom.dcmread(str(rs_original))
    for roi in ds.StructureSetROISequence:
        if roi.ROIName == "PTV_fantoma":
            roi.ROIName = "PTVPelve50@25"
    ds.ApprovalStatus = "APPROVED"
    ds.ReviewerName = "MEDICO^TESTE"
    ds.save_as(str(entrada / "RS_medico.dcm"))
    _, rts = AU.varrer(entrada.parent, 0)
    assert len(rts) == 1
    assert AU.receber_rtstruct(*rts[0]) == cid
    assert AU._fila.get_nowait() == ("planejar", cid)
    # 4. plano automático: nome = nome do PTV, pronto para o físico
    d = AU.planejar(cid)
    assert d["estado"] == "planos prontos — o físico escolhe", d
    p = d["planos"][0]
    assert p["rotulo"] == "PTVPelve50@25" and p["sitio"] == "reto" and p["tecnica"] == "3D"
    assert any(x["rotulo"] == "PTVPelve50@25" for x in _ok(c.get("/api/planos")))
    r = _ok(c.post(f"/api/casos/{cid}/abrir", json={"plano": "PTVPelve50@25"}))
    assert r["plano"]["rotulo"] == "PTVPelve50@25" and r["caso_auto"]["id"] == cid
    sid = r["id"]
    # BEV com dose em colorwash
    _ok(c.post(f"/api/{sid}/calcular", json={}))
    campo = r["plano"]["campos"][0]["nome"]
    for modo in ("max", "iso"):
        img = c.get(f"/api/{sid}/bev_dose/{campo}.png?modo={modo}&minimo=50")
        assert img.status_code == 200 and img.content[:4] == b"\x89PNG"
    from PIL import Image
    import io
    a = np.asarray(Image.open(io.BytesIO(c.get(f"/api/{sid}/bev_dose/{campo}.png?modo=max&minimo=95").content)))
    assert a[..., 3].any() and not a[..., 3].all()             # só onde passa de 95%
    # 5. aprovação das estruturas pelo TPS (caso já existente): grava o RTSTRUCT aprovado
    _ok(c.post("/api/automacao", json={"plano": {"ativo": False}, "senha": SENHA}))
    ap = _ok(c.post(f"/api/{sid}/estruturas/aprovar", json={"senha": SENHA}))
    assert ap["caso"] == cid and not ap["plano_na_fila"] and ap["ptvs"][0]["nome"] == "PTVPelve50@25"
    rs = pydicom.dcmread(ap["arquivo"])
    assert rs.ApprovalStatus == "APPROVED" and rs.ReviewerName == "fisico.teste"
    assert _ok(c.get(f"/api/casos/{cid}"))["estruturas_aprovadas"]["por"] == "fisico.teste"
    _ok(c.post("/api/automacao", json={"ativo": False, "senha": SENHA}))


def test_ct_sem_rtstruct_tem_body(amb):
    c, home, entrada, _ = amb
    pasta = home / "so_ct"
    pasta.mkdir()
    for f in entrada.iterdir():
        if pydicom.dcmread(str(f), stop_before_pixels=True, force=True).Modality == "CT":
            shutil.copy2(f, pasta / f.name)
    r = _ok(c.post("/api/caso/ct", json={"pasta": str(pasta)}))
    assert [e["nome"] for e in r["estruturas"]] == ["BODY"] and r["estruturas"][0]["volume_cc"] > 100


def test_upload_de_tc_sem_rtstruct_abre_com_body(amb):
    """TC direto do tomógrafo escolhida pelo seletor de arquivos (upload): sem RTSTRUCT também abre. SRS-IMG-005."""
    c, home, entrada, _ = amb
    arqs = []
    for f in sorted(entrada.iterdir()):
        if pydicom.dcmread(str(f), stop_before_pixels=True, force=True).Modality == "CT":
            arqs.append(("arquivos", (f.name, f.read_bytes(), "application/dicom")))
    r = _ok(c.post("/api/caso/upload", files=arqs))
    assert [e["nome"] for e in r["estruturas"]] == ["BODY"]


def test_body_com_voi_e_suavizado(amb):
    c, home, entrada, _ = amb
    pasta = home / "so_ct2"
    pasta.mkdir()
    for f in entrada.iterdir():
        if pydicom.dcmread(str(f), stop_before_pixels=True, force=True).Modality == "CT":
            shutil.copy2(f, pasta / f.name)
    sid = _ok(c.post("/api/caso/ct", json={"pasta": str(pasta)}))["id"]
    voi = _ok(c.post(f"/api/{sid}/contorno/corpo_voi", json={}))
    assert voi["y"][0] < voi["y"][1] and voi["z"][0] <= voi["z"][1]
    cheio = _ok(c.post(f"/api/{sid}/contorno/corpo", json={"nome": "B1", "voi": voi}))
    meio_y = 0.5 * (voi["y"][0] + voi["y"][1])
    cortado = _ok(c.post(f"/api/{sid}/contorno/corpo", json={"nome": "B2", "voi": {**voi, "y": [voi["y"][0], meio_y]},
                                                                 "suavizar_mm": 2}))
    v = {e["nome"]: e["volume_cc"] for e in cortado["estruturas"]}
    assert 0.3 * v["B1"] < v["B2"] < 0.75 * v["B1"]          # a borda posterior do VOI corta o corpo


def test_serie_que_falha_na_copia_nao_se_perde(amb, monkeypatch):
    """Arquivo que some no meio da cópia: nada de caso pela metade, e a série volta para a espera. SRS-AUT-004."""
    import shutil as sh

    from tps.app import automacao as AU
    c, home, entrada, _ = amb
    outra = home / "entrada2" / "exame"                          # outra série (a do fixture já foi recebida)
    outra.mkdir(parents=True)
    uid = pydicom.uid.generate_uid()
    for f in sorted(entrada.glob("*"))[:16]:
        d = pydicom.dcmread(str(f), force=True)
        if d.get("Modality") != "CT":
            continue
        d.SeriesInstanceUID, d.PatientID, d.FrameOfReferenceUID = uid, "OUTRO1", uid + ".1"
        d.StudyInstanceUID = uid + ".2"
        d.save_as(str(outra / f.name))
    prontas, _ = AU.varrer(outra.parent, 0)
    arqs, ds = prontas[0]
    cid = AU._id_caso(ds)
    copia = sh.copy2
    falhar = {"n": 3}

    def copy2(a, b, **k):
        falhar["n"] -= 1
        if falhar["n"] == 0:
            raise FileNotFoundError(3, "O sistema não pode encontrar o caminho especificado")
        return copia(a, b, **k)
    monkeypatch.setattr(AU.shutil, "copy2", copy2)
    with pytest.raises(OSError):
        AU.receber_serie(arqs, ds)
    assert not (AU._pasta_casos() / cid).exists()                # nada pela metade
    assert str(ds.SeriesInstanceUID) not in AU._indice().get("series", {})
    AU._devolver_serie(arqs, ds)
    monkeypatch.setattr(AU.shutil, "copy2", copia)
    prontas, _ = AU.varrer(outra.parent, 0)                      # a série voltou para a espera
    assert len(prontas) == 1 and len(prontas[0][0]) == len(arqs)
    assert AU.receber_serie(*prontas[0]) == cid
    assert (AU._pasta_casos() / cid / "caso.yaml").exists()


def test_varredura_ignora_pasta_que_some(amb, monkeypatch):
    from tps.app import automacao as AU
    c, home, entrada, _ = amb
    assert AU.varrer(entrada.parent / "nao_existe", 0) == ([], [])


def _serie(home, nome, n=14, pular=()):
    """Cópia da série do fantoma com outro paciente/série; `pular` = índices de cortes que ficam de fora."""
    orig = sorted((home / "fantoma").glob("*"))
    cts = [f for f in orig if pydicom.dcmread(str(f), stop_before_pixels=True, force=True).get("Modality") == "CT"]
    cts.sort(key=lambda f: float(pydicom.dcmread(str(f), stop_before_pixels=True, force=True).ImagePositionPatient[2]))
    pasta = home / nome / "exame"
    pasta.mkdir(parents=True)
    uid = pydicom.uid.generate_uid()
    fora = []
    for k, f in enumerate(cts[:n]):
        d = pydicom.dcmread(str(f), force=True)
        d.SeriesInstanceUID, d.PatientID, d.FrameOfReferenceUID, d.StudyInstanceUID = uid, nome.upper(), uid + ".1", uid + ".2"
        if k in pular:
            fora.append((d, pasta / f.name))
        else:
            d.save_as(str(pasta / f.name))
    return pasta, fora


def test_serie_com_cortes_faltando_espera_e_depois_completa(amb, monkeypatch):
    """Cópia interrompida: a série com buraco espera o resto; se já virou caso, ganha os cortes depois. SRS-AUT-005."""
    from tps.app import automacao as AU
    c, home, _, _ = amb
    assert AU._buracos([0, 3, 6, 9]) == "" and "2 corte" in AU._buracos([0, 3, 12, 15, 18])
    pasta, fora = _serie(home, "incompleta", n=14, pular=(5, 6))
    assert AU.varrer(pasta.parent, 0)[0] == []                   # com buraco: não vira caso ainda
    assert any("incompleta" in x for x in AU.estado()["log"])
    monkeypatch.setattr(AU, "ESPERA_INCOMPLETA_S", 0.0)          # passou o tempo de espera: recebe assim mesmo
    prontas, _ = AU.varrer(pasta.parent, 0)
    cid = AU.receber_serie(*prontas[0])
    assert AU._ler_caso(cid)["cortes"] == 12
    from tps.imaging.ct import read_ct_series
    with pytest.raises(ValueError, match="TC incompleta: faltam 2 corte"):
        read_ct_series(AU._pasta_casos() / cid)
    for d, destino in fora:                                      # o resto chega
        d.save_as(str(destino))
    prontas, _ = AU.varrer(pasta.parent, 0)
    assert AU.receber_serie(*prontas[0]) == cid
    assert AU._ler_caso(cid)["cortes"] == 14
    read_ct_series(AU._pasta_casos() / cid)                      # agora abre


def test_listas_recebidos_andamento_e_concluidos(amb):
    """Recebido → (abrir) em andamento → (plano aprovado) só em Pacientes. SRS-AUT-020."""
    from tps.app import automacao as AU
    c, home, _, _ = amb
    pasta, _ = _serie(home, "listas")
    prontas, _ = AU.varrer(pasta.parent, 0)
    cid = AU.receber_serie(*prontas[0])
    lista = lambda: next(x["lista"] for x in _ok(c.get("/api/casos")) if x["id"] == cid)   # noqa: E731
    assert lista() == "recebidos"
    AU.marcar_importado(cid, "fisico.teste")
    assert lista() == "andamento" and AU._ler_caso(cid)["importado"]["por"] == "fisico.teste"
    AU.marcar_plano_aprovado(AU._pasta_casos() / cid, "P1", "fisico.teste")
    assert lista() == "concluidos"
    assert any(p["id"] == "LISTAS" for p in _ok(c.get("/api/pacientes")))          # continua nos pacientes
    AU.marcar_plano_aprovado(AU._pasta_casos() / cid, "OUTRO", "fisico.teste", aprovado=False)
    assert lista() == "concluidos"                               # desaprovar outro plano não muda nada
    AU.marcar_plano_aprovado(AU._pasta_casos() / cid, "P1", "fisico.teste", aprovado=False)
    assert lista() == "andamento"
    assert AU.lista_do_caso({"estado": "aberto à mão"}) == "andamento"


def test_tc_direto_do_tomografo_localizador_e_imagem_solta(amb):
    """Pasta exportada pelo tomógrafo: localizador, outra série pequena e uma imagem fora do passo não impedem a
    leitura; a automação não cria caso para o localizador. SRS-IMG-004."""
    from tps.app import automacao as AU
    from tps.imaging.ct import read_ct_series
    c, home, _, _ = amb
    pasta, _ = _serie(home, "tomografo", n=14)
    arqs = sorted(pasta.glob("*"))
    base = pydicom.dcmread(str(arqs[0]), force=True)
    z0 = float(base.ImagePositionPatient[2])
    passo = abs(float(pydicom.dcmread(str(arqs[1]), force=True).ImagePositionPatient[2]) - z0)
    loc = pydicom.dcmread(str(arqs[0]), force=True)              # topograma: outra série, coronal
    loc.SeriesInstanceUID, loc.SOPInstanceUID = pydicom.uid.generate_uid(), pydicom.uid.generate_uid()
    loc.ImageType, loc.ImageOrientationPatient = ["ORIGINAL", "PRIMARY", "LOCALIZER"], [1, 0, 0, 0, 0, -1]
    loc.save_as(str(pasta / "LOC.dcm"))
    solta = pydicom.dcmread(str(arqs[0]), force=True)            # imagem isolada na mesma série, fora do passo
    solta.SOPInstanceUID = pydicom.uid.generate_uid()
    zs = sorted(float(pydicom.dcmread(str(a), stop_before_pixels=True, force=True).ImagePositionPatient[2]) for a in arqs)
    solta.ImagePositionPatient = [*[float(v) for v in base.ImagePositionPatient[:2]], zs[-1] + 21.647 * passo]
    solta.save_as(str(pasta / "SOLTA.dcm"))
    cor = pydicom.dcmread(str(arqs[0]), force=True)              # reformatação coronal NA MESMA série (GE BrightSpeed)
    cor.SOPInstanceUID = pydicom.uid.generate_uid()
    cor.ImageType, cor.ImageOrientationPatient = ["DERIVED", "SECONDARY", "REFORMATTED"], [1, 0, 0, 0, 0, -1]
    cor.ImagePositionPatient = [*[float(v) for v in base.ImagePositionPatient[:2]], zs[-1] + 64.941]
    cor.save_as(str(pasta / "AAA_coronal.dcm"))                  # é o 1º arquivo da pasta em ordem alfabética
    from tps.app.sessao import Sessao
    assert not Sessao._e_ct(pasta / "AAA_coronal.dcm") and not Sessao._e_ct(pasta / "LOC.dcm") and Sessao._e_ct(arqs[0])
    ct = read_ct_series(pasta)
    assert ct.hu.shape[0] == 14 and len(ct.avisos) == 2
    assert any("não são cortes axiais" in a for a in ct.avisos) and any("fora do volume" in a for a in ct.avisos)
    prontas, _ = AU.varrer(pasta.parent, 0)                      # só a série de planejamento vira caso
    assert len(prontas) == 1 and len(prontas[0][0]) == 16
    s_ = Sessao()
    s_.carregar_ct(pasta, sem_rtstruct=True)                     # abre, com BODY automático, e avisa o que ficou de fora
    assert s_.ct.hu.shape[0] == 14 and any(a.startswith("TC: ") for a in s_.avisos)


def test_apagar_tc_e_paciente(amb):
    """Apagar TC e paciente: pede a senha, vai para a lixeira, sai das listas e a automação não traz de volta. SRS-AUT-030."""
    from tps.app import automacao as AU
    c, home, _, _ = amb
    pasta, _ = _serie(home, "apagar")
    prontas, _ = AU.varrer(pasta.parent, 0)
    arqs, ds = prontas[0]
    cid = AU.receber_serie(arqs, ds)
    while not AU._fila.empty():
        AU._fila.get_nowait()
    AU._fila.put(("contornar", cid))
    assert c.post(f"/api/casos/{cid}/apagar", json={"senha": "errada"}).status_code in (400, 401, 403)
    r = _ok(c.post(f"/api/casos/{cid}/apagar", json={"senha": SENHA}))
    assert r["casos"] == [cid] and AU._fila.empty()
    assert not (AU._pasta_casos() / cid).exists() and list((paths.home() / "casos_lixeira").glob(f"{cid}_*"))
    assert cid not in [x["id"] for x in _ok(c.get("/api/casos"))]
    with pytest.raises(AU.SerieApagada):                         # os arquivos continuam na pasta de entrada
        AU.receber_serie(arqs, ds)
    idx = AU._indice()                                           # colada de novo depois de apagada: volta sozinha
    idx["series_apagadas"][str(ds.SeriesInstanceUID)] = "2000-01-01T00:00:00"
    AU._gravar_indice(idx)
    cid_b = AU.receber_serie(arqs, ds)
    assert (AU._pasta_casos() / cid_b / "caso.yaml").exists()
    while not AU._fila.empty():
        AU._fila.get_nowait()
    AU._gravar_caso(cid_b, estado="erro em contornar: Espaçamento entre cortes não uniforme")
    assert AU.receber_serie(arqs, ds) == cid_b and AU._fila.get_nowait() == ("contornar", cid_b)   # erro: tenta de novo
    assert AU.receber_serie(arqs, ds) == cid_b and AU._fila.empty()                              # sem repetir à toa
    _ok(c.post(f"/api/casos/{cid_b}/apagar", json={"senha": SENHA}))
    cid2 = AU.adotar_pasta(pasta)                                # carregada à mão: volta
    assert cid2 and (AU._pasta_casos() / cid2 / "caso.yaml").exists()
    assert "APAGAR" in [p["id"] for p in _ok(c.get("/api/pacientes"))]
    r = _ok(c.post("/api/pacientes/apagar", json={"id": "APAGAR", "senha": SENHA}))
    assert r["casos"] == [cid2] and "APAGAR" not in [p["id"] for p in _ok(c.get("/api/pacientes"))]
    assert c.post("/api/pacientes/apagar", json={"id": "APAGAR", "senha": SENHA}).status_code == 400
