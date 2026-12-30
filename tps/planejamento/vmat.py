"""VMAT para Elekta (Precise MLCi e Synergy Agility): arcos com MLC dinâmico e taxa de dose variável. SRS-VMT-001.

Três etapas, como os sistemas comerciais (Monaco e Eclipse fazem variantes disso):
  1. Fluência por setor: o arco é dividido em setores (padrão 40°); cada setor vira um "campo" no meio do setor,
     conformado ao alvo, e as fluências de todos são otimizadas juntas com o mesmo custo do IMRT (objetivos
     ponderados ou restritos, serial, paralelo, tecido normal, avoidance e auto-flash).
  2. Sequenciamento em arco: a fluência de cada setor vira uma janela deslizante unidirecional distribuída pelos
     pontos de controle do setor; os setores alternam o sentido da varredura, então as lâminas terminam um setor
     onde o próximo começa. Dentro do setor a UM por intervalo é constante.
  3. Otimização direta dos pontos de controle: dose de cada intervalo pelo motor CCC (grade grossa), UM de cada
     intervalo (limites de UM/grau) e depois as posições das lâminas de todos os pontos juntos no modelo rápido
     calibrado pela dose real, com o percurso por grau penalizado (velocidade da lâmina × velocidade do gantry),
     gap mínimo e, no MLCi, sem interdigitação. Repete com a dose recalculada.
No fim, cada arco é calculado na grade do plano numa chamada só do motor (intervalos agrupados por setor de 10°).

Entre dois pontos de controle o Elekta move gantry e lâminas linearmente com a UM; o intervalo é calculado no
gantry do meio com a abertura média (calculo.intervalos_arco).
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter
from scipy.optimize import minimize

from tps.planejamento import calculo
from tps.planejamento import imrt as I
from tps.planejamento.ajuste_mlc import Margem, OpcoesAjuste, ajustar, verificar_mecanica
from tps.planejamento.conformacao import Colimacao
from tps.planejamento.modelo import Campo, Plano


@dataclass
class LimitesVMAT:
    gantry_vel_max_graus_s: float = 6.0
    lamina_vel_max_mm_s: float = 20.0
    taxa_dose_max_um_min: float = 500.0
    um_por_grau_min: float = 0.1
    um_por_grau_max: float = 20.0
    deslocamento_max_mm_grau: float = 4.0
    espacamento_cp_graus: float = 4.0
    max_pontos_arco: float = 360.0
    percurso_movimento_mm: float = 40.0     # percurso máximo de uma lâmina entre duas aberturas paradas seguidas
    taxa_dose_min_um_min: float = 0.0       # menor taxa de dose que a máquina entrega com o feixe ligado (0 = sem piso)
    jaw_vel_max_mm_s: float = 10.0          # velocidade dos jaws (diafragmas) quando acompanham a abertura

    @classmethod
    def da_maquina(cls, raw: dict | None) -> "LimitesVMAT":
        d = (raw or {}).get("vmat") or {}
        o = cls(**{k: float(v) for k, v in d.items() if k in cls.__dataclass_fields__})
        faixas = d.get("taxas_dose_discretas_um_min")
        if "taxa_dose_min_um_min" not in d and faixas:
            # piso conservador: a menor faixa de taxa de dose (mesmo com taxa contínua não confirmada na máquina)
            o.taxa_dose_min_um_min = float(min(faixas))
        return o


def tempos_intervalos(A: np.ndarray, B: np.ndarray, dtheta: np.ndarray, lim: "LimitesVMAT",
                      JY: np.ndarray | None = None) -> np.ndarray:
    """Tempo mínimo (s) de cada intervalo: o gantry na velocidade máxima, a lâmina que mais anda ou o jaw."""
    perc = np.maximum(np.abs(np.diff(A, axis=0)), np.abs(np.diff(B, axis=0))).max(axis=1)
    t = np.maximum(np.asarray(dtheta, float) / lim.gantry_vel_max_graus_s, perc / lim.lamina_vel_max_mm_s)
    if JY is not None:
        t = np.maximum(t, np.abs(np.diff(np.asarray(JY, float), axis=0)).max(axis=1) / lim.jaw_vel_max_mm_s)
    return t


def jaw_y_da_abertura(a, b, colim: Colimacao, jy_arco: tuple, folga_mm: float = 3.0):
    """Jaws Y logo além do primeiro e do último par aberto (os pares fechados de fora ficam atrás do jaw: sem a
    fuga pelo vão mínimo entre lâminas fechadas). None se não há par aberto."""
    ab = (np.asarray(b) - np.asarray(a)) > colim.gap_minimo_mm + 0.5
    if not ab.any():
        return None
    lim_l = np.asarray(colim.limites_laminas, float)
    rows = np.nonzero(ab)[0]
    return (max(float(jy_arco[0]), float(lim_l[rows.min()]) - folga_mm),
            min(float(jy_arco[1]), float(lim_l[rows.max() + 1]) + folga_mm))


def jaws_y_do_arco(A: np.ndarray, B: np.ndarray, colim: Colimacao, jy_arco: tuple, passo_max_mm: float) -> np.ndarray:
    """Jaws Y de cada ponto de controle acompanhando a abertura, sem andar mais que passo_max_mm entre dois pontos
    (só abre mais para cumprir: nunca cobre um par aberto). [n_pontos, 2]."""
    n = A.shape[0]
    J = np.zeros((n, 2))
    for q in range(n):
        j = jaw_y_da_abertura(A[q], B[q], colim, jy_arco)
        J[q] = j if j is not None else (np.nan, np.nan)
    for c in (0, 1):                                            # pontos sem abertura: copia o vizinho
        col = J[:, c]
        ok = ~np.isnan(col)
        if not ok.any():
            J[:, c] = jy_arco[c]
        else:
            J[:, c] = np.interp(np.arange(n), np.nonzero(ok)[0], col[ok])
    for _ in range(2):
        for q in list(range(1, n)) + list(range(n - 2, -1, -1)):
            for viz in (q - 1, q + 1):
                if 0 <= viz < n:
                    J[q, 0] = min(J[q, 0], J[viz, 0] + passo_max_mm)       # inferior: só desce (abre)
                    J[q, 1] = max(J[q, 1], J[viz, 1] - passo_max_mm)       # superior: só sobe (abre)
    return np.round(J, 1)


def jaws_x_do_arco(A: np.ndarray, B: np.ndarray, colim: Colimacao, jx_arco: tuple, jy_arco: tuple, dtheta,
                   lim: "LimitesVMAT", folga_mm: float = 2.0) -> np.ndarray:
    """Jaws X (diafragmas de reserva) de cada ponto de controle acompanhando a janela das lâminas: logo além da
    lâmina aberta mais recuada de cada banco, dentro dos jaws do arco. Entre dois pontos o jaw só anda o que cabe no
    tempo do intervalo (o do gantry ou o das lâminas): onde não alcança, fica mais aberto — nunca cobre um par
    aberto. Fora da janela a fuga passa a ser lâmina + diafragma. [n_pontos, 2]."""
    n = A.shape[0]
    lim_l = np.asarray(colim.limites_laminas, float)
    no_campo = (lim_l[1:] > jy_arco[0]) & (lim_l[:-1] < jy_arco[1])
    ab = ((B - A) > colim.gap_minimo_mm + 0.5) & no_campo[None, :]
    lo = np.where(ab, A, np.inf).min(axis=1) - folga_mm
    hi = np.where(ab, B, -np.inf).max(axis=1) + folga_mm
    tem = ab.any(axis=1)
    if not tem.any():
        return np.repeat(np.asarray(jx_arco, float)[None, :], n, axis=0)
    idx = np.arange(n)
    lo = np.clip(np.interp(idx, idx[tem], lo[tem]), jx_arco[0], jx_arco[1])
    hi = np.clip(np.interp(idx, idx[tem], hi[tem]), jx_arco[0], jx_arco[1])
    passo = lim.jaw_vel_max_mm_s * tempos_intervalos(A, B, dtheta, lim)
    for _ in range(2):
        for q in range(1, n):                                   # ida
            lo[q] = min(lo[q], lo[q - 1] + passo[q - 1])
            hi[q] = max(hi[q], hi[q - 1] - passo[q - 1])
        for q in range(n - 2, -1, -1):                          # volta
            lo[q] = min(lo[q], lo[q + 1] + passo[q])
            hi[q] = max(hi[q], hi[q + 1] - passo[q])
    return np.round(np.column_stack([lo, hi]), 1)


def piso_de_um(A: np.ndarray, B: np.ndarray, dtheta: np.ndarray, lim: "LimitesVMAT",
               JY: np.ndarray | None = None) -> np.ndarray:
    """UM mínima de cada intervalo para o plano ser entregável: UM/grau mínima e a menor taxa de dose da máquina
    durante o tempo que as lâminas levam para chegar (com taxa em faixas discretas, o feixe não baixa disso)."""
    t = tempos_intervalos(A, B, dtheta, lim, JY)
    return np.maximum(lim.um_por_grau_min * np.asarray(dtheta, float), lim.taxa_dose_min_um_min * t / 60.0)


@dataclass
class ResultadoVMAT:
    arcos: dict                        # nome → {"pontos": n, "um": UM, "tempo_s": s, "lamina_mm_s": máx}
    um_total: float
    custo: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    tempo_s: float = 0.0
    restricoes: dict = field(default_factory=dict)
    etapas: dict = field(default_factory=dict)        # custo em cada etapa (diagnóstico)


# ------------------------------------------------------------------ geometria do arco
def comprimento_arco(inicio: float, fim: float, sentido: str) -> float:
    L = ((fim - inicio) if sentido == "CW" else (inicio - fim)) % 360.0
    return 360.0 if L < 1e-6 else L


def validar_arco(inicio: float, fim: float, sentido: str, limite_graus: float = 185.0) -> list[str]:
    """Elekta: o gantry anda de −185° a +185° (passa pelo 0, não dá volta pelo 180)."""
    if sentido not in ("CW", "CC"):
        return ["Sentido do arco deve ser CW ou CC"]
    L = comprimento_arco(inicio, fim, sentido)
    if sentido == "CW":
        s = (inicio + 180.0) % 360.0 - 180.0                 # [-180, 180)
        ok = s + L <= limite_graus + 1e-6
    else:
        s = 180.0 - (180.0 - inicio) % 360.0                 # (-180, 180]
        ok = s - L >= -limite_graus - 1e-6
    return [] if ok else [f"Arco {inicio:g}→{fim:g} {sentido} passa do limite do gantry (±{limite_graus:g}°)"]


def angulos_cp(inicio: float, fim: float, sentido: str, passo: float) -> np.ndarray:
    L = comprimento_arco(inicio, fim, sentido)
    n = max(int(np.ceil(L / passo - 1e-6)), 2)
    sinal = 1.0 if sentido == "CW" else -1.0
    return (inicio + sinal * np.linspace(0.0, L, n + 1)) % 360.0


def tempo_entrega(c: Campo, lim: LimitesVMAT, linhas: np.ndarray | None = None) -> dict:
    """Tempo do arco: em cada intervalo vale o mais lento entre gantry, taxa de dose e lâminas."""
    pc = c.pontos_controle
    mu = float(c.mu or c.peso or 0.0)
    total, por_lamina, vmax = 0.0, 0, 0.0
    for k in range(len(pc) - 1):
        p0, p1 = pc[k], pc[k + 1]
        dg = abs((float(p1["gantry"]) - float(p0["gantry"]) + 180.0) % 360.0 - 180.0)
        m = mu * (float(p1["mw"]) - float(p0["mw"]))
        da = np.abs(np.asarray(p1["mlc_a"]) - np.asarray(p0["mlc_a"]))
        db = np.abs(np.asarray(p1["mlc_b"]) - np.asarray(p0["mlc_b"]))
        if linhas is not None:
            da, db = da[linhas], db[linhas]
        curso = float(max(da.max(initial=0.0), db.max(initial=0.0)))
        t_g = dg / lim.gantry_vel_max_graus_s
        t_d = m / (lim.taxa_dose_max_um_min / 60.0)
        t_l = curso / lim.lamina_vel_max_mm_s
        t = max(t_g, t_d, t_l)
        if t_l >= t - 1e-9 and t_l > t_g:
            por_lamina += 1
        if t > 0:
            vmax = max(vmax, curso / t)
        total += t
    return {"tempo_s": round(total, 1), "intervalos_limitados_lamina": por_lamina, "lamina_mm_s": round(vmax, 1)}


def verificar_entrega(c: Campo, colim: Colimacao, lim: LimitesVMAT) -> dict:
    """Confere se o arco cabe nos limites da máquina, ponto a ponto e intervalo a intervalo:
    mecânica de cada ponto de controle (gap, overtravel, extensão, jaws, interdigitação), número de pontos, UM por
    grau e taxa de dose — no tempo que o gantry e as lâminas precisam, a taxa não pode ficar abaixo da menor que a
    máquina entrega (acima da máxima o gantry só desacelera). Devolve {"ok", "problemas", "tempo_s", ...}."""
    pc = c.pontos_controle or []
    mu = float(c.mu or 0.0)
    prob = []
    if len(pc) > lim.max_pontos_arco:
        prob.append(f"{len(pc)} pontos de controle (máximo {lim.max_pontos_arco:g})")
    for j, p in enumerate(pc):
        cs = Campo(f"{c.nome} PC{j}", p["gantry"], c.colimador, c.mesa, c.isocentro_mm, jaw_x=p.get("jaw_x"),
                   jaw_y=p["jaw_y"], mlc_a=p["mlc_a"], mlc_b=p["mlc_b"])
        prob += verificar_mecanica(cs, colim)
    taxa_min, um_grau = np.inf, []
    total = 0.0
    for k in range(len(pc) - 1):
        p0, p1 = pc[k], pc[k + 1]
        dg = abs((float(p1["gantry"]) - float(p0["gantry"]) + 180.0) % 360.0 - 180.0)
        m = mu * (float(p1["mw"]) - float(p0["mw"]))
        curso = float(max(np.abs(np.asarray(p1["mlc_a"]) - np.asarray(p0["mlc_a"])).max(initial=0.0),
                          np.abs(np.asarray(p1["mlc_b"]) - np.asarray(p0["mlc_b"])).max(initial=0.0)))
        t_mec = max(dg / lim.gantry_vel_max_graus_s, curso / lim.lamina_vel_max_mm_s)
        for chave in ("jaw_y", "jaw_x"):
            if p0.get(chave) and p1.get(chave):
                t_mec = max(t_mec, float(np.abs(np.asarray(p1[chave], float) - np.asarray(p0[chave], float)).max())
                            / lim.jaw_vel_max_mm_s)
        t = max(t_mec, m / (lim.taxa_dose_max_um_min / 60.0))
        total += t
        if t_mec > 0:
            taxa = m / t_mec * 60.0
            taxa_min = min(taxa_min, taxa)
            if taxa < lim.taxa_dose_min_um_min * 0.999:
                prob.append(f"{c.nome} intervalo {k}: {m:.2f} UM em {t_mec:.1f} s = {taxa:.1f} UM/min, abaixo da "
                            f"taxa mínima ({lim.taxa_dose_min_um_min:g} UM/min)")
        if dg > 1e-6:
            um_grau.append(m / dg)
            if m / dg < lim.um_por_grau_min * 0.999 or m / dg > lim.um_por_grau_max * 1.001:
                prob.append(f"{c.nome} intervalo {k}: {m / dg:.2f} UM/grau fora de {lim.um_por_grau_min:g}–"
                            f"{lim.um_por_grau_max:g}")
    return {"ok": not prob, "problemas": prob, "tempo_s": round(total, 1),
            "taxa_min_um_min": round(float(taxa_min), 1) if np.isfinite(taxa_min) else None,
            "um_por_grau": [round(float(min(um_grau)), 2), round(float(max(um_grau)), 2)] if um_grau else None}


# ------------------------------------------------------------------ mecânica de uma abertura
def _overtravel(a: np.ndarray, b: np.ndarray, colim: Colimacao, abertos) -> None:
    """A lâmina A não passa de +overtravel nem a B de −overtravel: par fechado longe do eixo é trazido para dentro;
    par aberto além do limite abre um pouco mais (a lâmina para no limite)."""
    ot = getattr(colim, "overtravel_mm", None)
    if not ot:
        return
    g = colim.gap_minimo_mm
    for i in range(len(a)):
        if a[i] <= ot + 1e-9 and b[i] >= -ot - 1e-9:
            continue
        if not abertos[i] or b[i] - a[i] <= g + 0.5:
            c = float(np.clip(0.5 * (a[i] + b[i]), -ot + g / 2, ot - g / 2))
            a[i], b[i] = c - g / 2, c + g / 2
        else:
            a[i] = min(a[i], ot)
            b[i] = max(b[i], -ot)


def reparar(a: np.ndarray, b: np.ndarray, colim: Colimacao, lo: float, hi: float, abertos=None) -> None:
    """Impõe (no lugar) gap mínimo, limites [lo, hi] e, sem interdigitação, A_i ≤ B_{i±1} − gap. Pares fechados
    (abertos[i] False) se deslocam inteiros; abertos cedem a lâmina que causa o conflito."""
    g = colim.gap_minimo_mm
    n = len(a)
    ab = np.ones(n, bool) if abertos is None else np.asarray(abertos, bool)
    for i in range(n):
        if b[i] - a[i] < g:
            c = 0.5 * (a[i] + b[i])
            a[i], b[i] = c - g / 2, c + g / 2
    np.clip(a, lo, hi - g, out=a)
    np.clip(b, lo + g, hi, out=b)
    _overtravel(a, b, colim, ab)
    if getattr(colim, "interdigitacao", True):
        _grade_01(a, b)
        return
    for _ in range(4 * n):
        mexeu = False
        for i in range(n - 1):
            for p, q in ((i, i + 1), (i + 1, i)):
                exc = a[p] - (b[q] - g)
                if exc <= 1e-6:
                    continue
                mexeu = True
                if not ab[q]:                                # o fechado anda para a direita
                    b[q] += exc
                    a[q] += exc
                elif not ab[p]:                              # o fechado anda para a esquerda
                    a[p] -= exc
                    b[p] -= exc
                else:                                        # dois abertos: metade para cada
                    a[p] -= exc / 2
                    b[q] += exc / 2
        np.clip(a, lo, hi - g, out=a)
        np.clip(b, lo + g, hi, out=b)
        if not mexeu:
            break
    _overtravel(a, b, colim, ab)
    # o que sobrar (par fechado entre duas aberturas que não se tocam): abre a lâmina A até cumprir — sempre resolve,
    # porque só diminuir A nunca cria conflito novo
    for i in range(n):
        viz = [b[j] for j in (i - 1, i, i + 1) if 0 <= j < n]
        a[i] = min(a[i], min(viz) - g)
    _grade_01(a, b)


def _grade_01(a, b) -> None:
    """Posições em 0,1 mm (resolução do RTPLAN) arredondando para abrir: não cria violação de gap nem de vizinhos."""
    a[:] = np.floor(a * 10 + 1e-6) / 10
    b[:] = np.ceil(b * 10 - 1e-6) / 10


# ------------------------------------------------------------------ sequenciamento do setor
def _tv(Q: np.ndarray) -> np.ndarray:
    z = np.zeros((Q.shape[0], 1))
    return np.maximum(np.diff(np.hstack([z, Q, z]), axis=1), 0.0).sum(axis=1)


def sequenciar_dinamico(Fc: np.ndarray, ab: np.ndarray, u: np.ndarray, n: int, sentido: int, colim: Colimacao,
                        lo: float, hi: float, fechados_em: np.ndarray | None = None,
                        folga: float = 0.35) -> tuple[list, float]:
    """Janela deslizante contínua (MLC dinâmico, Spirou & Chui) distribuída pelos n intervalos do setor.

    Em cada par, a lâmina da frente e a de trás percorrem a faixa do par sempre no mesmo sentido: onde a fluência
    sobe, a da frente anda no passo-base e a de trás atrasa o necessário; onde desce, o contrário. O tempo (em
    intervalos) entre as duas passarem por um ponto é a fluência ali, sem quantização em níveis. O par começa o setor
    fechado no início da faixa e termina fechado no fim — onde o setor seguinte (no sentido contrário) começa.
    `folga`: fração mínima do tempo do setor para o deslocamento-base (lâminas mais lentas, um pouco mais de UM).
    Devolve n + 1 aberturas (tempos 0..n; a última, fechada no fim da faixa, coincide com o primeiro ponto do setor
    seguinte) e a UM por intervalo em unidades de fluência."""
    res = float(u[1] - u[0])
    g = colim.gap_minimo_mm
    P = np.where(ab, np.maximum(Fc, 0.0), 0.0)
    nv, nu = P.shape
    if sentido < 0:
        P, abs_ = P[:, ::-1], ab[:, ::-1]
        s_col = -u[::-1]
    else:
        abs_, s_col = ab, u.astype(float)
    if not (P.max() > 0):
        return [], 0.0
    comum = not getattr(colim, "interdigitacao", True)   # MLCi: todos os pares na faixa do setor (vizinhos juntos)
    # MLCi: TODOS os pares andam juntos pela faixa do setor (os sem fluência fechados, na frente da varredura) —
    # assim a não-interdigitação quase não precisa de reparo. Agility: só os pares com fluência, na própria faixa
    linhas = list(range(nv)) if comum else [i for i in range(nv) if abs_[i].any() and P[i].max() > 0]
    # fluência nas bordas das células da faixa de cada par, e a subida total (TV+)
    perfis = {}
    todas = np.nonzero(abs_.any(axis=0))[0]
    for i in linhas:
        cc = todas if comum else np.nonzero(abs_[i])[0]
        j0, j1 = cc[0], cc[-1] + 1
        f = P[i, j0:j1]
        # fluência nas bordas das células; nas pontas da faixa vale a da célula (a lâmina de trás espera ali)
        G = np.r_[f[0], 0.5 * (f[1:] + f[:-1]), f[-1]]
        perfis[i] = (s_col[j0] - res / 2, G)
    tv = max(float(np.maximum(np.diff(G), 0).sum() + G[0]) for _, G in perfis.values())
    delta = tv / (n * (1.0 - folga))                     # fluência por intervalo
    if fechados_em is None:
        fechados_em = np.full(nv, 0.5 * (lo + hi))
    parado = np.asarray(fechados_em, float) * (1 if sentido > 0 else -1)
    A = np.repeat(parado[None, :] - g / 2, n + 1, axis=0)
    B = np.repeat(parado[None, :] + g / 2, n + 1, axis=0)
    aberto = np.zeros((n + 1, nv), bool)
    ts = np.arange(n + 1, dtype=float)
    for i in linhas:
        x0, G = perfis[i]
        G = G / delta                                     # em intervalos
        dG = np.diff(G)
        sobe = float(np.maximum(dG, 0).sum() + G[0])
        ncel = len(dG)
        c = (n - sobe) / ncel                             # passo-base (intervalos por célula)
        tL = np.r_[0.0, np.cumsum(c + np.maximum(-dG, 0.0))]   # lâmina da frente
        tT = tL + G                                       # a de trás passa G intervalos depois
        bordas = x0 + res * np.arange(ncel + 1)
        frente = np.interp(ts, tL, bordas)
        tras = np.interp(ts, tT, bordas)
        a, b = tras, frente
        estreito = b - a < g
        cc_ = 0.5 * (a + b)
        a = np.where(estreito, cc_ - g / 2, a)
        b = np.where(estreito, cc_ + g / 2, b)
        A[:, i], B[:, i] = a, b
        aberto[:, i] = True                                # em movimento: o reparo só ajusta as lâminas
    out = []
    for t in range(n + 1):
        if sentido < 0:
            a, b = -B[t].copy(), -A[t].copy()
        else:
            a, b = A[t].copy(), B[t].copy()
        reparar(a, b, colim, lo, hi, aberto[t])
        out.append((a, b))
    return out, delta


def sequenciar_setor(Fc: np.ndarray, ab: np.ndarray, u: np.ndarray, n: int, sentido: int, colim: Colimacao,
                     lo: float, hi: float, fechados_em: np.ndarray | None = None, compensar: int = 4) -> tuple[list, float]:
    """Sequenciamento com compensação: o que as aberturas entregam a mais (fendas de gap mínimo dos pares que
    esperam fechados dentro do campo, aberturas alargadas até o gap mínimo, ajustes de não-interdigitação) é
    descontado da fluência pedida e o setor é sequenciado de novo (ponto fixo); fica o de menor erro."""
    res = float(u[1] - u[0])
    pedido = np.where(ab, np.maximum(Fc, 0.0), 0.0)
    alvo = pedido.copy()
    melhor = None
    for it in range(compensar + 1):
        ap, delta = _sequenciar_setor(alvo, ab, u, n, sentido, colim, lo, hi, fechados_em)
        if not ap:
            return ap, delta
        entregue = sum(I._cobertura(a, b, u, res)[0] for a, b in ap) * delta * ab
        erro = entregue - pedido
        e2 = float((erro * erro).sum())
        if melhor is None or e2 < melhor[0]:
            melhor = (e2, ap, delta)
        if it == compensar or e2 < 1e-12:
            break
        alvo = np.maximum(alvo - erro, 0.0)
    return melhor[1], melhor[2]


def _sequenciar_setor(Fc: np.ndarray, ab: np.ndarray, u: np.ndarray, n: int, sentido: int, colim: Colimacao,
                      lo: float, hi: float, fechados_em: np.ndarray | None = None) -> tuple[list, float]:
    """Fluência do setor → n aberturas (a, b) e o nível de fluência de cada abertura. Pares com perfil de um pico só:
    close-in (sentido +1: do mais largo ao mais estreito; −1: o contrário). Os outros: janela deslizante
    unidirecional (sentido +1: da esquerda para a direita). Nos pontos sem intervalo o par espera fechado no
    começo/fim da sua faixa (ou no pico, no close-in). Hoje o padrão é sequenciar_dinamico; este fica como opção.
    Pares sem fluência no setor ficam parados, fechados em `fechados_em` (mm no BEV; padrão: centro)."""
    res = float(u[1] - u[0])
    g = colim.gap_minimo_mm
    P = np.where(ab, np.maximum(Fc, 0.0), 0.0)
    nv, nu = P.shape
    if sentido < 0:
        P = P[:, ::-1]
        s_col = -u[::-1]                                   # coordenada no sentido da varredura (crescente)
    else:
        s_col = u.astype(float)
    tv = _tv(P)
    if tv.max() <= 1e-9:
        return [], 0.0
    delta = float(tv.max()) / n
    for _ in range(60):
        Q = np.rint(P / delta).astype(int)
        if _tv(Q).max() <= n:
            break
        delta *= 1.04
    linhas_ab = set(np.nonzero(ab.any(axis=1))[0].tolist())
    abs_ = ab[:, ::-1] if sentido < 0 else ab
    if fechados_em is None:
        fechados_em = np.full(nv, 0.5 * (lo + hi))
    parado = np.asarray(fechados_em, float) * (1 if sentido > 0 else -1)      # no referencial da varredura
    A = np.zeros((n, nv))
    B = np.zeros((n, nv))
    aberto = np.zeros((n, nv), bool)
    for i in range(nv):
        if i not in linhas_ab or int(Q[i].max()) == 0:      # par sem fluência: parado, fechado
            A[:, i], B[:, i] = parado[i] - g / 2, parado[i] + g / 2
            continue
        qmax = int(Q[i].max())
        cc = np.nonzero(abs_[i])[0]
        s_ini, s_fim = s_col[cc[0]] - res / 2, s_col[cc[-1]] + res / 2
        um_pico = _tv(Q[i:i + 1])[0] == qmax
        if um_pico:
            # perfil de um pico só: close-in (conjuntos de nível, do mais largo ao mais estreito ou ao contrário)
            idx_ = []
            for t in range(1, qmax + 1):
                c_ = np.nonzero(Q[i] >= t)[0]
                idx_.append((c_[0], c_[-1] + 1))
            if sentido < 0:
                idx_ = idx_[::-1]
        else:
            idx_ = I.intervalos_sweep(Q[i])                  # janela deslizante (Bortfeld), em ordem
        jan = [(s_col[je] - res / 2, s_col[jd - 1] + res / 2) for je, jd in idx_]
        m = len(jan)
        t0 = (n - m) // 2 if not um_pico else (0 if sentido > 0 else n - m)
        if um_pico:
            je, jd = idx_[-1] if sentido > 0 else idx_[0]
            espera = 0.5 * (s_col[je] - res / 2 + s_col[jd - 1] + res / 2)
        for t in range(n):
            k = t - t0
            if 0 <= k < m:
                e, d = jan[k]
                if d - e < g:
                    c_ = 0.5 * (e + d)
                    e, d = c_ - g / 2, c_ + g / 2
                A[t, i], B[t, i] = e, d
                aberto[t, i] = True
            elif um_pico:
                A[t, i], B[t, i] = espera - g / 2, espera + g / 2
            elif k >= m:
                A[t, i], B[t, i] = s_fim - g, s_fim
            else:
                A[t, i], B[t, i] = s_ini, s_ini + g
    out = []
    for t in range(n):
        if sentido < 0:                                      # de volta às coordenadas do BEV
            a, b = -B[t].copy(), -A[t].copy()
        else:
            a, b = A[t].copy(), B[t].copy()
        reparar(a, b, colim, lo, hi, aberto[t])
        out.append((a, b))
    return out, delta


# ------------------------------------------------------------------ modelo rápido por intervalo
class ModeloIntervalos:
    """Dose rápida de cada intervalo entre pontos de controle no seu próprio gantry.

    Dentro do mapa de fluência do setor (pares × colunas):
        D = UM · d0 · [T + (1 − T) · (Σ_k c_k · G_k ∗ cobertura + c_área · fração aberta)]
    d0 = dose/UM do campo aberto do setor nesse gantry (motor CCC); cobertura = fração de cada célula aberta pela
    abertura média do intervalo; G_0 = penumbra (gaussiano nas lâminas, média por célula entre os pares) e G_k>0 =
    gaussianos largos (espalhamento: aberturas pequenas rendem menos que o campo aberto); T = transmissão do MLC.
    Fora do mapa (fora do campo aberto) a dose é só espalhamento e fuga: D = UM · d0 · (c_fora · fração aberta + c_0).
    Os coeficientes são ajustados à dose do motor (calibrar). Fora da abertura do setor a célula vale a vizinha de
    dentro (sem penumbra dupla, como no IMRT)."""

    def __init__(self, arcos, mapas, abertos: list[Campo], d0: list[np.ndarray], grade, idx, sigma_px, posicao):
        self.mapas = mapas
        self.sigma = sigma_px
        self.transm = 0.0                # transmissão do MLC: fora da abertura passa esta fração (dentro do campo)
        self.nucleos = [(None, 1.0)]     # [(alcance em mm ou None = penumbra, coeficiente)]
        self.c_area = 0.0
        self.c_fora = 0.0
        self.c_fora0 = 0.0
        self.n = len(idx)
        self.corr = np.zeros(self.n)
        self.perto, self.n_ab = {}, {}
        for nome, (u, v, ab) in mapas.items():
            _, (ii, jj) = distance_transform_edt(~ab, return_indices=True)
            self.perto[nome] = (ii * len(u) + jj).ravel()
            self.n_ab[nome] = max(int(ab.sum()), 1)
        self.itens = []
        for k, arco in enumerate(arcos):
            for j, (o, s_nome) in enumerate(zip(arco["ofs_w"], arco["setor_int"])):
                u, v, ab = mapas[s_nome]
                i, j0, t, ok = I._raios(grade, idx, abertos[o], u, v, posicao)
                lim_d = 1e-5 * max(float(d0[o].max()), 1e-30)
                sel = np.nonzero(ok & (d0[o] > lim_d))[0].astype(np.int32)
                selx = np.nonzero(~ok & (d0[o] > lim_d))[0].astype(np.int32)
                k0 = (i * len(u) + j0)[sel].astype(np.int32)
                self.itens.append((k, j, o, s_nome, sel, k0, t[sel].astype(np.float32),
                                   d0[o][sel].astype(np.float32), selx, d0[o][selx].astype(np.float32)))

    def espalhamento(self, fracao: float, alcance_mm: float) -> None:
        """Um gaussiano largo só: D ∝ (1−f)·penumbra + f·G_largo."""
        self.nucleos = [(None, 1.0 - float(fracao)), (float(alcance_mm), float(fracao))]

    def _sig(self, s_nome, alcance_mm):
        u, v, ab = self.mapas[s_nome]
        dv = float(np.mean(np.abs(np.diff(v)))) if len(v) > 1 else 5.0
        return (alcance_mm / dv, alcance_mm / float(u[1] - u[0]))

    def _borrar(self, x, s_nome):
        y = None
        for alc, c in self.nucleos:
            if c == 0.0:
                continue
            p = I.borrar(x, self.sigma) if alc is None else gaussian_filter(x, self._sig(s_nome, alc), mode="nearest")
            y = c * p if y is None else y + c * p
        return np.zeros_like(x) if y is None else y

    def _valores(self, item, a, b):
        """Fator de cada amostra (dentro e fora do mapa), cobertura e derivadas da abertura [a, b] no intervalo."""
        (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
        u, v, ab = self.mapas[s_nome]
        m, da, db = I._cobertura(a, b, u, u[1] - u[0])
        Fe = self._borrar(m.ravel()[self.perto[s_nome]].reshape(m.shape), s_nome).ravel()
        k1 = np.minimum(k0 + 1, m.size - 1)
        fa = float((m * ab).sum()) / self.n_ab[s_nome]
        val = self.transm + (1.0 - self.transm) * ((1 - t) * Fe[k0] + t * Fe[k1] + self.c_area * fa)
        valx = self.c_fora * fa + self.c_fora0
        return val, valx, m, da, db, k1

    def _mapa(self, item, gx, gxx, shape, k1):
        """∂/∂cobertura de cada célula, dados os gradientes por amostra já multiplicados pela dose aberta."""
        (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
        nn = shape[0] * shape[1]
        ab = self.mapas[s_nome][2]
        ge = np.bincount(k0, gx * (1 - t), nn) + np.bincount(k1, gx * t, nn)
        ge = self._borrar(ge.reshape(shape), s_nome).ravel()
        gm = np.bincount(self.perto[s_nome], ge, nn).reshape(shape)
        g_area = (self.c_area * float(gx.sum()) + (self.c_fora * float(gxx.sum()) if len(gxx) else 0.0)) / self.n_ab[s_nome]
        return gm + g_area * ab

    def avaliar(self, Ak, Bk, w, custo=None):
        """(custo, gA, gB, gw, D); sem custo devolve só a dose."""
        D = self.corr.copy()
        cache = []
        for item in self.itens:
            (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
            a = 0.5 * (Ak[k][j] + Ak[k][j + 1])
            b = 0.5 * (Bk[k][j] + Bk[k][j + 1])
            val, valx, m, da, db, k1 = self._valores(item, a, b)
            D[sel] += w[o] * dd * val
            if len(selx):
                D[selx] += w[o] * ddx * valx
            cache.append((da, db, val, valx, k1, m.shape))
        if custo is None:
            return D
        f, gD = custo(D)
        gw = np.zeros(len(w))
        gA = [np.zeros_like(A) for A in Ak]
        gB = [np.zeros_like(B) for B in Bk]
        for item, (da, db, val, valx, k1, shape) in zip(self.itens, cache):
            (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
            gx = gD[sel] * dd
            gxx = gD[selx] * ddx
            gw[o] = float(gx @ val) + float(gxx.sum()) * valx
            gm = self._mapa(item, w[o] * (1.0 - self.transm) * gx, w[o] * gxx, shape, k1)
            ga = 0.5 * (gm * da).sum(axis=1)
            gb = 0.5 * (gm * db).sum(axis=1)
            gA[k][j] += ga
            gA[k][j + 1] += ga
            gB[k][j] += gb
            gB[k][j + 1] += gb
        return f, gA, gB, gw, D

    def calibrar(self, doses_motor: dict, Ak, Bk, alcances=(15.0, 60.0)) -> dict:
        """Ajusta os coeficientes do modelo (mínimos quadrados não negativos) à dose do motor de alguns intervalos.
        doses_motor: {índice do item → dose por UM do motor em todas as amostras}. Devolve o resumo do ajuste."""
        from scipy.optimize import nnls
        A_in, y_in, A_out, y_out = [], [], [], []
        for n, e in doses_motor.items():
            (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = self.itens[n]
            u, v, ab = self.mapas[s_nome]
            a = 0.5 * (Ak[k][j] + Ak[k][j + 1])
            b = 0.5 * (Bk[k][j] + Bk[k][j + 1])
            m, _, _ = I._cobertura(a, b, u, u[1] - u[0])
            x = m.ravel()[self.perto[s_nome]].reshape(m.shape)
            k1 = np.minimum(k0 + 1, m.size - 1)
            fa = float((m * ab).sum()) / self.n_ab[s_nome]
            cols = []
            for alc in (None,) + tuple(alcances):
                Fe = (I.borrar(x, self.sigma) if alc is None
                      else gaussian_filter(x, self._sig(s_nome, alc), mode="nearest")).ravel()
                cols.append(dd * ((1 - t) * Fe[k0] + t * Fe[k1]))
            cols += [dd * fa, dd.astype(float)]
            passo = max(1, len(sel) // 4000)
            A_in.append(np.column_stack(cols)[::passo])
            y_in.append(np.asarray(e, float)[sel][::passo])
            if len(selx):
                px = max(1, len(selx) // 2000)
                A_out.append(np.column_stack([ddx * fa, ddx.astype(float)])[::px])
                y_out.append(np.asarray(e, float)[selx][::px])
        c, _ = nnls(np.vstack(A_in), np.concatenate(y_in))
        T = float(min(c[-1], 0.2))
        esc = 1.0 / max(1.0 - T, 1e-6)
        self.transm = T
        self.nucleos = [(None, float(c[0]) * esc)] + [(float(al), float(ck) * esc) for al, ck in zip(alcances, c[1:-2])]
        self.c_area = float(c[-2]) * esc
        if A_out:
            co, _ = nnls(np.vstack(A_out), np.concatenate(y_out))
            self.c_fora, self.c_fora0 = float(co[0]), float(co[1])
        return {"penumbra": round(self.nucleos[0][1], 3),
                "largos": [(al, round(ck, 3)) for al, ck in self.nucleos[1:]], "area": round(self.c_area, 3),
                "transmissao": round(T, 4), "fora": [round(self.c_fora, 4), round(self.c_fora0, 5)]}

    # ---- geração por colunas: dose e preço de uma abertura estática no intervalo
    def coluna(self, n_item: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """Dose por UM, em todas as amostras, da abertura [a, b] parada no intervalo."""
        item = self.itens[n_item]
        (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
        val, valx, _, _, _, _ = self._valores(item, a, b)
        c = np.zeros(self.n, np.float32)
        c[sel] = dd * val
        if len(selx):
            c[selx] = ddx * valx
        return c

    def mapa_preco(self, n_item: int, gD: np.ndarray) -> np.ndarray:
        """∂custo/∂(cobertura de cada célula) por UM no intervalo: negativo = abrir ali melhora o plano."""
        item = self.itens[n_item]
        (k, j, o, s_nome, sel, k0, t, dd, selx, ddx) = item
        shape = self.mapas[s_nome][2].shape
        k1 = np.minimum(k0 + 1, shape[0] * shape[1] - 1)
        return self._mapa(item, (1.0 - self.transm) * gD[sel] * dd, gD[selx] * ddx, shape, k1)


def _assentar_fechados(a: np.ndarray, b: np.ndarray, abertos: np.ndarray, colim: Colimacao, lo: float, hi: float,
                       ref: np.ndarray | None = None, alcance: tuple | None = None) -> None:
    """Posiciona (no lugar) os pares fechados para andarem o mínimo. Sem interdigitação (MLCi), pares fechados
    vizinhos têm de ficar alinhados e, ao lado de um par aberto, dentro do vão dele: cada bloco de pares fechados
    vai para a posição permitida mais próxima de `ref` (onde esses pares estão nas aberturas vizinhas no tempo).
    Com interdigitação, cada par fechado fica onde estava (ref)."""
    g = colim.gap_minimo_mm
    n = len(a)
    if ref is None:
        ref = np.full(n, 0.5 * (lo + hi))
    if getattr(colim, "interdigitacao", True):
        for i in np.nonzero(~abertos)[0]:
            c = float(np.clip(ref[i], lo + g / 2, hi - g / 2))
            a[i], b[i] = c - g / 2, c + g / 2
        return
    i = 0
    while i < n:
        if abertos[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not abertos[j + 1]:
            j += 1
        c_lo, c_hi = lo + g / 2, hi - g / 2
        for r in (i - 1, j + 1):                               # pares abertos que encostam no bloco
            if 0 <= r < n and abertos[r]:
                c_lo, c_hi = max(c_lo, a[r] + g / 2), min(c_hi, b[r] - g / 2)
        if alcance is not None:                                # onde cada par do bloco alcança (percurso das lâminas)
            t_lo, t_hi = float(np.max(alcance[0][i:j + 1])), float(np.min(alcance[1][i:j + 1]))
            if t_hi >= t_lo and min(c_hi, t_hi) >= max(c_lo, t_lo):
                c_lo, c_hi = max(c_lo, t_lo), min(c_hi, t_hi)
        alvo_c = float(np.mean(ref[i:j + 1]))
        c = float(np.clip(alvo_c, c_lo, c_hi)) if c_hi >= c_lo else 0.5 * (c_lo + c_hi)
        a[i:j + 1], b[i:j + 1] = c - g / 2, c + g / 2
        i = j + 1


FATOR_MIN = 0.003          # piso do fator da redução automática no arco
REGULARIZACAO = {"largura_min_mm": 10.0, "fechar_isolados": True, "suavizar": True}


def _melhor_abertura(gm: np.ndarray, ab: np.ndarray, u: np.ndarray, colim: Colimacao, lo: float, hi: float,
                     fa: tuple | None, fb: tuple | None, largura_min: float | None = None,
                     suavizar: bool | None = None):
    """Abertura (a, b por par) que mais reduz o custo por UM: em cada par, o trecho contíguo de células com a menor
    soma do mapa de preços, com as pontas dentro das faixas fa = (a_min, a_max) e fb = (b_min, b_max) por par (o que
    as lâminas alcançam a partir dos intervalos vizinhos já definidos). Par sem ganho fica fechado onde é mais
    desejado. Devolve (a, b, abertos, preço)."""
    res = float(u[1] - u[0])
    g = colim.gap_minimo_mm
    largura_min = REGULARIZACAO["largura_min_mm"] if largura_min is None else largura_min
    suavizar = REGULARIZACAO["suavizar"] if suavizar is None else suavizar
    nv, nc = gm.shape
    xe = u[0] - res / 2 + res * np.arange(nc + 1)             # bordas das células
    G = np.where(ab, gm, 0.0)
    S = np.concatenate([np.zeros((nv, 1)), np.cumsum(G, axis=1)], axis=1)
    tem = ab.any(axis=1)
    c0 = np.where(tem, ab.argmax(axis=1), 0)
    c1 = np.where(tem, nc - ab[:, ::-1].argmax(axis=1), 0)     # borda direita (exclusiva)
    e_idx = np.arange(nc + 1)[None, :]
    env = (e_idx >= c0[:, None]) & (e_idx <= c1[:, None]) & tem[:, None]
    a_min = np.full(nv, lo) if fa is None else np.maximum(fa[0], lo)
    a_max = np.full(nv, hi - g) if fa is None else np.minimum(fa[1], hi - g)
    b_min = np.full(nv, lo + g) if fb is None else np.maximum(fb[0], lo + g)
    b_max = np.full(nv, hi) if fb is None else np.minimum(fb[1], hi)
    tol = 0.5 * res
    pa = env & (xe[None, :] >= a_min[:, None] - tol) & (xe[None, :] <= a_max[:, None] + tol)
    pb = env & (xe[None, :] >= b_min[:, None] - tol) & (xe[None, :] <= b_max[:, None] + tol)
    Ma = np.where(pa, S, -np.inf)
    run = np.maximum.accumulate(Ma, axis=1)
    val = np.full((nv, nc + 1), np.inf)
    val[:, 1:] = S[:, 1:] - run[:, :-1]
    val = np.where(pb, val, np.inf)
    eb = val.argmin(axis=1)
    best = val[np.arange(nv), eb]
    a = np.zeros(nv)
    b = np.zeros(nv)
    abertos = np.zeros(nv, bool)
    preco = 0.0
    # onde o par pode ficar fechado sem andar mais que o permitido; se as lâminas vizinhas no tempo estão muito
    # abertas, o par NÃO consegue fechar neste intervalo: fica aberto no mínimo que alcança
    c_min = np.maximum(a_min + g / 2, b_min - g / 2)
    c_max = np.minimum(a_max + g / 2, b_max - g / 2)
    pode_fechar = c_max >= c_min - 1e-6
    for i in range(nv):
        if tem[i] and np.isfinite(best[i]) and (best[i] < 0.0 or not pode_fechar[i]):
            ea = int(np.argmax(Ma[i, :eb[i]]))
            a[i], b[i] = xe[ea], xe[eb[i]]
            abertos[i] = True
            preco += float(best[i])
        elif not pode_fechar[i]:                                 # sem borda permitida no mapa: o mais fechado que dá
            a[i], b[i] = a_max[i], max(b_min[i], a_max[i] + g)
            abertos[i] = b[i] - a[i] > g + 0.5
        else:                                                    # fechado: onde mais se quer fluência, se alcança
            pmin, pmax = c_min[i], c_max[i]
            if pmax < pmin:
                pmin = pmax = 0.5 * (pmin + pmax)
            if tem[i]:
                cc = np.nonzero(ab[i])[0]
                alvo_x = float(u[cc[int(np.argmin(gm[i, cc]))]])
            else:
                alvo_x = 0.5 * (pmin + pmax)
            c = float(np.clip(alvo_x, pmin, pmax))
            a[i], b[i] = c - g / 2, c + g / 2
    # aberturas compactas: sem pares estreitos nem isolados e com bordas suaves entre pares vizinhos — fendas e
    # dentes de serra rendem menos dose do que o modelo prevê (vazamento entre pares, encaixe das lâminas) e pedem UM
    def fechar(i):
        if not pode_fechar[i]:
            return
        c = float(np.clip(0.5 * (a[i] + b[i]), c_min[i], max(c_max[i], c_min[i])))
        a[i], b[i] = c - g / 2, c + g / 2
        abertos[i] = False
    for i in np.nonzero(abertos & (b - a < largura_min))[0]:
        fechar(i)
    for _ in range(2 if REGULARIZACAO["fechar_isolados"] else 0):
        viz = np.r_[False, abertos[:-1]].astype(int) + np.r_[abertos[1:], False].astype(int)
        for i in np.nonzero(abertos & (viz == 0))[0]:
            fechar(i)
    if suavizar and abertos.sum() >= 3:
        a0, b0 = a.copy(), b.copy()
        for i in np.nonzero(abertos)[0]:
            vz = [q for q in (i - 1, i, i + 1) if 0 <= q < nv and abertos[q]]
            if len(vz) == 3:
                a[i] = float(np.clip(np.median(a0[vz]), a_min[i], a_max[i]))
                b[i] = float(np.clip(np.median(b0[vz]), b_min[i], b_max[i]))
                if b[i] - a[i] < largura_min:
                    a[i], b[i] = a0[i], b0[i]
    a = np.clip(a, lo, hi - g)
    b = np.clip(b, lo + g, hi)
    ref = None
    if fa is not None and fb is not None:                       # onde os pares estão nas aberturas vizinhas
        ref = 0.25 * (fa[0] + fa[1] + fb[0] + fb[1])
    _assentar_fechados(a, b, abertos, colim, lo, hi, ref, (c_min, c_max) if fa is not None else None)
    if fa is not None:
        a = np.clip(a, a_min, np.maximum(a_max, a_min))
        b = np.clip(b, b_min, np.maximum(b_max, b_min))
    reparar(a, b, colim, lo, hi, abertos)
    m, _, _ = I._cobertura(a, b, u, res)
    preco = float((gm * m * ab)[abertos].sum())
    return a, b, abertos, preco


def _interpolar_pontos(n_cp: int, chaves: list[int]) -> np.ndarray:
    """Matriz [n_cp, n_chaves]: cada ponto de controle é a interpolação linear dos dois pontos-chave vizinhos (é assim
    que o acelerador move as lâminas entre os pontos)."""
    ch = np.asarray(chaves, int)
    W = np.zeros((n_cp, len(ch)))
    for q in range(n_cp):
        r = int(np.searchsorted(ch, q, side="right")) - 1
        r = min(max(r, 0), len(ch) - 1)
        if ch[r] == q or r == len(ch) - 1:
            W[q, r] = 1.0
        else:
            t = (q - ch[r]) / float(ch[r + 1] - ch[r])
            W[q, r], W[q, r + 1] = 1.0 - t, t
    return W


def gerar_por_colunas(arcos, modelo: "ModeloIntervalos", custo, colim: Colimacao, lim: LimitesVMAT, limites_x,
                      por_passo: int = 3, folga_vel: float = 1.0, aviso=None, iter_mestre: int = 25,
                      agrupar: str = "segurar", percurso_cp_mm: dict | None = None,
                      largura_min: float | None = None):
    """Aberturas dos arcos por geração de colunas (Peng et al. 2012; Men et al. 2010).

    agrupar = "continuo": uma abertura por ponto de controle; as lâminas andam de um ponto ao seguinte (no máximo
    percurso_cp_mm[arco] por intervalo — o que cabe no tempo do intervalo) e TODOS os intervalos entregam dose. A
    dose de um ponto é a da abertura dele nos dois intervalos que toca, com metade da UM de cada.

    agrupar = "segurar" (padrão): uma abertura a cada dois intervalos — fica parada num intervalo (dois pontos de
    controle iguais: o motor e o acelerador entregam exatamente essa abertura no gantry dela) e as lâminas andam até
    a seguinte no intervalo vizinho, com a UM mínima. "setor": uma abertura por setor, que vira um ponto-chave no meio
    do setor, com as lâminas interpoladas entre os pontos-chave (para a resolução progressiva).

    Começa sem aberturas; a cada passo entra, nos setores ainda vazios, a abertura de menor preço — a que mais reduz
    o custo por UM, com o mesmo custo do resto da otimização — já respeitando o percurso das lâminas até os setores
    vizinhos definidos; depois as UM de todas as aberturas são reotimizadas (problema mestre). A dose de uma abertura
    é a soma dos intervalos do setor, cada um no seu gantry (sem a perda de projetar a fluência do meio do setor).
    Cada abertura vira um ponto-chave no meio do setor; entre os pontos-chave as lâminas são interpoladas.
    Devolve (A, B por arco [n_pontos, pares], UM por intervalo, custo no modelo, pontos-chave por arco)."""
    n_s = modelo.n
    por_arco = {}
    for n, it in enumerate(modelo.itens):
        por_arco.setdefault(it[0], []).append(n)
    grupos = []                                               # (arco, itens, centro em intervalos)
    for k, arco in enumerate(arcos):
        ns = por_arco[k]
        if agrupar == "segurar":
            for j in range(0, len(ns), 2):
                grupos.append((k, [ns[j]], j + 0.5))
        elif agrupar == "continuo":
            for q in range(len(ns) + 1):
                viz = [ns[j] for j in (q - 1, q) if 0 <= j < len(ns)]
                viz = [n for n in viz if modelo.itens[n][3] == modelo.itens[viz[-1]][3]]   # mesmo mapa de fluência
                grupos.append((k, viz, float(q)))
        else:
            for s0, s1, _cs in arco["setores"]:
                grupos.append((k, ns[s0:s1], 0.5 * (s0 + s1)))
    n_g = len(grupos)
    C = np.zeros((n_s, n_g), np.float32)
    ocupado = np.zeros(n_g, bool)
    y = np.zeros(n_g)
    ap_a = [None] * n_g
    ap_b = [None] * n_g
    do_arco = {k: [q for q, gq in enumerate(grupos) if gq[0] == k] for k in por_arco}
    ordem = {q: (k, r) for k, qs in do_arco.items() for r, q in enumerate(qs)}
    passo_ang = {k: float(np.mean(arcos[k]["dtheta"])) for k in por_arco}

    def faixas_de(q):
        k, r = ordem[q]
        qs = do_arco[k]
        d1 = (lim.percurso_movimento_mm / 2.0 if agrupar == "segurar" else percurso_cp_mm[k]
              if agrupar == "continuo" else lim.deslocamento_max_mm_grau * passo_ang[k]) * folga_vel
        fa = fb = None
        for sentido in (-1, 1):
            t = r + sentido
            while 0 <= t < len(qs) and not ocupado[qs[t]]:
                t += sentido
            if 0 <= t < len(qs):
                m_ = qs[t]
                d = d1 * abs(grupos[m_][2] - grupos[q][2])
                la, ha, lb, hb = ap_a[m_] - d, ap_a[m_] + d, ap_b[m_] - d, ap_b[m_] + d
                fa = (la, ha) if fa is None else (np.maximum(fa[0], la), np.minimum(fa[1], ha))
                fb = (lb, hb) if fb is None else (np.maximum(fb[0], lb), np.minimum(fb[1], hb))
        return fa, fb

    def precificar(q, gD):
        k, itens_q, _ = grupos[q]
        u, v, ab = modelo.mapas[modelo.itens[itens_q[0]][3]]
        lo, hi = limites_x[k]
        fa, fb = faixas_de(q)
        amostra = itens_q if len(itens_q) <= 4 else [itens_q[int(round(t))] for t in
                                                      np.linspace(0, len(itens_q) - 1, 4)]
        gm = sum(modelo.mapa_preco(n, gD) for n in amostra) / len(amostra)
        return _melhor_abertura(gm, ab, u, colim, lo, hi, fa, fb, largura_min=largura_min)

    def coluna(q, a, b):
        c = np.zeros(n_s, np.float32)
        for n in grupos[q][1]:
            c += modelo.coluna(n, a, b)
        return c / len(grupos[q][1])

    def mestre(maxiter):
        occ = np.nonzero(ocupado)[0]
        Co = C[:, occ]

        def fun(x):
            f, gD = custo(Co @ x)
            return f, Co.T @ gD
        r = minimize(fun, y[occ], jac=True, method="L-BFGS-B", bounds=[(0.0, None)] * len(occ),
                     options={"maxiter": maxiter, "ftol": 1e-12, "gtol": 1e-10})
        y[occ] = r.x
        return Co @ r.x

    D = np.zeros(n_s)
    while not ocupado.all():
        _, gD = custo(D)
        cand = sorted((precificar(q, gD)[3], q) for q in np.nonzero(~ocupado)[0])
        melhor_preco = cand[0][0]
        entrou = 0
        # nesta rodada entram os de melhor preço; cada um é reavaliado com os que acabaram de entrar como vizinhos
        quota = por_passo if ocupado.any() else max(por_passo, 2 * len(por_arco))
        y_medio = float(y[ocupado].mean()) if ocupado.any() else 1.0
        for preco0, q in cand:
            if entrou >= quota:
                break
            if entrou and preco0 > 0.3 * melhor_preco and melhor_preco < 0:
                break
            a, b, abertos, preco = precificar(q, gD)
            C[:, q] = coluna(q, a, b)
            ap_a[q], ap_b[q] = a, b
            ocupado[q] = True
            y[q] = 0.1 * y_medio if preco < 0 else 0.0
            entrou += 1
        D = mestre(iter_mestre)
        if aviso and (ocupado.all() or int(ocupado.sum()) % 30 < por_passo):
            aviso(f"Gerando os arcos: {int(ocupado.sum())}/{n_g} aberturas, custo {custo(D)[0]:.4f}")
    D = mestre(200)
    Acp, Bcp, chaves = [], [], []
    w = np.zeros(len(modelo.itens))
    for k in sorted(por_arco) if agrupar == "segurar" else ():
        ns = por_arco[k]
        N = len(ns)
        A = np.zeros((N + 1, colim.n_pares))
        B = np.zeros((N + 1, colim.n_pares))
        um_min = lim.um_por_grau_min * np.asarray(arcos[k]["dtheta"])
        for r, q in enumerate(do_arco[k]):
            j = 2 * r
            A[j], B[j] = ap_a[q], ap_b[q]
            A[min(j + 1, N)], B[min(j + 1, N)] = ap_a[q], ap_b[q]
            w[modelo.itens[ns[j]][2]] = max(float(y[q]), float(um_min[j]))
            if j + 1 < N:
                w[modelo.itens[ns[j + 1]][2]] = float(um_min[j + 1])        # intervalo de movimento: UM mínima
        if N % 2 == 0:
            A[N], B[N] = A[N - 1], B[N - 1]
        Acp.append(A)
        Bcp.append(B)
        chaves.append(list(range(N + 1)))
    for k in sorted(por_arco) if agrupar == "continuo" else ():
        ns = por_arco[k]
        qs = do_arco[k]
        Acp.append(np.array([ap_a[q] for q in qs]))
        Bcp.append(np.array([ap_b[q] for q in qs]))
        chaves.append(list(range(len(qs))))
        um_min = lim.um_por_grau_min * np.asarray(arcos[k]["dtheta"])
        for j, n in enumerate(ns):
            w[modelo.itens[n][2]] = max(0.5 * float(y[qs[j]] + y[qs[j + 1]]), float(um_min[j]))
    for k in sorted(por_arco) if agrupar == "setor" else ():
        N = len(por_arco[k])
        qs = do_arco[k]
        ch = sorted({0, N} | {int(round(grupos[q][2])) for q in qs})
        Ka = np.zeros((len(ch), colim.n_pares))
        Kb = np.zeros((len(ch), colim.n_pares))
        for r, cp in enumerate(ch):
            q = min(qs, key=lambda t: abs(grupos[t][2] - cp))          # pontas: a abertura do setor mais próximo
            Ka[r], Kb[r] = ap_a[q], ap_b[q]
        W = _interpolar_pontos(N + 1, ch)
        Acp.append(W @ Ka)
        Bcp.append(W @ Kb)
        chaves.append(ch)
        for q in qs:
            for n in grupos[q][1]:
                w[modelo.itens[n][2]] = y[q] / len(grupos[q][1])
    return Acp, Bcp, w, float(custo(D)[0]), chaves


def refinar_por_colunas(arcos, modelo: "ModeloIntervalos", custo, colim: Colimacao, lim: LimitesVMAT, limites_x,
                        Acp, Bcp, w, M: np.ndarray, motor, varreduras: int = 1, aviso=None, iter_mestre: int = 6,
                        tempo_max_s: float | None = None):
    """Refina as aberturas paradas (arcos de gerar_por_colunas com agrupar="segurar") com a dose EXATA do motor.

    Uma abertura por vez: tira a dose dela, calcula no modelo o mapa de preços do que falta e gera a melhor abertura
    para aquele gantry (respeitando o percurso até as vizinhas); a dose da candidata vem do motor
    (motor(k, j, a, b) → dose por UM nas amostras) e as UM de todos os intervalos são reotimizadas com a matriz
    exata M. A candidata só fica se o custo cair — o modelo só propõe, quem decide é o motor, então o custo nunca
    sobe. Devolve (Acp, Bcp, w, M, custo final, trocas aceitas)."""
    t0 = time.time()
    por_arco = {}
    for n, it in enumerate(modelo.itens):
        por_arco.setdefault(it[0], []).append(n)
    bw = np.concatenate([np.column_stack([lim.um_por_grau_min * a_["dtheta"], lim.um_por_grau_max * a_["dtheta"]])
                         for a_ in arcos])
    bnds = [(float(lo_), float(hi_)) for lo_, hi_ in bw]
    w = np.clip(np.asarray(w, float), bw[:, 0], bw[:, 1])
    M = np.ascontiguousarray(M, dtype=np.float64)        # float32 × vetor float64 copiava a matriz a cada produto

    def mestre(w0, maxiter):
        def fun(x):
            f, gD = custo(M @ x)
            return f, M.T @ gD
        r = minimize(fun, w0, jac=True, method="L-BFGS-B", bounds=bnds,
                     options={"maxiter": maxiter, "ftol": 1e-12, "gtol": 1e-10})
        return r.x, float(r.fun)

    f_atual = float(custo(M @ w)[0])
    aceitas = 0
    mudou = []
    slots = []
    for k, ns in sorted(por_arco.items()):
        N = len(ns)
        for j in range(0, N, 2):
            if j + 1 <= N and np.allclose(Acp[k][j], Acp[k][j + 1]) and np.allclose(Bcp[k][j], Bcp[k][j + 1]):
                slots.append((k, j, ns[j]))
    d2 = {k: float(lim.percurso_movimento_mm) for k in por_arco}
    for v in range(varreduras):
        # primeiro as aberturas com menos UM: são as que o plano não está usando e mais ganham ao serem refeitas
        ordem = sorted(slots, key=lambda t: w[modelo.itens[t[2]][2]])
        for cont, (k, j, n) in enumerate(ordem):
            if tempo_max_s is not None and time.time() - t0 > tempo_max_s:
                break
            o = modelo.itens[n][2]
            N = Acp[k].shape[0] - 1
            D_sem = M @ w - w[o] * M[:, o]
            _, gD = custo(D_sem)
            fa = fb = None
            for jv in (j - 2, j + 2):
                if 0 <= jv <= N - 1:
                    la, ha = Acp[k][jv] - d2[k], Acp[k][jv] + d2[k]
                    lb, hb = Bcp[k][jv] - d2[k], Bcp[k][jv] + d2[k]
                    fa = (la, ha) if fa is None else (np.maximum(fa[0], la), np.minimum(fa[1], ha))
                    fb = (lb, hb) if fb is None else (np.maximum(fb[0], lb), np.minimum(fb[1], hb))
            u, _v, ab = modelo.mapas[modelo.itens[n][3]]
            lo, hi = limites_x[k]
            a, b, abertos, preco = _melhor_abertura(modelo.mapa_preco(n, gD), ab, u, colim, lo, hi, fa, fb)
            if preco >= 0 or (np.abs(a - Acp[k][j]).max() < 2.0 and np.abs(b - Bcp[k][j]).max() < 2.0):
                continue
            col_velha = M[:, o].copy()
            M[:, o] = motor(k, j, a, b)
            w_teste = w.copy()
            w_teste[o] = max(w[o], 0.5 * float(np.mean(w)))
            w_novo, f_novo = mestre(w_teste, iter_mestre)
            if f_novo < f_atual * (1.0 - 1e-4):
                w, f_atual = w_novo, f_novo
                Acp[k][j], Bcp[k][j] = a, b
                Acp[k][min(j + 1, N)], Bcp[k][min(j + 1, N)] = a, b
                aceitas += 1
                mudou.append((k, j))
            else:
                M[:, o] = col_velha
            if aviso and cont % 30 == 29:
                aviso(f"Refinando as aberturas com o motor (varredura {v + 1}/{varreduras}): {cont + 1}/{len(ordem)}, "
                      f"{aceitas} trocas, custo {f_atual:.4f}")
    # os intervalos de movimento vizinhos das aberturas trocadas mudaram: dose exata deles de novo
    feitos = set()
    for k, j in mudou:
        N = Acp[k].shape[0] - 1
        for jt in (j - 1, j + 1):
            if 0 <= jt <= N - 1 and (k, jt) not in feitos:
                feitos.add((k, jt))
                M[:, modelo.itens[por_arco[k][jt]][2]] = motor(
                    k, jt, 0.5 * (Acp[k][jt] + Acp[k][jt + 1]), 0.5 * (Bcp[k][jt] + Bcp[k][jt + 1]))
    w, f_atual = mestre(w, 200)
    return Acp, Bcp, w, M, f_atual, aceitas


def _campo_intervalo(c: Campo, nome: str, g0: float, g1: float, a0, b0, a1, b1, jx, jy0, jy1=None,
                     jx1=None) -> Campo:
    """Um intervalo do arco como campo de dois pontos de controle: o motor soma as sub-aberturas com as lâminas
    andando de (a0, b0) a (a1, b1) — a dose real do intervalo, e não a de uma abertura média parada."""
    jy1 = jy0 if jy1 is None else jy1
    jx1 = jx if jx1 is None else jx1
    pcs = [{"gantry": float(g) % 360.0, "mlc_a": np.asarray(a, float).tolist(), "mlc_b": np.asarray(b, float).tolist(),
            "jaw_x": [float(jx_[0]), float(jx_[1])] if jx_ is not None else None,
            "jaw_y": [float(jy[0]), float(jy[1])], "mw": mw}
           for g, a, b, jy, jx_, mw in ((g0, a0, b0, jy0, jx, 0.0), (g1, a1, b1, jy1, jx1, 1.0))]
    return Campo(nome, float(g0) % 360.0, c.colimador, c.mesa, c.isocentro_mm,
                 jaw_x=(float(jx[0]), float(jx[1])) if jx is not None else None,
                 jaw_y=(float(jy0[0]), float(jy0[1])), mlc_a=pcs[0]["mlc_a"], mlc_b=pcs[0]["mlc_b"],
                 arco_fim=float(g1) % 360.0, sentido=c.sentido, pontos_controle=pcs)


def refinar_continuo(arcos, modelo: "ModeloIntervalos", custo, colim: Colimacao, limites_x, Acp, Bcp, w,
                     M: np.ndarray, motor, bnds, percurso_mm: dict, varreduras: int = 1, aviso=None,
                     iter_mestre: int = 6, tempo_max_s: float | None = None, largura_min: float | None = None):
    """Refina os pontos de controle de arcos de entrega contínua (as lâminas andam e a dose sai em todos os
    intervalos) com a dose EXATA do motor.

    Um ponto de controle por vez: tira metade da dose dos dois intervalos que ele toca, calcula no modelo o mapa de
    preços do que falta e gera a melhor abertura para aquele gantry, dentro do que as lâminas alcançam a partir dos
    dois pontos vizinhos no tempo de cada intervalo (percurso_mm[arco]: um valor ou um por intervalo). A dose dos dois intervalos com as lâminas em
    movimento vem do motor (motor(k, j, a0, b0, a1, b1) → dose por UM) e as UM são reotimizadas com a matriz exata.
    A troca só fica se o custo cair. Devolve (Acp, Bcp, w, M, custo, trocas)."""
    t0 = time.time()
    por_arco = {}
    for n, it in enumerate(modelo.itens):
        por_arco.setdefault(it[0], []).append(n)
    lo_w = np.array([b_[0] for b_ in bnds])
    hi_w = np.array([b_[1] for b_ in bnds])
    w = np.clip(np.asarray(w, float), lo_w, hi_w)
    M = np.ascontiguousarray(M, dtype=np.float64)

    def mestre(w0, maxiter):
        def fun(x):
            f, gD = custo(M @ x)
            return f, M.T @ gD
        r = minimize(fun, w0, jac=True, method="L-BFGS-B", bounds=bnds,
                     options={"maxiter": maxiter, "ftol": 1e-12, "gtol": 1e-10})
        return r.x, float(r.fun)

    f_atual = float(custo(M @ w)[0])
    aceitas = 0
    pontos = [(k, q) for k, ns in sorted(por_arco.items()) for q in range(len(ns) + 1)]

    def um_do_ponto(t):
        k, q = t
        ns = por_arco[k]
        return sum(w[modelo.itens[ns[j]][2]] for j in (q - 1, q) if 0 <= j < len(ns))
    parar = False
    for v in range(varreduras):
        ordem = sorted(pontos, key=um_do_ponto)
        for cont, (k, q) in enumerate(ordem):
            if tempo_max_s is not None and time.time() - t0 > tempo_max_s:
                parar = True
                break
            ns = por_arco[k]
            N = len(ns)
            viz = [j for j in (q - 1, q) if 0 <= j < N]
            os_ = [modelo.itens[ns[j]][2] for j in viz]
            D_sem = M @ w
            for o in os_:
                D_sem = D_sem - 0.5 * w[o] * M[:, o]
            _, gD = custo(D_sem)
            fa = fb = None
            for qv in (q - 1, q + 1):
                if 0 <= qv <= N:
                    d = float(np.asarray(percurso_mm[k], float).reshape(-1)[min(qv, q) if np.ndim(percurso_mm[k]) else 0])
                    la, ha, lb, hb = Acp[k][qv] - d, Acp[k][qv] + d, Bcp[k][qv] - d, Bcp[k][qv] + d
                    fa = (la, ha) if fa is None else (np.maximum(fa[0], la), np.minimum(fa[1], ha))
                    fb = (lb, hb) if fb is None else (np.maximum(fb[0], lb), np.minimum(fb[1], hb))
            s_nome = modelo.itens[ns[viz[-1]]][3]
            mesmos = [j for j in viz if modelo.itens[ns[j]][3] == s_nome]
            u, _v, ab = modelo.mapas[s_nome]
            lo, hi = limites_x[k]
            gm = sum(modelo.mapa_preco(ns[j], gD) for j in mesmos) / len(mesmos)
            a, b, abertos, preco = _melhor_abertura(gm, ab, u, colim, lo, hi, fa, fb, largura_min=largura_min)
            if preco >= 0 or (np.abs(a - Acp[k][q]).max() < 2.0 and np.abs(b - Bcp[k][q]).max() < 2.0):
                continue
            velhas = [M[:, o].copy() for o in os_]
            for j, o in zip(viz, os_):
                if j == q - 1:
                    M[:, o] = motor(k, j, Acp[k][j], Bcp[k][j], a, b)
                else:
                    M[:, o] = motor(k, j, a, b, Acp[k][j + 1], Bcp[k][j + 1])
            w_novo, f_novo = mestre(w, iter_mestre)
            if f_novo < f_atual * (1.0 - 1e-4):
                w, f_atual = w_novo, f_novo
                Acp[k][q], Bcp[k][q] = a, b
                aceitas += 1
            else:
                for o, col in zip(os_, velhas):
                    M[:, o] = col
            if aviso and cont % 30 == 29:
                aviso(f"Refinando os pontos de controle com o motor (varredura {v + 1}/{varreduras}): "
                      f"{cont + 1}/{len(ordem)}, {aceitas} trocas, custo {f_atual:.4f}")
        if parar:
            break
    w, f_atual = mestre(w, 200)
    return Acp, Bcp, w, M, f_atual, aceitas


def repartir_tempo(A: np.ndarray, B: np.ndarray, wk: np.ndarray, dtheta: np.ndarray, lim: LimitesVMAT,
                   tempo_s: float, um_util: float, extra: np.ndarray | None = None) -> np.ndarray:
    """Reparte o tempo do arco pelos intervalos (entrega contínua). Cada intervalo precisa de pelo menos o tempo do
    gantry, o das lâminas que já andam nele e o da UM dele na taxa máxima; a sobra vai por igual para os intervalos
    (os que entregam dose — UM > um_util — recebem o dobro dos de passagem); `extra` = segundos a mais pedidos
    pelos intervalos que estão com a UM no teto. Devolve o tempo de cada intervalo; a
    soma é tempo_s (ou a soma das necessidades, se já passa disso)."""
    perc = np.maximum(np.abs(np.diff(A, axis=0)), np.abs(np.diff(B, axis=0))).max(axis=1)
    need = np.maximum.reduce([np.asarray(dtheta, float) / lim.gantry_vel_max_graus_s,
                              perc / lim.lamina_vel_max_mm_s,
                              np.asarray(wk, float) * 60.0 / lim.taxa_dose_max_um_min])
    if need.sum() >= tempo_s:
        return need
    if extra is not None and np.any(extra > 0):
        # intervalos com a UM no teto pedem mais tempo: levam até metade da sobra, na proporção do pedido
        need = need + extra * min(1.0, 0.5 * (tempo_s - need.sum()) / float(extra.sum()))
    parte = np.where(np.asarray(wk) > um_util, 1.0, 0.5)
    lo_, hi_ = 0.0, 4.0 * tempo_s / len(need)
    for _ in range(50):
        tau = 0.5 * (lo_ + hi_)
        if np.maximum(need, tau * parte).sum() > tempo_s:
            hi_ = tau
        else:
            lo_ = tau
    return np.maximum(need, lo_ * parte)


def alisar_passagem(A: np.ndarray, B: np.ndarray, wk: np.ndarray, um_util: float, colim: Colimacao, lo: float,
                    hi: float) -> list[int]:
    """Pontos de controle de passagem (os dois intervalos vizinhos só com a UM mínima): as lâminas vão em linha reta
    da última abertura que entrega dose até a próxima, em vez de passear — o tempo que sobra vai para os intervalos
    que entregam. Altera A e B no lugar; devolve os pontos mudados."""
    n = A.shape[0]
    util = np.zeros(n, bool)
    util[0] = util[-1] = True
    forte = np.asarray(wk) > um_util
    util[:-1] |= forte
    util[1:] |= forte
    us = np.nonzero(util)[0]
    mudou = []
    for q0, q1 in zip(us[:-1], us[1:]):
        for q in range(q0 + 1, q1):
            t = (q - q0) / float(q1 - q0)
            a = (1.0 - t) * A[q0] + t * A[q1]
            b = (1.0 - t) * B[q0] + t * B[q1]
            reparar(a, b, colim, lo, hi, (b - a) > colim.gap_minimo_mm + 0.5)
            if np.abs(a - A[q]).max() > 0.5 or np.abs(b - B[q]).max() > 0.5:
                A[q], B[q] = a, b
                mudou.append(q)
    return mudou


def otimizar_pontos(arcos, Acp, Bcp, w, modelo: ModeloIntervalos, custo, colim, lim: LimitesVMAT, linhas_arco,
                    limites_x, faixas=None, maxiter: int = 120, passo_mm: float = 10.0, chaves: list | None = None,
                    suavidade_mm: float = 20.0, amarrar: bool = False, percurso_int: list | None = None):
    """Posições das lâminas nos pontos de controle e UM dos intervalos juntos, no modelo rápido por intervalo
    (calibrado pela dose do motor), numa região de confiança de ±passo_mm.

    chaves: por arco, os índices dos pontos-chave — só eles são variáveis; os outros pontos são a interpolação linear
    dos vizinhos (resolução progressiva: poucos pontos-chave primeiro, depois mais). None = todos os pontos.
    Penalidades: gap, (MLCi) interdigitação, percurso por grau acima do limite (que só alonga a entrega) e dentes
    entre pares vizinhos acima de suavidade_mm (aberturas recortadas rendem menos do que o modelo prevê)."""
    g = colim.gap_minimo_mm
    interdig = getattr(colim, "interdigitacao", True)
    lay = []                                                  # por arco: (ofs, n_chaves, nL)
    Ws = []
    x0, bnds = [], []
    for k in range(len(arcos)):
        L = linhas_arco[k]
        ncp = Acp[k].shape[0]
        if amarrar:                                           # aberturas paradas: os dois pontos de cada parada juntos
            ch = list(range(0, ncp - 1, 2))
            Wk = np.zeros((ncp, len(ch)))
            Wk[np.arange(ncp), np.minimum(np.arange(ncp) // 2, len(ch) - 1)] = 1.0
            Ws.append(Wk)
        else:
            ch = list(range(ncp)) if chaves is None else list(chaves[k])
            Ws.append(None if chaves is None else _interpolar_pontos(ncp, ch))
        lay.append((len(x0), len(ch), len(L)))
        lo, hi = limites_x[k]
        blk = np.stack([Acp[k][ch][:, L], Bcp[k][ch][:, L]], axis=-1).ravel()
        x0 += blk.tolist()
        if faixas is None:
            bnds += [(lo, hi - g), (lo + g, hi)] * (len(ch) * len(L))
        else:
            for j in ch:
                for i in L:
                    e = faixas[k][j, i]
                    if np.isnan(e[0]):                       # par fechado neste setor: parado
                        bnds += [(Acp[k][j, i], Acp[k][j, i]), (Bcp[k][j, i], Bcp[k][j, i])]
                    else:
                        e0, e1 = max(e[0], lo), min(e[1], hi)
                        bnds += [(e0, max(e1 - g, e0)), (min(e0 + g, e1), e1)]
    nX = len(x0)
    # região de confiança: o modelo rápido só vale perto das aberturas em que foi calibrado
    if amarrar:                                               # nada é empurrado para dentro dos limites na partida
        bnds = [(max(min(lo_, x), x - passo_mm), min(max(hi_, x), x + passo_mm)) for (lo_, hi_), x in zip(bnds, x0)]
    else:
        bnds = [(max(lo_, x - passo_mm), min(hi_, x + passo_mm)) if lo_ <= x <= hi_ else (lo_, hi_)
                for (lo_, hi_), x in zip(bnds, x0)]
    x0 = np.r_[np.asarray(x0, float), np.asarray(w, float)]
    for arco in arcos:
        for dg in arco["dtheta"]:
            bnds.append((lim.um_por_grau_min * dg, lim.um_por_grau_max * dg))
    x0 = np.clip(x0, [b[0] for b in bnds], [b[1] if b[1] is not None else np.inf for b in bnds])
    rho = 1e-2
    rho_s = 2e-5

    def desempacotar(x):
        Ak, Bk = [], []
        for k, (o, nch, nL) in enumerate(lay):
            blk = x[o:o + 2 * nch * nL].reshape(nch, nL, 2)
            A, B = Acp[k].copy(), Bcp[k].copy()
            if Ws[k] is None:
                A[:, linhas_arco[k]] = blk[..., 0]
                B[:, linhas_arco[k]] = blk[..., 1]
            else:
                A[:, linhas_arco[k]] = Ws[k] @ blk[..., 0]
                B[:, linhas_arco[k]] = Ws[k] @ blk[..., 1]
            Ak.append(A)
            Bk.append(B)
        return Ak, Bk

    def fun(x):
        Ak, Bk = desempacotar(x)
        wv = x[nX:]
        f, gA_t, gB_t, gw, _ = modelo.avaliar(Ak, Bk, wv, custo)
        gx = np.zeros_like(x)
        gx[nX:] = gw
        gA = [gA_t[k][:, linhas_arco[k]] for k in range(len(lay))]
        gB = [gB_t[k][:, linhas_arco[k]] for k in range(len(lay))]
        pen = 0.0
        for k, arco in enumerate(arcos):
            L = linhas_arco[k]
            A, B = Ak[k][:, L], Bk[k][:, L]
            pA, pB = np.zeros_like(A), np.zeros_like(B)
            e = np.maximum(A - B + g, 0.0)                                   # gap
            pen += float((e * e).sum())
            pA += 2 * e
            pB -= 2 * e
            viz = np.nonzero(np.diff(L) == 1)[0] if len(L) > 1 else np.zeros(0, int)
            if not interdig and len(viz):                                    # MLCi
                for j0, j1 in ((viz, viz + 1), (viz + 1, viz)):
                    e2 = np.maximum(A[:, j0] - B[:, j1] + g, 0.0)
                    pen += float((e2 * e2).sum())
                    pA[:, j0] += 2 * e2
                    pB[:, j1] -= 2 * e2
            if len(viz) and suavidade_mm > 0:                                # dentes entre pares vizinhos abertos
                ab_ = (B - A) > g + 1.0
                amb = ab_[:, viz] & ab_[:, viz + 1]
                for M, pM in ((A, pA), (B, pB)):
                    d = (M[:, viz + 1] - M[:, viz]) * amb
                    ex = np.maximum(np.abs(d) - suavidade_mm, 0.0) * np.sign(d)
                    pen += (rho_s / rho) * float((ex * ex).sum())
                    pM[:, viz + 1] += 2 * (rho_s / rho) * ex
                    pM[:, viz] -= 2 * (rho_s / rho) * ex
            dmax = lim.deslocamento_max_mm_grau * np.asarray(arco["dtheta"])[:, None]
            if percurso_int is not None:
                dmax = np.asarray(percurso_int[k], float)[:, None]
            for M, pM in ((A, pA), (B, pB)):                                  # percurso por grau
                d = np.diff(M, axis=0)
                ex = np.maximum(np.abs(d) - dmax, 0.0) * np.sign(d)
                pen += float((ex * ex).sum())
                pM[1:] += 2 * ex
                pM[:-1] -= 2 * ex
            o, nch, nL = lay[k]
            GA, GB = gA[k] + rho * pA, gB[k] + rho * pB
            if Ws[k] is not None:
                GA, GB = Ws[k].T @ GA, Ws[k].T @ GB
            gx[o:o + 2 * nch * nL] = np.stack([GA, GB], axis=-1).ravel()
        return f + rho * pen, gx

    r = minimize(fun, x0, jac=True, method="L-BFGS-B", bounds=bnds,
                 options={"maxiter": maxiter, "ftol": 1e-13, "gtol": 1e-11})
    Ak, Bk = desempacotar(r.x)
    return Ak, Bk, np.asarray(r.x[nX:], float)


def _mesmos_pontos(p1, p2) -> bool:
    """Mesmos pontos de controle (mesma geometria e mesmas frações de UM): a dose/UM do arco é a mesma."""
    if len(p1) != len(p2):
        return False
    for a, b in zip(p1, p2):
        if a["gantry"] != b["gantry"] or a["mlc_a"] != b["mlc_a"] or a["mlc_b"] != b["mlc_b"] or \
                a["jaw_y"] != b["jaw_y"] or a.get("jaw_x") != b.get("jaw_x") or abs(a["mw"] - b["mw"]) > 1e-9:
            return False
    return True


def _pontos_controle(arco, A, B, wk, jaws_k, JY: np.ndarray | None = None, JX: np.ndarray | None = None) -> list[dict]:
    jx, jy = jaws_k
    tot = float(np.sum(wk))
    mw = np.r_[0.0, np.cumsum(wk) / max(tot, 1e-12)]
    mw[-1] = 1.0
    return [{"gantry": round(float(arco["angs"][j]), 2), "mlc_a": [round(float(x), 1) for x in A[j]],
             "mlc_b": [round(float(x), 1) for x in B[j]],
             "jaw_x": (list(jx) if jx else None) if JX is None else [float(JX[j, 0]), float(JX[j, 1])],
             "jaw_y": list(jy) if JY is None else [float(JY[j, 0]), float(JY[j, 1])],
             "mw": round(float(mw[j]), 6)} for j in range(len(arco["angs"]))]


# ------------------------------------------------------------------ otimização completa
def otimizar_vmat(plano: Plano, grade: calculo.GradeDose, doses_um: dict, objetivos: list, corpo: np.ndarray,
                  colim: Colimacao, modelo, limites: LimitesVMAT | None = None, setor_graus: float = 40.0,
                  iteracoes: int = 2, margem_mm: float = 5.0, res_u_mm: float = 2.5, sigma_mm: tuple = (3.0, 3.5),
                  peso_nto: float = 1.0, suavidade: float = 2.0, kernels=None, posicao: str = "HFS",
                  permitir_demonstracao: bool = False, progresso=None, evitar: list | None = None,
                  flash_mm: float = 0.0, flash_pele_mm: float = 5.0, grade_grossa: bool = True,
                  polimento_fino: bool = True, passo_aberto: int = 2,
                  espacamento_cp_graus: float | None = None, segurar: bool = False, um_exata: bool = True,
                  dinamico: bool = True, folga: float = 0.35,
                  reduzir: list | None = None, nucleo: np.ndarray | None = None, razao_alvo: float = 1.055,
                  fator_reducao: float | None = None,
                  aperto_queda: float = 1.0, peso_faixa: float = 3.0, metodo: str = "colunas", iter_nivel: int = 60, progressivo: bool = False, polimentos: int = 0, peso_tecido: float = 1.0, jaw_y_segue: bool = False, jaw_x_segue: bool = True, entrega: str = "continua", fator_tempo: float = 2.0, partida: str = "auto", tempo_entrega_s: float | None = None, largura_min_mm: float | None = None, reotimizar: bool = False, um_na_grade: bool = False, cobertura_pct: float | None = None, _so_sequenciar: bool = False, _diag: dict | None = None) -> ResultadoVMAT:
    """Otimiza os arcos do plano (campos com arco_fim/sentido). objetivos: imrt.Objetivo. evitar: [(nome, máscara,
    modo)]; flash_mm > 0 liga o auto-flash.
    reduzir: [(nome, máscara, peso)] — órgãos em que a dose é empurrada para o mais baixo possível (redução
    automática) sem estragar a homogeneidade do alvo (D2/D98 ≤ razao_alvo); None desliga (só os objetivos dados).
    nucleo: máscara do CTV/GTV — o máximo de dose fica dentro dele (a casca PTV−CTV tem teto mais baixo).
    entrega = "continua" (padrão): as lâminas andam e a dose sai em todos os intervalos; o tempo de cada arco é
    fator_tempo × o tempo do gantry na velocidade máxima (o percurso das lâminas e a UM por intervalo ficam limitados
    ao que cabe nesse tempo); tempo_entrega_s, se dado, é o tempo total dos arcos e define o fator_tempo.
    "segurar": aberturas paradas alternadas com intervalos de movimento (mais lento).
    partida = "janela": os arcos começam de uma janela deslizante por setor (como o sliding window) e são refinados
    com o motor; "colunas": começam da geração de colunas; "auto": janela com arcos de mesmo colimador, colunas
    com colimadores diferentes; "conformado" (modo simples): as lâminas começam conformadas ao alvo em todos os
    pontos de controle e o refino só recorta e pesa — aberturas grandes (largura_min_mm), pouca UM, entrega rápida.
    reotimizar=True: parte dos arcos que o plano já tem (mesmos pontos de controle) — pula a fluência e a geração dos
    arcos e só refaz as UM e o refino com os objetivos atuais; bem mais rápido, para ajustes num plano pronto."""
    t0 = time.time()
    continua = entrega == "continua" and metodo == "colunas" and not progressivo
    plano._exigir_rascunho()
    aviso = progresso or (lambda m: None)
    lim = copy.copy(limites or LimitesVMAT())
    if espacamento_cp_graus:
        lim.espacamento_cp_graus = float(espacamento_cp_graus)
    principais = [c for c in plano.campos if c.campo_pai is None]
    arcos_c = [c for c in principais if c.e_arco]
    if not arcos_c:
        raise ValueError("Crie os arcos antes de otimizar o VMAT")
    # arcos já otimizados (para reotimizar em cima deles): pontos de controle e UM de cada um
    base_pc = {c.nome: (copy.deepcopy(c.pontos_controle), float(c.mu or 0.0)) for c in arcos_c
               if reotimizar and c.pontos_controle and (c.mu or 0) > 0}
    if reotimizar and len(base_pc) != len(arcos_c):
        raise ValueError("Reotimizar: o plano ainda não tem os arcos otimizados (use Otimizar)")
    if len(arcos_c) != len(principais):
        raise ValueError("VMAT: o plano só pode ter arcos (remova os campos estáticos)")
    alvos = [o for o in objetivos if o.tipo == "alvo"]
    if not alvos:
        raise ValueError("Defina pelo menos um alvo com dose")
    for o in objetivos:
        if o.tipo not in I.TIPOS:
            raise ValueError(f"Tipo de objetivo desconhecido: {o.tipo}")
    fx = plano.prescricao.fracoes
    rng = np.random.default_rng(0)
    avisos = []
    todos_alvos = np.zeros_like(corpo)
    for o in alvos:
        todos_alvos |= o.mascara
    eixos = (grade.x, grade.y, grade.z)

    # ---- setores de cada arco: um campo conformado no meio de cada setor
    aviso("Montando os setores dos arcos…")
    arcos, setores = [], []
    for c in arcos_c:
        erros = validar_arco(c.gantry, c.arco_fim, c.sentido)
        if erros:
            raise ValueError("; ".join(erros))
        c.segmentos = None
        angs = angulos_cp(c.gantry, c.arco_fim, c.sentido, lim.espacamento_cp_graus)
        N = len(angs) - 1
        passo = comprimento_arco(c.gantry, c.arco_fim, c.sentido) / N
        sinal = 1.0 if c.sentido == "CW" else -1.0
        n_set = max(1, int(round(setor_graus / passo)))
        mg = float(c.margem_mm if c.margem_mm is not None else margem_mm)
        lista, setor_int = [], []
        for s0 in range(0, N, n_set):
            s1 = min(N, s0 + n_set)
            meio = (angs[s0] + sinal * passo * (s1 - s0) / 2) % 360.0
            cs = Campo(f"{c.nome}~{len(lista):02d}", round(float(meio), 2), c.colimador, c.mesa, c.isocentro_mm,
                       energia_mv=c.energia_mv)
            ajustar(cs, colim, [(todos_alvos, Margem.uniforme(mg))], [], eixos, OpcoesAjuste("fora"), posicao=posicao)
            lista.append((s0, s1, cs))
            setor_int += [cs.nome] * (s1 - s0)
        arcos.append({"campo": c, "angs": angs, "dtheta": np.full(N, passo), "setores": lista,
                      "setor_int": setor_int, "sinal": sinal})
        setores += [cs for _, _, cs in lista]
    if flash_mm > 0:
        com = [cs.nome for cs in setores if I.aplicar_flash(cs, colim, grade, corpo, todos_alvos, flash_mm,
                                                             flash_pele_mm, posicao)]
        if com:
            avisos.append(f"Auto-flash de {flash_mm:g} mm em {len(com)} de {len(setores)} setores")
    o = 0
    for arco in arcos:
        n = len(arco["setor_int"])
        arco["ofs_w"] = list(range(o, o + n))
        o += n
    nW = o
    # limites das lâminas por arco e jaws fixos do arco (envelope dos setores)
    limites_x, jaws = [], []
    for arco in arcos:
        cs_l = [cs for _, _, cs in arco["setores"]]
        abre = [np.asarray(cs.mlc_b) - np.asarray(cs.mlc_a) > colim.gap_minimo_mm + 0.5 for cs in cs_l]
        lo = min(float(np.asarray(cs.mlc_a)[m].min()) for cs, m in zip(cs_l, abre) if m.any()) - 5.0
        hi = max(float(np.asarray(cs.mlc_b)[m].max()) for cs, m in zip(cs_l, abre) if m.any()) + 5.0
        lo, hi = max(lo, -colim.lamina_max_mm), min(hi, colim.lamina_max_mm)
        limites_x.append((lo, hi))
        jy = (min(cs.jaw_y[0] for cs in cs_l), max(cs.jaw_y[1] for cs in cs_l))
        jx = None
        if colim.tem_jaw_x:
            jx = (max(min(cs.jaw_x[0] for cs in cs_l), lo), min(max(cs.jaw_x[1] for cs in cs_l), hi))
        jaws.append((jx, jy))

    # ---- amostras, custo e tecido normal (como no IMRT)
    passo_g = float(abs(grade.x[1] - grade.x[0]))
    dist = distance_transform_edt(~todos_alvos, sampling=(abs(grade.z[1] - grade.z[0]), abs(grade.y[1] - grade.y[0]),
                                                           passo_g))
    rx_max = max(o.dose_gy for o in alvos)
    auto = reduzir is not None

    def _homog(D_):
        """(D2/Dfrio, Dfrio/média) do alvo; Dfrio = D98, ou o percentil da cobertura pedida (cobertura_pct)."""
        if not cobertura_pct:
            return I.homogeneidade(D_)
        frio, d2 = np.percentile(D_, [100.0 - float(cobertura_pct), 98])
        return float(d2 / max(frio, 1e-9)), float(frio / max(float(D_.mean()), 1e-9))

    if auto and nucleo is not None and (todos_alvos & nucleo).any() and (todos_alvos & ~nucleo).any():
        # máximo dentro do CTV: a casca PTV − CTV não passa de 104,5%
        objetivos = list(objetivos) + [I.Objetivo("casca do alvo", todos_alvos & ~nucleo, "max", 1.045 * rx_max,
                                                 peso=3.0)]
    if auto:                                            # faixa estreita no alvo: homogeneidade antes da redução
        faixa = []
        for o in alvos:
            f_lo = 1.0 - 0.35 * (razao_alvo - 1.0)              # D2/D98 = 1,055 → 98,1% a 103%; 1,07 → 97,5% a 103,9%
            f_hi = f_lo * razao_alvo - 0.005
            if cobertura_pct:
                # cobertura por volume (ex.: 96%): a fração restante do alvo pode ficar mais fria — é o que deixa
                # ceder a borda vizinha a um órgão (PTV medial junto da mama contralateral), como no plano manual
                faixa.append(I.Objetivo(o.nome + " (mín)", o.mascara, "dvh_min", f_lo * o.dose_gy,
                                        volume_pct=float(cobertura_pct), peso=peso_faixa))
                faixa.append(I.Objetivo(o.nome + " (piso)", o.mascara, "min", 0.85 * o.dose_gy,
                                        peso=peso_faixa / 6.0))
            else:
                faixa.append(I.Objetivo(o.nome + " (mín)", o.mascara, "min", f_lo * o.dose_gy, peso=peso_faixa))
            if o.dose_gy >= rx_max - 1e-6:
                faixa.append(I.Objetivo(o.nome + " (máx)", o.mascara, "max", f_hi * o.dose_gy, peso=peso_faixa))
        objetivos = list(objetivos) + faixa
    normal = corpo & (dist > (0.0 if auto else 3.0))
    mascs = [o.mascara for o in objetivos] + [normal]
    nmax = [15000 if o.tipo == "alvo" else 6000 for o in objetivos] + [30000 if auto else 20000]
    perto_alvo = dist <= 3.0
    red_m = []
    if auto:
        usado = todos_alvos.copy()
        for nome_r, m_r, peso_r in reduzir:
            mr = m_r & corpo & ~perto_alvo
            if mr.any():
                red_m.append((nome_r, mr, float(peso_r)))
                usado |= m_r
        anel = corpo & ~todos_alvos & (dist <= 30.0)
        mascs += [mr for _, mr, _ in red_m] + [anel]
        nmax += [5000] * len(red_m) + [12000]
    idx, partes = I._amostras(mascs, nmax, rng)
    n_obj = len(objetivos)
    d_nto = dist.ravel()[idx[partes[n_obj]]]
    if auto:
        lim_nto = I.limite_queda(d_nto, rx_max, aperto_queda)
    else:
        lim_nto = rx_max * (0.55 + 0.50 * np.exp(-0.05 * (d_nto - 3.0)))
    custo = I.Custo(objetivos, partes[:n_obj], (partes[n_obj], lim_nto, peso_nto)
                    if peso_nto > 0 else None)
    if auto:
        for q, (_, _, peso_r) in enumerate(red_m):
            custo.reducoes.append((partes[n_obj + 1 + q], peso_r, rx_max))
        custo.reducoes.append((partes[n_obj + 1 + len(red_m)], peso_tecido, rx_max))   # anel de 3 cm: conformidade
        custo.reducoes.append((partes[n_obj], peso_tecido, rx_max))                      # todo o tecido normal
    kz, ky, kx = np.unravel_index(idx, grade.eta.shape)
    pts = (grade.x[kx], grade.y[ky], grade.z[kz])
    gg = I._grade_grossa(grade) if grade_grossa and passo_g < 4.5 else grade

    def amostrar(lista_campos, rotulo, rapido=False):
        out = {}
        for j, cs in enumerate(lista_campos):
            if j % 15 == 0:
                aviso(f"{rotulo}… {j}/{len(lista_campos)}")
            d = calculo.dose_por_um(gg, [cs], colim, modelo, kernels, posicao, permitir_demonstracao,
                                    rapido=rapido)[cs.nome]
            out[cs.nome] = I._amostrar_grossa(d, gg, pts)
        return out

    mapas = {cs.nome: I._grade_fluencia(cs, colim, res_u_mm) for cs in setores}
    if evitar:
        bloq = 0
        for cs in setores:
            u, v, ab = mapas[cs.nome]
            bq = I.bloqueio_avoidance(grade, cs, u, v, posicao, todos_alvos, [(m, modo) for _, m, modo in evitar])
            mapas[cs.nome] = (u, v, ab & ~bq)
            bloq += int((ab & bq).sum())
        if bloq:
            avisos.append(f"Avoidance bloqueou {bloq} células de fluência nos setores")
    zona_flash = {}
    if flash_mm > 0:
        from tps.planejamento.ajuste_mlc import bev_da_estrutura
        for cs in setores:
            u, v, ab = mapas[cs.nome]
            zona_flash[cs.nome] = ab & ~bev_da_estrutura(corpo, eixos, cs, u, v, posicao=posicao).m
    mu0 = 100.0
    abertos = amostrar(setores, "Calculando os setores abertos")
    d_ab = {cs.nome: fx * mu0 * abertos[cs.nome] for cs in setores}
    limites_lam = np.asarray(colim.limites_laminas)
    sig = (sigma_mm[0] / float(limites_lam[1] - limites_lam[0]), sigma_mm[1] / res_u_mm)
    mod = I.ModeloFluencia(setores, mapas, grade, idx, d_ab, sig, posicao)
    blocos = {cs.nome: bl for cs, bl in zip(setores, mod.blocos)}
    livres = mod.livres()
    for cs in setores:
        if cs.nome in zona_flash:
            bl = blocos[cs.nome]
            livres[bl["ofs"]:bl["ofs"] + bl["n"]] &= ~zona_flash[cs.nome].ravel()

    # entrega contínua: tempo de cada arco, de cada intervalo e o que as lâminas andam nele
    mesmo_colim = len({round(float(a_["campo"].colimador), 1) for a_ in arcos}) == 1
    if partida == "auto":
        partida = "janela" if mesmo_colim else "colunas"
    if tempo_entrega_s:
        t_gantry = sum(float(np.sum(a_["dtheta"])) for a_ in arcos) / lim.gantry_vel_max_graus_s
        fator_tempo = max(float(tempo_entrega_s) / max(t_gantry, 1e-6), 1.0)
    # 4% de folga: a normalização final costuma subir a UM alguns por cento
    t_alvo = [np.asarray(a_["dtheta"], float) / lim.gantry_vel_max_graus_s * max(0.96 * float(fator_tempo), 1.0)
              for a_ in arcos]
    perc_cp = {k_: float(lim.lamina_vel_max_mm_s * np.mean(t_)) for k_, t_ in enumerate(t_alvo)}
    janela = continua and partida == "janela"
    dividida = janela and len(arcos) > 1 and mesmo_colim      # cada arco varre uma parte da largura do campo

    def variacao(G):
        """Subidas da fluência ao longo do percurso das lâminas, por linha de pares (em unidades de fluência): é o
        que a janela deslizante paga em UM. Devolve (valor por linha, função que dá o gradiente)."""
        d = np.diff(np.concatenate([np.zeros((G.shape[0], 1)), G], axis=1), axis=1)
        sobe = d > 0

        def grad(pesos):
            g = np.where(sobe, pesos[:, None], 0.0)
            g[:, :-1] -= g[:, 1:].copy()
            return g
        return np.where(sobe, d, 0.0).sum(axis=1), grad

    # tempo que sobra para a UM depois de as lâminas atravessarem o campo de cada setor (janela deslizante)
    t_um_max = None
    if janela:
        t_trav = sum(float(mapas[cs.nome][2].any(axis=0).sum()) * res_u_mm / (len(arcos) if dividida else 1.0)
                     for cs in setores) / lim.lamina_vel_max_mm_s
        t_tot = float(sum(t_.sum() for t_ in t_alvo))
        t_um_max = max(0.9 * (t_tot - t_trav), 0.15 * t_tot)

    def tempo_um(Fv):
        """Tempo de UM (s) que a janela deslizante pede para entregar a fluência, somado nos setores (máximo suave
        das linhas de cada setor), e o gradiente."""
        p_ = 8.0
        tot, gr = 0.0, np.zeros_like(Fv)
        k_um = mu0 * 60.0 / lim.taxa_dose_max_um_min
        for bl in mod.blocos:
            ab = bl["ab"]
            G = np.where(ab, Fv[bl["ofs"]:bl["ofs"] + bl["n"]].reshape(bl["shape"]), 0.0)
            tv, grad = variacao(G)
            mx = float(tv.max())
            if mx <= 1e-12:
                continue
            r_ = tv / mx
            nrm = float((r_ ** p_).sum()) ** (1.0 / p_)
            tot += k_um * mx * nrm
            gr[bl["ofs"]:bl["ofs"] + bl["n"]] = (k_um * grad((r_ ** (p_ - 1.0)) / nrm ** (p_ - 1.0)) * ab).ravel()
        return tot, gr

    # ---- 1. fluência por setor
    F = np.where(livres, 1.0, 0.0)
    D0 = mod.dose(F)
    a0 = alvos[0]
    F *= a0.dose_gy / max(float(D0[partes[objetivos.index(a0)]].mean()), 1e-9)

    def suav(Fv):
        f, gr = 0.0, np.zeros_like(Fv)
        for bl in mod.blocos:
            Fc = Fv[bl["ofs"]:bl["ofs"] + bl["n"]].reshape(bl["shape"])
            ab = bl["ab"]
            du = np.diff(Fc, axis=1) * (ab[:, 1:] & ab[:, :-1])
            dv = np.diff(Fc, axis=0) * (ab[1:] & ab[:-1])
            nrm = max(ab.sum(), 1)
            f += suavidade * (float((du ** 2).sum()) + 0.5 * float((dv ** 2).sum())) / nrm
            gs = np.zeros_like(Fc)
            gs[:, 1:] += 2 * suavidade * du / nrm
            gs[:, :-1] -= 2 * suavidade * du / nrm
            gs[1:] += suavidade * dv / nrm
            gs[:-1] -= suavidade * dv / nrm
            gr[bl["ofs"]:bl["ofs"] + bl["n"]] = gs.ravel()
        return f, gr

    aviso("Otimizando a fluência dos setores…")

    def obj(Fv):
        f, gD = custo(mod.dose(Fv))
        fs, gs = suav(Fv)
        g = mod.grad(gD) + gs
        if t_um_max is not None:
            # a fluência tem de caber no tempo de entrega: o que passa do tempo de UM disponível é penalizado
            tm, gt = tempo_um(Fv)
            ex = tm / t_um_max - 1.0
            if ex > 0:
                f += 20.0 * ex * ex
                g = g + (40.0 * ex / t_um_max) * gt
        return f + fs, g * livres
    bnds_F = [(0.0, None) if lv else (0.0, 0.0) for lv in livres]
    i_alvo0 = partes[objetivos.index(a0)]
    if base_pc:
        # reotimização: os arcos já existem; a fluência não é refeita e o fator da redução parte do que o plano tinha
        etapas = {"reotimizado": True}
        if auto:
            custo.fator_reducao = float(fator_reducao) if fator_reducao is not None else FATOR_MIN
            etapas["reducao"] = {"fator": custo.fator_reducao, "reaproveitado": True}
    else:
        F = I._minimizar_al(obj, F, bnds_F, custo, mod.dose, 4, 400, aviso)
        etapas = {"fluencia": round(float(custo(mod.dose(F))[0]), 5)}
        if t_um_max is not None:
            etapas["tempo_um_fluencia_s"] = [round(tempo_um(F)[0], 1), round(t_um_max, 1)]
    if base_pc:
        pass
    elif auto and fator_reducao is not None:
        custo.fator_reducao = float(fator_reducao)
        F = I._minimizar_al(obj, F, bnds_F, custo, mod.dose, 3, 250)
        etapas["reducao"] = {"fator": float(fator_reducao), "fixo": True}
    elif auto:
        F, fr_ok, h_red = I.ajustar_reducao(
            custo, lambda x: I._minimizar_al(obj, x, bnds_F, custo, mod.dose, 3, 250), mod.dose, i_alvo0, F,
            razao_max=razao_alvo, aviso=aviso)
        etapas["reducao"] = {"fator": fr_ok, "historico": h_red}
        etapas["fluencia_base"] = round(custo.base(mod.dose(F)), 5)
    if _diag is not None:
        _diag.update(idx=idx, partes=partes, n_obj=n_obj, D_fluencia=mod.dose(F), nomes_red=[n for n, _, _ in red_m],
                     custo=custo)
        if _diag.get("parar") == "fluencia":
            return ResultadoVMAT({}, 0.0, [], avisos, round(time.time() - t0, 1), {}, etapas)

    gr_fina = grade
    # modelo rápido: campo aberto do setor no gantry dos intervalos (um cálculo a cada `passo_aberto` intervalos do
    # setor; a geometria de cada intervalo usa o próprio gantry)
    abertos_int, rep = [], []
    for k, arco in enumerate(arcos):
        c, angs = arco["campo"], arco["angs"]
        for s0, s1, cs in arco["setores"]:
            for j in range(s0, s1):
                d = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
                abertos_int.append(Campo(f"{c.nome}^{j:03d}", float((angs[j] + d / 2) % 360.0), c.colimador, c.mesa,
                                         c.isocentro_mm, jaw_x=cs.jaw_x, jaw_y=cs.jaw_y, mlc_a=cs.mlc_a,
                                         mlc_b=cs.mlc_b))
                jr = s0 + min(((j - s0) // passo_aberto) * passo_aberto + passo_aberto // 2, s1 - 1 - s0)
                rep.append(arco["ofs_w"][jr])
    unicos = sorted(set(rep))
    am = amostrar([abertos_int[o] for o in unicos], "Calculando o campo aberto ao longo dos arcos", rapido=True)
    d0 = {o: fx * am[abertos_int[o].nome] for o in unicos}
    modelo_cp = ModeloIntervalos(arcos, mapas, abertos_int, [d0[r] for r in rep], grade, idx, sig, posicao)
    modelo_cp.transm = float(getattr(modelo, "mlc_transmission", 0.0) or 0.0)
    if _so_sequenciar:
        metodo = "janela"
    Fquant, Fslot, _dump = np.zeros(mod.n), np.zeros(mod.n), []

    def sequenciar_janela(folga_de=None, dividir=None):
        """Janela deslizante por setor a partir da fluência dos setores → (A, B por arco, UM por intervalo).
        dividir: {setor → (fluência, parte da abertura)} quando os arcos repartem a largura do campo."""
        Acp, Bcp, w = [], [], np.zeros(nW)
        for k, arco in enumerate(arcos):
            N = len(arco["setor_int"])
            A = np.zeros((N + 1, colim.n_pares))
            B = np.zeros((N + 1, colim.n_pares))
            lo, hi = limites_x[k]
            parado = np.full(colim.n_pares, 0.5 * (lo + hi))
            fim_setor = None
            for q, (s0, s1, cs) in enumerate(arco["setores"]):
                bl = blocos[cs.nome]
                u, v, ab = mapas[cs.nome]
                Fc = np.where(ab, F[bl["ofs"]:bl["ofs"] + bl["n"]].reshape(bl["shape"]), 0.0)
                zf = zona_flash.get(cs.nome)
                if zf is not None and zf.any() and (ab & ~zf).any():
                    _, (ii, jj) = distance_transform_edt(~(ab & ~zf), return_indices=True)
                    Fc = np.where(zf, Fc[ii, jj], Fc)
                nint = s1 - s0
                nslots = max(nint // 2, 1) if segurar else nint
                if dividir and cs.nome in dividir:
                    Fc, ab = dividir[cs.nome]
                if dinamico and not segurar:
                    ap, delta = sequenciar_dinamico(Fc, ab, u, nslots, 1 if q % 2 == 0 else -1, colim, lo, hi, parado,
                                                    folga=folga_de(k, cs, nint) if folga_de else folga)
                else:
                    ap, delta = sequenciar_setor(Fc, ab, u, nslots, 1 if q % 2 == 0 else -1, colim, lo, hi, parado)
                if _so_sequenciar:
                    _dump.append((Fc.copy(), ab.copy(), u.copy(), s1 - s0, 1 if q % 2 == 0 else -1, lo, hi,
                                  None if parado is None else np.array(parado)))
                if _so_sequenciar and ap:                          # diagnóstico: quantização e aberturas sem média
                    Fquant[bl["ofs"]:bl["ofs"] + bl["n"]] = (np.rint(Fc / delta) * delta * ab).ravel()
                    Fslot[bl["ofs"]:bl["ofs"] + bl["n"]] = (sum(I._cobertura(a, b, u, u[1] - u[0])[0] for a, b in ap)
                                                            * delta * ab).ravel()
                if not ap:                                         # setor sem fluência: fechado no centro
                    cc = 0.5 * (lo + hi)
                    ap = [(np.full(colim.n_pares, cc - colim.gap_minimo_mm / 2),
                           np.full(colim.n_pares, cc + colim.gap_minimo_mm / 2))] * (s1 - s0)
                if segurar:
                    # cada abertura fica parada em dois pontos seguidos (o intervalo entre eles entrega exatamente a
                    # abertura); no intervalo seguinte as lâminas andam para a próxima com a UM mínima
                    for t in range(nint):
                        a, b = ap[min(t // 2, len(ap) - 1)]
                        A[s0 + t], B[s0 + t] = a, b
                        hold = t % 2 == 0 and t // 2 < len(ap)
                        w[arco["ofs_w"][s0 + t]] = delta * mu0 if hold else 0.0
                else:
                    for t in range(nint):
                        A[s0 + t], B[s0 + t] = ap[min(t, len(ap) - 1)]
                        w[arco["ofs_w"][s0 + t]] = delta * mu0
                    if len(ap) > nint:                             # dinâmico: estado final (fechado no fim da faixa)
                        fim_setor = ap[nint]
                parado = 0.5 * (ap[-1][0] + ap[-1][1])
            if dinamico and not segurar and fim_setor is not None:
                A[N], B[N] = fim_setor
            else:
                A[N], B[N] = A[N - 1], B[N - 1]
            Acp.append(A)
            Bcp.append(B)
        return Acp, Bcp, w

    if metodo == "colunas":
        # ---- 2. arcos por geração de colunas (cada abertura no seu gantry, com o custo completo)
        # aberturas iniciais por setor com coeficientes típicos; a dose do motor de parte dos intervalos calibra o
        # modelo (penumbra, espalhamento, fração aberta, transmissão, fora do campo) e as aberturas são refeitas
        modelo_cp.nucleos = [(None, 0.65), (15.0, 0.27), (60.0, 0.08)]
        modelo_cp.transm = max(modelo_cp.transm, 0.02)
        modelo_cp.c_fora = 0.6
        agr = "setor" if progressivo else ("continuo" if continua else "segurar")
        etapas["entrega"] = {"modo": agr, "partida": partida, "percurso_por_intervalo_mm": round(perc_cp[0], 1),
                             "tempo_alvo_s": [round(float(t_.sum()), 1) for t_ in t_alvo]}
        passo_cg = 3 if progressivo else 6
        if base_pc:
            aviso("Reotimizando a partir dos arcos do plano…")
            Acp, Bcp, w = [], [], np.zeros(sum(len(a_["dtheta"]) for a_ in arcos))
            for k_, arco in enumerate(arcos):
                pcs, mu_ = base_pc[arco["campo"].nome]
                if len(pcs) != len(arco["angs"]):
                    raise ValueError(f"Reotimizar: {arco['campo'].nome} tem {len(pcs)} pontos de controle e as opções "
                                     f"atuais pedem {len(arco['angs'])} (mesmo espaçamento do plano, ou use Otimizar)")
                Acp.append(np.array([p_["mlc_a"] for p_ in pcs], float))
                Bcp.append(np.array([p_["mlc_b"] for p_ in pcs], float))
                w[np.asarray(arco["ofs_w"])] = np.diff([float(p_["mw"]) for p_ in pcs]) * mu_
            f_cg, chaves0 = float("nan"), [list(range(A_.shape[0])) for A_ in Acp]
            janela = True                               # não refaz a geração de colunas
        elif janela:
            # partida por janela deslizante: a fluência de cada setor é varrida pelas lâminas dentro do setor, na
            # velocidade que cabe no tempo do arco (janela mais estreita e mais UM quando o setor é largo)
            # arcos com o mesmo colimador passam pelos mesmos gantries: cada um varre uma parte da largura do campo
            # (a fluência dos setores de mesmo gantry é somada e repartida) — metade do percurso das lâminas em cada
            dividir = {}
            if dividida:
                ref_ = [(cs_, 0) for _, _, cs_ in arcos[0]["setores"]]
                grupos_ = [[t_] for t_ in ref_]
                for k_ in range(1, len(arcos)):
                    for _, _, cs_ in arcos[k_]["setores"]:
                        dif = [abs((cs_.gantry - g_[0][0].gantry + 180.0) % 360.0 - 180.0) for g_ in grupos_]
                        if min(dif) < 1.5:
                            grupos_[int(np.argmin(dif))].append((cs_, k_))
                for g_ in grupos_:
                    if len(g_) != len(arcos) or len({mapas[c_.nome][2].shape for c_, _ in g_}) != 1:
                        continue
                    Ft, abt = 0.0, None
                    for c_, _ in g_:
                        bl_ = blocos[c_.nome]
                        ab_ = mapas[c_.nome][2]
                        Ft = Ft + np.where(ab_, F[bl_["ofs"]:bl_["ofs"] + bl_["n"]].reshape(bl_["shape"]), 0.0)
                        abt = ab_.copy() if abt is None else (abt | ab_)
                    cols_ = np.nonzero(abt.any(axis=0))[0]
                    cortes = np.linspace(cols_[0], cols_[-1] + 1, len(g_) + 1).round().astype(int)
                    for (c_, k_) in g_:
                        m_ = np.zeros(abt.shape[1], bool)
                        m_[cortes[k_]:cortes[k_ + 1]] = True
                        parte = abt & m_[None, :]
                        dividir[c_.nome] = (np.where(parte, Ft, 0.0), parte)
                etapas["janela_dividida"] = len(dividir)

            def folga_de(k_, cs_, nint_):
                # fração do setor gasta atravessando o campo: o equilíbrio entre o tempo das lâminas e o da UM
                if cs_.nome in dividir:
                    Fc_, ab_ = dividir[cs_.nome]
                else:
                    bl_ = blocos[cs_.nome]
                    ab_ = mapas[cs_.nome][2]
                    Fc_ = F[bl_["ofs"]:bl_["ofs"] + bl_["n"]].reshape(bl_["shape"])
                t_lam = float(ab_.any(axis=0).sum()) * res_u_mm / lim.lamina_vel_max_mm_s
                t_um = float(variacao(np.where(ab_, Fc_, 0.0))[0].max()) * mu0 * 60.0 / lim.taxa_dose_max_um_min
                return float(np.clip(t_lam / max(t_lam + t_um, 1e-6), 0.2, 0.9))
            aviso("Sequenciando os arcos em janela deslizante…")
            Acp, Bcp, w = sequenciar_janela(folga_de, dividir)
            f_cg, chaves0 = float("nan"), [list(range(A_.shape[0])) for A_ in Acp]
        elif continua and partida == "conformado":
            aviso("Conformando as lâminas ao alvo em cada ponto de controle…")
            Acp, Bcp, w = [], [], np.zeros(sum(len(a_["dtheta"]) for a_ in arcos))
            for k_, arco in enumerate(arcos):
                n1 = len(arco["angs"])
                A_, B_ = np.zeros((n1, colim.n_pares)), np.zeros((n1, colim.n_pares))
                lo_, hi_ = limites_x[k_]
                for s0, s1, cs in arco["setores"]:
                    u_, _v, ab_ = mapas[cs.nome]
                    a_c, b_c, _ab, _p = _melhor_abertura(-np.where(ab_, 1.0, 0.0), ab_, u_, colim, lo_, hi_, None, None,
                                                         largura_min=largura_min_mm)
                    A_[s0:s1 + 1], B_[s0:s1 + 1] = a_c, b_c
                Acp.append(A_)
                Bcp.append(B_)
                w[np.asarray(arco["ofs_w"])] = 1.0 * np.asarray(arco["dtheta"], float)
            f_cg, chaves0 = float("nan"), [list(range(A_.shape[0])) for A_ in Acp]
            janela = True                               # como a janela: não refaz a geração de colunas
        else:
            Acp, Bcp, w, f_cg, chaves0 = gerar_por_colunas(arcos, modelo_cp, custo, colim, lim, limites_x, aviso=aviso,
                                                           agrupar=agr,
                                                           por_passo=(20 if continua else 10) if not progressivo else 3,
                                                           iter_mestre=12, percurso_cp_mm=perc_cp,
                                                           largura_min=largura_min_mm)
        etapas["colunas_modelo_1"] = round(f_cg, 5)
        quais, cs_l = [], []
        for n_it, item in enumerate(modelo_cp.itens):
            k, j, o = item[0], item[1], item[2]
            if n_it % 3:
                continue
            c, angs = arcos[k]["campo"], arcos[k]["angs"]
            d_ang = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
            jx, jy = jaws[k]
            cs_l.append(Campo(f"{c.nome}#{j:03d}", float((angs[j] + d_ang / 2) % 360.0), c.colimador, c.mesa,
                              c.isocentro_mm, jaw_x=jx, jaw_y=jy,
                              mlc_a=(0.5 * (Acp[k][j] + Acp[k][j + 1])).tolist(),
                              mlc_b=(0.5 * (Bcp[k][j] + Bcp[k][j + 1])).tolist()))
            quais.append(n_it)
        am_c = amostrar(cs_l, "Calibrando o modelo rápido com o motor", rapido=True)
        etapas["calibracao"] = modelo_cp.calibrar({n_it: fx * am_c[cs.nome] for n_it, cs in zip(quais, cs_l)},
                                                  Acp, Bcp)
        aviso(f"Modelo calibrado: {etapas['calibracao']}")
        if not janela:
            Acp, Bcp, w, f_cg, chaves0 = gerar_por_colunas(arcos, modelo_cp, custo, colim, lim, limites_x,
                                                           aviso=aviso, agrupar=agr,
                                                           por_passo=2 * passo_cg if continua else passo_cg,
                                                           percurso_cp_mm=perc_cp, largura_min=largura_min_mm)
        etapas["colunas_modelo"] = round(f_cg, 5)
        etapas["colunas_modelo_pontos"] = round(float(custo(modelo_cp.avaliar(Acp, Bcp, w))[0]), 5)
    else:
        # ---- 2. sequenciamento em arco
        aviso("Sequenciando os arcos…")
        Acp, Bcp, w = sequenciar_janela()
    w = np.clip(w, np.concatenate([lim.um_por_grau_min * a["dtheta"] for a in arcos]),
                np.concatenate([lim.um_por_grau_max * a["dtheta"] for a in arcos]))
    # faixa de cada par em cada ponto de controle (abertura do setor do ponto); fora dela o modelo rápido não enxerga
    # a dose, então a otimização direta não pode abrir ali; pares fechados no setor ficam parados
    faixas = []
    for k, arco in enumerate(arcos):
        N = len(arco["setor_int"])
        fx_ = np.full((N + 1, colim.n_pares, 2), np.nan)
        for s0, s1, cs in arco["setores"]:
            u, v, ab = mapas[cs.nome]
            res = u[1] - u[0]
            env = np.full((colim.n_pares, 2), np.nan)
            for i in np.nonzero(ab.any(axis=1))[0]:
                cc = np.nonzero(ab[i])[0]
                env[i] = (u[cc[0]] - res / 2, u[cc[-1]] + res / 2)
            fx_[s0:s1 + (1 if s1 == N else 0)] = env
        faixas.append(fx_)
    linhas_arco = []
    for arco in arcos:
        rows = np.zeros(colim.n_pares, bool)
        for _, _, cs in arco["setores"]:
            rows |= mapas[cs.nome][2].any(axis=1)
        linhas_arco.append(np.nonzero(rows)[0])

    if metodo == "colunas" and progressivo:
        # ---- 2b. resolução progressiva: as lâminas dos pontos-chave (e as UM) são otimizadas no modelo; a cada nível
        # entram pontos-chave no meio dos anteriores (já com a abertura interpolada, a dose não muda ao subdividir)
        bw = np.concatenate([lim.um_por_grau_min * a_["dtheta"] for a_ in arcos])
        w = np.maximum(w, bw)
        etapas["progressivo"] = [round(float(custo(modelo_cp.avaliar(Acp, Bcp, w))[0]), 5)]
        passo_ch = max(int(round(np.mean([np.mean(np.diff(ch)) for ch in chaves0]))), 1)
        niveis = [chaves0]
        while passo_ch > 1:
            passo_ch = max(passo_ch // 2, 1)
            niveis.append([sorted(set(range(0, A_.shape[0], passo_ch)) | {A_.shape[0] - 1} | set(ch0))
                           if passo_ch > 1 else list(range(A_.shape[0])) for A_, ch0 in zip(Acp, chaves0)])
        for nv_, ch_ in enumerate(niveis):
            aviso(f"Otimizando os arcos no modelo: nível {nv_ + 1}/{len(niveis)} "
                  f"({sum(len(c_) for c_ in ch_)} pontos-chave)…")
            Acp, Bcp, w = otimizar_pontos(arcos, Acp, Bcp, w, modelo_cp, custo, colim, lim, linhas_arco, limites_x,
                                          faixas, maxiter=iter_nivel, passo_mm=60.0, chaves=ch_)
            etapas["progressivo"].append(round(float(custo(modelo_cp.avaliar(Acp, Bcp, w))[0]), 5))
        for k in range(len(arcos)):
            lo, hi = limites_x[k]
            for j in range(Acp[k].shape[0]):
                a_, b_ = Acp[k][j].copy(), Bcp[k][j].copy()
                reparar(a_, b_, colim, lo, hi, (b_ - a_) > colim.gap_minimo_mm + 0.5)
                Acp[k][j], Bcp[k][j] = a_, b_
        etapas["progressivo_reparado"] = round(float(custo(modelo_cp.avaliar(Acp, Bcp, w))[0]), 5)
    # diagnóstico: perda do sequenciamento no modelo de fluência do setor (sem o espalhamento angular do setor)
    Fq = np.zeros(mod.n)
    for k, arco in enumerate(arcos):
        for j, (o, s_nome) in enumerate(zip(arco["ofs_w"], arco["setor_int"])):
            u, v, ab = mapas[s_nome]
            bl = blocos[s_nome]
            m, _, _ = I._cobertura(0.5 * (Acp[k][j] + Acp[k][j + 1]), 0.5 * (Bcp[k][j] + Bcp[k][j + 1]), u,
                                   u[1] - u[0])
            Fq[bl["ofs"]:bl["ofs"] + bl["n"]] += (w[o] / mu0 * m * ab).ravel()
    etapas["sequenciada_modelo_setor"] = round(float(custo(mod.dose(Fq))[0]), 5)
    if _so_sequenciar:
        etapas["quantizada"] = round(float(custo(mod.dose(Fquant))[0]), 5)
        etapas["aberturas_sem_media"] = round(float(custo(mod.dose(Fslot))[0]), 5)
        etapas["_setores"] = _dump
        return ResultadoVMAT({}, 0.0, [], avisos, round(time.time() - t0, 1), {}, etapas)

    # ---- 3. otimização direta dos pontos de controle
    # A cada iteração o motor calcula a dose TOTAL de cada arco numa chamada só (intervalos agrupados em setores de 10°,
    # cones reduzidos, grade grossa); o modelo rápido por intervalo dá os gradientes e é recalibrado (correção aditiva)
    # pela dose do motor. Folhas e UM de todos os pontos são otimizadas juntas.
    segue = bool(jaw_y_segue) and metodo == "colunas" and not progressivo and not continua
    passo_jaw = lim.jaw_vel_max_mm_s * lim.percurso_movimento_mm / lim.lamina_vel_max_mm_s   # o jaw nunca é o mais lento

    segue_x = bool(jaw_x_segue) and continua

    def jawsx_cp(Ak, Bk, k):
        """Jaws X por ponto de controle acompanhando a janela (entrega contínua, máquina com jaw X) ou None."""
        if not segue_x or not jaws[k][0]:
            return None
        return jaws_x_do_arco(Ak[k], Bk[k], colim, jaws[k][0], jaws[k][1], arcos[k]["dtheta"], lim)

    def jaws_cp(Ak, Bk, k):
        """Jaws Y por ponto de controle (acompanhando a abertura) ou None (jaws fixos do arco)."""
        return jaws_y_do_arco(Ak[k], Bk[k], colim, jaws[k][1], passo_jaw) if segue else None

    def arcos_temporarios(Ak, Bk, wv):
        out = []
        for k, arco in enumerate(arcos):
            c = copy.copy(arco["campo"])
            c.pontos_controle = _pontos_controle(arco, Ak[k], Bk[k], wv[arco["ofs_w"]], jaws[k], jaws_cp(Ak, Bk, k),
                                                 jawsx_cp(Ak, Bk, k))
            c.mu = float(wv[arco["ofs_w"]].sum())
            out.append(c)
        return out

    cache_fino = {}                                          # nome → (pontos de controle, dose/UM na grade do plano)

    def dose_total(Ak, Bk, wv, g_, rapido, rotulo):
        aviso(rotulo)
        D = np.zeros(len(idx))
        for c in arcos_temporarios(Ak, Bk, wv):
            d = calculo.dose_por_um(g_, [c], colim, modelo, kernels, posicao, permitir_demonstracao,
                                    rapido=rapido)[c.nome]
            if g_ is gr_fina and not rapido:
                cache_fino.setdefault(c.nome, []).append((c.pontos_controle, d))
            D += fx * c.mu * (I._amostrar_grossa(d, g_, pts) if g_ is not gr_fina else d.ravel()[idx])
        return D

    D = dose_total(Acp, Bcp, w, gg, True, "Calculando os arcos sequenciados com o motor completo")
    etapas["sequenciada_motor"] = round(float(custo(D)[0]), 5)
    # espalhamento do modelo: ajusta (fração, alcance) à dose do motor — aberturas pequenas espalham menos
    melhor = None
    for fr_esp in (0.0, 0.2, 0.4, 0.6, 0.8) if metodo != "colunas" else ():
        for alc_mm in (15.0, 30.0, 60.0):
            modelo_cp.espalhamento(fr_esp, alc_mm)
            Dm = modelo_cp.avaliar(Acp, Bcp, w)
            esc = float(Dm @ D) / max(float(Dm @ Dm), 1e-30)
            err = float(np.mean((esc * Dm - D) ** 2))
            if melhor is None or err < melhor[0]:
                melhor = (err, fr_esp, alc_mm)
    if melhor is not None:
        modelo_cp.espalhamento(melhor[1], melhor[2])
    else:
        melhor = (0.0, None, None)
    Dm = modelo_cp.avaliar(Acp, Bcp, w)
    etapas["modelo_erro_rel_pct"] = round(100 * float(np.sqrt(np.mean((Dm - D) ** 2)) /
                                                     max(float(np.sqrt(np.mean(D ** 2))), 1e-9)), 1)
    etapas["espalhamento"] = [melhor[1], melhor[2]]
    modelo_cp.corr = D - Dm
    bnds_w = [(lim.um_por_grau_min * dg, lim.um_por_grau_max * dg) for a in arcos for dg in a["dtheta"]]
    piso_w = np.array([b_[0] for b_ in bnds_w])
    teto_w = np.array([lim.um_por_grau_max * dg for a_ in arcos for dg in a_["dtheta"]])

    def repartir(crescer=True):
        """Tempo de cada intervalo → percurso das lâminas e teto de UM nele. A soma dos tempos é o tempo pedido
        para o arco: a UM só cresce num intervalo tirando tempo dos outros."""
        nonlocal bnds_w
        perc, teto = {}, np.zeros(len(w))
        teto_atual = np.array([b_[1] for b_ in bnds_w])
        for k_, a_ in enumerate(arcos):
            ofs = np.asarray(a_["ofs_w"])
            no_teto = w[ofs] >= 0.97 * teto_atual[ofs]
            extra = np.where(no_teto, 0.25 * w[ofs] * 60.0 / lim.taxa_dose_max_um_min, 0.0) if crescer else None
            t_ = repartir_tempo(Acp[k_], Bcp[k_], w[ofs], a_["dtheta"], lim, float(t_alvo[k_].sum()),
                                1.5 * float(np.mean(piso_w[ofs])), extra)
            perc[k_] = lim.lamina_vel_max_mm_s * t_
            teto[ofs] = t_ * lim.taxa_dose_max_um_min / 60.0
        teto = np.maximum(np.minimum(teto, teto_w), np.maximum(piso_w, w))
        bnds_w = [(float(lo_), float(hi_)) for lo_, hi_ in zip(piso_w, teto)]
        return perc
    if continua:
        # a UM de cada intervalo cabe no tempo dele com a taxa de dose máxima (senão o gantry teria de esperar)
        w = np.maximum(w, piso_w)
        repartir(False)
        w = np.clip(w, [b_[0] for b_ in bnds_w], [b_[1] for b_ in bnds_w])

    def otimizar_um(Acp, Bcp, w0):
        """Só as UM (lâminas paradas), no modelo calibrado: a dose é linear nas UM, então o modelo acerta bem."""
        def obj_w(x):
            f, _, _, gw, _ = modelo_cp.avaliar(Acp, Bcp, x, custo)
            return f, gw
        return I._minimizar_al(obj_w, np.clip(w0, [b[0] for b in bnds_w], [b[1] for b in bnds_w]), bnds_w, custo,
                               lambda x: modelo_cp.avaliar(Acp, Bcp, x), 4, 300)

    def doses_intervalos(Ak, Bk, rotulo):
        """Dose/UM exata de cada intervalo (motor, grade grossa, cones reduzidos): a dose é linear nas UM, então a
        otimização das UM com esta matriz é exata."""
        cs_l = []
        for k, arco in enumerate(arcos):
            c, angs = arco["campo"], arco["angs"]
            jx, jy = jaws[k]
            JY = jaws_cp(Ak, Bk, k)
            JX = jawsx_cp(Ak, Bk, k)
            for j in range(len(angs) - 1):
                d = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
                cs_l.append(_campo_intervalo(c, f"{c.nome}#{j:03d}", angs[j], angs[j] + d, Ak[k][j], Bk[k][j],
                                             Ak[k][j + 1], Bk[k][j + 1], jx if JX is None else JX[j],
                                             jy if JY is None else JY[j], jy if JY is None else JY[j + 1],
                                             None if JX is None else JX[j + 1]))
        am = amostrar(cs_l, rotulo, rapido=True)
        return np.column_stack([fx * am[cs.nome] for cs in cs_l]).astype(np.float64)

    def otimizar_um_exata(M, w0, maxiter=500):
        def obj_w(x):
            f, gD = custo(M @ x)
            return f, M.T @ gD
        return I._minimizar_al(obj_w, np.clip(w0, [b[0] for b in bnds_w], [b[1] for b in bnds_w]), bnds_w, custo,
                               lambda x: M @ x, 4, maxiter)

    M = None
    if um_exata:
        M = doses_intervalos(Acp, Bcp, "Calculando os intervalos dos arcos com o motor completo")
        if _diag is not None:
            _diag.update(M=M, modelo_cp=modelo_cp, Acp0=[x.copy() for x in Acp], Bcp0=[x.copy() for x in Bcp],
                         w0=w.copy(), pts=pts)
            if _diag.get("parar") == "um":
                return ResultadoVMAT({}, 0.0, [], avisos, round(time.time() - t0, 1), {}, etapas)
        aviso("Otimizando as UM dos pontos de controle…")
        w = otimizar_um_exata(M, w)
        D = M @ w
        modelo_cp.corr[:] = 0.0
        modelo_cp.corr = D - modelo_cp.avaliar(Acp, Bcp, w)
    else:
        for r in range(2):
            aviso("Otimizando as UM dos pontos de controle…")
            w = otimizar_um(Acp, Bcp, w)
            D = dose_total(Acp, Bcp, w, gg, True, "Recalculando os arcos com as UM novas…")
            modelo_cp.corr[:] = 0.0
            modelo_cp.corr = D - modelo_cp.avaliar(Acp, Bcp, w)
    etapas["depois_das_um"] = round(float(custo(D)[0]), 5)
    hist = [float(custo(D)[0])]
    if metodo == "colunas" and not progressivo and um_exata and iteracoes > 0:
        # ---- 3. refino das aberturas com a dose exata do motor (o modelo propõe, o motor decide)
        def motor_abertura(k, j, a, b):
            c, angs = arcos[k]["campo"], arcos[k]["angs"]
            d_ang = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
            jx, jy = jaws[k]
            if segue:
                jy = jaw_y_da_abertura(a, b, colim, jy) or jy
            cs = Campo(f"{c.nome}#{j:03d}", float((angs[j] + d_ang / 2) % 360.0), c.colimador, c.mesa, c.isocentro_mm,
                       jaw_x=jx, jaw_y=list(jy), mlc_a=np.asarray(a, float).tolist(),
                       mlc_b=np.asarray(b, float).tolist())
            d_ = calculo.dose_por_um(gg, [cs], colim, modelo, kernels, posicao, permitir_demonstracao,
                                     rapido=True)[cs.nome]
            return fx * I._amostrar_grossa(d_, gg, pts)
        if _diag is not None:
            _diag["D_um"] = D.copy()
            _diag.setdefault("D_it", [])

        def equilibrar(M_, w_):
            """Acerta o fator da redução automática para o arco real: só com as UM (matriz exata), sobe o fator
            enquanto o alvo ficar dentro da heterogeneidade pedida (D2/D98 ≤ razao_alvo) e desce se passou."""
            if not auto or fator_reducao is not None:
                return w_
            melhor_w, melhor_f = None, None
            for _ in range(7):
                w_ = otimizar_um_exata(M_, w_, 150)
                r_, _ = _homog((M_ @ w_)[i_alvo0])
                if r_ <= razao_alvo:
                    if melhor_f is None or custo.fator_reducao > melhor_f:
                        melhor_w, melhor_f = w_.copy(), custo.fator_reducao
                    if r_ >= razao_alvo - 0.006:
                        break
                    custo.fator_reducao *= 2.0
                else:
                    if melhor_f is not None:                # já tinha um bom abaixo: fica com ele
                        break
                    if custo.fator_reducao <= FATOR_MIN * 1.001:
                        break                               # piso: a redução nunca some de todo (os órgãos contam)
                    custo.fator_reducao = max(custo.fator_reducao / 1.6, FATOR_MIN)
            if melhor_f is not None:
                custo.fator_reducao = melhor_f
                return melhor_w
            return w_
        w = equilibrar(M, w)
        D = M @ w
        hist = [float(custo(D)[0])]
        etapas["fator_no_arco"] = [round(custo.fator_reducao, 4)]
        def motor_movimento(k, j, a0, b0, a1, b1):
            c, angs = arcos[k]["campo"], arcos[k]["angs"]
            d_ang = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
            jx, jy = jaws[k]
            jx1 = None
            if segue_x and jx:
                # jaws X do arco com as aberturas candidatas no lugar (os dos outros intervalos são refeitos no fim
                # de cada varredura)
                A_, B_ = Acp[k].copy(), Bcp[k].copy()
                A_[j], B_[j], A_[j + 1], B_[j + 1] = a0, b0, a1, b1
                JX_ = jaws_x_do_arco(A_, B_, colim, jx, jy, arcos[k]["dtheta"], lim)
                jx, jx1 = JX_[j], JX_[j + 1]
            cs = _campo_intervalo(c, f"{c.nome}#{j:03d}", angs[j], angs[j] + d_ang, a0, b0, a1, b1, jx, jy, None, jx1)
            d_ = calculo.dose_por_um(gg, [cs], colim, modelo, kernels, posicao, permitir_demonstracao,
                                     rapido=True)[cs.nome]
            return fx * I._amostrar_grossa(d_, gg, pts)

        def alisar():
            """Passagens em linha reta; a dose dos intervalos mudados vem do motor de novo."""
            n_m = 0
            for k_, a_ in enumerate(arcos):
                ofs = np.asarray(a_["ofs_w"])
                lo_, hi_ = limites_x[k_]
                qs = alisar_passagem(Acp[k_], Bcp[k_], w[ofs], 1.5 * float(np.mean(piso_w[ofs])), colim, lo_, hi_)
                for j in sorted({j for q in qs for j in (q - 1, q) if 0 <= j < len(ofs)}):
                    M[:, ofs[j]] = motor_movimento(k_, j, Acp[k_][j], Bcp[k_][j], Acp[k_][j + 1], Bcp[k_][j + 1])
                    n_m += 1
            return n_m
        for v_ in range(iteracoes):
            if continua:
                if v_ > 0:
                    aviso("Alisando as passagens das lâminas…")
                    etapas.setdefault("passagens_alisadas", []).append(alisar())
                perc_v = repartir()
                Acp, Bcp, w, M, f_ref, n_tr = refinar_continuo(arcos, modelo_cp, custo, colim, limites_x, Acp, Bcp, w,
                                                               M, motor_movimento, bnds_w, perc_v, 1, aviso,
                                                               largura_min=largura_min_mm)
                if n_tr <= 0.03 * sum(A_.shape[0] for A_ in Acp):
                    n_tr = 0                            # poucas trocas: convergiu
                if segue_x and n_tr and any(j_[0] for j_ in jaws):
                    # os jaws X dos intervalos vizinhos das trocas também mudaram: matriz exata de novo
                    M = doses_intervalos(Acp, Bcp, "Recalculando os intervalos com os jaws do arco")
                    w = otimizar_um_exata(M, w, 100)
                if v_ == iteracoes - 1 or n_tr == 0:
                    aviso("Alisando as passagens das lâminas…")
                    etapas.setdefault("passagens_alisadas", []).append(alisar())
                    repartir(False)                     # tetos de UM finais: o arco cabe no tempo pedido
            else:
                Acp, Bcp, w, M, f_ref, n_tr = refinar_por_colunas(arcos, modelo_cp, custo, colim, lim, limites_x, Acp,
                                                                  Bcp, w, M, motor_abertura, 1, aviso)
            f_antes = custo.fator_reducao
            w = equilibrar(M, w)
            D = M @ w
            if custo.fator_reducao != f_antes:              # o custo mudou de escala: o histórico recomeça
                hist = [float(custo(D)[0])]
            else:
                hist.append(float(custo(D)[0]))
            etapas["fator_no_arco"].append(round(custo.fator_reducao, 4))
            etapas.setdefault("refino", []).append({"trocas": n_tr, "custo": round(hist[-1], 5),
                                                    "D2/D98": round(_homog(D[i_alvo0])[0], 4)})
            if _diag is not None:
                _diag["D_it"].append(D.copy())
            if n_tr == 0:
                break
        if segue:
            # os jaws de cada troca foram os da própria abertura; no arco eles andam devagar (abrem um pouco mais):
            # a matriz exata final com os jaws do arco e as UM de novo
            M = doses_intervalos(Acp, Bcp, "Recalculando os intervalos com os jaws do arco")
            w = otimizar_um_exata(M, w, 200)
            D = M @ w
            hist.append(float(custo(D)[0]))
            etapas["com_jaws_do_arco"] = round(hist[-1], 5)
        # ---- 3b. polimento das bordas: as lâminas das aberturas paradas andam poucos mm no modelo corrigido pela
        # dose do motor; só fica se o custo com a dose exata do motor cair
        f_at = float(custo(D)[0])
        perc_int = []
        for arco in arcos:
            n_ = len(arco["dtheta"])
            pi_ = np.full(n_, lim.percurso_movimento_mm)
            pi_[0::2] = 0.5                                     # parada: os dois pontos são a mesma abertura
            perc_int.append(pi_)
        passo_pol, feitos_pol = 3.0, []
        for _t in range(0 if continua else polimentos):
            modelo_cp.corr[:] = 0.0
            modelo_cp.corr = D - modelo_cp.avaliar(Acp, Bcp, w)
            aviso(f"Polindo as bordas das aberturas (±{passo_pol:g} mm)…")
            Ak, Bk, w2 = otimizar_pontos(arcos, Acp, Bcp, w, modelo_cp, custo, colim, lim, linhas_arco, limites_x,
                                         faixas, maxiter=60, passo_mm=passo_pol, amarrar=True, percurso_int=perc_int)
            for k in range(len(arcos)):
                lo, hi = limites_x[k]
                for j in range(0, Ak[k].shape[0] - 1, 2):
                    a_, b_ = Ak[k][j].copy(), Bk[k][j].copy()
                    reparar(a_, b_, colim, lo, hi, (b_ - a_) > colim.gap_minimo_mm + 0.5)
                    Ak[k][j], Bk[k][j] = a_, b_
                    Ak[k][j + 1], Bk[k][j + 1] = a_, b_
                if Ak[k].shape[0] % 2 == 1:
                    Ak[k][-1], Bk[k][-1] = Ak[k][-2], Bk[k][-2]
            M2 = doses_intervalos(Ak, Bk, "Conferindo o polimento com o motor")
            w2 = otimizar_um_exata(M2, np.clip(w2, [b_[0] for b_ in bnds_w], [b_[1] for b_ in bnds_w]), 150)
            f2 = float(custo(M2 @ w2)[0])
            feitos_pol.append({"passo_mm": passo_pol, "custo": round(f2, 5), "aceito": bool(f2 < f_at)})
            if f2 < f_at:
                Acp, Bcp, w, M, D, f_at = Ak, Bk, w2, M2, M2 @ w2, f2
                hist.append(f2)
                if _diag is not None:
                    _diag["D_it"].append(D.copy())
            else:
                passo_pol /= 2.0
                if passo_pol < 1.0:
                    break
        modelo_cp.corr[:] = 0.0
        etapas["polimento"] = feitos_pol
        iteracoes = 0
    if _diag is not None:
        _diag.setdefault("D_um", D.copy())
        _diag.setdefault("D_it", [])
    passo_mm = 10.0

    def iterar(Acp, Bcp, w, D, passo_mm, g_, rapido, rotulo):
        modelo_cp.corr[:] = 0.0
        modelo_cp.corr = D - modelo_cp.avaliar(Acp, Bcp, w)
        aviso(f"Otimizando as lâminas e as UM dos pontos de controle ({rotulo})…")
        Ak, Bk, w2 = otimizar_pontos(arcos, Acp, Bcp, w, modelo_cp, custo, colim, lim, linhas_arco, limites_x, faixas,
                                     passo_mm=passo_mm)
        for k in range(len(arcos)):
            lo, hi = limites_x[k]
            for j in range(Ak[k].shape[0]):
                a, b = Ak[k][j].copy(), Bk[k][j].copy()
                reparar(a, b, colim, lo, hi, (b - a) > colim.gap_minimo_mm + 0.5)
                Ak[k][j], Bk[k][j] = a, b
        if um_exata and g_ is gg:                          # dose exata por intervalo → UM exatas
            M2 = doses_intervalos(Ak, Bk, f"Recalculando os intervalos ({rotulo})")
            w2 = otimizar_um_exata(M2, w2)
            return Ak, Bk, w2, M2 @ w2
        D2 = dose_total(Ak, Bk, w2, g_, rapido, f"Recalculando os arcos ({rotulo})…")
        return Ak, Bk, w2, D2

    for it in range(iteracoes):
        Ak, Bk, w2, D2 = iterar(Acp, Bcp, w, D, passo_mm, gg, True, f"iteração {it + 1}")
        f2 = float(custo(D2)[0])
        aviso(f"Custo {f2:.4f} (iteração {it + 1})")
        if _diag is not None:
            _diag["D_it"].append(D2.copy())
        if f2 < hist[-1]:
            Acp, Bcp, w, D = Ak, Bk, w2, D2
            hist.append(f2)
            passo_mm = min(passo_mm * 1.5, 15.0)
        else:                                                  # passo grande demais para o modelo: encolhe
            passo_mm /= 2.0
            if passo_mm < 2.0:
                break
    # polimento na grade do plano com os cones completos: o que a grade grossa não enxerga (gradientes na borda do
    # alvo); só fica se melhorar
    if polimento_fino and iteracoes > 0:
        Df = dose_total(Acp, Bcp, w, gr_fina, False, "Calculando os arcos na grade do plano…")
        f_f = float(custo(Df)[0])
        etapas["fino_antes_polimento"] = round(f_f, 5)
        Ak, Bk, w2, D2 = iterar(Acp, Bcp, w, Df, 4.0, gr_fina, False, "polimento na grade do plano")
        f2 = float(custo(D2)[0])
        etapas["fino_depois_polimento"] = round(f2, 5)
        if f2 < f_f:
            Acp, Bcp, w = Ak, Bk, w2

    # entregável: nenhum intervalo com menos UM do que a máquina consegue dar no tempo em que as lâminas andam
    perc_max, subiu = 0.0, 0
    for k, arco in enumerate(arcos):
        ofs = np.asarray(arco["ofs_w"])
        piso = 1.15 * piso_de_um(Acp[k], Bcp[k], arco["dtheta"], lim, jaws_cp(Acp, Bcp, k))   # folga p/ normalizar
        subiu += int((w[ofs] < piso - 1e-9).sum())
        w[ofs] = np.maximum(w[ofs], piso)
        perc_max = max(perc_max, float(np.maximum(np.abs(np.diff(Acp[k], axis=0)),
                                                  np.abs(np.diff(Bcp[k], axis=0))).max()))
    etapas["percurso_max_mm"] = round(perc_max, 1)
    etapas["intervalos_com_um_no_piso"] = subiu
    if um_na_grade and continua and gg is not grade:
        # UM finais com a dose na grade do plano (cones completos): o refino trabalha na grade grossa, que não
        # enxerga os pontos quentes pequenos na borda do alvo; a dose é linear nas UM, então este acerto é exato
        cs_f = []
        for k, arco in enumerate(arcos):
            c, angs = arco["campo"], arco["angs"]
            jx, jy = jaws[k]
            JX = jawsx_cp(Acp, Bcp, k)
            for j in range(len(angs) - 1):
                d_ang = (angs[j + 1] - angs[j] + 180.0) % 360.0 - 180.0
                cs_f.append(_campo_intervalo(c, f"{c.nome}#{j:03d}", angs[j], angs[j] + d_ang, Acp[k][j], Bcp[k][j],
                                             Acp[k][j + 1], Bcp[k][j + 1], jx if JX is None else JX[j], jy, jy,
                                             None if JX is None else JX[j + 1]))
        Mf = np.empty((len(idx), len(cs_f)))
        for j, cs in enumerate(cs_f):
            if j % 15 == 0:
                aviso(f"Calculando os intervalos na grade do plano… {j}/{len(cs_f)}")
            Mf[:, j] = fx * calculo.dose_por_um(grade, [cs], colim, modelo, kernels, posicao,
                                                permitir_demonstracao)[cs.nome].ravel()[idx]
        etapas["fino_antes_das_um"] = round(float(custo(Mf @ w)[0]), 5)
        pisos = np.concatenate([1.15 * piso_de_um(Acp[k], Bcp[k], a_["dtheta"], lim, jaws_cp(Acp, Bcp, k))
                                for k, a_ in enumerate(arcos)])
        bnds_w = [(float(max(lo_, p_)), float(max(hi_, p_))) for (lo_, hi_), p_ in zip(bnds_w, pisos)]
        aviso("Acertando as UM com a dose na grade do plano…")
        w = otimizar_um_exata(Mf, w, 300)
        etapas["fino_depois_das_um"] = round(float(custo(Mf @ w)[0]), 5)
        etapas["fino_D2/D98"] = round(float(_homog((Mf @ w)[i_alvo0])[0]), 4)
        del Mf
    if _diag is not None:
        _diag.update(Acp=Acp, Bcp=Bcp, w=w, hist=hist, etapas=etapas)
        if _diag.get("parar") == "dao":
            return ResultadoVMAT({}, 0.0, hist, avisos, round(time.time() - t0, 1), {}, etapas)
    # ---- final: pontos de controle nos arcos e dose na grade do plano
    restr_viol = None
    resumo = {}
    for k, arco in enumerate(arcos):
        c, angs = arco["campo"], arco["angs"]
        jx, jy = jaws[k]
        wk = w[arco["ofs_w"]]
        tot = float(wk.sum())
        c.pontos_controle = _pontos_controle(arco, Acp[k], Bcp[k], wk, jaws[k], jaws_cp(Acp, Bcp, k),
                                             jawsx_cp(Acp, Bcp, k))
        c.jaw_x, c.jaw_y = (tuple(jx) if jx else None), tuple(jy)
        c.mlc_a = [round(float(x), 1) for x in Acp[k].min(axis=0)]
        c.mlc_b = [round(float(x), 1) for x in Bcp[k].max(axis=0)]
        c.peso = tot
        ruins = []
        for j, p in enumerate(c.pontos_controle):
            cs = Campo(f"{c.nome} PC{j}", p["gantry"], c.colimador, c.mesa, c.isocentro_mm, jaw_x=p["jaw_x"],
                       jaw_y=p["jaw_y"], mlc_a=p["mlc_a"], mlc_b=p["mlc_b"])
            ruins += verificar_mecanica(cs, colim)
        if ruins:
            raise ValueError(f"{c.nome}: pontos de controle com violação mecânica — {'; '.join(ruins[:3])}")
    aviso("Calculando os arcos na grade do plano…")
    for c in arcos_c:
        pronta = [d for pcs, d in cache_fino.get(c.nome, []) if _mesmos_pontos(pcs, c.pontos_controle)]
        doses_um[c.nome] = pronta[-1] if pronta else calculo.dose_por_um(grade, [c], colim, modelo, kernels, posicao,
                                                                         permitir_demonstracao)[c.nome]
    for n in [n for n in doses_um if n not in {c.nome for c in plano.campos}]:
        doses_um.pop(n)
    alvo_norm = alvos[0].mascara
    d_fx = calculo.normalizar(plano, doses_um, grade, alvo_norm)
    D = fx * d_fx.ravel()[idx]
    restr_viol = custo.violacoes(D)
    restr = {f"{o.nome} {o.tipo} {o.dose_gy:g}": round(float(v) * 100, 2) for o, v in zip(objetivos, restr_viol)
             if o.restrito}
    for n_, v in restr.items():
        if v > 1.0:
            avisos.append(f"Restrição não cumprida: {n_} (excesso {v:.1f}%) — o alvo já está no limite; afrouxe ou "
                          "mude os arcos")
    for k, arco in enumerate(arcos):
        c = arco["campo"]
        t = tempo_entrega(c, lim, linhas_arco[k])
        ent = verificar_entrega(c, colim, lim)
        resumo[c.nome] = {"pontos": len(c.pontos_controle), "um": float(c.mu), **t, "entregavel": ent["ok"],
                          "taxa_min_um_min": ent["taxa_min_um_min"], "um_por_grau": ent["um_por_grau"]}
        if not ent["ok"]:
            avisos.append(f"{c.nome}: NÃO ENTREGÁVEL como está — {'; '.join(ent['problemas'][:3])}"
                          + (f" (e mais {len(ent['problemas']) - 3})" if len(ent["problemas"]) > 3 else ""))
        t_min = comprimento_arco(c.gantry, c.arco_fim, c.sentido) / lim.gantry_vel_max_graus_s
        if t["tempo_s"] > (1.15 if continua else 2.2) * max(float(fator_tempo), 1.0) * t_min:
            avisos.append(f"{c.nome}: entrega estimada em {t['tempo_s']:.0f} s (o gantry desacelera esperando as "
                          f"lâminas ou a taxa de dose em {t['intervalos_limitados_lamina']} intervalos)")
    etapas["final_fino"] = round(float(custo(D)[0]), 5)
    return ResultadoVMAT(resumo, round(sum(float(c.mu) for c in arcos_c), 1), hist, avisos,
                         round(time.time() - t0, 1), restr, etapas)
