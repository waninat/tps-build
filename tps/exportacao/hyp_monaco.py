"""Prescrição IMRT do Monaco (.hyp) com as funções de custo do plano. SRS-EXP-032.

O DICOM não leva objetivos de otimização; no Monaco eles ficam no arquivo .hyp do plano/modelo (texto, CRLF).
Este módulo grava um .hyp com a mesma estrutura de um .hyp salvo pelo Monaco 6.1.4 do serviço (pelve VMAT, Precise):
!LAYERING, um !VOIDEF por estrutura com os !COSTFUNCTION, motores de dose, feixes e os parâmetros de sequenciamento.

Só entram as funções cujo código foi visto em .hyp do Monaco (pelve e mama): qp (Target Penalty), o_q (Quadratic
Overdose), mxd (Maximum Dose), se (Serial) e pa (Parallel: refdose = dose de referência, isoconstraint = dano médio
em %, exponent = k). O objetivo de DVH máximo (V_d ≤ v%) vira Parallel com a dose d e v% — equivalência aproximada,
a usual no Monaco. Underdose DVH NÃO é gravada (código não confirmado): sai na lista `fora`. Os pesos
(multiplicadores) são recalculados pelo Monaco ao otimizar.

NÃO VALIDADO no Monaco. A 1ª linha (identificador) é igual nos dois exemplos, de planos diferentes: não é soma de
verificação.
"""
from __future__ import annotations

from pathlib import Path

CABECALHO = "000610b6"
_CAMPOS = ("usedensity=0", "effectweighting=0", "totalvolume=0", "sanesurfacedose={sane}", "multicriterial=0",
           "robustoptimization=0", "robustprobability=100", "relaxfirst=0", "usebiasdose=1", "alpha={alpha}",
           "beta_alpha=0", "celldensity=0", "refdose={refdose}", "functreserve=50", "volumeisrelative=1",
           "refvolume={refvolume}", "occupiedvolume=0", "exponent={exponent}", "thresholddose={threshold}",
           "isoconstraint={iso}", "isoeffect=0", "relativeimpact=0", "status=1", "manual=0", "weight={weight}",
           "paramtype=dose", "RBElikefactor=0", "dosethresholdforLET=0", "groupmargins=0")
_RODAPE = """!MINHOUNSFIELDINVOI    -200
!MINDENSINVOI    1
!DOSEGRIDSIZE    {grade}
!MINFIELDSIZE    200
!MINAREADIFFERENCE    0
!GRADEOFSMOOTHING    Medium
!HIDELEAFGAP    0
!SURFACEMARGIN    3
!AUTOFLASHMARGIN    2
!MCVARPERPLAN    1
!MCSEGMENTVARIANCE    0.01
!MCVARIANCE    0.01
!DOSETOMEDIUM    1
!FORCEWATER    0
!STORECOUCHCOILDOSE    0
!ISOCENTRE    coordinate={iso}
!PARETOMODE    0
!SHAPEOPTIMIZATION    1
!CFSHAPEOPTIMIZATION    0
!CONSTDOSERATE    0
!DMLCMAXCP    30
!VMATMAXCP    360
!MAXSWEEPEFFICIENCY    1
!MINWIDTH    8
!MAXCPFORSTATIC    250
!TARGETEDGE    Normal
!AVOIDANCEEDGE    Normal
!MAXNARCS    {narcs}
!FORCEBEAMSTOPS    1
!MINMUPERCP    2
!NUMBEROFHISTORIES    50000
!PROTON_PB_APPLY_NUCLEAR_SCATTERING    1
!PROTON_PB_KERNEL_NUCLEAR_SCATTERING    1
!PROTON_PB_FINAL_NUCLEAR_SCATTERING    1
!PROTON_PB_SPOT_DECOMPOSITION    1
!PROTON_MC_FINAL_DOSE_THRESHOLD    5
!PROTON_MC_PARTICLES_PER_BEAM    10000000000
!PROTON_MC_UNCERTAINTY_PER_BEAM    1
!PROTON_MC_KERNEL_DOSE_THRESHOLD    5
!PROTON_MC_PARTICLES_PER_SPOT    10000000
!PROTON_MC_UNCERTAINTY_PER_SPOT    1
!PROTON_RBE_MODEL_ID    
!PROTON_KERNEL_ALGORITHM    0
!PILOT_BEAMLETS    1
!MAX_SHAPE_LOOPS    11
!PROTON_OPT_TOLERANCE    0.001
!PROTON_OPT_MAX_ITERATIONS    200
!PROTON_BEAM_DOSE_UNIFORMITY    0
!PROTON_USE_UNIFORMITY_FOR_IMPT    0
!IDOSE_RBE_MODEL_ID    
!IDOSE_NUCLEAR_INTERACTION    0
!IDOSE_SPOT_MODE    1
!IDOSE_CALC_ALGO    4
!CS_KERNEL_GENERATION_PRECISION    3
!CS_FINAL_CALCULATION_PRECISION    3
!ISPHANTOMMATERIAL    1
!MC_THRESHOLD_OBJ    0
!PROTON_OPT_COST_FUNCTION_TOLERANCE    0.050000000000000003
!PROTON_OPT_COST_FUNCTION_MAX_ITERATIONS    200
!PROTON_SPOT_MAX_MU    12
!PROTON_SPOT_MIN_MU    0.01
!PROTON_SPOT_MACHINE_RESOLUTION    0.01
!PROTON_SPOT_MAX_MU_IS_CHECKED    0
!PROTON_SPOT_MIN_MU_IS_CHECKED    0
!PROTON_SPOT_MACHINE_RESOLUTION_IS_CHECKED    0
!CALCULATE_LET    0
!CALCULATE_KERNEL_LET    0
!PROTON_SMOOTHING_LEVEL    0
"""


def _n(x: float) -> str:
    return f"{float(x):.10g}"


def _cf(tipo: str, iso: float, threshold: float = 1.0, exponent: float = 1.0, refvolume: float = 0.0,
        refdose: float = 0.0, weight: float = 0.01, alvo_margem: tuple | None = None, alpha: float = 0.0,
        sane: int = 0, encolher_oars: int = 0) -> list[str]:
    v = {"sane": sane, "alpha": _n(alpha), "refdose": _n(refdose), "refvolume": _n(refvolume),
         "exponent": _n(exponent), "threshold": _n(threshold), "iso": _n(iso), "weight": _n(weight)}
    li = ["    !COSTFUNCTION", f"        type={tipo}"] + ["        " + c.format(**v) for c in _CAMPOS]
    if alvo_margem:
        li += ["        !SHRINKMARGINTARGET", f"            shrinkmargintarget={alvo_margem[0]}",
               f"            targetmargin={_n(alvo_margem[1])}", "        !END"]
    return li + [f"        applyshrinkmargintooars={encolher_oars}", "        oarsmargin=0", "    !END"]


def funcoes(objetivos: list[dict], alvo_principal: str) -> tuple[dict, list]:
    """{estrutura: [linhas das funções de custo]} e a lista dos objetivos que ficaram de fora."""
    por: dict[str, list] = {}
    fora = []
    alvos = {o.get("estrutura") for o in objetivos or [] if o.get("tipo") in ("alvo", "min")}
    for o in objetivos or []:
        n, t = str(o.get("estrutura") or ""), o.get("tipo", "")
        try:
            d = float(o.get("dose_gy"))
        except (TypeError, ValueError):
            continue
        v = o.get("volume_pct")
        v = None if v in (None, "") else float(v)
        m = None if n in alvos else (alvo_principal, 0.0)
        li = por.setdefault(n, [])
        if t == "alvo":
            li += _cf("qp", d, refvolume=0.95, weight=1.0, sane=1)
            li += _cf("o_q", 0.5, threshold=round(1.07 * d, 2), encolher_oars=1)
        elif t == "min":
            li += _cf("qp", d, refvolume=0.98, weight=1.0, sane=1)
        elif t == "max" and o.get("restrito"):
            li += _cf("mxd", d, alvo_margem=m)
        elif t == "max":
            li += _cf("o_q", 0.25, threshold=d, alvo_margem=m)
        elif t == "media":
            li += _cf("se", d, exponent=1, refdose=100, alvo_margem=m)
        elif t == "serial":
            li += _cf("se", d, exponent=v if v else 8, refdose=100, alvo_margem=m)
        elif t in ("paralelo", "dvh"):
            li += _cf("pa", v if v is not None else 50.0, exponent=3, refdose=d, alvo_margem=m)
        else:
            fora.append(o)
    return {n: li for n, li in por.items() if li}, fora


def gravar(destino: str | Path, objetivos: list[dict], alvo_principal: str, dose_total_gy: float, fracoes: int,
           isocentro_dicom_mm, feixes: list[dict], corpo: str | None = None, grade_mm: float = 3.0,
           tecido_normal: bool = True) -> tuple[Path, list]:
    """feixes: [{"descricao", "gantry", "arco_graus" (0 = estático), "colimador", "mesa"}].
    corpo + tecido_normal: funções do contorno externo como no modelo do serviço (Quadratic Overdose na prescrição,
    Maximum Dose a 107% e Maximum Dose a 98% a 2 cm do alvo). Devolve (arquivo, objetivos que ficaram de fora)."""
    por, fora = funcoes(objetivos, alvo_principal)
    rx = float(dose_total_gy)
    if corpo and tecido_normal and corpo not in por:
        por[corpo] = (_cf("o_q", 0.05, threshold=rx, weight=0.1, alpha=0.25, alvo_margem=(alvo_principal, 0.0))
                      + _cf("mxd", round(1.07 * rx, 2))
                      + _cf("mxd", round(0.98 * rx, 2), alvo_margem=(alvo_principal, 20.0), encolher_oars=1))
    alvos = [o.get("estrutura") for o in objetivos or [] if o.get("tipo") in ("alvo", "min")]
    ordem = list(dict.fromkeys([a for a in alvos if a in por] + [n for n in por if n != corpo]))
    if corpo in por:
        ordem.append(corpo)
    L = [CABECALHO, "!LAYERING"] + [f"    {n}" + ("" if n == corpo else ":T") for n in ordem] + ["!END"]
    for n in ordem:
        L += ["!VOIDEF", f"    name={n}", "    storenodose=0", "    conformalavoidance=0"] + por[n] + ["!END"]
    L += ["!DOSE_ENGINES", "    PB=e1    machinename=linac.rpb", "    MC=e2    machinename=linac.bdt",
          "    CC=CC_id    machinename=CC_machine", "    EM=oemc    machinename=oemc_mod", "!END",
          "!MOD_EQUIPMENT", "    minMU=4", "    targetDoseRate=3.3333333333333335", "    size=10x2.9999999999999996",
          "!END", "!BEAMS"]
    for f in feixes:
        arco = float(f.get("arco_graus") or 0.0)
        L += ["    !BEAMDEF", f"        description={f.get('descricao', '')}", "        primary=e1", "        secondary=e2",
              "        conformalRT=0", f"        dynamiccollimators={1 if arco else 0}", "        hadron=0",
              "        proton_opt_type=0", f"        arc={_n(arco)}", f"        arcincrement={30 if arco else 0}",
              f"        gantry={_n(f.get('gantry', 0))}", f"        couch={_n(f.get('mesa', 0))}",
              f"        collimator={_n(f.get('colimador', 0))}", "    !END"]
    x, y, z = (float(v) for v in isocentro_dicom_mm)
    L += ["!END", f"!FRACTIONS    {int(fracoes)}", f"!PRESCRIPTION    {_n(rx)}"]
    L += _RODAPE.format(grade=_n(grade_mm), iso=f"{_n(x)}, {_n(z)}, {_n(-y)}",      # Monaco: (x, z, −y) do DICOM
                        narcs=max(1, sum(1 for f in feixes if f.get("arco_graus")))).splitlines()
    destino = Path(destino)
    destino.write_bytes(("\r\n".join(L) + "\r\n").encode("latin-1", "replace"))
    return destino, fora
