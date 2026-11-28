"""VMAT por geração de colunas e redução automática de dose: peças testadas isoladas (rápido). SRS-VMT-010."""
import numpy as np
import pytest

from tps.planejamento import imrt as I
from tps.planejamento import vmat as V
from tps.planejamento.conformacao import Colimacao


def _colim(interdig=True):
    lim = np.arange(-200.0, 201.0, 10.0)
    c = Colimacao.__new__(Colimacao)
    c.__dict__.update(n_pares=40, limites_laminas=lim, gap_minimo_mm=5.0, lamina_max_mm=200.0, overtravel_mm=125.0,
                      interdigitacao=interdig, tem_jaw_x=True)
    return c


def test_nucleo_entre_pares_vaza_para_o_vizinho():
    w = I.nucleo_celula(0.35)                      # σ = 3,5 mm com lâmina de 10 mm
    assert abs(w.sum() - 1) < 1e-9 and np.allclose(w, w[::-1])
    c = len(w) // 2
    assert 0.68 < w[c] < 0.76 and 0.11 < w[c + 1] < 0.16        # ~72% fica, ~14% para cada vizinho
    x = np.zeros((9, 30))
    x[4] = 1.0                                     # um par aberto entre fechados
    y = I.borrar(x, (0.35, 1.4))
    assert 0.65 < y[4, 15] < 0.78 and 0.10 < y[3, 15] < 0.17


def test_limite_de_queda_cai_com_a_distancia():
    d = np.array([0.0, 5, 10, 20, 30, 50, 100])
    L = I.limite_queda(d, 50.0)
    assert np.all(np.diff(L) < 0) and L[0] > 50.0 and L[4] < 0.6 * 50 and L[-1] < 0.3 * 50
    assert np.all(I.limite_queda(d[1:], 50.0, aperto=0.5) < L[1:])          # SBRT: queda mais rápida


def test_reducao_automatica_baixa_o_orgao_sem_estragar_o_alvo():
    rng = np.random.default_rng(1)
    n_alvo, n_oar, nx = 400, 300, 40
    A = np.abs(rng.normal(1.0, 0.15, (n_alvo, nx)))               # feixes no alvo
    B = np.abs(rng.normal(0.6, 0.3, (n_oar, nx))) * (rng.random((1, nx)) > 0.3)   # no órgão (alguns feixes poupam)
    M = np.vstack([A, B]) / nx * 50.0
    alvo = np.zeros(n_alvo + n_oar, bool)
    alvo[:n_alvo] = True
    idx = [np.arange(n_alvo)]
    custo = I.Custo([I.Objetivo("PTV", alvo, "alvo", 50.0, peso=5.0)], idx, None)
    custo.reducoes.append((np.arange(n_alvo, n_alvo + n_oar), 1.0, 50.0))
    from scipy.optimize import minimize

    def resolver(x):
        def f(v):
            c, gD = custo(M @ v)
            return c, M.T @ gD
        return minimize(f, x, jac=True, method="L-BFGS-B", bounds=[(0, None)] * nx, options={"maxiter": 300}).x
    x0 = resolver(np.ones(nx))
    oar0 = float((M @ x0)[n_alvo:].mean())
    x, fr, hist = I.ajustar_reducao(custo, resolver, lambda v: M @ v, idx[0], x0, razao_max=1.08)
    D = M @ x
    assert fr > 0 and custo.fator_reducao == fr
    assert float(D[n_alvo:].mean()) < 0.9 * oar0                  # o órgão baixou
    assert I.homogeneidade(D[:n_alvo])[0] <= max(1.08, I.homogeneidade((M @ x0)[:n_alvo])[0] + 0.004) + 1e-6


def test_melhor_abertura_cobre_o_que_o_preco_pede_e_e_compacta():
    colim = _colim()
    u = np.arange(-60.0, 60.0, 2.5) + 1.25
    ab = np.zeros((40, len(u)), bool)
    ab[14:26] = True
    gm = np.full(ab.shape, 0.2)
    for i in range(15, 25):
        gm[i, (u > -30 + (i - 15)) & (u < 20 + (i - 15))] = -1.0          # mancha desejada, inclinada
    gm[20, (u > 35) & (u < 38)] = -5.0                                     # e uma fenda isolada de 3 mm bem "boa"
    a, b, abertos, preco = V._melhor_abertura(gm, ab, u, colim, -60.0, 60.0, None, None)
    assert preco < 0 and abertos[15:25].all() and not abertos[:14].any() and not abertos[26:].any()
    assert np.all(b[abertos] - a[abertos] >= 10.0 - 1e-6)
    assert abs(a[19] - (-30 + 4)) < 6 and abs(b[19] - (20 + 4)) < 6
    assert np.abs(np.diff(a[15:25])).max() < 12                            # bordas suaves entre pares vizinhos
    # com as lâminas presas perto de uma abertura vizinha, não sai da faixa
    fa = (np.full(40, -10.0), np.full(40, 0.0))
    fb = (np.full(40, 5.0), np.full(40, 15.0))
    a2, b2, ab2, _ = V._melhor_abertura(gm, ab, u, colim, -60.0, 60.0, fa, fb)
    assert np.all(a2 >= -10.0 - 1.3) and np.all(a2 <= 0.0 + 1.3) and np.all(b2 >= 5.0 - 1.3) and np.all(b2 <= 15.0 + 1.3)


def test_overtravel_na_reparacao():
    colim = _colim(interdig=False)
    a = np.full(40, 130.0)
    b = np.full(40, 135.0)                          # pares fechados além do overtravel da lâmina A
    V.reparar(a, b, colim, -200.0, 200.0, np.zeros(40, bool))
    assert a.max() <= 125.0 + 1e-6 and np.all(b - a >= 5.0 - 1e-6)


def test_verificar_entrega_taxa_minima_e_um_por_grau():
    from tps.planejamento.modelo import Campo
    colim = _colim(interdig=False)
    lim = V.LimitesVMAT(taxa_dose_min_um_min=7.8125)
    a = [-20.0] * 40
    b = [20.0] * 40
    longe_a, longe_b = [-110.0] * 40, [-70.0] * 40           # 90 mm de percurso: 4,5 s
    def arco(mws, formas):
        c = Campo("ARCO1", 180.0, 0.0, 0.0, (0.0, 0.0, 0.0))
        c.arco_fim, c.sentido, c.mu = 186.0, "CW", 100.0
        c.pontos_controle = [{"gantry": 180.0 + 2 * j, "mlc_a": fa, "mlc_b": fb, "jaw_x": [-120.0, 120.0],
                              "jaw_y": [-200.0, 200.0], "mw": mw} for j, (mw, (fa, fb)) in enumerate(zip(mws, formas))]
        return c
    ok = V.verificar_entrega(arco([0.0, 0.4, 0.7, 1.0], [(a, b)] * 4), colim, lim)
    assert ok["ok"] and ok["tempo_s"] > 0
    # intervalo do meio: lâminas andam 90 mm (4,5 s) com 0,2 UM → 2,7 UM/min, abaixo da menor faixa do Precise
    ruim = V.verificar_entrega(arco([0.0, 0.499, 0.501, 1.0], [(a, b), (a, b), (longe_a, longe_b), (longe_a, longe_b)]),
                               colim, lim)
    assert not ruim["ok"] and any("taxa mínima" in p for p in ruim["problemas"])
    # o piso de UM corrige: com a UM do piso, a taxa fica na mínima
    A = np.array([a, a, longe_a, longe_a])
    B = np.array([b, b, longe_b, longe_b])
    piso = V.piso_de_um(A, B, np.full(3, 2.0), lim)
    assert piso[1] == pytest.approx(7.8125 * 4.5 / 60.0, rel=1e-6) and piso[0] == pytest.approx(0.2)
    assert V.LimitesVMAT.da_maquina({"vmat": {"taxas_dose_discretas_um_min": [500, 7.8125]}}).taxa_dose_min_um_min == 7.8125


def test_abertura_nao_fecha_par_que_nao_alcanca():
    colim = _colim()
    u = np.arange(-60.0, 60.0, 2.5) + 1.25
    ab = np.zeros((40, len(u)), bool)
    ab[14:26] = True
    gm = np.full(ab.shape, 0.5)                              # nada compensa abrir: tudo quer fechar
    # vizinhas no tempo: par 20 aberto de −40 a +40; as lâminas só andam 15 mm
    fa = (np.full(40, -55.0), np.full(40, -25.0))
    fb = (np.full(40, 25.0), np.full(40, 55.0))
    a, b, abertos, preco = V._melhor_abertura(gm, ab, u, colim, -60.0, 60.0, fa, fb)
    assert np.all(a[14:26] <= -25.0 + 1.3) and np.all(b[14:26] >= 25.0 - 1.3)      # ficou aberto no mínimo alcançável
