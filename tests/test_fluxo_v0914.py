"""0.9.14: pacientes (lista, TC repetida, fechar), plano salvo com a dose, plano sem isocentro na sessão, tarefas em
segundo plano (fila e cancelar) e plano automático na sessão. SRS-UI/AUT."""
import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from tps import fantoma, paths

SENHA = "senha-forte-1"


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def _com_tc(c):
    """Pacientes com TC no sistema (o banco de planos de outros testes pode trazer pacientes só com plano salvo)."""
    return [p for p in _ok(c.get("/api/pacientes")) if p["tcs"]]


@pytest.fixture(scope="module")
def cli(tmp_path_factory):
    home = tmp_path_factory.mktemp("home_v0914")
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
    return c, caso


def test_tc_repetida_avisa_e_entra_como_outra_tc_do_paciente(cli):
    c, caso = cli
    r = _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "registrar": True}))
    assert "ja_existe" not in r and r["id"]                       # 1ª vez: abre e vira um caso do sistema
    pacs = _com_tc(c)
    assert len(pacs) == 1 and len(pacs[0]["tcs"]) == 1
    r2 = _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "registrar": True}))
    assert r2["ja_existe"] and r2["mesma_serie"] == pacs[0]["tcs"][0]["caso"] and len(r2["casos"]) == 1
    assert len(_com_tc(c)[0]["tcs"]) == 1                         # sem confirmar, nada é carregado
    r3 = _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "registrar": True, "confirmado": True}))
    assert r3["id"] and "ja_existe" not in r3
    pacs = _com_tc(c)
    assert len(pacs) == 1 and len(pacs[0]["tcs"]) == 2            # mesma pessoa, duas TCs
    r4 = _ok(c.post(f"/api/casos/{pacs[0]['tcs'][0]['caso']}/abrir", json={}))   # abrir o que já existe
    assert r4["id"]
    assert _ok(c.delete(f"/api/{r4['id']}"))["fechado"]           # fechar o paciente
    assert c.get(f"/api/{r4['id']}").status_code != 200
    assert not _ok(c.delete(f"/api/{r4['id']}"))["fechado"]


def test_plano_salvo_abre_com_a_dose(cli):
    c, caso = cli
    sid = _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "registrar": True}))["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    _ok(c.post(f"/api/{sid}/plano", json={"rotulo": "DOSE1", "dose_total": 50, "fracoes": 25, "alvo": "PTV_fantoma"}))
    for g in (0, 90):
        _ok(c.post(f"/api/{sid}/campo", json={"gantry": g, "modo": "conformado", "alvo": "PTV_fantoma",
                                              "margem": {"x1": 7, "x2": 7, "y1": 7, "y2": 7}}))
    r = _ok(c.post(f"/api/{sid}/calcular", json={"algoritmo": "CCC"}))
    hi = r["resultado"]["hi"]
    arq = Path(_ok(c.post(f"/api/{sid}/salvar", json={}))["arquivo"])
    assert arq.with_suffix(".dose.npz").exists()
    pacs = _com_tc(c)                                             # o plano salvo fica no mesmo paciente da TC
    assert len(pacs) == 1 and len(pacs[0]["tcs"]) == 1 and "DOSE1" in [x["rotulo"] for x in pacs[0]["planos_salvos"]]
    a = _ok(c.post("/api/caso/abrir", json={"arquivo": str(arq)}))
    assert a["dose_atualizada"] and a["resultado"]["hi"] == pytest.approx(hi)     # isodoses sem recalcular
    assert _ok(c.get(f"/api/{a['id']}/dvh"))
    # plano salvo sem isocentro da sessão (plano automático 3D antigo): abre pelo isocentro dos campos
    d = json.loads(arq.read_text(encoding="utf-8"))
    d["isocentro"] = None
    arq.write_text(json.dumps(d), encoding="utf-8")
    b = _ok(c.post("/api/caso/abrir", json={"arquivo": str(arq)}))
    assert b["isocentro"] and np.allclose(b["isocentro"], d["plano"]["campos"][0]["isocentro_mm"])
    # campo mudado depois de salvar a dose: a dose salva não vale mais
    d["plano"]["campos"][0]["nome"] = "OUTRO"
    arq.write_text(json.dumps(d), encoding="utf-8")
    assert not _ok(c.post("/api/caso/abrir", json={"arquivo": str(arq)}))["dose_atualizada"]


def test_tarefas_em_segundo_plano_fila_e_cancelar(cli, monkeypatch):
    c, caso = cli
    from tps.app import automacao as A
    monkeypatch.setattr(A, "_garantir_executor", lambda: None)   # a fila fica parada para o teste
    _ok(c.post("/api/caso/ct", json={"pasta": str(caso), "registrar": True}))
    cid = _com_tc(c)[0]["tcs"][0]["caso"]
    _ok(c.post(f"/api/casos/{cid}/planejar", json={"tecnicas": ["3D"]}))
    _ok(c.post(f"/api/casos/{cid}/contornar", json={}))
    t = _ok(c.get("/api/tarefas"))
    assert t["atual"] is None and [(f["tipo"], f["caso"]) for f in t["fila"]] == [("planejar", cid), ("contornar", cid)]
    assert t["fila"][0]["opcoes"]["tecnicas"] == ["3D"]
    t = _ok(c.post("/api/tarefas/cancelar", json={"caso": cid, "tipo": "planejar"}))
    assert t["cancelados"] == 1 and [f["tipo"] for f in t["fila"]] == ["contornar"]
    assert _ok(c.post("/api/tarefas/cancelar", json={"caso": cid}))["fila"] == []
    # tarefa em andamento: o cancelamento interrompe na próxima etapa (mensagem de progresso)
    from tps.app.sessao import ErroUsuario, Sessao
    s = Sessao()
    s.__dict__["_cancelar"] = A._cancelar
    with A._trava:
        A._tarefa.update(tipo="planejar", caso=cid, sessao=s, inicio="2026-11-30T10:00:00")
    try:
        s.progresso = "etapa 1"
        assert _ok(c.get("/api/tarefas"))["atual"]["progresso"] == "etapa 1"
        assert _ok(c.post("/api/tarefas/cancelar", json={"atual": True}))["atual"]["cancelando"]
        with pytest.raises(ErroUsuario, match="Cancelado"):
            s.progresso = "etapa 2"
        s.progresso = None                                        # limpar o progresso nunca levanta
    finally:
        A._cancelar.clear()
        with A._trava:
            A._tarefa.update(tipo=None, caso=None, sessao=None, inicio=None)


def test_plano_3d_automatico_na_sessao_sem_gatilho(cli):
    c, caso = cli
    sid = _ok(c.post("/api/caso/ct", json={"pasta": str(caso)}))["id"]
    _ok(c.post(f"/api/{sid}/maquina", json={"id": "radioserra_precise"}))
    r = _ok(c.post(f"/api/{sid}/plano_automatico", json={"tecnica": "3D", "alvo": "PTV_fantoma", "dose_total": 50,
                                                         "fracoes": 25, "sitio": "reto"}))
    assert r["tentativas"] and r["resumo"]["plano"]["rotulo"] == r["rotulo"]
    assert r["resumo"]["dose_atualizada"] and r["resumo"]["plano"]["estado"] == "RASCUNHO"
    assert len(r["resumo"]["plano"]["campos"]) >= 3
    assert c.post(f"/api/{sid}/plano_automatico", json={"tecnica": "3D", "alvo": "NAO_EXISTE", "dose_total": 50,
                                                        "fracoes": 25}).status_code == 400
