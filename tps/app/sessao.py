"""Estado de um caso aberto na interface: imagens, estruturas, máquina, plano, dose. SRS-UI-001..040.

Toda a física fica nos módulos de planejamento; aqui só se orquestra e se prepara o que a tela desenha.
"""
from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import io
import json
import shutil
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pydicom
import yaml
from contourpy import contour_generator
from PIL import Image

from tps import paths
from tps.dicom_io.rtstruct import dvh, rasterize, read_rtstruct
from tps.engine.beam_model import BeamModelParams
from tps.engine.geometry import beam_frame
from tps.exportacao.rtdose import exportar_rtdose
from tps.exportacao.rtplan import exportar_rtplan, referencia_do_ct
from tps.exportacao.validacao_iod import conferir_rtplan
from tps.imaging.ct import CTVolume, read_ct_series
from tps.imaging.hu_ed import HUtoED
from tps.planejamento import calculo
from tps.planejamento.ajuste_mlc import (Margem, OpcoesAjuste, ajustar, bev_da_estrutura, grade_bev,
                                        otimizar_colimador, verificar_mecanica)
from tps.planejamento.compensador import compensar
from tps.planejamento.conformacao import Colimacao
from tps.planejamento.modelo import Campo, Plano, Prescricao
from tps.planejamento.otimizacao3d import field_in_field, indice_homogeneidade, otimizar_pesos
from tps.planejamento.plano_2d import CampoRetangular, FantomaVirtual, campo_de_retangulo
from tps.planejamento.um_tabela import TabelasFeixe, conferir_plano

RAIZ = Path(__file__).resolve().parents[2]
PALETA = [(230, 25, 75), (60, 180, 75), (255, 225, 25), (0, 130, 200), (245, 130, 48), (145, 30, 180),
          (70, 240, 240), (240, 50, 230), (210, 245, 60), (250, 190, 190), (0, 128, 128), (170, 110, 40)]
NIVEIS_ISODOSE = [30, 50, 70, 80, 90, 95, 100, 105, 107, 110]


def _resumir_entrega(itens: list[dict]) -> list[dict]:
    """Agrupa os pontos da conferência de entregabilidade por feixe e mensagem (sem repetir cada ponto de controle)."""
    import re as _re
    grupos: dict = {}
    for i in itens:
        chave = (i["gravidade"], i["feixe"], _re.sub(r"[\d.]+", "#", i["msg"]))
        g = grupos.setdefault(chave, {"gravidade": i["gravidade"], "feixe": i["feixe"], "msg": i["msg"], "n": 0})
        g["n"] += 1
    return sorted(grupos.values(), key=lambda g: (g["gravidade"] != "erro", g["feixe"]))


def mover_para_lixeira(arq: Path) -> Path | None:
    """Move um plano salvo para <home>/planos/lixeira (com data/hora no nome): apagado, mas recuperável."""
    arq = Path(arq)
    if not arq.exists():
        return None
    lixo = paths.home() / "planos" / "lixeira"
    lixo.mkdir(parents=True, exist_ok=True)
    destino = lixo / f"{arq.stem}_{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    shutil.move(str(arq), str(destino))
    return destino


def _limpo(o):
    """Estrutura só com tipos do JSON (números do numpy viram números do Python)."""
    if isinstance(o, dict):
        return {str(k): _limpo(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_limpo(v) for v in o]
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, float) and not np.isfinite(o):
        return None
    return o


class ErroUsuario(ValueError):
    """Erro que a tela mostra ao usuário como está."""


def maquinas_disponiveis() -> list[dict]:
    out = []
    for f in sorted((RAIZ / "dados/maquinas").glob("*/maquina.yaml")):
        raw = yaml.safe_load(f.read_text(encoding="utf-8"))
        energias = [d.name for d in f.parent.iterdir() if (d / "modelo/modelo_6MV.yaml").exists() or
                    any(d.glob("modelo/modelo_*.yaml"))]
        out.append({"id": raw["id"], "nome": f"{raw.get('vendor', '')} {raw.get('model', '')} — {raw['id']}",
                    "energias": sorted(energias), "mlc": raw["collimation"]["mlc"].get("preset", "")})
    return out


@dataclass
class Maquina:
    id: str
    raw: dict
    colim: Colimacao
    modelo: BeamModelParams
    tabelas: TabelasFeixe | None
    nome_dicom: str
    energia: str

    @classmethod
    def carregar(cls, maquina_id: str, energia: str = "6MV") -> "Maquina":
        pasta = RAIZ / "dados/maquinas" / maquina_id
        raw = yaml.safe_load((pasta / "maquina.yaml").read_text(encoding="utf-8"))
        colim = Colimacao.de_maquina(raw)
        modelo = BeamModelParams.load(pasta / energia / "modelo" / f"modelo_{energia}.yaml")
        cgy = float(modelo.ref.get("cGy_por_MU_dmax", 1.0)) if modelo.ref else 1.0
        dmax = float(modelo.ref.get("prof_calibracao_dmax_mm", 15.0)) if modelo.ref else 15.0
        try:
            tab = TabelasFeixe.ler(pasta / energia, cgy, dmax)
        except FileNotFoundError:
            tab = None
        nomes = [n for n in raw.get("dicom_machine_names", []) if n and n != "CONFIRMAR"]
        return cls(maquina_id, raw, colim, modelo, tab, nomes[0] if nomes else maquina_id.upper()[:16], energia)


@dataclass
class Estrutura:
    nome: str
    tipo: str
    cor: tuple
    mascara: np.ndarray                      # na grade de dose
    contornos: list = field(default_factory=list)   # polígonos do RTSTRUCT [n, 3] (para o corte axial exato)


def _densidade(val) -> tuple[float, str]:
    """Densidade atribuída: número (forçar) ou {"valor", "modo"} (forcar | preencher)."""
    if isinstance(val, dict):
        return float(val.get("valor", 1.0)), str(val.get("modo", "forcar"))
    return float(val), "forcar"


class Sessao:
    @property
    def progresso(self) -> str | None:
        return self._progresso

    @progresso.setter
    def progresso(self, msg: str | None) -> None:
        if msg and msg != self._progresso:                # cada etapa vai para tps_saida.log, com a memória
            from tps.diagnostico import registrar
            registrar(f"[{self.nome or self.id}] {msg}")
        self._progresso = msg
        ev = self.__dict__.get("_cancelar")                # tarefa em segundo plano cancelada pelo usuário
        if msg and ev is not None and ev.is_set():
            raise ErroUsuario("Cancelado pelo usuário")

    def __init__(self):
        self.id = uuid.uuid4().hex[:12]
        self.nome = ""
        self.tipo = ""                        # ct | fantoma
        self.ct: CTVolume | None = None
        self.derivadas: dict = {}
        self.editadas: set = set()               # estruturas com contorno criado/alterado no TPS
        self.desfazer_pilha: list = []           # (nome, contornos anteriores) para desfazer
        self.planos_dicom: list = []
        self.dose_ref: dict | None = None        # dose de outro TPS (RTDOSE importado), na grade de dose
        self.pasta_ct: Path | None = None
        self.arquivo_rs: Path | None = None
        self.curva: HUtoED | None = None
        self.grade: calculo.GradeDose | None = None
        self.estruturas: dict[str, Estrutura] = {}
        self.maquina: Maquina | None = None
        self.plano: Plano | None = None
        self.paciente = {"id": "", "nome": ""}
        self.isocentro: tuple | None = None
        self.doses_um: dict = {}
        self.dose_fx: np.ndarray | None = None
        self.dose_vista: dict = {}                       # "soma" / "dif": doses só para ver (não são planos)
        self._progresso: str | None = None                # etapa de um cálculo longo (IMRT), lida sem trava
        self.resultado: dict = {}
        self.dose_atualizada = False
        self.avisos: list[str] = []
        self.outros_planos: dict = {}            # rótulo → estado guardado (vários planos no mesmo CT)
        self.log: list[str] = []

    # ================================================================== carregamento
    def carregar_ct(self, pasta: str | Path, curva: str = "siemens_spirit_oncomed", voxel_mm: float = 3.0,
                    sem_rtstruct: bool = True):
        """sem_rtstruct=True (padrão): TC sem estruturas abre com o BODY automático (TC direto do tomógrafo)."""
        pasta = Path(pasta)
        if not pasta.is_dir():
            raise ErroUsuario(f"Pasta não encontrada: {pasta}")
        try:
            self.ct = read_ct_series(pasta)
        except (ValueError, NotImplementedError) as e:
            raise ErroUsuario(str(e)) from e
        self.mar_info = self._aplicar_mar_gravado(pasta)     # redução de artefato metálico feita antes neste caso
        if (self.ct.patient_position or "HFS") != "HFS":
            raise ErroUsuario(f"Posição do paciente {self.ct.patient_position}: esta versão só aceita HFS")
        rs, cands = None, []
        for f in sorted(p for p in pasta.iterdir() if p.is_file()):
            try:
                ds = pydicom.dcmread(str(f), stop_before_pixels=True, force=True)
            except Exception:
                continue
            if getattr(ds, "Modality", "") == "RTSTRUCT":
                ref = getattr(ds, "ReferencedFrameOfReferenceSequence", None)
                fr = str(ref[0].get("FrameOfReferenceUID", "")) if ref else ""
                if fr not in ("", self.ct.frame_of_reference):
                    continue                              # de outro referencial (ex.: outra TC na pasta)
                aprovado = str(getattr(ds, "ApprovalStatus", "") or "").upper() == "APPROVED"
                cands.append((aprovado, f.stat().st_mtime, f, ds))
        if cands:                     # vários RTSTRUCT (automático, do médico…): o aprovado mais recente, senão o último
            _, _, rs, ds = max(cands, key=lambda t: (t[0], t[1]))
            self.paciente = {"id": str(getattr(ds, "PatientID", "")), "nome": str(getattr(ds, "PatientName", ""))}
            self.estruturas_aprovadas = None
            if str(getattr(ds, "ApprovalStatus", "") or "").upper() == "APPROVED":
                d_, t_ = str(getattr(ds, "ReviewDate", "") or ""), str(getattr(ds, "ReviewTime", "") or "")
                self.estruturas_aprovadas = {
                    "por": str(getattr(ds, "ReviewerName", "") or "sistema externo"),
                    "quando": f"{d_[:4]}-{d_[4:6]}-{d_[6:8]} {t_[:2]}:{t_[2:4]}" if len(d_) == 8 else d_,
                    "nomes": [str(r.ROIName) for r in getattr(ds, "StructureSetROISequence", [])]}
        elif sem_rtstruct:
            ds0 = pydicom.dcmread(str(next(f for f in sorted(pasta.iterdir()) if f.is_file() and self._e_ct(f))),
                                  stop_before_pixels=True, force=True)
            self.paciente = {"id": str(getattr(ds0, "PatientID", "")), "nome": str(getattr(ds0, "PatientName", ""))}
        else:
            raise ErroUsuario("Nenhum RTSTRUCT na pasta: exporte o CT junto com os contornos")
        self.tipo, self.pasta_ct, self.arquivo_rs = "ct", pasta, rs
        self.secundaria = None                         # fusão: TC secundária (outro caso não herda)
        if not hasattr(self, "estruturas_aprovadas") or rs is None:
            self.estruturas_aprovadas = None
        self.curva = HUtoED.from_csv(curva)
        estruturas_rs = read_rtstruct(rs) if rs is not None else []
        if rs is None:                                    # TC sem contornos: BODY automático define a grade
            from tps.planejamento import contorno as K
            corpo = K.corpo_3d(self.ct.hu)
            if corpo.any():
                cx, cy, cz = self.ct.axes()
                jj, ii = np.nonzero(corpo.any(axis=0))
                m = 30.0
                self._caixa_sem_rs = ((max(cx[0], cx[ii.min()] - m), min(cx[-1], cx[ii.max()] + m)),
                                      (max(cy[0], cy[jj.min()] - m), min(cy[-1], cy[jj.max()] + m)), (cz[0], cz[-1]))
        # grade de dose só em volta do contorno externo (+3 cm para bolus e penumbra): o CT costuma ter 50 cm de
        # campo de visão e a mesa; recortar deixa o cálculo 2–3× mais rápido sem mudar a dose no paciente
        caixa = None
        ext = next((e for e in estruturas_rs if (e.rt_type or "").upper() == "EXTERNAL" and e.contours), None)
        if ext is not None:
            pts = np.concatenate([np.asarray(c, float) for c in ext.contours])
            cx, cy, cz = self.ct.axes()
            m = 30.0
            caixa = ((max(cx[0], pts[:, 0].min() - m), min(cx[-1], pts[:, 0].max() + m)),
                     (max(cy[0], pts[:, 1].min() - m), min(cy[-1], pts[:, 1].max() + m)),
                     (cz[0], cz[-1]))
        if rs is None:
            caixa = getattr(self, "_caixa_sem_rs", None)
        self.grade = calculo.grade_de_dose(self.ct, self.curva, voxel_mm, caixa)
        g = self.grade
        self.estruturas = {}
        self.derivadas = {}
        for k, s in enumerate(estruturas_rs):
            m = rasterize(s, g.x, g.y, g.z)
            cor = tuple(int(c) for c in s.color) if s.color else PALETA[k % len(PALETA)]
            self.estruturas[s.name] = Estrutura(s.name, s.rt_type or "", cor, m, s.contours)
        ext_tc = self._extensao_da_pasta()               # TC estendida no TPS: o externo do RTSTRUCT acompanha
        if rs is not None and (ext_tc["pes"] or ext_tc["cabeca"]):
            for nome in self._estender_externo(ext_tc["pes"], ext_tc["cabeca"]):
                self._rasterizar(self.estruturas[nome])
                self.editadas.add(nome)
        self.nome = self.paciente["nome"] or pasta.name
        self.eta_ct = self.grade.eta.copy()
        self._mascarar_fora_do_corpo()
        from tps.importacao.rtplan import listar_planos
        try:
            self.planos_dicom = [q for q in listar_planos(pasta)
                                 if q["frame_of_reference"] in ("", self.ct.frame_of_reference)]
        except Exception:  # noqa: BLE001
            self.planos_dicom = []
        if rs is None:
            self.corpo_automatico("BODY")
        if self.ct.avisos:                               # o que a leitura da TC deixou de fora
            self.avisos = list(self.avisos or []) + [f"TC: {a}" for a in self.ct.avisos]
        self._registrar(f"CT carregado: {pasta} ({self.ct.hu.shape[0]} cortes), "
                        f"{'RTSTRUCT ' + rs.name if rs else 'sem RTSTRUCT (BODY automático)'}"
                        + (f"; {len(self.planos_dicom)} plano(s) DICOM na pasta" if self.planos_dicom else ""))

    def criar_fantoma(self, tipo: str, largura: float, espessura: float, comprimento: float,
                      contorno: list | None = None, voxel_mm: float = 3.0, paciente_id: str = "",
                      paciente_nome: str = "", reutilizar: str | Path | None = None):
        f = FantomaVirtual(tipo, largura, espessura, comprimento, contorno)
        try:
            self.grade = f.grade(voxel_mm)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        g = self.grade
        self.paciente = {"id": paciente_id or "SEM_ID", "nome": paciente_nome}
        # CT virtual em DICOM: o plano 2D fica com geometria de paciente, como um plano de CT (o Mosaiq recebe o
        # mesmo tipo de objeto). A série é marcada como fantoma virtual para ninguém confundir com imagem real.
        from tps.casos_teste import exportar_volume
        if reutilizar and Path(reutilizar).is_dir():
            pasta = Path(reutilizar)                       # plano reaberto: mesmas imagens, mesmos UIDs
        else:
            pasta = paths.home() / "fantomas" / self.id
            hu = np.where(g.eta > 0.01, (g.eta - 1.0) * 1000.0, -1000.0).astype(np.float32)
            exportar_volume(pasta, hu, g.x, g.y, g.z, {"CORPO": (g.eta > 0.5, "EXTERNAL", (0, 200, 0))},
                            (paciente_nome or "SEM^NOME", self.paciente["id"]),
                            descricao="FANTOMA VIRTUAL - NAO E IMAGEM DO PACIENTE")
        from tps.imaging.ct import read_ct_series
        self.ct = read_ct_series(pasta)
        self.pasta_ct, self.arquivo_rs = pasta, pasta / "RS.dcm"
        self.fantoma = f
        self.tipo = "fantoma"
        self.estruturas = {"CORPO": Estrutura("CORPO", "EXTERNAL", (0, 200, 0), g.eta > 0.5)}
        self.derivadas = {}
        self.nome = paciente_nome or "Plano 2D"
        self._registrar(f"Fantoma virtual {tipo} {largura}×{espessura}×{comprimento} mm")

    def definir_maquina(self, maquina_id: str, energia: str = "6MV"):
        try:
            self.maquina = Maquina.carregar(maquina_id, energia)
        except FileNotFoundError as e:
            raise ErroUsuario(f"Máquina sem modelo comissionado: {e}") from e
        self._registrar(f"Máquina {maquina_id} {energia}")
        if self.plano:
            self.plano.maquina_id, self.plano.nome_dicom_maquina = maquina_id, self.maquina.nome_dicom
            self.dose_atualizada = False

    # ================================================================== plano e campos
    def importar_plano(self, arquivo: str) -> dict:
        """Importa um RTPLAN da pasta do CT (ex.: plano do Monaco) como plano novo, editável, com as UM originais.
        A dose do RTDOSE correspondente fica como referência para comparação (DVH e gama)."""
        from tps.importacao.rtplan import ler_dose, ler_plano
        if self.tipo != "ct" or self.pasta_ct is None:
            raise ErroUsuario("Carregue o CT do paciente antes de importar o plano")
        info = next((q for q in self.planos_dicom if q["arquivo"] == arquivo), None)
        if info is None:
            raise ErroUsuario(f"Plano {arquivo} não está na pasta do CT (ou é de outro referencial)")
        try:
            r = ler_plano(self.pasta_ct / arquivo)
        except (ValueError, AttributeError, KeyError, IndexError) as e:
            raise ErroUsuario(f"Não consegui ler o plano: {e}") from e
        if not r["campos"]:
            raise ErroUsuario("O plano não tem campos de tratamento importáveis")
        # máquina pelo TreatmentMachineName
        alvo_maq = None
        for mq in maquinas_disponiveis():
            raw = yaml.safe_load((RAIZ / "dados/maquinas" / mq["id"] / "maquina.yaml").read_text(encoding="utf-8"))
            if r["maquina"] in (raw.get("dicom_machine_names") or []):
                alvo_maq = mq["id"]
                break
        if alvo_maq is None:
            raise ErroUsuario(f"Máquina \"{r['maquina']}\" do plano não está cadastrada no TPS "
                              "(dicom_machine_names em maquina.yaml)")
        energia = f"{int(round(r['campos'][0].energia_mv))}MV"
        self._guardar_plano_atual()                    # o plano atual continua na sessão
        self.definir_maquina(alvo_maq, energia)
        # alvo: estrutura com o nome da descrição da prescrição; senão o PTV de maior dose no nome
        nomes = list(self.estruturas)
        alvo = next((n for n in nomes if n.upper() == (r["alvo_descricao"] or "").upper()), None)
        if alvo is None:
            ptvs = [n for n in nomes if n.upper().startswith("PTV")]
            num = lambda n: float((re.findall(r"[\d.]+", n) or ["0"])[0] or 0)  # noqa: E731
            alvo = max(ptvs, key=num) if ptvs else None
        if alvo is None:
            raise ErroUsuario("Nenhuma estrutura alvo (PTV) para a prescrição do plano importado")
        rot = (r["rotulo"] or "IMPORTADO")[:16]
        base, k = rot, 2
        while rot in self.outros_planos:
            rot = f"{base[:13]}_{k}"
            k += 1
        self.novo_plano(rot, float(r["dose_total"] or 0), int(r["fracoes"]), alvo, metodo="um_fixas")
        p = self.plano
        p.referencia_rtstruct = r["rtstruct"] or p.referencia_rtstruct
        for c in r["campos"]:
            if c.jaw_x is None and self.maquina.colim.tem_jaw_x:
                c.jaw_x = [float(min(c.mlc_a)), float(max(c.mlc_b))]
            p.campos.append(c)
        for pt in r["pontos"]:
            nome = pt["nome"][:16]
            if not any(q["nome"] == nome for q in p.pontos):
                p.pontos.append({"nome": nome, "xyz": [round(v, 1) for v in pt["xyz"]]})
        self.isocentro = tuple(r["campos"][0].isocentro_mm)
        self.doses_um = {}
        self.dose_atualizada = False
        # dose de referência (Monaco) na grade de dose, por fração
        self.dose_ref = None
        avisos = list(r["avisos"])
        if info.get("dose"):
            try:
                from scipy.interpolate import RegularGridInterpolator
                arr, (z, y, x), tipo = ler_dose(self.pasta_ct / info["dose"])
                g = self.grade
                it = RegularGridInterpolator((z, y, x), arr, bounds_error=False, fill_value=0.0)
                Z, Y, X = np.meshgrid(g.z, g.y, g.x, indexing="ij")
                total = it(np.stack([Z, Y, X], -1).reshape(-1, 3)).reshape(Z.shape)
                self.dose_ref = {"fx": total / max(int(r["fracoes"]), 1), "fonte": r["fabricante"] or "outro TPS",
                                 "arquivo": info["dose"]}
            except Exception as e:  # noqa: BLE001
                avisos.append(f"RTDOSE não importado: {e}")
        self.avisos = avisos + [f"Plano importado de {r['fabricante'] or 'outro TPS'} "
                                           f"com as UM originais. Calcule para comparar a dose do TPS com a importada; "
                                           f"para replanejar, troque a normalização."]
        self._registrar(f"Plano {rot} importado de {arquivo} ({len(p.campos)} campos, máquina {alvo_maq}, "
                        f"{r['dose_total']:g} Gy/{r['fracoes']} fx, alvo {alvo})")
        return self.resumo()

    # ---------------------------------------------------------------- soma e comparação de planos
    def _dose_de(self, rotulo: str):
        """(dose total em Gy, plano) de um plano da sessão — o da frente ou um guardado — já calculado."""
        if self.plano is not None and rotulo == self.plano.rotulo:
            self._exigir(self.dose_atualizada and self.dose_fx is not None, f"Calcule a dose do plano {rotulo}")
            return self.dose_fx * self.plano.prescricao.fracoes, self.plano
        est = self.outros_planos.get(rotulo)
        if est is None:
            raise ErroUsuario(f"Plano {rotulo} não está nesta sessão")
        if not (est.get("dose_atualizada") and est.get("dose_fx") is not None):
            raise ErroUsuario(f"Calcule a dose do plano {rotulo} antes")
        return est["dose_fx"] * est["plano"].prescricao.fracoes, est["plano"]

    def _mapa_alfa_beta(self, ab_alvo: float, ab_oar: float, por_estrutura: dict) -> np.ndarray:
        g = self.grade
        ab = np.full((len(g.z), len(g.y), len(g.x)), float(ab_oar), np.float32)
        alvos = [e for n, e in self.estruturas.items() if re.match(r"^(PTV|CTV|GTV|ITV)", n, re.IGNORECASE)]
        for e in alvos:
            ab[e.mascara] = float(ab_alvo)
        for n, v in (por_estrutura or {}).items():            # a estrutura escolhida vale por cima
            e = self.estruturas.get(n)
            if e is not None and v not in (None, ""):
                ab[e.mascara] = float(v)
        return ab

    def soma_planos(self, rotulos: list[str], modo: str = "fisica", ab_alvo: float = 10.0, ab_oar: float = 3.0,
                    ab_estruturas: dict | None = None) -> dict:
        """Soma de planos da mesma TC (ex.: fase 1 + boost). modo "fisica" = Gy somados; "eqd2" = cada plano
        convertido voxel a voxel com o próprio fracionamento: EQD2 = D·(d + α/β)/(2 + α/β), d = D/n.
        α/β: alvos (PTV/CTV/GTV/ITV) = ab_alvo, resto = ab_oar, com valores por estrutura por cima."""
        if len(rotulos) < 2:
            raise ErroUsuario("Escolha pelo menos dois planos")
        if modo not in ("fisica", "eqd2"):
            raise ErroUsuario("Modo deve ser fisica ou eqd2")
        ab = self._mapa_alfa_beta(ab_alvo, ab_oar, ab_estruturas or {}) if modo == "eqd2" else None
        total = None
        rx = 0.0
        partes = []
        for r in rotulos:
            d, p = self._dose_de(r)
            n = p.prescricao.fracoes
            if modo == "eqd2":
                d = d * (d / n + ab) / (2.0 + ab)
                rxp = p.prescricao.dose_total_gy * (p.prescricao.dose_fracao_gy + ab_alvo) / (2.0 + ab_alvo)
            else:
                rxp = p.prescricao.dose_total_gy
            rx += rxp
            total = d if total is None else total + d
            partes.append({"rotulo": r, "dose_total_gy": p.prescricao.dose_total_gy, "fracoes": n,
                           "rx_eqd2_gy" if modo == "eqd2" else "rx_gy": round(rxp, 2)})
        g = self.grade
        corpo = self._corpo()
        hist = {n: dvh(total, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        from tps.planejamento import restricoes
        try:
            av = restricoes.avaliar({n: total[e.mascara] for n, e in self.estruturas.items() if e.mascara.any()},
                                    g.voxel_cc, rx, (max(1, round(rx / 2)) if modo == "eqd2" else
                                                     sum(q["fracoes"] for q in partes)),
                                    self.plano.prescricao.estrutura_alvo if self.plano else None,
                                    extras=self.plano.restricoes if self.plano else None).json()
        except Exception as e:  # noqa: BLE001
            av = {"erro": str(e), "resultados": [], "avisos": []}
        self.dose_vista["soma"] = {"total": total.astype(np.float32), "rx_gy": rx,
                                   "descricao": (" + ".join(rotulos)) + (" (EQD2)" if modo == "eqd2" else "")}
        self._registrar(f"Soma de planos: {' + '.join(rotulos)} ({'EQD2' if modo == 'eqd2' else 'dose física'})")
        return {"rotulos": rotulos, "modo": modo, "rx_gy": round(rx, 2), "partes": partes,
                "dmax_gy": round(float(total[corpo].max() if corpo.any() else total.max()), 2),
                "estatisticas": {n: {k: round(float(h[k]), 2) for k in ("volume_cc", "Dmean", "Dmax", "D95", "D98", "D2")
                                     if k in h} for n, h in hist.items()},
                "dvh": self._dvh_compacto(hist), "restricoes": av,
                "ab": {"alvo": ab_alvo, "oar": ab_oar, "estruturas": ab_estruturas or {}} if modo == "eqd2" else None}

    def _dvh_compacto(self, hist: dict) -> dict:
        out = {}
        for n, h in hist.items():
            d, v = np.asarray(h["dose_gy"]), np.asarray(h["volume_pct"])
            k = np.linspace(0, len(d) - 1, min(len(d), 200)).astype(int)
            out[n] = {"dose": d[k].round(3).tolist(), "volume": v[k].round(2).tolist(), "cor": self.estruturas[n].cor}
        return out

    def comparar_planos(self, a: str, b: str) -> dict:
        """Dois planos da mesma TC lado a lado: DVHs, métricas por estrutura, diferença de dose e gama 3%/3 mm."""
        if a == b:
            raise ErroUsuario("Escolha dois planos diferentes")
        da, pa = self._dose_de(a)
        db, pb = self._dose_de(b)
        g = self.grade
        corpo = self._corpo()
        ha = {n: dvh(da, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        hb = {n: dvh(db, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        tab = {}
        for n in ha:
            linha = {}
            for k in ("Dmean", "Dmax", "D95", "D2"):
                if k in ha[n] and k in hb[n]:
                    linha[k] = [round(float(ha[n][k]), 2), round(float(hb[n][k]), 2)]
            tab[n] = linha
        from tps.compare.gamma import gamma_3d
        try:
            ax = (g.z, g.y, g.x)
            rr = gamma_3d(ax, np.where(corpo, da, 0), ax, np.where(corpo, db, 0), dose_pct=3.0, dta_mm=3.0,
                          cutoff_pct=10.0)
            gam = round(float(getattr(rr, "pass_rate", getattr(rr, "taxa_aprovacao", float("nan")))), 1)
        except Exception:  # noqa: BLE001
            gam = None
        rx = pa.prescricao.dose_total_gy
        dif = np.where(corpo, db - da, 0.0).astype(np.float32)
        self.dose_vista["dif"] = {"total": dif, "rx_gy": rx, "descricao": f"{b} − {a}"}
        self._registrar(f"Planos comparados: {a} × {b}")
        return {"a": a, "b": b, "rx_a": rx, "rx_b": pb.prescricao.dose_total_gy, "tabela": tab, "gama_3_3": gam,
                "dif_max_gy": round(float(dif.max()), 2), "dif_min_gy": round(float(dif.min()), 2),
                "hi": [indice_homogeneidade(da, self.estruturas[pa.prescricao.estrutura_alvo].mascara)
                       if pa.prescricao.estrutura_alvo in self.estruturas else None,
                       indice_homogeneidade(db, self.estruturas[pb.prescricao.estrutura_alvo].mascara)
                       if pb.prescricao.estrutura_alvo in self.estruturas else None],
                "um": [round(sum(c.mu or 0 for c in pa.campos), 1), round(sum(c.mu or 0 for c in pb.campos), 1)],
                "dvh_a": self._dvh_compacto(ha), "dvh_b": self._dvh_compacto(hb)}

    def comparacao_ref(self, total) -> dict | None:
        """DVH e gama 3%/3 mm (global, limiar 10%) da dose do TPS contra a dose importada."""
        if not self.dose_ref:
            return None
        from tps.compare.gamma import gamma_3d
        g = self.grade
        fr = self.plano.prescricao.fracoes
        ref = self.dose_ref["fx"] * fr
        hist = {n: dvh(ref, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        corpo = self._corpo()
        estat = {}
        for n, h in hist.items():
            m = self.estruturas[n].mascara
            estat[n] = {"Dmean_ref": round(float(ref[m].mean()), 2), "Dmean_tps": round(float(total[m].mean()), 2),
                        "dif_pct": round(float(total[m].mean() / max(ref[m].mean(), 1e-6) * 100 - 100), 2)}
        try:
            ax = (g.z, g.y, g.x)
            rr = gamma_3d(ax, np.where(corpo, ref, 0), ax, np.where(corpo, total, 0), dose_pct=3.0, dta_mm=3.0,
                          cutoff_pct=10.0)
            gam = float(getattr(rr, "pass_rate", getattr(rr, "taxa_aprovacao", float("nan"))))
        except Exception:  # noqa: BLE001
            gam = float("nan")
        return {"fonte": self.dose_ref["fonte"], "dvh": hist, "estatisticas": estat, "gama_3_3": round(gam, 1),
                "dmax_ref": round(float(ref[corpo].max()), 2) if corpo.any() else None}

    # ---------------------------------------------------------------- vários planos no mesmo CT
    _ESTADO = ("plano", "doses_um", "dose_fx", "resultado", "dose_atualizada", "eta_original", "avisos",
               "isocentro", "dose_ref", "maquina")

    def _guardar_plano_atual(self):
        """Tira o plano atual da frente (com dose, resultado, bolus e máquina) e guarda na lista da sessão."""
        if self.plano is None:
            return
        est = {k: getattr(self, k, None) for k in self._ESTADO}
        est["bolus"] = {b["nome"]: self.estruturas.pop(b["nome"]) for b in self.plano.bolus
                        if b["nome"] in self.estruturas}
        self.outros_planos[self.plano.rotulo] = est
        self.plano = None
        self.doses_um, self.dose_fx, self.resultado, self.dose_atualizada = {}, None, {}, False
        self.dose_ref = None
        self.avisos = []
        if getattr(self, "eta_ct", None) is not None or self.grade is not None:
            self.eta_original = None
            if self.tipo == "ct":
                self._mascarar_fora_do_corpo()

    def _restaurar_plano(self, rotulo: str):
        est = self.outros_planos.pop(rotulo)
        for k in self._ESTADO:
            setattr(self, k, est.get(k))
        for nome, e in (est.get("bolus") or {}).items():
            self.estruturas[nome] = e
        if self.eta_original is None:
            self.eta_original = self.grade.eta.copy()
        self._aplicar_eta(manter_dose=True)

    def trocar_plano(self, rotulo: str) -> dict:
        if self.plano is not None and self.plano.rotulo == rotulo:
            return self.resumo()
        if rotulo not in self.outros_planos:
            raise ErroUsuario(f"Plano {rotulo} não está nesta sessão")
        self._guardar_plano_atual()
        self._restaurar_plano(rotulo)
        self._registrar(f"Plano {rotulo} em uso")
        return self.resumo()

    def renomear_plano(self, novo_rotulo: str) -> dict:
        """Muda o nome (rótulo) do plano atual — rascunho; o nome antigo fica no registro."""
        self._exigir_plano()
        self.plano._exigir_rascunho()
        novo = (novo_rotulo or "").strip()[:16]
        if not novo:
            raise ErroUsuario("Dê um nome ao plano")
        if novo == self.plano.rotulo:
            return self.resumo()
        if novo in self.outros_planos:
            raise ErroUsuario(f"Já existe um plano {novo} nesta sessão")
        antigo = self.plano.rotulo
        self.plano.rotulo = novo
        self._registrar(f"Plano {antigo} renomeado para {novo}")
        return self.resumo()

    def definir_referencia(self, xyz=None, automatico: bool = False) -> dict:
        """Ponto de referência do posicionamento (marcas/BBs da tomografia, o "zero"): deslocamentos até o
        isocentro em coordenadas do paciente. automatico: procura os marcadores radiopacos na pele (alto HU, pequenos)
        perto da cruz e usa x do anterior, y dos laterais e o z do corte deles."""
        self._exigir_plano()
        if automatico:
            xyz = self._achar_marcadores(xyz)
        if xyz is None:
            self.plano.referencia_mm = None
            self._registrar("Ponto de referência removido")
            return {"referencia_mm": None}
        self.plano.referencia_mm = [round(float(v), 1) for v in xyz]
        self._registrar(f"Ponto de referência (BIB) em {self.plano.referencia_mm} mm")
        return {"referencia_mm": self.plano.referencia_mm, "deslocamentos": self.deslocamentos()}

    def _achar_marcadores(self, perto=None) -> list:
        from scipy import ndimage
        hu = self.ct.hu
        cx, cy, cz = (np.asarray(v, float) for v in self.ct.axes())
        corpo = self._corpo_ct()
        borda = corpo & ~ndimage.binary_erosion(corpo, iterations=3)
        perto_pele = ndimage.binary_dilation(borda, iterations=4)
        cand = (hu > 1500) & perto_pele
        lab, n = ndimage.label(cand)
        if n == 0:
            raise ErroUsuario("Nenhum marcador radiopaco (> 1500 HU) achado na pele: posicione a cruz e use 'referência = cruz'")
        objs = ndimage.find_objects(lab)
        vox = abs(float((cx[1] - cx[0]) * (cy[1] - cy[0]) * ((cz[1] - cz[0]) if len(cz) > 1 else 1.0))) / 1000.0
        marc = []
        for i, sl in enumerate(objs, start=1):
            m = lab[sl] == i
            vol = float(m.sum()) * vox
            if vol > 1.0:                                 # marcador é pequeno (< 1 cm³)
                continue
            kk, jj, ii = np.nonzero(m)
            marc.append([float(cx[sl[2].start + ii.mean()]), float(cy[sl[1].start + jj.mean()]),
                         float(cz[sl[0].start + kk.mean()])])
        if not marc:
            raise ErroUsuario("Os objetos densos achados na pele são grandes demais para serem marcadores")
        marc = np.array(marc)
        if perto is not None:                             # o grupo de marcadores mais perto da cruz (em z)
            zc = float(perto[2])
        else:
            zs, cont = np.unique(np.round(marc[:, 2] / 3) * 3, return_counts=True)
            zc = float(zs[np.argmax(cont)])
        grupo = marc[np.abs(marc[:, 2] - zc) <= 6.0]
        if len(grupo) == 0:
            grupo = marc[np.argsort(np.abs(marc[:, 2] - zc))[:3]]
        ant = grupo[np.argmin(grupo[:, 1])]               # y menor = anterior (coordenadas do paciente)
        lat = grupo[np.abs(grupo[:, 0] - ant[0]) > 30]
        y = float(lat[:, 1].mean()) if len(lat) else float(ant[1])
        return [float(ant[0]), y, float(grupo[:, 2].mean())]

    def deslocamentos(self) -> dict | None:
        """Do ponto de referência (marcas) ao isocentro, em cm e com o sentido anatômico."""
        ref = getattr(self.plano, "referencia_mm", None) if self.plano else None
        if not ref or self.isocentro is None:
            return None
        d = [(float(a) - float(b)) / 10.0 for a, b in zip(self.isocentro, ref)]
        txt = lambda v, pos, neg: "0,0 cm" if abs(v) < 0.05 else f"{abs(v):.1f} cm {'para ' + (pos if v > 0 else neg)}"  # noqa: E731
        return {"dx_cm": round(d[0], 1), "dy_cm": round(d[1], 1), "dz_cm": round(d[2], 1),
                "lateral": txt(d[0], "a esquerda do paciente", "a direita do paciente"),
                "vertical": txt(d[1], "posterior", "anterior"),
                "longitudinal": txt(d[2], "superior (cabeça)", "inferior (pés)"),
                "texto": "Isocentro a partir das marcas: " + "; ".join(
                    f"{k} {txt(v, a, b)}" for k, v, a, b in (("lateral", d[0], "a esquerda do paciente", "a direita do paciente"),
                                                             ("vertical", d[1], "posterior", "anterior"),
                                                             ("longitudinal", d[2], "superior", "inferior")))}

    def copiar_plano(self, novo_rotulo: str) -> dict:
        """Cópia do plano atual (rascunho, sem aprovação), para variar campos/normalização e comparar."""
        self._exigir_plano()
        novo_rotulo = (novo_rotulo or "").strip()[:16]
        if not novo_rotulo:
            raise ErroUsuario("Dê um rótulo ao plano novo")
        if novo_rotulo == self.plano.rotulo or novo_rotulo in self.outros_planos:
            raise ErroUsuario(f"Já existe um plano {novo_rotulo} nesta sessão")
        novo = copy.deepcopy(self.plano)
        novo.rotulo = novo_rotulo
        novo.estado, novo.aprovacao, novo.historico = "RASCUNHO", None, []
        for c, c0 in zip(novo.campos, self.plano.campos):
            c.__dict__["_spec"] = copy.deepcopy(c0.__dict__.get("_spec"))
        doses = dict(self.doses_um)
        dose_fx, res, atual = self.dose_fx, copy.deepcopy(self.resultado), self.dose_atualizada
        bolus = {b["nome"]: self.estruturas[b["nome"]] for b in self.plano.bolus if b["nome"] in self.estruturas}
        eta_o, iso, ref, maq = self.eta_original, self.isocentro, self.dose_ref, self.maquina
        self._guardar_plano_atual()
        self.plano, self.doses_um, self.dose_fx, self.resultado = novo, doses, dose_fx, res
        self.dose_atualizada, self.eta_original, self.isocentro, self.dose_ref, self.maquina = atual, eta_o, iso, ref, maq
        for nome, e in bolus.items():
            self.estruturas[nome] = copy.deepcopy(e)
        self._aplicar_eta()
        self._registrar(f"Plano {novo_rotulo} copiado")
        return self.resumo()

    def remover_plano(self, rotulo: str) -> dict:
        if self.plano is not None and self.plano.rotulo == rotulo:
            if self.plano.estado != "RASCUNHO":
                raise ErroUsuario("Desaprove o plano antes de removê-lo da sessão")
            for b in self.plano.bolus:
                self.estruturas.pop(b["nome"], None)
            self.plano = None
            self.doses_um, self.dose_fx, self.resultado, self.dose_atualizada = {}, None, {}, False
            if self.outros_planos:
                self._restaurar_plano(next(iter(self.outros_planos)))
        elif rotulo in self.outros_planos:
            if self.outros_planos[rotulo]["plano"].estado != "RASCUNHO":
                raise ErroUsuario("Desaprove o plano antes de removê-lo da sessão")
            self.outros_planos.pop(rotulo)
        else:
            raise ErroUsuario(f"Plano {rotulo} não está nesta sessão")
        self._registrar(f"Plano {rotulo} removido da sessão (o arquivo salvo, se houver, continua)")
        return self.resumo()

    def apagar_plano(self, rotulo: str) -> tuple[dict, list[str]]:
        """Apaga o plano: sai da sessão e o arquivo salvo vai para <home>/planos/lixeira (recuperável). Só rascunhos.
        Devolve o resumo e as chaves do índice de planos que foram para a lixeira."""
        estado = None
        if self.plano is not None and self.plano.rotulo == rotulo:
            estado = self.plano.estado
        elif rotulo in self.outros_planos:
            estado = self.outros_planos[rotulo]["plano"].estado
        if estado is None:
            raise ErroUsuario(f"Plano {rotulo} não está nesta sessão")
        if estado != "RASCUNHO":
            raise ErroUsuario("Plano aprovado não é apagado: desaprove antes (fica registrado na auditoria)")
        movidos = []
        arq = paths.home() / "planos" / f"{self.paciente.get('id') or 'sem_id'}_{rotulo}.json"
        if mover_para_lixeira(arq):
            movidos.append(arq.stem)
        self.remover_plano(rotulo)
        self._registrar(f"Plano {rotulo} apagado" + (" (arquivo na lixeira)" if movidos else ""))
        return self.resumo(), movidos

    def lista_planos(self) -> list[dict]:
        out = []
        if self.plano is not None:
            out.append({"rotulo": self.plano.rotulo, "estado": self.plano.estado, "atual": True,
                        "campos": len(self.plano.campos), "dose": self.dose_atualizada})
        for r, e in self.outros_planos.items():
            out.append({"rotulo": r, "estado": e["plano"].estado, "atual": False, "campos": len(e["plano"].campos),
                        "dose": bool(e.get("dose_atualizada"))})
        return sorted(out, key=lambda q: q["rotulo"])

    def novo_plano(self, rotulo: str, dose_total: float, fracoes: int, alvo: str, metodo: str = "media_alvo",
                   ponto=None, isodose: float = 100.0, cobertura: tuple | None = None):
        self._exigir(self.grade is not None, "Abra um CT ou crie um fantoma antes")
        self._exigir(self.maquina is not None, "Escolha a máquina antes")
        rotulo = (rotulo or "").strip()[:16]
        if rotulo in self.outros_planos or (self.plano is not None and self.plano.rotulo == rotulo):
            raise ErroUsuario(f"Já existe um plano {rotulo} nesta sessão: use outro rótulo (ou troque para ele)")
        rx = Prescricao(float(dose_total), int(fracoes), alvo, metodo, tuple(ponto) if ponto else None, float(isodose))
        if metodo == "cobertura":
            rx.cobertura_volume_pct, rx.cobertura_dose_pct = (float(v) for v in (cobertura or (95.0, 100.0)))
        erros = rx.validar()
        if metodo == "media_alvo" and alvo not in self.estruturas:
            erros.append(f"Estrutura alvo {alvo} não existe")
        if erros:
            raise ErroUsuario("; ".join(erros))
        ref = referencia_do_ct(sorted(p for p in self.pasta_ct.iterdir() if p.is_file() and self._e_ct(p))[0])
        maq, iso = self.maquina, self.isocentro
        self._guardar_plano_atual()                     # o plano anterior continua na sessão
        self.maquina, self.isocentro = maq, iso
        m = self.maquina
        self.plano = Plano(rotulo=rotulo[:16], paciente_id=self.paciente["id"], maquina_id=m.id,
                           nome_dicom_maquina=m.nome_dicom, prescricao=rx,
                           tecnica="3D" if self.tipo == "ct" else "2D",
                           frame_of_reference=self.ct.frame_of_reference,
                           referencia_ct=ref,
                           referencia_rtstruct=str(pydicom.dcmread(str(self.arquivo_rs), stop_before_pixels=True,
                                                                    force=True).SOPInstanceUID) if self.arquivo_rs else None,
                           modelo_feixe=self._info_modelo())
        if self.isocentro is None:
            if alvo in self.estruturas and self.estruturas[alvo].mascara.any():
                kz, ky, kx = np.nonzero(self.estruturas[alvo].mascara)
                g = self.grade
                self.isocentro = (round(float(g.x[kx].mean()), 1), round(float(g.y[ky].mean()), 1),
                                  round(float(g.z[kz].mean()), 1))
            else:
                self.isocentro = tuple(float(v) for v in (ponto or (0.0, 0.0, 0.0)))
        self.doses_um, self.dose_fx, self.dose_atualizada = {}, None, False
        self.eta_original = self.grade.eta.copy()
        self._registrar(f"Plano {rotulo}: {dose_total} Gy / {fracoes} fx em {alvo}")

    def aplicar_modelo(self, modelo_id: str, rotulo: str, dose_total: float | None = None, fracoes: int | None = None,
                       alvo: str | None = None, calcular: bool = True, ajustes: dict | None = None) -> dict:
        """Plano semi-pronto a partir de um modelo por sítio (dados/modelos_plano/*.yaml). SRS-PLN-080.
        ajustes (planejamento automático, tentativas seguintes): margem_extra_mm (abre a abertura em volta do alvo),
        fif_fino (field-in-field com mais níveis e ajuste fino), fif_todos (subcampos em todos os campos), proteger
        (objetivos de órgãos para a proteção por subcampos), isocentro (xyz no lugar do centro do alvo)."""
        aj = ajustes or {}
        from tps.planejamento import modelos_plano as MP
        from tps.planejamento.conformacao import projetar_bev
        mods = MP.carregar()
        if modelo_id not in mods:
            raise ErroUsuario(f"Modelo {modelo_id} não existe")
        md = mods[modelo_id]
        nomes = list(self.estruturas)
        alvo = alvo or MP.achar_estrutura(nomes, md.get("alvo") or [])
        if not alvo or alvo not in self.estruturas:
            raise ErroUsuario(f"Não achei o alvo para o modelo ({', '.join(md.get('alvo') or [])}): escolha o alvo")
        norm = md.get("normalizacao") or {}
        metodo = norm.get("metodo", "media_alvo")
        self.isocentro = None                           # isocentro no centro do alvo do modelo
        self.novo_plano(rotulo, float(dose_total or md.get("dose_total", 50)), int(fracoes or md.get("fracoes", 25)),
                        alvo, metodo, None, float(norm.get("isodose_pct", 100)),
                        (norm.get("volume_pct", 95), norm.get("dose_pct", 100)))
        if aj.get("isocentro") is not None:
            self.isocentro = tuple(round(float(v), 1) for v in aj["isocentro"])
        tec = str(md.get("tecnica", "3D")).upper()
        if tec in ("VMAT", "IMRT"):                     # template de plano inverso: feixes + objetivos, sem calcular
            return self._aplicar_modelo_inverso(md, modelo_id, rotulo, alvo, tec)
        g = self.grade
        eixos = (g.x, g.y, g.z)
        am = self.estruturas[alvo].mascara
        corpo = self._corpo()
        info = {"modelo": modelo_id, "alvo": alvo}
        angulos = {}
        if any(str(c.get("gantry", "")).startswith("tangente") for c in md["campos"]):
            lado = md.get("lado") or MP.lateralidade(am, corpo, g.x)
            pul = (self.eta_original < 0.6) & np.asarray(corpo) & ~am
            from scipy.ndimage import binary_erosion
            pul &= binary_erosion(corpo, iterations=3)
            cor_nome = MP.achar_estrutura(nomes, ["tg:Heart"])
            t = MP.tangentes(am, pul, eixos, self.isocentro, lado, coracao=self.estruturas[cor_nome].mascara
                             if cor_nome else None)
            angulos = {"tangente_medial": t["medial"], "tangente_lateral": t["lateral"]}
            info["tangentes"] = t
        lado_tumor = MP.lateralidade(am, corpo, g.x)
        oars = MP.achar_todas(nomes, md.get("oars") or [])
        blind = [{"nome": n, "margem": float(b.get("margem", 3))} for b in md.get("blindagens") or []
                 for n in MP.achar_todas(nomes, [b["oar"]])]
        avisos = []

        def criar_campos(blind_):
            av = []
            for cdef in md["campos"]:
                gtxt = str(cdef.get("gantry", 0))
                if gtxt in angulos:
                    gantry = angulos[gtxt]
                elif gtxt.startswith("lado_tumor_"):
                    a = float(gtxt.split("_")[-1])
                    gantry = a if lado_tumor == "E" else (360 - a) % 360
                else:
                    gantry = float(gtxt)
                margem = dict(md.get("margem") or {"x1": 7, "x2": 7, "y1": 7, "y2": 7})
                if aj.get("margem_extra_mm"):
                    margem = {k: float(v) + float(aj["margem_extra_mm"]) for k, v in margem.items()}
                if md.get("flash_mm"):                      # abre o lado anterior (pele) do BEV: flash
                    c0 = Campo("t", float(gantry), isocentro_mm=self.isocentro)
                    u_ant, _ = projetar_bev(np.array([[self.isocentro[0], self.isocentro[1] - 150, self.isocentro[2]]]), c0)
                    margem["x2" if u_ant[0] > 0 else "x1"] = float(md["flash_mm"])
                    mp = aj.get("margem_posterior_mm", md.get("margem_posterior_mm"))
                    if mp is not None:                      # lado do pulmão: margem própria (menos pulmão no campo)
                        margem["x1" if u_ant[0] > 0 else "x2"] = float(mp)
                spec = {"nome": cdef.get("nome"), "gantry": gantry, "colimador": cdef.get("colimador", 0),
                        "peso": cdef.get("peso", 1.0), "modo": "conformado", "alvo": alvo, "margem": margem,
                        "ponto_encontro": md.get("ponto_encontro", "fora"), "blindagens": blind_}
                if aj.get("fechar_y"):
                    spec["fechar_y"] = aj["fechar_y"]
                r = self.salvar_campo(spec)
                av += r["avisos"]
            return av
        avisos += criar_campos(blind)
        lim_p = md.get("limite_pulmao")
        if lim_p and lim_p.get("blindar") and calcular and angulos:
            avisos += self._limitar_pulmao_tangentes(md, lim_p, lado, blind, criar_campos, metodo, norm, info)
        fif = md.get("field_in_field")
        opcoes = {"metodo": metodo}
        if metodo == "cobertura":
            opcoes.update(cobertura_volume_pct=norm.get("volume_pct", 95), cobertura_dose_pct=norm.get("dose_pct", 100))
        if fif:
            gs = "todos" if aj.get("fif_todos") else fif.get("gantry", "todos")
            campos = [c.nome for c in self.plano.campos if gs == "todos" or
                      any(abs(((c.gantry - float(x)) + 180) % 360 - 180) < 1 for x in gs)]
            opcoes["field_in_field"] = {"modo": fif.get("modo", "filtro"), "niveis": fif.get("niveis", [97, 94, 91, 88]),
                                        "peso_pct": fif.get("peso_pct", 3), "campos": campos,
                                        "ajuste_fino": bool(fif.get("ajuste_fino", False))}
            if fif.get("modo") == "compensador":
                opcoes["field_in_field"] = {"modo": "compensador", "campos": campos,
                                            "n_niveis": int(fif.get("n_niveis", 8)) + (4 if aj.get("fif_fino") else 0)}
            elif aj.get("fif_fino"):
                opcoes["field_in_field"].update(niveis=[99, 97, 95, 93, 91, 89, 87], ajuste_fino=True)
        prot = []
        for o in md.get("proteger") or []:
            for n in MP.achar_todas(nomes, [o["oar"]])[:1]:
                prot.append({"estrutura": n, "metrica": o.get("metrica", "Dmean"), "valor": o.get("valor"),
                             "volume_pct": o.get("volume_pct"), "prioridade": o.get("prioridade", 5)})
        for o in aj.get("proteger") or []:               # plano automático: órgãos que passaram do limite
            if o.get("estrutura") in self.estruturas and not any(x["estrutura"] == o["estrutura"] and
                                                                 x["metrica"] == o["metrica"] for x in prot):
                prot.append(dict(o))
        if prot:
            opcoes["proteger_oars"] = {"oars": prot, "subcampos": True}
        info.update(oars=oars, opcoes=opcoes, avisos=avisos)
        self._registrar(f"Plano {rotulo} criado pelo modelo {md.get('nome', modelo_id)} (alvo {alvo})")
        if calcular:
            self.calcular(opcoes)
            if lim_p and angulos and self.dose_fx is not None:       # confere o limite do pulmão ipsilateral
                pn = MP.achar_estrutura(nomes, ["tg:Lung_R" if lado == "D" else "tg:Lung_L"])
                if pn:
                    pr = self.plano.prescricao
                    d_l = float(lim_p.get("dose_pct", 30)) / 100.0 * pr.dose_total_gy
                    v_l = float(((self.dose_fx * pr.fracoes)[self.estruturas[pn].mascara] >= d_l).mean() * 100)
                    info["limite_pulmao"] = {**(info.get("limite_pulmao") or {}), "estrutura": pn, "dose_gy": round(d_l, 2),
                                             "valor_pct": round(v_l, 1), "limite_pct": float(lim_p.get("volume_pct", 15))}
                    if v_l > float(lim_p.get("volume_pct", 15)):
                        avisos.append(f"ATENÇÃO: {pn} V{d_l:g}Gy = {v_l:.1f}% (limite {float(lim_p.get('volume_pct', 15)):g}%): "
                                      "as tangentes não cumprem o pulmão neste caso — considere VMAT ou reveja a borda "
                                      "posterior dos campos")
            self.avisos = avisos + self.avisos
        out = self.resumo()
        out["modelo_aplicado"] = info
        return out

    def _aplicar_modelo_inverso(self, md: dict, modelo_id: str, rotulo: str, alvo: str, tec: str) -> dict:
        """Template de IMRT/VMAT: cria os feixes (arcos ou campos) e devolve os objetivos e as opções do template,
        com as doses na escala da prescrição do plano. A otimização fica para o Calcular. SRS-PLN-088."""
        from tps.planejamento import modelos_plano as MP
        nomes = list(self.estruturas)
        rx = self.plano.prescricao.dose_total_gy
        if tec == "VMAT":
            a = md.get("arcos") or {}
            self.campos_vmat(int(a.get("n", 2)), float(a.get("inicio", 181)), float(a.get("fim", 179)),
                             str(a.get("sentido", "CW")), alvo, float(a.get("margem_mm", 5)), a.get("colimadores"))
        else:
            margem = dict(md.get("margem") or {"x1": 5, "x2": 5, "y1": 5, "y2": 5})
            for cdef in md.get("campos") or []:
                self.salvar_campo({"nome": cdef.get("nome"), "gantry": float(cdef.get("gantry", 0)),
                                   "colimador": cdef.get("colimador", 0), "mesa": cdef.get("mesa", 0),
                                   "modo": "conformado", "alvo": alvo, "margem": margem, "ponto_encontro": "fora"})
            self.plano.tecnica = "IMRT"
        objs, faltam = [], []
        for o in md.get("objetivos") or []:
            pad = o.get("estrutura")
            n = alvo if pad == "@alvo" else MP.achar_estrutura(nomes, pad if isinstance(pad, list) else [str(pad)])
            if not n:
                faltam.append(str((pad if isinstance(pad, list) else [pad])[-1]).strip("^$").replace("\\", ""))
                continue
            d = o.get("dose_gy") if o.get("dose_pct") is None else round(float(o["dose_pct"]) / 100.0 * rx, 2)
            objs.append({"estrutura": n, "tipo": o.get("tipo", "max"), "dose_gy": d,
                         "volume_pct": o.get("volume_pct", ""), "peso": o.get("peso", 1)})
        avisos = [f"Template: estrutura não encontrada neste caso, objetivo deixado de fora — {x}" for x in faltam]
        self.avisos = avisos + self.avisos
        self._registrar(f"Plano {rotulo} criado pelo template {md.get('nome', modelo_id)} ({tec}, alvo {alvo})")
        out = self.resumo()
        out["modelo_aplicado"] = {"modelo": modelo_id, "alvo": alvo, "tecnica": tec, "objetivos": objs,
                                  "opcoes_inverso": md.get("opcoes_inverso") or {}, "avisos": avisos}
        return out

    def modelo_do_plano(self, nome: str, sitio: str = "", descricao: str = "", objetivos: list | None = None,
                        opcoes: dict | None = None, margem: dict | None = None) -> dict:
        """Guarda o plano atual como template da clínica: técnica, dose e frações, feixes (campos ou arcos),
        normalização e — nos planos inversos — os objetivos, com as doses em % da prescrição e as estruturas pelo
        código TG-263 (ou pelo nome), para valer em outro paciente. SRS-PLN-088."""
        from tps.planejamento import modelos_plano as MP
        self._exigir_plano()
        p, pr = self.plano, self.plano.prescricao
        princ = [c for c in p.campos if c.campo_pai is None]
        if not princ:
            raise ErroUsuario("O plano não tem campos para guardar no template")
        tec = "VMAT" if any(c.e_arco for c in princ) and p.tecnica != "DCA" else ("IMRT" if p.tecnica == "IMRT" else "3D")
        if p.tecnica == "DCA":
            raise ErroUsuario("Template de arco conformacional (DCA) ainda não é suportado")
        alvo = pr.estrutura_alvo
        d = {"nome": nome, "sitio": sitio or "Clínica", "descricao": descricao or f"Criado do plano {p.rotulo}.",
             "tecnica": tec, "dose_total": float(pr.dose_total_gy), "fracoes": int(pr.fracoes),
             "alvo": ["^" + re.escape(alvo) + "$", "^PTV", "^CTV", "^GTV"]}
        norm = {"metodo": pr.metodo if pr.metodo in ("media_alvo", "isocentro", "maximo", "cobertura") else "media_alvo"}
        if norm["metodo"] == "cobertura":
            norm.update(volume_pct=float(getattr(pr, "cobertura_volume_pct", 95) or 95),
                        dose_pct=float(getattr(pr, "cobertura_dose_pct", 100) or 100))
        d["normalizacao"] = norm
        mg = margem if isinstance(margem, dict) else None      # a margem não fica no campo: vem do formulário
        if tec == "VMAT":
            c0 = princ[0]
            d["arcos"] = {"n": len(princ), "inicio": float(c0.gantry), "fim": float(c0.arco_fim), "sentido": c0.sentido,
                          "colimadores": [float(c.colimador) for c in princ],
                          "margem_mm": float(mg["x1"]) if isinstance(mg, dict) and "x1" in mg else 5.0}
        else:
            d["campos"] = [{"nome": c.nome, "gantry": float(c.gantry), "colimador": float(c.colimador),
                            **({"mesa": float(c.mesa)} if getattr(c, "mesa", 0) else {}),
                            **({"peso": float(c.peso)} if tec == "3D" else {})} for c in princ]
            if isinstance(mg, dict):
                d["margem"] = {k: float(v) for k, v in mg.items() if k in ("x1", "x2", "y1", "y2")}
            d["ponto_encontro"] = "fora"
        if tec != "3D":
            objs = []
            for o in objetivos or []:
                n = str(o.get("estrutura") or "")
                try:
                    dose = float(str(o.get("dose_gy")).replace(",", "."))
                except (TypeError, ValueError):
                    continue
                item = {"estrutura": "@alvo" if n == alvo else MP.padroes_do_nome(n), "tipo": o.get("tipo", "max"),
                        "dose_pct": round(100.0 * dose / pr.dose_total_gy, 2), "peso": float(o.get("peso", 1) or 1)}
                if str(o.get("volume_pct", "")).strip() not in ("", "None"):
                    item["volume_pct"] = float(o["volume_pct"])
                objs.append(item)
            d["objetivos"] = objs
            if opcoes:
                d["opcoes_inverso"] = {k: v for k, v in opcoes.items() if isinstance(v, (int, float, str, bool))}
        r = MP.salvar(d)
        self._registrar(f"Template de plano gravado: {r['nome']} ({tec})")
        return {**r, "tecnica": tec}

    def _limitar_pulmao_tangentes(self, md, lim, lado, blind, criar_campos, metodo, norm, info) -> list:
        """Tangentes de mama: fecha as lâminas sobre o pulmão profundo até o pulmão ipsilateral caber no limite
        (ex.: V(30% da dose) ≤ 15%, FAST-Forward). A blindagem é o pulmão contraído de t mm: a casca de t mm junto à
        parede torácica continua no campo; t diminui até o limite ser cumprido. O preço é a cobertura do alvo junto
        ao pulmão — é o mesmo compromisso do VMAT. SRS-PLN-087."""
        from tps.planejamento import modelos_plano as MP
        pn = MP.achar_estrutura(list(self.estruturas), ["tg:Lung_R" if lado == "D" else "tg:Lung_L"])
        if not pn:
            return ["Limite do pulmão: não achei o pulmão ipsilateral contornado; tangentes sem blindagem"]
        pr = self.plano.prescricao
        rx, dose_pct, vol_pct = pr.dose_total_gy, float(lim.get("dose_pct", 30)), float(lim.get("volume_pct", 15))
        op = {"metodo": metodo}
        if metodo == "cobertura":
            op.update(cobertura_volume_pct=norm.get("volume_pct", 95), cobertura_dose_pct=norm.get("dose_pct", 100))
        pul = self.estruturas[pn].mascara
        nome_b = "zBlind_pulmao"
        hist, v, t_usado = [], None, None
        for t in (None, 30.0, 24.0, 19.0, 15.0, 12.0, 9.0, 7.0, 5.0, 3.0):
            if t is not None:
                self.estruturas.pop(nome_b, None)
                self.criar_estrutura(nome_b, "margem", pn, margens=t, contrair=True)
                if not self.estruturas[nome_b].mascara.any():
                    self.estruturas.pop(nome_b, None)
                    continue
                criar_campos(list(blind) + [{"nome": nome_b, "margem": 0}])
            self.calcular(op)
            tot = self.dose_fx * pr.fracoes
            v = float((tot[pul] >= dose_pct / 100.0 * rx).mean() * 100)
            hist.append((t, round(v, 1)))
            t_usado = t
            if v <= vol_pct - 1.0:                         # 1% de folga para os subcampos e a normalização final
                break
        info["limite_pulmao"] = {"estrutura": pn, "dose_gy": round(dose_pct / 100.0 * rx, 2), "limite_pct": vol_pct,
                                 "casca_mm": t_usado, "historico": hist}
        d = dose_pct / 100.0 * rx
        if t_usado is None:
            return [f"{pn}: V{d:g}Gy = {v:.1f}% com as tangentes abertas (limite {vol_pct:g}%); sem blindagem"]
        if v > vol_pct:
            return [f"ATENÇÃO: {pn} V{d:g}Gy = {v:.1f}% mesmo com as lâminas a {t_usado:g} mm da parede torácica "
                    f"(limite {vol_pct:g}%): tangentes não resolvem este caso — considere VMAT"]
        return [f"{pn}: lâminas fechadas sobre o pulmão além de {t_usado:g} mm da parede torácica para "
                f"V{d:g}Gy ≤ {vol_pct:g}% (ficou {v:.1f}% antes dos subcampos); confira a cobertura do alvo junto ao pulmão"]

    def _info_modelo(self):
        mo = self.maquina.modelo
        return {"energia_mv": mo.energy_mv, "hash": calculo.hash_modelo(mo), "comissionado": mo.comissionado,
                "demonstracao": mo.demonstracao, "maquina": self.maquina.id}

    @staticmethod
    def _e_ct(p: Path) -> bool:
        try:
            from tps.imaging.ct import e_corte_axial      # só cortes axiais: sem localizador nem reformatações
            return e_corte_axial(pydicom.dcmread(str(p), stop_before_pixels=True, force=True))
        except Exception:
            return False

    def definir_isocentro(self, xyz=None, estrutura: str | None = None, arredondar_mm: float = 0.0):
        """Isocentro arbitrário (xyz, mm) ou no centro (centroide) de uma estrutura; arredondar_mm (ex.: 5) põe as
        coordenadas numa grade redonda. Os campos conformados são reconformados no isocentro novo."""
        self._exigir_plano()
        self.plano._exigir_rascunho()
        if estrutura:
            xyz = self.info_estrutura(estrutura)["centro_mm"]
        if xyz is None:
            raise ErroUsuario("Informe o ponto ou a estrutura do isocentro")
        v = [float(a) for a in xyz]
        if arredondar_mm and arredondar_mm > 0:
            v = [round(a / arredondar_mm) * arredondar_mm for a in v]
        self.isocentro = tuple(round(a, 1) for a in v)
        refazer = []
        for c in self.plano.campos:
            c.isocentro_mm = self.isocentro
            c.ssd_mm = calculo.ssd_no_eixo(self.grade, c)
            if c.campo_pai is None and not c.e_arco and (c.__dict__.get("_spec") or {}).get("alvo"):
                refazer.append(c)
        for c in refazer:                                # abertura conformada no isocentro novo
            sp = dict(c.__dict__["_spec"])
            sp.update({"nome": c.nome, "nome_antigo": c.nome})
            try:
                self.salvar_campo(sp)
            except ErroUsuario as e:
                self.avisos = (self.avisos or []) + [f"{c.nome}: {e}"]
        self.dose_atualizada = False
        self._registrar(f"Isocentro em {list(self.isocentro)} mm" + (f" (centro de {estrutura})" if estrutura else ""))

    def _margem(self, m) -> Margem:
        if isinstance(m, dict):
            return Margem(float(m.get("x1", 0)), float(m.get("x2", 0)), float(m.get("y1", 0)), float(m.get("y2", 0)),
                          bool(m.get("eliptica", True)))
        return Margem.uniforme(float(m or 0))

    def salvar_campo(self, spec: dict) -> dict:
        """Cria ou altera um campo. spec: nome, gantry, colimador, mesa, peso, modo (conformado | retangular),
        alvo, margem, ponto_encontro, blindagens [{nome, margem}], x1,x2,y1,y2, otimizar_colimador."""
        self._exigir_plano()
        p, m = self.plano, self.maquina
        nome = (spec.get("nome") or f"G{int(round(float(spec.get('gantry', 0)))) % 360:03d}").strip()[:16]
        existente = next((c for c in p.campos if c.nome == (spec.get("nome_antigo") or nome)), None)
        if existente is not None and existente.campo_pai is not None:
            raise ErroUsuario(f"{existente.nome} é um sub-campo gerado (field-in-field / proteção de órgãos) a partir de "
                              f"{existente.campo_pai}: ajuste o campo {existente.campo_pai} e recalcule, ou mova as lâminas "
                              "do sub-campo no editor do BEV")
        if existente is None and any(c.nome == nome for c in p.campos):
            raise ErroUsuario(f"Já existe um campo {nome}")
        c = Campo(nome=nome, gantry=float(spec.get("gantry", 0)) % 360, colimador=float(spec.get("colimador", 0)) % 360,
                  mesa=float(spec.get("mesa", 0)) % 360, isocentro_mm=self.isocentro, energia_mv=m.modelo.energy_mv,
                  peso=float(spec.get("peso", 1.0)))
        if c.peso <= 0:
            raise ErroUsuario("Peso do campo deve ser positivo")
        avisos = []
        g = self.grade
        eixos = (g.x, g.y, g.z)
        if spec.get("modo", "conformado") == "retangular":
            r = CampoRetangular(nome, c.gantry, float(spec.get("x1", 50)), float(spec.get("x2", 50)),
                                float(spec.get("y1", 50)), float(spec.get("y2", 50)), c.colimador, c.peso)
            try:
                rc = campo_de_retangulo(r, m.colim, self.isocentro, m.modelo.energy_mv)
            except ValueError as e:
                raise ErroUsuario(str(e)) from e
            c.jaw_x, c.jaw_y, c.mlc_a, c.mlc_b = rc.jaw_x, rc.jaw_y, rc.mlc_a, rc.mlc_b
        else:
            alvo = spec.get("alvo") or p.prescricao.estrutura_alvo
            if alvo not in self.estruturas:
                raise ErroUsuario(f"Estrutura {alvo} não existe")
            alvos = [(self.estruturas[alvo].mascara, self._margem(spec.get("margem", 7)))]
            blind = []
            for b in spec.get("blindagens", []) or []:
                if b.get("nome") not in self.estruturas:
                    raise ErroUsuario(f"Estrutura de blindagem {b.get('nome')} não existe")
                blind.append((self.estruturas[b["nome"]].mascara, self._margem(b.get("margem", 0))))
            pe = spec.get("ponto_encontro", "fora")
            try:
                pe = float(pe)
            except (TypeError, ValueError):
                pass
            # blindagem no meio de um par: o campo é dividido em segmentos (padrão) — com o envelope o MLC não blinda
            op = OpcoesAjuste(pe, float(spec.get("folga_jaw", 0)),
                              segmentos="dividir" if blind and spec.get("blindagem_meio", "dividir") == "dividir"
                              else "envelope")
            try:
                if spec.get("otimizar_colimador"):
                    c.colimador, _ = otimizar_colimador(c, m.colim, alvos, eixos, angulos=range(0, 180, 5),
                                                        op=OpcoesAjuste(pe, resolucao_mm=1.0), blindagens=blind)
                    avisos.append(f"{nome}: colimador otimizado em {c.colimador:.0f}°")
                ra = ajustar(c, m.colim, alvos, blind, eixos, op, prioridade_alvo=bool(spec.get("prioridade_alvo", True)),
                             nome_alvo=alvo)
            except ValueError as e:
                raise ErroUsuario(f"{nome}: {e}") from e
            avisos += [f"{nome}: {a}" for a in ra.avisos]
            if c.segmentos_blindagem:                 # cada parte recebe 1/K das UM: o peso ×K mantém a fluência
                c.peso *= len(c.segmentos_blindagem)
                avisos.append(f"{nome}: peso ×{len(c.segmentos_blindagem)} (UM repartidas entre os segmentos)")
        meio = str(spec.get("fechar_y") or "").lower()     # meio campo (junção mono-isocêntrica, ex.: mama + FSC)
        if meio in ("y1", "y2") and c.jaw_y:
            jy = list(c.jaw_y)
            if meio == "y2":
                jy[1] = min(jy[1], 0.0)
            else:
                jy[0] = max(jy[0], 0.0)
            if jy[1] - jy[0] < 5.0:
                raise ErroUsuario(f"{nome}: fechando {meio.upper()} no isocentro o campo fica sem abertura")
            c.jaw_y = tuple(jy)
            if c.mlc_a is not None:                      # pares inteiros do lado fechado: lâminas fechadas também
                lim = list(map(float, m.colim.limites_laminas))
                gap = float(m.colim.gap_minimo_mm or 0.0)
                a_, b_ = list(c.mlc_a), list(c.mlc_b)
                for i in range(len(lim) - 1):
                    if (meio == "y2" and lim[i] >= 0.0) or (meio == "y1" and lim[i + 1] <= 0.0):
                        meio_x = 0.5 * (float(a_[i]) + float(b_[i]))
                        a_[i], b_[i] = meio_x - gap / 2, meio_x + gap / 2
                c.mlc_a = np.asarray(a_, float) if isinstance(c.mlc_a, np.ndarray) else a_
                c.mlc_b = np.asarray(b_, float) if isinstance(c.mlc_b, np.ndarray) else b_
            avisos.append(f"{nome}: {meio.upper()} fechado no isocentro (meio campo)")
        c.ssd_mm = calculo.ssd_no_eixo(g, c)
        if c.ssd_mm is None:
            raise ErroUsuario(f"{nome}: o eixo central não cruza o paciente")
        c.alvo_conformado = spec.get("alvo") if spec.get("modo", "conformado") != "retangular" else None
        if existente is not None and existente.e_arco:           # editar um arco não o transforma em campo fixo
            c.arco_fim, c.sentido = existente.arco_fim, existente.sentido
        if spec.get("arco_fim") not in (None, ""):
            from tps.planejamento.vmat import validar_arco
            c.arco_fim, c.sentido = float(spec["arco_fim"]) % 360.0, spec.get("sentido", "CW")
            erros = validar_arco(c.gantry, c.arco_fim, c.sentido)
            if erros:
                raise ErroUsuario("; ".join(erros))
        self._remover_derivados()
        if existente:
            idx = p.campos.index(existente)
            p._exigir_rascunho()
            p.campos[idx] = c
            self.doses_um.pop(existente.nome, None)
        else:
            p.adicionar_campo(c)
        c.__dict__["_spec"] = spec
        self.dose_atualizada = False
        self.avisos = avisos
        return {"campo": self._campo_json(c), "avisos": avisos}

    def aplicar_a_todos(self, spec: dict, campos: list[str] | None = None) -> dict:
        """O mesmo ajuste (alvo, margem, ponto de encontro, blindagens, otimização do colimador, modo) em todos os
        campos estáticos principais (ou nos `campos` dados); cada campo mantém gantry, mesa, peso e nome (e o
        colimador, se não for otimizar)."""
        self._exigir_plano()
        self.plano._exigir_rascunho()
        chaves = ("modo", "alvo", "margem", "ponto_encontro", "blindagens", "otimizar_colimador", "prioridade_alvo",
                  "folga_jaw", "blindagem_meio", "x1", "x2", "y1", "y2", "fechar_y")
        alvos = [c for c in self.plano.campos if c.campo_pai is None and not c.e_arco
                 and (not campos or c.nome in campos)]
        if not alvos:
            raise ErroUsuario("Nenhum campo estático para ajustar")
        feitos, avisos, erros = [], [], []
        for c in list(alvos):
            base = dict(c.__dict__.get("_spec") or {})
            base.update({"gantry": c.gantry, "colimador": c.colimador, "mesa": c.mesa,
                         "peso": base.get("peso", c.peso / max(1, len(c.segmentos_blindagem or [])))})
            base.update({k: spec[k] for k in chaves if k in spec})
            base.update({"nome": c.nome, "nome_antigo": c.nome})
            try:
                r = self.salvar_campo(base)
                feitos.append(c.nome)
                avisos += r["avisos"]
            except ErroUsuario as e:
                erros.append(f"{c.nome}: {e}")
        self.avisos = avisos + erros
        self._registrar(f"Ajuste aplicado a {len(feitos)} campo(s): {', '.join(feitos)}"
                        + (f"; falhou em {len(erros)}" if erros else ""))
        if not feitos:
            raise ErroUsuario("; ".join(erros))
        return {"campos": feitos, "avisos": avisos, "erros": erros}

    # ---------------------------------------------------------------- campos de localização (setup)
    def adicionar_setup(self, nome: str, gantry: float, x_cm: float = 20.0, y_cm: float = 20.0,
                        colimador: float = 0.0, mesa: float = 0.0) -> dict:
        """Campo de localização (imagem de posicionamento): sem dose, exportado como SETUP (TreatmentDeliveryType),
        sem UM e fora do grupo de frações. Abertura retangular centrada no isocentro."""
        from tps.planejamento.plano_2d import CampoRetangular, campo_de_retangulo
        self._exigir_plano()
        self.plano._exigir_rascunho()
        nome = (nome or "").strip()[:16] or f"SETUP{int(gantry) % 360:03d}"
        todos = {c.nome for c in self.plano.campos} | {c.nome for c in self.plano.campos_setup}
        if nome in todos:
            raise ErroUsuario(f"Já existe um campo {nome}")
        if not (2 <= x_cm <= 40 and 2 <= y_cm <= 40):
            raise ErroUsuario("Tamanho do campo de localização entre 2 e 40 cm")
        iso = self.isocentro or (self.plano.campos[0].isocentro_mm if self.plano.campos else (0.0, 0.0, 0.0))
        c = campo_de_retangulo(CampoRetangular.simetrico(nome, float(gantry), float(x_cm), float(y_cm),
                                                         colimador=float(colimador)), self.maquina.colim, iso,
                               self.maquina.modelo.energy_mv)
        c.mesa = float(mesa)
        c.descricao = "SETUP"
        c.ssd_mm = calculo.ssd_no_eixo(self.grade, c)
        self.plano.campos_setup.append(c)
        self._registrar(f"Campo de localização {nome} (G{gantry:g}, {x_cm:g}×{y_cm:g} cm)")
        return {"nome": nome}

    def remover_setup(self, nome: str):
        self._exigir_plano()
        self.plano._exigir_rascunho()
        antes = len(self.plano.campos_setup)
        self.plano.campos_setup = [c for c in self.plano.campos_setup if c.nome != nome]
        if len(self.plano.campos_setup) == antes:
            raise ErroUsuario(f"Campo de localização {nome} não existe")

    def _remover_derivados(self):
        """Ao mudar um campo principal, sub-campos e segmentos calculados deixam de valer."""
        p = self.plano
        p._exigir_rascunho()
        subs = [c for c in p.campos if c.campo_pai]
        for s in subs:
            p.campos.remove(s)
            self.doses_um.pop(s.nome, None)
        for c in p.campos:                       # pesos que o field-in-field mudou voltam ao que eram
            if "_peso_antes_fif" in c.__dict__:
                c.peso = c.__dict__.pop("_peso_antes_fif")
        for c in p.campos:
            base = [dict(x) for x in c.segmentos_blindagem] if c.segmentos_blindagem else None
            if c.segmentos and c.segmentos != base:          # a divisão da blindagem faz parte da conformação
                c.segmentos = base
                self.doses_um.pop(c.nome, None)
            elif base and not c.segmentos:
                c.segmentos = base
                self.doses_um.pop(c.nome, None)
            if c.pontos_controle:                # arco VMAT: os pontos de controle saem, o arco fica
                c.pontos_controle = None
                self.doses_um.pop(c.nome, None)
            if p.tecnica == "IMRT":
                p.tecnica = "3D"
            ab = c.__dict__.pop("_abertura_conformada", None)
            if ab is not None:                   # IMRT/compensador: volta à abertura conformada de partida
                c.mlc_a, c.mlc_b, c.jaw_x, c.jaw_y = ab
                self.doses_um.pop(c.nome, None)

    def editar_laminas(self, nome: str, mlc_a: list, mlc_b: list, jaw_x=None, jaw_y=None) -> dict:
        self._exigir_plano()
        c = self._campo(nome)
        self._remover_derivados()
        novo = copy.deepcopy(c)
        novo.mlc_a = [round(float(v), 1) for v in mlc_a]
        novo.mlc_b = [round(float(v), 1) for v in mlc_b]
        if jaw_y is not None:
            novo.jaw_y = tuple(float(v) for v in jaw_y)
        if jaw_x is not None and self.maquina.colim.tem_jaw_x:
            novo.jaw_x = tuple(float(v) for v in jaw_x)
        erros = verificar_mecanica(novo, self.maquina.colim)
        if erros:
            raise ErroUsuario("; ".join(erros))
        c.mlc_a, c.mlc_b, c.jaw_x, c.jaw_y = novo.mlc_a, novo.mlc_b, novo.jaw_x, novo.jaw_y
        c.alvo_conformado = None                      # editado à mão
        c.segmentos_blindagem = None
        c.segmentos = None
        self.doses_um.pop(nome, None)
        self.dose_atualizada = False
        return {"campo": self._campo_json(c)}

    def mover_lamina(self, nome: str, par: int, banco: str, pos_mm: float) -> dict:
        """Arrasto de uma lâmina no BEV, empurrando vizinhas quando o MLC não interdigita (MLCi)."""
        from tps.planejamento.ajuste_mlc import acomodar_lamina
        self._exigir_plano()
        self.plano._exigir_rascunho()
        c = self._campo(nome)
        if banco not in ("a", "b") or not 0 <= int(par) < self.maquina.colim.n_pares:
            raise ErroUsuario("Lâmina inválida")
        a, b = acomodar_lamina(c.mlc_a, c.mlc_b, self.maquina.colim, int(par), banco, float(pos_mm))
        return self.editar_laminas(nome, a, b)

    def mover_laminas(self, nome: str, laminas: list) -> dict:
        """Várias lâminas de uma vez (seleção no BEV): cada item {par, banco, pos}; uma só edição no histórico."""
        from tps.planejamento.ajuste_mlc import acomodar_lamina
        self._exigir_plano()
        self.plano._exigir_rascunho()
        c = self._campo(nome)
        if not laminas:
            raise ErroUsuario("Nenhuma lâmina selecionada")
        a, b = c.mlc_a, c.mlc_b
        for it in laminas:
            par, banco = int(it.get("par", -1)), str(it.get("banco", ""))
            if banco not in ("a", "b") or not 0 <= par < self.maquina.colim.n_pares:
                raise ErroUsuario("Lâmina inválida")
            a, b = acomodar_lamina(a, b, self.maquina.colim, par, banco, float(it["pos"]))
        return self.editar_laminas(nome, a, b)

    def ajustar_laminas_selecionadas(self, nome: str, laminas: list, alvo: str, margem_mm: float = 0.0,
                                     proteger: str | None = None, margem_protecao_mm: float = 0.0,
                                     prioridade_alvo: bool = False) -> dict:
        """Ajusta só as lâminas selecionadas à projeção de uma estrutura (com margem), opcionalmente tirando a
        projeção de outra estrutura (com a margem dela). As outras lâminas e os jaws ficam como estão.

        A abertura é calculada como no ajuste do campo inteiro (mesma projeção e mesmas regras do colimador) numa
        cópia; depois cada lâmina escolhida vai para a posição que teria ali."""
        import copy

        from tps.planejamento.ajuste_mlc import acomodar_lamina
        self._exigir_plano()
        self.plano._exigir_rascunho()
        c = self._campo(nome)
        colim = self.maquina.colim
        if not laminas:
            raise ErroUsuario("Nenhuma lâmina selecionada")
        if alvo not in self.estruturas:
            raise ErroUsuario(f"Estrutura {alvo} não existe")
        if proteger and proteger not in self.estruturas:
            raise ErroUsuario(f"Estrutura {proteger} não existe")
        if not self.estruturas[alvo].mascara.any():
            raise ErroUsuario(f"{alvo} está vazia")
        g = self.grade
        blind = [(self.estruturas[proteger].mascara, self._margem(float(margem_protecao_mm)))] if proteger else []
        ref = copy.deepcopy(c)
        try:
            ajustar(ref, colim, [(self.estruturas[alvo].mascara, self._margem(float(margem_mm)))], blind,
                    (g.x, g.y, g.z), OpcoesAjuste("fora", 0.0, segmentos="envelope"),
                    prioridade_alvo=bool(prioridade_alvo), nome_alvo=alvo)
        except ValueError as e:
            raise ErroUsuario(f"{nome}: {e}") from e
        a, b = list(c.mlc_a), list(c.mlc_b)
        fora = 0
        itens = sorted({(int(it.get("par", -1)), str(it.get("banco", ""))) for it in laminas})
        for par, banco in itens:
            if banco not in ("a", "b") or not 0 <= par < colim.n_pares:
                raise ErroUsuario("Lâmina inválida")
            if ref.mlc_b[par] - ref.mlc_a[par] <= colim.gap_minimo_mm + 0.05:
                fora += 1                                 # a estrutura não passa por este par: a lâmina fecha
            a, b = acomodar_lamina(a, b, colim, par, banco, float(ref.mlc_a[par] if banco == "a" else ref.mlc_b[par]))
        r = self.editar_laminas(nome, a, b)
        r["ajuste_laminas"] = {"laminas": len(itens), "fechadas": fora, "alvo": alvo, "proteger": proteger or None}
        self._registrar(f"{nome}: {len(itens)} lâmina(s) ajustada(s) a {alvo} (+{float(margem_mm):g} mm)"
                        + (f", protegendo {proteger} (+{float(margem_protecao_mm):g} mm)" if proteger else ""))
        return r

    def mover_jaw(self, nome: str, jaw: str, pos_mm: float) -> dict:
        self._exigir_plano()
        self.plano._exigir_rascunho()
        c = self._campo(nome)
        colim = self.maquina.colim
        pos = round(float(pos_mm), 1)
        if jaw in ("y1", "y2"):
            jy = list(c.jaw_y)
            k = 0 if jaw == "y1" else 1
            jy[k] = float(np.clip(pos, -colim.jaw_y_max_mm, colim.jaw_y_max_mm))
            if jy[1] - jy[0] < 5:
                raise ErroUsuario("Abertura Y menor que 5 mm")
            return self.editar_laminas(nome, c.mlc_a, c.mlc_b, None, jy)
        if jaw in ("x1", "x2") and colim.tem_jaw_x and c.jaw_x:
            jx = list(c.jaw_x)
            k = 0 if jaw == "x1" else 1
            jx[k] = float(np.clip(pos, -colim.jaw_x_max_mm, colim.jaw_x_max_mm))
            if jx[1] - jx[0] < 5:
                raise ErroUsuario("Abertura X menor que 5 mm")
            return self.editar_laminas(nome, c.mlc_a, c.mlc_b, jx, None)
        raise ErroUsuario("Jaw inválido")

    def desenhar_laminas(self, nome: str, pontos: list, modo: str = "abrir", encontro="fora") -> dict:
        """As lâminas e os jaws vão para a forma desenhada no BEV (como no Eclipse)."""
        from tps.planejamento.ajuste_mlc import laminas_para_desenho
        self._exigir_plano()
        self.plano._exigir_rascunho()
        c = self._campo(nome)
        try:
            r = laminas_para_desenho(c, self.maquina.colim, pontos, modo, encontro)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        out = self.editar_laminas(nome, r.campo.mlc_a, r.campo.mlc_b, r.campo.jaw_x, r.campo.jaw_y)
        self._registrar(f"{nome}: lâminas ajustadas a um desenho ({modo}, encontro {encontro})")
        out["avisos"] = r.avisos
        return out

    def remover_campo(self, nome: str):
        self._exigir_plano()
        self._remover_derivados()
        c = self._campo(nome)
        self.plano.campos.remove(c)
        self.doses_um.pop(nome, None)
        self.dose_atualizada = False

    # ================================================================== densidade, bolus, pontos
    def _aplicar_eta(self, manter_dose: bool = False):
        """η da grade = original do CT + bolus (água) + densidades forçadas. Toda mudança invalida a dose
        (manter_dose: só ao trazer de volta um plano guardado, cuja dose foi calculada com esse mesmo η)."""
        p = self.plano
        eta = self.eta_original.copy()
        for b in p.bolus:
            m = self.estruturas.get(b["nome"])
            if m is not None:
                eta[m.mascara] = 1.0
        for nome, val in p.densidades.items():
            if nome in self.estruturas:
                v, modo = _densidade(val)
                m = self.estruturas[nome].mascara
                if modo == "preencher":                  # só o que for menos denso que o valor (ar, gás)
                    eta[m] = np.maximum(eta[m], v)
                else:                                    # forçar: todo voxel da estrutura
                    eta[m] = v
        self.grade.eta = eta.astype(np.float32)
        if manter_dose:
            return
        self.doses_um, self.dose_fx, self.dose_atualizada = {}, None, False
        if p.estado == "RASCUNHO":                           # bolus muda a SSD; plano aprovado não é tocado
            for c in p.campos:
                c.ssd_mm = calculo.ssd_no_eixo(self.grade, c)

    def definir_densidade(self, estrutura: str, valor, modo: str = "forcar"):
        """Densidade eletrônica relativa atribuída a uma estrutura. modo "forcar": todo voxel recebe o valor (ex.:
        prótese, contraste); "preencher": só os voxels menos densos que o valor sobem para ele (ar no reto, gás)."""
        self._exigir_plano()
        self.plano._exigir_rascunho()
        if estrutura not in self.estruturas:
            raise ErroUsuario(f"Estrutura {estrutura} não existe")
        if modo not in ("forcar", "preencher"):
            raise ErroUsuario("Modo da densidade: forcar ou preencher")
        if valor in (None, ""):
            self.plano.densidades.pop(estrutura, None)
        else:
            v = float(str(valor).replace(",", "."))
            if not 0.0 <= v <= 4.0:
                raise ErroUsuario("Densidade eletrônica relativa deve estar entre 0 e 4")
            self.plano.densidades[estrutura] = v if modo == "forcar" else {"valor": v, "modo": "preencher"}
        self._aplicar_eta()
        self._registrar(f"Densidade de {estrutura}: " + (f"{valor} ({'forçar' if modo == 'forcar' else 'preencher'})"
                                                         if valor not in (None, '') else "do CT"))

    def criar_bolus(self, espessura_mm: float, campos: list[str]) -> str:
        """Bolus virtual de água sobre a pele, na entrada dos campos escolhidos (projeção da abertura)."""
        self._exigir_plano()
        self.plano._exigir_rascunho()
        from scipy.ndimage import distance_transform_edt
        from tps.planejamento.um_tabela import _ponto_aberto
        esp = float(espessura_mm)
        if not 2.0 <= esp <= 30.0:
            raise ErroUsuario("Espessura do bolus entre 2 e 30 mm")
        g = self.grade
        corpo = self._corpo()
        h = np.array([abs(g.z[1] - g.z[0]), abs(g.y[1] - g.y[0]), abs(g.x[1] - g.x[0])])
        dist = distance_transform_edt(~corpo, sampling=h)
        casca = (~corpo) & (dist - h.min() / 2 <= esp + 1e-6)     # distância medida da superfície (meio voxel)
        kz, ky, kx = np.nonzero(casca)
        pts = np.column_stack([g.x[kx], g.y[ky], g.z[kz]])
        sel = np.zeros(len(pts), bool)
        from scipy.ndimage import map_coordinates
        cs = [self._campo(n) for n in campos] if campos else [c for c in self.plano.campos if not c.campo_pai]
        if not cs:
            raise ErroUsuario("Crie os campos antes do bolus")
        for c in cs:
            fr = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, "HFS")
            r = pts - fr.source
            prof = r @ fr.w
            u, v = 1000.0 * (r @ fr.u) / prof, 1000.0 * (r @ fr.v) / prof
            dentro = np.array([_ponto_aberto(c, self.maquina.colim, a, b) for a, b in zip(u, v)])
            # só o lado de entrada: entre a fonte e o ponto não há corpo
            idx = np.nonzero(dentro)[0]
            for k in idx:
                t = np.linspace(0.1, 0.97, 25)
                q = fr.source + np.outer(t, pts[k] - fr.source)
                val = map_coordinates(corpo.astype(np.float32), [(q[:, 2] - g.z[0]) / (g.z[1] - g.z[0]),
                                                                  (q[:, 1] - g.y[0]) / (g.y[1] - g.y[0]),
                                                                  (q[:, 0] - g.x[0]) / (g.x[1] - g.x[0])],
                                      order=0, mode="constant")
                if val.max() < 0.5:
                    sel[k] = True
        if not sel.any():
            raise ErroUsuario("O bolus ficou vazio: confira os campos")
        m = np.zeros_like(corpo)
        m[kz[sel], ky[sel], kx[sel]] = True
        nome = f"BOLUS_{esp:g}mm_{len(self.plano.bolus) + 1}"
        self.estruturas[nome] = Estrutura(nome, "BOLUS", (255, 170, 60), m)
        self.plano.bolus.append({"nome": nome, "espessura_mm": esp, "campos": [c.nome for c in cs],
                                 "volume_cc": round(float(m.sum()) * g.voxel_cc, 1)})
        self._aplicar_eta()
        self._registrar(f"Bolus {nome} em {', '.join(c.nome for c in cs)}")
        return nome

    def remover_bolus(self, nome: str):
        self._exigir_plano()
        self.plano._exigir_rascunho()
        self.plano.bolus = [b for b in self.plano.bolus if b["nome"] != nome]
        self.estruturas.pop(nome, None)
        self._aplicar_eta()

    # ---------------------------------------------------------------- estruturas derivadas
    def criar_estrutura(self, nome: str, operacao: str, a: str, b: str | None = None, margens=None,
                        contrair: bool = False, interno_mm: float = 0.0, externo_mm: float = 0.0,
                        nivel_gy: float | None = None, cor=None, recortar_pele_mm: float | None = None,
                        itens: list | None = None, substituir: bool = False) -> dict:
        """Margem (simétrica/assimétrica, expandir ou contrair), união, interseção, subtração, anel ou isodose.
        recortar_pele_mm: tira o que sair do corpo (BODY), deixando essa distância da pele (0 = rente à pele).
        operacao="composta": várias estruturas de uma vez, na ordem de `itens` =
        [{"estrutura", "op": "add" | "sub" | "int", "margens": mm ou {direção: mm} (negativo contrai)}] — cada uma
        ganha a sua margem e é somada, subtraída ou interceptada com o resultado até ali.
        substituir: refaz uma estrutura derivada que já existe com esse nome."""
        from tps.planejamento import estruturas as E
        g = self.grade
        if g is None:
            raise ErroUsuario("Carregue um CT primeiro")
        nome = (nome or "").strip()[:32]
        if not nome:
            raise ErroUsuario("Dê um nome à estrutura")
        if nome in self.estruturas:
            if not (substituir and nome in self.derivadas):
                raise ErroUsuario(f"Já existe a estrutura {nome}" + (" (só estruturas derivadas podem ser refeitas)"
                                                                      if substituir else ""))
            self._bloqueio_aprovacao(nome)
        passo = (abs(g.z[1] - g.z[0]), abs(g.y[1] - g.y[0]), abs(g.x[1] - g.x[0]))
        if operacao == "composta":
            a = ", ".join(f"{ {'add': '+', 'sub': '−', 'int': '∩'}.get(i.get('op', 'add'), '+')}{i.get('estrutura')}"
                          for i in itens or [])
        elif operacao != "isodose" and a not in self.estruturas:
            raise ErroUsuario(f"Estrutura {a} não existe")
        try:
            if operacao == "margem":
                m = E.margem(self.estruturas[a].mascara, passo, margens if margens is not None else 0.0, contrair)
            elif operacao in ("uniao", "intersecao", "subtracao", "xor"):
                if b not in self.estruturas:
                    raise ErroUsuario(f"Estrutura {b} não existe")
                m = E.booleana(self.estruturas[a].mascara, self.estruturas[b].mascara, operacao)
            elif operacao == "anel":
                m = E.anel(self.estruturas[a].mascara, passo, float(interno_mm), float(externo_mm))
                m &= self._corpo()
            elif operacao == "composta":
                m = self._estrutura_composta(itens or [], passo, nome)
            elif operacao == "isodose":
                self._exigir(self.dose_atualizada, "Calcule a dose antes de criar estrutura de isodose")
                total = self.dose_fx * self.plano.prescricao.fracoes
                m = E.de_isodose(total, float(nivel_gy), self._corpo())
            else:
                raise ErroUsuario(f"Operação desconhecida: {operacao}")
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        if recortar_pele_mm is not None and m.any():
            corpo = self._corpo()
            if recortar_pele_mm > 0:
                corpo = E.margem(corpo, passo, float(recortar_pele_mm), True)
            m &= corpo
        if not m.any():
            raise ErroUsuario("A estrutura resultante ficou vazia")
        paleta = [(255, 0, 255), (0, 220, 220), (255, 140, 0), (150, 120, 255), (120, 220, 60), (255, 90, 140),
                  (80, 160, 255), (230, 200, 60)]
        cor = tuple(cor) if cor else ((255, 255, 0) if operacao == "isodose" else paleta[len(self.derivadas) % len(paleta)])
        self.estruturas[nome] = Estrutura(nome, "DERIVADA", cor, m,
                                          self._contornos_de_mascara(m) if self.tipo == "ct" else [])
        self.derivadas[nome] = {"operacao": operacao, "a": a, "b": b, "margens": margens, "contrair": contrair,
                                "interno_mm": interno_mm, "externo_mm": externo_mm, "nivel_gy": nivel_gy,
                                "recortar_pele_mm": recortar_pele_mm, "itens": itens if operacao == "composta" else None}
        self._atualizar_avaliacao()
        self._registrar(f"Estrutura {nome} criada ({operacao} de {a}{' e ' + b if b else ''})")
        return {"nome": nome, "volume_cc": round(float(m.sum()) * g.voxel_cc, 1)}

    def _estrutura_composta(self, itens: list, passo, nome_novo: str) -> np.ndarray:
        """Soma, subtrai e intercepta várias estruturas em sequência, cada uma com a sua margem (mm; negativo contrai)."""
        from tps.planejamento import estruturas as E
        if not itens:
            raise ErroUsuario("Escolha pelo menos uma estrutura")
        res = None
        for k, it in enumerate(itens):
            n, op = str(it.get("estrutura") or ""), str(it.get("op") or "add")
            if n not in self.estruturas:
                raise ErroUsuario(f"Estrutura {n} não existe")
            if op not in ("add", "sub", "int"):
                raise ErroUsuario(f"Operação desconhecida: {op}")
            m = self.estruturas[n].mascara
            mg = it.get("margens")
            if mg not in (None, "", 0, 0.0):
                d = {q: float(mg) for q in E.DIRECOES} if not isinstance(mg, dict) else {q: float(mg.get(q) or 0.0) for q in E.DIRECOES}
                cresce = {q: max(v, 0.0) for q, v in d.items()}
                encolhe = {q: max(-v, 0.0) for q, v in d.items()}
                if any(cresce.values()):
                    m = E.margem(m, passo, cresce)
                if any(encolhe.values()):
                    m = E.margem(m, passo, encolhe, True)
            if res is None:
                if op != "add":
                    raise ErroUsuario("A primeira estrutura da lista tem que ser somada (+)")
                res = m.copy()
            elif op == "add":
                res |= m
            elif op == "sub":
                res &= ~m
            else:
                res &= m
        return res

    # ---------------------------------------------------------------- ferramentas de contorno
    def _contornos_de_mascara(self, mascara: np.ndarray) -> list:
        """Polígonos em cada corte do CT a partir de uma máscara na grade de dose (estruturas derivadas)."""
        from scipy.interpolate import RegularGridInterpolator
        from tps.planejamento.contorno import poligonos_de_mascara
        g = self.grade
        _cx, _cy, cz = self.ct.axes()
        xs = np.arange(g.x[0], g.x[-1] + 1e-6, min(1.0, float(g.x[1] - g.x[0]) / 2))
        ys = np.arange(g.y[0], g.y[-1] + 1e-6, min(1.0, float(g.y[1] - g.y[0]) / 2))
        it = RegularGridInterpolator((g.z, g.y, g.x), mascara.astype(np.float32), bounds_error=False, fill_value=0.0)
        Y, X = np.meshgrid(ys, xs, indexing="ij")
        out = []
        dz = abs(float(g.z[1] - g.z[0])) / 2
        for z in cz:
            if z < g.z[0] - dz or z > g.z[-1] + dz:
                continue
            f = it(np.stack([np.full_like(X, z), Y, X], -1)) >= 0.5
            if f.any():
                out += poligonos_de_mascara(f, xs, ys, float(z))
        return out

    # ---------------------------------------------------------------- estender a TC
    ARQ_EXTENSAO = "extensao_tps.json"

    def _extensao_da_pasta(self) -> dict:
        try:
            d = json.loads((Path(self.pasta_ct) / self.ARQ_EXTENSAO).read_text(encoding="utf-8"))
            return {"pes": int(d.get("pes", 0)), "cabeca": int(d.get("cabeca", 0))}
        except Exception:
            return {"pes": 0, "cabeca": 0}

    def _estender_externo(self, pes: int, cabeca: int) -> list[str]:
        """Leva o contorno externo (e só ele) aos cortes acrescentados, repetindo o do último corte original de cada
        extremidade, que é o que a imagem desses cortes mostra. Devolve os nomes das estruturas alteradas."""
        cz = self.ct.axes()[2]
        n = len(cz)
        if n < 3 or (pes <= 0 and cabeca <= 0):
            return []
        tol = float(abs(cz[1] - cz[0])) / 2 + 0.01
        feitos = []
        for e in self.estruturas.values():
            if not (e.tipo.upper() == "EXTERNAL" and e.contornos):
                continue
            mudou = False
            for novos, ref in ((range(0, min(pes, n - 1)), min(pes, n - 1)),
                               (range(max(n - cabeca, 1), n), max(n - cabeca - 1, 0))):
                base = [c for c in e.contornos if abs(float(c[0, 2]) - float(cz[ref])) <= tol]
                if not base:
                    continue                                  # o externo não chegava ao fim da imagem: nada a repetir
                for k in novos:
                    if any(abs(float(c[0, 2]) - float(cz[k])) <= tol for c in e.contornos):
                        continue
                    for c in base:
                        q = np.array(c, float)
                        q[:, 2] = float(cz[k])
                        e.contornos.append(q)
                    mudou = True
            if mudou:
                feitos.append(e.nome)
        return feitos

    def estender_ct(self, cabeca: int = 0, pes: int = 0) -> dict:
        """Aumenta a TC no sentido da cabeça, dos pés ou dos dois, repetindo o último corte de cada extremidade pelo
        número de cortes pedido (mesma grade, mesmo passo). Serve para o campo que passa do fim da imagem: sem isso
        o cálculo trata como ar o que na verdade é paciente. Os cortes novos são gravados na pasta do caso como
        DICOM, marcados como estendidos; o contorno externo acompanha. Os outros contornos não mudam."""
        from tps.imaging.ct import estender_serie
        self._exigir(self.tipo == "ct", "Só em TC de paciente")
        cabeca, pes = int(cabeca or 0), int(pes or 0)
        if cabeca < 0 or pes < 0 or (cabeca == 0 and pes == 0):
            raise ErroUsuario("Diga quantos cortes acrescentar (cabeça, pés ou os dois)")
        if cabeca > 150 or pes > 150:
            raise ErroUsuario("No máximo 150 cortes por extremidade")
        if self.plano is not None or self.outros_planos:
            raise ErroUsuario("Estenda a TC antes de criar o plano: com plano aberto, a grade de dose e as doses já "
                              "calculadas deixariam de valer. Tire os planos da sessão (Plano › Tirar o plano da "
                              "sessão) e repita; planos salvos desta TC reabrem pedindo novo cálculo")
        if self.estruturas_aprovadas:
            raise ErroUsuario("Estruturas aprovadas: desaprove antes de estender a TC (o contorno externo muda)")
        g0 = self.grade
        vox = float(g0.z[1] - g0.z[0]) if len(g0.z) > 1 else float(g0.x[1] - g0.x[0])
        try:
            criados = estender_serie(self.pasta_ct, pes=pes, cabeca=cabeca)
            self.ct = read_ct_series(self.pasta_ct)
        except (ValueError, NotImplementedError, OSError) as e:
            raise ErroUsuario(f"Não foi possível estender a TC: {e}") from e
        ant = self._extensao_da_pasta()
        tot = {"pes": ant["pes"] + pes, "cabeca": ant["cabeca"] + cabeca}
        try:
            (Path(self.pasta_ct) / self.ARQ_EXTENSAO).write_text(json.dumps(tot), encoding="utf-8")
        except OSError:
            pass
        # grade nova = a antiga com planos a mais nas pontas (mesmo alinhamento): as máscaras só ganham planos vazios
        cz = self.ct.axes()[2]
        kf = int(np.floor((g0.z[0] - cz[0]) / vox + 1e-6))
        z0 = float(g0.z[0] - kf * vox)
        caixa = ((float(g0.x[0]), float(g0.x[-1])), (float(g0.y[0]), float(g0.y[-1])), (z0, float(cz[-1])))
        self.grade = calculo.grade_de_dose(self.ct, self.curva, vox, caixa)
        g = self.grade
        kh = len(g.z) - len(g0.z) - kf
        if kh < 0 or g.eta.shape[1:] != g0.eta.shape[1:]:
            raise ErroUsuario("A grade nova não casou com a antiga; reabra o caso para refazer a grade")
        for e in self.estruturas.values():
            e.mascara = np.pad(e.mascara, ((kf, kh), (0, 0), (0, 0)))
        for nome in self._estender_externo(tot["pes"], tot["cabeca"]):
            self._rasterizar(self.estruturas[nome])
            self.editadas.add(nome)
        self.eta_ct = g.eta.copy()
        self._mascarar_fora_do_corpo()
        if hasattr(self, "_mu_drr_cache"):
            del self._mu_drr_cache
        self._registrar(f"TC estendida: +{cabeca} corte(s) no sentido da cabeça e +{pes} no dos pés "
                        f"({len(criados)} cortes copiados da extremidade; agora {self.ct.hu.shape[0]} cortes)")
        return self.resumo()

    # ---------------------------------------------------------------- artefato metálico
    ARQ_MAR = "mar_tps.npz"

    def _aplicar_mar_gravado(self, pasta) -> dict | None:
        """Se a pasta do caso tem a redução de artefato gravada (e ela casa com a TC), troca os cortes corrigidos."""
        arq = Path(pasta) / self.ARQ_MAR
        if not arq.exists():
            return None
        try:
            d = np.load(arq)
            idx, hu, z = d["indices"], d["hu"], d["z"]
            cz = self.ct.axes()[2]
            if hu.shape[1:] != self.ct.hu.shape[1:] or idx.max() >= len(cz) or not np.allclose(cz[idx], z, atol=0.05):
                return {"erro": "a redução de artefato gravada não casa mais com a TC e foi ignorada"}
            self.ct.hu[idx] = hu.astype(self.ct.hu.dtype)
            return {"cortes": int(len(idx)), "limiar_hu": float(d["limiar_hu"]), "z_min": float(z.min()),
                    "z_max": float(z.max())}
        except Exception as e:  # noqa: BLE001
            return {"erro": f"redução de artefato gravada ilegível ({e})"}

    def _refazer_densidade(self):
        """A imagem mudou (mesma geometria): refaz a densidade da grade de dose, sem mexer nas estruturas."""
        g0 = self.grade
        vox = float(g0.z[1] - g0.z[0]) if len(g0.z) > 1 else float(g0.x[1] - g0.x[0])
        caixa = ((float(g0.x[0]), float(g0.x[-1])), (float(g0.y[0]), float(g0.y[-1])), (float(g0.z[0]), float(g0.z[-1])))
        g = calculo.grade_de_dose(self.ct, self.curva, vox, caixa)
        if g.eta.shape != g0.eta.shape:
            raise ErroUsuario("A grade de dose não pôde ser refeita no mesmo tamanho; reabra o caso")
        self.grade = g
        self.eta_ct = g.eta.copy()
        self._mascarar_fora_do_corpo()
        if hasattr(self, "_mu_drr_cache"):
            del self._mu_drr_cache

    def metal_na_tc(self, limiar_hu: float = 2500.0) -> dict:
        """Quanto metal há na TC acima do limiar (para decidir a redução de artefato) e se ela já foi aplicada."""
        from tps.imaging import mar
        self._exigir(self.tipo == "ct", "Só em TC de paciente")
        m = mar.mascara_do_metal(self.ct.hu, float(limiar_hu))
        cz = self.ct.axes()[2]
        ks = [int(k) for k in np.nonzero(m.any(axis=(1, 2)))[0]]
        sp = self.ct.spacing
        vcc = float(sp[0] * sp[1] * sp[2]) / 1000.0
        grupos = [{"de": g["de"], "ate": g["ate"], "cortes": len(g["cortes"]), "indices": g["cortes"],
                   "z_min": float(min(cz[g["de"]], cz[g["ate"]])), "z_max": float(max(cz[g["de"]], cz[g["ate"]])),
                   "volume_cc": round(g["voxels"] * vcc, 2)} for g in mar.grupos_de_metal(m)]
        return {"limiar_hu": float(limiar_hu), "cortes": len(ks), "indices": ks, "grupos": grupos,
                "z_min": float(cz[ks[0]]) if ks else None, "z_max": float(cz[ks[-1]]) if ks else None,
                "volume_cc": round(float(m.sum()) * float(sp[0] * sp[1] * sp[2]) / 1000.0, 2),
                "hu_max": float(self.ct.hu.max()), "aplicada": getattr(self, "mar_info", None)}

    def reduzir_artefato_metal(self, limiar_hu: float = 2500.0, progresso=None, cortes: list | None = None) -> dict:
        """Reduz as rajadas de artefato metálico (NMAR) nos cortes que têm metal. A TC original (DICOM) não muda: os
        cortes corrigidos ficam num arquivo ao lado, na pasta do caso, e são reaplicados ao abrir; dá para desfazer."""
        from tps.imaging import mar
        self._exigir(self.tipo == "ct", "Só em TC de paciente")
        if self.plano is not None or self.outros_planos:
            raise ErroUsuario("Reduza o artefato antes de criar o plano: a densidade muda e as doses já calculadas "
                              "deixariam de valer. Tire os planos da sessão e repita")
        if not 500.0 <= float(limiar_hu) <= 30000.0:
            raise ErroUsuario("Limiar do metal entre 500 e 30000 HU")
        if getattr(self, "mar_info", None):
            raise ErroUsuario("A redução de artefato já foi aplicada nesta TC: desfaça antes de refazer com outro limiar")
        novo, ks = mar.corrigir_volume(self.ct.hu, float(limiar_hu), cortes=cortes, progresso=progresso,
                                       px_mm=float(self.ct.spacing[0]))
        if not ks:
            raise ErroUsuario("Nenhum dos cortes escolhidos tem metal" if cortes is not None else
                              f"Nenhum metal acima de {float(limiar_hu):.0f} HU (o máximo da TC é "
                              f"{float(self.ct.hu.max()):.0f} HU): baixe o limiar")
        cz = self.ct.axes()[2]
        idx = np.array(ks, int)
        novo[idx] = np.clip(np.rint(novo[idx]), -32768, 32767)      # o que fica na sessão é o que vai para o arquivo
        dif = float(np.abs(novo[idx].astype(np.float32) - self.ct.hu[idx].astype(np.float32)).mean())
        np.savez_compressed(Path(self.pasta_ct) / self.ARQ_MAR, indices=idx, hu=np.rint(novo[idx]).astype(np.int16),
                            z=cz[idx], limiar_hu=float(limiar_hu))
        self.ct.hu[idx] = novo[idx]
        self.mar_info = {"cortes": len(ks), "limiar_hu": float(limiar_hu), "z_min": float(cz[idx].min()),
                         "z_max": float(cz[idx].max())}
        self._refazer_densidade()
        self._registrar(f"Artefato metálico reduzido (NMAR) em {len(ks)} corte(s), z de {cz[idx].min():.0f} a "
                        f"{cz[idx].max():.0f} mm, metal ≥ {float(limiar_hu):.0f} HU; mudança média de {dif:.0f} HU nesses "
                        "cortes. A TC original (DICOM) não foi alterada")
        return {**self.resumo(), "mar": {**self.mar_info, "mudanca_media_hu": round(dif, 1)}}

    def desfazer_artefato_metal(self) -> dict:
        self._exigir(self.tipo == "ct", "Só em TC de paciente")
        if not getattr(self, "mar_info", None):
            raise ErroUsuario("Esta TC não tem redução de artefato aplicada")
        if self.plano is not None or self.outros_planos:
            raise ErroUsuario("Tire os planos da sessão antes de desfazer a redução de artefato")
        (Path(self.pasta_ct) / self.ARQ_MAR).unlink(missing_ok=True)
        try:
            self.ct = read_ct_series(self.pasta_ct)
        except (ValueError, NotImplementedError, OSError) as e:
            raise ErroUsuario(f"Não foi possível reler a TC: {e}") from e
        self.mar_info = None
        self._refazer_densidade()
        self._registrar("Redução de artefato metálico desfeita: TC original de volta")
        return self.resumo()

    def _rasterizar(self, e: Estrutura):
        from tps.dicom_io.rtstruct import Structure
        g = self.grade
        e.mascara = rasterize(Structure(0, e.nome, e.tipo, list(e.contornos), e.cor), g.x, g.y, g.z) \
            if e.contornos else np.zeros(g.eta.shape, bool)

    def nova_estrutura(self, nome: str, tipo: str = "ORGAN", cor=None) -> dict:
        self._exigir(self.tipo == "ct", "Contorno só em CT de paciente")
        nome = (nome or "").strip()[:32]
        if not nome:
            raise ErroUsuario("Dê um nome à estrutura")
        if nome in self.estruturas:
            raise ErroUsuario(f"Já existe a estrutura {nome}")
        cor = tuple(cor) if cor else PALETA[len(self.estruturas) % len(PALETA)]
        self.estruturas[nome] = Estrutura(nome, (tipo or "ORGAN").upper(), cor, np.zeros(self.grade.eta.shape, bool), [])
        self.editadas.add(nome)
        self._registrar(f"Estrutura nova {nome} ({tipo})")
        return {"nome": nome}

    def _bloqueio_aprovacao(self, nome: str):
        """Estrutura aprovada não pode ser alterada nem apagada: é preciso desaprovar (fica registrado quem)."""
        ap = getattr(self, "estruturas_aprovadas", None)
        if ap and nome in (ap.get("nomes") or []):
            raise ErroUsuario(f"{nome} está aprovada (por {ap.get('por')} em {ap.get('quando')}): para alterar ou apagar, "
                              "desaprove as estruturas (✔ Estruturas › Desaprovar)")

    def desaprovar_estruturas(self, usuario: str, papel: str, motivo: str = "") -> dict:
        ap = getattr(self, "estruturas_aprovadas", None)
        if not ap:
            raise ErroUsuario("As estruturas não estão aprovadas")
        self.estruturas_aprovadas = None
        self._registrar(f"Estruturas DESAPROVADAS por {usuario} ({papel})" + (f": {motivo}" if motivo else "")
                        + f" — tinham sido aprovadas por {ap.get('por')} em {ap.get('quando')}")
        return {"desaprovadas_por": usuario, "aprovacao_anterior": ap}

    def _editavel(self, nome: str) -> Estrutura:
        e = self.estruturas.get(nome)
        if e is None:
            raise ErroUsuario(f"Estrutura {nome} não existe")
        self._bloqueio_aprovacao(nome)
        if e.tipo == "BOLUS":
            raise ErroUsuario("O bolus é editado na seção Bolus")
        if not e.contornos and e.mascara.any():
            e.contornos = self._contornos_de_mascara(e.mascara)   # derivada: passa a ter contorno editável
        return e

    def editar_contorno(self, nome: str, idx: int, ferramenta: str, pontos=None, raio_mm: float = 5.0,
                        apagar: bool = False, origem: int | None = None, evitar: list | None = None,
                        borda_hu: float | None = None, preencher: bool = False) -> dict:
        """Edita o contorno no corte axial idx do CT: pincel, poligono, limpar (o corte) ou copiar (de outro corte).

        Ao desenhar (pincel ou polígono, sem apagar):
        - `evitar`: estruturas em que o desenho não entra (o que já era da estrutura não muda);
        - `borda_hu`: o desenho para na borda da imagem — só fica o que tem HU a até `borda_hu` do tecido onde o
          traço começou e está ligado a ele;
        - `preencher`: fecha os vazios da estrutura no corte (desenhou o contorno de fora, o miolo vem junto)."""
        from scipy import ndimage

        from tps.planejamento import contorno as K
        e = self._editavel(nome)
        cx, cy, cz = self.ct.axes()
        if not 0 <= int(idx) < len(cz):
            raise ErroUsuario("Corte fora do CT")
        z = float(cz[int(idx)])
        tol = float(self.ct.spacing[2]) / 2 + 0.01
        atuais = K.poligonos_do_corte(e.contornos, z, tol)
        m = K.mascara_de_poligonos(atuais, cx, cy)
        antes = m.copy()
        try:
            if ferramenta == "pincel":
                m = K.pincel(m, cx, cy, pontos or [], float(raio_mm), bool(apagar))
            elif ferramenta == "poligono":
                m = K.poligono(m, cx, cy, pontos or [], bool(apagar))
            elif ferramenta == "limpar":
                m = np.zeros_like(m)
            elif ferramenta == "copiar":
                if origem is None or not 0 <= int(origem) < len(cz):
                    raise ErroUsuario("Corte de origem inválido")
                m = K.mascara_de_poligonos(K.poligonos_do_corte(e.contornos, float(cz[int(origem)]), tol), cx, cy)
            else:
                raise ErroUsuario(f"Ferramenta desconhecida: {ferramenta}")
        except ValueError as ex:
            raise ErroUsuario(str(ex)) from ex
        if ferramenta in ("pincel", "poligono") and not apagar:
            novo = m & ~antes
            if borda_hu is not None and float(borda_hu) > 0 and novo.any() and pontos:
                novo = self._limitar_pela_borda(novo, np.asarray(pontos, float), int(idx), float(borda_hu),
                                                float(raio_mm) if ferramenta == "pincel" else None)
            for outro in evitar or []:
                o = self.estruturas.get(str(outro))
                if o is None or o.nome == e.nome:
                    continue
                novo &= ~K.mascara_de_poligonos(K.poligonos_do_corte(o.contornos, z, tol), cx, cy)
            m = antes | novo
            if preencher:
                cheio = ndimage.binary_fill_holes(m)
                extra = cheio & ~m
                for outro in evitar or []:               # o preenchimento também não entra no que é para evitar
                    o = self.estruturas.get(str(outro))
                    if o is not None and o.nome != e.nome:
                        extra &= ~K.mascara_de_poligonos(K.poligonos_do_corte(o.contornos, z, tol), cx, cy)
                m = m | extra
        self._guardar_desfazer(e)
        e.contornos = [c for c in e.contornos if abs(float(c[0, 2]) - z) > tol] + K.poligonos_de_mascara(m, cx, cy, z)
        self._depois_de_editar(e)
        return {"nome": nome, "corte": int(idx), "volume_cc": round(float(e.mascara.sum()) * self.grade.voxel_cc, 1)}

    def _limitar_pela_borda(self, novo: np.ndarray, pontos: np.ndarray, idx: int, borda_hu: float,
                            raio_mm: float | None) -> np.ndarray:
        """Do que o traço cobriu, fica o tecido parecido com o do começo do traço e ligado a ele (a borda da imagem
        segura o pincel). A referência é a mediana do HU num disco pequeno em volta do primeiro ponto; a imagem é
        levemente suavizada antes, para o ruído não furar a região."""
        from scipy import ndimage
        cx, cy, _ = self.ct.axes()
        dx, dy = float(cx[1] - cx[0]), float(cy[1] - cy[0])
        hu = ndimage.gaussian_filter(self.ct.hu[idx].astype(np.float32), 0.8 / max(abs(dx), 1e-3))
        X, Y = np.meshgrid(cx, cy)
        r0 = max(1.5, min(3.0, (raio_mm or 6.0) / 3.0))
        semente = np.zeros_like(novo)
        ref = None
        passo = max(1, len(pontos) // 40)
        for px, py in (pontos[::passo] if raio_mm is not None else pontos[:1]):
            d = (X - px) ** 2 + (Y - py) ** 2 <= r0 ** 2
            semente |= d
            if ref is None and d.any():
                ref = hu[d]
        if ref is None or not len(ref):
            return novo
        if raio_mm is None:                              # polígono: referência no miolo do desenho
            miolo = ndimage.binary_erosion(novo, iterations=max(1, int(round(3.0 / abs(dx))))) if novo.sum() > 50 else novo
            ref = hu[miolo if miolo.any() else novo]
            semente = miolo if miolo.any() else novo
        alvo = float(np.median(ref))
        parecido = (np.abs(hu - alvo) <= borda_hu) & (novo | semente)
        rot, n = ndimage.label(parecido)
        if n == 0:
            return novo & False
        quais = np.unique(rot[semente & parecido])
        quais = quais[quais > 0]
        if not len(quais):
            return novo & False
        fica = np.isin(rot, quais) & novo
        return ndimage.binary_fill_holes(ndimage.binary_closing(fica, iterations=1)) & novo

    def interpolar_contorno(self, nome: str) -> dict:
        """Preenche os cortes sem contorno entre cortes contornados (distância com sinal)."""
        from tps.planejamento import contorno as K
        e = self._editavel(nome)
        cx, cy, cz = self.ct.axes()
        tol = float(self.ct.spacing[2]) / 2 + 0.01
        cortes = {}
        for k, z in enumerate(cz):
            pol = K.poligonos_do_corte(e.contornos, float(z), tol)
            if pol:
                cortes[k] = K.mascara_de_poligonos(pol, cx, cy)
        if len(cortes) < 2:
            raise ErroUsuario("Contorne pelo menos dois cortes para interpolar")
        novos = K.interpolar(cortes, cz)
        if not novos:
            return {"nome": nome, "novos_cortes": 0}
        self._guardar_desfazer(e)
        for k, m in novos.items():
            e.contornos += K.poligonos_de_mascara(m, cx, cy, float(cz[k]))
        self._depois_de_editar(e)
        return {"nome": nome, "novos_cortes": len(novos)}

    def corpo_voi(self, limiar_hu: float = -350.0) -> dict:
        """VOI sugerido para o BODY: a caixa do corpo achado (sem a mesa), com 5 mm de folga. A borda posterior (y
        máximo) é a que corta o colchão/mesa."""
        from tps.planejamento import contorno as K
        self._exigir(self.tipo == "ct", "Contorno só em CT de paciente")
        corpo = K.corpo_3d(self.ct.hu, float(limiar_hu), (float(self.ct.spacing[2]), float(self.ct.spacing[1]),
                                                          float(self.ct.spacing[0])))
        cx, cy, cz = (np.asarray(v, float) for v in self.ct.axes())
        if not corpo.any():
            return {"x": [float(cx[0]), float(cx[-1])], "y": [float(cy[0]), float(cy[-1])],
                    "z": [float(cz.min()), float(cz.max())]}
        kk, jj, ii = (np.nonzero(corpo.any(axis=ax))[0] for ax in ((1, 2), (0, 2), (0, 1)))
        f = 5.0
        return {"x": [round(float(cx[ii[0]]) - f, 1), round(float(cx[ii[-1]]) + f, 1)],
                "y": [round(float(min(cy[jj[0]], cy[jj[-1]])) - f, 1), round(float(max(cy[jj[0]], cy[jj[-1]])) + f, 1)],
                "z": [round(float(min(cz[kk[0]], cz[kk[-1]])), 1), round(float(max(cz[kk[0]], cz[kk[-1]])), 1)]}

    def corpo_automatico(self, nome: str = "BODY", limiar_hu: float = -350.0, voi: dict | None = None,
                         suavizar_mm: float = 2.0) -> dict:
        """Contorno externo automático em todos os cortes (limiar de HU, conexo em 3D, sem a mesa, buracos
        preenchidos), só dentro do VOI {x:[min,max], y:[min,max], z:[min,max]} (mm) se dado — a borda posterior do VOI
        corta o colchão/mesa — e suavizado em 3D (tira o zigue-zague onde o corpo encosta na mesa)."""
        from tps.planejamento import contorno as K
        from tps.planejamento import suavizacao as S
        self._exigir(self.tipo == "ct", "Contorno só em CT de paciente")
        if nome not in self.estruturas:
            self.nova_estrutura(nome, "EXTERNAL", (0, 200, 0))
        e = self._editavel(nome)
        cx, cy, cz = (np.asarray(v, float) for v in self.ct.axes())
        self._guardar_desfazer(e)
        passo = (float(self.ct.spacing[2]), float(self.ct.spacing[1]), float(self.ct.spacing[0]))
        hu = self.ct.hu
        sk = sj = si = slice(None)
        if voi:
            def faixa(eixo, lim):
                lo, hi = sorted(float(v) for v in lim)
                ok = np.nonzero((eixo >= lo) & (eixo <= hi))[0]
                self._exigir(len(ok) > 0, "O VOI não cobre a imagem")
                return slice(int(ok[0]), int(ok[-1]) + 1)
            sk, sj, si = faixa(cz, voi.get("z", [cz.min(), cz.max()])), faixa(cy, voi.get("y", [cy.min(), cy.max()])), \
                faixa(cx, voi.get("x", [cx.min(), cx.max()]))
            hu = hu[sk, sj, si]
        corpo = K.corpo_3d(hu, float(limiar_hu), passo)
        x, y, z = cx[si], cy[sj], cz[sk]
        polys, vazios = [], 0
        if suavizar_mm and suavizar_mm > 0 and corpo.any():
            campo, nivel = S.campo_suave(corpo, passo, float(suavizar_mm))
            for k, zz in enumerate(z):
                if not corpo[k].any():
                    vazios += 1
                    continue
                polys += K.sem_aninhados(S.poligonos(campo[k], nivel, x, y, float(zz), min_area_mm2=50.0))
        else:
            for k, zz in enumerate(z):
                if not corpo[k].any():
                    vazios += 1
                    continue
                polys += K.sem_aninhados(K.poligonos_de_mascara(corpo[k], x, y, float(zz), suavizar=0.7, min_pontos=8))
        e.contornos = polys
        self._depois_de_editar(e)
        return {"nome": nome, "volume_cc": round(float(e.mascara.sum()) * self.grade.voxel_cc, 1),
                "cortes_sem_corpo": vazios}

    def operar_contorno(self, nome: str, operacao: str, outra: str, margem_mm: float = 0.0) -> dict:
        """Booleana no lugar, na resolução do CT: nome = nome − outra (subtrair), ∪ (unir) ou ∩ (intersecao), com
        margem opcional em volta da outra (ex.: RETO − (PTV + 3 mm)). Desfazível."""
        from tps.planejamento import contorno as K
        from tps.planejamento import estruturas as E
        if operacao not in ("subtrair", "unir", "intersecao"):
            raise ErroUsuario(f"Operação desconhecida: {operacao}")
        if outra == nome:
            raise ErroUsuario("Escolha outra estrutura")
        e = self._editavel(nome)
        ob = self.estruturas.get(outra)
        if ob is None:
            raise ErroUsuario(f"Estrutura {outra} não existe")
        pb = list(ob.contornos) if ob.contornos else self._contornos_de_mascara(ob.mascara)
        cx, cy, cz = self.ct.axes()
        tol = float(self.ct.spacing[2]) / 2 + 0.01
        dz = float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0
        dy, dx = float(abs(cy[1] - cy[0])), float(abs(cx[1] - cx[0]))
        todos = [c for c in list(e.contornos) + pb]
        if not todos:
            raise ErroUsuario("As duas estruturas estão vazias")
        pts = np.vstack([c[:, :3] for c in todos])
        mg = max(float(margem_mm), 0.0)
        x0, x1 = pts[:, 0].min() - mg - 3 * dx, pts[:, 0].max() + mg + 3 * dx
        y0, y1 = pts[:, 1].min() - mg - 3 * dy, pts[:, 1].max() + mg + 3 * dy
        ix = np.nonzero((cx >= x0) & (cx <= x1))[0]
        iy = np.nonzero((cy >= y0) & (cy <= y1))[0]
        xs, ys = cx[ix], cy[iy]
        A = np.zeros((len(cz), len(ys), len(xs)), bool)
        B = np.zeros_like(A)
        for k, z in enumerate(cz):
            A[k] = K.mascara_de_poligonos(K.poligonos_do_corte(e.contornos, float(z), tol), xs, ys)
            B[k] = K.mascara_de_poligonos(K.poligonos_do_corte(pb, float(z), tol), xs, ys)
        if mg > 0:
            try:
                B = E.margem(B, (dz, dy, dx), mg)
            except ValueError as ex:
                raise ErroUsuario(str(ex)) from ex
        R = A & ~B if operacao == "subtrair" else (A | B if operacao == "unir" else A & B)
        self._guardar_desfazer(e)
        novos = []
        for k, z in enumerate(cz):
            if R[k].any():
                novos += K.poligonos_de_mascara(R[k], xs, ys, float(z))
        e.contornos = novos
        self._depois_de_editar(e)
        txt = {"subtrair": "−", "unir": "∪", "intersecao": "∩"}[operacao]
        self._registrar(f"{nome} = {nome} {txt} {outra}{f' (+{mg:g} mm)' if mg else ''}")
        return {"nome": nome, "volume_cc": round(float(e.mascara.sum()) * self.grade.voxel_cc, 1)}

    def pos_processar_contorno(self, nome: str, suavizar_mm: float = 2.0, fechar_mm: float = 0.0, abrir_mm: float = 0.0,
                               preencher: bool = True, ilhas_cc: float = 0.5, so_maior: bool = False) -> dict:
        """Suavizar (3D, preservando o volume), fechar/abrir, preencher buracos, remover ilhas e manter só a maior
        parte — na resolução do CT. Desfazível. SRS-CNT-020."""
        from tps.planejamento import contorno as K
        from tps.planejamento import suavizacao as S
        e = self._editavel(nome)
        if not e.contornos:
            raise ErroUsuario(f"{nome} está vazia")
        for v, n in ((suavizar_mm, "suavização"), (fechar_mm, "fechamento"), (abrir_mm, "abertura")):
            if not 0 <= float(v) <= 15:
                raise ErroUsuario(f"{n}: use de 0 a 15 mm")
        cx, cy, cz = self.ct.axes()
        tol = float(self.ct.spacing[2]) / 2 + 0.01
        dz = float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0
        dy, dx = float(abs(cy[1] - cy[0])), float(abs(cx[1] - cx[0]))
        pts = np.vstack([c[:, :3] for c in e.contornos])
        folga = 3 * max(suavizar_mm, fechar_mm, 1.0) + 3 * max(dx, dy)
        ix = np.nonzero((cx >= pts[:, 0].min() - folga) & (cx <= pts[:, 0].max() + folga))[0]
        iy = np.nonzero((cy >= pts[:, 1].min() - folga) & (cy <= pts[:, 1].max() + folga))[0]
        xs, ys = cx[ix], cy[iy]
        A = np.stack([K.mascara_de_poligonos(K.poligonos_do_corte(e.contornos, float(z), tol), xs, ys) for z in cz])
        vol0 = float(A.sum()) * dx * dy * dz / 1000.0
        try:
            campo, nivel = S.processar(A, (dz, dy, dx), dx * dy * dz / 1000.0, float(suavizar_mm), float(fechar_mm),
                                       float(abrir_mm), bool(preencher), float(ilhas_cc), bool(so_maior))
        except ValueError as ex:
            raise ErroUsuario(str(ex)) from ex
        novos = []
        for k, z in enumerate(cz):
            novos += S.poligonos(campo[k], nivel, xs, ys, float(z))
        if not novos:
            raise ErroUsuario("A estrutura ficou vazia com essas opções")
        self._guardar_desfazer(e)
        e.contornos = novos
        self._depois_de_editar(e)
        vol1 = float(e.mascara.sum()) * self.grade.voxel_cc
        ops = [f"suavizar {suavizar_mm:g} mm" if suavizar_mm else "", f"fechar {fechar_mm:g} mm" if fechar_mm else "",
               f"abrir {abrir_mm:g} mm" if abrir_mm else "", "preencher" if preencher else "",
               f"ilhas < {ilhas_cc:g} cm³" if ilhas_cc else "", "só a maior parte" if so_maior else ""]
        self._registrar(f"{nome}: pós-processamento ({', '.join(o for o in ops if o)})")
        return {"nome": nome, "volume_antes_cc": round(vol0, 1), "volume_cc": round(vol1, 1),
                "cortes": len({round(float(c[0, 2]), 2) for c in novos})}

    def _estrutura_de_volume(self, nome: str, tipo: str, cor, vol: np.ndarray, sobrescrever: bool = False,
                             suavizar_mm: float = 0.0) -> str:
        """Cria (ou substitui, se foi criada no TPS) uma estrutura a partir de uma máscara na grade do CT."""
        from tps.planejamento import contorno as K
        cx, cy, cz = self.ct.axes()
        if sobrescrever and nome in self.estruturas:
            self._bloqueio_aprovacao(nome)
        if nome in self.estruturas and not (sobrescrever and nome in self.editadas):
            base, k = nome, 2
            while nome in self.estruturas:
                nome = f"{base}_{k}"
                k += 1
        if nome not in self.estruturas:
            self.nova_estrutura(nome, tipo, cor)
        e = self.estruturas[nome]
        self._guardar_desfazer(e)
        polys = []
        if suavizar_mm > 0:                              # contorno automático: suaviza em 3D (sem "degraus")
            from tps.planejamento import suavizacao as S
            dz = float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0
            passo = (dz, float(abs(cy[1] - cy[0])), float(abs(cx[1] - cx[0])))
            # só na caixa da estrutura, com folga de 4 sigmas da gaussiana: mesmo resultado do volume inteiro
            cxa = []
            for eixo in range(3):
                idx = np.nonzero(vol.any(axis=tuple(a for a in range(3) if a != eixo)))[0]
                if not len(idx):
                    break
                f_ = int(np.ceil(4.0 * suavizar_mm / passo[eixo])) + 3
                cxa.append(slice(max(int(idx[0]) - f_, 0), min(int(idx[-1]) + f_ + 1, vol.shape[eixo])))
            if len(cxa) == 3:
                sk, sj, si = cxa
                m = S.preencher(vol[sk, sj, si])
                m = S.remover_ilhas(m, 0.3, passo[0] * passo[1] * passo[2] / 1000.0)
                campo, nivel = S.campo_suave(m, passo, suavizar_mm)
                for q, z in enumerate(cz[sk]):
                    polys += S.poligonos(campo[q], nivel, cx[si], cy[sj], float(z))
        else:
            for k, z in enumerate(cz):
                if vol[k].any():
                    polys += K.poligonos_de_mascara(vol[k], cx, cy, float(z), suavizar=0.4, min_pontos=6)
        e.contornos = polys
        self._depois_de_editar(e)
        return nome

    def _corpo_ct(self) -> np.ndarray:
        from tps.planejamento import contorno as K
        cx, cy, cz = self.ct.axes()
        for e in self.estruturas.values():
            if (e.tipo.upper() == "EXTERNAL" or e.nome.lower() in ("body", "external", "corpo", "externo")) \
                    and e.contornos:
                tol = float(self.ct.spacing[2]) / 2 + 0.01
                return np.stack([K.mascara_de_poligonos(K.poligonos_do_corte(e.contornos, float(z), tol), cx, cy)
                                 for z in cz])
        return K.corpo_3d(self.ct.hu)

    def orgaos_automaticos(self, orgaos: list[str]) -> dict:
        """Órgãos por limiar de HU (rápidos, sem IA): pulmões (E/D) e ossos. Os outros vêm da segmentação por IA."""
        from tps.planejamento import contorno as K
        self._exigir(self.tipo == "ct", "Contorno automático só em CT de paciente")
        cx, cy, cz = self.ct.axes()
        dz = float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0
        corpo = self._corpo_ct()
        criadas = {}
        if "pulmoes" in orgaos:
            esq, dire = K.pulmoes_automaticos(self.ct.hu, corpo, cx, cy, dz)
            if not (esq.any() or dire.any()):
                raise ErroUsuario("Não encontrei pulmões neste CT")
            if esq.any():
                criadas["Pulmao_E"] = self._estrutura_de_volume("Pulmao_E", "ORGAN", (90, 160, 255), esq, True)
            if dire.any():
                criadas["Pulmao_D"] = self._estrutura_de_volume("Pulmao_D", "ORGAN", (60, 220, 255), dire, True)
        if "ossos" in orgaos:
            o = K.ossos_automaticos(self.ct.hu, corpo)
            criadas["Ossos"] = self._estrutura_de_volume("Ossos", "ORGAN", (240, 240, 200), o, True)
        if not criadas:
            raise ErroUsuario("Escolha pelo menos um órgão")
        self._registrar("Contorno automático (limiar de HU): " + ", ".join(criadas.values()) + " — revise antes de usar")
        return {"criadas": list(criadas.values()),
                "volumes_cc": {n: round(float(self.estruturas[n].mascara.sum()) * self.grade.voxel_cc, 1)
                               for n in criadas.values()}}

    def segmentar_ia(self, orgaos: list[str], reto_zmax_mm: float | None = None, suavizar_mm: float = 2.0,
                     revisar=True) -> dict:
        """Órgãos por IA (TotalSegmentator local) e os derivados dela (reto, parede retal, canal anal, bowel bag,
        mama de cada lado, cabeças femorais). Cria/substitui só estruturas do TPS; o RTSTRUCT original não muda."""
        from tps.ia import posprocessamento as P
        from tps.ia import segmentacao as IA
        from tps.planejamento import contorno as K
        self._exigir(self.tipo == "ct", "Contorno automático só em CT de paciente")
        if not orgaos:
            raise ErroUsuario("Escolha pelo menos um órgão")
        pedidos = list(orgaos)
        if "bowel_bag" in pedidos:                      # a bolsa exclui bexiga e reto: segmenta junto
            pedidos += [o for o in ("bexiga", "reto") if o not in pedidos]
        arquivos = sorted(f for f in self.pasta_ct.iterdir() if f.is_file() and self._e_ct(f))
        self.progresso = f"Segmentação automática rodando ({len(pedidos)} órgão(s); na CPU leva alguns minutos)…"
        try:
            try:
                corpo_ct = self._corpo_ct()
            except Exception:  # noqa: BLE001
                corpo_ct = None
            classes = IA.segmentar(arquivos, pedidos, volume=(self.ct.hu, *self.ct.axes()), corpo=corpo_ct)
        except (RuntimeError, ValueError, OSError) as e:
            raise ErroUsuario(str(e)) from e
        except Exception as e:  # noqa: BLE001  (timeout etc.)
            raise ErroUsuario(f"Segmentação por IA falhou: {e}") from e
        classes = {k.lower(): v for k, v in classes.items()}
        cx, cy, cz = self.ct.axes()
        tol = float(self.ct.spacing[2]) / 2 + 0.01
        cache: dict[str, np.ndarray] = {}

        def vol_de(cls):
            chave = ",".join(cls)
            if chave not in cache:
                polys = [c for k in cls for c in classes.get(k, [])]
                cache[chave] = (np.stack([K.mascara_de_poligonos(K.poligonos_do_corte(polys, float(z), tol), cx, cy)
                                          for z in cz]) if polys else None)
            return cache[chave]

        corpo = None
        reto, z_reto, reto_ok = None, None, None
        vols: dict[str, np.ndarray] = {}
        acab: dict[str, tuple] = {}          # acabamento próprio do órgão: aplicado na revisão, numa estrutura _IA
        for o in pedidos:
            nome, _tarefa, cls, cor, pos = IA.ORGAOS[o]
            v = vol_de(cls)
            if v is None or not v.any():
                continue
            if pos in ("reto", "parede_retal", "canal_anal"):
                if reto is None:
                    reto, z_reto = P.reto_do_colon(v, cx, cy, cz, reto_zmax_mm)
                    passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                             float(abs(cx[1] - cx[0])))
                    self.progresso = "IA: seguindo o reto até a borda anal…"
                    # como se desenha: só o tubo retal, até a borda anal (a rede para onde o cólon dela acaba)
                    corpo = self._corpo_ct() if corpo is None else corpo
                    reto_ok = P.reto_completo(reto, v, self.ct.hu, corpo, cy, cz, passo)
                    if not reto_ok.any():
                        reto_ok = reto
                if pos == "reto":
                    v = reto
                    acab[o] = (lambda w: reto_ok, "só o tubo retal, da junção retossigmoide até a borda anal", True)
                else:                                 # derivadas: do reto completo
                    v = (P.parede(reto_ok, cx, cy, IA.PAREDE_RETAL_MM) if pos == "parede_retal"
                         else P.inferior(reto_ok, cz, IA.CANAL_ANAL_MM))
            elif pos == "cabeca_femoral":             # só cabeça e colo: os 7 cm superiores do fêmur
                ks = np.nonzero(v.any(axis=(1, 2)))[0]
                v = v.copy()
                v[np.abs(cz - max(cz[ks])) > IA.CABECA_FEMORAL_MM] = False
            elif pos == "coracao":                    # como se desenha: o saco pericárdico inteiro
                passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                         float(abs(cx[1] - cx[0])))
                apoio = {c_: vol_de([c_]) for c_ in ("aorta", "superior_vena_cava", "atrial_appendage_left", "esophagus")}
                vizinhos = [vol_de([c_]) for c_ in ("esophagus", "liver", "stomach", "trachea", "spinal_cord", *IA._PULMOES)]
                acab[o] = (lambda w, passo=passo, apoio=apoio, vizinhos=vizinhos:
                           P.saco_pericardico(w, self.ct.hu, cy, passo, apoio, vizinhos),
                           "saco pericárdico inteiro: câmaras, gordura pericárdica e raiz dos grandes vasos", True)
            elif pos == "grandes_vasos":              # uma peça só, acima do coração
                self.progresso = "IA: unindo os grandes vasos acima do coração…"
                passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                         float(abs(cx[1] - cx[0])))
                apoio = {c_: vol_de([c_]) for c_ in (*cls, "esophagus", "atrial_appendage_left")}
                cor_ = vol_de(["heart"])
                if cor_ is not None and cor_.any():   # começa onde o coração (saco pericárdico) termina
                    cor_ = P.saco_pericardico(cor_, self.ct.hu, cy, passo, apoio,
                                              [vol_de([c_]) for c_ in ("esophagus", "liver", "trachea", *IA._PULMOES)])
                v = P.grandes_vasos(apoio, cor_, self.ct.hu, cy, cz, passo,
                                    [vol_de([c_]) for c_ in ("esophagus", "trachea", "spinal_cord")])
                if not v.any():
                    continue
            elif pos in ("traqueia", "medula"):
                passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                         float(abs(cx[1] - cx[0])))
                if pos == "traqueia":                 # a luz inteira em cada corte
                    pulmoes = [vol_de([c_]) for c_ in ("lung_upper_lobe_left", "lung_lower_lobe_left",
                                                       "lung_upper_lobe_right", "lung_middle_lobe_right",
                                                       "lung_lower_lobe_right")]
                    acab[o] = (lambda w, passo=passo, pulmoes=pulmoes: P.traqueia(
                        w, self.ct.hu, passo, pulmoes, z_cresce=bool(len(cz) < 2 or cz[1] > cz[0])),
                               "luz inteira mais a parede, até a carina", True)
                else:
                    acab[o] = (lambda w, passo=passo: P.medula(w, self.ct.hu, passo),
                               "forma regularizada corte a corte")
            elif pos in ("lado_e", "lado_d") and cls == ["breast"]:
                if "mamas" not in cache:                  # as duas saem juntas: um corte só, no vale entre elas
                    corpo = self._corpo_ct() if corpo is None else corpo
                    self.progresso = "IA: separando as mamas e levando o contorno da pele à parede torácica…"
                    passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                             float(abs(cx[1] - cx[0])))
                    cache["mamas"] = P.mamas(v, corpo, cx, passo, acabamento=False)
                    partes = [vol_de([c_]) for c_ in ("heart", "liver", "stomach", "spleen", *IA._PULMOES)]
                    dentro_ = None
                    for q in partes:
                        if q is not None:
                            dentro_ = q.copy() if dentro_ is None else (dentro_ | q)
                    if dentro_ is not None and dentro_.any():      # como se desenha: da pele à parede torácica
                        med = vol_de(["spinal_cord"])
                        xm = float(np.mean(cx[np.nonzero(med)[2]])) if med is not None and med.any() else None
                        sobe = bool(len(cz) < 2 or cz[1] > cz[0])
                        cache["mamas_ok"] = tuple(
                            P.mama_ate_parede(cache["mamas"][i], corpo, self.ct.hu, dentro_, cx, cy, passo, l_, sobe, xm,
                                              memoria=cache.setdefault("caixa_toracica", {}))
                            for i, l_ in ((0, "e"), (1, "d")))
                    else:                                          # sem os órgãos de apoio: só o acabamento simples
                        cache["mamas_ok"] = P.mamas(v, corpo, cx, passo, hu=self.ct.hu)
                v = cache["mamas"][0 if pos == "lado_e" else 1]
                acab[o] = (lambda w, i=(0 if pos == "lado_e" else 1): cache["mamas_ok"][i],
                           "da pele à parede torácica, do esterno à linha axilar média, numa peça só", True)
            elif pos in ("lado_e", "lado_d"):
                corpo = self._corpo_ct() if corpo is None else corpo
                v = P.lado(v, corpo, cx, pos == "lado_e")
            elif pos == "bowel_bag":
                osso = self.ct.hu > 200
                ztopo = None
                pr = self.plano.prescricao.estrutura_alvo if self.plano else None
                alvo = self.estruturas.get(pr) if pr else next((e for n, e in self.estruturas.items()
                                                                  if n.upper().startswith("PTV")), None)
                if alvo is not None and alvo.contornos:
                    ztopo = max(float(c[0, 2]) for c in alvo.contornos)
                self.progresso = "IA: montando a bolsa intestinal (envelope das alças)…"
                passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])),
                         float(abs(cx[1] - cx[0])))
                v = P.envelope_alcas(v, passo, hu=self.ct.hu, cavidade_mm=40.0)
                v = P.bowel_bag(v, cz, [vol_de(["urinary_bladder"]), reto_ok if reto_ok is not None else reto, osso], ztopo,
                                IA.BOWEL_BAG_ACIMA_DO_ALVO_MM)
            vols[o] = v
        criadas, faltam = [], []
        for o in orgaos:
            nome, _t, _c, cor, _p = IA.ORGAOS[o]
            v = vols.get(o)
            if v is None or not v.any():
                faltam.append(nome)
                continue
            self.progresso = f"IA: contornando {nome}…"
            try:
                criadas.append(self._estrutura_de_volume(nome, "ORGAN", cor, v, True, float(suavizar_mm)))
            except MemoryError:                      # suavização 3D sem memória: contorno sem suavizar
                criadas.append(self._estrutura_de_volume(nome, "ORGAN", cor, v, True, 0.0))
        if not criadas:
            self.progresso = None
            raise ErroUsuario("A IA não encontrou nenhum dos órgãos pedidos neste CT")
        self._registrar("Segmentação automática: " + ", ".join(criadas) + " — revise antes de usar")
        out = {"criadas": criadas, "nao_encontrados": faltam}
        if revisar:
            out["revisao"], info = self._revisar_delineamentos(orgaos, vols, acab, corpo, cz, cy, cx,
                                                               float(suavizar_mm), revisar)
            out.update(info)
            out["corrigidas"] = [r["corrigida"] for r in out["revisao"] if r.get("corrigida")]
        self.progresso = None
        if z_reto is not None:
            out["reto_limite_superior_mm"] = round(z_reto, 1)
        return out

    def _revisar_delineamentos(self, orgaos, vols, acab, corpo, cz, cy, cx, suavizar_mm: float, modo=True):
        """Revisão automática logo depois da segmentação: o que precisa de ajuste sai numa estrutura nova, com _IA
        no fim do nome; a original fica como a segmentação entregou. SRS-CON-055/056.
        modo: True/"auto" = pela IA (olhando as imagens) se estiver configurada e autorizada, senão pelas regras;
        "ia" = pede a IA (cai nas regras, com aviso, se não der); "regras" = só as regras."""
        from tps.ia import revisao as R
        from tps.ia import segmentacao as IA
        corpo = self._corpo_ct() if corpo is None else corpo
        passo = (float(abs(cz[1] - cz[0])) if len(cz) > 1 else 3.0, float(abs(cy[1] - cy[0])), float(abs(cx[1] - cx[0])))
        finais: dict[str, np.ndarray] = {}
        rel = []
        for o in orgaos:
            v = vols.get(o)
            if v is None or not v.any():
                continue
            nome, _t, _c, cor, _p = IA.ORGAOS[o]
            self.progresso = f"Revisando {nome}…"
            fn, motivo = acab.get(o, (None, ""))[:2]
            corr, aten, nova = R.revisar(o, v, corpo, passo, fn, motivo)
            finais[o] = nova if nova is not None else v
            rel.append({"orgao": o, "estrutura": nome, "corrigidos": corr, "atencao": aten, "nova": nova, "cor": cor})
        info = {"revisao_por": "regras"}
        if modo in (True, "auto", "ia"):
            from tps.ia import revisao_claude as RC
            if RC.disponivel():
                try:
                    # acabamento que define o órgão (coração, mama): já vai aplicado; a IA revisa o resultado
                    fixo = {r["orgao"] for r in rel if len(acab.get(r["orgao"], ())) > 2 and r["nova"] is not None}
                    itens = [{"orgao": r["orgao"], "estrutura": r["estrutura"],
                              "mascara": r["nova"] if r["orgao"] in fixo else vols[r["orgao"]],
                              "achados": r["corrigidos"] + r["atencao"],
                              "acabamento": None if r["orgao"] in fixo else acab.get(r["orgao"], (None,))[:2]
                              if acab.get(r["orgao"]) else None} for r in rel]

                    def prog(t):
                        self.progresso = t
                    ia = RC.revisar(itens, self.ct.hu, corpo, (cx, cy, cz), passo, passo[0] * passo[1] * passo[2] / 1000.0, prog)
                    for r in rel:
                        p = ia["estruturas"][r["estrutura"]]
                        if r["orgao"] in fixo:
                            if p["nova"] is not None:
                                r["corrigidos"] += [*p["problemas"], "feito: " + "; ".join(p["feito"])]
                                r["nova"] = p["nova"]
                        else:
                            r["nova"] = p["nova"]
                            r["corrigidos"] = ([*p["problemas"], "feito: " + "; ".join(p["feito"])] if p["nova"] is not None else [])
                        r["atencao"] = list(p["problemas"]) if p["situacao"] == "conferir" else []
                        r["comentario"] = p.get("comentario") or ""
                        finais[r["orgao"]] = r["nova"] if r["nova"] is not None else vols[r["orgao"]]
                    info = {"revisao_por": "ia", "revisao_modelo": ia["modelo"], "revisao_tokens": ia["uso_tokens"],
                            "revisao_registro": ia["registro"]}
                except Exception as e:  # noqa: BLE001  (sem internet, chave, limite…): as regras continuam valendo
                    from tps.planejamento import assistente_claude as C
                    info["revisao_aviso"] = f"Revisão por IA falhou ({C.mensagem_erro(e)}): feita pelas regras"
            elif modo == "ia":
                info["revisao_aviso"] = ("Revisão por IA não está ligada (Ferramentas › Assistente de IA › enviar recortes "
                                         "da TC): feita pelas regras")
        derivados = {"reto": {"parede_retal", "canal_anal", "colon", "bowel_bag"}, "parede_retal": {"reto", "canal_anal", "colon", "bowel_bag"},
                     "canal_anal": {"reto", "parede_retal", "colon", "bowel_bag"}, "colon": {"reto", "parede_retal", "canal_anal", "bowel_bag"},
                     "bowel_bag": {"reto", "parede_retal", "canal_anal", "colon", "intestino_delgado"},
                     "intestino_delgado": {"bowel_bag"}}
        for r in rel:                                  # sobreposição entre órgãos (já com as correções)
            o, m = r["orgao"], finais[r["orgao"]]
            n = int(m.sum())
            for o2, m2 in finais.items():
                if o2 == o or o2 in derivados.get(o, ()):
                    continue
                s_ = int((m & m2).sum())
                if s_ > 0.02 * min(n, int(m2.sum())) and s_ >= 20:
                    t = f"sobrepõe {IA.ORGAOS[o2][0]} ({100.0 * s_ / n:.0f}% do volume)"
                    if t not in r["atencao"]:
                        r["atencao"].append(t)
        out = []
        for r in rel:
            nome_ia = r["estrutura"] + R.SUFIXO
            corrigida = None
            if r["nova"] is not None:
                cor = tuple(int(c + 0.45 * (255 - c)) for c in r["cor"])
                self.progresso = f"Revisão: criando {nome_ia}…"
                try:
                    corrigida = self._estrutura_de_volume(nome_ia, "ORGAN", cor, r["nova"], True, suavizar_mm)
                except MemoryError:
                    corrigida = self._estrutura_de_volume(nome_ia, "ORGAN", cor, r["nova"], True, 0.0)
                except ErroUsuario as e:               # ex.: a _IA anterior está num plano aprovado
                    r["atencao"].append(f"não foi possível gravar {nome_ia}: {e}")
            out.append({"estrutura": r["estrutura"], "corrigida": corrigida, "corrigidos": r["corrigidos"] if corrigida else [],
                        "atencao": r["atencao"],
                        "situacao": "corrigida" if corrigida else ("atencao" if r["atencao"] else "ok")})
        feitas = [r["corrigida"] for r in out if r["corrigida"]]
        self._registrar("Revisão automática dos delineamentos (" + ("IA" if info["revisao_por"] == "ia" else "regras") + "): " + (
            "estruturas corrigidas criadas — " + ", ".join(feitas) if feitas else "nenhuma correção necessária") +
            (" · conferir: " + ", ".join(r["estrutura"] for r in out if r["atencao"]) if any(r["atencao"] for r in out) else ""))
        return out, info

    def desfazer_contorno(self) -> dict:
        if not self.desfazer_pilha:
            raise ErroUsuario("Nada para desfazer")
        nome, antes = self.desfazer_pilha.pop()
        e = self.estruturas.get(nome)
        if e is None:
            raise ErroUsuario(f"Estrutura {nome} não existe mais")
        e.contornos = antes
        self._depois_de_editar(e, registrar=False)
        return {"nome": nome}

    def _guardar_desfazer(self, e: Estrutura):
        self.desfazer_pilha.append((e.nome, [c.copy() for c in e.contornos]))
        del self.desfazer_pilha[:-30]

    def _depois_de_editar(self, e: Estrutura, registrar: bool = True):
        self._rasterizar(e)
        self.editadas.add(e.nome)
        if e.nome in self.derivadas:                   # editada à mão: deixa de ser derivada
            self.derivadas.pop(e.nome)
            e.tipo = "ORGAN" if not e.nome.upper().startswith("PTV") else "PTV"
        if e.tipo.upper() == "EXTERNAL":
            self._mascarar_fora_do_corpo()
        elif self.plano and e.nome in (self.plano.densidades or {}):
            self._aplicar_eta()
        self._atualizar_avaliacao()

    def remover_estrutura(self, nome: str):
        self._bloqueio_aprovacao(nome)
        if nome not in self.estruturas:
            raise ErroUsuario(f"Estrutura {nome} não existe")
        if self.plano:
            usos = [c.nome for c in self.plano.campos if (c.__dict__.get("_spec") or {}).get("alvo") == nome]
            if usos or self.plano.prescricao.estrutura_alvo == nome:
                raise ErroUsuario(f"A estrutura {nome} é usada pelo plano ({', '.join(usos) or 'prescrição'})")
        if self.plano and self.estruturas[nome].tipo.upper() == "EXTERNAL":
            raise ErroUsuario(f"{nome} é o contorno externo do plano: refaça-o (BODY automático) em vez de apagar")
        dens = bool(self.plano and nome in (self.plano.densidades or {}))
        if dens:
            self.plano.densidades.pop(nome, None)
        self.estruturas.pop(nome, None)
        self.derivadas.pop(nome, None)
        self.editadas.discard(nome)
        if dens:
            self._aplicar_eta()
        self._registrar(f"Estrutura {nome} apagada")
        if self.dose_atualizada and self.resultado:
            self.resultado["dvh"].pop(nome, None)
            self._atualizar_avaliacao()

    def editar_estrutura(self, nome: str, novo_nome: str | None = None, cor=None) -> dict:
        """Troca o nome e/ou a cor de uma estrutura. Estrutura aprovada não muda (desaprovar antes); com o plano
        aprovado, o nome também não. O novo nome é levado para o plano (alvo da prescrição e dos campos,
        densidades), para as derivadas e para o DVH já calculado. SRS-CON-061."""
        if nome not in self.estruturas:
            raise ErroUsuario(f"Estrutura {nome} não existe")
        self._bloqueio_aprovacao(nome)
        e = self.estruturas[nome]
        feito = []
        if cor is not None:
            if isinstance(cor, str):
                h = cor.strip().lstrip("#")
                if len(h) != 6:
                    raise ErroUsuario("Cor inválida")
                cor = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
            cor = tuple(int(max(0, min(255, v))) for v in list(cor)[:3])
            if len(cor) != 3:
                raise ErroUsuario("Cor inválida")
            if tuple(int(v) for v in e.cor) != cor:
                e.cor = cor
                feito.append("cor")
        novo = (novo_nome or "").strip()
        if novo and novo != nome:
            if self.plano is not None and self.plano.estado != "RASCUNHO":
                raise ErroUsuario("O plano está aprovado: desaprove para renomear estruturas")
            if len(novo) > 64 or any(ch in novo for ch in '\\/"<>|'):
                raise ErroUsuario("Nome inválido (até 64 caracteres, sem \\ / \" < > |)")
            if novo in self.estruturas:
                raise ErroUsuario(f"Já existe uma estrutura chamada {novo}")
            e.nome = novo
            self.estruturas = {(novo if k == nome else k): v for k, v in self.estruturas.items()}     # mesma ordem
            if nome in self.derivadas:
                self.derivadas[novo] = self.derivadas.pop(nome)
            for d in self.derivadas.values():                  # derivadas que usam esta como origem
                for k, v in list(d.items()):
                    if v == nome:
                        d[k] = novo
                    elif isinstance(v, list):
                        d[k] = [({**i, "estrutura": novo} if isinstance(i, dict) and i.get("estrutura") == nome
                                 else (novo if i == nome else i)) for i in v]
            self.editadas.discard(nome)
            self.editadas.add(novo)
            planos = ([self.plano] if self.plano is not None else [])
            for p in planos:
                if p.prescricao.estrutura_alvo == nome:
                    p.prescricao.estrutura_alvo = novo
                if nome in (p.densidades or {}):
                    p.densidades[novo] = p.densidades.pop(nome)
                for c in p.campos:
                    sp = c.__dict__.get("_spec")
                    if isinstance(sp, dict) and sp.get("alvo") == nome:
                        sp["alvo"] = novo
            if self.resultado:
                for chave in ("dvh", "estatisticas"):
                    d = self.resultado.get(chave)
                    if isinstance(d, dict) and nome in d:
                        self.resultado[chave] = {(novo if k == nome else k): v for k, v in d.items()}
            feito.append(f"nome → {novo}")
        if feito:
            self._registrar(f"Estrutura {nome}: " + ", ".join(feito))
        return self.resumo()

    def _atualizar_avaliacao(self):
        """Estrutura nova ou removida: atualiza DVH e restrições sem recalcular a dose."""
        if not (self.dose_atualizada and self.resultado and self.plano):
            return
        total = self.dose_fx * self.plano.prescricao.fracoes
        g = self.grade
        self.resultado["dvh"] = {n: dvh(total, e.mascara, g.voxel_cc) for n, e in self.estruturas.items()
                                 if e.mascara.any()}
        self.resultado["restricoes"] = self._avaliar_restricoes(total)

    def _mascarar_fora_do_corpo(self):
        """Como o Monaco e o Eclipse: fora do contorno externo é ar (tira a mesa do tomógrafo, travesseiros…).
        A mesa de tratamento, quando modelada, entra como estrutura com densidade."""
        if self.plano is not None and self.plano.estado != "RASCUNHO":
            return                                   # plano aprovado: a densidade usada fica como estava
        ext = next((e for e in self.estruturas.values() if e.tipo.upper() == "EXTERNAL"), None)
        if ext is None or not ext.mascara.any() or getattr(self, "eta_ct", None) is None:
            self.fora_do_corpo = False
            return
        self.grade.eta = np.where(ext.mascara, self.eta_ct, 0.0).astype(self.eta_ct.dtype)
        self.fora_do_corpo = ext.nome
        if self.plano is not None and self.plano.estado == "RASCUNHO":
            self.eta_original = self.grade.eta.copy()
            self._aplicar_eta()

    def _corpo(self) -> np.ndarray:
        g = self.grade
        for e in self.estruturas.values():
            if e.tipo.upper() == "EXTERNAL" or e.nome.lower() in ("body", "external", "corpo", "externo"):
                return e.mascara
        return self.eta_original > 0.3 if hasattr(self, "eta_original") else g.eta > 0.3

    def adicionar_ponto(self, nome: str, xyz):
        self._exigir_plano()
        nome = (nome or f"P{len(self.plano.pontos) + 1}").strip()[:16]
        if any(p["nome"] == nome for p in self.plano.pontos):
            raise ErroUsuario(f"Já existe o ponto {nome}")
        self.plano.pontos.append({"nome": nome, "xyz": [round(float(v), 1) for v in xyz]})

    def remover_ponto(self, nome: str):
        self._exigir_plano()
        self.plano.pontos = [p for p in self.plano.pontos if p["nome"] != nome]

    def ponto(self, xyz) -> dict:
        """HU, densidade eletrônica relativa (curva da TC, com a densidade atribuída no plano se houver) e dose total
        num ponto (mm) — para o cursor das vistas."""
        if self.ct is None:
            return {}
        cx, cy, cz = (np.asarray(v, float) for v in self.ct.axes())
        x, y, z = (float(v) for v in xyz)
        out = {"xyz": [round(x, 1), round(y, 1), round(z, 1)], "hu": None, "densidade": None, "dose_gy": None}
        if not (min(cx[0], cx[-1]) - 1 <= x <= max(cx[0], cx[-1]) + 1 and min(cy[0], cy[-1]) - 1 <= y <= max(cy[0], cy[-1]) + 1
                and min(cz[0], cz[-1]) - 1 <= z <= max(cz[0], cz[-1]) + 1):
            return out
        i, j, k = (int(np.argmin(np.abs(a - v))) for a, v in ((cx, x), (cy, y), (cz, z)))
        hu = float(self.ct.hu[k, j, i])
        out["hu"] = round(hu, 0)
        if self.curva is not None:
            out["densidade"] = round(float(self.curva(np.array([hu]))[0]), 3)
        g = self.grade
        if g is not None and all(a[0] - 1e-6 <= v <= a[-1] + 1e-6 for v, a in zip((x, y, z), (g.x, g.y, g.z))):
            try:
                eta = getattr(g, "eta", None)
                if eta is not None and self.plano is not None and self.plano.densidades:
                    out["densidade"] = round(float(calculo.valor_em_ponto(eta, g, (x, y, z))), 3)
            except Exception:  # noqa: BLE001
                pass
            if self.dose_atualizada and self.dose_fx is not None:
                n = self.plano.prescricao.fracoes
                tot = calculo.valor_em_ponto(self.dose_fx, g, (x, y, z)) * n
                out["dose_gy"] = round(float(tot), 3)
                out["dose_pct"] = round(float(tot / self.plano.prescricao.dose_total_gy * 100), 1)
        return out

    def info_estrutura(self, nome: str) -> dict:
        """Centro (centroide), extensão, volume e HU / densidade eletrônica média da estrutura."""
        e = self.estruturas.get(nome)
        if e is None or e.mascara is None or not e.mascara.any():
            raise ErroUsuario(f"Estrutura {nome} vazia ou inexistente")
        g = self.grade
        kk, jj, ii = np.nonzero(e.mascara)
        cen = [float(g.x[ii].mean()), float(g.y[jj].mean()), float(g.z[kk].mean())]
        out = {"nome": nome, "centro_mm": [round(v, 1) for v in cen],
               "min_mm": [round(float(g.x[ii].min()), 1), round(float(g.y[jj].min()), 1), round(float(g.z[kk].min()), 1)],
               "max_mm": [round(float(g.x[ii].max()), 1), round(float(g.y[jj].max()), 1), round(float(g.z[kk].max()), 1)],
               "volume_cc": round(float(e.mascara.sum()) * g.voxel_cc, 2)}
        if self.ct is not None:                        # HU na resolução da TC, dentro dos polígonos
            from tps.planejamento import contorno as K
            cx, cy, cz = (np.asarray(v, float) for v in self.ct.axes())
            tol = abs(float(cz[1] - cz[0])) / 2 + 0.01 if len(cz) > 1 else 1.5
            vals = []
            for k, z in enumerate(cz):
                pol = K.poligonos_do_corte(e.contornos, float(z), tol)
                if pol:
                    m = K.mascara_de_poligonos(pol, cx, cy)
                    if m.any():
                        vals.append(self.ct.hu[k][m].astype(np.float32))
            if vals:
                v = np.concatenate(vals)
                out.update({"hu_medio": round(float(v.mean()), 1), "hu_dp": round(float(v.std()), 1),
                            "hu_min": round(float(v.min()), 0), "hu_max": round(float(v.max()), 0)})
                if self.curva is not None:
                    out["densidade_media"] = round(float(self.curva(v).mean()), 3)
        dens = (self.plano.densidades or {}).get(nome) if self.plano else None
        if dens is not None:
            out["densidade_atribuida"] = dens
        return out

    def dose_em(self, xyz) -> dict:
        """Dose total e por campo (Gy, plano completo) num ponto."""
        self._exigir(self.dose_atualizada, "Calcule a dose antes")
        p, g = self.plano, self.grade
        xyz = [float(v) for v in xyz]
        dentro = all(a[0] - 1e-6 <= v <= a[-1] + 1e-6 for v, a in zip(xyz, (g.x, g.y, g.z)))
        if not dentro:
            return {"xyz": xyz, "total_gy": None, "campos": {}}
        n = p.prescricao.fracoes
        campos = {c.nome: round(calculo.valor_em_ponto(self.doses_um[c.nome], g, xyz) * c.mu * n, 3) for c in p.campos}
        tot = calculo.valor_em_ponto(self.dose_fx, g, xyz) * n
        return {"xyz": xyz, "total_gy": round(tot, 3), "pct": round(tot / p.prescricao.dose_total_gy * 100, 1),
                "campos": campos}

    # ================================================================== cálculo
    def calcular(self, opcoes: dict) -> dict:
        from tps.diagnostico import registrar
        registrar(f"[{self.nome or self.id}] cálculo: plano {getattr(self.plano, 'rotulo', '?')} "
                  f"({getattr(self.plano, 'tecnica', '?')}), opções {sorted((opcoes or {}).keys())}")
        try:
            r = self._calcular(opcoes)
        except MemoryError as e:
            registrar(f"[{self.nome or self.id}] cálculo: memória insuficiente")
            raise ErroUsuario("Memória insuficiente para este cálculo: feche outros programas ou use uma grade de "
                              "dose maior (3–4 mm)") from e
        registrar(f"[{self.nome or self.id}] cálculo concluído")
        return r

    def _calcular(self, opcoes: dict) -> dict:
        self._exigir_plano()
        p, m, g = self.plano, self.maquina, self.grade
        self._exigir(bool(p.campos), "Plano sem campos")
        if p.estado == "APROVADO":
            return self._recalcular_aprovado()
        p._exigir_rascunho()
        pr = p.prescricao
        so_normalizar = bool(opcoes.get("so_normalizar"))
        if so_normalizar:
            self._exigir(bool(self.doses_um) and all(c.nome in self.doses_um for c in p.campos),
                         "Calcule a dose antes de renormalizar")
            opcoes = {k: v for k, v in opcoes.items() if k not in ("otimizar_pesos", "field_in_field", "compensador",
                                                                    "proteger_oars", "imrt", "vmat")}
        if opcoes.get("metodo"):
            pr.metodo = opcoes["metodo"]
            if pr.metodo == "ponto":
                pr.ponto_mm = tuple(float(v) for v in opcoes.get("ponto") or self.isocentro)
        if opcoes.get("isodose_pct") is not None:
            pr.isodose_pct = float(opcoes["isodose_pct"])
        if pr.metodo == "cobertura":
            pr.cobertura_volume_pct = float(opcoes.get("cobertura_volume_pct") or pr.cobertura_volume_pct or 95.0)
            pr.cobertura_dose_pct = float(opcoes.get("cobertura_dose_pct") or pr.cobertura_dose_pct or 100.0)
        erros = pr.validar()
        if erros:
            raise ErroUsuario("; ".join(erros))
        alvo = self.estruturas[pr.estrutura_alvo].mascara if pr.estrutura_alvo in self.estruturas else None
        if pr.metodo in ("media_alvo", "cobertura") and alvo is None:
            raise ErroUsuario("Normalização pelo alvo sem estrutura alvo")
        manter_imrt = p.tecnica == "IMRT" and not opcoes.get("imrt")   # recálculo de um IMRT pronto: mesmos segmentos
        arcos = [c for c in p.campos if c.e_arco]
        manter_vmat = bool(arcos) and not opcoes.get("vmat")             # idem para o VMAT: mesmos pontos de controle
        if manter_vmat and not all(c.pontos_controle for c in arcos):
            if p.tecnica == "DCA":
                raise ErroUsuario("Arcos conformacionais alterados: recrie os arcos (Criar arcos conformacionais)")
            raise ErroUsuario("Plano com arcos: otimize o VMAT (os arcos ainda não têm pontos de controle)")
        if opcoes.get("vmat") and not arcos:
            raise ErroUsuario("Crie os arcos antes de otimizar o VMAT")
        reot_vmat = bool((opcoes.get("vmat") or {}).get("reotimizar"))    # reotimizar parte dos arcos que já existem
        if pr.metodo != "um_fixas" and not so_normalizar and not manter_imrt and not manter_vmat and not reot_vmat:
            self._remover_derivados()                           # importado: segmentos e UM são os do plano original
        p.modelo_feixe = self._info_modelo()
        self.avisos = []
        algoritmo = self._algoritmo(opcoes)
        if not so_normalizar:
            self._restaurar_ccc()                               # os otimizadores trabalham com o collapsed cone
        try:
            faltam = [c for c in p.campos if c.nome not in self.doses_um and not (c.e_arco and not c.pontos_controle)]
            if faltam:
                self.doses_um.update(calculo.dose_por_um(g, faltam, m.colim, m.modelo))
            for n in list(self.doses_um):
                if n not in {c.nome for c in p.campos}:
                    self.doses_um.pop(n)
            info = {}
            if opcoes.get("otimizar_pesos") and alvo is not None and len(p.campos) > 1:
                oars = [(self.estruturas[n].mascara, float(i)) for n, i in (opcoes.get("oars") or {}).items()
                        if n in self.estruturas]
                # DCA: nenhum arco abaixo de 30% do maior (UM por grau mínima da máquina e entrega estável)
                w = otimizar_pesos(self.doses_um, alvo, oars, peso_min_rel=0.3 if p.tecnica == "DCA" else 0.05,
                                   corpo=self._corpo())
                for c in p.campos:
                    c.peso = round(w[c.nome], 4)
            corpo = self._corpo()
            fif = opcoes.get("field_in_field")
            if fif and alvo is not None:
                for c in p.campos:
                    c.__dict__["_peso_antes_fif"] = c.peso
            if fif and alvo is not None and isinstance(fif, dict) and fif.get("modo") == "filtro":
                from tps.planejamento.otimizacao3d import field_in_field_filtro
                r = field_in_field_filtro(p, g, self.doses_um, alvo, corpo, m.colim, m.modelo,
                                          niveis_pct=[float(x) for x in (fif.get("niveis") or (97, 94, 91, 88))],
                                          peso_pct=float(fif.get("peso_pct", 3.0)),
                                          campos_base=fif.get("campos") or None)
                info["field_in_field"] = {"modo": "filtro", "subcampos": [c.nome for c in r.subcampos],
                                          "hi_antes": r.hi_antes, "hi_depois": r.hi_depois,
                                          "dmax_antes": r.dmax_antes_pct, "dmax_depois": r.dmax_depois_pct, "avisos": r.avisos}
                self.avisos = list(r.avisos)
                if fif.get("ajuste_fino") and r.subcampos:
                    from tps.planejamento.protecao_oar import ajuste_fino
                    h0, h1, av = ajuste_fino(p, g, self.doses_um, alvo, corpo)
                    info["field_in_field"]["ajuste_fino"] = {"hi_antes": h0, "hi_depois": h1}
                    info["field_in_field"]["hi_depois"] = h1
                    info["field_in_field"]["subcampos"] = [c.nome for c in p.campos if c.campo_pai]
                    self.avisos += av
            elif isinstance(fif, dict) and fif.get("modo") == "compensador" and alvo is not None:
                from tps.planejamento.otimizacao3d import field_in_field_compensador
                r = field_in_field_compensador(p, g, self.doses_um, alvo, corpo, m.colim, m.modelo,
                                               n_niveis=int(fif.get("n_niveis", 8)), campos_base=fif.get("campos"),
                                               um_min=float(opcoes.get("um_min", 3.0)))
                info["field_in_field"] = {"modo": "compensador", "subcampos": [c.nome for c in r.subcampos],
                                          "hi_antes": r.hi_antes, "hi_depois": r.hi_depois, "avisos": r.avisos}
                self.avisos = list(r.avisos)
            elif fif and alvo is not None:
                r = field_in_field(p, g, self.doses_um, alvo, corpo, m.colim, m.modelo,
                                   um_min=float(opcoes.get("um_min", 3.0)))
                info["field_in_field"] = {"subcampos": [c.nome for c in r.subcampos], "hi_antes": r.hi_antes,
                                          "hi_depois": r.hi_depois, "avisos": r.avisos}
                self.avisos = list(r.avisos)
            if p.tecnica == "DCA" and (fif or opcoes.get("compensador") or opcoes.get("proteger_oars") or
                                       opcoes.get("imrt")):
                raise ErroUsuario("Arco conformacional: field-in-field, compensador, proteção de OARs e IMRT não se "
                                  "aplicam (use o bloqueio de órgão ao criar os arcos)")
            vm = opcoes.get("vmat")
            if vm:
                if fif or opcoes.get("compensador") or opcoes.get("proteger_oars") or opcoes.get("imrt") or \
                        opcoes.get("otimizar_pesos"):
                    raise ErroUsuario("VMAT não se combina com field-in-field, compensador, proteção de OARs ou IMRT")
                info["vmat"] = self._otimizar_vmat(vm, corpo)
            im = opcoes.get("imrt")
            if im:
                if fif or opcoes.get("compensador") or opcoes.get("proteger_oars"):
                    raise ErroUsuario("IMRT não se combina com field-in-field, compensador ou proteção de OARs")
                info["imrt"] = self._otimizar_imrt(im, corpo)
            prot = opcoes.get("proteger_oars")
            if prot and alvo is not None:
                if opcoes.get("compensador"):
                    raise ErroUsuario("Use a proteção de OARs ou o compensador, não os dois no mesmo cálculo")
                from tps.planejamento.protecao_oar import ObjetivoOAR, proteger_oars
                objs = []
                for o in prot.get("oars") or []:
                    e = self.estruturas.get(o.get("estrutura"))
                    if e is None:
                        raise ErroUsuario(f"Estrutura {o.get('estrutura')} não existe")
                    val = o.get("valor")
                    objs.append(ObjetivoOAR(e.nome, e.mascara, o.get("metrica", "Dmean"),
                                            float(val) if val not in (None, "") else None,
                                            float(o["volume_pct"]) if o.get("volume_pct") not in (None, "") else None,
                                            float(o.get("prioridade", 5))))
                r = proteger_oars(p, g, self.doses_um, alvo, corpo, m.colim, m.modelo, objs,
                                  criar_subcampos=bool(prot.get("subcampos", True)),
                                  margem_mm=float(prot.get("margem_mm", 5)))
                info["protecao_oars"] = {"subcampos": [c.nome for c in r.subcampos], "hi_antes": r.hi_antes,
                                         "hi_depois": r.hi_depois, "oars": r.oars, "avisos": r.avisos}
                self.avisos += list(r.avisos)
            if opcoes.get("compensador") and alvo is not None:
                comp = opcoes["compensador"]
                r = compensar(p, g, self.doses_um, alvo, m.colim, m.modelo, campos=comp.get("campos") or None,
                              niveis=int(comp.get("niveis", 6)), um_min_segmento=float(comp.get("um_min", 2.0)),
                              corpo=corpo)
                info["compensador"] = {"segmentos": r.n_segmentos, "hi_antes": r.hi_antes, "hi_depois": r.hi_depois,
                                       "historico": r.historico, "avisos": r.avisos}
                self.avisos = list(r.avisos)
            if not so_normalizar:
                self._aplicar_algoritmo(algoritmo, info)        # Monte Carlo: troca a dose/UM de cada campo
            if pr.metodo == "um_fixas":
                if (opcoes.get("otimizar_pesos") or opcoes.get("field_in_field") or opcoes.get("compensador")
                        or opcoes.get("proteger_oars") or opcoes.get("imrt") or opcoes.get("vmat")):
                    raise ErroUsuario("Plano com UM fixas (importado): troque a normalização antes de otimizar, "
                                      "fazer field-in-field ou compensador")
                faltam_um = [c.nome for c in p.campos if not c.mu]
                if faltam_um:
                    raise ErroUsuario(f"Campos sem UM: {', '.join(faltam_um)}")
                self.dose_fx = sum(float(c.mu) * self.doses_um[c.nome] for c in p.campos)
            else:
                self.dose_fx = calculo.normalizar(p, self.doses_um, g, alvo)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        total = self.dose_fx * pr.fracoes
        hist = {n: dvh(total, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        conf = conferir_plano(p, m.colim, m.tabelas, self.doses_um, g,
                              ponto_mm=pr.ponto_mm if pr.metodo == "ponto" else None) if m.tabelas else []
        for k in conf:
            c = self._campo(k["campo"])
            k["compensado"] = bool((c.segmentos and c.segmentos != c.segmentos_blindagem) or c.pontos_controle)
        if p.tecnica in ("IMRT", "VMAT", "DCA") and m.tabelas and alvo is not None:
            conf.append(self._conferencia_composta(alvo))
        hi = indice_homogeneidade(total, alvo) if alvo is not None and alvo.any() else None
        from tps.planejamento import indices as IND
        try:
            ind = IND.calcular(total, alvo, corpo, pr.dose_total_gy, g.voxel_cc,
                               (abs(g.z[1] - g.z[0]), abs(g.y[1] - g.y[0]), abs(g.x[1] - g.x[0])))
        except Exception:  # noqa: BLE001
            ind = {}
        self.resultado = {"dvh": hist, "conferencia_um": conf, "info": info, "hi": hi, "indices": ind,
                          "restricoes": self._avaliar_restricoes(total),
                          "comparacao": self.comparacao_ref(total),
                          "dmax_gy": float(total[corpo].max()) if corpo.any() else float(total.max()),
                          "dmax_xyz": self._posicao_max(total, corpo),
                          "quando": dt.datetime.now().isoformat(timespec="seconds")}
        self.dose_atualizada = True
        self._registrar(f"Dose calculada ({len(p.campos)} campos)")
        return self.resumo()

    # ================================================================== algoritmo da dose final (CCC ou Monte Carlo)
    def _hash_campo(self, c) -> str:
        """Conteúdo do campo que muda a dose por UM (sem UM e peso)."""
        import hashlib
        import json
        d = {k: v for k, v in dataclasses.asdict(c).items() if k not in ("mu", "peso") and not k.startswith("_")}
        return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def _algoritmo(self, opcoes: dict | None = None) -> dict:
        """Algoritmo da dose final do plano: collapsed cone por padrão (também no VMAT, desde a 0.9.15: o Monte Carlo
        a 1% leva dezenas de minutos); Monte Carlo quando pedido, com a incerteza escolhida."""
        p = self.plano
        cd = dict(p.calculo_dose or {})
        if opcoes and opcoes.get("algoritmo"):
            alg = str(opcoes["algoritmo"]).upper()
            if alg not in ("CCC", "MC"):
                raise ErroUsuario("Algoritmo de dose: CCC ou MC")
            cd["algoritmo"] = alg
        if opcoes and opcoes.get("incerteza_mc") not in (None, ""):
            inc = float(opcoes["incerteza_mc"])
            if not 0.3 <= inc <= 5.0:
                raise ErroUsuario("Incerteza do Monte Carlo entre 0,3% e 5%")
            cd["incerteza_pct"] = inc
        if opcoes and opcoes.get("dose_na_agua") is not None:
            cd["dose_na_agua"] = bool(opcoes["dose_na_agua"])
        cd.setdefault("algoritmo", "CCC")
        cd.setdefault("incerteza_pct", 2.0)
        cd.setdefault("dose_na_agua", False)
        return cd

    def _restaurar_ccc(self) -> None:
        """Volta a dose/UM do collapsed cone dos campos que não mudaram (a do MC fica guardada à parte)."""
        guard = getattr(self, "_ccc_guardado", None)
        if not guard:
            return
        self.doses_um = {}
        for c in self.plano.campos:
            h, d = guard.get(c.nome, (None, None))
            if h == self._hash_campo(c):
                self.doses_um[c.nome] = d
        self._ccc_guardado = None

    def _aplicar_algoritmo(self, cd: dict, info: dict) -> None:
        p, m, g = self.plano, self.maquina, self.grade
        if cd["algoritmo"] != "MC":
            p.calculo_dose = {} if p.tecnica != "VMAT" else {**cd}
            return
        if not hasattr(self, "_mc_cache"):
            self._mc_cache = {}
        self._ccc_guardado = {c.nome: (self._hash_campo(c), self.doses_um[c.nome]) for c in p.campos}
        import hashlib
        eta_h = hashlib.sha1(np.ascontiguousarray(g.eta).tobytes()).hexdigest()[:12]   # densidades forçadas mudam
        chave = (f"{cd['incerteza_pct']}|{cd['dose_na_agua']}|{calculo.hash_modelo(m.modelo)}|{p.posicao_paciente}"
                 f"|{eta_h}")
        faltam = [c for c in p.campos if (self._mc_cache.get(c.nome) or ("",))[0] != self._hash_campo(c) + chave]
        if faltam:
            def prog(msg):
                self.progresso = f"Monte Carlo: {msg}"
            try:
                doses, inf = calculo.dose_por_um_mc(g, faltam, m.colim, m.modelo, posicao=p.posicao_paciente,
                                                    incerteza_pct=float(cd["incerteza_pct"]) * np.sqrt(
                                                        len(faltam) / max(len(p.campos), 1)),
                                                    dose_na_agua=bool(cd["dose_na_agua"]), progresso=prog)
            finally:
                self.progresso = None
            for c in faltam:
                self._mc_cache[c.nome] = (self._hash_campo(c) + chave, doses[c.nome], inf[c.nome])
        self.doses_um = {c.nome: self._mc_cache[c.nome][1] for c in p.campos}
        por_campo = {c.nome: self._mc_cache[c.nome][2] for c in p.campos}
        sig = [v["incerteza_pct"] for v in por_campo.values()]
        inc_plano = float(np.sqrt(np.sum(np.square(sig)))) / max(len(sig), 1)
        p.calculo_dose = {**cd, "incerteza_obtida_pct": round(inc_plano, 2)}
        info["mc"] = {"incerteza_pct": round(inc_plano, 2), "campos": por_campo,
                      "dose_na_agua": bool(cd["dose_na_agua"]),
                      "historias": int(sum(v["historias"] for v in por_campo.values())),
                      "tempo_s": round(sum(v["tempo_s"] for v in por_campo.values()), 1)}
        self._registrar(f"Dose por Monte Carlo (incerteza {inc_plano:.2f}%, "
                        f"{'dose na água' if cd['dose_na_agua'] else 'dose no meio'})")

    def _objetivos_otimizacao(self, im: dict) -> tuple[list, list, list]:
        """Objetivos (imrt.Objetivo), o que fica gravado no plano e a avoidance, a partir do pedido da tela."""
        from tps.planejamento import imrt as I
        from tps.planejamento import perfil_sistema as PS
        objs, guardar = [], []
        perfil = im.get("perfil") or getattr(self.plano, "perfil", "tps") or "tps"
        try:
            linhas = [PS.para_interno(perfil, o) for o in im.get("objetivos") or []]
        except ValueError as ex:
            raise ErroUsuario(str(ex)) from ex
        if linhas and not any(o.get("tipo") == "alvo" for o in linhas):
            # Eclipse/Monaco sem um "alvo" explícito: o alvo é a estrutura da prescrição (ou a de maior Lower)
            pr = self.plano.prescricao
            lower = [o for o in linhas if o.get("tipo") in ("min", "dvh_min") and o.get("dose_gy")]
            nome = pr.estrutura_alvo if any(o["estrutura"] == pr.estrutura_alvo for o in lower) else \
                (max(lower, key=lambda o: o["dose_gy"])["estrutura"] if lower else None)
            if nome:
                dose = pr.dose_total_gy if nome == pr.estrutura_alvo else max(o["dose_gy"] for o in lower
                                                                              if o["estrutura"] == nome)
                linhas.append({"estrutura": nome, "tipo": "alvo", "dose_gy": dose, "peso": 1.0, "auto": True})
        im = {**im, "objetivos": linhas}
        for o in im.get("objetivos") or []:
            e = self.estruturas.get(o.get("estrutura"))
            if e is None or not e.mascara.any():
                raise ErroUsuario(f"Estrutura {o.get('estrutura')} vazia ou inexistente")
            tipo = o.get("tipo", "max")
            if tipo not in I.TIPOS:
                raise ErroUsuario(f"Tipo de objetivo inválido: {tipo}")
            try:
                dose = float(o["dose_gy"])
            except (KeyError, TypeError, ValueError) as ex:
                raise ErroUsuario(f"{e.nome}: informe a dose do objetivo") from ex
            vol = o.get("volume_pct")
            if tipo in ("dvh", "paralelo") and vol in (None, ""):
                raise ErroUsuario(f"{e.nome}: objetivo de {tipo} precisa do volume (%)")
            alvos_def = [x for x in (im.get("objetivos") or []) if x.get("tipo") == "alvo"
                         and x.get("estrutura") in self.estruturas]
            masc = e.mascara
            if tipo != "alvo" and o.get("fora_do_alvo", True):        # a parte do órgão dentro do alvo não briga
                for a in alvos_def:
                    masc = masc & ~self.estruturas[a["estrutura"]].mascara
                if not masc.any():
                    masc = e.mascara
            elif tipo == "alvo":                                       # boost integrado: o alvo de dose maior manda
                for a in alvos_def:
                    if a["estrutura"] != e.nome and float(a["dose_gy"]) > dose:
                        masc = masc & ~self.estruturas[a["estrutura"]].mascara
                if not masc.any():
                    raise ErroUsuario(f"{e.nome} está inteiro dentro de um alvo de dose maior")
            objs.append(I.Objetivo(e.nome, masc, tipo, dose, float(vol) if vol not in (None, "") else None,
                                   float(o.get("peso", 1.0)), bool(o.get("restrito")) and tipo != "alvo"))
            guardar.append({k: o.get(k) for k in ("estrutura", "tipo", "dose_gy", "volume_pct", "peso", "restrito",
                                                  "funcao", "prioridade", "k", "perfil", "auto") if o.get(k) is not None})
        if not any(o.tipo == "alvo" for o in objs):
            raise ErroUsuario("Defina pelo menos um alvo com dose")
        evitar = []
        for a in im.get("avoidance") or []:
            e = self.estruturas.get(a.get("estrutura"))
            if e is None or not e.mascara.any():
                raise ErroUsuario(f"Avoidance: estrutura {a.get('estrutura')} vazia ou inexistente")
            if a.get("modo", "ambos") not in ("entrada", "saida", "ambos"):
                raise ErroUsuario("Avoidance: modo deve ser entrada, saida ou ambos")
            evitar.append((e.nome, e.mascara, a.get("modo", "ambos")))
        return objs, guardar, evitar

    def _reducao_automatica(self, pedido: dict, objs: list) -> tuple:
        """Órgãos da redução automática de dose (todos os que não são alvo, corpo, marcador, bolus ou auxiliar) e o
        núcleo dos alvos (CTV/GTV) onde o máximo de dose deve ficar. pedido["reducao"] = False desliga;
        pedido["prioridades"] = {estrutura: peso} muda o peso de um órgão (0 = fora)."""
        if pedido.get("reducao", True) is False:
            return None, None
        alvos = {o.nome for o in objs if o.tipo == "alvo"}
        prio = {str(k): float(v) for k, v in (pedido.get("prioridades") or {}).items()}
        re_alvo = re.compile(r"^(z?)(PTV|CTV|GTV|ITV|ALVO)", re.IGNORECASE)
        re_fora = re.compile(r"(PTV|CTV|GTV|^z|BODY|EXTERNAL|CORPO|EXTERNO|PELE$|SKIN|MARC|MARK|BOLUS|MESA|COUCH|"
                             r"ANEL|RING|ISO|DOSE)", re.IGNORECASE)
        red = []
        for n, e in self.estruturas.items():
            if n in alvos or e.tipo in ("EXTERNAL", "BOLUS", "MARKER", "SUPPORT") or not e.mascara.any():
                continue
            if n not in prio and (re_alvo.search(n) or re_fora.search(n)):
                continue
            peso = prio.get(n, 1.0)
            if peso > 0:
                red.append((n, e.mascara, peso))
        nuc = None
        m_alvos = np.zeros_like(self._corpo())
        for o in objs:
            if o.tipo == "alvo":
                m_alvos |= o.mascara
        for n, e in self.estruturas.items():
            if re.match(r"^(CTV|GTV|ITV)", n, re.IGNORECASE) and (e.mascara & m_alvos).any():
                nuc = e.mascara.copy() if nuc is None else (nuc | e.mascara)
        return red, nuc

    def _tempo_vmat(self, vm: dict) -> float:
        """Tempo total de entrega pedido para os arcos (s): o da tela ou 4 min para uma volta completa ou mais
        (arcos parciais: proporcional ao ângulo)."""
        from tps.planejamento import vmat as V
        if vm.get("tempo_entrega_s"):
            return float(vm["tempo_entrega_s"])
        arcos = [c for c in self.plano.campos if c.e_arco]
        graus = sum(V.comprimento_arco(c.gantry, c.arco_fim, c.sentido) for c in arcos)
        if vm.get("qualidade") == "alta":               # 2 passadas: 5 min para duas voltas completas
            return 300.0 * min(1.0, max(graus, 120.0) / 720.0)
        if vm.get("qualidade") == "simples":            # modo simples: 200 s para duas voltas completas
            return 200.0 * min(1.0, max(graus, 120.0) / 720.0)
        return 240.0 * min(1.0, max(graus, 60.0) / 360.0)

    def _arcos_alta_qualidade(self, cruzar: bool = False) -> None:
        """Alta qualidade: duas passadas com o mesmo colimador (cada uma varre metade da largura do campo em janela
        deslizante). Com um arco só no plano, cria a volta; com mais de um, iguala o colimador ao do primeiro.
        cruzar=True (modo simples): a volta é criada com o colimador a 90° do primeiro, e nada mais é mudado."""
        import copy
        p = self.plano
        arcos = [c for c in p.campos if c.e_arco]
        if not arcos:
            return
        if len(arcos) == 1:
            c = arcos[0]
            v = copy.deepcopy(c)
            nomes = {x.nome for x in p.campos}
            v.nome = next(n for n in (f"ARCO{i}" for i in range(2, 9)) if n not in nomes)
            v.gantry, v.arco_fim = c.arco_fim, c.gantry
            v.sentido = "CC" if c.sentido == "CW" else "CW"
            v.pontos_controle, v.mu = None, None
            if cruzar:
                v.colimador = (c.colimador + 90.0) % 360.0
            p.campos.append(v)
            self._registrar(f"Alta qualidade: arco de volta {v.nome} criado ({v.gantry:g}→{v.arco_fim:g} {v.sentido})")
        elif not cruzar:
            for c in arcos[1:]:
                if abs(c.colimador - arcos[0].colimador) > 0.05:
                    self._registrar(f"Alta qualidade: colimador de {c.nome} igualado ao de {arcos[0].nome} "
                                    f"({arcos[0].colimador:g}°)")
                    c.colimador = arcos[0].colimador
                    c.pontos_controle = None
                    self.doses_um.pop(c.nome, None)

    def _otimizar_vmat(self, vm: dict, corpo) -> dict:
        """VMAT nos arcos do plano. SRS-VMT-001."""
        from tps.planejamento import vmat as V
        p, m, g = self.plano, self.maquina, self.grade
        if vm.get("perfil"):
            from tps.planejamento import perfil_sistema as PS
            p.perfil = PS._perfil(vm["perfil"])
        objs, guardar, evitar = self._objetivos_otimizacao(vm)
        reduzir, nucleo = self._reducao_automatica(vm, objs)
        if vm.get("qualidade") == "alta":
            self._arcos_alta_qualidade()
            vm = {**vm, "iteracoes": max(int(vm.get("iteracoes", 6) or 6), 10)}
        elif vm.get("qualidade") == "simples":
            # modo simples: aberturas largas geradas uma a uma (sem janela deslizante), em duas passadas com colimadores
            # cruzados; pouca UM, jaws parados, limite forte no tecido normal (ponto quente fora do alvo)
            self._arcos_alta_qualidade(cruzar=True)
            vm = {**vm, "partida": "colunas", "iteracoes": int(vm.get("iteracoes", 6) or 6),
                  "largura_min_mm": float(vm.get("largura_min_mm") or 15.0), "jaw_x_segue": False,
                  "peso_nto": max(float(vm.get("peso_nto", 1.0) or 0.0), 3.0)}

        reot, fator_ant = bool(vm.get("reotimizar")), None
        if reot:
            # ajuste em cima do plano pronto: mesmos pontos de controle; poucas varreduras; o fator da redução parte
            # do que a otimização anterior achou
            arcs = [c for c in p.campos if c.e_arco]
            if not arcs or not all(c.pontos_controle and (c.mu or 0) > 0 for c in arcs):
                raise ErroUsuario("Reotimizar: o plano ainda não tem os arcos otimizados (use Otimizar)")
            c0 = arcs[0]
            vm = {**vm, "espacamento_cp": V.comprimento_arco(c0.gantry, c0.arco_fim, c0.sentido)
                  / max(len(c0.pontos_controle) - 1, 1), "iteracoes": min(int(vm.get("iteracoes", 2) or 2), 3)}
            hist = ((((self.resultado or {}).get("info") or {}).get("vmat") or {}).get("etapas") or {}).get("fator_no_arco")
            try:
                fator_ant = float(hist[-1] if isinstance(hist, (list, tuple)) else hist) if hist else None
            except (TypeError, ValueError):
                fator_ant = None

        def prog(msg):
            self.progresso = msg
        try:
            r = V.otimizar_vmat(p, g, self.doses_um, objs, corpo, m.colim, m.modelo, V.LimitesVMAT.da_maquina(m.raw),
                                reduzir=reduzir, nucleo=nucleo, reotimizar=reot,
                                fator_reducao=fator_ant if reot else None,
                                razao_alvo=1.0 + float(vm.get("heterogeneidade_pct", 10.0)) / 100.0,
                                aperto_queda=float(vm.get("aperto_queda", 1.0) or 1.0),
                                peso_faixa=float(vm.get("peso_faixa", 3.0) or 3.0),
                                setor_graus=float(vm.get("setor_graus", 24)), iteracoes=int(vm.get("iteracoes", 6)),
                                peso_nto=float(vm.get("peso_nto", 1.0)), progresso=prog, evitar=evitar,
                                flash_mm=float(vm.get("flash_mm", 0) or 0),
                                flash_pele_mm=float(vm.get("flash_pele_mm", 5) or 5),
                                espacamento_cp_graus=float(vm["espacamento_cp"]) if vm.get("espacamento_cp") else None,
                                polimento_fino=bool(vm.get("polimento_fino", False)),
                                entrega=str(vm.get("entrega") or "continua"),
                                fator_tempo=float(vm.get("fator_tempo", 2.0) or 2.0),
                                tempo_entrega_s=None if vm.get("fator_tempo") else self._tempo_vmat(vm),
                                partida=str(vm.get("partida") or "auto"),
                                largura_min_mm=float(vm["largura_min_mm"]) if vm.get("largura_min_mm") else None,
                                um_na_grade=bool(vm.get("um_na_grade", False)),
                                cobertura_pct=(float(vm["cobertura_pct"]) if vm.get("cobertura_pct") else None),
                                jaw_x_segue=bool(vm.get("jaw_x_segue", True)))
        except ValueError as ex:
            raise ErroUsuario(str(ex)) from ex
        finally:
            self.progresso = None
        p.tecnica = "VMAT"
        p.objetivos_imrt = guardar
        self.avisos += r.avisos
        self._registrar(f"VMAT: {len(r.arcos)} arco(s), {r.um_total:.0f} UM, entrega estimada "
                        f"{sum(a['tempo_s'] for a in r.arcos.values()):.0f} s, otimização {r.tempo_s:.0f} s")
        return {"arcos": r.arcos, "um_total": r.um_total, "custo": r.custo, "avisos": r.avisos,
                "tempo_s": r.tempo_s, "restricoes": r.restricoes, "etapas": r.etapas,
                "metodo": str(vm.get("qualidade") or "padrao")}

    def campos_vmat(self, n_arcos: int = 1, inicio: float = 181.0, fim: float = 179.0, sentido: str = "CW",
                    alvo: str | None = None, margem_mm: float = 5.0, colimadores: list | None = None) -> dict:
        """Troca os campos do plano por arcos (o 2º arco volta no sentido contrário), conformados ao alvo (+ margem)
        no ângulo inicial; a conformação por setor é refeita na otimização."""
        from tps.planejamento.vmat import validar_arco
        self._exigir_plano()
        p = self.plano
        p._exigir_rascunho()
        alvo = alvo or p.prescricao.estrutura_alvo
        if alvo not in self.estruturas:
            raise ErroUsuario("Escolha o alvo dos arcos")
        if not 1 <= int(n_arcos) <= 4:
            raise ErroUsuario("Use de 1 a 4 arcos")
        erros = validar_arco(float(inicio), float(fim), sentido)
        if erros:
            raise ErroUsuario("; ".join(erros))
        cols = list(colimadores or [])
        for c in list(p.campos):
            p.campos.remove(c)
            self.doses_um.pop(c.nome, None)
        for k in range(int(n_arcos)):
            ida = k % 2 == 0
            ini, fi = (float(inicio), float(fim)) if ida else (float(fim), float(inicio))
            sen = sentido if ida else ("CC" if sentido == "CW" else "CW")
            # sem colimador pedido, todos os arcos usam o do 1º: a janela deslizante divide a largura do campo entre
            # as passadas (colimadores cruzados caem na partida por colunas, de pior homogeneidade)
            col = float(cols[k]) if k < len(cols) else (float(cols[0]) if cols else 0.0)
            nome = f"ARCO{k + 1}"
            self.salvar_campo({"nome": nome, "gantry": ini, "colimador": col, "modo": "conformado", "alvo": alvo,
                               "margem": {q: margem_mm for q in ("x1", "x2", "y1", "y2")}, "ponto_encontro": "fora"})
            c = self._campo(nome)
            c.arco_fim, c.sentido = fi % 360.0, sen
        p.tecnica = "VMAT"
        self.dose_atualizada = False
        self._registrar(f"{n_arcos} arco(s) VMAT {inicio:g}→{fim:g} {sentido} (alvo {alvo} + {margem_mm:g} mm)")
        return self.resumo()

    def campos_dca(self, n_arcos: int = 1, inicio: float = 181.0, fim: float = 179.0, sentido: str = "CW",
                   alvo: str | None = None, margem_mm: float = 5.0, colimadores="auto", passo_cp: float = 5.0,
                   oars: list | None = None, max_bloqueio_pct: float = 25.0, mesas: list | None = None) -> dict:
        """Arco conformacional dinâmico (DCA): troca os campos por arcos com as lâminas conformadas ao alvo em cada
        ponto de controle e UM por grau constante. colimadores "auto" escolhe o ângulo de menor abertura fora do
        alvo; oars [{"estrutura", "margem_mm"}] recua a abertura sobre o órgão (sem buraco). SRS-PLN-110."""
        from tps.planejamento import dca as D
        from tps.planejamento.vmat import validar_arco
        self._exigir_plano()
        p = self.plano
        p._exigir_rascunho()
        alvo = alvo or p.prescricao.estrutura_alvo
        if alvo not in self.estruturas:
            raise ErroUsuario("Escolha o alvo dos arcos")
        if not 1 <= int(n_arcos) <= 6:
            raise ErroUsuario("Use de 1 a 6 arcos")
        if not 1.0 <= float(passo_cp) <= 10.0:
            raise ErroUsuario("Espaçamento dos pontos de controle entre 1° e 10°")
        erros = validar_arco(float(inicio), float(fim), sentido)
        if erros:
            raise ErroUsuario("; ".join(erros))
        g = self.grade
        eixos = (g.x, g.y, g.z)
        masc = self.estruturas[alvo].mascara
        orgaos = []
        for o in oars or []:
            e = self.estruturas.get(o.get("estrutura"))
            if e is None:
                raise ErroUsuario(f"Estrutura {o.get('estrutura')} não existe")
            orgaos.append((e.mascara & ~masc, float(o.get("margem_mm", 3.0))))
        cols = colimadores if isinstance(colimadores, list) else []
        mesas = list(mesas or [])
        for c in list(p.campos):
            p.campos.remove(c)
            self.doses_um.pop(c.nome, None)
        nomes = []
        for k in range(int(n_arcos)):
            ida = k % 2 == 0
            ini, fi = (float(inicio), float(fim)) if ida else (float(fim), float(inicio))
            sen = sentido if ida else ("CC" if sentido == "CW" else "CW")
            nome = f"DCA{k + 1}"
            self.salvar_campo({"nome": nome, "gantry": ini, "colimador": 0.0,
                               "mesa": float(mesas[k]) if k < len(mesas) else 0.0, "modo": "conformado",
                               "alvo": alvo, "margem": {q: margem_mm for q in ("x1", "x2", "y1", "y2")},
                               "ponto_encontro": "fora"})
            c = self._campo(nome)
            c.arco_fim, c.sentido = fi % 360.0, sen
            nomes.append(nome)
        resumo, usados = {}, []
        for k, nome in enumerate(nomes):
            c = self._campo(nome)
            try:
                if k < len(cols) and cols[k] not in (None, "", "auto"):
                    c.colimador = float(cols[k]) % 360.0
                else:
                    best, custo = D.melhor_colimador(c, masc, eixos, self.maquina.colim, float(margem_mm),
                                                     posicao=p.posicao_paciente)
                    # arcos seguintes: outro colimador quase tão bom (espalha as "orelhas" das lâminas)
                    livres = {a: v for a, v in custo.items() if a not in usados}
                    if usados and livres and min(livres.values()) <= 1.25 * custo[best] + 1.0:
                        best = min(livres, key=livres.get)
                    c.colimador = best
                usados.append(c.colimador)
                inf = D.gerar_arco(c, masc, eixos, self.maquina.colim, float(margem_mm), float(passo_cp),
                                   p.posicao_paciente, oars=orgaos, max_bloqueio_pct=float(max_bloqueio_pct))
            except ValueError as e:
                raise ErroUsuario(f"{nome}: {e}") from e
            resumo[nome] = {"colimador": c.colimador, "pontos": inf.n_pontos,
                            "desloc_mm_grau": round(inf.deslocamento_max_mm_grau, 2),
                            "area_fora_cm2": round(inf.area_fora_cm2, 1), "bloqueio_pct": round(inf.bloqueio_pct, 1)}
        p.tecnica = "DCA"
        self.dose_atualizada = False
        self._dca_info = resumo
        self._registrar(f"{n_arcos} arco(s) conformacional(is) {inicio:g}→{fim:g} {sentido} (alvo {alvo} + "
                        f"{margem_mm:g} mm; colimador {', '.join(f'{v['colimador']:g}°' for v in resumo.values())}"
                        + (f"; bloqueio de {', '.join(o.get('estrutura') for o in oars)}" if oars else "") + ")")
        r = self.resumo()
        r["dca"] = resumo
        return r

    def cq_por_calculo(self) -> dict:
        """Elegibilidade do plano para CQ só por cálculo independente (critérios da clínica). SRS-PLN-111."""
        from tps.planejamento import complexidade
        self._exigir_plano()
        self._exigir(self.dose_atualizada, "Calcule a dose primeiro")
        p = self.plano
        alvo = self.estruturas.get(p.prescricao.estrutura_alvo)
        g = self.grade
        return complexidade.avaliar(p, self.maquina.colim, (self.resultado or {}).get("conferencia_um"),
                                    alvo.mascara if alvo is not None else None, (g.x, g.y, g.z) if g is not None else None,
                                    p.posicao_paciente)

    def _otimizar_imrt(self, im: dict, corpo) -> dict:
        """IMRT step-and-shoot nos campos do plano (já conformados aos alvos). SRS-IMR-001."""
        from tps.planejamento import imrt as I
        p, m, g = self.plano, self.maquina, self.grade
        if any(c.e_arco for c in p.campos):
            raise ErroUsuario("O plano tem arcos: use VMAT ou troque por campos estáticos")
        from tps.planejamento import perfil_sistema as PS
        if im.get("perfil"):
            p.perfil = PS._perfil(im["perfil"])
        im = PS.opcoes_otimizacao(p.perfil, im)
        objs, guardar, evitar = self._objetivos_otimizacao(im)
        for c in p.campos:
            if c.campo_pai is None and "_abertura_conformada" not in c.__dict__:
                c.__dict__["_abertura_conformada"] = (list(c.mlc_a), list(c.mlc_b), c.jaw_x, c.jaw_y)

        def prog(msg):
            self.progresso = msg
        try:
            r = I.otimizar_imrt(p, g, self.doses_um, objs, corpo, m.colim, m.modelo,
                                niveis=int(im.get("niveis", 7)), iteracoes=int(im.get("iteracoes", 2)),
                                um_min_segmento=float(im.get("um_min") or (m.raw.get("imrt") or {}).get("um_min_segmento", 3.0)),
                                area_min_cm2=float(im.get("area_min_cm2") or (m.raw.get("imrt") or {}).get("area_min_cm2", 4.0)),
                                peso_nto=float(im.get("peso_nto", 1.0)), progresso=prog, evitar=evitar,
                                suavidade=float(im.get("suavidade", 0.05)),
                                flash_mm=float(im.get("flash_mm", 0) or 0),
                                flash_pele_mm=float(im.get("flash_pele_mm", 5) or 5),
                                forma_segmentos=bool(im.get("forma_segmentos", True)))
        except ValueError as ex:
            raise ErroUsuario(str(ex)) from ex
        finally:
            self.progresso = None
        p.tecnica = "IMRT"
        p.objetivos_imrt = guardar
        p.__dict__["_imrt_opcoes"] = {k: im.get(k) for k in ("avoidance", "flash_mm", "flash_pele_mm")}
        self.avisos += r.avisos
        self._registrar(f"IMRT: {sum(r.n_segmentos.values())} segmentos em {len(r.n_segmentos)} campos, "
                        f"{r.um_total:.0f} UM, {r.tempo_s:.0f} s")
        return {"segmentos": r.n_segmentos, "um_total": r.um_total, "custo": r.custo, "avisos": r.avisos,
                "tempo_s": r.tempo_s, "restricoes": r.restricoes}

    def _fracao_borda(self, ponto, folga_mm: float = 4.0) -> float:
        """Fração das UM do plano em que o ponto fica a menos de folga_mm de uma ponta de lâmina ou dentro de um par
        fechado (abertura ≤ gap mínimo + 1 mm)."""
        from tps.engine.geometry import beam_frame
        colim = self.maquina.colim
        lim = np.asarray(colim.limites_laminas)
        g_min = colim.gap_minimo_mm
        tot, ruim = 0.0, 0.0
        for c in self.plano.campos:
            if c.pontos_controle:
                formas = [(s["gantry"], s["peso"], s) for s in calculo.intervalos_arco(c)]
            elif c.segmentos:
                formas = [(c.gantry, s["peso"], s) for s in c.segmentos]
            else:
                formas = [(c.gantry, 1.0, {"mlc_a": c.mlc_a, "mlc_b": c.mlc_b, "jaw_y": c.jaw_y})]
            for gan, w, s in formas:
                fr = beam_frame(gan, c.colimador, c.mesa, c.isocentro_mm, 1000.0, self.plano.posicao_paciente)
                r = np.asarray(ponto, float) - fr.source
                u, v = 1000.0 * (r @ fr.u) / (r @ fr.w), 1000.0 * (r @ fr.v) / (r @ fr.w)
                i = int(np.searchsorted(lim, v, side="right") - 1)
                peso = float(c.mu or 0) * w
                tot += peso
                if not (0 <= i < colim.n_pares) or not (s["jaw_y"][0] <= v <= s["jaw_y"][1]):
                    continue
                a, b = float(s["mlc_a"][i]), float(s["mlc_b"][i])
                if b - a <= g_min + 1.0 and a - folga_mm <= u <= b + folga_mm:
                    ruim += peso
                elif a < u < b and min(u - a, b - u) < folga_mm:
                    ruim += peso
        return ruim / tot if tot > 0 else 0.0

    def _conferencia_composta(self, alvo, tolerancia_pct: float = 5.0) -> dict:
        """IMRT/VMAT: conferência independente do plano inteiro num ponto de baixo gradiente dentro do alvo, longe de
        pontas de lâmina e de pares fechados (Σ UM · dose/UM por tabela, Clarkson por segmento ou intervalo do arco),
        tolerância de 5% (TG-114/TG-218 para IMRT)."""
        from scipy.ndimage import binary_erosion, gaussian_gradient_magnitude

        from tps.planejamento.um_tabela import dose_por_um_tabela_campo
        g, p, m = self.grade, self.plano, self.maquina
        nucleo = binary_erosion(alvo, iterations=2)
        if not nucleo.any():
            nucleo = alvo
        grad = gaussian_gradient_magnitude(self.dose_fx, 1.0)
        med = float(np.median(self.dose_fx[nucleo]))
        custo = np.where(nucleo, grad / max(med, 1e-9) + np.abs(self.dose_fx - med) / max(med, 1e-9), np.inf)
        # entre os 40 melhores pontos, o que menos fica perto de ponta de lâmina ou de par fechado (fendas de gap
        # mínimo e penumbra de lâmina: onde a tabela e o motor divergem por construção)
        cand = np.argsort(custo, axis=None)[:40]
        cand = cand[np.isfinite(custo.ravel()[cand])]
        melhor, ponto = None, None
        for q in cand:
            k, j, i = np.unravel_index(int(q), custo.shape)
            pt = (float(g.x[i]), float(g.y[j]), float(g.z[k]))
            bordas = self._fracao_borda(pt)
            nota = bordas * 5.0 + float(custo.ravel()[q])
            if melhor is None or nota < melhor:
                melhor, ponto = nota, pt
        if ponto is None:
            k, j, i = np.unravel_index(int(np.argmin(custo)), custo.shape)
            ponto = (float(g.x[i]), float(g.y[j]), float(g.z[k]))
        mot, tab = 0.0, 0.0
        for c in p.campos:
            mot += float(c.mu or 0) * calculo.valor_em_ponto(self.doses_um[c.nome], g, ponto) * 100.0
            t = dose_por_um_tabela_campo(c, m.colim, m.tabelas, ponto, g.eta, (g.x, g.y, g.z),
                                         posicao=p.posicao_paciente)
            tab += float(c.mu or 0) * t["cgy_por_um"]
        dif = 100 * (mot / tab - 1) if tab > 0 else float("nan")
        return {"campo": "PLANO (soma)", "motor_cgy_um": mot, "tabela_cgy_um": tab, "dif_pct": float(dif),
                "ok": bool(abs(dif) <= tolerancia_pct), "composta": True, "ponto_mm": [round(v, 1) for v in ponto],
                "fracao_borda_pct": round(100 * self._fracao_borda(ponto), 1),
                "tolerancia_pct": tolerancia_pct, "eq_abertura_cm": 0.0, "prof_rad_mm": 0.0, "tmr": 0.0}

    def campos_imrt(self, n: int, inicio: float = 0.0, alvo: str | None = None, margem_mm: float = 5.0,
                    colimador: float = 0.0) -> dict:
        """Troca os campos do plano por n campos equiespaçados conformados ao alvo (+ margem), prontos para IMRT."""
        from tps.planejamento.imrt import campos_equiespacados
        self._exigir_plano()
        p = self.plano
        p._exigir_rascunho()
        alvo = alvo or p.prescricao.estrutura_alvo
        if alvo not in self.estruturas:
            raise ErroUsuario("Escolha o alvo dos campos")
        if not 3 <= int(n) <= 15:
            raise ErroUsuario("Use de 3 a 15 campos")
        for c in list(p.campos):
            p.campos.remove(c)
            self.doses_um.pop(c.nome, None)
        p.tecnica = "3D"
        for g in campos_equiespacados(int(n), float(inicio)):
            self.salvar_campo({"nome": f"G{int(round(g)) % 360:03d}", "gantry": g, "colimador": colimador,
                               "modo": "conformado", "alvo": alvo,
                               "margem": {k: margem_mm for k in ("x1", "x2", "y1", "y2")}, "ponto_encontro": "fora"})
        self._registrar(f"{n} campos equiespaçados para IMRT (início {inicio:g}°, alvo {alvo} + {margem_mm:g} mm)")
        return self.resumo()

    def assistente_objetivos(self, texto: str = "", sitio: str | None = None, aplicar: bool = False,
                             motor: str = "regras", proposta: dict | None = None) -> dict:
        """Objetivos dos planos modulados. motor 'regras': protocolo do sítio + leitura do caso por regras; 'claude' ou
        'auto': o Claude raciocina sobre o resumo anônimo do caso (auto cai nas regras se o Claude falhar).
        aplicar + proposta: cria as estruturas combinadas pedidas e devolve os objetivos já revisados na tela."""
        from tps.planejamento import assistente as A
        self._exigir_plano()
        if self.grade is None:
            raise ErroUsuario("Carregue um CT primeiro")
        if aplicar and proposta is not None:
            for c in proposta.get("criar") or []:
                if c.get("nome") and c["nome"] not in self.estruturas:
                    self.criar_estrutura(c["nome"], c.get("operacao", "uniao"), c.get("a"), c.get("b"))
            objs = [o for o in proposta.get("objetivos") or [] if o.get("estrutura") in self.estruturas]
            self._registrar(f"Objetivos do assistente aplicados ({proposta.get('motor') or 'regras'}; "
                            f"{len(objs)} objetivos)")
            return {"objetivos": objs, "criar": proposta.get("criar") or [], "estruturas": list(self.estruturas)}
        ia = False
        if self.tipo == "ct":
            try:
                from tps.ia.segmentacao import executavel
                ia = executavel() is not None
            except Exception:  # noqa: BLE001
                ia = False
        pr = self.plano.prescricao
        est = {n: e.mascara for n, e in self.estruturas.items() if e.mascara is not None and e.mascara.any()}
        r = A.analisar(est, self.grade, self._corpo(), self.grade.voxel_cc, texto or "", sitio or None,
                       pr.dose_total_gy, pr.fracoes, pr.estrutura_alvo, ia_disponivel=ia)
        r["motor"] = "regras"
        if motor in ("claude", "auto"):
            from tps.planejamento import assistente_claude as C
            if not C.estado()["ativo"]:
                if motor == "claude":
                    raise ErroUsuario("Assistente de IA não configurado (Ferramentas › Assistente de IA)")
            else:
                dose = (self.dose_fx * pr.fracoes) if (self.dose_atualizada and self.dose_fx is not None) else None
                ctx = C.Contexto(est, self.grade, self._corpo(), self.grade.voxel_cc,
                                 {"dose_total_gy": pr.dose_total_gy, "fracoes": pr.fracoes,
                                  "dose_fracao_gy": round(pr.dose_total_gy / pr.fracoes, 3) if pr.fracoes else None,
                                  "alvo_da_prescricao": pr.estrutura_alvo, "tecnica": self.plano.tecnica},
                                 dose, r)

                def prog(msg):
                    self.progresso = msg
                try:
                    c = C.propor(ctx, C.anonimizar(texto or "", self.paciente), prog)
                except Exception as e:  # noqa: BLE001
                    if motor == "claude":
                        raise ErroUsuario(f"IA indisponível: {C.mensagem_erro(e)}") from e
                    r["avisos"].insert(0, f"IA indisponível ({C.mensagem_erro(e)}): proposta feita pelas regras")
                else:
                    par = dict(r.get("parametros") or {})
                    arc = c.get("arcos") or None
                    if arc and arc.get("inicio") is not None and arc.get("fim") is not None:
                        par.update({"arcos": int(arc.get("n") or par.get("arcos") or 2), "inicio": float(arc["inicio"]),
                                    "fim": float(arc["fim"]), "sentido": arc.get("sentido") or "CW"})
                    else:
                        par.pop("inicio", None)
                        par.pop("fim", None)
                    sit = c.get("sitio") if c.get("sitio") in A.carregar() else r.get("sitio")
                    r.update({"objetivos": c["objetivos"], "explicacao": c["explicacao"], "avisos": c["avisos"],
                              "parametros": par, "motor": "claude", "modelo": c["modelo"], "tempo_s": c["tempo_s"],
                              "uso_tokens": c["uso_tokens"], "sitio": sit,
                              "sitio_nome": (A.carregar().get(sit) or {}).get("nome") if sit else "Proposta da IA",
                              "fonte": "IA, a partir do resumo anônimo do caso e do protocolo do sítio"})
                    self._registrar(f"Assistente de IA ({c['modelo']}): {len(c['objetivos'])} objetivos "
                                    f"em {c['tempo_s']} s")
                finally:
                    self.progresso = None
        if aplicar:
            for c in r["criar"]:
                if c["nome"] not in self.estruturas:
                    self.criar_estrutura(c["nome"], c["operacao"], c["a"], c["b"])
            self._registrar(f"Objetivos do assistente aplicados (protocolo {r.get('sitio') or '—'}; "
                            f"{len(r['objetivos'])} objetivos)")
        r["estruturas"] = list(self.estruturas)
        return r

    def objetivos_imrt_sugeridos(self, refazer: bool = False, sitio: str | None = None) -> list[dict]:
        from tps.planejamento.imrt import objetivos_sugeridos
        self._exigir_plano()
        if sitio:
            return self.assistente_objetivos("", sitio, aplicar=True)["objetivos"]
        if self.plano.objetivos_imrt and not refazer:
            return list(self.plano.objetivos_imrt)
        pr = self.plano.prescricao
        return objetivos_sugeridos([n for n, e in self.estruturas.items() if e.mascara.any()], pr.estrutura_alvo,
                                   pr.dose_total_gy, self.plano.restricoes)

    def _posicao_max(self, total, corpo) -> list[float]:
        g = self.grade
        d = np.where(corpo, total, -np.inf) if corpo.any() else total
        k, j, i = np.unravel_index(int(np.argmax(d)), d.shape)
        return [round(float(g.x[i]), 1), round(float(g.y[j]), 1), round(float(g.z[k]), 1)]

    def _avaliar_restricoes(self, total) -> dict:
        """Restrições QUANTEC/ICRU (ou as da clínica) com nomes TG-263. Nunca impede o cálculo."""
        from tps.planejamento import restricoes
        pr = self.plano.prescricao
        try:
            doses = {n: total[e.mascara] for n, e in self.estruturas.items() if e.mascara.any()}
            prot, cid = None, getattr(self.plano, "protocolo_restricoes", None)
            if cid:
                try:
                    prot = restricoes.carregar_conjunto(cid)
                except ValueError:
                    prot = None                            # conjunto apagado: volta ao protocolo da clínica
            r = restricoes.avaliar(doses, self.grade.voxel_cc, pr.dose_total_gy, pr.fracoes, pr.estrutura_alvo,
                                   protocolo=prot, extras=self.plano.restricoes,
                                   lados=self._lados_do_alvo(prot) if prot else None).json()
            r["conjunto"] = cid if prot else None
            if cid and not prot:
                r["avisos"].append(f"Conjunto de restrições {cid} não existe mais; usado o protocolo da clínica")
            return r
        except Exception as e:  # noqa: BLE001
            return {"erro": f"avaliação das restrições falhou: {e}", "resultados": [], "avisos": []}

    def _lados_do_alvo(self, prot: dict) -> dict:
        """{"Lung_Ipsi": "Lung_L" | "Lung_R", …}: de que lado do alvo fica cada órgão par pedido pelo conjunto (o mais
        perto do centro do alvo é o ipsilateral)."""
        from tps.planejamento import restricoes
        alvo = self.estruturas.get(self.plano.prescricao.estrutura_alvo)
        if alvo is None or not alvo.mascara.any():
            return {}
        g = self.grade
        cen = lambda m: np.array([g.x[np.nonzero(m)[2]].mean(), g.y[np.nonzero(m)[1]].mean(), g.z[np.nonzero(m)[0]].mean()])  # noqa: E731
        ca = cen(alvo.mascara)
        out = {}
        for chave in prot.get("orgaos", {}):
            if not chave.endswith(("_Ipsi", "_Contra")):
                continue
            base = chave.rsplit("_", 1)[0]
            dist = {}
            for n, e in self.estruturas.items():
                tg = restricoes.nome_tg263(n)
                if tg in (f"{base}_L", f"{base}_R") and e.mascara.any():
                    dist[tg] = min(dist.get(tg, 1e9), float(np.linalg.norm(cen(e.mascara) - ca)))
            if len(dist) == 2:
                perto = min(dist, key=dist.get)
                longe = max(dist, key=dist.get)
                out[chave] = perto if chave.endswith("_Ipsi") else longe
            elif len(dist) == 1 and chave.endswith("_Ipsi"):
                out[chave] = next(iter(dist))              # só um lado contornado: é o do tratamento
            elif not dist and chave.endswith("_Contra"):
                # contralateral contornada sem lado no nome ("MAMA CONTRA", "Pulmão contralateral")
                raiz = {"Breast": r"mama|breast", "Lung": r"pulm|lung"}.get(base)
                for n, e in self.estruturas.items():
                    if raiz and e.mascara.any() and re.search(raiz, n, re.IGNORECASE) and re.search(r"contra", n, re.IGNORECASE):
                        out[chave] = n
                        break
        return out

    def conjuntos_de_restricoes(self, sitio: str = "") -> dict:
        """Conjuntos de restrições para oferecer ao plano, com o que combina com o fracionamento e o sítio."""
        from tps.planejamento import restricoes
        self._exigir_plano()
        pr = self.plano.prescricao
        texto = " ".join([self.plano.rotulo or "", pr.estrutura_alvo or "", sitio or ""])
        return {"atual": getattr(self.plano, "protocolo_restricoes", None),
                "dose_total": pr.dose_total_gy, "fracoes": pr.fracoes,
                "padrao": restricoes.carregar().get("nome", ""),
                "conjuntos": restricoes.sugerir(pr.dose_total_gy, pr.fracoes, sitio, texto)}

    def definir_conjunto_de_restricoes(self, cid: str | None) -> dict:
        """Associa ao plano um conjunto de restrições (ou None: volta ao protocolo da clínica). Não muda o
        tratamento: é o critério com que o plano é avaliado, e pode ser trocado com o plano aprovado."""
        from tps.planejamento import restricoes
        self._exigir_plano()
        if cid:
            try:
                nome = restricoes.carregar_conjunto(str(cid)).get("nome", cid)
            except ValueError as e:
                raise ErroUsuario(str(e)) from e
        self.plano.protocolo_restricoes = str(cid) if cid else None
        self._registrar("Restrições do plano: " + (f"conjunto “{nome}”" if cid else "protocolo da clínica"))
        self._reavaliar_restricoes()
        return self.resumo()

    def adicionar_restricao(self, r: dict, na_clinica: bool = False) -> dict:
        """Restrição própria (fica no plano; com na_clinica também entra no protocolo da clínica)."""
        from tps.planejamento import restricoes
        self._exigir_plano()
        try:
            item = restricoes.validar_restricao(r, self.estruturas)
            if na_clinica:
                arq = restricoes.salvar_na_clinica(item)
                self._registrar(f"Restrição {item['estrutura']} {item['metrica']} {item['op']} {item['valor']} "
                                f"gravada no protocolo da clínica ({arq.name})")
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        if not na_clinica:
            self.plano.restricoes.append(item)
        self._reavaliar_restricoes()
        return self.resumo()

    def remover_restricao(self, indice: int) -> dict:
        self._exigir_plano()
        if not 0 <= indice < len(self.plano.restricoes):
            raise ErroUsuario("Restrição inexistente")
        self.plano.restricoes.pop(indice)
        self._reavaliar_restricoes()
        return self.resumo()

    def _reavaliar_restricoes(self):
        if self.dose_atualizada and self.dose_fx is not None and self.resultado:
            self.resultado["restricoes"] = self._avaliar_restricoes(self.dose_fx * self.plano.prescricao.fracoes)

    def consultar_dose(self, itens: list[dict]) -> dict:
        """Consulta de dose–volume no plano atual, estrutura por estrutura, com os voxels (não com a curva do DVH).

        Cada item: {"estrutura", "tipo": "V", "valor": dose, "unidade": "gy" | "pct"}  → volume que recebe pelo menos
        essa dose (% do volume e cm³); "pct" = % da prescrição.
        ou {"estrutura", "tipo": "D", "valor": volume, "unidade": "cc" | "pct"} → dose mínima no volume mais quente
        desse tamanho (Gy e % da prescrição): D2cc, D95 %…
        """
        from tps.planejamento import restricoes
        self._exigir(self.dose_atualizada, "Dose não calculada")
        rx = float(self.plano.prescricao.dose_total_gy)
        total = self.dose_fx * self.plano.prescricao.fracoes
        vox = float(self.grade.voxel_cc)
        cache, out = {}, []
        for it in itens or []:
            nome = str(it.get("estrutura", ""))
            r = {"estrutura": nome, "tipo": it.get("tipo"), "valor": it.get("valor"), "unidade": it.get("unidade")}
            e = self.estruturas.get(nome)
            try:
                v = float(it.get("valor"))
                if e is None or not e.mascara.any():
                    raise ValueError("estrutura sem volume na grade de dose")
                if v < 0:
                    raise ValueError("valor negativo")
                if nome not in cache:
                    cache[nome] = total[e.mascara]
                d = cache[nome]
                vol = d.size * vox
                r["volume_total_cc"] = round(vol, 2)
                if it.get("tipo") == "V":
                    gy = v * rx / 100.0 if it.get("unidade") == "pct" else v
                    n = int((d >= gy).sum())
                    r.update(dose_gy=round(gy, 3), volume_pct=round(100.0 * n / d.size, 2), volume_cc=round(n * vox, 2))
                elif it.get("tipo") == "D":
                    if it.get("unidade") == "pct":
                        if v > 100:
                            raise ValueError("volume acima de 100 %")
                        gy = restricoes.metrica(d, vox, f"D{v:g}%", rx)
                        cc = vol * v / 100.0
                    else:
                        if v > vol:
                            raise ValueError(f"a estrutura tem só {vol:.2f} cm³")
                        gy = restricoes.metrica(d, vox, f"D{v:g}cc", rx)
                        cc = v
                    r.update(dose_gy=round(float(gy), 2), dose_pct=round(100.0 * float(gy) / rx, 1) if rx > 0 else None,
                             volume_cc=round(cc, 2), volume_pct=round(100.0 * cc / vol, 2))
                else:
                    raise ValueError("tipo desconhecido")
            except (TypeError, ValueError) as ex:
                r["erro"] = str(ex)
            out.append(r)
        return {"prescricao_gy": rx, "voxel_cc": round(vox, 4), "itens": out}

    def restricoes_json(self) -> dict:
        self._exigir(self.dose_atualizada, "Dose não calculada")
        return self.resultado.get("restricoes") or {"resultados": [], "avisos": []}

    def _recalcular_aprovado(self) -> dict:
        """Plano aprovado (ex.: reaberto): recalcula a dose com as UM gravadas, sem mudar nada no plano, e confere que
        a normalização ainda bate com a prescrição (0,5%)."""
        p, m, g = self.plano, self.maquina, self.grade
        if calculo.hash_modelo(m.modelo) != p.modelo_feixe.get("hash"):
            raise ErroUsuario("O modelo de feixe mudou desde a aprovação: desaprove e recalcule o plano")
        cd = dict(p.calculo_dose or {})
        info = {"recalculo_aprovado": True}
        if cd.get("algoritmo") == "MC":
            self._restaurar_ccc()
            faltam = [c for c in p.campos if c.nome not in self.doses_um]
            if faltam:
                self.doses_um.update(calculo.dose_por_um(g, faltam, m.colim, m.modelo))
            self._aplicar_algoritmo(self._algoritmo(), info)
        else:
            faltam = [c for c in p.campos if c.nome not in self.doses_um]
            if faltam:
                self.doses_um.update(calculo.dose_por_um(g, faltam, m.colim, m.modelo))
        self.dose_fx = sum(c.mu * self.doses_um[c.nome] for c in p.campos)
        pr = p.prescricao
        alvo = self.estruturas[pr.estrutura_alvo].mascara if pr.estrutura_alvo in self.estruturas else None
        val = calculo.metrica_normalizacao(self.dose_fx, p, g, alvo)
        esperado = pr.dose_fracao_gy * 100.0 / pr.isodose_pct
        # MC: a dose recalculada tem a mesma incerteza estatística do cálculo aprovado
        tol = 0.005 if cd.get("algoritmo") != "MC" else max(0.005, 2 * float(cd.get("incerteza_obtida_pct", 1.0)) / 100)
        if abs(val / esperado - 1) > tol:
            raise ErroUsuario(f"A dose recalculada não reproduz a prescrição ({val:.4f} × {esperado:.4f} Gy/fx)")
        total = self.dose_fx * pr.fracoes
        hist = {n: dvh(total, e.mascara, g.voxel_cc) for n, e in self.estruturas.items() if e.mascara.any()}
        conf = conferir_plano(p, m.colim, m.tabelas, self.doses_um, g,
                              ponto_mm=pr.ponto_mm if pr.metodo == "ponto" else None) if m.tabelas else []
        for k in conf:
            c = self._campo(k["campo"])
            k["compensado"] = bool((c.segmentos and c.segmentos != c.segmentos_blindagem) or c.pontos_controle)
        if p.tecnica in ("IMRT", "VMAT") and m.tabelas and alvo is not None:
            conf.append(self._conferencia_composta(alvo))
        corpo = self._corpo()
        self.resultado = {"dvh": hist, "conferencia_um": conf, "info": info,
                          "restricoes": self._avaliar_restricoes(total),
                          "hi": indice_homogeneidade(total, alvo) if alvo is not None and alvo.any() else None,
                          "dmax_gy": float(total[corpo].max()), "dmax_xyz": self._posicao_max(total, corpo),
                          "quando": dt.datetime.now().isoformat(timespec="seconds")}
        self.dose_atualizada = True
        self._registrar("Dose do plano aprovado recalculada e conferida")
        return self.resumo()

    # ================================================================== aprovação e exportação
    def aprovar(self, usuario: str, papel: str, justificativa: str = "", pode_justificar: bool = False):
        """Conferência de UM fora da tolerância (TG-114): só aprova com a justificativa da investigação, escrita por
        quem pode assinar como físico; a justificativa fica no plano, no histórico e na auditoria."""
        self._exigir_plano()
        self._exigir(self.dose_atualizada, "Calcule a dose antes de aprovar")
        self._exigir(bool(usuario.strip()), "Informe o usuário")
        avisos_um = [k for k in self.resultado.get("conferencia_um", []) if not k["ok"] and not k.get("compensado")]
        justificativa = (justificativa or "").strip()
        from tps.app.checklist import checklist
        lista_chk = checklist(self)
        erros_chk = [i for i in lista_chk if i["estado"] == "erro" and i["id"] != "conferencia_um"]
        if avisos_um:
            lista = ", ".join(f"{k['campo']} ({k['dif_pct']:+.1f}%)" for k in avisos_um)
            if not justificativa:
                raise ErroUsuario(f"Conferência independente de UM fora da tolerância em {lista}. Investigue e, se "
                                  "a diferença estiver explicada, aprove escrevendo a justificativa.")
        if erros_chk and not justificativa:
            raise ErroUsuario("Checklist com pendências: " + "; ".join(f"{i['titulo']}: {i['detalhe']}" for i in erros_chk)
                              + ". Corrija ou aprove escrevendo a justificativa.")
        if avisos_um or erros_chk:
            if not pode_justificar:
                raise ErroUsuario("Só o físico pode aprovar com pendências (conferência de UM ou checklist)")
            if len(justificativa) < 15:
                raise ErroUsuario("Escreva a justificativa por extenso (o que foi investigado e por que é aceitável)")
        try:
            self.plano.aprovar(usuario.strip(), papel)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        if avisos_um:
            self.plano.aprovacao["conferencia_um_justificativa"] = {
                "campos": [{"campo": k["campo"], "dif_pct": round(k["dif_pct"], 2)} for k in avisos_um],
                "justificativa": justificativa, "usuario": usuario.strip()}
        self.plano.aprovacao["checklist"] = [{k: i[k] for k in ("id", "estado", "detalhe")} for i in lista_chk]
        if erros_chk:
            self.plano.aprovacao["checklist_justificativa"] = {"itens": [i["titulo"] for i in erros_chk],
                                                               "justificativa": justificativa,
                                                               "usuario": usuario.strip()}
        self._registrar(f"Aprovado por {usuario} ({papel})" +
                        (f" com pendências ({', '.join(['UM'] * bool(avisos_um) + [i['titulo'] for i in erros_chk])})"
                         f" — justificativa: {justificativa}" if (avisos_um or erros_chk) else ""))

    def desaprovar(self, usuario: str, motivo: str):
        self._exigir_plano()
        try:
            self.plano.desaprovar(usuario, motivo)
        except ValueError as e:
            raise ErroUsuario(str(e)) from e
        self._registrar(f"Desaprovado por {usuario}: {motivo}")

    def _extras_exportacao(self, modo_segmentos: str) -> dict:
        """Atributos que o Monaco grava para o Mosaiq: distâncias dos colimadores, tabela de tolerância,
        departamento, ponto de referência de dose e dose de cada feixe nesse ponto (Gy/fração)."""
        from tps.exportacao.rtplan import _feixes_para_exportar
        cfg = dict(self.maquina.raw.get("dicom_exportacao") or {})
        p = self.plano
        pr = p.prescricao
        ponto = None
        if pr.metodo == "ponto" and pr.ponto_mm:
            ponto = {"nome": "PRESCRICAO", "xyz": list(pr.ponto_mm)}
        elif p.campos:
            iso = list(p.campos[0].isocentro_mm)
            d = self.dose_em(iso)
            if d.get("pct") is not None and d["pct"] >= 80:
                ponto = {"nome": "ISOCENTRO", "xyz": iso}
            elif p.pontos:
                ponto = {"nome": p.pontos[0]["nome"], "xyz": list(p.pontos[0]["xyz"])}
        dose_feixe = {}
        if ponto and self.tipo == "ct":
            from scipy.ndimage import map_coordinates
            g = self.grade
            idx = [[(ponto["xyz"][2] - g.z[0]) / (g.z[1] - g.z[0])], [(ponto["xyz"][1] - g.y[0]) / (g.y[1] - g.y[0])],
                   [(ponto["xyz"][0] - g.x[0]) / (g.x[1] - g.x[0])]]
            for nome, c, mu, formas, membros in _feixes_para_exportar(p, modo_segmentos):
                if all(m_.nome in self.doses_um for m_, _ in membros):
                    dose_feixe[nome] = sum(float(map_coordinates(self.doses_um[m_.nome], idx, order=1)[0]) * u_
                                           for m_, u_ in membros)
        return {"distancia_fonte_mm": cfg.get("distancia_fonte_mm"), "tolerancia": cfg.get("tolerancia"),
                "departamento": cfg.get("departamento"), "ponto_ref": ponto, "dose_feixe": dose_feixe}

    def gerar_qa(self, destino: str | Path, fantoma: str = "cubo30", modo: str = "real",
                 profundidade_iso_mm: float | None = None) -> dict:
        """Plano de verificação (QA de paciente): os campos de uma fração no fantoma, com RTPLAN, RTDOSE e o plano
        coronal no isocentro. SRS-QA-001."""
        from pydicom.uid import generate_uid

        from tps.exportacao.rtdose import exportar_rtdose
        from tps.planejamento.qa_paciente import gravar_csv_plano, plano_verificacao
        self._exigir_plano()
        self._exigir(self.dose_atualizada and self.dose_fx is not None, "Calcule a dose antes do QA")
        m = self.maquina
        self.progresso = "Calculando o plano no fantoma…"
        try:
            cd = self.plano.calculo_dose or {}
            alg = "MC" if cd.get("algoritmo") == "MC" else "CCC"

            def prog(msg):
                self.progresso = f"QA (Monte Carlo): {msg}"
            try:
                r = plano_verificacao(self.plano, m.colim, m.modelo, fantoma, modo, profundidade_iso_mm,
                                      algoritmo=alg, incerteza_pct=float(cd.get("incerteza_pct", 1.0)), progresso=prog)
            finally:
                self.progresso = None
        except (ValueError, KeyError) as e:
            raise ErroUsuario(str(e)) from e
        finally:
            self.progresso = None
        ref = dict(self.plano.referencia_ct or {})
        r.plano.referencia_ct = {k: ref.get(k, "") for k in ("PatientName", "PatientID", "PatientBirthDate",
                                                             "PatientSex", "ReferringPhysicianName")}
        r.plano.referencia_ct["FrameOfReferenceUID"] = generate_uid()
        r.plano.tecnica = self.plano.tecnica
        destino = Path(destino)
        destino.mkdir(parents=True, exist_ok=True)
        base = f"{r.plano.rotulo}_{modo}_{dt.datetime.now():%Y%m%d_%H%M%S}"
        modo_seg = (m.raw.get("dicom_exportacao") or {}).get("segmentos", "step_and_shoot")
        extras = {k: v for k, v in self._extras_exportacao(modo_seg).items() if k not in ("ponto_ref", "dose_feixe")}
        try:
            rp = exportar_rtplan(r.plano, m.colim, destino / f"RP_{base}.dcm", exigir_aprovado=False,
                                 modo_segmentos=modo_seg, extras=extras)
        except (ValueError, PermissionError) as e:
            raise ErroUsuario(f"RTPLAN de verificação: {e}") from e
        exportar_rtdose(r.dose_fx_gy, r.grade.x, r.grade.y, r.grade.z, rp, destino / f"RD_{base}.dcm")
        gravar_csv_plano(r, destino / f"coronal_iso_{base}.csv")
        iso_gy = calculo.valor_em_ponto(r.dose_fx_gy, r.grade, r.iso_mm)
        self._registrar(f"QA de paciente gerado ({modo}, fantoma {fantoma}): {iso_gy:.3f} Gy no isocentro")
        return {"pasta": str(destino), "arquivos": [str(destino / f"RP_{base}.dcm"), str(destino / f"RD_{base}.dcm"),
                                                     str(destino / f"coronal_iso_{base}.csv")],
                "dose_iso_gy": round(float(iso_gy), 4), "dmax_gy": round(float(r.dose_fx_gy.max()), 4),
                "um_total": round(sum(float(c.mu) for c in r.plano.campos), 1), "modo": modo, "fantoma": fantoma}

    def exportar(self, destino: str | Path, modo_segmentos: str | None = None,
                 incluir_imagens: bool | None = None, incluir_rtstruct: bool = True, sem_aprovar: bool = False) -> dict:
        """sem_aprovar=True: exporta o rascunho; o RTPLAN sai com ApprovalStatus UNAPPROVED (teste, QA, revisão)."""
        self._exigir_plano()
        self._exigir(self.dose_atualizada and self.dose_fx is not None, "Calcule a dose antes de exportar")
        destino = Path(destino)
        destino.mkdir(parents=True, exist_ok=True)
        p = self.plano
        modo_segmentos = modo_segmentos or (self.maquina.raw.get("dicom_exportacao") or {}).get("segmentos",
                                                                                               "step_and_shoot")
        base = f"{p.rotulo}_{dt.datetime.now():%Y%m%d_%H%M%S}"
        extras = self._extras_exportacao(modo_segmentos)
        arq_rs = None
        if incluir_rtstruct and self.tipo == "ct":
            from tps.exportacao.rtstruct import exportar_rtstruct
            arq_rs = destino / f"RS_{base}.dcm"
            rs = exportar_rtstruct(self, arq_rs)
            extras["rtstruct"] = str(rs.SOPInstanceUID)
        try:
            from tps.planejamento.perfil_sistema import convencoes_exportacao
            extras["convencoes"] = convencoes_exportacao(p.perfil)
            rp = exportar_rtplan(p, self.maquina.colim, destino / f"RP_{base}.dcm", modo_segmentos=modo_segmentos,
                                 extras=extras, exigir_aprovado=not (sem_aprovar and not p.aprovacao))
        except (ValueError, PermissionError) as e:
            raise ErroUsuario(str(e)) from e
        problemas = conferir_rtplan(pydicom.dcmread(destino / f"RP_{base}.dcm"))
        if problemas:
            raise ErroUsuario("RTPLAN reprovado na conferência: " + "; ".join(problemas))
        arquivos = [destino / f"RP_{base}.dcm"] + ([arq_rs] if arq_rs else [])
        g = self.grade
        exportar_rtdose(self.dose_fx * p.prescricao.fracoes, g.x, g.y, g.z, rp, destino / f"RD_{base}.dcm")
        arquivos.append(destino / f"RD_{base}.dcm")
        from tps.exportacao.entregabilidade import Regras, conferir as conferir_entrega
        entrega = conferir_entrega(rp, Regras.da_maquina(self.maquina.colim, self.maquina.raw))
        if p.objetivos_imrt and p.tecnica in ("IMRT", "VMAT"):
            from tps.planejamento.perfil_sistema import gravar_ficha
            arquivos += gravar_ficha(p.perfil, p.objetivos_imrt, destino, base,
                                     f"{p.rotulo} — {p.prescricao.dose_total_gy:g} Gy / {p.prescricao.fracoes} fx")
            if p.perfil != "eclipse":
                arquivos += self._hyp_monaco(destino, base)
        if incluir_imagens is None:
            incluir_imagens = self.tipo == "fantoma"          # CT real: o Mosaiq normalmente já tem as imagens
        if incluir_imagens:
            img = destino / f"imagens_{base}"
            img.mkdir(exist_ok=True)
            for f in sorted(self.pasta_ct.iterdir()):
                if f.is_file() and (self._e_ct(f) or (f == self.arquivo_rs and not arq_rs)):
                    shutil.copy2(f, img / f.name)
                    arquivos.append(img / f.name)
        self._registrar(f"Exportado para {destino} ({modo_segmentos})"
                        + (f"; entregabilidade: {len(entrega)} ponto(s) de atenção" if entrega else ""))
        return {"arquivos": [str(a) for a in arquivos], "pasta": str(destino), "entregabilidade": _resumir_entrega(entrega)}

    def _hyp_monaco(self, destino: Path, base: str) -> list[Path]:
        """Prescrição IMRT do Monaco (.hyp) com as funções de custo do plano, para reotimizar lá. SRS-EXP-032."""
        from tps.exportacao import hyp_monaco as H
        from tps.planejamento.vmat import comprimento_arco
        p = self.plano
        corpo = next((e.nome for e in self.estruturas.values()
                      if e.tipo.upper() == "EXTERNAL" or e.nome.lower() in ("body", "external", "corpo", "externo")), None)
        feixes = [{"descricao": c.nome, "gantry": c.gantry, "colimador": c.colimador, "mesa": c.mesa,
                   "arco_graus": comprimento_arco(c.gantry, c.arco_fim, c.sentido) if c.e_arco else 0.0}
                  for c in p.campos if not c.campo_pai]
        g = self.grade
        arq, fora = H.gravar(destino / f"{base}.hyp", p.objetivos_imrt, p.prescricao.estrutura_alvo,
                             p.prescricao.dose_total_gy, p.prescricao.fracoes, self.isocentro, feixes, corpo,
                             grade_mm=round(abs(float(g.x[1] - g.x[0])), 1))
        if fora:
            self.avisos = list(self.avisos or []) + [
                f"Monaco (.hyp): {len(fora)} objetivo(s) de DVH mínimo não entraram no arquivo "
                f"({', '.join(sorted({str(o.get('estrutura')) for o in fora}))}); estão no CSV para digitar"]
        return [arq]

    def enviar_dicom(self, arquivos: list[str], host: str, porta: int, ae_destino: str, ae_local: str = "TPS") -> dict:
        from pynetdicom import AE, StoragePresentationContexts
        ae = AE(ae_title=ae_local[:16])
        ae.requested_contexts = StoragePresentationContexts[:120]
        assoc = ae.associate(host, int(porta), ae_title=ae_destino[:16])
        if not assoc.is_established:
            raise ErroUsuario(f"Não conectou em {ae_destino}@{host}:{porta}")
        res = []
        try:
            for f in arquivos:
                st = assoc.send_c_store(pydicom.dcmread(f))
                res.append({"arquivo": Path(f).name, "status": int(getattr(st, "Status", -1)) if st else -1})
        finally:
            assoc.release()
        falhas = [r for r in res if r["status"] != 0]
        self._registrar(f"Enviado a {ae_destino}@{host}:{porta}: {len(res) - len(falhas)}/{len(res)}")
        if falhas:
            raise ErroUsuario(f"Envio recusado: {falhas}")
        return {"enviados": res}

    def salvar(self) -> Path:
        """Salva o plano atual e os outros planos da sessão (um arquivo por plano)."""
        self._exigir_plano()
        atual = self.plano.rotulo
        for r in list(self.outros_planos):
            self.trocar_plano(r)
            self._salvar_atual()
        self.trocar_plano(atual)
        return self._salvar_atual()

    def _salvar_atual(self) -> Path:
        self._exigir_plano()
        d = paths.home() / "planos"
        d.mkdir(parents=True, exist_ok=True)
        iso = self.isocentro or next((c.isocentro_mm for c in self.plano.campos if c.isocentro_mm), None)
        com_dose = bool(self.dose_atualizada and self.dose_fx is not None)
        dados = {"plano": dataclasses.asdict(self.plano), "isocentro": iso, "tipo": self.tipo,
                 "resultado": _limpo(self.resultado) if com_dose else None,
                 "pasta_ct": str(self.pasta_ct) if self.pasta_ct else None, "maquina": self.maquina.id,
                 "energia": self.maquina.energia, "paciente": self.paciente,
                 "fantoma": dataclasses.asdict(self.fantoma) if self.tipo == "fantoma" else None,
                 "specs": {c.nome: c.__dict__.get("_spec") for c in self.plano.campos},
                 "bolus_mascaras": {b["nome"]: _empacotar(self.estruturas[b["nome"]].mascara)
                                    for b in self.plano.bolus if b["nome"] in self.estruturas},
                 "derivadas": {n: {**d, "cor": list(self.estruturas[n].cor),
                                   "mascara": _empacotar(self.estruturas[n].mascara)}
                               for n, d in self.derivadas.items() if n in self.estruturas},
                 "editadas": {n: {"tipo": self.estruturas[n].tipo, "cor": list(self.estruturas[n].cor),
                                  "contornos": [np.round(c, 2).tolist() for c in self.estruturas[n].contornos]}
                              for n in self.editadas if n in self.estruturas}}
        f = d / f"{self.paciente['id'] or 'sem_id'}_{self.plano.rotulo}.json"
        f.write_text(json.dumps(dados, indent=1, default=str), encoding="utf-8")
        fd = f.with_suffix(".dose.npz")                  # a dose vai junto: o plano abre já com as isodoses
        try:
            if com_dose:
                np.savez_compressed(fd, dose_fx=self.dose_fx.astype(np.float32),
                                    **{f"um__{k}": np.asarray(v, np.float32) for k, v in self.doses_um.items()})
            elif fd.exists():
                fd.unlink()
        except OSError as e:
            self._registrar(f"A dose não pôde ser salva com o plano: {e}")
        self._registrar(f"Plano salvo em {f}")
        return f

    def _dose_salva(self, arquivo, dados: dict, plano) -> tuple | None:
        """Dose guardada com o plano (mesma grade e mesmos campos) → (doses por UM, dose por fração, resultado)."""
        fd = Path(arquivo).with_suffix(".dose.npz")
        if not fd.exists() or not dados.get("resultado"):
            return None
        try:
            with np.load(fd) as z:
                dose = np.asarray(z["dose_fx"], np.float32)
                um = {k[4:]: np.asarray(z[k], np.float32) for k in z.files if k.startswith("um__")}
        except Exception:  # noqa: BLE001
            return None
        if dose.shape != self.grade.eta.shape or any(c.nome not in um for c in plano.campos):
            return None
        try:                                             # modelo de feixe mudou desde o cálculo: a dose não vale
            atual = json.dumps(_limpo(self._info_modelo()), sort_keys=True, default=str)
            salvo = json.dumps(_limpo(plano.modelo_feixe), sort_keys=True, default=str)
            if plano.modelo_feixe and atual != salvo:
                return None
        except Exception:  # noqa: BLE001
            return None
        return um, dose, dados["resultado"]

    def abrir(self, arquivo: str | Path):
        dados = json.loads(Path(arquivo).read_text(encoding="utf-8"))
        if dados["tipo"] == "ct":
            self.carregar_ct(dados["pasta_ct"])
        else:
            fz = dados["fantoma"]
            self.criar_fantoma(fz["tipo"], fz["largura_mm"], fz["espessura_mm"], fz["comprimento_mm"],
                               fz.get("contorno_xy"), paciente_id=dados["paciente"]["id"],
                               paciente_nome=dados["paciente"]["nome"], reutilizar=dados.get("pasta_ct"))
        self.definir_maquina(dados["maquina"], dados.get("energia", "6MV"))
        pd_ = dados["plano"]
        rx = Prescricao(**{k: (tuple(v) if k == "ponto_mm" and v else v) for k, v in pd_["prescricao"].items()})
        campos = [Campo(**{k: (tuple(v) if k in ("isocentro_mm", "jaw_x", "jaw_y") and v else v)
                           for k, v in c.items()}) for c in pd_["campos"]]
        setup = [Campo(**{k: (tuple(v) if k in ("isocentro_mm", "jaw_x", "jaw_y") and v else v)
                          for k, v in c.items()}) for c in pd_.get("campos_setup") or []]
        pd_ = {**pd_, "prescricao": rx, "campos": campos, "campos_setup": setup}
        self.plano = Plano(**pd_)
        iso = dados.get("isocentro") or next((c.isocentro_mm for c in campos if c.isocentro_mm), None)
        self.isocentro = tuple(iso) if iso else None
        self.eta_original = self.grade.eta.copy()
        for nome, emp in (dados.get("bolus_mascaras") or {}).items():
            self.estruturas[nome] = Estrutura(nome, "BOLUS", (255, 170, 60), _desempacotar(emp, self.grade.eta.shape))
        for nome, d in (dados.get("derivadas") or {}).items():
            d = dict(d)
            self.estruturas[nome] = Estrutura(nome, "DERIVADA", tuple(d.pop("cor")),
                                              _desempacotar(d.pop("mascara"), self.grade.eta.shape))
            self.derivadas[nome] = d
        for nome, d in (dados.get("editadas") or {}).items():
            e = Estrutura(nome, d["tipo"], tuple(d["cor"]), np.zeros(self.grade.eta.shape, bool),
                          [np.asarray(c, float) for c in d["contornos"]])
            self._rasterizar(e)
            self.estruturas[nome] = e
            self.editadas.add(nome)
            self.derivadas.pop(nome, None)
        self._aplicar_eta()
        for c in self.plano.campos:
            c.__dict__["_spec"] = (dados.get("specs") or {}).get(c.nome)
        salva = self._dose_salva(arquivo, dados, self.plano)
        if salva:
            self.doses_um, self.dose_fx, self.resultado = salva
            self.dose_atualizada = True
        self._registrar(f"Plano aberto de {arquivo} (estado {self.plano.estado}; "
                        f"{'com a dose salva' if salva else 'dose a recalcular'})")
        if dados["tipo"] == "ct":                      # outros planos salvos do mesmo CT entram na sessão
            for f in sorted((paths.home() / "planos").glob("*.json")):
                if Path(f).resolve() == Path(arquivo).resolve():
                    continue
                try:
                    d2 = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if d2.get("tipo") != "ct" or d2.get("pasta_ct") != dados["pasta_ct"]:
                    continue
                if d2["plano"]["rotulo"] in self.outros_planos or d2["plano"]["rotulo"] == self.plano.rotulo:
                    continue
                try:
                    self._anexar_plano_salvo(d2, f)
                except Exception as e:  # noqa: BLE001
                    self._registrar(f"Plano salvo {f.name} não pôde ser aberto junto: {e}")

    def _anexar_plano_salvo(self, dados: dict, arquivo=None):
        """Plano salvo de outro arquivo (mesmo CT) entra na lista da sessão, com a dose salva se houver."""
        pd_ = dados["plano"]
        rx = Prescricao(**{k: (tuple(v) if k == "ponto_mm" and v else v) for k, v in pd_["prescricao"].items()})
        campos = [Campo(**{k: (tuple(v) if k in ("isocentro_mm", "jaw_x", "jaw_y") and v else v)
                           for k, v in c.items()}) for c in pd_["campos"]]
        setup = [Campo(**{k: (tuple(v) if k in ("isocentro_mm", "jaw_x", "jaw_y") and v else v)
                          for k, v in c.items()}) for c in pd_.get("campos_setup") or []]
        plano = Plano(**{**pd_, "prescricao": rx, "campos": campos, "campos_setup": setup})
        for c in plano.campos:
            c.__dict__["_spec"] = (dados.get("specs") or {}).get(c.nome)
        maq = self.maquina
        if dados["maquina"] != maq.id or dados.get("energia", "6MV") != maq.energia:
            maq = Maquina.carregar(dados["maquina"], dados.get("energia", "6MV"))
        bolus = {nome: Estrutura(nome, "BOLUS", (255, 170, 60), _desempacotar(emp, self.grade.eta.shape))
                 for nome, emp in (dados.get("bolus_mascaras") or {}).items()}
        iso = dados.get("isocentro") or next((c.isocentro_mm for c in campos if c.isocentro_mm), None)
        salva = self._dose_salva(arquivo, dados, plano) if arquivo else None
        um, dose, res = salva if salva else ({}, None, {})
        self.outros_planos[plano.rotulo] = {"plano": plano, "doses_um": um, "dose_fx": dose, "resultado": res,
                                            "dose_atualizada": bool(salva), "eta_original": None, "avisos": [],
                                            "isocentro": tuple(iso) if iso else None, "dose_ref": None,
                                            "maquina": maq, "bolus": bolus}

    # ================================================================== dados para a tela
    def _campo(self, nome: str) -> Campo:
        c = next((c for c in list(self.plano.campos) + list(self.plano.campos_setup) if c.nome == nome), None)
        if c is None:
            raise ErroUsuario(f"Campo {nome} não existe")
        return c

    def _campo_json(self, c: Campo) -> dict:
        d = {k: v for k, v in dataclasses.asdict(c).items() if not k.startswith("_") and k != "pontos_controle"}
        d["n_segmentos"] = len(c.segmentos) if c.segmentos else 0
        d["n_pontos"] = len(c.pontos_controle) if c.pontos_controle else 0
        d["spec"] = c.__dict__.get("_spec")
        return d

    def resumo(self) -> dict:
        p = self.plano
        out = {"id": self.id, "nome": self.nome, "tipo": self.tipo, "paciente": self.paciente,
               "estruturas": [{"nome": e.nome, "tipo": e.tipo, "cor": e.cor, "editada": e.nome in self.editadas,
                               "volume_cc": round(float(e.mascara.sum()) * self.grade.voxel_cc, 1)}
                              for e in self.estruturas.values()] if self.grade is not None else [],
               "maquina": {"id": self.maquina.id, "energia": self.maquina.energia, "nome_dicom": self.maquina.nome_dicom,
                           "mlc": self.maquina.colim.nome, "n_pares": self.maquina.colim.n_pares,
                           "limites": list(map(float, self.maquina.colim.limites_laminas)),
                           "tem_jaw_x": self.maquina.colim.tem_jaw_x, "gap": self.maquina.colim.gap_minimo_mm,
                           "comissionamento": (self.maquina.modelo.ref or {}).get("comissionamento", "v1")}
               if self.maquina else None,
               "isocentro": self.isocentro, "dose_atualizada": self.dose_atualizada, "avisos": self.avisos,
               "log": self.log[-30:], "planos_dicom": self.planos_dicom, "planos_sessao": self.lista_planos(),
               "dose_ref": {"fonte": self.dose_ref["fonte"], "arquivo": self.dose_ref["arquivo"]} if self.dose_ref else None}
        out["estruturas_aprovadas"] = getattr(self, "estruturas_aprovadas", None)
        try:
            out["deslocamentos"] = self.deslocamentos() if self.plano is not None else None
        except Exception:  # noqa: BLE001
            out["deslocamentos"] = None
        if self.tipo == "ct" and self.pasta_ct is not None:          # caso recebido pela automação
            try:
                from tps.app import automacao
                cid = automacao.caso_da_pasta(self.pasta_ct)
                if cid:
                    c = automacao.caso(cid)
                    out["caso_auto"] = {"id": cid, "estado": c.get("estado"), "sitio": c.get("sitio"),
                                        "estruturas_aprovadas": c.get("estruturas_aprovadas"),
                                        "planos": [{k: p_.get(k) for k in ("rotulo", "estado", "tecnica", "hi")}
                                                   for p_ in c.get("planos") or []]}
            except Exception:  # noqa: BLE001
                pass
        if self.grade is not None:
            g = self.grade
            out["grade"] = {"x": [float(g.x[0]), float(g.x[-1]), len(g.x)], "y": [float(g.y[0]), float(g.y[-1]), len(g.y)],
                            "z": [float(g.z[0]), float(g.z[-1]), len(g.z)]}
            cx, cy, cz = self.ct.axes()
            out["ct"] = {"x": [float(cx[0]), float(cx[-1]), len(cx)], "y": [float(cy[0]), float(cy[-1]), len(cy)],
                         "z": [float(cz[0]), float(cz[-1]), len(cz)], "mar": getattr(self, "mar_info", None)}
        if p:
            pts = []
            for pt in p.pontos:
                d = self.dose_em(pt["xyz"]) if self.dose_atualizada else {}
                pts.append({**pt, "total_gy": d.get("total_gy"), "pct": d.get("pct"), "campos": d.get("campos", {})})
            out["plano"] = {"rotulo": p.rotulo, "estado": p.estado, "aprovacao": p.aprovacao, "tecnica": p.tecnica,
                            "pontos": pts, "restricoes": p.restricoes, "protocolo_restricoes": getattr(p, "protocolo_restricoes", None), "bolus": p.bolus, "densidades": p.densidades,
                            "prescricao": dataclasses.asdict(p.prescricao), "historico": p.historico,
                            "calculo_dose": p.calculo_dose or {}, "perfil": getattr(p, "perfil", "tps"),
                            "referencia_mm": getattr(p, "referencia_mm", None),
                            "campos": [self._campo_json(c) for c in p.campos],
                            "campos_setup": [self._campo_json(c) for c in p.campos_setup]}
            if self.dose_atualizada and self.resultado:
                r = self.resultado
                out["resultado"] = {"hi": r["hi"], "indices": r.get("indices") or {}, "dmax_gy": r["dmax_gy"],
                                    "dmax_xyz": r.get("dmax_xyz"), "info": r["info"],
                                    "restricoes": r.get("restricoes"),
                                    "comparacao": {k: v for k, v in (r.get("comparacao") or {}).items() if k != "dvh"}
                                    or None,
                                    "conferencia_um": r["conferencia_um"],
                                    "estatisticas": {n: {k: h[k] for k in ("volume_cc", "Dmin", "Dmean", "Dmax", "D95",
                                                                             "D98", "D2") if k in h}
                                                     for n, h in r["dvh"].items()}}
        return out

    def dvh_json(self) -> dict:
        self._exigir(self.dose_atualizada, "Dose não calculada")
        out = {}
        for n, h in self.resultado["dvh"].items():
            d, v = np.asarray(h["dose_gy"]), np.asarray(h["volume_pct"])
            k = np.linspace(0, len(d) - 1, min(len(d), 200)).astype(int)
            out[n] = {"dose": d[k].round(3).tolist(), "volume": v[k].round(2).tolist(),
                      "cor": self.estruturas[n].cor}
            comp = self.resultado.get("comparacao") or {}
            if n in (comp.get("dvh") or {}):
                hr = comp["dvh"][n]
                dr, vr = np.asarray(hr["dose_gy"]), np.asarray(hr["volume_pct"])
                kr = np.linspace(0, len(dr) - 1, min(len(dr), 200)).astype(int)
                out[n]["ref"] = {"dose": dr[kr].round(3).tolist(), "volume": vr[kr].round(2).tolist()}
        return out

    # ---------------------------------------------------------------- cortes
    def _fatia(self, vista: str, idx: int):
        hu = self.ct.hu
        if vista == "axial":
            return hu[idx]
        if vista == "coronal":
            return hu[::-1, idx, :]
        return hu[::-1, :, idx]

    def imagem_corte(self, vista: str, idx: int, janela: float = 400, nivel: float = 40) -> bytes:
        f = self._fatia(vista, int(idx))
        a = np.clip((f - (nivel - janela / 2)) / janela * 255, 0, 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG", optimize=False, compress_level=1)
        return buf.getvalue()

    def _fonte(self, fonte: str = "plano"):
        """(dose total Gy, 100% em Gy, é diferença?) da dose mostrada: o plano, a soma ou a diferença de planos."""
        if fonte in ("soma", "dif"):
            v = self.dose_vista.get(fonte)
            self._exigir(v is not None, "Faça a soma/comparação de planos antes")
            return v["total"], float(v["rx_gy"]), fonte == "dif"
        self._exigir(self.dose_atualizada and self.dose_fx is not None, "Dose não calculada")
        return self.dose_fx * self.plano.prescricao.fracoes, float(self.plano.prescricao.dose_total_gy), False

    def imagem_dose(self, vista: str, idx: int, minimo_pct: float = 20.0, maximo_pct: float = 0.0,
                    opacidade: float = 0.45, fonte: str = "plano", unidade: str = "pct") -> bytes:
        """Colorwash: dose do corte em cores (azul → vermelho), RGBA, na grade de dose, transparente abaixo do mínimo.
        Escala em % da prescrição; máximo 0 = dose máxima. Diferença de planos: azul (menos) ↔ vermelho (mais),
        simétrica em ±máximo (padrão 10%), transparente abaixo de ±1%. Linha 0 = topo da tela."""
        import matplotlib
        total, rx, e_dif = self._fonte(fonte)
        if unidade == "gy" and not e_dif:             # limites em Gy (dose total) → % da prescrição
            minimo_pct = float(minimo_pct) / rx * 100.0
            maximo_pct = float(maximo_pct) / rx * 100.0 if maximo_pct else 0.0
        g = self.grade
        pos, eh, ev = self._plano_corte(vista, int(idx))
        rel = total / rx * 100.0
        k = {"axial": (g.z, 0), "coronal": (g.y, 1), "sagital": (g.x, 2)}[vista]
        i = int(np.argmin(np.abs(k[0] - pos)))
        if abs(k[0][i] - pos) > abs(k[0][1] - k[0][0]):
            img = np.zeros((2, 2))
        else:
            img = np.take(rel, i, axis=k[1])                   # [v, h]
        if vista != "axial":
            img = img[::-1]                                     # z cresce para cima na tela
        if e_dif:
            lim = float(maximo_pct) if maximo_pct and maximo_pct > 0 else 10.0
            t = np.clip((img + lim) / (2 * lim), 0, 1)
            rgba = (matplotlib.colormaps["coolwarm"](t) * 255).astype(np.uint8)
            rgba[..., 3] = np.where(np.abs(img) >= 1.0, int(255 * max(opacidade, 0.55)), 0).astype(np.uint8)
        else:
            corpo = self._corpo()
            rmax = float(rel[corpo].max()) if corpo.any() else float(rel.max())
            top = float(maximo_pct) if maximo_pct and maximo_pct > minimo_pct else max(rmax, minimo_pct + 1)
            t = np.clip((img - minimo_pct) / (top - minimo_pct), 0, 1)
            rgba = (matplotlib.colormaps["jet"](t) * 255).astype(np.uint8)
            rgba[..., 3] = np.where(img >= minimo_pct, int(255 * opacidade), 0).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(buf, "PNG", compress_level=1)
        return buf.getvalue()

    def _plano_corte(self, vista: str, idx: int):
        """Coordenada (mm) do corte e eixos (horizontal, vertical) no sistema do paciente."""
        cx, cy, cz = self.ct.axes()
        if vista == "axial":
            return float(cz[idx]), "x", "y"
        if vista == "coronal":
            return float(cy[idx]), "x", "z"
        return float(cx[idx]), "y", "z"

    def sobreposicao(self, vista: str, idx: int, estruturas: list[str] | None = None, isodoses: bool = True,
                     niveis: list | None = None, referencia: str = "rx", unidade: str = "pct",
                     fonte: str = "plano", niveis_gy: list | None = None) -> dict:
        """Contornos, isodoses e feixes do corte, em mm (h, v). `niveis_gy`: linhas extras em dose absoluta (Gy,
        dose total do plano), desenhadas junto com as relativas (ex.: 40 Gy para a medula)."""
        g = self.grade
        pos, eh, ev = self._plano_corte(vista, int(idx))
        out = {"pos": pos, "contornos": [], "isodoses": [], "feixes": [], "iso": self.isocentro}
        ax = {"x": g.x, "y": g.y, "z": g.z}

        def corte_grade(vol):
            if vista == "axial":
                k = int(np.argmin(np.abs(g.z - pos)))
                return vol[k] if abs(g.z[k] - pos) <= abs(g.z[1] - g.z[0]) else None
            if vista == "coronal":
                k = int(np.argmin(np.abs(g.y - pos)))
                return vol[:, k, :] if abs(g.y[k] - pos) <= abs(g.y[1] - g.y[0]) else None
            k = int(np.argmin(np.abs(g.x - pos)))
            return vol[:, :, k] if abs(g.x[k] - pos) <= abs(g.x[1] - g.x[0]) else None

        def linhas(img, nivel):
            if img is None or img.max() < nivel:
                return []
            cg = contour_generator(ax[eh], ax[ev], img.astype(np.float64))   # img[v, h]
            return [np.round(l, 1).tolist() for l in cg.lines(nivel) if len(l) > 2]

        nomes = estruturas if estruturas is not None else list(self.estruturas)
        for n in nomes:
            e = self.estruturas.get(n)
            if e is None:
                continue
            if vista == "axial" and e.contornos:
                dz = float(self.ct.spacing[2]) / 2 + 0.01
                pols = [np.round(c[:, :2], 1).tolist() for c in e.contornos if abs(float(c[0, 2]) - pos) <= dz]
            else:
                pols = linhas(corte_grade(e.mascara.astype(np.float32)), 0.5)
            if pols:
                out["contornos"].append({"nome": n, "cor": e.cor, "linhas": pols})
        tem_dose = (self.dose_atualizada and self.dose_fx is not None) if fonte == "plano" \
            else self.dose_vista.get(fonte) is not None
        if tem_dose:
            total, rx, e_dif = self._fonte(fonte)
            corpo = self._corpo()
            dmax = float(total[corpo].max()) if corpo.any() else float(total.max())
            pas = {k: float(abs(v[1] - v[0])) for k, v in ax.items()}
            out["wash"] = {"h": [float(ax[eh][0]) - pas[eh] / 2, float(ax[eh][-1]) + pas[eh] / 2],
                           "v": [float(ax[ev][0]) - pas[ev] / 2, float(ax[ev][-1]) + pas[ev] / 2],
                           "dmax_pct": round(dmax / rx * 100, 1), "dif": e_dif, "rx_gy": round(float(rx), 4)}
            if isodoses:
                # 100% = prescrição ou dose máxima; níveis em % ou em Gy (dose total). Diferença: ±% da prescrição
                cem = dmax if (referencia == "max" and not e_dif) else rx
                if e_dif:
                    padrao = [-10, -5, -3, 3, 5, 10]
                    lista = sorted(float(v) for v in (niveis or padrao))
                    img = corte_grade(total / rx * 100.0)
                    if unidade == "gy":
                        lista = sorted(float(v) for v in (niveis or [rx * k / 100 for k in padrao]))
                        img = corte_grade(total)
                elif unidade == "gy":
                    img = corte_grade(total)
                    lista = sorted(float(v) for v in (niveis or [cem * k / 100 for k in NIVEIS_ISODOSE]))
                else:
                    img = corte_grade(total / cem * 100.0)
                    lista = sorted(float(v) for v in (niveis or NIVEIS_ISODOSE))
                for nv in lista:
                    if nv < 0:                                   # diferença negativa: linhas de −img
                        ls = linhas(None if img is None else -img, -nv)
                    else:
                        ls = linhas(img, nv)
                    if ls:
                        out["isodoses"].append({"nivel": nv, "linhas": ls})
                extras = sorted({round(float(v), 3) for v in (niveis_gy or []) if float(v) > 0})
                if extras and not e_dif:
                    img_gy = corte_grade(total)
                    for nv in extras:
                        ls = linhas(img_gy, nv)
                        if ls:
                            out["isodoses"].append({"nivel": nv, "linhas": ls, "absoluta": True,
                                                    "pct": round(nv / cem * 100, 1)})
                out["iso_ref"] = {"referencia": referencia, "unidade": unidade, "cem_gy": round(cem, 3),
                                  "dmax_gy": round(dmax, 3), "rx_gy": round(rx, 3), "niveis": lista, "niveis_gy": extras, "fonte": fonte,
                                  "dif": e_dif, "descricao": (self.dose_vista.get(fonte) or {}).get("descricao")}
        if self.plano:
            out["feixes"] = self._feixes_no_corte(vista, pos)
        return out

    def _abertura_bev(self, c) -> np.ndarray:
        """Contorno da abertura (jaws ∩ lâminas) no plano do isocentro, em (u, v) mm."""
        colim = self.maquina.colim
        jx = c.jaw_x if c.jaw_x else (min(c.mlc_a), max(c.mlc_b)) if c.mlc_a else (-50.0, 50.0)
        jy = c.jaw_y if c.jaw_y else (-50.0, 50.0)
        lim = list(map(float, colim.limites_laminas)) if c.mlc_a else []
        esq, dir_ = [], []
        for i in range(len(lim) - 1):
            v0, v1 = max(lim[i], jy[0]), min(lim[i + 1], jy[1])
            if v1 <= v0:
                continue
            a, b = max(float(c.mlc_a[i]), jx[0]), min(float(c.mlc_b[i]), jx[1])
            if b - a < 0.5:
                continue
            esq += [(a, v0), (a, v1)]
            dir_ += [(b, v0), (b, v1)]
        if not esq:
            return np.array([(jx[0], jy[0]), (jx[0], jy[1]), (jx[1], jy[1]), (jx[1], jy[0])], float)
        return np.array(esq + dir_[::-1], float)

    def malha_3d(self, nome: str, passo_mm: float = 4.0) -> dict:
        from tps.app.malha3d import malha
        e = self.estruturas.get(nome)
        if e is None or not e.mascara.any():
            raise ErroUsuario(f"Estrutura {nome} vazia ou inexistente")
        g = self.grade
        r = malha(e.mascara, (g.x, g.y, g.z), passo_mm=float(passo_mm))
        return {"nome": nome, "cor": e.cor, "tipo": e.tipo, **r}

    def cena_3d(self) -> dict:
        """Isocentro e campos (fonte e abertura no plano do isocentro, em mm do paciente) para a vista 3D."""
        out = {"isocentro": self.isocentro, "campos": [],
               "estruturas": [{"nome": n, "cor": e.cor, "tipo": e.tipo} for n, e in self.estruturas.items()
                              if e.mascara.any() and e.tipo != "BOLUS"]}
        if self.plano:
            for c in self.plano.campos:
                if c.campo_pai:
                    continue
                fr = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, "HFS")
                ab = self._abertura_bev(c)
                P = np.asarray(c.isocentro_mm, float) + ab[:, :1] * fr.u + ab[:, 1:] * fr.v
                out["campos"].append({"nome": c.nome, "fonte": fr.source.round(1).tolist(),
                                      "abertura": P.round(1).tolist(), "arco": c.arco_fim is not None,
                                      "arco_fim": c.arco_fim, "gantry": c.gantry, "sentido": getattr(c, "sentido", None)})
        return out

    def _feixes_no_corte(self, vista: str, pos: float) -> list:
        """Feixes no corte: bordas projetadas (fonte → cantos da abertura) e, quando o feixe atravessa o plano do
        corte, a secção do feixe (forma da abertura naquela profundidade); entrada do eixo central na pele."""
        k_n = {"axial": 2, "coronal": 1, "sagital": 0}[vista]
        hv = {"axial": (0, 1), "coronal": (0, 2), "sagital": (1, 2)}[vista]
        corpo = self._corpo()
        g = self.grade
        feixes = []
        for c in self.plano.campos:
            if c.campo_pai:
                continue
            fr = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, "HFS")
            iso = np.asarray(c.isocentro_mm, float)
            ab = self._abertura_bev(c)
            P = iso + ab[:, :1] * fr.u + ab[:, 1:] * fr.v
            u0, v0 = ab.min(axis=0)
            u1, v1 = ab.max(axis=0)
            cantos = [iso + uu * fr.u + vv * fr.v for uu in (u0, u1) for vv in (v0, v1)]
            src = fr.source
            bordas = [[src[list(hv)].round(1).tolist(), (src + (q - src) * 1.25)[list(hv)].round(1).tolist()]
                      for q in cantos]
            f = {"nome": c.nome, "fonte": src[list(hv)].round(1).tolist(), "iso": iso[list(hv)].round(1).tolist(),
                 "bordas": bordas, "cax_fim": (src + fr.w * 1250)[list(hv)].round(1).tolist()}
            if abs(fr.w[k_n]) > 0.25:                       # o feixe cruza o plano do corte: secção
                d = P - src
                t = (pos - src[k_n]) / d[:, k_n]
                Q = src + t[:, None] * d
                f["secao"] = Q[:, list(hv)].round(1).tolist()
                f["bordas"] = []
            # entrada do eixo central no corpo
            for tt in np.arange(0.0, 1000.0, 2.0):
                q = src + tt * fr.w
                ix = np.searchsorted(g.x, q[0]); iy = np.searchsorted(g.y, q[1]); iz = np.searchsorted(g.z, q[2])
                if 0 < ix < len(g.x) and 0 < iy < len(g.y) and 0 < iz < len(g.z) and corpo[iz, iy, ix]:
                    f["entrada"] = q[list(hv)].round(1).tolist()
                    f["entrada_no_corte"] = bool(abs(q[k_n] - pos) < 3.0)
                    break
            feixes.append(f)
        return feixes

    # ---------------------------------------------------------------- BEV e DRR
    def bev(self, nome: str, estruturas: list[str] | None = None, res_mm: float = 1.0) -> dict:
        c = self._campo(nome)
        g = self.grade
        colim = self.maquina.colim
        ext = colim.jaw_y_max_mm + 5
        u, v = grade_bev(ext, res_mm)
        nomes = estruturas if estruturas is not None else [n for n, e in self.estruturas.items()
                                                          if e.tipo.upper() != "EXTERNAL"]
        proj = []
        for n in nomes:
            e = self.estruturas.get(n)
            if e is None or not e.mascara.any():
                continue
            r = bev_da_estrutura(e.mascara, (g.x, g.y, g.z), c, u, v)
            if r.m.any():
                cg = contour_generator(u, v, r.m.astype(np.float64))
                proj.append({"nome": n, "cor": e.cor, "linhas": [np.round(l, 1).tolist() for l in cg.lines(0.5)]})
        segs = [{"mlc_a": s["mlc_a"], "mlc_b": s["mlc_b"], "peso": s["peso"]} for s in (c.segmentos or [])]
        fr0 = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, "HFS")
        quadro = {"u": fr0.u.round(6).tolist(), "v": fr0.v.round(6).tolist(), "w": fr0.w.round(6).tolist(),
                  "iso": [float(t) for t in c.isocentro_mm]}
        return {"campo": self._campo_json(c), "limites": list(map(float, colim.limites_laminas)), "quadro": quadro,
                "projecoes": proj, "segmentos": segs, "ext": ext, "tem_jaw_x": colim.tem_jaw_x,
                "gap": colim.gap_minimo_mm, "interdigitacao": colim.interdigitacao,
                "lamina_max": colim.lamina_max_mm, "overtravel": colim.overtravel_mm}

    def bev_dose(self, nome: str, modo: str = "max", minimo_pct: float = 95.0, maximo_pct: float = 0.0,
                 estrutura: str | None = None, n: int = 200, ext_mm: float = 200.0) -> bytes:
        """Colorwash da dose no BEV (mesma geometria do DRR, ±ext_mm no plano do isocentro). modo "max": dose máxima
        ao longo de cada raio dentro do corpo (ou só dentro de `estrutura`) — mostra atrás de qual lâmina está o
        ponto quente; "iso": dose no plano perpendicular ao feixe que passa pelo isocentro. % da prescrição;
        transparente abaixo do mínimo."""
        import matplotlib
        from scipy.ndimage import map_coordinates
        if modo not in ("max", "iso"):
            raise ErroUsuario("Modo da dose no BEV: max ou iso")
        c = self._campo(nome)
        total, rx, _ = self._fonte("plano")
        rel = (total / rx * 100.0).astype(np.float32)
        g = self.grade
        if estrutura:
            e = self.estruturas.get(estrutura)
            if e is None or not e.mascara.any():
                raise ErroUsuario(f"Estrutura {estrutura} vazia ou inexistente")
            rel = np.where(e.mascara, rel, 0.0).astype(np.float32)
        else:
            rel = np.where(self._corpo(), rel, 0.0).astype(np.float32)
        fr = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, self.plano.posicao_paciente)
        uu = np.linspace(-ext_mm, ext_mm, n)
        U, V = np.meshgrid(uu, uu[::-1])
        P = fr.source + 1000.0 * fr.w + U[..., None] * fr.u + V[..., None] * fr.v

        def amostra(q):
            return map_coordinates(rel, [(q[..., 2] - g.z[0]) / (g.z[1] - g.z[0]), (q[..., 1] - g.y[0]) / (g.y[1] - g.y[0]),
                                         (q[..., 0] - g.x[0]) / (g.x[1] - g.x[0])], order=1, mode="constant")
        if modo == "iso":
            img = amostra(P)
        else:
            d = P - fr.source
            d /= np.linalg.norm(d, axis=-1, keepdims=True)
            cantos = np.array([[x, y, z] for x in (g.x[0], g.x[-1]) for y in (g.y[0], g.y[-1]) for z in (g.z[0], g.z[-1])])
            dist = np.linalg.norm(cantos - fr.source, axis=1)
            passo = float(min(abs(g.x[1] - g.x[0]), abs(g.z[1] - g.z[0]) if len(g.z) > 1 else 3.0))
            img = np.zeros((n, n), np.float32)
            for t in np.arange(max(0.0, dist.min() - 5), dist.max() + 5, passo):
                np.maximum(img, amostra(fr.source + t * d), out=img)
        topo = float(maximo_pct) if maximo_pct and maximo_pct > 0 else max(float(img.max()), minimo_pct + 1.0)
        t = np.clip((img - minimo_pct) / max(topo - minimo_pct, 1e-6), 0, 1)
        rgba = (matplotlib.colormaps["jet"](0.35 + 0.65 * t) * 255).astype(np.uint8)
        rgba[..., 3] = np.where(img >= minimo_pct, 150, 0).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(buf, "PNG", optimize=False, compress_level=1)
        return buf.getvalue()

    def _mu_drr(self):
        """Volume de atenuação para o DRR (osso reforçado, sem mesa), guardado enquanto o CT e o externo não mudam."""
        from tps.app.drr import volume_de_atenuacao
        ext = next((e for e in self.estruturas.values()
                    if e.tipo.upper() == "EXTERNAL" or e.nome.lower() in ("body", "external", "corpo", "externo")), None)
        chave = (id(self.ct.hu), ext.nome if ext else None, len(ext.contornos or []) if ext else 0)
        if getattr(self, "_mu_drr_cache", (None, None))[0] != chave:
            try:
                corpo = self._corpo_ct()
            except Exception:
                corpo = None
            self._mu_drr_cache = (chave, volume_de_atenuacao(self.ct.hu, corpo))
        return self._mu_drr_cache[1]

    def drr(self, nome: str, n: int = 512, ext_mm: float = 200.0) -> bytes:
        """Radiografia reconstruída para conferência do campo (osso claro). No CT de paciente, na resolução do CT."""
        if self.tipo == "ct" and getattr(self, "ct", None) is not None:
            from tps.app.drr import drr as _drr
            img = _drr(self.ct, self._campo(nome), ext_mm, n=n, mu=self._mu_drr())
            buf = io.BytesIO()
            Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8)).save(buf, "PNG")
            return buf.getvalue()
        from scipy.ndimage import map_coordinates
        c = self._campo(nome)
        g = self.grade
        fr = beam_frame(c.gantry, c.colimador, c.mesa, c.isocentro_mm, 1000.0, "HFS")
        uu = np.linspace(-ext_mm, ext_mm, n)
        U, V = np.meshgrid(uu, uu[::-1])
        P = fr.source + 1000.0 * fr.w + U[..., None] * fr.u + V[..., None] * fr.v
        d = P - fr.source
        d /= np.linalg.norm(d, axis=-1, keepdims=True)
        ts = np.arange(700.0, 1300.0, 2.0)
        img = np.zeros((n, n))
        for t in ts:
            q = fr.source + t * d
            img += map_coordinates(g.eta, [(q[..., 2] - g.z[0]) / (g.z[1] - g.z[0]),
                                           (q[..., 1] - g.y[0]) / (g.y[1] - g.y[0]),
                                           (q[..., 0] - g.x[0]) / (g.x[1] - g.x[0])], order=1, mode="constant")
        dentro = img[img > 1e-3]
        if dentro.size:                                   # realce: estica entre os percentis 2 e 99,7 do paciente
            lo, hi = np.percentile(dentro, 2), np.percentile(dentro, 99.7)
            img = np.clip((img - lo) / max(hi - lo, 1e-6), 0, 1) ** 1.4 * (img > 1e-3)
        a = (np.clip(img, 0, 1) * 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(a).save(buf, "PNG")
        return buf.getvalue()

    # ---------------------------------------------------------------- relatório
    def relatorio_html(self) -> str:
        from tps.app.relatorio import relatorio
        return relatorio(self)

    # ---------------------------------------------------------------- utilidades
    def _exigir(self, cond, msg):
        if not cond:
            raise ErroUsuario(msg)

    def _exigir_plano(self):
        self._exigir(self.plano is not None, "Crie o plano antes")

    def _registrar(self, msg: str):
        self.log.append(f"{dt.datetime.now():%H:%M:%S} {msg}")


def _empacotar(m: np.ndarray) -> str:
    import base64
    import zlib
    return base64.b64encode(zlib.compress(np.packbits(m.ravel()).tobytes())).decode()


def _desempacotar(txt: str, forma) -> np.ndarray:
    import base64
    import zlib
    b = np.frombuffer(zlib.decompress(base64.b64decode(txt)), np.uint8)
    return np.unpackbits(b)[: int(np.prod(forma))].reshape(forma).astype(bool)
