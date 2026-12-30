"""Restrições de dose por órgão (QUANTEC/ICRU, editáveis pela clínica) e nomes padronizados AAPM TG-263.

Os limites vêm de dados/restricoes/padrao_quantec.yaml; se existir <home>/restricoes/clinica.yaml, ele substitui o
padrão. Os nomes das estruturas do paciente são mapeados para o TG-263 (aceita nomes em português e variações
comuns: "MEDULA", "Pulmão D", "cabeca femoral esq"...). Pulmões e rins somam esquerdo + direito quando não há a
estrutura bilateral.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml

from tps import paths

PADRAO = Path(__file__).resolve().parents[2] / "dados" / "restricoes" / "padrao_quantec.yaml"

# (TG-263, aliases já normalizados: maiúsculas, sem acento, sem espaço/_/-)
_BASE = {
    "SpinalCord": ["MEDULA", "MEDULAESPINHAL", "MEDULAESPINAL", "CORD", "SPINALCORD"],
    "Brainstem": ["TRONCO", "TRONCOCEREBRAL", "TRONCOENCEFALICO", "BRAINSTEM"],
    "OpticChiasm": ["QUIASMA", "QUIASMAOPTICO", "CHIASM", "OPTICCHIASM"],
    "Cochlea": ["COCLEA", "COCHLEA"],
    "Parotid": ["PAROTIDA", "PAROTID"],
    "OpticNrv": ["NERVOOPTICO", "NOPTICO", "OPTICNERVE", "OPTICNRV"],
    "Larynx": ["LARINGE", "LARYNX"],
    "Esophagus": ["ESOFAGO", "ESOPHAGUS"],
    "Heart": ["CORACAO", "HEART"],
    "Lungs": ["PULMOES", "PULMAOTOTAL", "PULMOESTOTAL", "LUNGS", "LUNGTOTAL"],
    "Lung": ["PULMAO", "LUNG"],
    "Liver": ["FIGADO", "LIVER"],
    "Kidneys": ["RINS", "KIDNEYS"],
    "Kidney": ["RIM", "KIDNEY"],
    "Bowel_Small": ["INTESTINODELGADO", "DELGADO", "SMALLBOWEL", "BOWELSMALL"],
    "Bag_Bowel": ["ALCAS", "ALCASINTESTINAIS", "BOWELBAG", "BAGBOWEL", "CAVIDADEPERITONEAL"],
    "Rectum": ["RETO", "RECTUM"],
    "Bladder": ["BEXIGA", "BLADDER"],
    "PenileBulb": ["BULBOPENIANO", "BULBO", "PENILEBULB"],
    "Femur_Head": ["CABECAFEMORAL", "CABECADOFEMUR", "FEMUR", "FEMURHEAD", "FEMORALHEAD"],
    "Lens": ["CRISTALINO", "LENS"],
    "Brain": ["ENCEFALO", "CEREBRO", "BRAIN"],
    "Breast": ["MAMA", "BREAST"],
    "Glnd_Submand": ["SUBMANDIBULAR", "GLANDULASUBMANDIBULAR", "SUBMAND", "GLNDSUBMAND"],
    "Cavity_Oral": ["CAVIDADEORAL", "CAVORAL", "ORALCAVITY", "CAVITYORAL"],
    "Musc_Constrict": ["CONSTRITORES", "CONSTRITORESFARINGE", "CONSTRITOR", "PHARYNXCONSTRICTORS", "MUSCCONSTRICT"],
    "Bone_Mandible": ["MANDIBULA", "MANDIBLE", "BONEMANDIBLE"],
    "BrachialPlex": ["PLEXOBRAQUIAL", "BRACHIALPLEXUS", "BRACHIALPLEX"],
    "Eye": ["OLHO", "GLOBOOCULAR", "EYE"],
    "Pituitary": ["HIPOFISE", "PITUITARY"],
    "Hippocampus": ["HIPOCAMPO", "HIPPOCAMPUS"],
    "Stomach": ["ESTOMAGO", "STOMACH"],
    "Duodenum": ["DUODENO", "DUODENUM"],
    "Colon_Sigmoid": ["SIGMOIDE", "COLONSIGMOIDE", "SIGMOID", "COLONSIGMOID"],
    "Bone_Pelvic": ["MEDULAOSSEA", "MEDULAOSSEAPELVICA", "OSSOPELVICO", "OSSOSPELVICOS", "PELVICBONE", "BONEMARROW",
                    "BONEPELVIC"],
    "Anus": ["CANALANAL", "ANUS", "ANALCANAL"],
    "Trachea": ["TRAQUEIA", "TRACHEA"],
    "Thyroid": ["TIREOIDE", "TIROIDE", "THYROID"],
    "Lips": ["LABIOS", "LIPS"],
    "External": ["BODY", "CORPO", "EXTERNAL", "EXTERNO", "PELE", "SKIN", "CONTORNO"],
}
_LATERAIS = {"Cochlea", "Parotid", "OpticNrv", "Lung", "Kidney", "Femur_Head", "Lens", "Breast", "Glnd_Submand",
             "BrachialPlex", "Eye", "Hippocampus"}
_DIR = ("DIREITO", "DIREITA", "DIR", "D", "R", "RIGHT", "RT")
_ESQ = ("ESQUERDO", "ESQUERDA", "ESQ", "E", "L", "LEFT", "LT")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]", "", s)


def nome_tg263(nome: str) -> str | None:
    """Nome TG-263 da estrutura, ou None se não reconhecida (alvos ficam None: são tratados à parte)."""
    if re.fullmatch(r"[A-Z0-9_ ]+", nome or "") and nome in _todos_tg263():
        return nome
    n = _norm(nome)
    for tg, aliases in _BASE.items():
        for a in sorted(aliases, key=len, reverse=True):
            if n == a:
                return tg if tg not in _LATERAIS else None
            if tg in _LATERAIS and n.startswith(a):
                resto = n[len(a):]
                resto = re.sub(r"^(DO|DA|DE)", "", resto)
                if resto in _DIR:
                    return f"{tg}_R"
                if resto in _ESQ:
                    return f"{tg}_L"
    return None


def _todos_tg263():
    s = set()
    for tg in _BASE:
        s |= {f"{tg}_L", f"{tg}_R"} if tg in _LATERAIS else {tg}
    return s


CONJUNTOS = PADRAO.parent / "conjuntos"


def _pasta_conjuntos_clinica() -> Path:
    return paths.home() / "restricoes" / "conjuntos"


def conjuntos() -> list[dict]:
    """Conjuntos de restrições por sítio e fracionamento: os de fábrica (dados/restricoes/conjuntos) e os da
    clínica (<pasta de dados>/restricoes/conjuntos, mesmo formato; um arquivo de mesmo nome substitui o de fábrica).
    Cada item: id, nome, sitio, descricao, fonte, fracionamento, itens (lista legível), proprio."""
    achados: dict[str, tuple] = {}
    for pasta, proprio in ((CONJUNTOS, False), (_pasta_conjuntos_clinica(), True)):
        if not pasta.is_dir():
            continue
        for f in sorted(pasta.glob("*.yaml")):
            try:
                d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            except Exception:  # noqa: BLE001
                continue
            if isinstance(d, dict) and d.get("nome") and (d.get("orgaos") or d.get("alvo")):
                achados[f.stem] = (d, proprio)
    out = []
    for cid, (d, proprio) in sorted(achados.items(), key=lambda kv: (str(kv[1][0].get("sitio", "")), kv[0])):
        itens = [f"alvo: {c['metrica']} {c['op']} {c['valor']:g}" for c in d.get("alvo") or []]
        for org, lista in (d.get("orgaos") or {}).items():
            itens += [f"{org}: {c['metrica'].replace('_cc', ' (cm³)')} {c['op']} {c['valor']:g}"
                      + (" (objetivo)" if c.get("tipo") == "objetivo" else "") for c in lista]
        out.append({"id": cid, "nome": d["nome"], "sitio": str(d.get("sitio", "")), "descricao": str(d.get("descricao", "")),
                    "fonte": str(d.get("fonte", "")), "fracionamento": d.get("fracionamento") or None, "itens": itens,
                    "proprio": proprio})
    return out


def carregar_conjunto(cid: str) -> dict:
    for pasta in (_pasta_conjuntos_clinica(), CONJUNTOS):
        f = pasta / f"{cid}.yaml"
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", str(cid) or "") and f.is_file():
            d = yaml.safe_load(f.read_text(encoding="utf-8"))
            d["_arquivo"], d["_id"] = str(f), cid
            return d
    raise ValueError(f"Conjunto de restrições {cid!r} não existe")


def _cabe(fr: dict | None, dose_total: float, fracoes: int) -> bool:
    if not fr or not fracoes:
        return False
    dpf = float(dose_total) / max(int(fracoes), 1)
    return (float(fr.get("dose_fracao_min", 0)) - 1e-6 <= dpf <= float(fr.get("dose_fracao_max", 1e9)) + 1e-6
            and int(fr.get("fracoes_min", 0)) <= int(fracoes) <= int(fr.get("fracoes_max", 10 ** 6)))


def _sitio_do_nome(texto: str) -> str:
    """Sítio provável pelo nome do alvo/plano/template (só para ordenar as sugestões)."""
    n = _norm(texto or "")
    for sitio, chaves in (("Mama", ("MAMA", "BREAST", "PLASTR", "FSC")), ("Pelve", ("PROST", "PELV", "RETO", "COLO", "BEXIGA", "GINEC")),
                          ("Tórax", ("PULM", "LUNG", "ESOF", "TORAX", "MEDIAST")), ("SNC", ("ENCEF", "CEREB", "BRAIN", "SNC", "CRANIO")),
                          ("Cabeça e pescoço", ("CABECA", "PESCOCO", "LARING", "FARING", "ORO", "HN"))):
        if any(c in n for c in chaves):
            return sitio
    return ""


def sugerir(dose_total: float, fracoes: int, sitio: str = "", texto: str = "") -> list[dict]:
    """Os conjuntos, com `combina` (fracionamento do plano dentro da faixa do conjunto) e `do_sitio`; os que
    combinam nas duas coisas vêm primeiro e o primeiro deles leva `sugerido`."""
    sit = _norm(sitio or "") or _norm(_sitio_do_nome(texto))
    lista = []
    for c in conjuntos():
        c = dict(c, combina=_cabe(c["fracionamento"], dose_total, fracoes),
                 do_sitio=bool(sit) and _norm(c["sitio"]) == sit)
        lista.append(c)
    lista.sort(key=lambda c: (not (c["combina"] and c["do_sitio"]), not c["combina"], not c["do_sitio"], c["nome"]))
    if lista and lista[0]["combina"] and (lista[0]["do_sitio"] or not sit):
        unico = sum(1 for c in lista if c["combina"] and (c["do_sitio"] or not sit)) == 1
        lista[0]["sugerido"] = bool(lista[0]["do_sitio"] or unico)
    return lista


def carregar(arquivo: Path | None = None) -> dict:
    if arquivo is None:
        clin = paths.home() / "restricoes" / "clinica.yaml"
        arquivo = clin if clin.exists() else PADRAO
    dados = yaml.safe_load(Path(arquivo).read_text(encoding="utf-8"))
    dados["_arquivo"] = str(arquivo)
    return dados


def metrica(doses: np.ndarray, voxel_cc: float, m: str, prescricao_gy: float) -> float:
    """Valor da métrica (Gy, % ou cm³). D<n>% e V<n>% no alvo são relativos à prescrição."""
    d = np.sort(np.asarray(doses, float))[::-1]
    if d.size == 0:
        return float("nan")
    vol = d.size * voxel_cc
    if m == "Dmean":
        return float(d.mean())
    if m == "Dmax":
        return float(d[0])
    r = re.fullmatch(r"D([\d.]+)cc", m)
    if r:
        n = max(1, int(np.ceil(float(r.group(1)) / voxel_cc)))
        return float(d[min(n, d.size) - 1])
    r = re.fullmatch(r"D([\d.]+)%", m)
    if r:
        return float(np.percentile(d, 100 - float(r.group(1))))
    r = re.fullmatch(r"V([\d.]+)Gy(_cc)?", m)
    if r:
        v = float((d >= float(r.group(1))).sum())
        return v * voxel_cc if r.group(2) else v / d.size * 100
    r = re.fullmatch(r"V([\d.]+)%", m)
    if r:
        return float((d >= float(r.group(1)) / 100 * prescricao_gy).sum()) / d.size * 100
    raise ValueError(f"métrica desconhecida: {m}")


@dataclass
class Resultado:
    estrutura: str
    tg263: str
    metrica: str
    op: str
    limite: float
    valor: float
    unidade: str
    tipo: str
    fonte: str
    ok: bool
    obs: str = ""

    def json(self):
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


@dataclass
class Avaliacao:
    resultados: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    protocolo: str = ""

    def json(self):
        return {"protocolo": self.protocolo, "avisos": self.avisos,
                "resultados": [r.json() for r in self.resultados],
                "falhas_limite": sum(1 for r in self.resultados if not r.ok and r.tipo == "limite"),
                "falhas_objetivo": sum(1 for r in self.resultados if not r.ok and r.tipo != "limite")}


METRICA_RE = r"Dmean|Dmax|D[\d.]+cc|D[\d.]+%|V[\d.]+Gy(_cc)?|V[\d.]+%"


def validar_restricao(r: dict, estruturas) -> dict:
    """Restrição própria do usuário: {estrutura, metrica, op, valor, tipo}. Devolve normalizada ou ValueError."""
    m = str(r.get("metrica", "")).strip().replace(",", ".").replace(" ", "")
    if m.upper() == "DMAX":
        m = "Dmax"
    if m.upper() == "DMEAN" or m.upper() == "DMED":
        m = "Dmean"
    if not re.fullmatch(METRICA_RE, m):
        raise ValueError(f"Métrica {m!r} inválida: use Dmean, Dmax, D0.03cc, D2cc, D95%, V20Gy, V20Gy_cc ou V95%")
    est = str(r.get("estrutura", ""))
    if est not in estruturas:
        raise ValueError(f"Estrutura {est} não existe")
    op = r.get("op", "<=")
    if op not in ("<=", ">="):
        raise ValueError("Operador deve ser <= ou >=")
    try:
        valor = float(str(r.get("valor")).replace(",", "."))
    except (TypeError, ValueError) as e:
        raise ValueError("Valor do limite inválido") from e
    tipo = r.get("tipo", "limite")
    if tipo not in ("limite", "objetivo"):
        tipo = "limite"
    un = "cm³" if m.endswith("_cc") else ("%" if m.startswith("V") else "Gy")
    return {"estrutura": est, "metrica": m, "op": op, "valor": valor, "tipo": tipo, "unidade": un,
            "fonte": str(r.get("fonte") or "usuário")[:60]}


def salvar_na_clinica(r: dict) -> Path:
    """Acrescenta a restrição ao protocolo da clínica (<home>/restricoes/clinica.yaml; criado a partir do padrão)."""
    tg = nome_tg263(r["estrutura"])
    if not tg:
        raise ValueError(f"{r['estrutura']}: nome não reconhecido no TG-263 — a restrição só pode ficar neste plano")
    arq = paths.home() / "restricoes" / "clinica.yaml"
    arq.parent.mkdir(parents=True, exist_ok=True)
    dados = yaml.safe_load((arq if arq.exists() else PADRAO).read_text(encoding="utf-8"))
    if not arq.exists():
        dados["nome"] = "Protocolo da clínica (baseado no QUANTEC)"
    item = {k: r[k] for k in ("metrica", "op", "valor", "tipo")}
    item["fonte"] = r.get("fonte") or "clínica"
    lista = dados.setdefault("orgaos", {}).setdefault(tg, [])
    if not any(all(x.get(k) == item[k] for k in ("metrica", "op", "valor")) for x in lista):
        lista.append(item)
    arq.write_text(yaml.safe_dump(dados, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return arq


def avaliar(doses: dict, voxel_cc: float, prescricao_gy: float, fracoes: int, alvo: str | None,
            protocolo: dict | None = None, extras: list | None = None, lados: dict | None = None) -> Avaliacao:
    """doses: {nome da estrutura: doses dos voxels (Gy, total do plano)}. extras: restrições próprias do plano."""
    prot = protocolo or carregar()
    av = Avaliacao(protocolo=prot.get("nome", ""))
    dpf = prescricao_gy / max(fracoes, 1)
    fr = prot.get("fracionamento")
    if fr:
        if not _cabe(fr, prescricao_gy, fracoes):
            av.avisos.append(f"O conjunto “{prot.get('nome', '')}” foi feito para outro fracionamento "
                             f"({fr.get('dose_fracao_min')}–{fr.get('dose_fracao_max')} Gy/fração, "
                             f"{fr.get('fracoes_min')}–{fr.get('fracoes_max')} frações); o plano tem {dpf:.2f} Gy × "
                             f"{fracoes}. Troque o conjunto de restrições do plano.")
    elif not 1.7 <= dpf <= 2.2:
        av.avisos.append(f"Dose por fração {dpf:.2f} Gy: os limites QUANTEC valem para 1,8–2,0 Gy/fração. "
                         "Converta para EQD2 ou use um conjunto de restrições próprio do fracionamento "
                         "(Avaliação › Restrições › conjunto do plano).")
    if alvo and alvo in doses:
        for c in prot.get("alvo", []):
            v = metrica(doses[alvo], voxel_cc, c["metrica"], prescricao_gy)
            if c["metrica"].startswith("D") and (c["metrica"].endswith("%") or "prescri" in str(c.get("unidade", ""))):
                v = v / prescricao_gy * 100
            av.resultados.append(_res(alvo, "alvo", c, v))
    por_tg = {}
    for nome in doses:
        tg = nome_tg263(nome)
        if tg and tg != "External":
            por_tg.setdefault(tg, []).append(nome)
    for bil, (e, d) in (("Lungs", ("Lung_L", "Lung_R")), ("Kidneys", ("Kidney_L", "Kidney_R"))):
        if bil not in por_tg and e in por_tg and d in por_tg:
            por_tg[bil] = por_tg[e] + por_tg[d]
    # órgão do lado do alvo / do lado oposto (ex.: pulmão ipsilateral na mama): quem chama diz qual é qual
    orgaos = dict(prot.get("orgaos", {}))
    for chave in [k for k in orgaos if k.endswith(("_Ipsi", "_Contra"))]:
        real = (lados or {}).get(chave)
        base = chave.rsplit("_", 1)[0]
        if real and real not in por_tg and real in doses:    # estrutura sem lado no nome (ex.: "MAMA CONTRA")
            por_tg[real] = [real]
        if real and real in por_tg:
            rotulo = "ipsilateral" if chave.endswith("_Ipsi") else "contralateral"
            orgaos.setdefault(real, [])
            orgaos[real] = list(orgaos[real]) + [dict(c, _obs=rotulo) for c in orgaos[chave]]
        elif f"{base}_L" in por_tg or f"{base}_R" in por_tg:
            av.avisos.append(f"{chave}: não foi possível saber o lado do alvo; limite não avaliado")
        del orgaos[chave]
    for tg, lista in sorted(por_tg.items()):
        for c in orgaos.get(tg, []):
            dd = np.concatenate([np.asarray(doses[n]) for n in lista])
            v = metrica(dd, voxel_cc, c["metrica"], prescricao_gy)
            r = _res(" + ".join(lista), tg, c, v)
            if tg in ("Lungs", "Kidneys") and len(lista) > 1:
                r.obs = "soma de esquerdo + direito"
            if tg == "Lungs" and not fr:
                r.obs = (r.obs + "; " if r.obs else "") + "QUANTEC: pulmões menos GTV"
            if c.get("_obs"):
                r.obs = (r.obs + "; " if r.obs else "") + c["_obs"]
            av.resultados.append(r)
    for k, c in enumerate(extras or []):
        if c["estrutura"] not in doses:
            av.avisos.append(f"Restrição própria em {c['estrutura']}: estrutura sem volume")
            continue
        v = metrica(doses[c["estrutura"]], voxel_cc, c["metrica"], prescricao_gy)
        r = _res(c["estrutura"], nome_tg263(c["estrutura"]) or "—", {**c, "fonte": c.get("fonte", "usuário")}, v)
        r.obs = "própria do plano"
        av.resultados.append(r)
        r.__dict__["extra"] = k
    return av


def _res(nome, tg, c, v):
    lim = float(c["valor"])
    ok = (v <= lim + 1e-9) if c["op"] == "<=" else (v >= lim - 1e-9)
    m = c["metrica"]
    un = c.get("unidade") or ("cm³" if m.endswith("_cc") else "%" if m.startswith("V") else "Gy")
    return Resultado(nome, tg, m.replace("_cc", " (cm³)"), c["op"], lim, float(v), un, c.get("tipo", "limite"),
                     str(c.get("fonte", "")), bool(ok))
