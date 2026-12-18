"""Segmentação automática de órgãos por IA (TotalSegmentator, Wasserthal et al., Radiology: AI 2023; Apache-2.0).

O TPS não embute a rede (≈ 2 GB com PyTorch): usa o TotalSegmentator instalado no computador, num ambiente Python
próprio, e conversa com ele por arquivos (CT em DICOM → RTSTRUCT). Onde procurar o executável, em ordem:
  1. variável de ambiente TPS_TOTALSEG;
  2. <pasta de dados>/ia/config.yaml  →  executavel: C:\\...\\TotalSegmentator.exe
  3. <pasta de dados>/ia/venv/Scripts/TotalSegmentator.exe (Windows) ou .../bin/TotalSegmentator;
  4. TotalSegmentator no PATH.
Os pesos da rede são baixados pelo próprio TotalSegmentator no primeiro uso (precisa de internet uma vez).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from tps import paths

# id → (nome no TPS, tarefa do TotalSegmentator, classes, cor, pós-processamento). Nomes reconhecidos pelo TG-263.
# Só tarefas gratuitas (as que pedem licença comercial ficam de fora: tronco, câmaras cardíacas, coronárias).
ORGAOS = {
    "bexiga": ("Bexiga", "total", ["urinary_bladder"], (255, 220, 0), None),
    "reto": ("Reto", "total", ["colon"], (150, 90, 40), "reto"),
    "parede_retal": ("Parede_Retal", "total", ["colon"], (190, 110, 50), "parede_retal"),
    "canal_anal": ("Canal_Anal", "total", ["colon"], (120, 70, 30), "canal_anal"),
    # bowel bag pelo envelope das alças do modelo rápido (o modelo de cavidades é de alta resolução: 10–20 min e
    # mais de 8 GB de memória na CPU — derrubava o TPS em computadores de 8 GB)
    "bowel_bag": ("Bowel_Bag", "total", ["small_bowel", "duodenum", "colon"], (255, 170, 110), "bowel_bag"),
    "intestino_delgado": ("Intestino_Delgado", "total", ["small_bowel", "duodenum"], (255, 150, 80), None),
    "colon": ("Colon_Sigmoide", "total", ["colon"], (200, 120, 60), None),
    "femur_e": ("Cabeca_Femoral_E", "total", ["femur_left"], (150, 220, 150), "cabeca_femoral"),
    "femur_d": ("Cabeca_Femoral_D", "total", ["femur_right"], (120, 200, 120), "cabeca_femoral"),
    "prostata": ("Prostata", "total", ["prostate"], (0, 200, 255), None),
    "rim_e": ("Rim_E", "total", ["kidney_left"], (230, 120, 120), None),
    "rim_d": ("Rim_D", "total", ["kidney_right"], (210, 100, 100), None),
    "figado": ("Figado", "total", ["liver"], (170, 90, 60), None),
    "estomago": ("Estomago", "total", ["stomach"], (255, 180, 200), None),
    "medula": ("Medula", "total", ["spinal_cord"], (255, 255, 0), "medula"),
    "coracao": ("Coracao", "total", ["heart"], (255, 60, 60), "coracao"),
    "esofago": ("Esofago", "total", ["esophagus"], (230, 160, 255), None),
    "pulmao_e": ("Pulmao_E", "total", ["lung_upper_lobe_left", "lung_lower_lobe_left"], (90, 160, 255), None),
    "pulmao_d": ("Pulmao_D", "total", ["lung_upper_lobe_right", "lung_middle_lobe_right", "lung_lower_lobe_right"],
                 (60, 220, 255), None),
    "traqueia": ("Traqueia", "total", ["trachea"], (180, 255, 255), "traqueia"),
    # uma peça só, acima do coração (o coração entra na lista para dar o limite inferior)
    "grandes_vasos": ("Grandes_Vasos", "total", ["aorta", "superior_vena_cava", "brachiocephalic_trunk",
                                                 "brachiocephalic_vein_left", "brachiocephalic_vein_right"],
                      (255, 120, 60), "grandes_vasos"),
    "tireoide": ("Tireoide", "total", ["thyroid_gland"], (255, 120, 255), None),
    "encefalo": ("Encefalo", "total", ["brain"], (255, 200, 150), None),
    "mama_e": ("Mama_E", "breasts", ["breast"], (255, 190, 220), "lado_e"),
    "mama_d": ("Mama_D", "breasts", ["breast"], (255, 160, 200), "lado_d"),
    "parotida_e": ("Parotida_E", "head_glands_cavities", ["parotid_gland_left"], (0, 230, 160), None),
    "parotida_d": ("Parotida_D", "head_glands_cavities", ["parotid_gland_right"], (0, 200, 140), None),
    "submandibular_e": ("Submandibular_E", "head_glands_cavities", ["submandibular_gland_left"], (100, 230, 200), None),
    "submandibular_d": ("Submandibular_D", "head_glands_cavities", ["submandibular_gland_right"], (80, 200, 180), None),
    "olho_e": ("Olho_E", "head_glands_cavities", ["eye_left"], (120, 200, 255), None),
    "olho_d": ("Olho_D", "head_glands_cavities", ["eye_right"], (100, 180, 255), None),
    "cristalino_e": ("Cristalino_E", "head_glands_cavities", ["eye_lens_left"], (255, 255, 255), None),
    "cristalino_d": ("Cristalino_D", "head_glands_cavities", ["eye_lens_right"], (230, 230, 230), None),
    "nervo_optico_e": ("Nervo_Optico_E", "head_glands_cavities", ["optic_nerve_left"], (255, 230, 0), None),
    "nervo_optico_d": ("Nervo_Optico_D", "head_glands_cavities", ["optic_nerve_right"], (255, 210, 0), None),
    "cavidade_oral": ("Cavidade_Oral", "head_glands_cavities", ["oropharynx", "soft_palate"], (255, 140, 140), None),
    "constritores": ("Constritores_Faringe", "headneck_muscles",
                     ["superior_pharyngeal_constrictor", "middle_pharyngeal_constrictor",
                      "inferior_pharyngeal_constrictor"], (210, 140, 255), None),
    "mandibula": ("Mandibula", "craniofacial_structures", ["mandible"], (240, 240, 200), None),
}
MAX_CLASSES = 8
MAX_CLASSES_ROTULOS = 40        # no volume de rótulos a memória quase não cresce com o número de classes
_PULMOES = ["lung_upper_lobe_left", "lung_lower_lobe_left", "lung_upper_lobe_right", "lung_middle_lobe_right",
            "lung_lower_lobe_right"]
# classes de apoio (tarefa "total"): não viram estrutura; servem ao acabamento do órgão (vizinhos, caixa torácica)
APOIO = {"coracao": ["aorta", "superior_vena_cava", "atrial_appendage_left", "esophagus", "liver", "trachea", *_PULMOES],
         "grandes_vasos": ["heart", "esophagus", "trachea", "atrial_appendage_left", "liver", *_PULMOES],
         "mama_e": ["heart", "liver", "spinal_cord", *_PULMOES],
         "mama_d": ["heart", "liver", "spinal_cord", *_PULMOES]}

GRUPOS = {
    "Pelve": ["bexiga", "reto", "parede_retal", "canal_anal", "bowel_bag", "intestino_delgado", "colon", "femur_e",
              "femur_d", "prostata"],
    "Tórax e abdome": ["coracao", "grandes_vasos", "pulmao_e", "pulmao_d", "esofago", "medula", "traqueia", "mama_e", "mama_d",
                       "figado", "estomago", "rim_e", "rim_d"],
    "Cabeça e pescoço": ["parotida_e", "parotida_d", "submandibular_e", "submandibular_d", "olho_e", "olho_d",
                         "cristalino_e", "cristalino_d", "nervo_optico_e", "nervo_optico_d", "cavidade_oral",
                         "constritores", "mandibula", "tireoide", "encefalo"],
}
CABECA_FEMORAL_MM = 115.0       # das classes de fêmur, guarda os 11,5 cm superiores (cabeça, colo e trocanteres)
CANAL_ANAL_MM = 30.0            # canal anal = 3 cm inferiores do reto segmentado
PAREDE_RETAL_MM = 3.0
BOWEL_BAG_ACIMA_DO_ALVO_MM = 20.0


def executavel() -> Path | None:
    env = os.environ.get("TPS_TOTALSEG")
    if env and Path(env).exists():
        return Path(env)
    cfg = paths.home() / "ia" / "config.yaml"
    if cfg.exists():
        try:
            e = (yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}).get("executavel")
            if e and Path(e).exists():
                return Path(e)
        except Exception:  # noqa: BLE001
            pass
    for c in (paths.home() / "ia" / "venv" / "Scripts" / "TotalSegmentator.exe",
              paths.home() / "ia" / "venv" / "bin" / "TotalSegmentator"):
        if c.exists():
            return c
    w = shutil.which("TotalSegmentator")
    return Path(w) if w else None


def _arq_pref() -> Path:
    return paths.home() / "ia" / "preferencias.yaml"


def dispositivo_preferido() -> str:
    """auto (placa de vídeo NVIDIA/CUDA se a instalação tiver suporte, senão CPU) | gpu | cpu."""
    try:
        d = yaml.safe_load(_arq_pref().read_text(encoding="utf-8")) or {}
        v = str(d.get("dispositivo", "auto")).lower()
        return v if v in ("auto", "gpu", "cpu") else "auto"
    except Exception:  # noqa: BLE001
        return "auto"


def _preferencias() -> dict:
    try:
        d = yaml.safe_load(_arq_pref().read_text(encoding="utf-8")) or {}
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def mamas_regiao_preferida() -> bool:
    """Rede das mamas só na região das mamas (mais rápida, resultado um pouco diferente). Padrão: não."""
    return bool(_preferencias().get("mamas_regiao", False))


def definir_dispositivo(v: str) -> str:
    v = str(v or "auto").lower()
    if v not in ("auto", "gpu", "cpu"):
        raise ValueError("Dispositivo: auto, gpu ou cpu")
    _arq_pref().parent.mkdir(parents=True, exist_ok=True)
    _arq_pref().write_text(yaml.safe_dump({**_preferencias(), "dispositivo": v}), encoding="utf-8")
    return v


def estado() -> dict:
    exe = executavel()
    return {"disponivel": exe is not None, "executavel": str(exe) if exe else None,
            "motivo": None if exe else "Segmentação automática não instalada: menu Ferramentas > Segmentação automática de órgãos… (ou menu Iniciar > TPS > Instalar segmentação automática)",
            "orgaos": [{"id": k, "nome": ORGAOS[k][0], "grupo": g} for g, ks in GRUPOS.items() for k in ks],
            "dispositivo": dispositivo_preferido()}


def desligar_estatisticas() -> bool:
    """O TotalSegmentator, por padrão, avisa os autores a cada rodada (tarefa, versão, sistema — nada do paciente)
    em stats.totalsegmentator.com. Num programa de clínica isso fica desligado; sem internet, ainda poupa a espera
    da tentativa. Devolve True se o arquivo de configuração ficou com o envio desligado."""
    import json
    import random
    import string
    try:
        pasta = Path(os.environ["TOTALSEG_HOME_DIR"]) if os.environ.get("TOTALSEG_HOME_DIR") \
            else Path.home() / ".totalsegmentator"
        arq = pasta / "config.json"
        if arq.exists():
            cfg = json.loads(arq.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                return False
        else:
            pasta.mkdir(parents=True, exist_ok=True)
            cfg = {"totalseg_id": "totalseg_" + "".join(random.choices(string.ascii_uppercase + string.digits, k=8)),
                   "prediction_counter": 0}
        if cfg.get("send_usage_stats") is not False:
            cfg["send_usage_stats"] = False
            arq.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001  (sem permissão de escrita etc.: a segmentação roda do mesmo jeito)
        return False


class FaltaDeMemoria(RuntimeError):
    """O sistema encerrou a rede (no Linux, sinal 9): quase sempre memória."""


def _rodar(exe: Path, ent: Path, saida: Path, tarefa: str, classes: list[str], rapido: bool, tempo_max_s: int,
           dispositivo: str | None, rotulos: bool = False) -> Path:
    """rotulos=True: um único volume de rótulos (NIfTI) em vez do RTSTRUCT — bem menos memória e tempo, e todas as
    classes numa rodada só."""
    cmd = [str(exe), "-i", str(ent), "-o", str(saida)] + (["--ml"] if rotulos else ["--output_type", "dicom"]) \
        + ["--nr_thr_resamp", "1", "--nr_thr_saving", "1"]        # menos memória ao reamostrar e gravar
    if tarefa == "total":
        cmd += ["--roi_subset", *classes]
        if rapido:
            cmd.append("--fast")
    else:
        cmd += ["--task", tarefa, "--force_split"]                # alta resolução: em 3 partes (menos memória)
    if dispositivo:
        cmd += ["--device", dispositivo]
    # prioridade abaixo do normal: o TPS (e o Windows) continuam respondendo enquanto a rede roda
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) \
        if sys.platform == "win32" else 0
    kw = {"creationflags": flags} if sys.platform == "win32" else {"start_new_session": True}
    # saída em arquivo, não em pipe: se o processo principal morrer (falta de memória), os filhos do nnU-Net
    # continuam com o pipe aberto e a espera nunca terminaria
    log = saida.parent / f"{saida.stem}.log"
    with open(log, "w", encoding="utf-8", errors="replace") as fl:
        pr = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fl, stderr=subprocess.STDOUT, **kw)
        try:
            pr.wait(timeout=tempo_max_s)
        except subprocess.TimeoutExpired:
            _matar_arvore(pr)                   # o nnU-Net abre processos filhos: não deixar órfãos
            raise RuntimeError(f"Segmentação automática ({tarefa}) passou de {tempo_max_s // 60} min e foi interrompido")
        finally:
            _matar_arvore(pr)                   # filhos que sobraram depois de o principal sair
    try:
        err = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        err = ""
    out = ""
    if pr.returncode is not None and pr.returncode < 0:
        raise FaltaDeMemoria(f"Segmentação automática ({tarefa}) foi encerrada pelo sistema (sinal {-pr.returncode}): "
                           "provável falta de memória — feche outros programas ou segmente menos órgãos por vez")
    if pr.returncode != 0 and any(m in err for m in ("MemoryError", "not enough memory", "DefaultCPUAllocator",
                                                      "Unable to allocate", "paging file")):
        raise FaltaDeMemoria(f"Segmentação automática ({tarefa}) parou por falta de memória — feche outros "
                             "programas ou segmente menos órgãos por vez")
    if rotulos:
        rs = saida if saida.exists() else next(iter(sorted(saida.parent.glob(saida.name.split(".")[0] + "*.nii*"))), None)
    else:
        rs = next(iter(sorted(saida.rglob("*.dcm"))), None) if saida.is_dir() else (saida if saida.exists() else None)
    if pr.returncode != 0 and "torch.jit" in err and "interface" in err:
        raise RuntimeError("A segmentação automática instalada não abre: o PyTorch é mais novo do que a rede aceita. "
                           "Reinstale em Ferramentas > Segmentação automática de órgãos… > Instalar (a instalação "
                           "nova ajusta as versões)")
    if pr.returncode != 0 or rs is None:
        raise RuntimeError(f"Segmentação automática ({tarefa}) falhou: " + (err or out or "")[-800:])
    return rs


def gravar_nifti(arq: Path, hu, x, y, z) -> None:
    """Grava o volume [nz, ny, nx] (HU) como NIfTI-1 int16, com a posição do paciente (x, y, z em mm, DICOM/LPS,
    eixos uniformes e crescentes). É a entrada do TotalSegmentator quando o TPS manda o volume já recortado."""
    import gzip
    import struct

    import numpy as np
    nz, ny, nx = hu.shape
    dx, dy, dz = float(x[1] - x[0]), float(y[1] - y[0]), float(z[1] - z[0])
    h = bytearray(352)
    struct.pack_into("<i", h, 0, 348)
    struct.pack_into("<8h", h, 40, 3, nx, ny, nz, 1, 1, 1, 1)
    struct.pack_into("<h", h, 70, 4)                    # int16
    struct.pack_into("<h", h, 72, 16)
    struct.pack_into("<8f", h, 76, 1.0, dx, dy, dz, 0.0, 0.0, 0.0, 0.0)
    struct.pack_into("<f", h, 108, 352.0)
    struct.pack_into("<f", h, 112, 1.0)                 # escala 1, sem deslocamento
    h[123] = 2                                          # unidades: mm
    struct.pack_into("<2h", h, 252, 1, 1)               # qform e sform válidos
    # NIfTI é RAS e o DICOM é LPS: x e y trocam de sinal (giro de 180° em torno de z → quaternion (0, 0, 1))
    struct.pack_into("<6f", h, 256, 0.0, 0.0, 1.0, -float(x[0]), -float(y[0]), float(z[0]))
    struct.pack_into("<4f", h, 280, -dx, 0.0, 0.0, -float(x[0]))
    struct.pack_into("<4f", h, 296, 0.0, -dy, 0.0, -float(y[0]))
    struct.pack_into("<4f", h, 312, 0.0, 0.0, dz, float(z[0]))
    h[344:348] = b"n+1\0"
    dados = np.ascontiguousarray(np.clip(np.rint(hu), -32768, 32767).astype("<i2")).tobytes()
    with gzip.open(arq, "wb", compresslevel=1) as f:
        f.write(bytes(h))
        f.write(dados)


def recorte_do_corpo(hu, x, y, corpo=None, margem_mm: float = 20.0):
    """Fatias (em y e x) da caixa do paciente com margem: tira o ar em volta, que a rede percorreria à toa."""
    import numpy as np
    m = corpo if corpo is not None and corpo.shape == hu.shape and corpo.any() else (hu > -300)
    jj = np.nonzero(m.any(axis=(0, 2)))[0]
    ii = np.nonzero(m.any(axis=(0, 1)))[0]
    if not len(jj) or not len(ii):
        return slice(0, hu.shape[1]), slice(0, hu.shape[2])
    mj = int(round(margem_mm / abs(float(y[1] - y[0]))))
    mi = int(round(margem_mm / abs(float(x[1] - x[0]))))
    return (slice(max(jj[0] - mj, 0), min(jj[-1] + mj + 1, hu.shape[1])),
            slice(max(ii[0] - mi, 0), min(ii[-1] + mi + 1, hu.shape[2])))


def caixa_das_mamas(pulmoes_xyz, x, y, z, recorte_corpo, lateral_mm: float = 130.0, acima_mm: float = 60.0,
                    abaixo_mm: float = 45.0, atras_mm: float = 50.0):
    """Fatias (z, y, x) da região das mamas, a partir dos pontos dos contornos dos pulmões: em z, a altura dos
    pulmões com folga (6 cm acima do ápice: a rede marca até a região infraclavicular); em x, a largura dos pulmões
    mais 13 cm de cada lado (a mama deitada cai para o lado); em y, da pele anterior até 5 cm atrás do meio dos
    pulmões (paciente em decúbito dorsal: anterior = y menor).

    Medido num caso (2 núcleos): a rede das mamas cai de 294 s para 194 s, mas a mama acabada fica a Dice 0,98 e
    0,96 da obtida com a TC inteira (com o recorte só na caixa do paciente: 0,99 e 0,98) — a rede não responde
    igual quando a caixa muda. Como o acabamento da mama foi calibrado contra contorno manual com a TC inteira,
    este recorte é opcional (`mamas_regiao: true` em <pasta de dados>/ia/preferencias.yaml)."""
    import numpy as np
    sj, si = recorte_corpo
    p = np.asarray(pulmoes_xyz, float)
    if len(p) < 10:
        return None
    x0, x1 = p[:, 0].min() - lateral_mm, p[:, 0].max() + lateral_mm
    z0, z1 = p[:, 2].min() - abaixo_mm, p[:, 2].max() + acima_mm
    ymeio = 0.5 * (p[:, 1].min() + p[:, 1].max()) + atras_mm
    ii = np.nonzero((x >= x0) & (x <= x1))[0]
    kk = np.nonzero((z >= z0) & (z <= z1))[0]
    jj = np.nonzero(y <= ymeio)[0]
    if len(ii) < 32 or len(kk) < 8 or len(jj) < 32:
        return None
    i0, i1 = max(ii[0], si.start), min(ii[-1] + 1, si.stop)
    j0, j1 = max(jj[0], sj.start), min(jj[-1] + 1, sj.stop)
    if i1 - i0 < 32 or j1 - j0 < 32:
        return None
    return slice(kk[0], kk[-1] + 1), slice(j0, j1), slice(i0, i1)


def segmentar(arquivos_ct: list[Path], orgaos: list[str], rapido: bool = True, tempo_max_s: int = 1800,
              dispositivo: str | None = None, volume: tuple | None = None, corpo=None) -> dict[str, list]:
    """Roda o TotalSegmentator (uma vez por tarefa) e devolve {classe: [polígonos Nx3 em mm]}.

    volume=(hu [nz, ny, nx], x, y, z): o TPS entrega o volume já lido, recortado na caixa do paciente (corpo, se
    dado), e recebe um volume de rótulos — é o caminho rápido. Sem volume, ou se a versão instalada não devolver a
    tabela de rótulos, vale o caminho por DICOM/RTSTRUCT."""
    from tps.dicom_io.rtstruct import read_rtstruct
    from tps.importacao.rtplan import ler_dicom
    exe = executavel()
    if exe is None:
        raise RuntimeError("Segmentação automática não está instalada neste computador")
    desconhecidos = [o for o in orgaos if o not in ORGAOS]
    if desconhecidos:
        raise ValueError(f"Órgãos desconhecidos: {', '.join(desconhecidos)}")
    if dispositivo is None:
        pref = dispositivo_preferido()
        dispositivo = None if pref == "auto" else pref
    tarefas: dict[str, set] = {}
    for o in orgaos:
        tarefas.setdefault(ORGAOS[o][1], set()).update(ORGAOS[o][2])
        if APOIO.get(o):
            tarefas.setdefault("total", set()).update(APOIO[o])
    desligar_estatisticas()
    tmp = Path(tempfile.mkdtemp(prefix="tps_ia_"))
    try:
        ent = tmp / "ct"
        feito = {"dicom": False}

        def entrada_dicom() -> Path:
            if not feito["dicom"]:
                ent.mkdir()
                for k, f in enumerate(arquivos_ct):     # regrava com preâmbulo e File Meta (o Monaco grava sem)
                    d = ler_dicom(f)
                    fm = d.file_meta
                    fm.MediaStorageSOPClassUID = d.SOPClassUID
                    fm.MediaStorageSOPInstanceUID = d.SOPInstanceUID
                    d.save_as(ent / f"CT{k:04d}.dcm", enforce_file_format=True)
                feito["dicom"] = True
            return ent

        ent_rot = None
        if volume is not None:
            from tps import raster as _R
            hu, vx, vy, vz = volume
            if len(vz) > 1 and _R.uniforme(vx) and _R.uniforme(vy) and _R.uniforme(vz):
                sj, si = recorte_do_corpo(hu, vx, vy, corpo)
                ent_rot = tmp / "ct.nii.gz"
                gravar_nifti(ent_rot, hu[:, sj, si], vx[si], vy[sj], vz)
        out: dict[str, list] = {}

        def entrada_da_tarefa(tarefa: str) -> Path:
            """A rede das mamas é de alta resolução e, na CPU, é de longe a etapa mais demorada. Com a preferência
            `mamas_regiao` ligada, recebe só a região onde a mama pode estar (parte anterior do tórax, na altura
            dos pulmões): 1,5× mais rápida, mas a mama acabada muda um pouco (ver `caixa_das_mamas`); por isso vem
            desligada."""
            if ent_rot is None:
                return entrada_dicom()
            if tarefa != "breasts" or not mamas_regiao_preferida():
                return ent_rot
            import numpy as np
            pts = [np.concatenate(out[c]) for c in _PULMOES if out.get(c)]
            if not pts:
                return ent_rot
            p = np.concatenate(pts)
            caixa = caixa_das_mamas(p, vx, vy, vz, (sj, si))
            if caixa is None:
                return ent_rot
            sk, sj2, si2 = caixa
            arq = tmp / "ct_mamas.nii.gz"
            gravar_nifti(arq, hu[sk, sj2, si2], vx[si2], vy[sj2], vz[sk])
            return arq

        tarefas = dict(sorted(tarefas.items(), key=lambda kv: kv[0] != "total"))     # "total" primeiro
        for tarefa, classes in tarefas.items():
            todas = sorted(classes)
            # a memória do "total" cresce com o número de classes pedidas: em grupos de MAX_CLASSES
            grupos = ([todas[i:i + MAX_CLASSES] for i in range(0, len(todas), MAX_CLASSES)] if tarefa == "total"
                      else [todas])
            # caminho rápido: volume de rótulos, todas as classes da tarefa de uma vez (até MAX_CLASSES_ROTULOS)
            pendentes = list(todas)
            try:
                lotes = [todas[i:i + MAX_CLASSES_ROTULOS] for i in range(0, len(todas), MAX_CLASSES_ROTULOS)]
                parcial: dict[str, list] = {}
                n = 0
                while lotes:
                    lote = lotes.pop(0)
                    n += 1
                    try:
                        arq = _rodar(exe, entrada_da_tarefa(tarefa), tmp / f"{tarefa}_r{n}.nii.gz", tarefa, lote,
                                     rapido, tempo_max_s, dispositivo, rotulos=True)
                    except FaltaDeMemoria:
                        if tarefa != "total" or len(lote) <= MAX_CLASSES:
                            raise
                        # computador com pouca memória livre: repete em grupos menores (mais rodadas, menos pico)
                        lotes = [lote[i:i + MAX_CLASSES] for i in range(0, len(lote), MAX_CLASSES)] + lotes
                        continue
                    for nome, cont in contornos_de_rotulos(arq, lote).items():
                        parcial.setdefault(nome, []).extend(cont)
                for nome, cont in parcial.items():
                    out.setdefault(nome, []).extend(cont)
                pendentes = []
            except FormatoDeRotulos:
                pass                                      # versão que não grava a tabela de rótulos: caminho antigo
            if not pendentes:
                continue
            for n, grupo in enumerate(grupos):
                rs = _rodar(exe, entrada_dicom(), tmp / f"{tarefa}{n}.dcm", tarefa, grupo, rapido, tempo_max_s,
                            dispositivo)
                for st in read_rtstruct(rs):
                    if st.name in grupo:
                        out.setdefault(st.name, []).extend(st.contours)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class FormatoDeRotulos(RuntimeError):
    """O volume de rótulos não pôde ser lido (sem tabela de nomes, orientação oblíqua…): usa-se o RTSTRUCT."""


def ler_rotulos(arq: Path):
    """Lê o NIfTI de rótulos do TotalSegmentator sem depender de biblioteca: devolve (vol [nz, ny, nx] com x, y, z
    crescentes no referencial DICOM do paciente, xs, ys, zs em mm, {número: nome da classe})."""
    import gzip
    import re
    import struct

    import numpy as np
    bruto = Path(arq).read_bytes()
    if bruto[:2] == b"\x1f\x8b":
        bruto = gzip.decompress(bruto)
    if len(bruto) < 352 or struct.unpack("<i", bruto[:4])[0] != 348:
        raise FormatoDeRotulos("não é NIfTI-1 (little-endian)")
    dim = struct.unpack("<8h", bruto[40:56])
    tipo, = struct.unpack("<h", bruto[70:72])
    desloc = int(struct.unpack("<f", bruto[108:112])[0])
    sform, = struct.unpack("<h", bruto[254:256])
    if dim[0] < 3 or sform <= 0:
        raise FormatoDeRotulos("NIfTI sem matriz de posição (sform)")
    A = np.array([struct.unpack("<4f", bruto[280 + 16 * k:296 + 16 * k]) for k in range(3)], float)
    R = A[:, :3]
    fora = R - np.diag(np.diag(R))
    if np.abs(fora).max() > 1e-3 * np.abs(np.diag(R)).min():
        raise FormatoDeRotulos("volume de rótulos com orientação oblíqua")
    tipos = {2: np.uint8, 4: np.int16, 8: np.int32, 256: np.int8, 512: np.uint16, 768: np.uint32}
    if tipo not in tipos:
        raise FormatoDeRotulos(f"tipo de dado {tipo} inesperado no volume de rótulos")
    nx, ny, nz = dim[1:4]
    n = nx * ny * nz
    vol = np.frombuffer(bruto, dtype=np.dtype(tipos[tipo]).newbyteorder("<"), count=n, offset=desloc)
    vol = vol.reshape((nz, ny, nx))                    # NIfTI: i varia mais rápido
    # NIfTI é RAS (x para a esquerda do paciente negativo); DICOM é LPS: x e y trocam de sinal
    eixos = []
    for k, (num, sinal) in enumerate(((nx, -1.0), (ny, -1.0), (nz, 1.0))):
        c = sinal * (A[k, 3] + A[k, k] * np.arange(num))
        eixos.append(c)
    xs, ys, zs = eixos
    if xs[-1] < xs[0]:
        vol, xs = vol[:, :, ::-1], xs[::-1]
    if ys[-1] < ys[0]:
        vol, ys = vol[:, ::-1, :], ys[::-1]
    if zs[-1] < zs[0]:
        vol, zs = vol[::-1], zs[::-1]
    nomes = {}
    if bruto[348] != 0 and desloc > 352:               # extensões do cabeçalho: a tabela de rótulos vem em XML
        txt = bruto[352:desloc].decode("utf-8", errors="replace")
        for m in re.finditer(r'<Label\s+Key="(\d+)"[^>]*>\s*<!\[CDATA\[(.*?)\]\]>', txt):
            nomes[int(m.group(1))] = m.group(2).strip()
    if not nomes:
        raise FormatoDeRotulos("volume de rótulos sem a tabela de nomes")
    return np.ascontiguousarray(vol), xs, ys, zs, nomes


def contornos_de_rotulos(arq: Path, classes: list[str]) -> dict[str, list]:
    """{classe: [polígonos Nx3 em mm]} a partir do volume de rótulos, corte a corte (só na caixa de cada órgão)."""
    import numpy as np

    from tps.planejamento.contorno import poligonos_de_mascara
    vol, xs, ys, zs, nomes = ler_rotulos(arq)
    out: dict[str, list] = {}
    for num, nome in nomes.items():
        if nome not in classes:
            continue
        m = vol == num
        if not m.any():
            continue
        kk = np.nonzero(m.any(axis=(1, 2)))[0]
        jj = np.nonzero(m.any(axis=(0, 2)))[0]
        ii = np.nonzero(m.any(axis=(0, 1)))[0]
        j0, j1 = max(jj[0] - 1, 0), min(jj[-1] + 2, m.shape[1])
        i0, i1 = max(ii[0] - 1, 0), min(ii[-1] + 2, m.shape[2])
        if j1 - j0 < 2 or i1 - i0 < 2:
            continue
        cont = []
        for k in range(kk[0], kk[-1] + 1):
            cont += poligonos_de_mascara(m[k, j0:j1, i0:i1], xs[i0:i1], ys[j0:j1], float(zs[k]))
        if cont:
            out[nome] = cont
    return out


def _matar_arvore(pr):
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pr.pid)], stdin=subprocess.DEVNULL, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            import signal
            os.killpg(pr.pid, signal.SIGKILL)       # sessão própria: o grupo tem o pid do principal
    except Exception:  # noqa: BLE001
        pr.kill()
