"""Otimizações do planejamento 3D direto (forward). SRS-PLN-050..058.

- `otimizar_pesos`: pesos relativos dos campos que tornam a dose no alvo a mais homogênea possível (mínimos quadrados
  com pesos ≥ mínimo), com penalidade opcional de dose média em órgãos de risco. O Eclipse e o Monaco deixam os pesos
  na mão do planejador.
- `field_in_field`: sub-campos automáticos que bloqueiam, na visão de cada feixe, as regiões quentes (> nível × dose
  prescrita), com pesos otimizados e UM mínima por sub-campo. Substitui a cunha (o serviço não usa cunha) e faz em
  segundos o que no Eclipse/Monaco é manual (desenhar o sub-campo, copiar o campo, ajustar peso).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import lsq_linear

from tps.planejamento import calculo
from tps.planejamento.ajuste_mlc import OpcoesAjuste, ajustar, grade_bev, raster_da_abertura
from tps.planejamento.conformacao import Colimacao
from tps.planejamento.modelo import Campo, Plano


def _amostra(mask: np.ndarray, n_max: int, rng) -> np.ndarray:
    idx = np.flatnonzero(mask)
    if len(idx) > n_max:
        idx = rng.choice(idx, n_max, replace=False)
    return idx


def caminho_dos_feixes(doses_um: dict[str, np.ndarray], nomes: list[str], alvo: np.ndarray, regiao: np.ndarray,
                       limiar: float = 0.6) -> np.ndarray:
    """Voxels fora do alvo onde algum campo, sozinho, dá pelo menos `limiar` da dose que ele dá no alvo: a entrada e
    o caminho de cada feixe. É ali que aparece o ponto quente quando a otimização concentra o peso em poucos campos
    (a amostra antiga, "soma dos campos acima da mediana do alvo", não via a entrada de um campo isolado)."""
    pior = np.zeros(alvo.shape, np.float32)
    for n in nomes:
        d = doses_um[n]
        ref = float(d[alvo].mean()) if alvo.any() else 0.0
        if ref > 0:
            np.maximum(pior, d / ref, out=pior)
    return regiao & ~alvo & (pior >= limiar)


def otimizar_pesos(doses_um: dict[str, np.ndarray], alvo: np.ndarray, oars: list[tuple] | None = None,
                   peso_min_rel: float = 0.05, n_max: int = 20000, semente: int = 0,
                   corpo: np.ndarray | None = None, max_fora: float = 1.03) -> dict[str, float]:
    """Pesos (soma = nº de campos) que minimizam a variância relativa da dose no alvo.

    oars: [(máscara, importância)] — acrescenta a dose média do órgão (relativa à do alvo) × importância ao custo.
    corpo: com ele, nada fora do alvo passa de `max_fora` × a dose média do alvo (entrada dos feixes).
    """
    rng = np.random.default_rng(semente)
    nomes = list(doses_um)
    idx = _amostra(alvo, n_max, rng)
    if len(idx) == 0:
        raise ValueError("Alvo vazio")
    A = np.column_stack([doses_um[n].ravel()[idx] for n in nomes])
    escala = A.mean()
    A = A / escala
    b = np.ones(len(idx))
    linhas, alvos = [A / np.sqrt(len(idx))], [b / np.sqrt(len(idx))]
    for masc, imp in oars or []:
        if masc.any():
            media = np.array([doses_um[n][masc].mean() for n in nomes]) / escala
            linhas.append(np.sqrt(imp) * media[None, :])
            alvos.append(np.zeros(1))
    M, y = np.vstack(linhas), np.concatenate(alvos)
    r = lsq_linear(M, y, bounds=(0, np.inf))
    w = r.x
    if w.max() <= 0:
        raise ValueError("Otimização de pesos sem solução")
    piso = peso_min_rel * w.max()
    if (w < piso).any():                               # nenhum campo some: reimpõe o mínimo e re-otimiza
        r = lsq_linear(M, y, bounds=(np.full(len(nomes), piso), np.inf))
        w = r.x
    if corpo is not None:
        # ponto quente fora do alvo: as linhas dos voxels que passam do limite entram no problema (conjunto ativo)
        iq = _amostra(caminho_dos_feixes(doses_um, nomes, alvo, corpo), 20000, rng)
        if len(iq):
            Q = np.column_stack([doses_um[n].ravel()[iq] for n in nomes]) / escala
            media = A.mean(axis=0)
            ativos = np.zeros(len(iq), bool)
            kq = 5.0 / np.sqrt(len(idx))               # cada voxel quente pesa como 25 voxels do alvo
            for _ in range(8):
                novos = (Q @ w > max_fora * float(media @ w)) & ~ativos
                if not novos.any():
                    break
                ativos |= novos
                Mq = np.vstack([M, kq * (Q[ativos] - max_fora * media[None, :])])
                yq = np.concatenate([y, np.zeros(int(ativos.sum()))])
                w = lsq_linear(Mq, yq, bounds=(np.full(len(nomes), piso), np.inf)).x
    w = w / w.sum() * len(nomes)
    return {n: float(v) for n, v in zip(nomes, w)}


@dataclass
class ResultadoFiF:
    subcampos: list[Campo]
    dmax_antes_pct: float
    dmax_depois_pct: float
    v_quente_antes_cc: float
    v_quente_depois_cc: float
    hi_antes: float
    hi_depois: float
    avisos: list[str] = field(default_factory=list)


def indice_homogeneidade(d: np.ndarray, alvo: np.ndarray) -> float:
    """HI = (D2 − D98) / D50 (ICRU 83)."""
    v = np.sort(d[alvo])
    if len(v) == 0:
        return float("nan")
    p = lambda q: float(np.percentile(v, q))          # noqa: E731
    return (p(98) - p(2)) / p(50)


def field_in_field(plano: Plano, grade: calculo.GradeDose, doses_um: dict[str, np.ndarray], alvo: np.ndarray,
                   corpo: np.ndarray, colim: Colimacao, modelo, niveis=(1.07, 1.05, 1.03), um_min: float = 3.0,
                   campos_base: list[str] | None = None, vol_min_cc: float = 0.3, area_min_cm2: float = 4.0,
                   kernels=None, posicao: str = "HFS", permitir_demonstracao: bool = False,
                   excluir_superficie_mm: float = 5.0) -> ResultadoFiF:
    """Acrescenta sub-campos ao plano (em rascunho) e recalcula as UM. Altera `plano` e `doses_um`.

    campos_base: campos que recebem sub-campos (padrão: todos os campos principais).
    Regiões quentes a menos de `excluir_superficie_mm` da pele não disparam sub-campo (build-up).
    """
    plano._exigir_rascunho()
    eixos = (grade.x, grade.y, grade.z)
    principais = [c for c in plano.campos if c.campo_pai is None]
    base = [c for c in principais if campos_base is None or c.nome in campos_base]
    from scipy.ndimage import binary_erosion
    passo = abs(grade.x[1] - grade.x[0])
    interior = binary_erosion(corpo, iterations=max(1, int(round(excluir_superficie_mm / passo))))
    d0 = calculo.normalizar(plano, doses_um, grade, alvo)
    rx = plano.prescricao.dose_fracao_gy
    antes = (float(d0[corpo].max() / rx * 100), float(((d0 > niveis[-1] * rx) & interior).sum() * grade.voxel_cc),
             indice_homogeneidade(d0, alvo))
    avisos, novos = [], []
    dose = d0
    pesos_ref = {c.nome: c.peso for c in principais}
    for k, nivel in enumerate(niveis, start=1):
        quente = (dose > nivel * rx) & interior
        if quente.sum() * grade.voxel_cc < vol_min_cc:
            continue
        criados = []
        for c in base:
            sub = copy.deepcopy(c)
            sub.nome = f"{c.nome[:12]}s{k}"
            sub.mu, sub.campo_pai, sub.peso = None, c.nome, 0.0
            u, v = grade_bev(colim.jaw_y_max_mm + 5, 1.0)
            pai = raster_da_abertura(c, colim, u, v)
            try:
                r = ajustar(sub, colim, alvos=[], blindagens=[], eixos=eixos, op=OpcoesAjuste("area", segmentos="maior"),
                            posicao=posicao, abertura_base=_menos(pai, quente, eixos, sub, posicao))
            except ValueError as e:
                avisos.append(f"{sub.nome}: sem sub-campo ({e})")
                continue
            if r.abertura.area_cm2() < area_min_cm2:
                continue
            criados.append(sub)
        if not criados:
            continue
        doses_um.update(calculo.dose_por_um(grade, criados, colim, modelo, kernels, posicao, permitir_demonstracao))
        for s in criados:
            plano.adicionar_campo(s)
        novos += criados
        dose = _reotimizar(plano, doses_um, grade, alvo, corpo & interior, rx, um_min, avisos, pesos_ref)
    if novos:
        dose = _reotimizar(plano, doses_um, grade, alvo, corpo & interior, rx, um_min, avisos, pesos_ref)
    novos = [c for c in plano.campos if c in novos]
    return ResultadoFiF(novos, antes[0], float(dose[corpo].max() / rx * 100), antes[1],
                        float(((dose > niveis[-1] * rx) & interior).sum() * grade.voxel_cc), antes[2],
                        indice_homogeneidade(dose, alvo), avisos)


def field_in_field_filtro(plano: Plano, grade: calculo.GradeDose, doses_um: dict[str, np.ndarray], alvo: np.ndarray,
                          corpo: np.ndarray, colim: Colimacao, modelo, niveis_pct=(97.0, 94.0, 91.0, 88.0),
                          peso_pct: float = 3.0, campos_base: list[str] | None = None, area_min_cm2: float = 4.0,
                          kernels=None, posicao: str = "HFS", permitir_demonstracao: bool = False,
                          excluir_superficie_mm: float = 5.0, frac_alvo_max: float | None = None) -> ResultadoFiF:
    """Field-in-field "como filtro" (técnica manual do Eclipse). SRS-PLN-045.

    Com os campos abertos normalizados ao máximo (100% = dose máxima no corpo, longe da pele), para cada nível
    L (ex.: 97, 94, 91, 88%) cada campo escolhido recebe um subcampo que bloqueia a projeção da isodose ≥ L. As UM
    dos subcampos de um nível tiram, juntas, `peso_pct`% da dose máxima da região bloqueada (divididas entre os
    campos escolhidos) e saem do próprio campo-pai (o feixe entrega o mesmo total de UM). Quanto mais quente a
    região, mais níveis a bloqueiam: 100% perde 4×3%, 95% perde 3×3%… e a região quente fica achatada, como um
    filtro. A normalização final é a do plano."""
    plano._exigir_rascunho()
    eixos = (grade.x, grade.y, grade.z)
    principais = [c for c in plano.campos if c.campo_pai is None]
    base = [c for c in principais if campos_base is None or c.nome in campos_base]
    if not base:
        raise ValueError("Escolha pelo menos um campo para os subcampos")
    from scipy.ndimage import binary_erosion
    passo = abs(grade.x[1] - grade.x[0])
    interior = binary_erosion(corpo, iterations=max(1, int(round(excluir_superficie_mm / passo))))
    d0 = calculo.normalizar(plano, doses_um, grade, alvo)
    rx = plano.prescricao.dose_fracao_gy
    hi0 = indice_homogeneidade(d0, alvo)
    dmax0 = float(d0[corpo].max() / rx * 100)
    if len(base) < len(principais):                 # só a região onde os campos escolhidos dão a maior parte da dose
        d_base = sum(doses_um[c.nome] * float(c.mu or 0.0) for c in base)
        dominio = d_base >= 0.6 * d0
        if (interior & dominio).any():
            interior = interior & dominio
    ref = float(d0[interior].max()) if interior.any() else float(d0.max())
    avisos, novos = [], []
    u, v = grade_bev(colim.jaw_y_max_mm + 5, 1.0)
    for k, nivel in enumerate(sorted(niveis_pct, reverse=True), start=1):
        quente = (d0 >= nivel / 100.0 * ref) & interior
        if quente.sum() * grade.voxel_cc < 0.05:
            avisos.append(f"Isodose de {nivel:g}% sem volume: nível ignorado")
            continue
        cob = float((quente & alvo).sum()) / max(float(alvo.sum()), 1.0)
        if frac_alvo_max is not None and cob > frac_alvo_max:
            avisos.append(f"Isodose de {nivel:g}% cobre {cob * 100:.0f}% do alvo: o subcampo só baixaria o alvo "
                          "inteiro (é o mesmo que renormalizar); nível ignorado")
            continue
        for c in base:
            sub = copy.deepcopy(c)
            sub.nome = f"{c.nome[:12]}f{k}"
            sub.mu, sub.campo_pai = None, c.nome
            pai = raster_da_abertura(c, colim, u, v)
            try:
                r = ajustar(sub, colim, alvos=[], blindagens=[], eixos=eixos, op=OpcoesAjuste("area", segmentos="maior"),
                            posicao=posicao, abertura_base=_menos(pai, quente, eixos, sub, posicao))
            except ValueError as e:
                avisos.append(f"{sub.nome}: sem subcampo ({e})")
                continue
            if r.abertura.area_cm2() < area_min_cm2:
                avisos.append(f"{sub.nome}: abertura pequena demais ({r.abertura.area_cm2():.1f} cm²); nível ignorado")
                continue
            # UM do subcampo para tirar peso_pct% (da dose máxima) da região quente, dividido entre os campos
            d_pai = doses_um[c.nome][quente]
            por_um = float(d_pai.mean()) if d_pai.size else 0.0
            if por_um <= 0:
                avisos.append(f"{sub.nome}: o campo não passa pela isodose de {nivel:g}%")
                continue
            sub.peso = peso_pct / 100.0 * ref / por_um / len(base)
            if sub.peso > 0.25 * float(c.mu or 0.0):        # o campo quase não passa pela região quente
                avisos.append(f"{sub.nome}: o campo contribui pouco para a isodose de {nivel:g}%; nível ignorado")
                continue
            novos.append(sub)
    if not novos:
        return ResultadoFiF([], dmax0, dmax0, 0.0, 0.0, hi0, hi0, avisos + ["Nenhum subcampo criado"])
    doses_um.update(calculo.dose_por_um(grade, novos, colim, modelo, kernels, posicao, permitir_demonstracao))
    # pesos: o campo-pai cede as UM dos seus subcampos (o feixe entrega o mesmo total)
    for c in principais:
        c.peso = float(c.mu)
    for sub in novos:
        pai = next(c for c in principais if c.nome == sub.campo_pai)
        pai.peso -= sub.peso
        plano.adicionar_campo(sub)
    for c in principais:
        if c.peso <= 0.05 * float(c.mu):
            raise ValueError(f"{c.nome}: os subcampos tomariam todo o peso do campo (diminua o peso por nível)")
    dose = calculo.normalizar(plano, doses_um, grade, alvo)
    pequenos = [f"{c.nome} ({c.mu:.1f} UM)" for c in novos if (c.mu or 0) < 2.0]
    if pequenos:
        avisos.append("Subcampos com menos de 2 UM (confira a UM mínima do acelerador): " + ", ".join(pequenos))
    return ResultadoFiF(novos, dmax0, float(dose[corpo].max() / rx * 100), 0.0, 0.0, hi0,
                        indice_homogeneidade(dose, alvo), avisos)


def field_in_field_compensador(plano: Plano, grade: calculo.GradeDose, doses_um: dict[str, np.ndarray],
                               alvo: np.ndarray, corpo: np.ndarray, colim: Colimacao, modelo, n_niveis: int = 8,
                               um_min: float = 3.0, campos_base: list[str] | None = None, area_min_cm2: float = 6.0,
                               kernels=None, posicao: str = "HFS", permitir_demonstracao: bool = False,
                               excluir_superficie_mm: float = 5.0, frac_principal: float = 0.45) -> ResultadoFiF:
    """Field-in-field "compensador" (tangentes de mama, campos opostos). SRS-PLN-046.

    A isodose quente em 3D não serve para desenhar subcampos de tangentes: a entrada e a saída do feixe são quentes
    ao longo de TODOS os raios, e a sua sombra cobre também o miolo frio. Aqui cada campo ganha o mapa, no BEV, da
    dose MÉDIA no alvo ao longo de cada raio (o que um compensador corrigiria): raios finos (ápice, bordas cranial
    e caudal) médios altos, raios espessos baixos. O subcampo k fecha os raios acima do nível k; os níveis vão do
    raio mais quente ao mais frio. Os pesos de todos os campos saem por mínimos quadrados (alvo homogêneo, nada acima
    da prescrição fora do alvo); os principais guardam pelo menos `frac_principal` do peso."""
    from scipy.ndimage import binary_erosion, binary_opening
    from tps.planejamento.ajuste_mlc import RasterBEV, bev_da_estrutura
    plano._exigir_rascunho()
    eixos = (grade.x, grade.y, grade.z)
    principais = [c for c in plano.campos if c.campo_pai is None]
    base = [c for c in principais if campos_base is None or c.nome in campos_base]
    if not base:
        raise ValueError("Escolha pelo menos um campo para os subcampos")
    passo = abs(grade.x[1] - grade.x[0])
    interior = binary_erosion(corpo, iterations=max(1, int(round(excluir_superficie_mm / passo))))
    d0 = calculo.normalizar(plano, doses_um, grade, alvo)
    rx = plano.prescricao.dose_fracao_gy
    hi0 = indice_homogeneidade(d0, alvo)
    dmax0 = float(d0[corpo].max() / rx * 100)
    dentro = (alvo & interior).astype(np.float32)
    avisos, novos = [], []
    pesos_ref = {c.nome: c.peso for c in principais}
    u, v = grade_bev(colim.jaw_y_max_mm + 5, 2.0)
    for c in base:
        comp = bev_da_estrutura(dentro, eixos, c, u, v, posicao=posicao, soma=True)        # mm de alvo por raio
        dsum = bev_da_estrutura(dentro * d0.astype(np.float32), eixos, c, u, v, posicao=posicao, soma=True)
        valido = comp >= 10.0                                # raios com pelo menos 1 cm de alvo
        if valido.sum() < 20:
            avisos.append(f"{c.nome}: o alvo quase não aparece no BEV; sem subcampos")
            continue
        media = np.where(valido, dsum / np.maximum(comp, 1e-6), 0.0)
        vals = media[valido]
        # do raio mais quente ao mais frio: os últimos subcampos ficam abertos só sobre os raios frios (o miolo
        # espesso), que são os que seguram a normalização por cobertura
        topo, fundo = float(np.percentile(vals, 99)), float(np.percentile(vals, 2))
        if topo - fundo < 0.03 * fundo:
            avisos.append(f"{c.nome}: dose por raio já homogênea ({100 * (topo / fundo - 1):.1f}%); sem subcampos")
            continue
        pai = raster_da_abertura(c, colim, u, v)
        niveis = [topo - (topo - fundo) * (k + 0.5) / n_niveis for k in range(n_niveis)]
        for k, nivel in enumerate(niveis, start=1):
            q = binary_opening(valido & (media >= nivel), iterations=1)
            if q.sum() < 6:
                continue
            q = q | ~valido          # o subcampo só irradia raios do alvo: nada de dose extra na pele fina e no pulmão
            sub = copy.deepcopy(c)
            sub.nome = f"{c.nome[:12]}c{k}"
            sub.mu, sub.campo_pai, sub.peso = None, c.nome, 0.0
            try:
                r = ajustar(sub, colim, alvos=[], blindagens=[], eixos=eixos, op=OpcoesAjuste("area", segmentos="maior"),
                            posicao=posicao, abertura_base=RasterBEV(pai.u, pai.v, pai.m & ~q))
            except ValueError as e:
                avisos.append(f"{sub.nome}: sem subcampo ({e})")
                continue
            if r.abertura.area_cm2() < area_min_cm2:
                continue
            novos.append(sub)
    if not novos:
        return ResultadoFiF([], dmax0, dmax0, 0.0, 0.0, hi0, hi0, avisos + ["Nenhum subcampo criado"])
    doses_um.update(calculo.dose_por_um(grade, novos, colim, modelo, kernels, posicao, permitir_demonstracao))
    for sub in novos:
        plano.adicionar_campo(sub)
    dose = _reotimizar(plano, doses_um, grade, alvo, corpo & interior, rx, um_min, avisos, pesos_ref,
                       frac_principal=frac_principal)
    novos = [c for c in plano.campos if c in novos]
    return ResultadoFiF(novos, dmax0, float(dose[corpo].max() / rx * 100), 0.0, 0.0, hi0,
                        indice_homogeneidade(dose, alvo), avisos)


def _menos(pai, quente, eixos, campo, posicao):
    from tps.planejamento.ajuste_mlc import RasterBEV, bev_da_estrutura
    q = bev_da_estrutura(quente, eixos, campo, pai.u, pai.v, posicao=posicao)
    return RasterBEV(pai.u, pai.v, pai.m & ~q.m)


def _reotimizar(plano, doses_um, grade, alvo, regiao, rx, um_min, avisos, pesos_ref: dict,
                frac_principal: float = 0.6):
    """Pesos de todos os campos: alvo homogêneo e nada acima da prescrição fora do alvo (mínimos quadrados).

    Cada campo principal mantém pelo menos `frac_principal` do peso que teria sozinho (o field-in-field refina a
    distribuição; não troca o campo aberto por sub-campos)."""
    for _ in range(5):
        nomes = [c.nome for c in plano.campos]
        principal = np.array([c.campo_pai is None for c in plano.campos])
        rng = np.random.default_rng(0)
        ia = _amostra(alvo, 15000, rng)
        iq = _amostra(caminho_dos_feixes(doses_um, nomes, alvo, regiao), 8000, rng)
        A = np.column_stack([doses_um[n].ravel()[np.r_[ia, iq]] for n in nomes])
        A /= A.mean()
        y = np.ones(A.shape[0])
        w_ref = np.array([pesos_ref.get(c.nome, 0.0) for c in plano.campos])   # pesos dos principais antes do FiF
        esc = float(np.dot(A @ w_ref, y) / np.dot(A @ w_ref, A @ w_ref))   # escala dos principais sozinhos
        lb = np.where(principal, frac_principal * esc * w_ref, 0.0)
        # fora do alvo o que conta é não passar da prescrição (não "chegar a 100%"): esses voxels só entram no
        # ajuste quando estão acima de 100%; os do alvo entram sempre
        pesos_l = np.ones(A.shape[0])
        pesos_l[len(ia):] = 0.0
        r = lsq_linear(A * pesos_l[:, None], y * pesos_l, bounds=(lb, np.inf))
        for _ in range(4):
            rel = A @ r.x
            rel = rel / np.mean(rel[:len(ia)])
            fora_q = np.zeros(A.shape[0], bool)
            fora_q[len(ia):] = rel[len(ia):] > 1.0
            if not (fora_q & (pesos_l == 0)).any():
                break
            pesos_l = np.where(fora_q & (pesos_l == 0), 3.0, pesos_l)
            r = lsq_linear(A * pesos_l[:, None], y * pesos_l, bounds=(lb, np.inf))
        # mínimos quadrados reponderados: pontos quentes (> 103%) pesam mais, para não trocar homogeneidade média
        # por picos locais (a largura de 1 cm do MLCi cria degraus nos sub-campos)
        for _ in range(3):
            rel = A @ r.x
            rel = rel / np.mean(rel[:len(ia)])
            pesos_l = np.where(rel > 1.03, pesos_l * 2.0, pesos_l)
            r = lsq_linear(A * pesos_l[:, None], y * pesos_l, bounds=(lb, np.inf))
        for c, w in zip(plano.campos, r.x):
            c.peso = float(max(w, 1e-6))
        dose = calculo.normalizar_sem_minimo(plano, doses_um, grade, alvo)
        fracos = [c for c in plano.campos if c.mu < um_min and c.campo_pai is not None]
        if not fracos:
            break
        for c in fracos:
            avisos.append(f"{c.nome}: removido ({c.mu:.1f} UM < {um_min} UM)")
            plano.campos.remove(c)
            doses_um.pop(c.nome, None)
    return calculo.normalizar(plano, doses_um, grade, alvo)
