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


def reto_completo(reto: np.ndarray, colon: np.ndarray, hu: np.ndarray, corpo: np.ndarray, y: np.ndarray, z: np.ndarray,
                  passo_mm: tuple, raio_mm: float = 9.0, comprimento_mm: float = 115.0, pele_mm: float = 16.0, ampola_mm: float = 24.0,
                  hu_tecido: tuple = (-40.0, 200.0)) -> np.ndarray:
    """Reto como se desenha: só o tubo retal, da junção retossigmoide até a borda anal. SRS-CON-041.

    A rede entrega o cólon; o `reto` tirado dele (a) leva junto as alças de sigmoide que encostam no tubo nos cortes
    de cima e (b) acaba onde o cólon da rede acaba — muitas vezes bem acima do canal anal.
    Para cima: a partir do corte mais baixo, cada corte fica com a parte do cólon que continua o tubo do corte de
    baixo; acima da ampola (`ampola_mm`) só o que está a até 3 mm do corte de baixo, sem aumentar de área (o que
    sobra sai pela frente, por onde o sigmoide encosta).
    Para baixo: segue o tubo de tecido mole cercado de gordura (reto baixo e canal anal) corte a corte — um disco de
    `raio_mm` encostado na gordura de trás, centrado entre as gorduras dos lados — até chegar a `pele_mm` da pele
    ou o comprimento total passar de `comprimento_mm`."""
    out = np.zeros_like(reto)
    ks = np.nonzero(reto.any(axis=(1, 2)))[0]
    if not len(ks):
        return out
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    z = np.asarray(z, float)
    sobe = z[-1] >= z[0]
    ordem = [int(k) for k in (ks if sobe else ks[::-1])]              # de baixo para cima
    d6, d3 = _disco(6.0, dy, dx), _disco(3.0, dy, dx)
    atual = _maior(reto[ordem[0]])
    out[ordem[0]] = atual
    areas = [float(atual.sum())]
    for k in ordem[1:]:
        lab, n = ndimage.label(colon[k])
        viz = ndimage.binary_dilation(atual, structure=d6)
        ids = np.unique(lab[viz & colon[k]])
        m = np.isin(lab, ids[ids > 0])                                # a peça inteira do cólon que continua o tubo
        if not m.any():
            break
        if abs(z[k] - z[ordem[0]]) > ampola_mm:                       # acima da ampola: só a continuação do tubo,
            m2 = _maior(colon[k] & ndimage.binary_dilation(atual, structure=d3))
            m = m2 if m2.any() else m
            teto = 1.05 * areas[-1]                                   # sem engordar; o que sobra sai pela frente
            if m.sum() > teto:                                        # (o sigmoide encosta por anterior; +y = posterior)
                linhas = m.sum(axis=1)
                acum = np.cumsum(linhas[::-1])[::-1] if y[1] > y[0] else np.cumsum(linhas)
                corte = np.nonzero(acum <= teto)[0]
                if len(corte):
                    if y[1] > y[0]:
                        m[:corte[0]] = False
                    else:
                        m[corte[-1] + 1:] = False
                    m = _maior(m)
        out[k] = ndimage.binary_fill_holes(m)
        atual = out[k]
        areas.append(float(m.sum()))
    # para baixo
    k = ordem[0]
    passo_k = -1 if sobe else 1
    z_topo = float(z[np.nonzero(out.any(axis=(1, 2)))[0]].max() if sobe else z[np.nonzero(out.any(axis=(1, 2)))[0]].min())
    jj, ii = np.nonzero(out[k])
    cj, ci = float(jj.mean()), float(ii.mean())
    ny, nx = out[k].shape
    gj, gi = np.mgrid[0:ny, 0:nx]
    rj, ri = raio_mm / dy, raio_mm / dx
    prof = None
    while 0 <= k + passo_k < out.shape[0]:
        k += passo_k
        if abs(z[k] - z_topo) > comprimento_mm:
            break
        mole = (hu[k] > hu_tecido[0]) & (hu[k] < hu_tecido[1]) & corpo[k]
        busca = ((gj - cj) / (1.4 * rj)) ** 2 + ((gi - ci) / (1.4 * ri)) ** 2 <= 1
        r = mole & busca
        if r.sum() < 0.25 * busca.sum():
            break
        lab, n = ndimage.label(r)
        if n > 1:                                                     # a peça mais próxima do centro anterior
            dist = [np.hypot(*(np.array(ndimage.center_of_mass(lab == q)) - (cj, ci))) for q in range(1, n + 1)]
            r = lab == (int(np.argmin(dist)) + 1)
        jr, ir = np.nonzero(r)
        ci = 0.5 * ci + 0.5 * float(ir.mean())                         # entre as gorduras dos lados
        col = r[:, int(round(ci))] if r[:, int(round(ci))].any() else r.any(axis=1)
        jb = int(np.nonzero(col)[0].max())                            # borda de trás (+y = posterior)
        if jb < cj + 1.4 * rj - 1:                                    # há gordura atrás: encosta nela
            cj = 0.5 * cj + 0.5 * (jb - rj)
        disco = ((gj - cj) / rj) ** 2 + ((gi - ci) / ri) ** 2 <= 1
        m = _maior(mole & disco)
        if m.sum() < 0.4 * disco.sum():
            break
        prof = ndimage.distance_transform_edt(corpo[k], sampling=(dy, dx))
        if prof[int(round(min(ny - 1, max(0, cj)))), int(round(min(nx - 1, max(0, ci))))] < pele_mm:
            break                                                     # chegou à pele: borda anal
        out[k] = ndimage.binary_fill_holes(m)
    return out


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
          fechar_mm: float = 5.0, hu: np.ndarray | None = None,
          hu_gordura: tuple = (-250.0, -10.0), acabamento: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """Mama esquerda e direita a partir da classe única "breast" da IA. SRS-CON-046.

    - Separação por UM corte, no vale entre as duas mamas (mínimo do perfil lateral da máscara perto da linha média).
      A linha média do corpo corte a corte (função `lado`) cortava a ponta de uma mama quando o corpo é assimétrico.
    - Cada mama é fechada (pedaços soltos e sulcos de até `fechar_mm` se juntam), preenchida e levada até a pele: entra
      o tecido do corpo que está a até `pele_mm` da máscara E a até `pele_mm` da superfície.
    - Com `hu`, as reentrâncias maiores (o que fica dentro do casco convexo da mama no corte) também fecham, mas só
      onde o tecido é gordura (`hu_gordura`): a borda posterior deixa de ter "mordidas" sem o contorno entrar no músculo peitoral.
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
        if not parte.any() or not acabamento:              # sem acabamento: só a separação dos lados
            return parte
        alcance = pele_mm + fechar_mm
        mg = int(np.ceil(alcance / min(dy, dx))) + 2
        kk, jj, ii = np.nonzero(parte)
        mz = int(np.ceil(alcance / max(dz, 1e-3))) + 1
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
        if hu is not None:
            h = hu[k0:k1, j0:j1, i0:i1]
            gord = (h > hu_gordura[0]) & (h < hu_gordura[1])
            for k in range(p.shape[0]):                     # reentrância = dentro do casco convexo do corte
                if p[k].any():
                    p[k] |= _casco(p[k]) & gord[k] & c[k]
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


def mama_ate_parede(mama_ia: np.ndarray, corpo: np.ndarray, hu: np.ndarray, dentro: np.ndarray, x: np.ndarray,
                    y: np.ndarray, passo_mm: tuple, lado: str, z_cresce: bool = True, x_meio: float | None = None, medial_mm: float = 34.0,
                    posterior_mm: float = 6.0, costela_mm: float = 18.0, hu_osso: float = 150.0,
                    musculo_mm: float = 4.0, alcance_mm: float = 12.0, topo_frac: float = 0.5,
                    pele_mm: float = 8.0, hu_musculo: float = -10.0, peitoral_mm: float = 40.0, peitoral_abaixo_mm: float = 30.0, intercostal_mm: float = 3.0, fundo_mm: float = 6.0,
                    faixa_mm: float = 20.0, memoria: dict | None = None) -> np.ndarray:
    """Mama como se desenha no planejamento: todo o tecido entre a pele e a parede torácica. SRS-CON-046.

    A rede marca a glândula; quem contorna leva da pele até a face externa das costelas, da borda do esterno até a
    linha axilar média. Em cada corte da mama da rede:
      caixa torácica = casco convexo de `dentro` (pulmões, coração, fígado…) mais o osso encostado nele (costelas,
      esterno — até `costela_mm`), seguida corte a corte, mais `musculo_mm` (intercostais);
      mama = corpo fora da caixa, do lado pedido, a mais de `medial_mm` da linha média (borda do esterno) e à frente
      do plano coronal que passa `posterior_mm` à frente da borda posterior da mama da rede naquele corte.
    Da rede vêm só os cortes onde há mama (do primeiro ao último; a ponta superior é cortada onde a área da rede
    cai abaixo de `topo_frac` da maior — a cauda fina que sobe para a axila/clavícula) e a peça certa em cada corte.
    Fica a peça ligada à mama da rede; alisada entre cortes."""
    out = np.zeros_like(mama_ia)
    if not mama_ia.any() or not dentro.any():
        return out
    areas = mama_ia.sum(axis=(1, 2)).astype(float)
    k_max = int(np.argmax(areas))
    cima = np.arange(len(areas)) > k_max if z_cresce else np.arange(len(areas)) < k_max
    mama_ia = mama_ia.copy()
    mama_ia[cima & (areas < topo_frac * areas[k_max])] = False
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    x, y = np.asarray(x, float), np.asarray(y, float)
    if x_meio is None:
        x_meio = float(np.mean(x[np.nonzero(dentro)[2]]))
    lado_ok = (x > x_meio + medial_mm) if lado == "e" else (x < x_meio - medial_mm)      # +x = esquerda do paciente
    ks = np.nonzero(mama_ia.any(axis=(1, 2)))[0]
    kd = np.nonzero(dentro.any(axis=(1, 2)))[0]
    dm = _disco(musculo_mm, dy, dx) if musculo_mm > 0 else None
    # a caixa é seguida corte a corte a partir do meio do tórax: as costelas de um corte ficam junto da caixa do
    # corte vizinho, mesmo onde os órgãos de `dentro` já não ocupam a largura toda (abaixo dos pulmões)
    k_ini = int(kd[np.argmax(dentro[kd].sum(axis=(1, 2)))])
    ka, kb = min(int(ks.min()), k_ini), max(int(ks.max()), k_ini)
    # a caixa torácica é a mesma para os dois lados: `memoria` (um dict de quem chama) guarda os cortes já feitos
    cx_: dict[int, np.ndarray] = memoria.setdefault(("caixa", k_ini, costela_mm, hu_osso), {}) \
        if memoria is not None else {}
    for k in [k_ini] + list(range(k_ini + 1, kb + 1)) + list(range(k_ini - 1, ka - 1, -1)):
        if k in cx_:
            continue
        viz = cx_.get(k - 1 if k > k_ini else k + 1)
        nucleo = _casco(dentro[k]) if dentro[k].any() else np.zeros_like(dentro[k])
        if viz is not None:
            perto = _perto_de(viz, costela_mm, dy, dx) & ~_miolo_de(viz, costela_mm, dy, dx)
            nucleo = nucleo | ((hu[k] > hu_osso) & perto & corpo[k])
            if not nucleo.any():
                nucleo = viz
        else:
            nucleo = nucleo | ((hu[k] > hu_osso) & _perto_de(nucleo, costela_mm, dy, dx) & corpo[k])
        cx_[k] = _casco(nucleo)

    # o peitoral só existe da altura da maior área da mama para cima (com `peitoral_abaixo_mm` de folga); mais
    # abaixo o músculo junto às costelas é parede abdominal, e a faixa vai até as costelas
    passo_k = (ks - k_max) * (1 if z_cresce else -1) * dz
    tira_musculo = {int(k): bool(passo_k[n] >= -peitoral_abaixo_mm) for n, k in enumerate(ks)}
    dm2 = _disco(musculo_mm + intercostal_mm, dy, dx)      # na altura do peitoral: mais os intercostais/serrátil

    def caixa(k: int) -> np.ndarray:
        if tira_musculo.get(k):
            return ndimage.binary_dilation(cx_[k], structure=dm2)
        return ndimage.binary_dilation(cx_[k], structure=dm) if dm is not None else cx_[k]

    cxs = {int(k): caixa(int(k)) for k in ks}
    # limite posterior (linha axilar): acompanha a borda posterior da mama da rede, corte a corte, `posterior_mm` à
    # frente dela; nos cortes das pontas (pouca mama) vale o do corte cheio mais próximo; suavizado em z
    # na ponta inferior a glândula afila mais depressa do que a faixa que se desenha: abaixo de 65% da maior área o
    # limite vai ficando para trás da borda da rede (até 16 mm), na proporção do que falta de área. Na ponta superior
    # (área < 75%) vale a borda do próprio corte, 3 mm à frente.
    yk = {int(k): float(y[np.nonzero(mama_ia[k])[0]].max()) for k in ks}
    frac = {int(k): float(areas[k] / areas[k_max]) for k in ks}
    acima = {int(k): bool((k - k_max) * (1 if z_cresce else -1) > 0) for k in ks}

    def borda(k: int) -> float:
        if acima[k]:
            return yk[k] + (posterior_mm - 3.0 if frac[k] < 0.75 else 0.0)
        return yk[k] + posterior_mm + min(16.0, -posterior_mm + 55.0 * max(0.0, 0.65 - frac[k]))

    bruto = np.array([borda(int(k)) for k in ks])
    nj = min(len(bruto), 3)
    liso = np.convolve(np.pad(bruto, nj // 2, mode="edge"), np.ones(nj) / nj, mode="valid")[:len(bruto)]
    frentes = {int(k): (y < liso[n] - posterior_mm)[:, None] for n, k in enumerate(ks)}
    k0, k1 = int(ks.min()), int(ks.max())
    for k in ks:
        cx_k = cxs[int(k)]
        frente = frentes[int(k)]
        limite = corpo[k] & ~cx_k & frente & lado_ok[None, :]
        # dentro dos limites entra tudo até a pele (`pele_mm` da superfície), a gordura e o que a rede marcou; o
        # músculo ligado à parede (peitoral, serrátil — até `peitoral_mm` dela) fica fora, mesmo se a rede o marcou
        prof = ndimage.distance_transform_edt(corpo[k], sampling=(dy, dx))
        raso = prof <= pele_mm
        gord = hu[k] < hu_musculo
        dist = ndimage.distance_transform_edt(~mama_ia[k], sampling=(dy, dx))
        # gordura: a que está colada na mama da rede, nas reentrâncias dela ou a pouca profundidade (a faixa entre a
        # pele e a parede fora da glândula); a gordura funda longe da rede (axila) não entra
        o = limite & (mama_ia[k] | raso | (gord & ((dist <= fundo_mm) | (prof <= faixa_mm) | _casco(mama_ia[k]))))
        if not tira_musculo[int(k)]:                       # abaixo do peitoral: a faixa inteira até as costelas
            o = limite.copy()
        # músculo = tecido não gorduroso em peça que encosta na parede (o peitoral nasce no esterno e nas
        # costelas); sai ele e tudo o que fica entre ele e a parede (a "sombra" dele vista da parede)
        dcx, (fj, fi) = ndimage.distance_transform_edt(~cx_k, sampling=(dy, dx), return_indices=True)
        mus = ndimage.binary_opening(limite & ~gord & ~raso, structure=_disco(1.0, dy, dx))
        lab, n = ndimage.label(mus)
        if n and tira_musculo[int(k)]:
            toca = np.unique(lab[(dcx <= 8.0) & mus])
            mus = np.isin(lab, toca[toca > 0]) & (dcx <= peitoral_mm)
            if mus.any():
                pe = fj * cx_k.shape[1] + fi                 # ponto da parede mais próximo de cada voxel
                alt = np.zeros(cx_k.size)
                np.maximum.at(alt, pe[mus], dcx[mus])        # até onde vai o músculo acima de cada ponto da parede
                # vale também para os lados ao longo da parede, caindo 0,3 mm por mm (até ~40 mm): sem frestas e sem
                # bolso fundo onde o músculo acaba
                rr = max(2, int(round(40.0 / min(dy, dx))))
                gy, gx = np.ogrid[-rr:rr + 1, -rr:rr + 1]
                cone = -0.3 * np.sqrt((gy * dy) ** 2 + (gx * dx) ** 2)
                cone[np.sqrt((gy * dy) ** 2 + (gx * dx) ** 2) > 40.0] = -1e6
                j0_, j1_ = max(0, int(pe[mus].min() // cx_k.shape[1]) - rr - 2), int(pe[mus].max() // cx_k.shape[1]) + rr + 3
                alt = alt.reshape(cx_k.shape)
                # o mesmo que a dilatação em tons de cinza de `alt` pelo cone, feita só a partir dos pontos da
                # parede que têm músculo (são poucos): cada um espalha a sua altura, caindo com a distância
                esp = np.zeros_like(alt)
                for js, is_ in zip(*np.nonzero(alt > 0)):
                    a0, a1 = max(js - rr, 0), min(js + rr + 1, alt.shape[0])
                    b0, b1 = max(is_ - rr, 0), min(is_ + rr + 1, alt.shape[1])
                    jan = esp[a0:a1, b0:b1]
                    np.maximum(jan, alt[js, is_] + cone[a0 - js + rr:a1 - js + rr, b0 - is_ + rr:b1 - is_ + rr], out=jan)
                alt = esp
                o &= ~(dcx <= alt[fj, fi])
        lab, n = ndimage.label(ndimage.binary_opening(o, structure=_disco(2.0, dy, dx)))
        if n > 1:                                          # a peça da mama: a que mais cobre a mama da rede
            cont = ndimage.sum(mama_ia[k], lab, range(1, n + 1))
            o = lab == (int(np.argmax(cont)) + 1)
        out[k] = o
    lab, n = ndimage.label(out[k0:k1 + 1])
    if n > 1:                                              # só o que está ligado à mama da rede
        ids = np.unique(lab[mama_ia[k0:k1 + 1]])
        out[k0:k1 + 1] = np.isin(lab, ids[ids > 0])
    d5, d3 = _disco(5.0, dy, dx), _disco(3.0, dy, dx)
    r5 = d5.shape[0] // 2 + 1

    def alisar():
        for k in range(k0, k1 + 1):                        # borda lisa: fecha as reentrâncias e tira as pontas
            if not out[k].any():
                continue
            f = ndimage.binary_closing(np.pad(out[k], r5), structure=d5)[r5:-r5, r5:-r5] & corpo[k]
            if k in cxs:
                f &= ~cxs[k]
            if k in frentes:
                f &= frentes[k] & lado_ok[None, :]
            a = ndimage.binary_opening(f, structure=d5)
            out[k] = _maior(ndimage.binary_fill_holes(a if a.any() else f))

    alisar()
    if k1 - k0 >= 4:                                       # sem degraus entre cortes: maioria de 5 cortes vizinhos
        rec = out[k0:k1 + 1].astype(np.uint8)
        ext = np.pad(rec, ((2, 2), (0, 0), (0, 0)), mode="edge")
        soma = ext[:-4] + ext[1:-3] + ext[2:-2] + ext[3:-1] + ext[4:]
        out[k0:k1 + 1] = soma >= 3
        alisar()
        ez = np.ones((5, 1, 1), bool)                      # entalhes e saliências de 1–2 cortes na direção z
        rec = np.pad(out[k0:k1 + 1], ((2, 2), (0, 0), (0, 0)), mode="edge")
        rec = ndimage.binary_opening(ndimage.binary_closing(rec, structure=ez), structure=ez)[2:-2]
        for q, k in enumerate(range(k0, k1 + 1)):
            if out[k].any():
                out[k] = _maior(rec[q] & corpo[k] & ~cxs[k]) if k in cxs else out[k]
    return out


def _casco(m2: np.ndarray) -> np.ndarray:
    """Casco convexo de uma máscara 2D (devolve a própria máscara quando não dá: poucos pontos, colineares).

    O casco sai dos extremos de cada linha (o casco deles é o da máscara) e é preenchido linha a linha pelo
    intervalo em que a reta da linha corta o polígono, bordas incluídas — o mesmo conjunto de pontos que a
    triangulação de todos os pontos dava, em milésimos do tempo."""
    jj, ii = np.nonzero(m2)
    if len(jj) < 4:
        return m2
    linhas = np.unique(jj)
    i_min = np.full(m2.shape[0], m2.shape[1], np.int64)
    i_max = np.full(m2.shape[0], -1, np.int64)
    np.minimum.at(i_min, jj, ii)
    np.maximum.at(i_max, jj, ii)
    pts = np.unique(np.concatenate([np.column_stack([linhas, i_min[linhas]]),
                                    np.column_stack([linhas, i_max[linhas]])]), axis=0).astype(float)
    if len(pts) < 3:
        return m2
    try:
        from scipy.spatial import ConvexHull
        v = pts[ConvexHull(pts).vertices]
    except Exception:  # noqa: BLE001  (colineares)
        return m2
    j0, j1 = int(v[:, 0].min()), int(v[:, 0].max())
    esq = np.full(j1 - j0 + 1, np.inf)
    dire = np.full(j1 - j0 + 1, -np.inf)
    for (ja, ia), (jb, ib) in zip(v, np.roll(v, -1, axis=0)):
        if ja == jb:
            n = int(ja) - j0
            esq[n] = min(esq[n], ia, ib)
            dire[n] = max(dire[n], ia, ib)
            continue
        ra, rb = (int(ja), int(jb)) if ja < jb else (int(jb), int(ja))
        r = np.arange(ra, rb + 1)
        xi = ia + (r - ja) / (jb - ja) * (ib - ia)
        esq[r - j0] = np.minimum(esq[r - j0], xi)
        dire[r - j0] = np.maximum(dire[r - j0], xi)
    out = m2.copy()
    col = np.arange(m2.shape[1])[None, :]
    a = np.ceil(esq - 1e-7)[:, None]
    b = np.floor(dire + 1e-7)[:, None]
    out[j0:j1 + 1] |= (col >= a) & (col <= b)
    return out


def _perto_de(m2: np.ndarray, r_mm: float, dy: float, dx: float) -> np.ndarray:
    """Dilatação por um disco de raio r_mm, pela distância (igual à morfológica com `_disco`, bem mais rápida
    com raios grandes)."""
    if not m2.any():
        return np.zeros_like(m2)
    return ndimage.distance_transform_edt(~m2, sampling=(dy, dx)) <= r_mm + 1e-9


def _miolo_de(m2: np.ndarray, r_mm: float, dy: float, dx: float) -> np.ndarray:
    """Erosão por um disco de raio r_mm, pela distância (fora da imagem conta como fundo)."""
    if not m2.any():
        return np.zeros_like(m2)
    return ndimage.distance_transform_edt(np.pad(m2, 1), sampling=(dy, dx))[1:-1, 1:-1] > r_mm + 1e-9


def _disco(r_mm: float, dy: float, dx: float) -> np.ndarray:
    ry, rx = max(1, int(round(r_mm / dy))), max(1, int(round(r_mm / dx)))
    yy, xx = np.ogrid[-ry:ry + 1, -rx:rx + 1]
    return (yy * dy) ** 2 + (xx * dx) ** 2 <= max(r_mm, min(dy, dx)) ** 2


def traqueia(m: np.ndarray, hu: np.ndarray, passo_mm: tuple, excluir: list | None = None, hu_ar: float = -500.0,
             alcance_mm: float = 14.0, parede_mm: float = 2.0, ate_carina: bool = True, z_cresce: bool = True,
             alargamento: float = 2.0) -> np.ndarray:
    """Traqueia como se desenha: a luz inteira em cada corte, mais a parede, até a carina. SRS-CON-048.

    A IA às vezes marca só parte da luz. Em cada corte que ela marcou, o contorno cresce pelo ar (HU < `hu_ar`) ligado
    à máscara, até `alcance_mm` dela, sem entrar nos pulmões (`excluir`); buracos preenchidos, uma peça por corte.
    Depois: `parede_mm` em volta (a parede da traqueia entra no contorno manual) e, com `ate_carina`, saem os cortes
    de baixo a partir de onde a luz se divide em dois brônquios ou dobra de largura (a rede segue pelos brônquios)."""
    if not m.any():
        return m
    _dz, dy, dx = (abs(float(v)) for v in passo_mm)
    fora = np.zeros_like(m)
    for e in excluir or []:
        if e is not None:
            fora |= e
    out = m.copy()
    ks = np.nonzero(m.any(axis=(1, 2)))[0]
    larg, pecas = {}, {}
    for k in ks:
        perto = ndimage.distance_transform_edt(~m[k], sampling=(dy, dx)) <= alcance_mm
        ar = (hu[k] < hu_ar) & perto & ~fora[k]
        lab, n = ndimage.label(ar | m[k])
        ids = np.unique(lab[m[k]])
        r = np.isin(lab, ids[ids > 0])
        # meio voxel de parede (efeito de volume parcial) e alisamento
        r = ndimage.binary_closing(np.pad(r, 3), structure=_disco(2.0, dy, dx))[3:-3, 3:-3] | r
        r = ndimage.binary_fill_holes(r) & ~fora[k]
        pecas[int(k)] = ndimage.label(ndimage.binary_opening(r, structure=_disco(1.5, dy, dx)))[1]
        out[k] = _maior(r)
        ii = np.nonzero(out[k].any(axis=0))[0]
        larg[int(k)] = (ii.max() - ii.min() + 1) * dx if len(ii) else 0.0
    if ate_carina and len(ks) >= 8:
        ordem = [int(k) for k in (ks[::-1] if z_cresce else ks)]            # de cima para baixo
        ref = float(np.median([larg[k] for k in ordem[:max(4, int(0.6 * len(ordem)))]]))
        for n, k in enumerate(ordem):
            if n >= len(ordem) // 2 and (pecas[k] >= 2 or larg[k] > alargamento * ref):
                for q in ordem[n:]:
                    out[q] = False
                break
    if parede_mm > 0:
        d = _disco(parede_mm, dy, dx)
        for k in np.nonzero(out.any(axis=(1, 2)))[0]:
            out[k] = ndimage.binary_dilation(out[k], structure=d) & ~fora[k]
    return out


def medula(m: np.ndarray, hu: np.ndarray, passo_mm: tuple, hu_osso: float = 250.0, fator_area: float = 1.5) -> np.ndarray:
    """Medula regular em todos os cortes. SRS-CON-049.

    Em cada corte: tira pontas finas (abertura de 1,5 mm), fica com a maior peça, fecha as reentrâncias (casco
    convexo) e não entra no osso (HU > `hu_osso`). Corte com área maior que `fator_area` × a mediana dos vizinhos
    (vazou para o forame ou para o corpo vertebral) é limitado à forma dos cortes vizinhos (+2 mm)."""
    if not m.any():
        return m
    _dz, dy, dx = (abs(float(v)) for v in passo_mm)
    ks = np.nonzero(m.any(axis=(1, 2)))[0]
    out = np.zeros_like(m)
    d15, d2 = _disco(1.5, dy, dx), _disco(2.0, dy, dx)
    for k in ks:
        a = ndimage.binary_opening(m[k], structure=d15)
        a = _maior(a if a.any() else m[k])
        a = _casco(a) & ~(hu[k] > hu_osso)
        out[k] = _maior(ndimage.binary_fill_holes(a)) if a.any() else m[k]
    areas = {int(k): float(out[k].sum()) for k in ks}
    final = out.copy()
    for n, k in enumerate(ks):
        viz = [int(q) for q in ks[max(0, n - 4):n + 5] if q != k]
        if len(viz) < 2:
            continue
        med = float(np.median([areas[q] for q in viz]))
        if med > 0 and areas[int(k)] > fator_area * med:
            perto = [q for q in viz if abs(q - k) <= 2 and areas[q] <= fator_area * med] or viz
            ref = np.zeros_like(out[k])
            for q in perto:
                ref |= out[q]
            lim = ndimage.binary_dilation(ref, structure=d2)
            a = out[k] & lim
            if a.any():
                final[k] = _maior(a)
    return final


def grandes_vasos(vasos: dict, coracao_m: np.ndarray | None, hu: np.ndarray, y: np.ndarray, z: np.ndarray,
                  passo_mm: tuple, excluir: list | None = None, hu_ar: float = -350.0, hu_osso: float = 250.0,
                  margem_mm: float = 3.0) -> np.ndarray:
    """Grandes vasos como uma peça só, do topo do coração ao fim dos vasos braquiocefálicos. SRS-CON-050.

    `vasos` = {classe: máscara} (aorta, cava superior, tronco e veias braquiocefálicas, esôfago para a referência).
    Em cada corte: casco convexo de (aorta ascendente e arco ∪ cava ∪ braquiocefálicos), mais `margem_mm`; o que foi
    acrescentado não entra em ar nem osso, e nada entra nos órgãos de `excluir` (traqueia, esôfago, medula) nem na
    aorta descendente. Alisado entre cortes; uma peça por corte."""
    aorta = vasos.get("aorta")
    forma = next(v for v in vasos.values() if v is not None).shape
    out = np.zeros(forma, bool)
    if aorta is None or not aorta.any():
        return out
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    z = np.asarray(z, float)
    tem_cor = coracao_m is not None and coracao_m.any()
    ref_y = _ref_posterior(vasos.get("esophagus"), coracao_m if tem_cor else aorta, y, forma[0])
    asc = _aorta_anterior(aorta, y, ref_y)
    base = asc.copy()
    for n in ("superior_vena_cava", "brachiocephalic_trunk", "brachiocephalic_vein_left", "brachiocephalic_vein_right"):
        if vasos.get(n) is not None:
            base |= vasos[n]
    sel = base.any(axis=(1, 2))                       # até onde vão os vasos braquiocefálicos
    if tem_cor:
        sel &= z > float(z[coracao_m.any(axis=(1, 2))].max())
    fora = aorta & ~asc
    for e in excluir or []:
        if e is not None:
            fora = fora | e
    d = _disco(margem_mm, dy, dx) if margem_mm > 0 else None
    for k in np.nonzero(sel)[0]:
        h = _casco(base[k])
        if d is not None:
            h = ndimage.binary_dilation(h, structure=d)
        novo = h & ~base[k] & ~((hu[k] < hu_ar) | (hu[k] > hu_osso))
        out[k] = (base[k] | novo) & ~fora[k] & ~(hu[k] < hu_ar)
    ks = np.nonzero(out.any(axis=(1, 2)))[0]
    if not len(ks):
        return out
    k0, k1 = int(ks.min()), int(ks.max())
    nz_ = max(1, int(round(4.0 / dz)))
    rec = out[k0:k1 + 1]
    f = ndimage.binary_closing(np.pad(rec, ((nz_, nz_), (0, 0), (0, 0)), mode="edge"),
                               structure=np.ones((2 * nz_ + 1, 1, 1), bool))[nz_:-nz_]
    f = (f | rec) & ~fora[k0:k1 + 1] & ~(hu[k0:k1 + 1] < hu_ar)
    d2 = _disco(2.0, dy, dx)
    for q in range(f.shape[0]):
        a = ndimage.binary_opening(f[q], structure=d2)
        f[q] = _maior(ndimage.binary_fill_holes(a if a.any() else f[q]) & ~fora[k0 + q])
    out[k0:k1 + 1] = f
    return out


def _aorta_anterior(aorta: np.ndarray, y: np.ndarray, ref_y: np.ndarray, folga_mm: float = 30.0) -> np.ndarray:
    """Parte da aorta que chega à frente da referência (esôfago) em cada corte: ascendente e arco. A descendente —
    peça que não passa de `folga_mm` à frente do esôfago — sai."""
    out = np.zeros_like(aorta)
    for k in np.nonzero(aorta.any(axis=(1, 2)))[0]:
        lab, n = ndimage.label(aorta[k])
        for q in range(1, n + 1):
            jj = np.nonzero(lab == q)[0]
            if float(np.min(y[jj])) < ref_y[k] - folga_mm:       # +y = posterior
                out[k] |= lab == q
    return out


def _ref_posterior(esofago, coracao_m, y, nz) -> np.ndarray:
    """y (mm) do esôfago em cada corte; onde não há esôfago, o do corte mais próximo; sem esôfago nenhum, 45 mm atrás
    do centro do coração."""
    ref = np.full(nz, np.nan)
    if esofago is not None and esofago.any():
        for k in np.nonzero(esofago.any(axis=(1, 2)))[0]:
            ref[k] = float(np.mean(y[np.nonzero(esofago[k])[0]]))
        ok = np.nonzero(~np.isnan(ref))[0]
        ref = np.interp(np.arange(nz), ok, ref[ok])
    else:
        ref[:] = float(np.mean(y[np.nonzero(coracao_m)[1]])) + 45.0
    return ref


def saco_pericardico(coracao_m: np.ndarray, hu: np.ndarray, y: np.ndarray, passo_mm: tuple, vasos: dict | None = None,
                     excluir: list | None = None, hu_ar: float = -350.0, hu_osso: float = 250.0,
                     pericardio_mm: float = 5.0) -> np.ndarray:
    """Coração como se desenha no planejamento: o saco pericárdico inteiro. SRS-CON-047.

    A rede marca as câmaras; quem contorna inclui a gordura pericárdica e a raiz dos grandes vasos (aorta ascendente,
    tronco pulmonar, cava). Em cada corte entre a base e o topo do coração da rede: casco convexo de (coração ∪
    aorta à frente do esôfago ∪ cava superior ∪ apêndice atrial), mais `pericardio_mm` de tecido em volta; o que foi
    acrescentado não entra em ar, osso nem nos órgãos de `excluir` (pulmões, esôfago, fígado, aorta descendente…). Depois alisa em z e preenche buracos."""
    if not coracao_m.any():
        return coracao_m
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    vasos = vasos or {}
    ks = np.nonzero(coracao_m.any(axis=(1, 2)))[0]
    k0, k1 = int(ks.min()), int(ks.max())
    base = coracao_m.copy()
    ref_y = _ref_posterior(vasos.get("esophagus"), coracao_m, y, coracao_m.shape[0])
    aorta = vasos.get("aorta")
    desc = None
    if aorta is not None and aorta.any():
        asc = _aorta_anterior(aorta, y, ref_y)
        base |= asc
        desc = aorta & ~asc
    for n in ("superior_vena_cava", "atrial_appendage_left"):
        if vasos.get(n) is not None:
            base |= vasos[n]
    fora = np.zeros_like(coracao_m)
    for e in list(excluir or []) + [desc]:
        if e is not None:
            fora |= e
    out = np.zeros_like(coracao_m)
    for k in range(k0, k1 + 1):
        if not base[k].any():
            continue
        h = _casco(base[k])
        novo = h & ~base[k] & ~((hu[k] < hu_ar) | (hu[k] > hu_osso))
        out[k] = (base[k] | novo) & ~fora[k] & ~(hu[k] < hu_ar)
        if pericardio_mm > 0 and out[k].any():           # gordura e folheto pericárdicos em volta das câmaras
            cresc = ndimage.binary_dilation(out[k], structure=_disco(pericardio_mm, dy, dx))
            out[k] |= cresc & ~fora[k] & ~((hu[k] < hu_ar) | (hu[k] > hu_osso))
    # alisa entre cortes (fechamento curto em z) sem crescer além das pontas, e uma peça só por corte
    j, i = np.nonzero(out.any(axis=0))
    j0, j1, i0, i1 = max(0, j.min() - 2), j.max() + 3, max(0, i.min() - 2), i.max() + 3
    rec = out[k0:k1 + 1, j0:j1, i0:i1]
    nz_ = max(1, int(round(4.0 / dz)))
    est = np.ones((2 * nz_ + 1, 1, 1), bool)
    f = ndimage.binary_closing(np.pad(rec, ((nz_, nz_), (0, 0), (0, 0)), mode="edge"), structure=est)[nz_:-nz_]
    f = (f | rec) & ~fora[k0:k1 + 1, j0:j1, i0:i1] & ~(hu[k0:k1 + 1, j0:j1, i0:i1] < hu_ar)
    d2 = _disco(3.0, dy, dx)
    for q in range(f.shape[0]):
        a = ndimage.binary_opening(f[q], structure=d2)
        f[q] = _maior(ndimage.binary_fill_holes(a if a.any() else f[q]))
    out[k0:k1 + 1, j0:j1, i0:i1] = f
    return out


def envelope_alcas(alcas: np.ndarray, passo_mm: tuple, fechar_mm: float = 12.0, hu: np.ndarray | None = None,
                   cavidade_mm: float = 28.0, hu_gordura: float = 0.0) -> np.ndarray:
    """Envelope das alças (delgado + duodeno + cólon), corte a corte (pouca memória). SRS-CON-042.

    Fechamento de `fechar_mm` (o espaço entre alças vizinhas) e buracos preenchidos. Com `hu`, a bolsa é a cavidade
    como se desenha: um segundo fechamento, de `cavidade_mm`, em que só entra o que é gordura ou gás (mesentério e
    omento entre as alças e até a parede) — músculo (psoas, parede), vasos e vísceras sólidas ficam fora."""
    from scipy import ndimage
    dy, dx = passo_mm[1], passo_mm[2]
    disco = _disco(fechar_mm, dy, dx)
    ry, rx = disco.shape[0] // 2, disco.shape[1] // 2
    grande = _disco(cavidade_mm, dy, dx) if hu is not None else None
    out = np.zeros_like(alcas)
    for k in np.nonzero(alcas.any(axis=(1, 2)))[0]:
        f = np.pad(alcas[k], ((ry, ry), (rx, rx)))
        f = ndimage.binary_fill_holes(ndimage.binary_closing(f, structure=disco)[ry:-ry, rx:-rx])
        if grande is not None:
            gy, gx = grande.shape[0] // 2, grande.shape[1] // 2
            g = ndimage.binary_closing(np.pad(f, ((gy, gy), (gx, gx))), structure=grande)[gy:-gy, gx:-gx]
            f = f | (g & (hu[k] < hu_gordura))
            f = ndimage.binary_opening(ndimage.binary_closing(np.pad(f, 6), structure=_disco(4.0, dy, dx)),
                                       structure=_disco(3.0, dy, dx))[6:-6, 6:-6] | alcas[k]
            f = ndimage.binary_fill_holes(f)
        out[k] = f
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
    for k in np.nonzero(m.any(axis=(1, 2)))[0]:           # lascas que sobram em volta do que foi excluído
        a = ndimage.binary_opening(m[k], iterations=2)
        if a.any():
            lab, n = ndimage.label(a)
            t = ndimage.sum(a, lab, range(1, n + 1))
            m[k] = ndimage.binary_dilation(np.isin(lab, [q + 1 for q in range(n) if t[q] >= 0.05 * t.max()]), iterations=2) & m[k]
    return m
