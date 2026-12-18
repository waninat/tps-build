"""Radiografia reconstruída digitalmente (DRR) a partir do CT, para conferência de campo e folha de check film.

Cada pixel do plano do isocentro recebe a integral, ao longo do raio que sai da fonte, de uma atenuação “de
quilovoltagem”: tecido mole pesa pela densidade e o osso pesa bem mais do que pesaria no feixe de tratamento, que é
o que dá à radiografia de simulação o contraste que o filme de megavoltagem não tem. O ar não conta. Tudo que está
fora do contorno externo (mesa, imobilizadores) sai da conta quando a máscara do corpo é fornecida.

A integral é feita na resolução do CT, com passo de 1 mm e interpolação trilinear, só no trecho do raio que cruza
o volume. Depois vem o acabamento de imagem: escala logarítmica comprimida, contraste local (para o osso aparecer
tanto no mediastino quanto na periferia) e uma máscara de nitidez leve.
"""
from __future__ import annotations

import numpy as np
from numba import njit, prange
from scipy.ndimage import gaussian_filter

from tps.engine.geometry import beam_frame


def volume_de_atenuacao(hu: np.ndarray, corpo: np.ndarray | None = None, osso: float = 2.6) -> np.ndarray:
    """Atenuação relativa à água com o osso reforçado; zero no ar e fora do corpo."""
    h = hu.astype(np.float32)
    mu = np.clip((h + 1000.0) / 1000.0, 0.0, None)
    mu[h < -850.0] = 0.0                                   # ar: não contribui (nem a mesa de espuma)
    ex = np.clip(h - 120.0, 0.0, 1900.0) / 1000.0          # parte “óssea” do voxel
    mu += osso * ex
    if corpo is not None and corpo.shape == h.shape and corpo.any():
        mu[~corpo] = 0.0
    return mu


@njit(cache=True, parallel=True, fastmath=True, nogil=True)
def _integrar(mu, org, esp, fonte, d, passo):
    nz, ny, nx = mu.shape
    n0, n1 = d.shape[0], d.shape[1]
    out = np.zeros((n0, n1), np.float32)
    lo = np.empty(3)
    hi = np.empty(3)
    for a in range(3):
        lo[a] = org[a]
    hi[0] = org[0] + (nx - 1) * esp[0]
    hi[1] = org[1] + (ny - 1) * esp[1]
    hi[2] = org[2] + (nz - 1) * esp[2]
    for i in prange(n0):
        for j in range(n1):
            t0 = 0.0
            t1 = 1.0e9
            ok = True
            for a in range(3):
                da = d[i, j, a]
                if abs(da) < 1e-9:
                    if fonte[a] < lo[a] or fonte[a] > hi[a]:
                        ok = False
                else:
                    ta = (lo[a] - fonte[a]) / da
                    tb = (hi[a] - fonte[a]) / da
                    if ta > tb:
                        ta, tb = tb, ta
                    if ta > t0:
                        t0 = ta
                    if tb < t1:
                        t1 = tb
            if (not ok) or t1 <= t0:
                continue
            s = 0.0
            t = t0 + 0.5 * passo
            while t < t1:
                fx = (fonte[0] + t * d[i, j, 0] - org[0]) / esp[0]
                fy = (fonte[1] + t * d[i, j, 1] - org[1]) / esp[1]
                fz = (fonte[2] + t * d[i, j, 2] - org[2]) / esp[2]
                ix = int(fx)
                iy = int(fy)
                iz = int(fz)
                if 0 <= ix < nx - 1 and 0 <= iy < ny - 1 and 0 <= iz < nz - 1 and fx >= 0 and fy >= 0 and fz >= 0:
                    ax = fx - ix
                    ay = fy - iy
                    az = fz - iz
                    c00 = mu[iz, iy, ix] * (1 - ax) + mu[iz, iy, ix + 1] * ax
                    c01 = mu[iz, iy + 1, ix] * (1 - ax) + mu[iz, iy + 1, ix + 1] * ax
                    c10 = mu[iz + 1, iy, ix] * (1 - ax) + mu[iz + 1, iy, ix + 1] * ax
                    c11 = mu[iz + 1, iy + 1, ix] * (1 - ax) + mu[iz + 1, iy + 1, ix + 1] * ax
                    s += (c00 * (1 - ay) + c01 * ay) * (1 - az) + (c10 * (1 - ay) + c11 * ay) * az
                t += passo
            out[i, j] = s * passo
    return out


def integral(mu: np.ndarray, origem, espacamento, campo, ext_mm: float, n: int, passo_mm: float = 1.0) -> np.ndarray:
    """Integral de linha [n, n] (linha 0 = +v, coluna 0 = −u) no plano do isocentro, de −ext a +ext mm."""
    fr = beam_frame(campo.gantry, campo.colimador, campo.mesa, campo.isocentro_mm, 1000.0, "HFS")
    uu = np.linspace(-ext_mm, ext_mm, n)
    U, V = np.meshgrid(uu, uu[::-1])
    P = fr.source + 1000.0 * fr.w + U[..., None] * fr.u + V[..., None] * fr.v
    d = P - fr.source
    d /= np.linalg.norm(d, axis=-1, keepdims=True)
    esp = np.asarray(espacamento, float).copy()
    org = np.asarray(origem, float).copy()
    if esp[2] < 0:                                         # cortes em ordem decrescente: inverte o eixo
        mu = mu[::-1]
        org[2] = org[2] + (mu.shape[0] - 1) * esp[2]
        esp[2] = -esp[2]
    return _integrar(np.ascontiguousarray(mu, np.float32), org, esp, np.asarray(fr.source, float),
                     np.ascontiguousarray(d, np.float64), float(passo_mm))


def acabamento(L: np.ndarray, mm_por_px: float, local: float = 0.55, gama: float = 0.9) -> np.ndarray:
    """Da integral de linha à imagem [0, 1] (osso claro): compressão, contraste local e nitidez."""
    dentro = L > 2.0
    if dentro.sum() < 50:
        return np.zeros_like(L, np.float32)
    lo, hi = np.percentile(L[dentro], 0.5), np.percentile(L[dentro], 99.9)
    g = np.clip((L - lo) / max(hi - lo, 1e-6), 0.0, 1.0).astype(np.float32)
    # contraste local: tira a tendência lenta (espessura do paciente) e normaliza pela variação da vizinhança
    s = max(18.0 / mm_por_px, 3.0)
    w = gaussian_filter(dentro.astype(np.float32), s) + 1e-4
    media = gaussian_filter(g * dentro, s) / w
    var = gaussian_filter(((g - media) ** 2) * dentro, s) / w
    loc = (g - media) / (np.sqrt(var) + 0.06)
    loc = np.clip(0.5 + loc / 5.0, 0.0, 1.0)
    img = (1 - local) * g + local * loc
    # nitidez
    f = max(0.8 / mm_por_px, 0.7)
    img = img + 0.6 * (img - gaussian_filter(img, f))
    v = img[dentro]
    a, b = np.percentile(v, 0.5), np.percentile(v, 99.8)
    img = np.clip((img - a) / max(b - a, 1e-6), 0.0, 1.0) ** gama
    borda = np.clip(gaussian_filter(dentro.astype(np.float32), max(1.0 / mm_por_px, 0.6)) * 2.0, 0.0, 1.0)
    return (img * borda).astype(np.float32)


def drr(ct, campo, ext_mm: float, n: int = 640, passo_mm: float = 1.0, corpo: np.ndarray | None = None,
        mu: np.ndarray | None = None) -> np.ndarray:
    """DRR pronto para exibir, [n, n] em [0, 1], osso claro."""
    if mu is None:
        mu = volume_de_atenuacao(ct.hu, corpo)
    L = integral(mu, ct.origin, ct.spacing, campo, ext_mm, n, passo_mm)
    return acabamento(L, 2.0 * ext_mm / n)
