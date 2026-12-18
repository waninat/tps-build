"""Leitura de série de CT DICOM para um volume 3D. SRS-IMG-001.

- Aceita arquivos sem preâmbulo DICOM (como os guardados pelo Monaco em DCMData/).
- Ordena por posição ao longo da normal do corte; exige espaçamento uniforme.
- Volume em HU, índices [z, y, x]; coordenadas do paciente (DICOM) em mm.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pydicom

CT_SOP = "1.2.840.10008.5.1.4.1.1.2"


@dataclass
class CTVolume:
    hu: np.ndarray            # [nz, ny, nx] float32
    origin: np.ndarray        # posição (x, y, z) do centro do voxel [0,0,0], mm
    spacing: np.ndarray       # (dx, dy, dz) mm
    frame_of_reference: str
    patient_position: str
    description: str = ""
    avisos: list = field(default_factory=list)      # o que foi deixado de fora na leitura (localizador, outra série…)

    @property
    def shape(self) -> tuple[int, int, int]:
        return self.hu.shape

    def axes(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        nz, ny, nx = self.hu.shape
        x = self.origin[0] + np.arange(nx) * self.spacing[0]
        y = self.origin[1] + np.arange(ny) * self.spacing[1]
        z = self.origin[2] + np.arange(nz) * self.spacing[2]
        return x, y, z


def read_ct_series(folder: str | Path, pattern: str = "*") -> CTVolume:
    files = [p for p in Path(folder).glob(pattern) if p.is_file()]
    slices = []
    for p in files:
        try:
            ds = pydicom.dcmread(str(p), force=True)
        except Exception:
            continue
        if str(getattr(ds, "SOPClassUID", "")) != CT_SOP and getattr(ds, "Modality", "") != "CT":
            continue
        slices.append(ds)
    if not slices:
        raise ValueError(f"Nenhum corte de CT em {folder}")

    avisos: list[str] = []
    slices = _so_a_serie_axial(slices, avisos)
    iop = np.asarray(slices[0].ImageOrientationPatient, float)
    if not np.allclose(iop, [1, 0, 0, 0, 1, 0], atol=1e-4):
        raise NotImplementedError(f"Orientação de imagem não axial/HFS-like: {iop}")
    normal = np.cross(iop[:3], iop[3:])
    slices.sort(key=lambda d: float(np.dot(normal, np.asarray(d.ImagePositionPatient, float))))
    z = np.array([float(np.dot(normal, d.ImagePositionPatient)) for d in slices])
    dz = np.diff(z)
    if len(z) > 3 and (np.ptp(dz) > 0.01 or np.any(dz <= 0)):
        # imagens soltas na mesma série (posição repetida, corte de outra reconstrução, imagem de referência do
        # tomógrafo): fica o maior trecho contínuo de espaçamento uniforme. Buraco múltiplo do passo NÃO é isso —
        # são cortes faltando, e a série é recusada logo abaixo.
        passo = float(np.median(dz[dz > 1e-3])) if np.any(dz > 1e-3) else 0.0
        multiplo = passo > 0 and np.all(dz > 1e-3) and np.all(np.abs(dz / passo - np.round(dz / passo)) < 0.05)
        if passo > 0 and not multiplo:
            ok = np.abs(dz - passo) <= 0.01
            melhor, ini = (0, 0), None
            for k, v in enumerate(list(ok) + [False]):
                if v and ini is None:
                    ini = k
                if not v and ini is not None:
                    if k - ini > melhor[1] - melhor[0]:
                        melhor = (ini, k)
                    ini = None
            a, b = melhor                                  # cortes a..b (b incluído) formam o trecho
            fora = len(slices) - (b - a + 1)
            if b > a and fora <= max(3, 0.1 * len(slices)):
                avisos.append(f"{fora} imagem(ns) da série fora do volume (posição repetida ou isolada) ficaram de fora "
                              f"da leitura; o volume tem {b - a + 1} cortes de {passo:g} mm")
                slices = slices[a:b + 1]
                z = z[a:b + 1]
                dz = np.diff(z)
    if len(z) > 1 and (np.ptp(dz) > 0.01 or np.any(dz <= 0)):
        passo = float(np.median(dz))
        if passo > 0 and np.all(dz > 0) and np.all(np.abs(dz / passo - np.round(dz / passo)) < 0.05):
            k = int(np.argmax(dz))                       # múltiplos do passo: são cortes faltando (cópia incompleta)
            n = int(np.round(dz / passo).sum() - len(dz))
            raise ValueError(f"TC incompleta: faltam {n} corte(s) na série (por exemplo entre z = {z[k]:g} e "
                             f"{z[k + 1]:g} mm; cortes de {passo:g} mm). Copie a série inteira de novo")
        raise ValueError(f"Espaçamento entre cortes não uniforme: {np.unique(np.round(dz, 3))}")

    frs = {str(getattr(d, "FrameOfReferenceUID", "")) for d in slices}
    if len(frs) > 1:
        raise ValueError("Cortes com FrameOfReferenceUID diferentes")

    ref = slices[0]
    vol = np.empty((len(slices), int(ref.Rows), int(ref.Columns)), np.float32)
    for k, d in enumerate(slices):
        if not hasattr(d, "file_meta") or "TransferSyntaxUID" not in d.file_meta:
            d.file_meta = pydicom.dataset.FileMetaDataset()
            d.file_meta.TransferSyntaxUID = pydicom.uid.ImplicitVRLittleEndian
        arr = d.pixel_array.astype(np.float32)
        vol[k] = arr * float(getattr(d, "RescaleSlope", 1)) + float(getattr(d, "RescaleIntercept", 0))

    ps = [float(v) for v in ref.PixelSpacing]          # (linha, coluna) = (dy, dx)
    return CTVolume(
        hu=vol,
        origin=np.asarray(ref.ImagePositionPatient, float),
        spacing=np.array([ps[1], ps[0], dz[0] if len(dz) else float(ref.SliceThickness)]),
        frame_of_reference=frs.pop(),
        patient_position=str(getattr(ref, "PatientPosition", "")),
        description=f"{getattr(ref, 'Manufacturer', '')} {getattr(ref, 'ManufacturerModelName', '')}".strip(),
        avisos=avisos,
    )


def e_corte_axial(d) -> bool:
    """Corte axial de TC (não o localizador nem uma reformatação coronal/sagital que o tomógrafo põe na mesma série)."""
    if getattr(d, "Modality", "") != "CT" and str(getattr(d, "SOPClassUID", "")) != CT_SOP:
        return False
    tipo = [str(t).upper() for t in (getattr(d, "ImageType", None) or [])]
    if "LOCALIZER" in tipo or "SCOUT" in tipo:
        return False
    iop = getattr(d, "ImageOrientationPatient", None)
    if iop is None:
        return True
    try:
        return bool(np.allclose(np.asarray(iop, float), [1, 0, 0, 0, 1, 0], atol=1e-3))
    except Exception:  # noqa: BLE001
        return False


def _so_a_serie_axial(slices: list, avisos: list) -> list:
    """Direto do tomógrafo a pasta traz mais do que a série de planejamento: o localizador (topograma), relatórios de
    dose e, às vezes, outras reconstruções. Ficam só os cortes axiais da maior série; o resto é citado nos avisos."""
    def localizador(d) -> bool:
        tipo = [str(t).upper() for t in (getattr(d, "ImageType", None) or [])]
        return "LOCALIZER" in tipo or "SCOUT" in tipo

    def axial(d) -> bool:
        try:
            return bool(np.allclose(np.asarray(d.ImageOrientationPatient, float), [1, 0, 0, 0, 1, 0], atol=1e-3))
        except Exception:  # noqa: BLE001
            return False
    uteis = [d for d in slices if not localizador(d) and hasattr(d, "ImagePositionPatient") and axial(d)]
    if not uteis:
        return slices                                      # nada axial: o erro de orientação aparece adiante
    if len(uteis) < len(slices):
        avisos.append(f"{len(slices) - len(uteis)} imagem(ns) que não são cortes axiais (localizador, reformatações) "
                      "ficaram de fora da leitura")
    series: dict[str, list] = {}
    for d in uteis:
        series.setdefault(str(getattr(d, "SeriesInstanceUID", "")), []).append(d)
    if len(series) > 1:
        maior = max(series.values(), key=len)
        outras = sorted((len(v) for v in series.values() if v is not maior), reverse=True)
        avisos.append(f"A pasta tem {len(series)} séries de TC: foi lida a maior ({len(maior)} cortes"
                      f"{', ' + str(getattr(maior[0], 'SeriesDescription', '') or '').strip() if getattr(maior[0], 'SeriesDescription', '') else ''}); "
                      f"as outras ({', '.join(str(n) for n in outras)} cortes) ficaram de fora — se não era essa, "
                      "deixe só a série de planejamento na pasta")
        return maior
    return uteis


MARCA_ESTENDIDO = "TPS: corte estendido (copia do corte da extremidade)"


def estender_serie(folder: str | Path, pes: int = 0, cabeca: int = 0) -> list[Path]:
    """Acrescenta cortes à série axial da pasta, repetindo o último corte de cada extremidade (pés = z menor,
    cabeça = z maior, paciente HFS), no mesmo passo e na mesma grade. Os cortes novos são DICOM como os outros, com
    UID próprio e a marca em ImageComments; os originais não mudam. Devolve os arquivos criados."""
    import copy

    from pydicom.uid import generate_uid
    folder = Path(folder)
    lidos = []
    for p in sorted(q for q in folder.iterdir() if q.is_file()):
        try:
            ds = pydicom.dcmread(str(p), force=True)
        except Exception:
            continue
        if e_corte_axial(ds) and hasattr(ds, "ImagePositionPatient") and hasattr(ds, "PixelData"):
            ds.filename = str(p)
            lidos.append(ds)
    if not lidos:
        raise ValueError(f"Nenhum corte de CT em {folder}")
    lidos = _so_a_serie_axial(lidos, [])
    lidos.sort(key=lambda d: float(d.ImagePositionPatient[2]))
    z = np.array([float(d.ImagePositionPatient[2]) for d in lidos])
    if len(z) < 2:
        raise ValueError("Série com um corte só: não há passo para estender")
    dz = float(np.median(np.diff(z)))
    num = max(int(getattr(d, "InstanceNumber", 0) or 0) for d in lidos)
    criados = []
    for base, n, sinal in ((lidos[0], int(pes), -1.0), (lidos[-1], int(cabeca), +1.0)):
        ipp0 = [float(v) for v in base.ImagePositionPatient]
        for k in range(1, n + 1):
            ds = copy.deepcopy(base)
            uid = generate_uid()
            ds.SOPInstanceUID = uid
            if getattr(ds, "file_meta", None) is not None and "MediaStorageSOPInstanceUID" in ds.file_meta:
                ds.file_meta.MediaStorageSOPInstanceUID = uid
            zk = ipp0[2] + sinal * k * dz
            ds.ImagePositionPatient = [ipp0[0], ipp0[1], round(zk, 4)]
            if "SliceLocation" in ds:
                ds.SliceLocation = round(float(base.SliceLocation) + sinal * k * dz, 4)
            num += 1
            ds.InstanceNumber = num
            ds.ImageComments = MARCA_ESTENDIDO
            destino = folder / f"CT_estendido_{uid}.dcm"
            ds.save_as(str(destino))
            criados.append(destino)
    return criados
