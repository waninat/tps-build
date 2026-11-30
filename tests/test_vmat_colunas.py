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


# ---- entrega contínua (lâminas andando com dose em todos os intervalos)
def test_intervalo_em_movimento_vira_subaberturas():
    from tps.planejamento import calculo
    from tps.planejamento.modelo import Campo
    pc = [{"gantry": 0.0, "mlc_a": [-20.0, -20.0], "mlc_b": [0.0, 0.0], "jaw_x": None, "jaw_y": [-10, 10], "mw": 0.0},
          {"gantry": 2.0, "mlc_a": [-4.0, -20.0], "mlc_b": [16.0, 0.0], "jaw_x": None, "jaw_y": [-10, 10], "mw": 0.6},
          {"gantry": 4.0, "mlc_a": [-4.0, -20.0], "mlc_b": [16.0, 0.0], "jaw_x": None, "jaw_y": [-10, 10], "mw": 1.0}]
    c = Campo("A", 0.0, arco_fim=4.0, sentido="CW", pontos_controle=pc)
    its = calculo.intervalos_arco(c)
    comps = its[0]["componentes"]
    assert len(comps) == 4 and abs(sum(q["peso"] for q in comps) - 0.6) < 1e-9      # 16 mm de percurso: 4 sub-aberturas
    assert comps[0]["mlc_a"][0] == pytest.approx(-18.0) and comps[-1]["mlc_a"][0] == pytest.approx(-6.0)
    assert "componentes" not in its[1]                                             # lâminas paradas: abertura única


def test_repartir_tempo_cabe_no_arco():
    lim = V.LimitesVMAT()
    A = np.zeros((11, 4))
    B = np.full((11, 4), 30.0)
    A[5] = -20.0                                    # dois intervalos com 20 mm de percurso (1 s cada)
    w = np.full(10, 0.2)
    w[3] = 8.0                                      # 8 UM a 500 UM/min = 0,96 s
    t = V.repartir_tempo(A, B, w, np.full(10, 2.0), lim, 10.0, 0.3)
    assert t.sum() == pytest.approx(10.0, abs=1e-6)
    assert t[4] >= 1.0 - 1e-9 and t[5] >= 1.0 - 1e-9 and t[3] >= 0.96
    assert t[3] > t[0]                              # quem entrega dose recebe mais tempo que a passagem
    assert np.all(t >= 2.0 / lim.gantry_vel_max_graus_s - 1e-9)
    t2 = V.repartir_tempo(A, B, w, np.full(10, 2.0), lim, 3.0, 0.3)   # tempo pedido impossível: fica a necessidade
    assert t2.sum() > 3.0


def test_alisar_passagem_em_linha_reta():
    colim = _colim()
    n = colim.n_pares
    A = np.tile(np.linspace(-40, -40, n), (7, 1))
    B = A + 30.0
    A[6], B[6] = A[0] + 30.0, B[0] + 30.0
    A[3], B[3] = A[0] - 9.0, B[0] - 9.0             # ponto de passagem fora do caminho
    w = np.array([5.0, 0.2, 0.2, 0.2, 0.2, 5.0])
    mud = V.alisar_passagem(A, B, w, 0.3, colim, -100.0, 100.0)
    assert 3 in mud and 0 not in mud and 6 not in mud
    assert np.allclose(A[3], 0.5 * (A[1] + A[5]), atol=0.6)
    assert np.allclose(A[1:6], A[1], atol=0.6)      # a passagem não passeia


def test_jaws_x_acompanham_sem_cobrir_par_aberto():
    colim = _colim()
    n = colim.n_pares
    lim = V.LimitesVMAT(jaw_vel_max_mm_s=15.0)
    A = np.full((4, n), -2.5)
    B = np.full((4, n), 2.5)                         # fechados (vão mínimo)
    meio = slice(n // 2 - 2, n // 2 + 2)
    for q, x in enumerate((-60.0, -40.0, 20.0, 40.0)):
        A[q, meio], B[q, meio] = x, x + 20.0
    jy = (float(colim.limites_laminas[0]), float(colim.limites_laminas[-1]))
    J = V.jaws_x_do_arco(A, B, colim, (-100.0, 100.0), jy, np.full(3, 2.0), lim)
    for q in range(4):
        assert J[q, 0] <= A[q, meio].min() and J[q, 1] >= B[q, meio].max()
    t = V.tempos_intervalos(A, B, np.full(3, 2.0), lim)
    assert np.all(np.abs(np.diff(J, axis=0)).max(axis=1) <= lim.jaw_vel_max_mm_s * t + 0.11)
    assert J[0, 1] < 0 and J[3, 0] > 0               # o jaw fecha fora da janela


def test_protecoes_3d_a_partir_das_restricoes_que_falharam():
    from types import SimpleNamespace as NS
    from tps.app.automacao import _protecoes_3d
    m = np.zeros((4, 10, 10), bool)
    m[:, :5, :] = True                                           # 200 voxels × 0,5 cm³ = 100 cm³
    s = NS(estruturas={"RETO": NS(mascara=m), "ALCAS": NS(mascara=m), "PTV": NS(mascara=m)}, grade=NS(voxel_cc=0.5))
    falhas = [{"estrutura": "RETO", "tg263": "Rectum", "metrica": "V50Gy", "op": "<=", "limite": 50.0, "unidade": "%"},
              {"estrutura": "ALCAS", "tg263": "Bag_Bowel", "metrica": "V45Gy (cm³)", "op": "<=", "limite": 40.0,
               "unidade": "cm³"},
              {"estrutura": "RETO", "tg263": "Rectum", "metrica": "Dmean", "op": "<=", "limite": 40.0, "unidade": "Gy"},
              {"estrutura": "PTV", "tg263": "alvo", "metrica": "D2%", "op": "<=", "limite": 107.0, "unidade": "%"},
              {"estrutura": "NAO_EXISTE", "tg263": "X", "metrica": "Dmean", "op": "<=", "limite": 10.0}]
    p = _protecoes_3d(s, falhas)
    assert [(o["estrutura"], o["metrica"]) for o in p] == [("RETO", "V"), ("ALCAS", "V"), ("RETO", "Dmean")]
    assert p[0]["valor"] == 50.0 and p[0]["volume_pct"] == pytest.approx(45.0)        # 10% abaixo do limite
    assert p[1]["valor"] == 45.0 and p[1]["volume_pct"] == pytest.approx(36.0)        # 40 de 100 cm³ = 40% → 36%
    assert p[2]["valor"] == pytest.approx(36.0)


def test_alvo_dentro_de_outro_ptv_gera_aviso():
    from types import SimpleNamespace as NS
    from tps.app.automacao import _alvos_ambiguos
    grande = np.zeros((10, 20, 20), bool)
    grande[2:8, 4:16, 4:16] = True
    pequeno = np.zeros_like(grande)
    pequeno[4:6, 8:12, 8:12] = True
    fora = np.zeros_like(grande)
    fora[0:2, 0:3, 0:3] = True
    s = NS(estruturas={"PTV50@25": NS(mascara=pequeno), "PTV50": NS(mascara=grande), "PTV_BOOST": NS(mascara=fora),
                       "RETO": NS(mascara=grande)}, grade=NS(voxel_cc=0.027))
    av = _alvos_ambiguos(s, {"PTV50@25": 50.0})
    assert len(av) == 1 and "PTV50@25" in av[0] and "PTV50 " in av[0] and "ATENÇÃO" in av[0]
    assert _alvos_ambiguos(s, {"PTV50": 50.0}) == []           # o alvo é o maior: nada a avisar
