"""Revisão automática dos delineamentos, logo depois da segmentação. SRS-CON-055.

Regras fixas (não é outro modelo): para cada estrutura, confere fora do corpo, ilhas soltas, buracos, cortes
faltando no meio, mais de uma peça por corte, degraus de área entre cortes e sobreposição com outros órgãos; e
aplica o acabamento próprio do órgão (coração, traqueia, medula, mama). O que dá para corrigir sai numa máscara
NOVA — quem chama grava como `<nome>_IA`; a estrutura original não é alterada.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
from scipy import ndimage

VARIAS_PECAS = {"bowel_bag", "intestino_delgado", "colon", "constritores", "cavidade_oral"}   # várias peças é normal
OCOS = {"parede_retal"}
SUFIXO = "_IA"


def _interpolar(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    """Forma intermediária entre dois cortes (média das distâncias com sinal)."""
    def ds(m):
        return ndimage.distance_transform_edt(~m) - ndimage.distance_transform_edt(m)
    return ((1 - t) * ds(a) + t * ds(b)) < 0


def revisar(orgao: str, m: np.ndarray, corpo: np.ndarray | None, passo_mm: tuple,
            especifico: Callable[[np.ndarray], np.ndarray] | None = None, motivo_especifico: str = "",
            outros: dict | None = None) -> tuple[list[str], list[str], np.ndarray | None]:
    """Devolve (corrigidos, atencao, máscara corrigida ou None). `corrigidos` = o que a máscara nova resolve;
    `atencao` = o que precisa do olho de quem revisa (nada foi mudado por causa disso)."""
    corr: list[str] = []
    aten: list[str] = []
    if not m.any():
        return corr, aten, None
    n0 = int(m.sum())
    minimo = max(20, int(0.01 * n0))
    c = m.copy()
    if especifico is not None:
        try:
            e = especifico(c)
        except MemoryError:
            e = None
            aten.append("acabamento do órgão não coube na memória")
        if e is not None and e.any() and int((e ^ c).sum()) >= minimo:
            d = 100.0 * (int(e.sum()) - n0) / n0
            corr.append(f"{motivo_especifico} ({d:+.0f}% de volume)")
            c = e
    if corpo is not None:
        fora = int((c & ~corpo).sum())
        if fora >= max(5, int(0.005 * n0)):
            corr.append(f"{100.0 * fora / n0:.1f}% fora do corpo: recortado")
            c = c & corpo
    if orgao not in VARIAS_PECAS:
        lab, n = ndimage.label(c)
        if n > 1:
            t = ndimage.sum(c, lab, range(1, n + 1))
            peq = [q + 1 for q in range(n) if t[q] < 0.05 * t.max()]
            if peq:
                corr.append(f"{len(peq)} pedaço(s) solto(s) pequeno(s) removido(s)")
                c = c & ~np.isin(lab, peq)
            if n - len(peq) > 1:
                aten.append(f"{n - len(peq)} peças separadas de tamanho parecido")
    if orgao not in OCOS:
        bur = 0
        for k in np.nonzero(c.any(axis=(1, 2)))[0]:
            f = ndimage.binary_fill_holes(c[k])
            if int(f.sum()) - int(c[k].sum()) >= 3:
                bur += 1
                c[k] = f
        if bur:
            corr.append(f"buraco preenchido em {bur} corte(s)")
    ks = np.nonzero(c.any(axis=(1, 2)))[0]
    if len(ks) > 2 and orgao not in VARIAS_PECAS:                      # cortes faltando no meio (até 2 seguidos)
        falt = 0
        for a, b in zip(ks[:-1], ks[1:]):
            if 1 < b - a <= 3:
                for k in range(a + 1, b):
                    c[k] = _interpolar(c[a], c[b], (k - a) / (b - a))
                    falt += 1
            elif b - a > 3:
                aten.append(f"{b - a - 1} cortes seguidos sem contorno no meio da estrutura")
        if falt:
            corr.append(f"{falt} corte(s) faltando no meio: interpolado(s)")
    ks = np.nonzero(c.any(axis=(1, 2)))[0]
    areas = np.array([c[k].sum() for k in ks], float)
    if orgao not in VARIAS_PECAS:
        multi = sum(1 for k in ks if ndimage.label(c[k])[1] > 1)
        if multi and orgao not in OCOS:
            aten.append(f"mais de uma peça em {multi} corte(s)")
        if len(ks) >= 7:
            deg = 0
            for i in range(2, len(ks) - 2):                            # as pontas afinam naturalmente
                med = float(np.median(np.delete(areas[max(0, i - 3):i + 4], min(i, 3))))
                if med > 0 and (areas[i] < 0.4 * med or areas[i] > 2.5 * med):
                    deg += 1
            if deg:
                aten.append(f"área muda bruscamente em {deg} corte(s)")
    nf = int(c.sum())
    for nome, o in (outros or {}).items():
        if o is None:
            continue
        s = int((c & o).sum())
        if nf and s > 0.02 * min(nf, max(1, int(o.sum()))):
            aten.append(f"sobrepõe {nome} ({100.0 * s / nf:.0f}% do volume)")
    if not corr or int((c ^ m).sum()) < minimo or not c.any():
        return [], aten, None
    return corr, aten, c
