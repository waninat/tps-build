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


# ---------------------------------------------------------------- histórico (quem criou, editou, aprovou)
_ACOES = {
    "caso_aberto": "abriu a imagem", "caso_recebido_aberto": "abriu a imagem recebida", "caso_fechado": "fechou o caso",
    "caso_etapa": "mudou a etapa do caso", "caso_enviado": "enviou o caso", "tc_estendida": "estendeu a TC",
    "artefato_metal_reduzido": "reduziu o artefato de metal", "artefato_metal_desfeito": "desfez a redução de artefato",
    "estrutura_criada": "criou estrutura", "estrutura_editada": "editou estrutura", "estrutura_removida": "apagou estrutura",
    "estruturas_aprovadas": "aprovou as estruturas", "estruturas_desaprovadas": "desaprovou as estruturas",
    "fusao_registro": "registrou a fusão", "densidade_definida": "atribuiu densidade a uma estrutura",
    "plano_criado": "criou o plano", "plano_de_modelo": "criou o plano de um template", "plano_importado": "importou o plano",
    "plano_automatico_na_sessao": "gerou o plano automático", "plano_aberto": "abriu o plano", "plano_salvo": "salvou o plano",
    "plano_copiado": "copiou o plano", "plano_renomeado": "renomeou o plano", "plano_apagado": "apagou o plano",
    "plano_removido_da_sessao": "tirou o plano da sessão", "plano_aprovado": "aprovou o plano",
    "plano_desaprovado": "desaprovou o plano", "plano_exportado": "exportou o plano", "plano_enviado": "enviou o plano por DICOM",
    "campo_salvo": "criou ou alterou campo", "campo_removido": "removeu campo", "campos_ajustados": "ajustou os campos",
    "laminas_editadas": "editou lâminas", "laminas_desenhadas": "desenhou lâminas", "laminas_ajustadas": "ajustou lâminas a uma estrutura",
    "vmat_arcos": "montou os arcos de VMAT", "imrt_campos": "montou os campos de IMRT", "dose_calculada": "calculou a dose",
    "bolus_criado": "criou bolus", "bolus_removido": "removeu bolus", "campo_setup": "criou campo de localização",
    "campo_setup_removido": "removeu campo de localização", "referencia_definida": "definiu o ponto de referência",
    "restricoes_conjunto": "escolheu o conjunto de restrições", "restricao_plano": "acrescentou restrição ao plano",
    "restricao_removida": "removeu restrição", "relatorio_pdf": "gerou o relatório da física",
    "relatorio_medico_pdf": "gerou o relatório do médico", "checkfilm_pdf": "gerou a folha de check film",
    "qa_paciente": "gerou o plano de QA", "soma_planos": "somou planos",
    "contorno_nova": "criou estrutura", "contorno_editar": "editou o contorno", "contorno_interpolar": "interpolou o contorno",
    "contorno_corpo": "gerou o contorno externo", "contorno_desfazer": "desfez uma edição de contorno",
    "contorno_operacao": "operou estruturas", "contorno_ia": "rodou o contorno automático",
    "contorno_suavizar": "suavizou a estrutura",
}
_EDITA = {"campo_salvo", "campo_removido", "campos_ajustados", "laminas_editadas", "laminas_desenhadas", "laminas_ajustadas",
          "vmat_arcos", "imrt_campos", "dose_calculada", "bolus_criado", "bolus_removido", "densidade_definida",
          "referencia_definida", "plano_renomeado", "estrutura_criada", "estrutura_editada", "estrutura_removida",
          "tc_estendida", "artefato_metal_reduzido", "artefato_metal_desfeito", "fusao_registro"}
_DE_PLANO = {k for k in _ACOES if k.startswith(("plano_", "campo", "laminas", "vmat", "imrt", "dose", "bolus", "restric",
                                                "relatorio", "checkfilm", "qa_", "soma", "referencia", "densidade"))}
_CRIA_PLANO = {"plano_criado", "plano_de_modelo", "plano_importado", "plano_automatico_na_sessao", "plano_copiado"}


def historico(s, registros: list[dict], nomes: dict, plano: str | None = None, pasta: str | None = None,
              arquivo: str | None = None) -> dict:
    """Linha do tempo de um plano (rótulo) ou de uma imagem (pasta) do paciente da sessão.

    Fontes: a trilha de auditoria do paciente (cada registro novo já diz a imagem e o plano; nos antigos isso é
    deduzido pela sequência da sessão), o histórico gravado no plano (aprovação, desaprovação) e os eventos do caso.
    """
    from tps.app import automacao
    alvo_pasta = _res(pasta) if pasta else (_res(s.pasta_ct) if getattr(s, "pasta_ct", None) and not plano else None)
    if plano and not pasta:
        pc = pasta_do_plano(arquivo) if arquivo else None
        alvo_pasta = pc or (_res(s.pasta_ct) if getattr(s, "pasta_ct", None) else None)
    itens = []
    estado: dict[str, dict] = {}                      # sessão → {"pasta", "plano"} (para os registros antigos)
    for r in registros:
        try:
            det = json.loads(r.get("detalhe") or "{}")
        except Exception:  # noqa: BLE001
            det = {}
        sid = str(r.get("caso") or "").split("/", 1)[-1]
        e = estado.setdefault(sid, {"pasta": None, "plano": None})
        acao = r["acao"]
        if det.get("_pasta") or det.get("pasta"):
            e["pasta"] = _res(det.get("_pasta") or det.get("pasta"))
        if acao == "plano_aberto" and det.get("arquivo"):
            e["pasta"] = pasta_do_plano(det["arquivo"]) or e["pasta"]
        rot = det.get("_plano")
        if not rot:                                   # registro antigo: o plano corrente daquela sessão
            if acao in ("plano_criado", "plano_de_modelo", "plano_automatico_na_sessao") and det.get("rotulo"):
                e["plano"] = det["rotulo"]
            elif acao in ("plano_copiado", "plano_renomeado") and det.get("para"):
                e["plano"] = det["para"]
            elif acao in ("plano_aberto", "plano_salvo") and det.get("arquivo"):
                nome_arq = Path(str(det["arquivo"])).stem
                e["plano"] = nome_arq.split("_", 1)[1] if "_" in nome_arq else nome_arq
            rot = e["plano"]
        else:
            e["plano"] = rot
        if alvo_pasta and e["pasta"] and e["pasta"] != alvo_pasta:
            continue
        do_plano = acao in _DE_PLANO
        if plano:
            if not do_plano or (rot != plano and det.get("de") != plano and det.get("para") != plano):
                continue
        elif do_plano:
            continue
        if acao.startswith("contorno_"):
            _EDITA.add(acao)
        resumo = {k: v for k, v in det.items() if not k.startswith("_") and k not in ("pasta", "arquivo", "senha")
                  and v not in (None, "", [], {})}
        itens.append({"quando": r["quando"], "login": r.get("usuario") or "", "usuario": nomes.get(r.get("usuario"), r.get("usuario") or ""),
                      "acao": acao, "texto": _ACOES.get(acao, acao.replace("_", " ")),
                      "detalhe": ", ".join(f"{k} {v}" for k, v in list(resumo.items())[:4])})
    if not plano and alvo_pasta:                      # eventos do caso (automação: recebida, contornada, …)
        cid = automacao.caso_da_pasta(alvo_pasta)
        for ev in ((automacao._ler_caso(cid) or {}).get("eventos") or []) if cid else []:
            itens.append({"quando": ev.get("quando", ""), "login": "", "usuario": "automação", "acao": "evento_do_caso",
                          "texto": str(ev.get("evento", "")), "detalhe": ""})
    itens.sort(key=lambda x: x["quando"])
    # ações repetidas em sequência pela mesma pessoa (cada pincelada é um registro) viram uma linha só, com a conta
    juntos: list[dict] = []
    for x in itens:
        u = juntos[-1] if juntos else None
        if u and u["acao"] == x["acao"] and u["login"] == x["login"] and x["quando"][:13] == u["quando"][:13] \
                and x["acao"] not in _CRIA_PLANO:
            u["vezes"] = u.get("vezes", 1) + 1
            u["quando"] = x["quando"]
            u["detalhe"] = f"{u['vezes']} vezes"
        else:
            juntos.append(dict(x))
    itens = juntos
    cria = _CRIA_PLANO if plano else {"caso_aberto", "caso_recebido_aberto", "evento_do_caso"}
    aprova = {"plano_aprovado"} if plano else {"estruturas_aprovadas"}
    primeiro = next((x for x in itens if x["acao"] in cria), itens[0] if itens else None)
    edicoes = [x for x in itens if x["acao"] in _EDITA or x["acao"] == "plano_salvo"]
    aprovs = [x for x in itens if x["acao"] in aprova]
    desfez = [x for x in itens if x["acao"] in ({"plano_desaprovado"} if plano else {"estruturas_desaprovadas"})]
    aprovado = aprovs[-1] if aprovs and (not desfez or desfez[-1]["quando"] < aprovs[-1]["quando"]) else None
    return {"de": plano or Path(alvo_pasta or "").name, "tipo": "plano" if plano else "imagem",
            "criado": primeiro, "ultima_edicao": edicoes[-1] if edicoes else None, "aprovado": aprovado,
            "itens": itens[::-1][:400], "total": len(itens)}
