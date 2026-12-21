"""Árvore do paciente para a aba Workflow, organizada como no Monaco: estudo → imagem → conjunto de estruturas →
planos. As imagens fundidas aparecem ligadas.

Cada TC do paciente (um "caso") é uma imagem; o estudo vem do cabeçalho DICOM (StudyInstanceUID). Os planos ficam
debaixo da imagem em que foram feitos: os da sessão aberta, os salvos (pela pasta da TC gravada no plano) e os
automáticos do caso. A fusão é lembrada no caso (`fusoes` no caso.yaml) quando a secundária é carregada.
"""
from __future__ import annotations

import json
from pathlib import Path

import pydicom

_CABECALHOS: dict[str, tuple] = {}        # pasta → (mtime, info)
_PASTA_DO_PLANO: dict[str, tuple] = {}    # arquivo → (mtime, pasta_ct)


def _res(p) -> str:
    try:
        return str(Path(p).resolve())
    except OSError:
        return str(p)


def info_da_pasta(pasta) -> dict:
    """Estudo, série e conjunto de estruturas de uma pasta de imagem, lidos dos cabeçalhos (com memória)."""
    pasta = Path(pasta)
    try:
        mt = pasta.stat().st_mtime
    except OSError:
        return {}
    ch = _res(pasta)
    if ch in _CABECALHOS and _CABECALHOS[ch][0] == mt:
        return _CABECALHOS[ch][1]
    info: dict = {"modalidade": "", "cortes": 0}
    rs = None
    arquivos = sorted(f for f in pasta.iterdir() if f.is_file() and f.suffix.lower() not in (".yaml", ".json", ".npz", ".log"))
    # o RTSTRUCT costuma chamar RS*: olha esses primeiro, depois o resto
    arquivos.sort(key=lambda f: not f.name.upper().startswith(("RS", "RTSTRUCT")))
    for f in arquivos:
        try:
            ds = pydicom.dcmread(str(f), stop_before_pixels=True, force=True,
                                 specific_tags=["Modality", "StudyInstanceUID", "StudyID", "StudyDescription",
                                                "StudyDate", "SeriesDescription", "SeriesDate", "SeriesInstanceUID",
                                                "StructureSetLabel", "StructureSetROISequence", "ImageComments"])
        except Exception:  # noqa: BLE001
            continue
        mod = str(getattr(ds, "Modality", "") or "")
        if mod == "RTSTRUCT":
            if rs is None:
                rs = {"nome": str(getattr(ds, "StructureSetLabel", "") or f.stem),
                      "n": len(getattr(ds, "StructureSetROISequence", []) or [])}
            continue
        if mod in ("CT", "MR", "PT"):
            info["cortes"] += 1
            if not info["modalidade"]:
                info.update(modalidade=mod, estudo_uid=str(getattr(ds, "StudyInstanceUID", "") or ""),
                            estudo_id=str(getattr(ds, "StudyID", "") or ""),
                            estudo_descricao=str(getattr(ds, "StudyDescription", "") or ""),
                            serie=str(getattr(ds, "SeriesDescription", "") or ""),
                            data=str(getattr(ds, "SeriesDate", "") or getattr(ds, "StudyDate", "") or ""))
    info["rtstruct"] = rs
    _CABECALHOS[ch] = (mt, info)
    return info


def pasta_do_plano(arquivo) -> str | None:
    """Pasta da TC em que o plano salvo foi feito (lida do arquivo do plano, com memória)."""
    arq = Path(str(arquivo))
    try:
        mt = arq.stat().st_mtime
    except OSError:
        return None
    ch = str(arq)
    if ch not in _PASTA_DO_PLANO or _PASTA_DO_PLANO[ch][0] != mt:
        try:
            pc = json.loads(arq.read_text(encoding="utf-8")).get("pasta_ct")
        except Exception:  # noqa: BLE001
            pc = None
        _PASTA_DO_PLANO[ch] = (mt, _res(pc) if pc else None)
    return _PASTA_DO_PLANO[ch][1]


_NOMES = {"CT": "TC", "MR": "RM", "PT": "PET"}


def arvore(s, planos_salvos: list[dict]) -> dict:
    """Árvore do paciente da sessão `s`: {"paciente", "estudos": [{…, "imagens": [{…, "planos": […]}]}], "fusoes"}."""
    from tps.app import automacao
    pac = dict(getattr(s, "paciente", None) or {})
    pid, nome = str(pac.get("id") or ""), str(pac.get("nome") or "")
    aberta = _res(s.pasta_ct) if getattr(s, "pasta_ct", None) and s.tipo == "ct" else None
    imagens: dict[str, dict] = {}                     # pasta resolvida → nó da imagem

    def no(pasta, caso=None, c=None) -> dict:
        ch = _res(pasta)
        if ch in imagens:
            return imagens[ch]
        info = info_da_pasta(pasta)
        c = c or {}
        n = {"chave": ch, "pasta": str(pasta), "caso": caso, "aberta": ch == aberta,
             "modalidade": _NOMES.get(info.get("modalidade") or "CT", info.get("modalidade") or "TC"),
             "serie": info.get("serie") or c.get("exame") or "", "data": info.get("data") or c.get("data_tc") or "",
             "cortes": info.get("cortes") or c.get("cortes") or 0,
             "estudo_uid": info.get("estudo_uid") or f"pasta:{ch}", "estudo_id": info.get("estudo_id") or "",
             "estudo_descricao": info.get("estudo_descricao") or c.get("exame") or "",
             "estado": c.get("estado") or "", "sitio": c.get("sitio") or "",
             "estruturas": None, "planos": [], "fusoes": []}
        rs = info.get("rtstruct")
        if rs or c.get("estruturas_aprovadas"):
            n["estruturas"] = {"nome": (rs or {}).get("nome") or "Estruturas do TPS", "n": (rs or {}).get("n"),
                               "aprovadas": bool(c.get("estruturas_aprovadas"))}
        imagens[ch] = n
        return n

    casos = [c for c in automacao.casos()
             if (str(c.get("paciente_id") or "") == pid if pid
                 else (not c.get("paciente_id") and str(c.get("paciente") or "") == nome))]
    for c in casos:
        n = no(c["pasta"], c["id"], c)
        for x in c.get("planos") or []:
            n["planos"].append({"rotulo": x.get("rotulo"), "origem": "auto", "estado": x.get("estado") or "",
                                "tecnica": x.get("tecnica") or "", "arquivo": x.get("arquivo"), "caso": c["id"]})
        for f in c.get("fusoes") or []:
            if f.get("pasta") and Path(f["pasta"]).is_dir():
                n["fusoes"].append(_res(f["pasta"]))
    if aberta:                                        # imagem aberta direto da pasta, fora da lista de casos
        n = no(s.pasta_ct)
        if s.grade is not None and s.estruturas:
            ap = getattr(s, "estruturas_aprovadas", None)
            n["estruturas"] = {"nome": (n["estruturas"] or {}).get("nome") or "Estruturas do TPS",
                               "n": len(s.estruturas), "aprovadas": bool(ap)}
        da_sessao = s.lista_planos()
        nomes = {x["rotulo"] for x in da_sessao}
        n["planos"] = [x for x in n["planos"] if x["rotulo"] not in nomes]
        n["planos"] = [{"rotulo": x["rotulo"], "origem": "sessao", "estado": x["estado"], "atual": bool(x["atual"]),
                        "campos": x["campos"], "dose": bool(x["dose"])} for x in da_sessao] + n["planos"]
        sec = getattr(s, "secundaria", None)
        if sec and sec.get("pasta") and _res(sec["pasta"]) not in n["fusoes"]:
            n["fusoes"].append(_res(sec["pasta"]))
    autos = {_res(x["arquivo"]) for n in imagens.values() for x in n["planos"] if x.get("arquivo")}
    for r in planos_salvos or []:
        arq = str(r.get("arquivo") or "")
        if not arq or not Path(arq).exists() or _res(arq) in autos:
            continue
        if str(r.get("paciente_id") or "") != pid or (not pid and str(r.get("paciente_nome") or "") != nome):
            continue
        pc = pasta_do_plano(arq)
        if pc and pc not in imagens and Path(pc).is_dir():
            no(pc)
        alvo = imagens.get(pc) if pc else None
        if alvo is None:
            alvo = imagens.setdefault("?", {"chave": "?", "pasta": "", "caso": None, "aberta": False, "modalidade": "?",
                                            "serie": "imagem não encontrada", "data": "", "cortes": 0,
                                            "estudo_uid": "?", "estudo_id": "", "estudo_descricao": "Sem imagem",
                                            "estado": "", "sitio": "", "estruturas": None, "planos": [], "fusoes": []})
        if any(x["rotulo"] == r.get("rotulo") and x["origem"] == "sessao" for x in alvo["planos"]):
            continue                                  # já está na sessão (a versão aberta é a que vale)
        alvo["planos"].append({"rotulo": r.get("rotulo"), "origem": "salvo", "estado": r.get("estado") or "",
                               "arquivo": arq, "chave": r.get("chave"), "atualizado": str(r.get("atualizado") or "")})
    # imagens secundárias que não são caso do paciente entram como nó próprio, para a ligação ter as duas pontas
    for n in list(imagens.values()):
        for f in n["fusoes"]:
            if f not in imagens:
                no(f)
    pares, vistos = [], set()
    for n in imagens.values():
        for f in n["fusoes"]:
            par = tuple(sorted((n["chave"], f)))
            if f in imagens and par not in vistos and f != n["chave"]:
                vistos.add(par)
                pares.append({"a": n["chave"], "b": f})
        del n["fusoes"]
    estudos: dict[str, dict] = {}
    for n in imagens.values():
        e = estudos.setdefault(n["estudo_uid"], {"uid": n["estudo_uid"], "id": n["estudo_id"],
                                                 "descricao": n["estudo_descricao"], "data": n["data"], "imagens": []})
        e["imagens"].append(n)
        e["data"] = min(e["data"], n["data"]) if e["data"] and n["data"] else (e["data"] or n["data"])
    lista = sorted(estudos.values(), key=lambda e: (e["uid"] == "?", e["data"] or "9"))
    for e in lista:
        e["imagens"].sort(key=lambda n: (n["data"], n["serie"]))
    return {"paciente": {"id": pid, "nome": nome}, "estudos": lista, "fusoes": pares}


def lembrar_fusao(pasta_principal, pasta_secundaria) -> None:
    """Grava no caso da TC principal que ela foi fundida com a secundária (para a ligação continuar na árvore)."""
    from tps.app import automacao
    cid = automacao.caso_da_pasta(pasta_principal) if pasta_principal else None
    if not cid:
        return
    atual = (automacao._ler_caso(cid) or {}).get("fusoes") or []
    sec = _res(pasta_secundaria)
    if any(_res(f.get("pasta", "")) == sec for f in atual):
        return
    automacao._gravar_caso(cid, fusoes=atual + [{"pasta": sec, "caso": automacao.caso_da_pasta(pasta_secundaria)}],
                           evento=f"fundida com {Path(sec).name}")
