"""Pós-processamento de contornos: suavizar preservando o volume, preencher, ilhas. SRS-CNT-020."""
import numpy as np
import pytest

from tps import fantoma, paths
from tps.planejamento import suavizacao as S


def test_suavizar_preserva_volume_e_tira_degraus():
    passo = (3.0, 1.0, 1.0)
    z, y, x = np.mgrid[0:20, 0:80, 0:80]
    m = ((x - 40) ** 2 + (y - 40) ** 2 <= 20 ** 2) & (z > 3) & (z < 16)
    m = np.repeat(np.repeat(m[:, ::4, ::4], 4, axis=1), 4, axis=2)   # degraus de 4 mm (como a IA em grade grossa)
    campo, nivel = S.campo_suave(m, passo, 2.0)
    v = (campo >= nivel).sum()
    assert v == pytest.approx(m.sum(), rel=0.02)
    pol = S.poligonos(campo[10], nivel, np.arange(80.0), np.arange(80.0), 0.0)
    assert len(pol) == 1                                     # um contorno liso, sem ilhas do ruído
    p = pol[0][:, :2]
    c = p.mean(axis=0)
    r = np.hypot(p[:, 0] - c[0], p[:, 1] - c[1])
    assert r.std() < 1.0                                     # quase um círculo


def test_preencher_e_ilhas():
    m = np.zeros((5, 30, 30), bool)
    m[1:4, 5:20, 5:20] = True
    m[2, 10:14, 10:14] = False                               # buraco
    m[2, 25, 25] = True                                      # ilha
    out = S.remover_ilhas(S.preencher(m), 0.01, 0.001)
    assert out[2, 11, 11] and not out[2, 25, 25]


def test_pos_processamento_na_sessao(tmp_path):
    paths.set_home(tmp_path / "h")
    paths.ensure_home()
    caso = tmp_path / "f"
    fantoma.gerar_exportacao(caso, calcular_dose=False)
    from tps.app.sessao import Sessao
    s = Sessao()
    s.carregar_ct(caso)
    cx, cy, cz = s.ct.axes()
    Z, Y, X = np.meshgrid(cz, cy, cx, indexing="ij")
    vol = (np.abs(X) < 30) & (np.abs(Y - 100) < 25) & (np.abs(Z) < 20)
    vol &= ~((np.abs(X) < 5) & (np.abs(Y - 100) < 5))         # buraco no meio
    nome = s._estrutura_de_volume("CAIXA", "ORGAN", (255, 0, 0), vol)
    v0 = s.estruturas[nome].mascara.sum()
    r = s.pos_processar_contorno(nome, suavizar_mm=3, preencher=True, ilhas_cc=0.5)
    assert r["volume_cc"] == pytest.approx(r["volume_antes_cc"], rel=0.15)
    assert s.estruturas[nome].mascara.sum() > 0.9 * v0
    s.desfazer_contorno()
    assert s.estruturas[nome].mascara.sum() == v0


def test_envelope_das_alcas_preenche_entre_alcas():
    import numpy as np
    from tps.ia.posprocessamento import envelope_alcas
    m = np.zeros((3, 80, 80), bool)
    yy, xx = np.mgrid[:80, :80]
    for cy, cx in ((30, 30), (30, 50), (50, 30), (50, 50)):          # quatro "alças" separadas por 8 mm
        m[1] |= (yy - cy) ** 2 + (xx - cx) ** 2 <= 36
    e = envelope_alcas(m, (3.0, 1.0, 1.0), fechar_mm=12.0)
    assert e[1, 40, 40] and e[1, 30, 40] and not e[0].any()          # o espaço entre as alças entra na bolsa
    assert e[1].sum() > 1.5 * m[1].sum() and not e[1, 5, 5]


def test_mamas_um_corte_no_vale_e_contorno_ate_a_pele():
    """Classe única "breast" da IA → mama E e D: corpo assimétrico não corta a ponta de uma mama; pedaços soltos se
    juntam; o contorno vai até a pele. SRS-CON-046."""
    from scipy import ndimage

    from tps.ia.posprocessamento import lado, mamas
    x = np.arange(-200, 201, 2.0)
    y = np.arange(-150, 151, 2.0)
    z = np.arange(0, 60, 3.0)
    Z, Y, X = np.meshgrid(z, y, x, indexing="ij")
    tronco = (X / 150) ** 2 + (Y / 100) ** 2 <= 1
    md = ((X + 70) / 65) ** 2 + ((Y + 95) / 55) ** 2 <= 1          # mama direita (−x), anterior (−y)
    me = ((X - 80) / 55) ** 2 + ((Y + 95) / 45) ** 2 <= 1
    braco = ((X - 185) / 30) ** 2 + (Y / 40) ** 2 <= 1             # só um braço ao lado: corpo assimétrico
    corpo = tronco | md | me | braco
    pele = ndimage.distance_transform_edt(corpo, sampling=(3.0, 2.0, 2.0))
    ia = (md | me) & ~tronco & (pele > 5.0)                        # a IA para a 5 mm da pele
    ia &= ~((np.abs(X + 30) < 3) & md)                             # sulco que divide a mama direita
    antes_e, antes_d = lado(ia, corpo, x, True), lado(ia, corpo, x, False)
    e, d = mamas(ia, corpo, x, (3.0, 2.0, 2.0))
    k = 10
    assert ndimage.label(d[k])[1] == 1 and ndimage.label(e[k])[1] == 1          # cada mama é uma peça só
    assert not (e & d).any() and d[:, :, x > 10].sum() == 0 and e[:, :, x < 0].sum() == 0
    alvo_d, alvo_e = md & ~tronco, me & ~tronco
    for m_, alvo, antes in ((d, alvo_d, antes_d), (e, alvo_e, antes_e)):
        assert (m_ & ~corpo).sum() == 0
        assert pele[m_].min() <= 2.1                                # chega à pele (antes: > 5 mm)
        assert (m_ & alvo).sum() / alvo.sum() > 0.93                # cobre a mama inteira, com a casca e o sulco
        assert (m_ & ~alvo).sum() / alvo.sum() < 0.12               # sem se espalhar pelo tronco
    assert (antes_d & alvo_d).sum() < 0.9 * (d & alvo_d).sum()      # o método antigo perdia a casca e a ponta
    assert ndimage.label(antes_d[k])[1] > 1                         # e deixava a mama direita dividida


def test_coracao_uma_peca_so_sem_entrar_no_pulmao():
    """Coração da IA com reentrâncias e um pedaço solto → uma peça só por corte, englobando a área cardíaca, sem
    entrar no pulmão nem no esôfago. SRS-CON-047."""
    from scipy import ndimage

    from tps.ia.posprocessamento import coracao
    x = np.arange(-100, 101, 2.0)
    z = np.arange(0, 120, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    real = ((X / 55) ** 2 + (Y / 45) ** 2 + ((Z - 60) / 45) ** 2) <= 1          # a área cardíaca
    hu = np.where(real, 40.0, -800.0).astype(np.float32)                         # pulmão em volta
    eso = ((X - 10) ** 2 + (Y - 52) ** 2 <= 8 ** 2)                              # esôfago encostado atrás
    hu[eso] = 30.0
    hu[(np.abs(X) < 20) & (Y > 44) & ~eso] = 40.0                                # mediastino posterior (não é pulmão)
    ia = real.copy()
    ia &= ~(np.abs(X + 20) < 4)                                                # sulco: separa um pedaço (átrio)
    ia &= ~(((X - 30) ** 2 + (Y - 25) ** 2 <= 10 ** 2))                          # reentrância junto a um vaso
    ia[20] &= X[20] > 0                                                           # um corte com metade faltando
    k = 20
    assert ndimage.label(ia[k + 2])[1] >= 2
    c = coracao(ia, hu, (3.0, 2.0, 2.0), [eso])
    for kk in np.nonzero(c.any(axis=(1, 2)))[0]:
        assert ndimage.label(c[kk])[1] == 1                                      # uma peça por corte
    assert (c & real).sum() / real.sum() > 0.97                                  # engloba a área toda
    assert not (c & (hu < -350)).any() and not (c & eso).any()                   # nem pulmão nem esôfago
    assert (c & ~real).sum() / real.sum() < 0.03
    assert set(np.nonzero(c.any(axis=(1, 2)))[0]) <= set(np.nonzero(ia.any(axis=(1, 2)))[0])   # não cresce em z


def test_traqueia_luz_inteira_sem_entrar_no_pulmao():
    """IA marcou só parte da luz em alguns cortes → o contorno pega a luz toda, sem vazar para o pulmão. SRS-CON-048."""
    from scipy import ndimage

    from tps.ia.posprocessamento import traqueia
    x = np.arange(-60, 61, 1.0)
    z = np.arange(0, 30, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    luz = X ** 2 + Y ** 2 <= 9 ** 2
    pulmao = (X - 35) ** 2 + Y ** 2 <= 18 ** 2
    hu = np.where(luz | pulmao, -900.0, 40.0).astype(np.float32)
    hu[(np.abs(Y) < 2) & (X > 0) & (X < 20)] = -900.0               # um brônquio liga a luz ao pulmão
    ia = luz.copy()
    ia[3] &= Y[3] < -2                                               # corte parcial: só a parte anterior
    ia[6] &= (X[6] ** 2 + Y[6] ** 2 <= 4 ** 2)
    t = traqueia(ia, hu, (3.0, 1.0, 1.0), [pulmao], parede_mm=0.0)
    for k in (3, 6):
        assert (t[k] & luz[k]).sum() / luz[k].sum() > 0.98
        assert ndimage.label(t[k])[1] == 1
    assert not (t & pulmao).any()
    assert (t & ~luz).sum() / luz.sum() < 0.15                       # o brônquio entra só até o alcance
    tp = traqueia(ia, hu, (3.0, 1.0, 1.0), [pulmao])                 # com a parede (2 mm), como se desenha
    assert 1.3 < tp[1].sum() / luz[1].sum() < 1.7 and not (tp & pulmao).any()


def test_traqueia_para_na_carina():
    """A rede segue pelos brônquios; o contorno termina onde a luz se divide em duas. SRS-CON-048."""
    from tps.ia.posprocessamento import traqueia
    x = np.arange(-60, 61, 1.0)
    z = np.arange(0, 90, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    tronco = (X ** 2 + Y ** 2 <= 9 ** 2) & (Z >= 30)
    bronq = (((X - 14) ** 2 + Y ** 2 <= 6 ** 2) | ((X + 14) ** 2 + Y ** 2 <= 6 ** 2)) & (Z < 30)
    luz = tronco | bronq
    hu = np.where(luz, -900.0, 40.0).astype(np.float32)
    t = traqueia(luz, hu, (3.0, 1.0, 1.0), [], z_cresce=True)
    ks = np.nonzero(t.any(axis=(1, 2)))[0]
    assert z[ks].min() == 30 and z[ks].max() == z.max()


def test_medula_regular_em_todos_os_cortes():
    """Corte com ponta fina, reentrância ou vazamento → contorno redondo, do tamanho dos vizinhos, fora do osso. SRS-CON-049."""
    from scipy import ndimage

    from tps.ia.posprocessamento import medula
    x = np.arange(-30, 31, 1.0)
    z = np.arange(0, 45, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    canal = X ** 2 + Y ** 2 <= 7 ** 2
    hu = np.where(X ** 2 + Y ** 2 <= 9 ** 2, 30.0, 600.0).astype(np.float32)     # osso em volta do canal
    hu[(np.abs(Y) < 3) & (X > 0)] = 30.0                                         # forame
    ia = canal.copy()
    ia[4] |= (np.abs(Y[4]) < 3) & (X[4] > 0) & (X[4] < 25)                       # vazou pelo forame
    ia[7] &= ~((X[7] + 4) ** 2 + (Y[7] + 4) ** 2 <= 9)                           # reentrância
    ia[10] |= (np.abs(X[10]) < 1) & (Y[10] > 0) & (Y[10] < 14)                   # ponta fina para dentro do osso
    m = medula(ia, hu, (3.0, 1.0, 1.0))
    for k in range(len(z)):
        assert ndimage.label(m[k])[1] == 1
        assert 0.85 < m[k].sum() / canal[k].sum() < 1.25, k
    assert not (m & (hu > 250)).any()


def test_grandes_vasos_uma_peca_so_acima_do_coracao():
    """Aorta ascendente e cava → uma peça só (casco), só acima do coração; a aorta descendente (atrás, junto do
    esôfago) fica de fora; sem traqueia. SRS-CON-050."""
    from scipy import ndimage

    from tps.ia.posprocessamento import grandes_vasos
    x = np.arange(-80, 81, 2.0)
    z = np.arange(0, 90, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    cor = (Z < 45) & (X ** 2 + (Y + 10) ** 2 <= 40 ** 2)
    asc = (X ** 2 + (Y + 30) ** 2 <= 15 ** 2) & (Z < 81)
    cava = ((X + 26) ** 2 + (Y + 20) ** 2 <= 8 ** 2) & (Z < 81)
    desc = ((X - 25) ** 2 + (Y - 45) ** 2 <= 11 ** 2) & (Z < 81)
    eso = (X ** 2 + (Y - 35) ** 2 <= 6 ** 2)
    traq = ((X + 5) ** 2 + (Y - 5) ** 2 <= 8 ** 2)
    hu = np.full(X.shape, 40.0, np.float32)
    hu[traq] = -900.0
    g = grandes_vasos({"aorta": asc | desc, "superior_vena_cava": cava, "esophagus": eso}, cor, hu, x, z,
                      (3.0, 2.0, 2.0), [traq, eso])
    ks = np.nonzero(g.any(axis=(1, 2)))[0]
    assert z[ks].min() >= 45 and z[ks].max() <= 78
    for k in ks:
        assert ndimage.label(g[k])[1] == 1
        assert (g[k] & asc[k]).sum() == asc[k].sum() and (g[k] & cava[k]).sum() == cava[k].sum()
    assert not (g & desc).any() and not (g & traq).any()
    assert g[20, 28, 30]                                              # o vão entre a aorta e a cava entrou


def test_coracao_saco_pericardico():
    """Câmaras + raiz da aorta + gordura em volta → uma peça convexa; sem pulmão, sem aorta descendente, sem crescer
    em z. SRS-CON-047."""
    from scipy import ndimage

    from tps.ia.posprocessamento import saco_pericardico
    x = np.arange(-100, 101, 2.0)
    z = np.arange(0, 60, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    camaras = (((X - 10) ** 2 + (Y + 10) ** 2 <= 28 ** 2) | ((X + 25) ** 2 + (Y - 5) ** 2 <= 18 ** 2)) & (Z >= 12) & (Z <= 45)
    asc = (X + 15) ** 2 + (Y + 35) ** 2 <= 12 ** 2
    desc = (X - 30) ** 2 + (Y - 55) ** 2 <= 10 ** 2
    eso = X ** 2 + (Y - 45) ** 2 <= 6 ** 2
    pulmao = (np.abs(X) > 55) & (np.abs(Y) < 70)
    hu = np.where(pulmao, -800.0, 30.0).astype(np.float32)
    s = saco_pericardico(camaras, hu, x, (3.0, 2.0, 2.0), {"aorta": asc | desc, "esophagus": eso}, [pulmao, eso])
    ks = np.nonzero(s.any(axis=(1, 2)))[0]
    assert z[ks].min() == 12 and z[ks].max() == 45
    k = len(z) // 2
    assert ndimage.label(s[k])[1] == 1 and (s[k] & asc[k]).sum() == asc[k].sum()
    assert s[k].sum() > 1.15 * camaras[k].sum()                       # gordura/raiz dos vasos entraram
    assert not (s & pulmao).any() and not (s & desc).any() and not (s & eso).any()


def test_mama_da_pele_ate_a_parede_toracica():
    """A rede marca a glândula com vãos; o acabamento leva da pele à parede (fora das costelas), do esterno à linha
    axilar, e corta a cauda fina superior. SRS-CON-046."""
    from scipy import ndimage

    from tps.ia.posprocessamento import mama_ate_parede
    x = np.arange(-180, 181, 2.0)
    y = np.arange(-160, 121, 2.0)
    z = np.arange(0, 120, 3.0)
    Z, Y, X = np.meshgrid(z, y, x, indexing="ij")
    caixa_int = (X / 110) ** 2 + (Y / 80) ** 2 <= 1                       # pulmões/coração
    costela = ((X / 120) ** 2 + (Y / 90) ** 2 <= 1) & ~caixa_int
    tronco = (X / 140) ** 2 + (Y / 105) ** 2 <= 1
    mama = (((X - 75) / 70) ** 2 + ((Y + 100) / 55) ** 2 <= 1) & (Z >= 15) & (Z <= 105)
    corpo = tronco | mama
    hu = np.where(costela, 400.0, np.where(caixa_int, -700.0, -90.0)).astype(np.float32)
    hu[~corpo] = -1000.0
    glandula = (((X - 75) / 55) ** 2 + ((Y + 110) / 35) ** 2 <= 1) & corpo & ~tronco & (Z >= 15) & (Z <= 105)
    glandula &= ~((Z > 80) & (np.abs(X - 75) > 12))                        # cauda fina em cima
    m = mama_ate_parede(glandula, corpo, hu, caixa_int, x, y, (3.0, 2.0, 2.0), "e", True, 0.0)
    ks = np.nonzero(m.any(axis=(1, 2)))[0]
    assert z[ks].max() <= 80 and z[ks].min() >= 15                         # a cauda saiu
    k = int(np.argmin(np.abs(z - 45)))
    assert ndimage.label(m[k])[1] == 1
    assert not (m & costela).any() and not (m & caixa_int).any()           # não entra na caixa torácica
    assert not m[:, :, x < 20].any()                                       # só o lado pedido, fora da linha média
    borda = corpo[k] & ~ndimage.binary_erosion(corpo[k])
    assert (m[k] & borda).sum() > 20                                       # chega à pele
    assert m[k].sum() > 1.2 * glandula[k].sum()                            # preencheu até a parede e a pele


def test_mama_fecha_reentrancia_posterior_so_em_gordura():
    """Mordida grande na borda posterior da mama fecha quando é gordura; músculo não entra. SRS-CON-046."""
    from tps.ia.posprocessamento import mamas
    x = np.arange(-200, 201, 2.0)
    y = np.arange(-150, 151, 2.0)
    z = np.arange(0, 60, 3.0)
    Z, Y, X = np.meshgrid(z, y, x, indexing="ij")
    tronco = (X / 150) ** 2 + (Y / 100) ** 2 <= 1
    mama = ((X + 70) / 65) ** 2 + ((Y + 95) / 55) ** 2 <= 1
    corpo = tronco | mama
    hu = np.where(tronco, 50.0, -100.0).astype(np.float32)          # tronco = músculo; mama = gordura
    ia = mama & ~tronco
    mordida = ((X + 70) ** 2 + (Y + 78) ** 2 <= 22 ** 2) & ia       # reentrância junto à parede torácica
    assert mordida.sum() > 0
    _, d = mamas(ia & ~mordida, corpo, x, (3.0, 2.0, 2.0), hu=hu)
    _, d0 = mamas(ia & ~mordida, corpo, x, (3.0, 2.0, 2.0))
    assert (d & mordida).sum() / mordida.sum() > 0.9 > (d0 & mordida).sum() / mordida.sum()
    assert (d & tronco & ~mama).sum() / ia.sum() < 0.08             # não avança no músculo


def test_revisao_regras_gerais():
    """Fora do corpo, pedaço solto, buraco e corte faltando são corrigidos numa máscara nova; estrutura boa não
    gera correção. SRS-CON-055."""
    from tps.ia.revisao import revisar
    x = np.arange(-40, 41, 1.0)
    z = np.arange(0, 60, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    corpo = X ** 2 + Y ** 2 <= 35 ** 2
    bom = (X ** 2 + Y ** 2 <= 15 ** 2) & (Z >= 9) & (Z <= 48)
    assert revisar("bexiga", bom, corpo, (3.0, 1.0, 1.0)) == ([], [], None)
    ruim = bom.copy()
    ruim[8] = False                                                   # corte faltando
    ruim[5] &= ~(X[5] ** 2 + Y[5] ** 2 <= 9)                          # buraco
    ruim |= ((X - 30) ** 2 + Y ** 2 <= 4) & (Z < 6)                   # pedaço solto
    antes = ruim.copy()
    corr, aten, nova = revisar("bexiga", ruim, corpo, (3.0, 1.0, 1.0))
    assert (ruim == antes).all()                                      # a original não muda
    txt = " ".join(corr)
    assert "solto" in txt and "buraco" in txt and "faltando" in txt
    assert (nova == bom).mean() > 0.999 and nova[8].any() and nova[5, 40, 40]
    corr, _, nova = revisar("medula", bom, corpo, (3.0, 1.0, 1.0), lambda m: m & (X < 5), "regularizada")
    assert corr and "regularizada" in corr[0] and not nova[:, :, x >= 5].any()


def test_reto_completo_segue_ate_a_borda_anal_e_larga_o_sigmoide():
    """O cólon da rede acaba acima do canal anal e, em cima, traz o sigmoide junto: o reto completo desce pelo tubo
    de tecido mole cercado de gordura e, acima da ampola, fica só com a continuação do tubo. SRS-CON-041."""
    from scipy import ndimage

    from tps.ia.posprocessamento import reto_completo, reto_do_colon
    x = np.arange(-80, 81, 1.0)
    z = np.arange(-120, 61, 3.0)
    Z, Y, X = np.meshgrid(z, x, x, indexing="ij")
    corpo = (X ** 2 + Y ** 2 <= 78 ** 2) & (Z > -110)
    tubo = X ** 2 + (Y - 20) ** 2 <= 9 ** 2                           # reto baixo/canal anal: tecido mole no meio da gordura
    ampola = (X ** 2 + (Y - 20) ** 2 <= 20 ** 2) & (Z >= -40)
    sigmoide = ((X + 25) ** 2 + (Y + 5) ** 2 <= 22 ** 2) & (Z >= 0)   # encosta por anterior a partir de z=0
    hu = np.full(X.shape, -100.0, np.float32)                         # gordura
    hu[tubo | ampola | sigmoide] = 40.0
    hu[~corpo] = -1000.0
    colon = (ampola | sigmoide) & (Z >= -40)                          # a rede só marcou de −40 para cima
    bruto, _ = reto_do_colon(colon, x, x, z)
    r = reto_completo(bruto, colon, hu, corpo, x, z, (3.0, 1.0, 1.0), comprimento_mm=200.0)
    ks = np.nonzero(r.any(axis=(1, 2)))[0]
    assert z[ks].min() <= -90                                         # desceu pelo tubo bem abaixo do cólon da rede
    kb = int(np.argmin(np.abs(z + 70)))
    assert (r[kb] & tubo[kb]).sum() / tubo[kb].sum() > 0.8 and ndimage.label(r[kb])[1] == 1
    kc = int(np.argmin(np.abs(z - 30)))
    assert (r[kc] & ampola[kc]).sum() > 0.6 * r[kc].sum()


def test_envelope_das_alcas_como_cavidade():
    """Com a TC, o envelope preenche a gordura entre alças afastadas (mesentério), mas não o músculo. SRS-CON-042."""
    from tps.ia.posprocessamento import envelope_alcas
    x = np.arange(-100, 101, 2.0)
    Z, Y, X = np.meshgrid(np.arange(0, 9, 3.0), x, x, indexing="ij")
    a1 = (X + 30) ** 2 + Y ** 2 <= 15 ** 2
    a2 = (X - 30) ** 2 + Y ** 2 <= 15 ** 2
    hu = np.full(X.shape, -90.0, np.float32)
    musculo = (np.abs(X) < 6) & (Y > 2) & (Y < 12)                    # psoas entre as alças, atrás
    hu[musculo] = 50.0
    hu[a1 | a2] = 20.0
    simples = envelope_alcas(a1 | a2, (3.0, 2.0, 2.0))
    cav = envelope_alcas(a1 | a2, (3.0, 2.0, 2.0), hu=hu, cavidade_mm=40.0)
    assert not simples[1, 50, 50] and cav[1, 49, 50]                  # o meio (gordura) só entra na cavidade
    assert (cav & musculo).sum() < 0.3 * musculo.sum()
    assert (cav & (a1 | a2)).sum() == (a1 | a2).sum()
