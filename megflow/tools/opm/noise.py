"""Noise inputs in the fitted physical OPM basis, without refitting spatial filters."""
from pathlib import Path

import mne
import numpy as np

from epochs_preproc import prepare_analysis_raw
from .model import marker
from .sensors import resolve_coils
from .source import _check_sensors
from .stage import _filter, _number


def projected_ad_hoc(model, kwargs):
    """Push a physical diagonal covariance through A = S @ Pin."""
    std = kwargs.get("std")
    if isinstance(std, dict):
        std = std.get("mag")
    if std is not None and (not _number(std) or std <= 0):
        raise ValueError("OPM make_ad_hoc_cov.std.mag must be positive and finite.")
    cov = mne.make_ad_hoc_cov(model.info, **kwargs)
    if (not cov["diag"] or cov.ch_names != model.info.ch_names
            or not np.isfinite(cov.data).all() or np.any(cov.data <= 0)):
        raise ValueError("OPM requires positive finite physical magnetometer variances.")
    a = model.operator
    projected = (a * cov.data) @ a.T
    return mne.Covariance((projected + projected.T) / 2, model.channels, [], [], nfree=0)


def _align_room(raw, model):
    names = model.info.ch_names
    bad = set(names).intersection(raw.info["bads"])
    missing = set(names).difference(raw.ch_names)
    if marker(raw) or any(set(names).intersection(p["data"]["col_names"])
                          for p in raw.info["projs"]):
        raise ValueError("OPM empty room must be unprojected, without SSP or prior HFC/AMM.")
    if bad or missing:
        raise ValueError(f"OPM empty room requires all fitted inputs: missing={sorted(missing)}, "
                         f"bad={sorted(bad)}. Refit with a common good basis or use epochs.")
    indices = mne.pick_channels(raw.ch_names, names, ordered=True)
    coil_model = resolve_coils(raw, indices)
    _check_sensors(raw.info, model.info, set(names), check_head=False)
    raw.pick(names)
    qc = model.fitted["qc"]
    if not np.isclose(raw.info["sfreq"], qc["sfreq"], rtol=1e-7):
        raise ValueError("OPM empty room and experiment must have the same input sampling rate.")
    lo, hi = qc["effective_band_hz"]
    lower, upper = raw.info["highpass"], raw.info["lowpass"]
    if lower > lo + 1e-6 or upper < hi - 1e-6:
        raise ValueError("OPM empty room does not cover the experiment's pre-filter bandwidth.")
    raw.load_data()
    picks = np.arange(len(names))
    if lower < lo - 1e-6:
        _filter(raw, picks, lo, None)
    if upper > hi + 1e-6:
        _filter(raw, picks, None, hi)
    return picks, coil_model


def _apply_room_ica(raw, settings):
    # Use exactly the experiment's reviewed components, never classify the room.
    from apply_ica import load_exclude_components

    ica = mne.preprocessing.read_ica(settings["ica_file"])
    ica.exclude = load_exclude_components(settings["exclude_file"])
    names = set(ica.ch_names)
    if [name for name in raw.ch_names if name in names] != ica.ch_names:
        raise ValueError("OPM empty room cannot reproduce the experiment's ICA channel basis.")
    ica.apply(raw)
    return list(ica.exclude)


def prepare_empty_room(path, model, target, config):
    """Prepare the original room Raw, then select the final source rows."""
    if not path:
        raise ValueError("OPM raw covariance requires an independent physical empty-room FIF.")
    settings = config.get("opm_empty_room", {})
    raw = mne.io.read_raw_fif(path, preload=False)
    picks, coil_model = _align_room(raw, model)
    qc = model.fitted["qc"]
    stats = dict(recording=Path(path).name, physical_channels=len(picks),
                 input_sfreq=float(raw.info["sfreq"]), coil_model=coil_model)
    if qc["method"] == "amm":
        from .amm import apply_amm_windows

        params = qc["parameters"]
        width = round(params["window"] * raw.info["sfreq"])
        windows = apply_amm_windows(raw, picks, model.fitted, width, params["corr_lim"])
        stats["amm_windows"] = len(windows)
        stats["amm_removed"] = sum(w["removed"] for w in windows)
    else:
        for start in range(0, raw.n_times, 8192):
            block = raw._data[:, start:start + 8192]
            block[:] = model.fitted["Pin"] @ block
    prepare_analysis_raw(raw, {"preproc": settings.get("steps")},
                         config_name="OPM empty room post-denoising preproc")
    if not np.isclose(raw.info["sfreq"], qc["output_sfreq"], rtol=1e-7):
        raise ValueError("OPM empty room sampling rate differs after preprocessing.")
    if "ica_file" in settings or "exclude_file" in settings:
        stats["ica_exclude"] = _apply_room_ica(raw, settings)
    prepare_analysis_raw(raw, {"preproc": config.get("analysis_preproc")},
                         config_name="covariance.analysis_preproc")
    if not np.isclose(raw.info["sfreq"], target.info["sfreq"], rtol=1e-7):
        raise ValueError("OPM empty room sampling rate differs from source analysis.")
    stats["sfreq"] = float(raw.info["sfreq"])
    raw.pick(model.channels)
    return raw, stats
