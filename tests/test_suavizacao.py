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
