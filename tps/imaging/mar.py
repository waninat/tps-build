"""Redução de artefato metálico (MAR) na imagem de TC, sem os dados brutos do tomógrafo.

Método NMAR (Meyer et al., Med Phys 2010), corte a corte:

1. o metal é o que passa de um limiar de HU (mais a casca dele); ele é tirado da imagem (trocado pelo tecido em
   volta) e volta no fim;
2. a imagem sem o metal é reprojetada (sinograma de feixes paralelos) e o traço do metal, com 4 mm de folga, é
   marcado no sinograma;
3. monta-se uma imagem "prévia" sem artefato a partir de uma primeira correção por interpolação linear — ar em
   zero, tecido mole chapado, pulmão bem suavizado e osso com o valor dele; a prévia é refeita uma segunda vez a
   partir do resultado da primeira passada;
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
    """Filtro rampa em cada projeção. O filtro vem do núcleo de Ram-Lak no espaço (h[0] = 1/4, h[ímpar] = −1/(πn)²),
    não de |f| direto: assim o nível médio é reconstruído certo (com |f| a componente contínua é zerada e a imagem
    ganha um pedestal, que aqui viraria um desvio de HU no corte inteiro). Janela de Hann leve contra o ruído."""
    nd = p.shape[1]
    tam = int(2 ** np.ceil(np.log2(2 * nd)))
    h = np.zeros(tam)
    h[0] = 0.25
    impares = np.arange(1, tam // 2 + 1, 2)
    h[1:tam // 2 + 1:2] = -1.0 / (np.pi * impares) ** 2
    h[-1:tam // 2 - 1:-2] = -1.0 / (np.pi * impares[:len(h[-1:tam // 2 - 1:-2])]) ** 2
    rampa = np.fft.rfft(h).real
    f = np.fft.rfftfreq(tam)
    rampa = rampa * (0.8 + 0.2 * np.cos(np.pi * f / f.max()))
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


def corrigir_corte(hu: np.ndarray, metal: np.ndarray, px_mm: float = 1.0, traco_mm: float = 4.0,
                   passadas: int = 2, clarao_mm: float = 5.0, repeticoes: int = 3,
                   casca_min_hu: float | None = 1500.0) -> np.ndarray:
    """NMAR num corte [ny, nx] (HU), aplicado `repeticoes` vezes em cadeia (o resultado de uma vez é a entrada da
    seguinte). `metal`: máscara do metal no corte. Devolve o corte corrigido (HU, float32).

    Por que repetir: a correção é feita reprojetando a IMAGEM, e o artefato reprojetado não fica todo dentro do
    traço do metal — uns 3 % vazam para fora (filtro, interpolação, número de ângulos) e voltam como rajadas finas
    e manchas escuras coladas no metal. Cada repetição tira a maior parte do que sobrou: num corte simulado com
    ruído no traço o erro médio foi 23 → 16 → 13 HU em 1, 2 e 3 vezes; no caso real foi o que limpou os cortes em
    que a porta aparece inteira. Com mais de 3 o ganho é pequeno e começa a aparecer um disco liso em volta do
    metal.
    """
    saida = hu.astype(np.float32)
    if not metal.any():
        return saida
    orig = saida
    casca = _com_a_casca(orig, metal, max(float(px_mm), 0.2))
    # `casca_min_hu`: da casca achada, só conta como metal o que passa desse valor na imagem original (metal mais
    # fino e nítido; o resto da parede em média de volume é tratado como tecido). Escolha do usuário em 28/12,
    # comparando lado a lado com None (casca inteira) e 1200: 1500 é a mais parecida com a forma real da peça.
    metal = casca if casca_min_hu is None else metal | (casca & (orig >= float(casca_min_hu)))
    for _ in range(max(1, int(repeticoes))):
        saida = _corrigir_uma_vez(saida, metal, px_mm, traco_mm, passadas, clarao_mm)
    saida = _desconfiar_do_que_mudou_muito(orig, saida, metal, max(float(px_mm), 0.2))
    return _definir_bordas_do_metal(orig, saida, metal)


def _definir_bordas_do_metal(orig: np.ndarray, saida: np.ndarray, metal: np.ndarray, sigma: float = 0.7,
                             de: float = 0.32, ate: float = 0.72) -> np.ndarray:
    """Acabamento do contorno do metal. A máscara vem de limiar numa imagem cheia de artefato e sai com rebarbas,
    dentes e degraus; devolvida crua, o metal fica com a borda serrilhada e mal definida.

    1. Forma regularizada: sai o pixel de metal com menos de 2 vizinhos de metal (rebarba) e entra o pixel de fora
       com 5 ou mais vizinhos de metal (dente).
    2. Borda em média de volume: a forma é suavizada (gaussiana de `sigma` pixels) e vira a fração de metal de
       cada pixel; o valor é tecido + fração × (metal − tecido), como numa TC sem artefato. O miolo do metal fica
       com o valor original; o tecido por baixo vem da média do tecido mole em volta.
    """
    viz = ndimage.convolve(metal.astype(np.int16), np.ones((3, 3), np.int16), mode="constant") - metal
    forma = (metal & (viz >= 2)) | (~metal & (viz >= 5))
    tudo = forma | metal
    if not forma.any():
        return saida
    mole = ~tudo & (saida > -300.0) & (saida < 300.0)
    den = ndimage.gaussian_filter(mole.astype(np.float32), 3.0)
    num = ndimage.gaussian_filter(np.where(mole, saida, 0.0).astype(np.float32), 3.0)
    fundo = saida.copy()
    troca = tudo & (den > 0.02)
    fundo[troca] = num[troca] / den[troca]
    miolo = forma & metal
    dm = ndimage.gaussian_filter(miolo.astype(np.float32), 1.5)
    nm = ndimage.gaussian_filter(np.where(miolo, orig, 0.0).astype(np.float32), 1.5)
    v_metal = np.maximum(np.where(dm > 0.02, nm / np.maximum(dm, 0.02), 3000.0), 2000.0)
    s = np.clip((ndimage.gaussian_filter(forma.astype(np.float32), sigma) - de) / (ate - de), 0.0, 1.0)
    s = s * s * (3.0 - 2.0 * s)
    out = saida.copy()
    z = ndimage.binary_dilation(tudo, iterations=3)
    out[z] = fundo[z] + (v_metal[z] - fundo[z]) * s[z]
    cheio = miolo & (s >= 0.999)
    out[cheio] = orig[cheio]
    return out


def _desconfiar_do_que_mudou_muito(orig: np.ndarray, saida: np.ndarray, metal: np.ndarray, px: float,
                                   escala_hu: float = 220.0) -> np.ndarray:
    """Acabamento: no tecido mole, onde a correção mexeu muito o resultado é menos confiável — ali o sinal
    original era quase só artefato (clarão de centenas de HU, faixa preta) e sobra um erro de dezenas de HU,
    que aparece como mancha mais escura ou mais clara que o tecido em volta.

    Cada voxel de tecido mole recebe uma confiança w = exp(−(mudança/220 HU)²) e passa a valer
    w·(valor corrigido) + (1 − w)·(média do tecido mole confiável em volta). A média é procurada em 4, depois 8,
    depois 16 mm. Onde a correção mexeu pouco (w ≈ 1) nada muda; osso, pulmão, ar e metal não entram.
    """
    g = ndimage.median_filter(saida, size=5)
    mole = (g > -300.0) & (g < 250.0) & ~metal
    if not mole.any():
        return saida
    mudou = np.abs(saida - orig)
    # ilhota clara pequena onde a correção mexeu muito é resto de rajada, não osso (osso é maior ou mexeu pouco)
    rot, nr = ndimage.label((g >= 250.0) & ~metal)
    if nr:
        idx = np.arange(1, nr + 1)
        resto = np.zeros(nr + 1, bool)
        resto[1:] = (ndimage.sum(rot > 0, rot, idx) * px * px < 60.0) & (ndimage.mean(mudou, rot, idx) > 250.0)
        mole |= resto[rot]
    w = np.exp(-(mudou / escala_hu) ** 2).astype(np.float32)
    peso = w * mole
    est = np.zeros_like(saida)
    tem = np.zeros(saida.shape, bool)
    for sigma_mm in (16.0, 8.0, 4.0):                    # a mais fina que tiver vizinho confiável ganha
        sg = sigma_mm / px
        den = ndimage.gaussian_filter(peso, sg)
        num = ndimage.gaussian_filter(saida * peso, sg)
        ok = den > 0.15
        est[ok] = num[ok] / den[ok]
        tem |= ok
    alvo = mole & tem
    out = saida.copy()
    out[alvo] = w[alvo] * saida[alvo] + (1.0 - w[alvo]) * est[alvo]
    return out


def _com_a_casca(hu: np.ndarray, metal: np.ndarray, px: float, piso_hu: float = 450.0, crista_hu: float = 180.0,
                 alcance_mm: float = 12.0, largura_mm: float = 3.0, tangente: float = 0.7,
                 beirada_hu: float = 1200.0) -> np.ndarray:
    """Junta ao metal a casca fina dele que a média de volume deixa abaixo do limiar (a cúpula de uma porta, a
    parede de uma prótese oca): sem isso ela era tratada como clarão e saía cinza.

    Entra o que é crista fina na imagem original (passa de `crista_hu` acima da abertura morfológica de
    `largura_mm`), está acima de `piso_hu`, a até `alcance_mm` de uma parte fina do metal, ligado a ela, e CONTORNA o metal — a
    normal da crista aponta para o centro do metal. As cristas radiais são rajadas do artefato e ficam de fora.
    Só as partes finas do metal crescem; metal maciço fica como está.
    """
    im = hu.astype(np.float32)
    r = max(2, int(round(largura_mm / px)))
    disco = np.hypot(*np.mgrid[-r:r + 1, -r:r + 1]) <= r
    crista = im - ndimage.grey_opening(im, footprint=disco)
    g = ndimage.gaussian_filter(im, 1.2)
    hyy = ndimage.sobel(ndimage.sobel(g, 0), 0)
    hxx = ndimage.sobel(ndimage.sobel(g, 1), 1)
    hxy = ndimage.sobel(ndimage.sobel(g, 0), 1)
    ang = 0.5 * np.arctan2(2.0 * hxy, hxx - hyy)
    cy, cx = ndimage.center_of_mass(metal)
    yy, xx = np.indices(im.shape)
    ry, rx = yy - cy, xx - cx
    alinhada = np.abs(-np.sin(ang) * rx + np.cos(ang) * ry) / (np.hypot(ry, rx) + 1e-6)
    # Só cresce a partir das partes FINAS do metal (até uns 4 px de largura) e longe das partes maciças: em volta
    # de um metal maciço a "crista" é só a borda borrada dele com o clarão, e juntá-la piorava a correção.
    d2 = np.hypot(*np.mgrid[-2:3, -2:3]) <= 2
    macico = ndimage.binary_opening(metal, structure=d2)
    fino = metal & ~macico
    rf_, nf = ndimage.label(fino, structure=np.ones((3, 3)))
    if nf:                                         # rebarba de poucos pixels num metal maciço não é casca
        tam = ndimage.sum(fino, rf_, np.arange(1, nf + 1))
        fino = np.isin(rf_, 1 + np.nonzero(tam >= 8)[0])
    if not fino.any():
        return metal
    longe_do_macico = ~ndimage.binary_dilation(macico, iterations=3)
    perto = ndimage.distance_transform_edt(~fino) <= alcance_mm / px
    cand = ((crista >= crista_hu) & (im >= piso_hu) & perto & (alinhada >= tangente) & longe_do_macico) | fino
    rot, _ = ndimage.label(cand, structure=np.ones((3, 3)))
    casca = np.isin(rot, np.unique(rot[fino])) & (rot > 0)
    # mais 1 pixel de beirada da casca, só onde a imagem passa de `beirada_hu` (mais da metade do voxel é metal).
    # Com a beirada no piso de 450 HU os arcos engordavam e se fundiam: o metal perdia o contorno.
    casca |= ndimage.binary_dilation(casca, structure=np.ones((3, 3))) & (im >= beirada_hu) & longe_do_macico
    return metal | casca


def _corrigir_uma_vez(hu: np.ndarray, metal: np.ndarray, px_mm: float = 1.0, traco_mm: float = 4.0,
                      passadas: int = 2, clarao_mm: float = 5.0) -> np.ndarray:
    """Uma aplicação do NMAR num corte.

    Ajustado num caso real (porta metálica de expansor de mama, TC de 0,98 mm): o que mais pesou foi a largura do
    traço — com o traço só do tamanho do metal sobravam riscos claros atravessando o coração; com 4 mm de folga
    (o clarão em volta do metal também está corrompido) eles somem — e a prévia em classes chapadas feita em
    duas passadas (a segunda parte do resultado da primeira, que já tem bem menos risco que a interpolação linear).
    Nos cortes com dois pedaços de metal (cúpula e ímã) ainda ficava um borrão claro entre eles e agulhas em volta:
    o traço passou a cobrir também o clarão e o vão entre os pedaços, e a região colada no metal é acabada com
    piso e mediana (ver o fim da função).
    """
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
    px = max(float(px_mm), 0.2)
    # O metal sai da imagem antes de reprojetar (troca-se pelo tecido em volta) e volta no fim. Assim a diferença
    # que é reconstruída contém só o artefato, e não o próprio metal — reconstruir a retirada de um objeto tão
    # denso espalhava ondulações de dezenas de HU pelo corte inteiro.
    borda = ndimage.binary_dilation(met, iterations=5) & ~ndimage.binary_dilation(met, iterations=2)
    viz = mu[borda & (mu > 0.5) & (mu < 1.4)]
    base = mu.copy()
    base[met] = float(np.median(viz)) if viz.size else 1.0
    p = _radon(base, cos, sen, nd)
    # Região cujo traço é trocado no sinograma: o metal com folga, mais o clarão colado nele (o que passa de
    # 300 HU a até 5 mm do metal e está ligado a ele), mais o vão entre pedaços de metal próximos — é entre dois
    # metais que os raios saem mais errados, e sem isso ficava um borrão claro entre a cúpula e o ímã da porta.
    larga = ndimage.binary_dilation(met, iterations=max(1, int(round(traco_mm / px))))
    suave = ndimage.gaussian_filter(mu, 1.0)
    cand = ((suave > 1.3) & ndimage.binary_dilation(met, iterations=max(2, int(round(clarao_mm / px))))) | larga
    rot, _ = ndimage.label(cand)
    regiao = (np.isin(rot, np.unique(rot[met])) & (rot > 0)) | larga
    f = max(4, int(round(8.0 / px)))
    vao = ndimage.binary_closing(np.pad(met, f + 4), iterations=f)[f + 4:-(f + 4), f + 4:-(f + 4)]
    regiao |= vao
    regiao = ndimage.binary_dilation(regiao, iterations=1)
    colado = larga | ndimage.binary_dilation(vao, iterations=1)        # onde não há informação que preste
    nao_osso = ndimage.binary_dilation(met, iterations=1) | vao       # na prévia, o que é claro aqui não é osso
    clarao = regiao & ~met & (suave > 1.3)
    traco = _radon(regiao.astype(np.float32), cos, sen, nd) > 0.05
    # 1ª aproximação: interpolação linear simples, só para montar a prévia
    p_li = _interpolar_traco(p, traco)
    fonte = base + _retroprojetar(_filtrar(p_li - p), cos, sen, n)
    p_cor = p_li
    rf = max(2, int(round(12.0 / px)))
    disco = np.hypot(*np.mgrid[-rf:rf + 1, -rf:rf + 1]) <= rf
    perto = ndimage.distance_transform_edt(~met) <= 40.0 / px
    eps = 20.0                                          # raio com pouco caminho na prévia: não dá para normalizar
    for _ in range(max(1, int(passadas))):
        # Prévia em classes, com as BORDAS NÍTIDAS: fora do corpo = 0, tecido mole = 1 (chapado), pulmão/gás com
        # o valor dele bem suavizado (só por dentro), osso com o valor dele.
        # As bordas nítidas importam para os raios que passam pelo metal e correm rente à pele ou à parede do
        # tórax: com a pele borrada na prévia (era classificada como "pulmão" e suavizada em 6 mm) a correção
        # borrava a pele de verdade ao longo desses raios — escurecia o tecido logo abaixo e clareava o ar logo
        # acima, a faixa preta que ficava atravessando a mama do outro lado.
        s = ndimage.gaussian_filter(fonte, 2.0 / px)
        s2 = ndimage.median_filter(s, size=5)
        fino = ndimage.gaussian_filter(fonte, 1.0)
        rot, _ = ndimage.label(fino < 0.5)
        nas_bordas = np.unique(np.concatenate([rot[0], rot[-1], rot[:, 0], rot[:, -1]]))
        fora = np.isin(rot, nas_bordas[nas_bordas > 0])              # ar ligado à borda da imagem
        # Perto do metal, o que parece ar ou pulmão mas está num vão estreito (até 24 mm) entre tecido mole é
        # faixa escura do artefato, não anatomia: na prévia vira tecido. O pulmão de verdade é largo demais.
        mole = s2 >= 0.80
        fech = ndimage.binary_closing(np.pad(mole, rf + 2), structure=disco)[rf + 2:-(rf + 2), rf + 2:-(rf + 2)]
        vao_escuro = fech & ~mole & perto
        fora &= ~vao_escuro
        # Por dentro do corpo, região escura (abaixo de −400 HU) só é pulmão/gás se tiver ar de verdade (mais de
        # 3 % abaixo de −700 HU); faixa escura sem ar nenhum é artefato e fica como tecido.
        esc = ~fora & (fino < 0.6) & ~vao_escuro
        rot, nr = ndimage.label(esc)
        gas = np.zeros_like(esc)
        if nr:
            idx = np.arange(1, nr + 1)
            com_ar = np.zeros(nr + 1, bool)
            com_ar[1:] = ndimage.sum(s2 < 0.3, rot, idx) > 0.03 * ndimage.sum(esc, rot, idx)
            gas = com_ar[rot]
        sg = 6.0 / px
        v_gas = ndimage.gaussian_filter(np.clip(fonte, 0.0, 1.0) * gas, sg) \
            / np.maximum(ndimage.gaussian_filter(gas.astype(np.float32), sg), 1e-3)
        previa = np.where(fora, 0.0, np.where(gas, v_gas, 1.0)).astype(np.float32)
        osso = (s2 > 1.22) & ~nao_osso
        previa[osso] = s[osso]
        previa = ndimage.gaussian_filter(previa, 0.8)
        pp = _radon(previa, cos, sen, nd)
        ok = pp > eps
        norm = np.where(ok, p / np.maximum(pp, eps), 1.0).astype(np.float32)
        norm_i = _interpolar_traco(norm, traco)
        p_cor = np.where(traco, np.where(ok, norm_i * pp, p_li), p).astype(np.float32)
        fonte = base + _retroprojetar(_filtrar(p_cor - p), cos, sen, n)
    # a correção (em HU) é somada à imagem original: onde não há o que corrigir, o voxel fica exatamente como era
    # (inclusive o ar abaixo de −1000 HU e o preenchimento de fora do campo de reconstrução)
    delta = (fonte - base)[oy:oy + ny, ox:ox + nx] * 1000.0
    orig = hu.astype(np.float32)
    saida = orig + delta
    # Colado no metal não há informação que preste. Duas regras para não deixar lixo ali:
    # - o que era clarão não pode virar buraco: fica no mínimo 150 HU abaixo do tecido em volta;
    # - mediana 5×5 na região trocada (menos o metal e o que continua acima de 1000 HU — casca de metal em volume
    #   parcial), que tira as agulhas claras e escuras que saem do metal.
    reg = colado[oy:oy + ny, ox:ox + nx]
    cl = clarao[oy:oy + ny, ox:ox + nx]
    # tecido em volta medido na imagem JÁ corrigida (na original o anel em volta do metal é clarão e puxa para cima)
    anel = ndimage.binary_dilation(regiao, iterations=max(3, int(round(5.0 / px)))) & ~regiao
    va = saida[anel[oy:oy + ny, ox:ox + nx] & (saida > -300.0) & (saida < 300.0)]
    tec = float(np.median(va)) if va.size else 0.0
    saida[cl] = np.maximum(saida[cl], tec - 150.0)
    tmp = saida.copy()
    tmp[metal] = tec
    med = ndimage.median_filter(tmp, size=max(3, 2 * int(round(2.5 / px)) + 1))
    zona = reg & ~metal & (saida < 1000.0)
    saida[zona] = med[zona]
    saida[metal] = orig[metal]
    return np.clip(saida, min(float(orig.min()), -1000.0), None).astype(np.float32)


def _metal_do_corte(im: np.ndarray, limiar_hu: float, minimo_px: int, crescer_px: int = 4) -> np.ndarray:
    """Metal num corte: o núcleo acima do limiar, crescido até 80 % do limiar a no máximo `crescer_px` dele (a
    casca do metal, que a média de volume deixa abaixo do limiar). Sai o que encosta na borda do campo de
    reconstrução: ali o brilho é do truncamento (braço fora do campo), não de metal."""
    nucleo = im >= limiar_hu
    if not nucleo.any():
        return nucleo
    perto = ndimage.binary_dilation(nucleo, iterations=crescer_px)
    rot, _ = ndimage.label((im >= 0.8 * limiar_hu) & perto)
    m = np.isin(rot, np.unique(rot[nucleo])) & (rot > 0)
    ny, nx = im.shape
    yy, xx = np.ogrid[:ny, :nx]
    r = np.hypot(yy - (ny - 1) / 2, xx - (nx - 1) / 2)
    rot, n = ndimage.label(m)
    for i in range(1, n + 1):
        c = rot == i
        if c.sum() < minimo_px or r[c].max() > 0.94 * min(ny, nx) / 2:
            m[c] = False
    return m


def mascara_do_metal(hu: np.ndarray, limiar_hu: float = 2500.0, minimo_px: int = 4) -> np.ndarray:
    """Metal no volume [nz, ny, nx], corte a corte (ver `_metal_do_corte`)."""
    m = np.zeros(hu.shape, bool)
    for k in np.nonzero((hu >= float(limiar_hu)).any(axis=(1, 2)))[0]:
        m[k] = _metal_do_corte(hu[k], float(limiar_hu), minimo_px)
    return m


def grupos_de_metal(metal: np.ndarray, folga: int = 3) -> list[dict]:
    """Regiões da TC com metal, ao longo de z: cortes seguidos (ou separados por até `folga` cortes sem metal).
    Cada uma: {"de", "ate", "cortes": [índices], "voxels"} — quem usa escolhe quais corrigir (o brilho de coroas e
    esmalte dos dentes passa do limiar como se fosse metal, e corrigir ali costuma piorar a imagem)."""
    ks = [int(k) for k in np.nonzero(metal.any(axis=(1, 2)))[0]]
    grupos: list[list[int]] = []
    for k in ks:
        if grupos and k - grupos[-1][-1] <= folga + 1:
            grupos[-1].append(k)
        else:
            grupos.append([k])
    return [{"de": g[0], "ate": g[-1], "cortes": g, "voxels": int(metal[g].sum())} for g in grupos]


def corrigir_volume(hu: np.ndarray, limiar_hu: float = 2500.0, cortes: list[int] | None = None,
                    progresso=None, px_mm: float = 1.0) -> tuple[np.ndarray, list[int]]:
    """Aplica o NMAR aos cortes que têm metal (ou, deles, aos pedidos). Devolve (volume corrigido, índices mexidos)."""
    metal = mascara_do_metal(hu, limiar_hu)
    com = [k for k in range(hu.shape[0]) if metal[k].any()]
    if cortes is not None:
        quero = set(int(c) for c in cortes)
        com = [k for k in com if k in quero]
    out = hu.copy()
    inteiro = np.issubdtype(hu.dtype, np.integer)
    for n, k in enumerate(com):
        c = corrigir_corte(hu[k], metal[k], px_mm=px_mm)
        out[k] = np.rint(c).astype(hu.dtype) if inteiro else c.astype(hu.dtype)
        if progresso:
            progresso(n + 1, len(com))
    return out, com
