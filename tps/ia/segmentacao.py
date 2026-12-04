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


def definir_dispositivo(v: str) -> str:
    v = str(v or "auto").lower()
    if v not in ("auto", "gpu", "cpu"):
        raise ValueError("Dispositivo: auto, gpu ou cpu")
    _arq_pref().parent.mkdir(parents=True, exist_ok=True)
    _arq_pref().write_text(yaml.safe_dump({"dispositivo": v}), encoding="utf-8")
    return v


def estado() -> dict:
    exe = executavel()
    return {"disponivel": exe is not None, "executavel": str(exe) if exe else None,
            "motivo": None if exe else "Segmentação automática não instalada: menu Ferramentas > Segmentação automática de órgãos… (ou menu Iniciar > TPS > Instalar segmentação automática)",
            "orgaos": [{"id": k, "nome": ORGAOS[k][0], "grupo": g} for g, ks in GRUPOS.items() for k in ks],
            "dispositivo": dispositivo_preferido()}


def _rodar(exe: Path, ent: Path, saida: Path, tarefa: str, classes: list[str], rapido: bool, tempo_max_s: int,
           dispositivo: str | None) -> Path:
    cmd = [str(exe), "-i", str(ent), "-o", str(saida), "--output_type", "dicom",
           "--nr_thr_resamp", "1", "--nr_thr_saving", "1"]        # menos memória ao reamostrar e gravar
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
        raise RuntimeError(f"Segmentação automática ({tarefa}) foi encerrada pelo sistema (sinal {-pr.returncode}): "
                           "provável falta de memória — feche outros programas ou segmente menos órgãos por vez")
    rs = next(iter(sorted(saida.rglob("*.dcm"))), None) if saida.is_dir() else (saida if saida.exists() else None)
    if pr.returncode != 0 or rs is None:
        raise RuntimeError(f"Segmentação automática ({tarefa}) falhou: " + (err or out or "")[-800:])
    return rs


def segmentar(arquivos_ct: list[Path], orgaos: list[str], rapido: bool = True, tempo_max_s: int = 1800,
              dispositivo: str | None = None) -> dict[str, list]:
    """Roda o TotalSegmentator (uma vez por tarefa) e devolve {classe: [polígonos Nx3 em mm]}."""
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
    tmp = Path(tempfile.mkdtemp(prefix="tps_ia_"))
    try:
        ent = tmp / "ct"
        ent.mkdir()
        for k, f in enumerate(arquivos_ct):         # regrava com preâmbulo e File Meta (o Monaco grava sem)
            d = ler_dicom(f)
            fm = d.file_meta
            fm.MediaStorageSOPClassUID = d.SOPClassUID
            fm.MediaStorageSOPInstanceUID = d.SOPInstanceUID
            d.save_as(ent / f"CT{k:04d}.dcm", enforce_file_format=True)
        out: dict[str, list] = {}
        for tarefa, classes in tarefas.items():
            todas = sorted(classes)
            # a memória do "total" cresce com o número de classes pedidas: em grupos de MAX_CLASSES
            grupos = ([todas[i:i + MAX_CLASSES] for i in range(0, len(todas), MAX_CLASSES)] if tarefa == "total"
                      else [todas])
            for n, grupo in enumerate(grupos):
                rs = _rodar(exe, ent, tmp / f"{tarefa}{n}.dcm", tarefa, grupo, rapido, tempo_max_s, dispositivo)
                for st in read_rtstruct(rs):
                    if st.name in grupo:
                        out.setdefault(st.name, []).extend(st.contours)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
