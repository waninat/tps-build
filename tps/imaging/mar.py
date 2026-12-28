"""Redução de artefato metálico (MAR) na imagem de TC, sem os dados brutos do tomógrafo.

Método NMAR (Meyer et al., Med Phys 2010), corte a corte:

1. o metal é o que passa de um limiar de HU;
2. a imagem é reprojetada (sinograma de feixes paralelos) e o traço do metal é marcado no sinograma;
3. monta-se uma imagem "prévia" sem artefato — ar, tecido mole e osso em valores chapados, a partir de uma primeira
   correção por interpolação linear;
4. o sinograma é dividido pelo da prévia (fica quase plano), interpolado através do traço do metal e multiplicado
   de volta — é o que evita os artefatos novos que a interpolação simples cria perto de osso;
5. só a DIFERENÇA entre o sinograma corrigido e o original é reconstruída (retroprojeção filtrada) e somada à
   imagem original: onde não havia artefato a imagem fica como era, sem perder resolução;
6. os voxels de metal voltam com o valor original.

É uma aproximação: o tomógrafo é de feixe em leque e os dados brutos já passaram por correções que a reprojeção
não conhece. Reduz bem as rajadas claras e escuras; não recupera o que o metal escondeu. O resultado tem que ser
olhado, e o metal continua pedindo densidade atribuída pela estrutura.
"""
from __future__ import annotations

import numpy as np
from numba import njit, prange
from scipy import ndimage


@njit(cache=True, parallel=True, fastmath=True, nogil=True)
def _radon(img, cos, sen, nd):
    """Sinograma [n_ang, nd] de feixes paralelos: integral de linha (em pixels) com interpolação bilinear."""
    n = img.shape[0]
    c = (n - 1) / 2.0
    cd = (nd - 1) / 2.0
    out = np.zeros((cos.shape[0], nd), np.float32)
    for a in prange(cos.shape[0]):
        ca, sa = cos[a], sen[a]
        for d in range(nd):
            t = d - cd
            s = 0.0
            for k in range(nd):
                u = k - cd
                x = c + t * ca - u * sa
                y = c + t * sa + u * ca
                ix = int(np.floor(x))
                iy = int(np.floor(y))
                if ix < 0 or iy < 0 or ix >= n - 1 or iy >= n - 1:
                    continue
                fx = x - ix
                fy = y - iy
                s += (img[iy, ix] * (1 - fx) + img[iy, ix + 1] * fx) * (1 - fy) \
                    + (img[iy + 1, ix] * (1 - fx) + img[iy + 1, ix + 1] * fx) * fy
            out[a, d] = s
    return out


@njit(cache=True, parallel=True, fastmath=True, nogil=True)
def _retroprojetar(q, cos, sen, n):
    """Retroprojeção das projeções já filtradas q [n_ang, nd] numa imagem n × n."""
    na, nd = q.shape
    c = (n - 1) / 2.0
    cd = (nd - 1) / 2.0
    out = np.zeros((n, n), np.float32)
    for j in prange(n):
        y = j - c
        for i in range(n):
            x = i - c
            s = 0.0
            for a in range(na):
                t = x * cos[a] + y * sen[a] + cd
                it = int(np.floor(t))
                if it < 0 or it >= nd - 1:
                    continue
                f = t - it
                s += q[a, it] * (1 - f) + q[a, it + 1] * f
            out[j, i] = s * np.pi / na
    return out


def _filtrar(p: np.ndarray) -> np.ndarray:
    """Filtro rampa (Ram-Lak com janela de Hann leve) em cada projeção."""
    nd = p.shape[1]
    tam = int(2 ** np.ceil(np.log2(2 * nd)))
    f = np.fft.rfftfreq(tam)
    rampa = f * (0.5 + 0.5 * np.cos(np.pi * f / f.max()) * 0.6 + 0.2)      # Hann atenuado: menos ruído, pouca perda
    P = np.fft.rfft(p, n=tam, axis=1) * rampa[None, :]
    return np.fft.irfft(P, n=tam, axis=1)[:, :nd].astype(np.float32)


def _angulos(n: int) -> tuple[np.ndarray, np.ndarray]:
    na = int(np.clip(round(np.pi * n / 4), 180, 420))
    th = np.linspace(0.0, np.pi, na, endpoint=False)
    return np.cos(th), np.sin(th)


def _interpolar_traco(p: np.ndarray, traco: np.ndarray) -> np.ndarray:
    """Em cada projeção, troca o trecho do traço do metal pela reta entre os vizinhos sãos."""
    out = p.copy()
    x = np.arange(p.shape[1])
    for a in range(p.shape[0]):
        t = traco[a]
        if t.any() and not t.all():
            out[a, t] = np.interp(x[t], x[~t], p[a, ~t])
    return out


def corrigir_corte(hu: np.ndarray, metal: np.ndarray, suavizar_px: float = 1.5) -> np.ndarray:
    """NMAR num corte [ny, nx] (HU). `metal`: máscara do metal no corte. Devolve o corte corrigido (HU, float32)."""
    if not metal.any():
        return hu.astype(np.float32)
    ny, nx = hu.shape
    n = max(ny, nx)
    # imagem quadrada em "água = 1", ar = 0 (o que está fora do campo de reconstrução é ar)
    mu = np.zeros((n, n), np.float32)
    oy, ox = (n - ny) // 2, (n - nx) // 2
    mu[oy:oy + ny, ox:ox + nx] = np.clip((hu.astype(np.float32) + 1000.0) / 1000.0, 0.0, None)
    met = np.zeros((n, n), bool)
    met[oy:oy + ny, ox:ox + nx] = metal
    cos, sen = _angulos(n)
    nd = int(np.ceil(n * np.sqrt(2))) + 2
    p = _radon(mu, cos, sen, nd)
    traco = _radon(ndimage.binary_dilation(met, iterations=1).astype(np.float32), cos, sen, nd) > 0.05
    # 1ª passada: interpolação linear simples, só para montar a prévia
    p_li = _interpolar_traco(p, traco)
    li = mu + _retroprojetar(_filtrar(p_li - p), cos, sen, n)
    li[met] = 1.0
    li = ndimage.gaussian_filter(li, suavizar_px)
    previa = np.where(li < 0.5, 0.0, np.where(li < 1.25, 1.0, li)).astype(np.float32)   # ar | tecido | osso
    previa[met] = 1.0
    previa = ndimage.gaussian_filter(previa, 0.7)
    pp = _radon(previa, cos, sen, nd)
    # normaliza, interpola através do traço e desnormaliza
    eps = 1.0
    norm = np.where(pp > eps, p / np.maximum(pp, eps), 0.0).astype(np.float32)
    norm_i = _interpolar_traco(norm, traco)
    p_cor = np.where(traco, np.where(pp > eps, norm_i * pp, p_li), p).astype(np.float32)
    cor = mu + _retroprojetar(_filtrar(p_cor - p), cos, sen, n)
    cor[met] = mu[met]
    saida = cor[oy:oy + ny, ox:ox + nx] * 1000.0 - 1000.0
    return np.clip(saida, -1024.0, None).astype(np.float32)


def mascara_do_metal(hu: np.ndarray, limiar_hu: float = 2500.0, minimo_px: int = 4) -> np.ndarray:
    """Metal no volume [nz, ny, nx]: acima do limiar, em pedaços de pelo menos `minimo_px` voxels por corte."""
    m = hu >= float(limiar_hu)
    for k in range(m.shape[0]):
        if not m[k].any():
            continue
        rot, n = ndimage.label(m[k])
        if n:
            tam = ndimage.sum(m[k], rot, index=np.arange(1, n + 1))
            m[k] = np.isin(rot, np.nonzero(tam >= minimo_px)[0] + 1)
    return m


def corrigir_volume(hu: np.ndarray, limiar_hu: float = 2500.0, cortes: list[int] | None = None,
                    progresso=None) -> tuple[np.ndarray, list[int]]:
    """Aplica o NMAR aos cortes que têm metal (ou aos pedidos). Devolve (volume corrigido int16, índices mexidos)."""
    metal = mascara_do_metal(hu, limiar_hu)
    com = [k for k in range(hu.shape[0]) if metal[k].any()]
    if cortes is not None:
        com = [k for k in com if k in set(int(c) for c in cortes)]
    out = hu.copy()
    for n, k in enumerate(com):
        out[k] = np.rint(corrigir_corte(hu[k], metal[k])).astype(hu.dtype) if np.issubdtype(hu.dtype, np.integer) \
            else corrigir_corte(hu[k], metal[k]).astype(hu.dtype)
        if progresso:
            progresso(n + 1, len(com))
    return out, com
