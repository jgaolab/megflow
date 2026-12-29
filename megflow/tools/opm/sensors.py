"""Resolve physical sensor tags for explicitly requested OPM processing."""
import json
import re
import warnings
from pathlib import Path

import mne
import numpy as np
from mne.io.constants import FIFF

from .geometry import validate_geometry


_POINT = FIFF.FIFFV_COIL_POINT_MAGNETOMETER
_DEFAULT_MAG = FIFF.FIFFV_COIL_VV_MAG_T3
_NATIVE = {_POINT, FIFF.FIFFV_COIL_QUSPIN_ZFOPM_MAG, FIFF.FIFFV_COIL_QUSPIN_ZFOPM_MAG2,
           FIFF.FIFFV_COIL_FIELDLINE_OPM_MAG_GEN1, FIFF.FIFFV_COIL_KERNEL_OPM_MAG_GEN1}
_OPM = re.compile(r"\b(?:quanmag|quspin|fieldline|qzfm|opm|optically[ -]pumped magnetometers?)\b", re.I)
_SQUID = re.compile(
    r"\b(?:squid|neuromag|vectorview|elekta|megin|triux|ctf|kit|yokogawa|magnes|bti)(?=\d|\b)", re.I)
_NEGATED = re.compile(r"\b(?:no|not|non)[ -]+", re.I)


def _device_evidence(raw, count):
    """Use instrument metadata, never participant, path, channel or config labels."""
    device = raw.info.get("device_info") or {}
    header = [raw.info.get("manufacturer"), raw.info.get("device_name"),
              device.get("type"), device.get("model")]
    meta = {}
    filename = raw.filenames[0] if raw.filenames else None
    if filename:
        path = Path(re.sub(r"(?i)\.fif(?:\.gz)?$", ".json", str(filename)))
        if path == Path(filename):
            raise ValueError("Automatic coil type 3024 handling requires an original FIF.")
        if path.is_file():
            try:
                meta = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot verify coil type 3024: invalid {path.name}.") from exc
            if not isinstance(meta, dict) or meta.get("MEGChannelCount", count) != count:
                raise ValueError(f"Cannot verify coil type 3024: inconsistent {path.name}.")
    sidecar = [meta.get("Manufacturer"), meta.get("ManufacturersModelName")]
    evidence = {}
    for source, fields in (("fif", header), ("sidecar", sidecar)):
        for value in fields:
            if not isinstance(value, str):
                continue
            value = value.replace("_", " ")
            if _SQUID.search(value):
                raise ValueError("Coil type 3024 with SQUID metadata cannot be treated as OPM.")
            match = _OPM.search(value)
            if match:
                if _NEGATED.search(value):
                    raise ValueError("Coil type 3024 has ambiguous OPM device metadata.")
                evidence[source] = match.group()
    if not evidence:
        raise ValueError("Coil type 3024 denotes Vectorview, not necessarily OPM. Verify the "
                         "FIF device type or Manufacturer/ManufacturersModelName in the "
                         "matching MEG JSON before enabling HFC/AMM.")
    return evidence


def resolve_coils(raw, picks):
    """Validate a 3024-only export before changing the selected channels in memory."""
    chs = [raw.info["chs"][i] for i in picks]
    coils = sorted({int(ch["coil_type"]) for ch in chs})
    if set(coils) <= _NATIVE:
        return dict(original=coils, effective=coils, corrected=False, source="native")
    if coils != [_DEFAULT_MAG]:
        raise ValueError(f"Expected OPM sensors, got coil types {coils}; "
                         "for mixed arrays set explicit OPM picks.")
    mags = mne.pick_types(raw.info, meg="mag", ref_meg=False, exclude=[])
    all_meg = mne.pick_types(raw.info, meg=True, ref_meg=True, exclude=[])
    if (len(mags) != len(all_meg) or raw.info.get("proc_history")
            or raw.info.get("kit_system_id") is not None
            or any(raw.info["chs"][i]["coil_type"] != _DEFAULT_MAG for i in mags)):
        raise ValueError("Cannot reinterpret 3024 on mixed or previously processed MEG arrays.")
    evidence = _device_evidence(raw, len(mags))
    loc = np.array([ch["loc"] for ch in chs])
    validate_geometry(loc[:, :3], loc[:, 9:12])
    warnings.warn(f"OPM device metadata ({', '.join(evidence.values())}): treating coil type "
                  f"3024 as point magnetometers (2000) for {len(chs)} selected channels. "
                  "Verify the sensor model before source imaging.", RuntimeWarning, stacklevel=2)
    for ch in chs:
        ch["coil_type"] = _POINT
    return dict(original=coils, effective=[int(_POINT)], corrected=True,
                source="+".join(evidence), evidence=evidence, corrected_count=len(chs))
