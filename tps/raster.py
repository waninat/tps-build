"""Polígono → máscara por linha de varredura (regra par-ímpar), em numba.

Substitui o teste ponto a ponto do matplotlib (`Path.contains_points`), que era o que mais pesava para abrir
estruturas, editar contornos e montar o corpo na resolução do CT: o resultado é idêntico (a mesma conta do
matplotlib, inclusive nos empates em cima da borda), dezenas de vezes mais rápido. Exige eixos uniformes e crescentes; quando não são, quem chama cai no
caminho antigo.
"""
from __future__ import annotations

import numpy as np
from numba import njit


@njit(cache=True, nogil=True)
def _varrer(px, py, x0, dx, nx, y0, dy, ny, out):
    # Mesma conta do matplotlib (agg, point_in_path), aresta por aresta, para o resultado ser idêntico também
    # quando o contorno passa exatamente em cima de centros de pixel (fantomas, contornos desenhados na grade):
    # a aresta que cruza a linha inverte os pixels à esquerda do cruzamento — até o cruzamento, inclusive, se a
    # aresta sobe; só antes dele, se desce.
    n = px.shape[0]
    ymin = py.min()
    ymax = py.max()
    j0 = max(0, int(np.floor((ymin - y0) / dy)) - 1)
    j1 = min(ny - 1, int(np.ceil((ymax - y0) / dy)) + 1)
    vira = np.zeros(nx + 1, np.uint8)
    for j in range(j0, j1 + 1):
        ty = y0 + j * dy
        algum = False
        for a in range(n):
            b = a + 1 if a + 1 < n else 0
            ya = py[a]
            yb = py[b]
            f0 = ya >= ty
            f1 = yb >= ty
            if f0 == f1:
                continue
            xa = px[a]
            xb = px[b]
            A = (yb - ty) * (xa - xb)
            B = ya - yb
            k = int(np.floor((xb - A / B - x0) / dx))
            if k > nx:
                k = nx
            if k < -2:
                k = -2
            # ajuste fino com a própria desigualdade do agg (a divisão acima pode errar por arredondamento)
            while k + 1 < nx and ((A >= (xb - (x0 + (k + 1) * dx)) * B) == f1):
                k += 1
            while k >= 0 and k < nx and not ((A >= (xb - (x0 + k * dx)) * B) == f1):
                k -= 1
            if k >= nx:
                k = nx - 1
            if k >= 0:
                vira[0] ^= 1
                vira[k + 1] ^= 1
                algum = True
        if algum:
            s = 0
            for i in range(nx):
                s ^= vira[i]
                vira[i] = 0
                if s:
                    out[j, i] = not out[j, i]
            vira[nx] = 0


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
