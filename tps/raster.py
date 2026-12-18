"""Polígono → máscara por linha de varredura (regra par-ímpar), em numba.

Substitui o teste ponto a ponto do matplotlib (`Path.contains_points`), que era o que mais pesava para abrir
estruturas, editar contornos e montar o corpo na resolução do CT: o resultado é o mesmo (centros de pixel dentro
do polígono), dezenas de vezes mais rápido. Exige eixos uniformes e crescentes; quando não são, quem chama cai no
caminho antigo.
"""
from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def _varrer(px, py, x0, dx, nx, y0, dy, ny, out):
    n = px.shape[0]
    xs = np.empty(n + 1)
    ymin = py.min()
    ymax = py.max()
    j0 = max(0, int(np.ceil((ymin - y0) / dy)))
    j1 = min(ny - 1, int(np.floor((ymax - y0) / dy)))
    for j in range(j0, j1 + 1):
        yj = y0 + j * dy
        k = 0
        for a in range(n):
            b = a + 1 if a + 1 < n else 0
            ya = py[a]
            yb = py[b]
            if (ya <= yj) != (yb <= yj):
                xs[k] = px[a] + (yj - ya) / (yb - ya) * (px[b] - px[a])
                k += 1
        if k < 2:
            continue
        v = np.sort(xs[:k])
        for q in range(0, k - 1, 2):
            i0 = max(0, int(np.ceil((v[q] - x0) / dx)))
            i1 = min(nx - 1, int(np.floor((v[q + 1] - x0) / dx)))
            for i in range(i0, i1 + 1):
                out[j, i] = not out[j, i]


def uniforme(e: np.ndarray) -> bool:
    if len(e) < 2:
        return False
    d = np.diff(e)
    return bool(d[0] > 0 and np.all(np.abs(d - d[0]) < 1e-6 * max(1.0, abs(d[0]))))


def xor_poligono(m: np.ndarray, c_xy: np.ndarray, x: np.ndarray, y: np.ndarray) -> None:
    """Faz XOR, na máscara m [ny, nx], dos pixels cujo centro está dentro do polígono (x, y uniformes, crescentes)."""
    c = np.ascontiguousarray(np.asarray(c_xy, float)[:, :2])
    if len(c) < 3:
        return
    _varrer(np.ascontiguousarray(c[:, 0]), np.ascontiguousarray(c[:, 1]), float(x[0]), float(x[1] - x[0]), len(x),
            float(y[0]), float(y[1] - y[0]), len(y), m)
