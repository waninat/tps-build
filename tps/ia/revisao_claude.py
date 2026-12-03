"""Revisão dos delineamentos por IA de verdade (o serviço de IA configurado em Ferramentas › Assistente de IA).
SRS-CON-056.

Para cada estrutura o TPS monta UMA imagem: até seis cortes axiais e os cortes coronal e sagital, recortados em
volta da estrutura, com o contorno desenhado. A IA olha as imagens, com os achados das regras e os números
(volume, extensão), e responde pela ferramenta `parecer_estruturas`: está certo, precisa de ajuste (escolhe as
correções de uma lista fixa, que o TPS executa numa cópia) ou é para alguém conferir. Quando há correção, o TPS
mostra o antes e o depois e a IA confirma ou recusa (`confirmar_correcoes`). Só correção confirmada vira `<nome>_IA`.

O que sai da clínica nesta função: recortes da TC em volta de cada órgão, com o contorno, e os nomes das
estruturas. Nunca o nome, o ID ou qualquer dado do cabeçalho DICOM. Só roda se "enviar recortes da TC" estiver
ligado na configuração do assistente; cada consulta fica registrada, com as imagens enviadas, em <dados>/ia/claude/.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import time

import numpy as np
from scipy import ndimage

from tps import paths
from tps.planejamento import assistente_claude as C

LADO = 256                       # pixels de cada quadro
POR_PEDIDO = 6                   # estruturas por chamada
JANELAS = {"mole": (40, 400), "pulmao": (-600, 1500), "osso": (400, 1800)}
JANELA_DO_ORGAO = {"pulmao_e": "pulmao", "pulmao_d": "pulmao", "traqueia": "pulmao", "femur_e": "osso",
                   "femur_d": "osso", "mandibula": "osso"}
OPS = ("regras", "acabamento_orgao", "fechar", "abrir", "expandir", "contrair", "maior_peca_por_corte",
       "preencher_buracos", "excluir_ar", "excluir_osso", "crescer_no_ar", "cortar_superior", "cortar_inferior")

SISTEMA = """Você é um dosimetrista/físico médico experiente revisando contornos feitos por segmentação automática
numa TC de planejamento de radioterapia, antes de o médico aprovar. Para cada estrutura você recebe UMA imagem
com quadros rotulados: A–F = cortes axiais (do mais inferior ao mais superior; a letra e o z em mm estão no canto),
COR = corte coronal e SAG = corte sagital pelo centro da estrutura. O contorno em revisão está em AMARELO. Nos
axiais, a esquerda da imagem é a DIREITA do paciente e o topo é ANTERIOR. Junto vêm o volume, a extensão e o que as
regras automáticas já encontraram.

Avalie cada estrutura como faria na estação de contorno: o contorno segue o órgão em todos os quadros? Sobra ou
falta (parte do órgão de fora, vazamento para tecido vizinho, ar ou osso)? Tem buracos, pedaços soltos, cortes
faltando, degraus? Começa e termina no nível anatômico certo? É o órgão que o nome diz, do lado certo?

Responda SEMPRE com a ferramenta `parecer_estruturas`, um item por estrutura:
- situacao "ok": pode seguir como está.
- situacao "ajustar": dá para corrigir com as operações disponíveis. Liste-as em `correcoes`, na ordem. O TPS aplica
  numa CÓPIA (a original não muda) e mostra o resultado para você confirmar.
- situacao "conferir": há problema, mas nenhuma operação resolve (ex.: órgão errado, nível superior errado sem
  referência, forma que só se corrige desenhando). Explique em `problemas` para quem vai revisar.

Operações (mm só onde indicado):
- regras: recorta no corpo, tira pedaços soltos pequenos, preenche buracos e interpola cortes faltando.
- acabamento_orgao: acabamento próprio do órgão, quando o campo `acabamento_disponivel` descreve um (coração numa
  peça só; luz inteira da traqueia; medula regularizada; mama unida e até a pele).
- fechar (mm 2–15): fecha reentrâncias e une pedaços próximos. abrir (mm 1–5): tira pontas e pontes finas.
- expandir / contrair (mm 1–5): margem uniforme no plano axial.
- maior_peca_por_corte, preencher_buracos.
- excluir_ar (tira o que é ar/pulmão de dentro do contorno), excluir_osso (tira osso denso).
- crescer_no_ar: o contorno cresce pelo ar ligado a ele (vias aéreas com a luz incompleta).
- cortar_superior / cortar_inferior (mm): remove essa altura na ponta de cima / de baixo.

Seja criterioso: contorno automático bom é o caso comum; não peça ajuste por diferenças de estilo de 1–2 mm. Não
invente achados que os quadros não mostram; se a imagem não permite decidir, diga isso em `problemas` e use
"conferir". Textos curtos, em português, citando os quadros (ex.: "quadros C e D: metade posterior da luz fora")."""

FERR_PARECER = {
    "name": "parecer_estruturas",
    "description": "Parecer da revisão: um item por estrutura recebida.",
    "input_schema": {"type": "object", "properties": {"estruturas": {"type": "array", "items": {
        "type": "object", "properties": {
            "estrutura": {"type": "string"},
            "situacao": {"type": "string", "enum": ["ok", "ajustar", "conferir"]},
            "problemas": {"type": "array", "items": {"type": "string"}},
            "correcoes": {"type": "array", "items": {"type": "object", "properties": {
                "op": {"type": "string", "enum": list(OPS)}, "mm": {"type": "number"}}, "required": ["op"]}}},
        "required": ["estrutura", "situacao"]}}}, "required": ["estruturas"]}}
FERR_CONFIRMAR = {
    "name": "confirmar_correcoes",
    "description": "Depois de ver o antes (amarelo) e o depois (ciano): aceitar ou recusar cada correção.",
    "input_schema": {"type": "object", "properties": {"estruturas": {"type": "array", "items": {
        "type": "object", "properties": {"estrutura": {"type": "string"}, "aceitar": {"type": "boolean"},
                                         "comentario": {"type": "string"}},
        "required": ["estrutura", "aceitar"]}}}, "required": ["estruturas"]}}


def disponivel() -> bool:
    c = C.config()
    return bool(c["chave"]) and c["ativo"] and bool(c.get("revisao_imagens"))


# ------------------------------------------------------------------------------------------------------- imagens
def _cinza(hu2: np.ndarray, janela: str) -> np.ndarray:
    c, w = JANELAS[janela]
    return (np.clip((hu2 - (c - w / 2)) / w, 0, 1) * 255).astype(np.uint8)


def _quadro(hu2, mascaras, cores, janela, dy, dx, rotulo):
    """Quadro LADO×LADO: imagem em tons de cinza com a proporção real (dy, dx em mm) e os contornos por cima."""
    from PIL import Image, ImageDraw
    h, w = hu2.shape
    alt, larg = h * dy, w * dx
    esc = LADO / max(alt, larg)
    th, tw = max(2, int(round(alt * esc))), max(2, int(round(larg * esc)))
    img = Image.fromarray(_cinza(hu2, janela)).resize((tw, th), Image.BILINEAR).convert("RGB")
    a = np.asarray(img).copy()
    for m2, cor in zip(mascaras, cores):
        if m2 is None or not m2.any():
            continue
        mm = np.asarray(Image.fromarray(m2.astype(np.uint8) * 255).resize((tw, th), Image.NEAREST)) > 0
        borda = mm & ~ndimage.binary_erosion(mm, iterations=2, border_value=1)
        a[borda] = cor
    tela = Image.new("RGB", (LADO, LADO), (0, 0, 0))
    tela.paste(Image.fromarray(a), ((LADO - tw) // 2, (LADO - th) // 2))
    d = ImageDraw.Draw(tela)
    d.rectangle([0, 0, 8 + 6 * len(rotulo), 13], fill=(0, 0, 0))
    d.text((3, 1), rotulo, fill=(255, 255, 255))
    return tela


def montar_imagem(hu: np.ndarray, m: np.ndarray, eixos: tuple, janela: str = "mole", depois: np.ndarray | None = None,
                  margem_mm: float = 25.0) -> tuple[bytes, list[str]]:
    """PNG 4×2 quadros da estrutura (amarelo) e, se dado, da versão corrigida (ciano). Devolve (png, rótulos)."""
    from PIL import Image
    x, y, z = (np.asarray(v, float) for v in eixos)
    dx, dy = abs(x[1] - x[0]), abs(y[1] - y[0])
    dz = abs(z[1] - z[0]) if len(z) > 1 else 3.0
    tudo = m if depois is None else (m | depois)
    kk, jj, ii = np.nonzero(tudo)
    mj, mi, mk = int(np.ceil(margem_mm / dy)), int(np.ceil(margem_mm / dx)), int(np.ceil(margem_mm / dz))
    j0, j1 = max(0, jj.min() - mj), min(m.shape[1], jj.max() + mj + 1)
    i0, i1 = max(0, ii.min() - mi), min(m.shape[2], ii.max() + mi + 1)
    k0, k1 = max(0, kk.min() - mk), min(m.shape[0], kk.max() + mk + 1)
    ks = np.unique(kk)
    ks = ks[np.argsort(z[ks])]
    esc = ks if len(ks) <= 6 else ks[np.unique(np.round(np.linspace(0, len(ks) - 1, 6)).astype(int))]
    cores = [(255, 235, 0), (0, 230, 255)]
    quadros, rot = [], []
    for n, k in enumerate(esc):
        r = f"{'ABCDEF'[n]} z={z[k]:.0f}"
        rot.append(r)
        quadros.append(_quadro(hu[k, j0:j1, i0:i1], [m[k, j0:j1, i0:i1], None if depois is None else depois[k, j0:j1, i0:i1]],
                               cores, janela, dy, dx, r))
    while len(quadros) < 6:
        quadros.append(Image.new("RGB", (LADO, LADO), (0, 0, 0)))
    jc, ic = int(round(jj.mean())), int(round(ii.mean()))
    sobe = slice(k1 - 1, k0 - 1 if k0 > 0 else None, -1) if z[-1] >= z[0] else slice(k0, k1)   # cranial em cima
    quadros.append(_quadro(hu[sobe, jc, i0:i1], [m[sobe, jc, i0:i1], None if depois is None else depois[sobe, jc, i0:i1]],
                           cores, janela, dz, dx, "COR"))
    quadros.append(_quadro(hu[sobe, j0:j1, ic], [m[sobe, j0:j1, ic], None if depois is None else depois[sobe, j0:j1, ic]],
                           cores, janela, dz, dy, "SAG"))
    tela = Image.new("RGB", (4 * LADO, 2 * LADO), (0, 0, 0))
    for n, q in enumerate(quadros[:6]):
        tela.paste(q, ((n % 3) * LADO, (n // 3) * LADO))
    tela.paste(quadros[6], (3 * LADO, 0))
    tela.paste(quadros[7], (3 * LADO, LADO))
    b = io.BytesIO()
    tela.save(b, format="PNG", optimize=True)
    return b.getvalue(), rot + ["COR", "SAG"]


# ------------------------------------------------------------------------------------------------------ correções
def _disco(r_mm, dy, dx):
    ry, rx = max(1, int(round(r_mm / dy))), max(1, int(round(r_mm / dx)))
    yy, xx = np.ogrid[-ry:ry + 1, -rx:rx + 1]
    return (yy * dy) ** 2 + (xx * dx) ** 2 <= max(r_mm, min(dy, dx)) ** 2


def _por_corte(m, fn):
    out = np.zeros_like(m)
    for k in np.nonzero(m.any(axis=(1, 2)))[0]:
        out[k] = fn(m[k])
    return out


def aplicar(m: np.ndarray, correcoes: list, hu: np.ndarray, corpo, passo_mm: tuple, z: np.ndarray, orgao: str,
            especifico=None) -> tuple[np.ndarray, list[str]]:
    """Executa as correções pedidas numa CÓPIA. Devolve (máscara, descrição do que foi feito)."""
    from tps.ia import revisao as R
    dz, dy, dx = (abs(float(v)) for v in passo_mm)
    c, feito = m.copy(), []
    z = np.asarray(z, float)
    for cr in (correcoes or [])[:6]:
        op = str(cr.get("op") or "")
        mm = float(cr.get("mm") or 0.0)
        if op == "regras":
            _corr, _a, n = R.revisar(orgao, c, corpo, passo_mm)
            if n is not None:
                c = n
                feito += _corr
            continue
        if op == "acabamento_orgao":
            if especifico is None:
                continue
            e = especifico[0](c)
            if e is not None and e.any():
                c = e
                feito.append(especifico[1])
            continue
        if op in ("fechar", "abrir", "expandir", "contrair"):
            lim = {"fechar": (2, 15), "abrir": (1, 5), "expandir": (1, 5), "contrair": (1, 5)}[op]
            mm = float(np.clip(mm or lim[0], *lim))
            d = _disco(mm, dy, dx)
            r = d.shape[0] // 2 + 1
            fn = {"fechar": lambda a: ndimage.binary_closing(np.pad(a, r), structure=d)[r:-r, r:-r] | a,
                  "abrir": lambda a: (lambda o: o if o.any() else a)(ndimage.binary_opening(a, structure=d)),
                  "expandir": lambda a: ndimage.binary_dilation(a, structure=d),
                  "contrair": lambda a: (lambda o: o if o.any() else a)(ndimage.binary_erosion(a, structure=d))}[op]
            c = _por_corte(c, fn)
            if corpo is not None:
                c &= corpo
            feito.append(f"{op} {mm:g} mm")
        elif op == "maior_peca_por_corte":
            from tps.ia.posprocessamento import _maior
            c = _por_corte(c, _maior)
            feito.append("uma peça por corte")
        elif op == "preencher_buracos":
            c = _por_corte(c, ndimage.binary_fill_holes)
            feito.append("buracos preenchidos")
        elif op == "excluir_ar":
            c &= ~(hu < -350)
            feito.append("ar retirado")
        elif op == "excluir_osso":
            c &= ~(hu > 250)
            feito.append("osso retirado")
        elif op == "crescer_no_ar":
            from tps.ia.posprocessamento import traqueia
            c = traqueia(c, hu, passo_mm)
            feito.append("cresceu pelo ar ligado ao contorno")
        elif op in ("cortar_superior", "cortar_inferior"):
            ks = np.nonzero(c.any(axis=(1, 2)))[0]
            mm = float(np.clip(mm, 0, 0.5 * (z[ks].max() - z[ks].min())))
            if mm > 0:
                c[(z > z[ks].max() - mm + 1e-3) if op == "cortar_superior" else (z < z[ks].min() + mm - 1e-3)] = False
                feito.append(f"{mm:g} mm retirados da ponta {'superior' if op == 'cortar_superior' else 'inferior'}")
        if not c.any():                                  # correção que apaga tudo não vale
            c = m.copy()
            return c, []
    return c, feito


# ---------------------------------------------------------------------------------------------------------- IA
def _img(png: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(png).decode("ascii")}}


def _chamar(cli, modelo, msgs, ferramenta, uso):
    r = cli.messages.create(model=modelo, max_tokens=6000, system=SISTEMA, tools=[ferramenta], messages=msgs,
                            tool_choice={"type": "tool", "name": ferramenta["name"]})
    u = getattr(r, "usage", None)
    if u is not None:
        uso["entrada"] += int(getattr(u, "input_tokens", 0) or 0)
        uso["saida"] += int(getattr(u, "output_tokens", 0) or 0)
    blocos = [C._bloco(b) for b in r.content]
    t = next((b for b in blocos if b.get("type") == "tool_use" and b.get("name") == ferramenta["name"]), None)
    if t is None:
        raise RuntimeError("a IA não devolveu o parecer")
    return (t.get("input") or {}).get("estruturas") or []


def revisar(itens: list[dict], hu: np.ndarray, corpo, eixos: tuple, passo_mm: tuple, voxel_cc: float,
            progresso=None) -> dict:
    """itens: [{orgao, estrutura, mascara, achados (regras), acabamento: (fn, descrição) | None}].
    Devolve {"estruturas": {nome: {situacao, problemas, feito, nova, comentario}}, modelo, uso_tokens, registro}."""
    c = C.config()
    if not disponivel():
        raise RuntimeError("revisão por IA não configurada")
    cli = C._cliente(c["chave"])
    z = np.asarray(eixos[2], float)
    uso, t0 = {"entrada": 0, "saida": 0}, time.time()
    pasta = paths.home() / "ia" / "claude" / f"revisao-{dt.datetime.now():%Y%m%d-%H%M%S-%f}"
    pasta.mkdir(parents=True, exist_ok=True)
    res, enviado = {}, []
    por_nome = {i["estrutura"]: i for i in itens}

    def bloco_da(i, depois=None, n=0):
        png, rot = montar_imagem(hu, i["mascara"], eixos, JANELA_DO_ORGAO.get(i["orgao"], "mole"), depois)
        arq = pasta / f"{n:02d}_{i['estrutura']}{'_depois' if depois is not None else ''}.png"
        try:
            arq.write_bytes(png)
        except OSError:
            pass
        ks = np.nonzero(i["mascara"].any(axis=(1, 2)))[0]
        dados = {"estrutura": i["estrutura"], "volume_cc": round(float(i["mascara"].sum()) * voxel_cc, 1),
                 "z_mm": [round(float(z[ks].min()), 1), round(float(z[ks].max()), 1)], "cortes": int(len(ks)),
                 "quadros": rot, "achados_das_regras": i.get("achados") or [],
                 "acabamento_disponivel": (i["acabamento"][1] if i.get("acabamento") else None)}
        if depois is not None:
            dados = {"estrutura": i["estrutura"], "volume_antes_cc": dados["volume_cc"],
                     "volume_depois_cc": round(float(depois.sum()) * voxel_cc, 1), "feito": i.get("_feito")}
        enviado.append({"dados": dados, "imagem": str(arq)})
        return [{"type": "text", "text": json.dumps(dados, ensure_ascii=False)}, _img(png)]

    n = 0
    for a in range(0, len(itens), POR_PEDIDO):
        lote = itens[a:a + POR_PEDIDO]
        if progresso:
            progresso(f"IA revisando os contornos… ({min(a + POR_PEDIDO, len(itens))}/{len(itens)})")
        conteudo = [{"type": "text", "text": "Revise estas estruturas e responda com parecer_estruturas."}]
        for i in lote:
            conteudo += bloco_da(i, n=n)
            n += 1
        for p in _chamar(cli, c["modelo"], [{"role": "user", "content": conteudo}], FERR_PARECER, uso):
            nome = str(p.get("estrutura") or "")
            if nome in por_nome and nome not in res:
                sit = p.get("situacao") if p.get("situacao") in ("ok", "ajustar", "conferir") else "conferir"
                res[nome] = {"situacao": sit, "problemas": [str(t)[:300] for t in p.get("problemas") or []][:6],
                             "correcoes": [q for q in p.get("correcoes") or [] if isinstance(q, dict) and q.get("op") in OPS],
                             "feito": [], "nova": None, "comentario": ""}
    for i in itens:                                     # sem parecer = alguém confere
        res.setdefault(i["estrutura"], {"situacao": "conferir", "problemas": ["a IA não deu parecer sobre esta estrutura"],
                                        "correcoes": [], "feito": [], "nova": None, "comentario": ""})
    # correções numa cópia, e a IA vê o antes e o depois
    pend = []
    for nome, r in res.items():
        if r["situacao"] != "ajustar":
            continue
        i = por_nome[nome]
        nova, feito = aplicar(i["mascara"], r["correcoes"], hu, corpo, passo_mm, z, i["orgao"], i.get("acabamento"))
        if not feito or int((nova ^ i["mascara"]).sum()) < max(20, int(0.01 * i["mascara"].sum())):
            r["situacao"] = "conferir"
            r["problemas"].append("as correções automáticas não mudaram o contorno: ajustar à mão")
            continue
        r["feito"], i["_feito"], i["_nova"] = feito, feito, nova
        pend.append(i)
    for a in range(0, len(pend), POR_PEDIDO):
        lote = pend[a:a + POR_PEDIDO]
        if progresso:
            progresso("IA conferindo as correções…")
        conteudo = [{"type": "text", "text": "Correções aplicadas numa cópia. Em cada imagem: AMARELO = original, CIANO = "
                     "corrigido (mesmos quadros; onde os dois coincidem aparece só o ciano). Aceite só se o corrigido ficou melhor que o original; responda com "
                     "confirmar_correcoes."}]
        for i in lote:
            conteudo += bloco_da(i, depois=i["_nova"], n=n)
            n += 1
        conf = {str(p.get("estrutura")): p for p in _chamar(cli, c["modelo"], [{"role": "user", "content": conteudo}],
                                                            FERR_CONFIRMAR, uso)}
        for i in lote:
            r, p = res[i["estrutura"]], conf.get(i["estrutura"]) or {}
            r["comentario"] = str(p.get("comentario") or "")[:300]
            if p.get("aceitar") is True:
                r["nova"] = i["_nova"]
            else:
                r["situacao"] = "conferir"
                r["problemas"].append("correção automática recusada na conferência" +
                                      (f": {r['comentario']}" if r["comentario"] else ""))
                r["feito"] = []
    registro = None
    try:
        registro = str(pasta / "revisao.json")
        (pasta / "revisao.json").write_text(json.dumps({
            "modelo": c["modelo"], "quando": dt.datetime.now().isoformat(), "enviado": enviado, "uso": uso,
            "parecer": {k: {q: v for q, v in r.items() if q != "nova"} | {"corrigida": r["nova"] is not None}
                        for k, r in res.items()}}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    except OSError:
        registro = None
    return {"estruturas": res, "modelo": c["modelo"], "uso_tokens": uso, "tempo_s": round(time.time() - t0, 1),
            "registro": registro}
