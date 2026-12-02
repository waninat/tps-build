"""Órgãos derivados das classes da IA (não existem prontos no TotalSegmentator). SRS-CON-040..045.

Todas as funções recebem máscaras na grade do CT [nz, ny, nx] com eixos (x, y, z) em mm, z crescente para cranial.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage


def _maior(m2: np.ndarray) -> np.ndarray:
    lab, n = ndimage.label(m2)
    if n <= 1:
        return m2
    t = ndimage.sum(m2, lab, range(1, n + 1))
    return lab == (int(np.argmax(t)) + 1)


def reto_do_colon(colon: np.ndarray, x: np.ndarray, y: np.ndarray, z: np.ndarray, zmax_mm: float | None = None,
                  comprimento_max_mm: float = 160.0) -> tuple[np.ndarray, float | None]:
    """Reto = o tubo do cólon a partir do corte mais inferior até a junção retossigmoide.

    Sobe corte a corte seguindo o componente ligado ao de baixo. Para quando: (a) a área salta para mais de 1,8× a
    mediana dos 5 cortes anteriores (o sigmoide se junta ao tubo), (b) o centro anda mais de 25 mm para anterior
    em relação ao trajeto até ali (o sigmoide vira para a frente), (c) aparecem dois pedaços ligados ao tubo, ou
    (d) passou de `comprimento_max_mm`. `zmax_mm` fixa o limite superior (ajuste do usuário). Devolve (máscara, z do
    limite superior usado)."""
    nz = colon.shape[0]
    ks = [k for k in range(nz) if colon[k].any()]
    out = np.zeros_like(colon)
    if not ks:
        return out, None
    ordem = sorted(ks, key=lambda k: z[k])
    dy = float(abs(y[1] - y[0]))
    k0 = ordem[0]
    atual = _maior(colon[k0])
    out[k0] = atual
    areas, ys = [atual.sum()], [float(y[np.nonzero(atual.any(axis=1))[0]].mean())]
    z0, zfim = float(z[k0]), float(z[k0])
    for k in ordem[1:]:
        if zmax_mm is not None and z[k] > zmax_mm:
            break
        if zmax_mm is None and z[k] - z0 > comprimento_max_mm:
            break
        viz = ndimage.binary_dilation(atual, iterations=max(1, int(round(5.0 / dy))))
        lab, n = ndimage.label(colon[k])
        ligados = [j for j in range(1, n + 1) if (viz & (lab == j)).any()]
        if not ligados:
            break
        if zmax_mm is None and len(ligados) > 1 and z[k] - z0 > 50:
            break
        m = np.isin(lab, ligados)
        a = float(m.sum())
        yc = float(y[np.nonzero(m.any(axis=1))[0]].mean())
        if zmax_mm is None and z[k] - z0 > 50:
            ref = float(np.median(areas[-5:]))
            if a > 1.8 * ref or (np.mean(ys[-5:]) - yc) > 25.0:     # y menor = anterior (HFS)
                break
        out[k] = m
        atual = m
        areas.append(a)
        ys.append(yc)
        zfim = float(z[k])
    return out, zfim


def parede(m: np.ndarray, x: np.ndarray, y: np.ndarray, espessura_mm: float = 3.0) -> np.ndarray:
    """Parede de órgão oco: o órgão menos ele mesmo erodido no plano axial."""
    it = max(1, int(round(espessura_mm / float(abs(x[1] - x[0])))))
    er = np.stack([ndimage.binary_erosion(m[k], iterations=it) if m[k].any() else m[k] for k in range(m.shape[0])])
    return m & ~er


def inferior(m: np.ndarray, z: np.ndarray, mm: float) -> np.ndarray:
    ks = np.nonzero(m.any(axis=(1, 2)))[0]
    out = np.zeros_like(m)
    if len(ks):
        z0 = min(z[ks])
        sel = z <= z0 + mm
        out[sel] = m[sel]
    return out


def lado(m: np.ndarray, corpo: np.ndarray, x: np.ndarray, esquerdo: bool) -> np.ndarray:
    """Metade esquerda (+x em HFS) ou direita de uma máscara, pela linha média do corpo em cada corte."""
    out = np.zeros_like(m)
    for k in range(m.shape[0]):
        if not m[k].any():
            continue
        cols = np.nonzero(corpo[k].any(axis=0))[0] if corpo[k].any() else np.nonzero(m[k].any(axis=0))[0]
        xc = float(x[cols].mean())
        meia = (x > xc) if esquerdo else (x <= xc)
        out[k] = m[k] & meia[None, :]
    return out


def mamas(m: np.ndarray, corpo: np.ndarray, x: np.ndarray, passo_mm: tuple, pele_mm: float = 8.0,
          fechar_mm: float = 5.0) -> tuple[np.ndarray, np.ndarray]:
    """Mama esquerda e direita a partir da classe única "breast" da IA. SRS-CON-046.

    - Separação por UM corte, no vale entre as duas mamas (mínimo do perfil lateral da máscara perto da linha média).
      A linha média do corpo corte a corte (função `lado`) cortava a ponta de uma mama quando o corpo é assimétrico.
    - Cada mama é fechada (pedaços soltos e sulcos de até `fechar_mm` se juntam), preenchida e levada até a pele: entra
      o tecido do corpo que está a até `pele_mm` da máscara E a até `pele_mm` da superfície.
    passo_mm = (dz, dy, dx). Devolve (esquerda, direita); esquerda = +x (HFS)."""
    vazio = np.zeros_like(m)
    if not m.any():
        return vazio, vazio
    ks = np.nonzero(m.any(axis=(1, 2)))[0]
    centros = [float(x[np.nonzero(corpo[k].any(axis=0))[0]].mean()) for k in ks if corpo[k].any()]
    xc = float(np.median(centros)) if centros else float(x[np.nonzero(m.any(axis=(0, 1)))[0]].mean())
    dx = abs(float(x[1] - x[0])) if len(x) > 1 else 1.0
    perfil = ndimage.uniform_filter1d(m.sum(axis=(0, 1)).astype(float), max(1, int(round(5.0 / dx))))
    jan = np.nonzero(np.abs(x - xc) <= 50.0)[0]
    if len(jan):
        custo = perfil[jan] + 1e-3 * perfil.max() * np.abs(x[jan] - xc) / 50.0      # empate: o mais perto da linha média
        x_corte = float(x[jan[int(np.argmin(custo))]])
    else:
        x_corte = xc
    crescente = x[-1] >= x[0]
    lado_e = (x > x_corte) if crescente else (x >= x_corte)
    dz, dy, _ = (abs(float(v)) for v in passo_mm)

    def acabar(parte: np.ndarray, meia: np.ndarray) -> np.ndarray:
        if not parte.any():
            return parte
        mg = int(np.ceil((pele_mm + fechar_mm) / min(dy, dx))) + 2
        kk, jj, ii = np.nonzero(parte)
        mz = int(np.ceil((pele_mm + fechar_mm) / max(dz, 1e-3))) + 1
        k0, k1 = max(0, kk.min() - mz), min(parte.shape[0], kk.max() + mz + 1)
        j0, j1 = max(0, jj.min() - mg), min(parte.shape[1], jj.max() + mg + 1)
        i0, i1 = max(0, ii.min() - mg), min(parte.shape[2], ii.max() + mg + 1)
        p = parte[k0:k1, j0:j1, i0:i1]
        c = corpo[k0:k1, j0:j1, i0:i1]
        amostra = (dz, dy, dx)
        # fechamento: dilata e contrai por distância (elipsoide em mm, respeita a espessura do corte)
        dil = ndimage.distance_transform_edt(~p, sampling=amostra) <= fechar_mm
        fechada = ndimage.distance_transform_edt(dil, sampling=amostra) > fechar_mm
        p = (p | fechada) & c
        lab, n = ndimage.label(p)                          # restos soltos pequenos saem
        if n > 1:
            t = ndimage.sum(p, lab, range(1, n + 1))
            p = np.isin(lab, [q + 1 for q in range(n) if t[q] >= 0.05 * t.max()])
        # até a pele: tecido do corpo perto da máscara e perto da superfície (a borda do recorte não conta como pele)
        fundo = np.pad(c, 1, constant_values=True)
        fundo[1:-1, 1:-1, 1:-1] = c
        prof = ndimage.distance_transform_edt(fundo, sampling=amostra)[1:-1, 1:-1, 1:-1]
        perto = ndimage.distance_transform_edt(~p, sampling=amostra) <= pele_mm
        p = p | (c & perto & (prof <= pele_mm))
        for k in range(p.shape[0]):
            if p[k].any():
                p[k] = ndimage.binary_fill_holes(p[k])
        out = np.zeros_like(parte)
        out[k0:k1, j0:j1, i0:i1] = p & c
        return out & meia[None, None, :]
    return acabar(m & lado_e[None, None, :], lado_e), acabar(m & ~lado_e[None, None, :], ~lado_e)


def coracao(m: np.ndarray, hu: np.ndarray, passo_mm: tuple, excluir: list | None = None, fechar_mm: float = 12.0,
            hu_ar: float = -350.0) -> np.ndarray:
    """Coração como uma peça só, englobando toda a área cardíaca (contorno do saco pericárdico). SRS-CON-047.

    A classe "heart" do modelo rápido vem com reentrâncias e pedaços separados (átrio, sulcos junto aos vasos). O
    envelope fecha em 3D as reentrâncias e os vãos de até 2 × `fechar_mm`, preenche os buracos e fica, em cada corte,
    com a maior peça. Não entra no pulmão (ar: HU < `hu_ar`) nem nos órgãos de `excluir` (esôfago, pulmões, fígado…).
    passo_mm = (dz, dy, dx)."""
    if not m.any():
        return m
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    kk, jj, ii = np.nonzero(m)
    mz, mg = int(np.ceil(fechar_mm / max(dz, 1e-3))) + 1, int(np.ceil(fechar_mm / min(dy, dx))) + 2
    k0, k1 = max(0, kk.min() - mz), min(m.shape[0], kk.max() + mz + 1)
    j0, j1 = max(0, jj.min() - mg), min(m.shape[1], jj.max() + mg + 1)
    i0, i1 = max(0, ii.min() - mg), min(m.shape[2], ii.max() + mg + 1)
    rec = (slice(k0, k1), slice(j0, j1), slice(i0, i1))
    p = m[rec]
    fora = hu[rec] < hu_ar
    for e in excluir or []:
        if e is not None:
            fora = fora | e[rec]
    amostra = (dz, dy, dx)
    dil = ndimage.distance_transform_edt(~p, sampling=amostra) <= fechar_mm
    # a contração não pode usar a borda do recorte como fundo, nem o que está acima/abaixo do coração: o envelope
    # não cresce em z além do que a IA marcou
    dil = np.pad(dil, ((0, 0), (1, 1), (1, 1)), constant_values=False)
    dil = np.pad(dil, ((1, 1), (0, 0), (0, 0)), mode="edge")
    fech = (ndimage.distance_transform_edt(dil, sampling=amostra) > fechar_mm)[1:-1, 1:-1, 1:-1]
    tem = p.any(axis=(1, 2))
    q = (p | fech) & ~fora
    q[~tem] = False
    for k in range(q.shape[0]):
        if not q[k].any():
            continue
        f = ndimage.binary_fill_holes(q[k]) & ~fora[k]
        q[k] = _maior(f)
    lab, n = ndimage.label(q)
    if n > 1:
        t = ndimage.sum(q, lab, range(1, n + 1))
        q = lab == (int(np.argmax(t)) + 1)
    out = np.zeros_like(m)
    out[rec] = q
    return out


def envelope_alcas(alcas: np.ndarray, passo_mm: tuple, fechar_mm: float = 12.0) -> np.ndarray:
    """Envelope das alças (delgado + duodeno + cólon): fechamento morfológico por corte (preenche o espaço entre as
    alças, como o contorno RTOG da bolsa intestinal) e buracos preenchidos. Feito corte a corte (pouca memória)."""
    from scipy import ndimage
    dy, dx = passo_mm[1], passo_mm[2]
    ry, rx = max(1, int(round(fechar_mm / dy))), max(1, int(round(fechar_mm / dx)))
    yy, xx = np.ogrid[-ry:ry + 1, -rx:rx + 1]
    disco = (yy * dy) ** 2 + (xx * dx) ** 2 <= fechar_mm ** 2
    out = np.zeros_like(alcas)
    for k in np.nonzero(alcas.any(axis=(1, 2)))[0]:
        f = np.pad(alcas[k], ((ry, ry), (rx, rx)))
        f = ndimage.binary_closing(f, structure=disco)[ry:-ry, rx:-rx]
        out[k] = ndimage.binary_fill_holes(f)
    return out


def bowel_bag(cavidade: np.ndarray, z: np.ndarray, excluir: list[np.ndarray], z_topo_alvo: float | None,
              acima_mm: float = 20.0) -> np.ndarray:
    """Bowel bag (RTOG): envelope das alças (ou cavidade) sem bexiga, reto e osso, até `acima_mm` acima do alvo."""
    m = cavidade.copy()
    for e in excluir:
        if e is not None:
            m &= ~e
    if z_topo_alvo is not None:
        m[z > z_topo_alvo + acima_mm] = False
    return m
