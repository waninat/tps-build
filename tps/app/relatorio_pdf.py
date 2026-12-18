"""Relatório do plano em PDF (reportlab + figuras do matplotlib). SRS-EXP-040."""
from __future__ import annotations

import datetime as dt
import io
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import (Image, KeepInFrame, KeepTogether, Paragraph, SimpleDocTemplate, Spacer,  # noqa: E402
                                Table, TableStyle)

from tps.version import __version__  # noqa: E402

CORES_ISO = {50: "#00b7ff", 80: "#9be000", 95: "#ffae00", 100: "#ff7a00", 105: "#ff2d55", 110: "#ff00c8"}


def _algoritmo_txt(p) -> str:
    cd = getattr(p, "calculo_dose", None) or {}
    if cd.get("algoritmo") == "MC":
        inc = cd.get("incerteza_obtida_pct")
        return ("dose por Monte Carlo" + (f" (incerteza {inc:.2f}%, 1σ)" if inc is not None else "") +
                (", dose na água" if cd.get("dose_na_agua") else ", dose no meio"))
    return "dose por collapsed cone"


def tempo_feixe(s) -> tuple[float, list]:
    """Tempo de feixe ligado estimado (min): UM / taxa de dose; nos arcos, o maior entre isso e o giro do gantry na
    velocidade máxima da máquina. Não inclui o tempo entre campos nem o posicionamento."""
    raw = s.maquina.raw if s.maquina else {}
    vmax = float(((raw.get("vmat") or {}).get("gantry_vel_max_graus_s") or (raw.get("vmat") or {}).get("gantry_max_deg_s")
                  or 6.0))
    tot, por = 0.0, []
    for c in s.plano.campos:
        taxa = float(c.taxa_dose or 400.0)
        t = float(c.mu or 0.0) / taxa
        if c.e_arco:
            from tps.planejamento.vmat import comprimento_arco
            t = max(t, comprimento_arco(c.gantry, c.arco_fim, c.sentido) / vmax / 60.0)
        tot += t
        por.append((c.nome, t))
    return tot, por


def _f(v, n=1):
    return "—" if v is None else f"{v:.{n}f}"


def _fig_axial(s) -> bytes:
    g, p = s.grade, s.plano
    iso = s.isocentro or (0, 0, 0)
    k = int(np.argmin(np.abs(g.z - iso[2])))
    fig, ax = plt.subplots(figsize=(6.2, 4.6), dpi=150)
    ax.imshow(np.clip(g.eta[k], 0, 1.6), cmap="gray", extent=[g.x[0], g.x[-1], g.y[-1], g.y[0]], vmin=0, vmax=1.6)
    for n, e in s.estruturas.items():
        if e.mascara[k].any():
            ax.contour(g.x, g.y, e.mascara[k].astype(float), levels=[0.5], colors=[np.array(e.cor) / 255],
                       linewidths=1.0)
    if s.dose_atualizada:
        rel = s.dose_fx[k] / p.prescricao.dose_fracao_gy * 100
        cs = ax.contour(g.x, g.y, rel, levels=list(CORES_ISO), colors=list(CORES_ISO.values()), linewidths=1.1)
        ax.clabel(cs, fmt="%d%%", fontsize=6)
    ax.plot(iso[0], iso[1], "r+", ms=10)
    ax.set_title(f"Axial no isocentro (z = {g.z[k]:.1f} mm)", fontsize=9)
    ax.set_xlabel("x (mm)", fontsize=8)
    ax.set_ylabel("y (mm)", fontsize=8)
    ax.tick_params(labelsize=7)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _fig_dvh(s, compacto: bool = False) -> bytes:
    fig, ax = plt.subplots(figsize=(4.6, 3.15) if compacto else (6.2, 3.2), dpi=170 if compacto else 150)
    for n, h in s.resultado["dvh"].items():
        if "dose_gy" in h:
            ax.plot(h["dose_gy"], h["volume_pct"], color=np.array(s.estruturas[n].cor) / 255, label=n, lw=1.3)
    for _n, d_nv in (alvos_com_dose(s) or [(None, s.plano.prescricao.dose_total_gy)]):      # prescrição de cada alvo
        ax.axvline(d_nv, color="gray", ls=":", lw=0.8)
    ax.set_xlabel("Dose (Gy)", fontsize=8)
    ax.set_ylabel("Volume (%)", fontsize=8)
    ax.set_ylim(0, 102)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=5 if compacto else 6, ncol=2 if compacto else 3, handlelength=1.2, columnspacing=0.8,
              labelspacing=0.2)
    ax.tick_params(labelsize=6 if compacto else 7)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def relatorio_pdf(s, usuario: dict | None = None) -> bytes:
    p = s.plano
    if p is None:
        raise ValueError("Sem plano")
    est = getSampleStyleSheet()
    normal = ParagraphStyle("n", parent=est["Normal"], fontSize=8.5, leading=11)
    titulo = ParagraphStyle("t", parent=est["Heading1"], fontSize=14, spaceAfter=4)
    sub = ParagraphStyle("s", parent=est["Heading2"], fontSize=10.5, spaceBefore=8, spaceAfter=4)
    aviso = ParagraphStyle("a", parent=normal, textColor=colors.HexColor("#8a5a00"),
                           backColor=colors.HexColor("#fff3cd"), borderPadding=4)
    estilo_tab = TableStyle([("FONTSIZE", (0, 0), (-1, -1), 7.5), ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                             ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf3")),
                             ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])
    pr = p.prescricao
    r = s.resultado if s.dose_atualizada else {}
    el = [Paragraph(f"Plano {p.rotulo} — {s.paciente.get('nome', '')} ({s.paciente.get('id', '')})", titulo),
          Paragraph(f"Software em desenvolvimento (TPS {__version__}) — não liberado para uso clínico.", aviso),
          Spacer(1, 4),
          Paragraph(f"Máquina <b>{s.maquina.id}</b> ({p.nome_dicom_maquina}), {s.maquina.energia}, MLC "
                    f"{s.maquina.colim.nome} · técnica {p.tecnica} · {_algoritmo_txt(p)} · modelo de feixe "
                    f"{p.modelo_feixe.get('hash', '')} "
                    f"({(s.maquina.modelo.ref or {}).get('comissionamento', 'v1')}) · isocentro (mm) "
                    f"{', '.join(_f(v) for v in (s.isocentro or ()))} · emitido em {dt.datetime.now():%d/%m/%Y %H:%M}"
                    + (f" por {usuario['nome']}" if usuario else ""), normal),
          Paragraph("Prescrição", sub),
          Paragraph(f"<b>{pr.dose_total_gy:g} Gy em {pr.fracoes} frações</b> ({pr.dose_fracao_gy:.3f} Gy/fx) em "
                    f"{pr.estrutura_alvo or 'ponto'}; normalização {pr.metodo}"
                    f"{' em ' + str(pr.ponto_mm) if pr.ponto_mm else ''}; isodose {pr.isodose_pct:g}%. "
                    f"HI {_f(r.get('hi'), 3)} · Dmax {_f(r.get('dmax_gy'), 2)} Gy.", normal)]
    um_tot = sum(float(c.mu or 0) for c in p.campos)
    t_tot, _ = tempo_feixe(s)
    el.append(Paragraph(f"<b>UM total {um_tot:.1f}</b> · tempo de feixe ligado estimado <b>{t_tot:.1f} min</b> por "
                        "fração (UM/taxa; arcos limitados pelo giro do gantry; sem o tempo entre campos)", normal))
    ix = (r.get("indices") or {}) if r else {}
    if ix:
        el.append(Paragraph(
            f"Índices: V95% {_f(ix.get('v95_pct'))}% · V100% {_f(ix.get('v100_pct'))}% · HI {_f(ix.get('hi'), 3)} · "
            f"CI RTOG {_f(ix.get('ci_rtog'), 2)} · CI Paddick {_f(ix.get('ci_paddick'), 3)} · GI {_f(ix.get('gi'), 2)} · "
            f"R50% {_f(ix.get('r50'), 2)}" + (f" · D2cm {_f(ix.get('d2cm_pct'))}%" if ix.get("d2cm_pct") is not None else ""),
            normal))
    desl = s.deslocamentos() if hasattr(s, "deslocamentos") else None
    el.append(Paragraph("Posicionamento", sub))
    if desl:
        ref = p.referencia_mm
        el.append(Paragraph(f"Referência (marcas/BB) em {', '.join(_f(v) for v in ref)} mm · isocentro em "
                            f"{', '.join(_f(v) for v in (s.isocentro or ()))} mm.<br/><b>Deslocamentos das marcas ao "
                            f"isocentro:</b> lateral {desl['lateral']} · vertical {desl['vertical']} · longitudinal "
                            f"{desl['longitudinal']}", normal))
    else:
        el.append(Paragraph("Ponto de referência (marcas/BB) não definido — deslocamentos não informados.", normal))
    if p.densidades or p.bolus:
        txt = []
        if p.densidades:
            txt.append("Densidades atribuídas: " + ", ".join(
                f"{k} = {v['valor']:g} (preencher)" if isinstance(v, dict) else f"{k} = {v:g}" for k, v in p.densidades.items()))
        if p.bolus:
            txt.append("<b>BOLUS:</b> " + "; ".join(f"{b['nome']} ({b['espessura_mm']:g} mm, campos "
                                                    f"{', '.join(b['campos'])})" for b in p.bolus))
        el.append(Paragraph(" · ".join(txt), normal))
    el.append(Paragraph("Campos", sub))
    _, tempos = tempo_feixe(s)
    tmap = dict(tempos)
    linhas = [["Campo", "Pai", "Gantry", "Colim.", "Mesa", "Peso", "UM", "SSD (cm)", "Jaw X (mm)", "Jaw Y (mm)",
               "Seg./PC", "Tempo"]]
    for c in p.campos:
        g_txt = (f"{c.gantry:.0f}→{c.arco_fim:.0f} {c.sentido or ''}" if c.e_arco else f"{c.gantry:.1f}")
        linhas.append([c.nome, c.campo_pai or "", g_txt, f"{c.colimador:.1f}", f"{c.mesa:.1f}",
                       _f(c.peso, 3), _f(c.mu), _f(c.ssd_mm / 10 if c.ssd_mm else None),
                       f"{_f(c.jaw_x[0])} / {_f(c.jaw_x[1])}" if c.jaw_x else "—",
                       f"{_f(c.jaw_y[0])} / {_f(c.jaw_y[1])}",
                       str(len(c.pontos_controle) if c.pontos_controle else (len(c.segmentos) if c.segmentos else 1)),
                       f"{tmap.get(c.nome, 0):.2f} min"])
    linhas.append(["Total", "", "", "", "", "", f"{um_tot:.1f}", "", "", "", "", f"{t_tot:.1f} min"])
    t = Table(linhas, repeatRows=1)
    t.setStyle(estilo_tab)
    el.append(t)
    if s.dose_atualizada:
        centro = None
        alvo_n = pr.estrutura_alvo
        if alvo_n and alvo_n in s.estruturas and s.estruturas[alvo_n].mascara.any():
            try:
                centro = s.info_estrutura(alvo_n)["centro_mm"]
            except Exception:  # noqa: BLE001
                centro = None
        nv = alvos_com_dose(s)
        tit = ("Distribuição de dose — isodose de prescrição" + (f" ({nv[0][1]:g} Gy em {nv[0][0]})" if len(nv) == 1 else
               " de cada alvo (" + "; ".join(f"{n}: {d:g} Gy" for n, d in nv) + ")" if nv else ""))
        el.append(KeepTogether([Paragraph(tit, sub), Image(io.BytesIO(_fig_tres_vistas(s, centro if len(nv) <= 1 else None)),
                                                           180 * mm, 67 * mm)]))
        el.append(KeepTogether([Paragraph("Histograma dose-volume", sub), Image(io.BytesIO(_fig_dvh(s)), 150 * mm, 77 * mm)]))
        # a tabela de dose por estrutura saiu: as restrições abaixo já trazem o que se confere em cada uma; do alvo
        # ficam os números de cobertura
        alvos_t = [n for n, _ in nv] or ([alvo_n] if alvo_n else [])
        lin = [["Alvo", "Prescrição", "Volume (cc)", "Dmin", "D98", "D95", "Dmédia", "D2", "Dmax"]]
        doses_nv = dict(nv)
        for n in alvos_t:
            h = r["dvh"].get(n)
            if h:
                lin.append([n, f"{doses_nv.get(n, pr.dose_total_gy):g} Gy", _f(h.get("volume_cc")),
                            *(_f(h.get(k), 2) for k in ("Dmin", "D98", "D95", "Dmean", "D2", "Dmax"))])
        if len(lin) > 1:
            el.append(Paragraph("Cobertura dos alvos (Gy)", sub))
            t = Table(lin, repeatRows=1)
            t.setStyle(estilo_tab)
            el.append(t)
        rr = r.get("restricoes") or {}
        if rr.get("resultados"):
            el.append(Paragraph(f"Restrições de dose — {rr.get('protocolo', '')}", sub))
            for a in rr.get("avisos", []):
                el.append(Paragraph(f"<font color='#b06000'>{a}</font>", normal))
            lin = [["Estrutura", "TG-263", "Métrica", "Limite", "Valor", "Tipo", "Situação", "Fonte"]]
            for q in rr["resultados"]:
                sit = "ok" if q["ok"] else ("NÃO CUMPRE" if q["tipo"] == "limite" else "acima do objetivo")
                lin.append([q["estrutura"][:22], q["tg263"], q["metrica"], f"{q['op']} {q['limite']:g} {q['unidade']}",
                            f"{q['valor']:.2f}", q["tipo"], sit, Paragraph(f"<font size=6>{q['fonte']}</font>", normal)])
            t = Table(lin, repeatRows=1, colWidths=[30 * mm, 18 * mm, 16 * mm, 38 * mm, 14 * mm, 14 * mm, 24 * mm, 26 * mm])
            t.setStyle(estilo_tab)
            el.append(t)
        pts = [x for x in (s.resumo()["plano"]["pontos"] or [])]
        if pts:
            el.append(Paragraph("Pontos de referência (dose do plano completo)", sub))
            lin = [["Ponto", "x, y, z (mm)", "Dose (Gy)", "% prescr."] + [c.nome for c in p.campos][:8]]
            for q in pts:
                lin.append([q["nome"], ", ".join(f"{v:.1f}" for v in q["xyz"]), _f(q["total_gy"], 2), _f(q["pct"])]
                           + [_f(q["campos"].get(c.nome), 2) for c in p.campos][:8])
            t = Table(lin, repeatRows=1)
            t.setStyle(estilo_tab)
            el.append(t)
    try:
        from tps.app.checklist import checklist
        chk = checklist(s) if s.dose_atualizada else []
    except Exception:  # noqa: BLE001
        chk = []
    if chk:
        el.append(Paragraph("Checklist do plano", sub))
        lin = [["", "Item", "Detalhe"]]
        for i in chk:
            lin.append([{"ok": "OK", "aviso": "!", "erro": "X"}[i["estado"]], i["titulo"],
                        Paragraph(f"<font size=7>{i['detalhe']}</font>", normal)])
        t = Table(lin, repeatRows=1, colWidths=[8 * mm, 60 * mm, 112 * mm])
        t.setStyle(estilo_tab)
        el.append(t)
    if s.dose_atualizada and p.tecnica in ("3D", "DCA"):
        try:
            cq = s.cq_por_calculo()
        except Exception:  # noqa: BLE001
            cq = None
        if cq and cq.get("itens"):
            el.append(Paragraph("Complexidade e CQ por cálculo independente — "
                                + ("dentro dos critérios" if cq["elegivel"] else "fora dos critérios (CQ por medida)")
                                + ("" if cq.get("confirmado") else " (critérios ainda não confirmados pela clínica)"), sub))
            lin = [["Critério", "Plano", "Limite", ""]]
            for i in cq["itens"]:
                lin.append([Paragraph(f"<font size=7>{i['nome']}</font>", normal),
                            "—" if i["valor"] is None else f"{i['valor']:g} {i['unidade']}", i["limite"],
                            "OK" if i["ok"] else "X"])
            t = Table(lin, repeatRows=1, colWidths=[90 * mm, 35 * mm, 45 * mm, 10 * mm])
            t.setStyle(estilo_tab)
            el.append(t)
    if r.get("conferencia_um"):
        el.append(Paragraph("Conferência independente de UM (tabelas TMR/Sc/Sp/OAR)", sub))
        el.append(Paragraph("<font size=7>Segunda conta, sem o motor de dose: dose por UM num ponto pelas tabelas medidas "
                            "(TMR, Sc, Sp, razão fora do eixo), com quadrado equivalente da abertura, profundidade "
                            "radiológica pela TC e soma de Clarkson por segmento em IMRT/VMAT. Tolerância 3% por campo "
                            "(5% no ponto composto de IMRT/VMAT).</font>", normal))
        lin = [["Campo", "Motor (cGy/UM)", "Tabela (cGy/UM)", "Diferença", "Situação"]]
        for k in r["conferencia_um"]:
            lin.append([k["campo"], f"{k['motor_cgy_um']:.4f}", f"{k['tabela_cgy_um']:.4f}", f"{k['dif_pct']:+.2f}%",
                        "dentro de 3%" if k["ok"] else "FORA DA TOLERÂNCIA"])
        t = Table(lin, repeatRows=1)
        t.setStyle(estilo_tab)
        el.append(t)
    if p.historico:
        el.append(Paragraph("Histórico: " + " · ".join(f"{h['evento']} {h.get('usuario', '')} {h.get('quando', '')}"
                                                       for h in p.historico), normal))
    el.append(Paragraph("Aprovação", sub))
    ae = getattr(s, "estruturas_aprovadas", None)
    el.append(Paragraph(f"Estruturas aprovadas por <b>{ae.get('por')}</b>"
                        f"{' (' + ae['papel'] + ')' if ae.get('papel') else ''} em {ae.get('quando')}" if ae else
                        "Estruturas: <font color='#b06000'>sem aprovação registrada</font>", normal))
    ap = p.aprovacao
    destaque = ParagraphStyle("ap", parent=normal, fontName="Helvetica-Bold", fontSize=11, leading=14,
                              backColor=colors.HexColor("#ffe94d"), borderColor=colors.HexColor("#b39b00"),
                              borderWidth=0.8, borderPadding=6, spaceBefore=6, spaceAfter=8)
    el.append(Paragraph(f"APROVADO POR {ap['usuario']} ({ap['papel']}) em {ap['quando']}" if ap else
                        "<font color='#b00020'>PLANO NÃO APROVADO</font>", destaque))
    if ap:
        el.append(Paragraph(f"<font size=7>hash do plano: {ap['hash']}</font>", normal))
    ju = (ap or {}).get("conferencia_um_justificativa")
    if ju:
        campos_ju = ", ".join(f"{x['campo']} {x['dif_pct']:+.1f}%" for x in ju["campos"])
        el.append(Paragraph("<font color='#b06000'><b>Aprovado com conferência independente de UM fora da "
                            f"tolerância</b> ({campos_ju}) — justificativa de {ju['usuario']}: "
                            f"{ju['justificativa']}</font>", normal))
    jc = (ap or {}).get("checklist_justificativa")
    if jc:
        el.append(Paragraph("<font color='#b06000'><b>Aprovado com pendências no checklist</b> ("
                            f"{', '.join(jc['itens'])}) — justificativa de {jc['usuario']}: {jc['justificativa']}</font>",
                            normal))
    buf = io.BytesIO()

    def rodape(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(15 * mm, 8 * mm, f"TPS {__version__} — {p.rotulo} — {s.paciente.get('id', '')}")
        canvas.drawRightString(195 * mm, 8 * mm, f"página {doc.page}")
        canvas.restoreState()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                      bottomMargin=14 * mm, title=f"Plano {p.rotulo}").build(el, onFirstPage=rodape, onLaterPages=rodape)
    return buf.getvalue()


# ------------------------------------------------------------------ relatório para o médico
_RE_ALVO = re.compile(r"^z?(PTV|CTV|GTV|ITV)", re.IGNORECASE)
_RE_NUM = re.compile(r"(\d+(?:[.,]\d+)?)")


def alvos_com_dose(s) -> list[tuple[str, float]]:
    """Os alvos do plano e a dose prescrita em cada um, do maior para o menor nível (no máximo três níveis).

    Fontes, nesta ordem: os objetivos de alvo da otimização; o alvo da prescrição; e os PTV/CTV com a dose no nome
    (PTV45, PTV_50, PTVPelve45@25). De cada nível de dose fica um alvo — o da prescrição, se for o dele; senão o
    maior. Serve para os cortes do relatório mostrarem a isodose de prescrição de cada alvo."""
    p, pr = s.plano, s.plano.prescricao
    rx = float(pr.dose_total_gy)
    cand: dict[str, float] = {}
    for o in (getattr(p, "objetivos_imrt", None) or []):
        if o.get("tipo") == "alvo" and o.get("estrutura") in s.estruturas:
            try:
                cand[o["estrutura"]] = float(o["dose_gy"])
            except (TypeError, ValueError, KeyError):
                pass
    for n, e in s.estruturas.items():
        if n in cand or not _RE_ALVO.match(n):
            continue
        nums = [float(x.replace(",", ".")) for x in _RE_NUM.findall(n.split("@")[0])]
        nums = [(v / 100.0 if v > 1.5 * rx and v / 100.0 <= 1.3 * rx else v) for v in nums]      # PTV4500 (cGy)
        nums = [v for v in nums if 0.2 * rx <= v <= 1.3 * rx]
        if nums:
            cand[n] = nums[-1]
    dos_objetivos = {o.get("estrutura") for o in (getattr(p, "objetivos_imrt", None) or []) if o.get("tipo") == "alvo"}
    if pr.estrutura_alvo and pr.estrutura_alvo in s.estruturas and pr.estrutura_alvo not in dos_objetivos:
        cand[pr.estrutura_alvo] = rx                      # o alvo da prescrição leva a dose da prescrição
    niveis: dict[float, str] = {}
    for n, d in cand.items():
        if not s.estruturas[n].mascara.any():
            continue
        k = round(d, 1)
        atual = niveis.get(k)
        if atual is None or n == pr.estrutura_alvo or (atual != pr.estrutura_alvo and
                                                        s.estruturas[n].mascara.sum() > s.estruturas[atual].mascara.sum()):
            niveis[k] = n
    out = sorted(((n, d) for d, n in niveis.items()), key=lambda t: -t[1])[:3]
    return out


def _fig_tres_vistas(s, centro=None) -> bytes:
    """Axial, coronal e sagital com a ISODOSE DE PRESCRIÇÃO. SRS-REL-012.

    Um nível de dose: os três cortes passam pelo centro do alvo e mostram a isodose da dose prescrita (linha grossa),
    a de 95% dela (tracejada) e a de 107%. Mais de um alvo com doses diferentes: cada corte fica com um alvo — passa
    pelo centro dele e mostra a prescrição dele —, de modo que o conjunto mostra todos os alvos cobertos (com dois
    níveis, o axial e o sagital ficam com o de maior dose e o coronal com o outro)."""
    g, p = s.grade, s.plano
    cx, cy, cz = s.ct.axes()
    rx = p.prescricao.dose_total_gy
    tot = s.dose_fx * p.prescricao.fracoes if s.dose_atualizada else None          # Gy no tratamento inteiro
    alvos = alvos_com_dose(s) if tot is not None else []
    iso0 = np.asarray(centro if centro is not None else (s.isocentro or p.campos[0].isocentro_mm), float)

    def centro_de(nome):
        m = s.estruturas[nome].mascara
        kk, jj, ii = np.nonzero(m)
        return np.array([g.x[ii].mean(), g.y[jj].mean(), g.z[kk].mean()])

    if not alvos:
        por_vista = [(None, rx, iso0)] * 3
    elif len(alvos) == 1:
        c = centro_de(alvos[0][0]) if centro is None else iso0
        por_vista = [(alvos[0][0], alvos[0][1], c)] * 3
    elif len(alvos) == 2:
        por_vista = [(alvos[0][0], alvos[0][1], centro_de(alvos[0][0])), (alvos[1][0], alvos[1][1], centro_de(alvos[1][0])),
                     (alvos[0][0], alvos[0][1], centro_de(alvos[0][0]))]
    else:
        por_vista = [(n, d, centro_de(n)) for n, d in alvos]
    corpo = s._corpo()
    kk, jj, ii = np.nonzero(corpo)
    quadro = [(g.x[ii.min()] - 8, g.x[ii.max()] + 8), (g.y[jj.min()] - 8, g.y[jj.max()] + 8), (g.z[kk.min()], g.z[kk.max()])]
    if alvos:
        uni = np.zeros_like(corpo)
        for n, _d in alvos:
            uni |= s.estruturas[n].mascara
        ka = np.nonzero(uni.any(axis=(1, 2)))[0]
        quadro[2] = (max(quadro[2][0], g.z[ka.min()] - 70), min(quadro[2][1], g.z[ka.max()] + 70))
    larg = [quadro[0][1] - quadro[0][0], quadro[0][1] - quadro[0][0], quadro[1][1] - quadro[1][0]]
    fig, axs = plt.subplots(1, 3, figsize=(10.5, 3.9), dpi=170, gridspec_kw={"width_ratios": [max(1.0, w) for w in larg]})
    cor_rx, cor_95, cor_107, cor_outros = "#ffd400", "#00c8ff", "#ff2d55", "#ffffff"
    for ax, v, (alvo, dose, c) in zip(axs, ("axial", "coronal", "sagital"), por_vista):
        if v == "axial":
            kc, kg = int(np.argmin(np.abs(cz - c[2]))), int(np.argmin(np.abs(g.z - c[2])))
            img, ext, hh = s.ct.hu[kc], [cx[0], cx[-1], cy[-1], cy[0]], (g.x, g.y)
            dd = tot[kg] if tot is not None else None
            masc = lambda m: m[kg]  # noqa: E731
        elif v == "coronal":
            kc, kg = int(np.argmin(np.abs(cy - c[1]))), int(np.argmin(np.abs(g.y - c[1])))
            img, ext, hh = s.ct.hu[:, kc, :], [cx[0], cx[-1], cz[0], cz[-1]], (g.x, g.z)
            dd = tot[:, kg, :] if tot is not None else None
            masc = lambda m: m[:, kg, :]  # noqa: E731
        else:
            kc, kg = int(np.argmin(np.abs(cx - c[0]))), int(np.argmin(np.abs(g.x - c[0])))
            img, ext, hh = s.ct.hu[:, :, kc], [cy[0], cy[-1], cz[0], cz[-1]], (g.y, g.z)
            dd = tot[:, :, kg] if tot is not None else None
            masc = lambda m: m[:, :, kg]  # noqa: E731
        ax.imshow(img, cmap="gray", extent=ext, origin=None if v == "axial" else "lower", aspect="equal",
                  vmin=-200, vmax=300)                              # janela fixa: igual nos três cortes
        if dd is not None:
            wash = np.ma.masked_less(dd, 0.5 * dose)
            ax.imshow(wash, cmap="jet", alpha=0.25, vmin=0.5 * dose, vmax=max(1.1 * rx, float(np.nanmax(dd))),
                      extent=[hh[0][0], hh[0][-1], hh[1][-1], hh[1][0]] if v == "axial" else
                      [hh[0][0], hh[0][-1], hh[1][0], hh[1][-1]], origin=None if v == "axial" else "lower")
            for n2, d2 in alvos:                                   # prescrição dos outros alvos, fina
                if abs(d2 - dose) > 1e-6:
                    ax.contour(hh[0], hh[1], dd, levels=[d2], colors=[cor_outros], linewidths=0.6, linestyles="dotted")
            ax.contour(hh[0], hh[1], dd, levels=[0.95 * dose], colors=[cor_95], linewidths=0.8, linestyles="dashed")
            if float(np.nanmax(dd)) > 1.07 * dose and abs(dose - rx) < 1e-6:
                ax.contour(hh[0], hh[1], dd, levels=[1.07 * dose], colors=[cor_107], linewidths=0.8)
            ax.contour(hh[0], hh[1], dd, levels=[dose], colors=[cor_rx], linewidths=1.6)
        for n, e in s.estruturas.items():
            if e.tipo.upper() == "EXTERNAL":
                continue
            m = masc(e.mascara)
            if m.any():
                ax.contour(hh[0], hh[1], m.astype(float), levels=[0.5], colors=[np.array(e.cor) / 255],
                           linewidths=1.3 if n == alvo else 0.7)
        ii = np.asarray(s.isocentro or iso0, float)
        pis = {"axial": (ii[0], ii[1]), "coronal": (ii[0], ii[2]), "sagital": (ii[1], ii[2])}[v]
        ax.plot(*pis, "r+", ms=8)
        ax.set_title(f"{v.capitalize()}" + (f" — {alvo}: {dose:g} Gy" if alvo else f" — {dose:g} Gy"), fontsize=8)
        ax.set_xticks([])
        ax.set_yticks([])
        # enquadra no paciente (e, em z, nos alvos com folga): o desenho usa a área toda do quadro
        (x0, x1), (y0, y1), (z0, z1) = quadro
        if v == "axial":
            ax.set_xlim(x0, x1)
            ax.set_ylim(y1, y0)
        elif v == "coronal":
            ax.set_xlim(x0, x1)
            ax.set_ylim(z0, z1)
        else:
            ax.set_xlim(y0, y1)
            ax.set_ylim(z0, z1)
    from matplotlib.lines import Line2D
    itens = [(Line2D([0], [0], color=cor_rx, lw=2.0), "dose de prescrição do alvo do corte (100%)"),
             (Line2D([0], [0], color=cor_95, lw=1.0, ls="dashed"), "95% dela")]
    if len(alvos) > 1:
        itens.append((Line2D([0], [0], color="#888888", lw=0.8, ls="dotted"), "prescrição dos outros alvos"))
    itens.append((Line2D([0], [0], color=cor_107, lw=1.0), "107%"))
    fig.legend([i[0] for i in itens], [i[1] for i in itens], loc="lower center", ncol=len(itens), fontsize=7, frameon=False)
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def relatorio_medico_pdf(s, usuario: dict | None = None) -> bytes:
    """Resumo para o médico aprovar ou pedir mudanças sem abrir o TPS: sempre uma página."""
    p = s.plano
    if p is None or not s.dose_atualizada:
        raise ValueError("Calcule a dose antes de gerar o relatório para o médico")
    est = getSampleStyleSheet()
    normal = ParagraphStyle("n", parent=est["Normal"], fontSize=8, leading=10)
    titulo = ParagraphStyle("t", parent=est["Heading1"], fontSize=12, spaceAfter=1, spaceBefore=0)
    sub = ParagraphStyle("s", parent=est["Heading2"], fontSize=9, spaceBefore=4, spaceAfter=2)
    estilo_tab = TableStyle([("FONTSIZE", (0, 0), (-1, -1), 6.5), ("LEADING", (0, 0), (-1, -1), 7.5),
                             ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                             ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                             ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8edf3")),
                             ("ALIGN", (1, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])
    pr = p.prescricao
    r = s.resultado
    corpo = s._corpo()
    el = [Paragraph(f"{s.paciente.get('nome', '')} ({s.paciente.get('id', '')}) — plano {p.rotulo}", titulo),
          Paragraph(f"<b>{pr.dose_total_gy:g} Gy em {pr.fracoes} frações</b> ({pr.dose_fracao_gy:.2f} Gy/fx) · alvo "
                    f"{pr.estrutura_alvo or '—'} · {len([c for c in p.campos if not c.campo_pai])} campos "
                    f"({', '.join(f'{c.gantry:.0f}°' for c in p.campos if not c.campo_pai)}) · {s.maquina.energia} · "
                    f"{_algoritmo_txt(p)} · "
                    f"Dmax {r['dmax_gy']:.2f} Gy ({r['dmax_gy'] / pr.dose_total_gy * 100:.1f}%) · "
                    f"{'APROVADO pela física' if p.aprovacao else 'em revisão'} · {dt.datetime.now():%d/%m/%Y %H:%M}"
                    f" · TPS {__version__} (não liberado para uso clínico)", normal),
          Spacer(1, 3), Image(io.BytesIO(_fig_tres_vistas(s)), 180 * mm, 67 * mm)]
    # cobertura de cada alvo, na dose prescrita nele
    nv = alvos_com_dose(s) or ([(pr.estrutura_alvo, pr.dose_total_gy)] if pr.estrutura_alvo else [])
    tot = s.dose_fx * pr.fracoes
    lin = [["Alvo", "Prescrição", "V95%", "V100%", "D98", "D95", "D50", "D2", "Dmax"]]
    for n, d in nv:
        h = r["dvh"].get(n)
        if not h:
            continue
        mk = s.estruturas[n].mascara
        lin.append([n, f"{d:g} Gy", f"{float((tot[mk] >= 0.95 * d).mean() * 100):.1f}%",
                    f"{float((tot[mk] >= d).mean() * 100):.1f}%",
                    *(f"{h.get(k, float('nan')):.2f}" for k in ("D98", "D95", "D50", "D2", "Dmax"))])
    if len(lin) > 1:
        t = Table(lin)
        t.setStyle(estilo_tab)
        el += [Paragraph("Cobertura (doses em Gy; V95% e V100% em relação à prescrição de cada alvo)", sub), t]
    rr = (r.get("restricoes") or {}).get("resultados") or []
    orgaos = [q for q in rr if q.get("tg263") != "alvo"]
    tab_org = None
    if orgaos:
        lin = [["Órgão", "Métrica", "Limite", "Valor", ""]]
        estilos = list(estilo_tab.getCommands())
        for i, q in enumerate(orgaos, start=1):
            sit = "OK" if q["ok"] else ("NÃO CUMPRE" if q["tipo"] == "limite" else "acima")
            cor = "#d9f2d9" if q["ok"] else ("#f8d0d0" if q["tipo"] == "limite" else "#fff0c0")
            estilos.append(("BACKGROUND", (4, i), (4, i), colors.HexColor(cor)))
            lin.append([q["estrutura"][:20], q["metrica"], f"{q['op'].replace('<=', '≤').replace('>=', '≥')} "
                        f"{q['limite']:g} {q['unidade']}", f"{q['valor']:.2f}", sit])
        tab_org = Table(lin, repeatRows=1, colWidths=[27 * mm, 15 * mm, 19 * mm, 12 * mm, 15 * mm])
        tab_org.setStyle(TableStyle(estilos))
    # DVH e órgãos de risco lado a lado: é o que faz o relatório caber numa página
    dvh = Image(io.BytesIO(_fig_dvh(s, compacto=True)), 90 * mm, 62 * mm)
    if tab_org is not None:
        lado = Table([[[Paragraph("Histograma dose-volume", sub), dvh], [Paragraph("Órgãos de risco", sub), tab_org]]],
                     colWidths=[91 * mm, 89 * mm])
        lado.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                  ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
        el.append(lado)
    else:
        el += [Paragraph("Histograma dose-volume", sub), dvh]
    try:
        from tps.app.checklist import checklist
        pend = [i for i in checklist(s) if i["estado"] != "ok"]
    except Exception:  # noqa: BLE001
        pend = []
    if pend:
        el.append(Paragraph("Pontos de atenção da física", sub))
        for i in pend:
            el.append(Paragraph(f"{'✗' if i['estado'] == 'erro' else '!'} <b>{i['titulo']}</b>: {i['detalhe']}", normal))
    el += [Spacer(1, 5), Paragraph("Parecer médico", sub),
           Paragraph("(  ) Aprovo o plano &nbsp;&nbsp;&nbsp; (  ) Solicito alterações: "
                     "________________________________________________", normal), Spacer(1, 10),
           Paragraph("Assinatura / CRM: ______________________________ &nbsp;&nbsp; Data: ____/____/______", normal)]
    # sempre uma página só: se ainda assim passar (muitos órgãos, muitas pendências), o conteúdo é reduzido para caber
    el = [KeepInFrame(180 * mm, 268 * mm, el, mode="shrink")]
    buf = io.BytesIO()

    def rodape(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawString(15 * mm, 8 * mm, f"Relatório para o médico — {p.rotulo} — {s.paciente.get('id', '')}")
        canvas.drawRightString(195 * mm, 8 * mm, f"página {doc.page}")
        canvas.restoreState()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=11 * mm,
                      bottomMargin=13 * mm, title=f"Plano {p.rotulo} — médico").build(el, onFirstPage=rodape,
                                                                                    onLaterPages=rodape)
    return buf.getvalue()
