"""Adapter for a single opt-in OPM step at the head of the OSL recipe."""
import logging
from numbers import Real

import mne
import numpy as np
from mne.io.constants import FIFF

from .bad_channels import detect_pre_bads
from .geometry import validate_geometry
from .sensors import resolve_coils

logger = logging.getLogger(__name__)
_DEFAULTS = {"hfc": {"order": 1}, "amm": {"li": 9, "le": 2, "window": 10., "corr_lim": .98}}


def check_recipe(steps):
    positions = [i for i, step in enumerate(steps) if "opm_denoise" in step]
    if not positions:
        return False
    if (positions != [0] or any("maxwell_filter" in step for step in steps)
            or len(steps[0]) != 1):
        raise ValueError("Use opm_denoise once, first, instead of maxwell_filter.")
    _parameters(steps[0]["opm_denoise"])
    return True


def _keys(config, allowed, name):
    if not isinstance(config, dict) or set(config) - set(allowed):
        raise ValueError(f"{name} must be a map with keys from {sorted(allowed)}.")


def _number(value):
    return isinstance(value, Real) and not isinstance(value, bool) and np.isfinite(value)


def _parameters(options):
    if not isinstance(options, dict) or options.get("method") not in ("hfc", "amm"):
        raise ValueError("opm_denoise.method must be hfc or amm.")
    method = options["method"]
    params = _DEFAULTS[method].copy()
    _keys(options, {*params, "method", "pre_filter", "bad_channels", "picks"}, method)
    params.update({k: options[k] for k in params if k in options})
    for name, value in params.items():
        if name == "li" and value == "auto":
            continue
        if not _number(value) or value <= 0:
            raise ValueError(f"Expected a finite positive {name}.")
        if name in ("li", "le", "order") and type(value) is not int:
            raise ValueError(f"{name} must be an integer.")
    if params.get("corr_lim", 1) > 1:
        raise ValueError("corr_lim must be in (0, 1].")
    opts = options.get("bad_channels", {})
    _keys(opts, {"group_by", "axis_count", "axis_groups", "known", "significance_level",
                 "flat_threshold_ft"}, "bad_channels")
    alpha, flat = opts.get("significance_level", .05), opts.get("flat_threshold_ft", 0.)
    if not _number(alpha) or not 0 < alpha < 1 or not _number(flat) or flat < 0:
        raise ValueError("Expected 0 < significance_level < 1 and flat_threshold_ft >= 0.")
    _keys(options.get("pre_filter", {}), {"l_freq", "h_freq"}, "pre_filter")
    return params


def _sensors(raw, names):
    picks = mne.pick_types(raw.info, meg="mag", ref_meg=False, exclude=[])
    if names is not None:
        if not isinstance(names, list) or len(names) != len(set(names)):
            raise ValueError("OPM picks must be unique channel names.")
        picks = np.array([i for i in picks if raw.ch_names[i] in names], int)
        if len(picks) != len(names):
            raise ValueError("OPM picks must be existing non-reference magnetometers.")
    if not len(picks):
        raise ValueError("No OPM magnetometers selected.")
    sensors = [raw.info["chs"][i] for i in picks]
    coils = {ch["coil_type"] for ch in sensors}
    if names is None and len(coils) > 1:
        raise ValueError("For mixed arrays set explicit OPM picks.")
    frames = {ch["coord_frame"] for ch in sensors}
    if len(frames) != 1 or not frames <= {FIFF.FIFFV_COORD_DEVICE, FIFF.FIFFV_COORD_HEAD}:
        raise ValueError("OPM sensors must all share a device or head coordinate frame.")
    selected = {raw.ch_names[i] for i in picks}
    if any(selected.intersection(p["data"]["col_names"]) for p in raw.info["projs"]):
        raise ValueError("OPM requires unprojected sensors; remove overlapping SSP/Maxwell steps.")
    return picks, resolve_coils(raw, picks)


def _filter(raw, picks, lo, hi):
    kwargs = dict(l_freq=lo, h_freq=hi, method="fir", phase="zero", fir_design="firwin")
    filt = mne.filter.create_filter(None, raw.info["sfreq"], verbose=False, **kwargs)
    if raw.n_times < len(filt):
        raise ValueError(f"OPM input too short for FIR: need {len(filt)} samples, got {raw.n_times}.")
    raw.filter(picks=picks, n_jobs=1, **kwargs)


def prepare(raw, options):
    """Filter each magnetometer independently. Only good ones enter the model."""
    params = _parameters(options)
    picks, coil_model = _sensors(raw, options.get("picks"))
    sfreq = raw.info["sfreq"]
    pre = options.get("pre_filter", {})
    lo, hi = pre.get("l_freq", .1), pre.get("h_freq", 100.)
    if (not _number(lo) or not 0 < lo < sfreq/2
            or (hi is not None and (not _number(hi) or not lo < hi < sfreq/2))):
        raise ValueError("OPM requires 0 < l_freq < h_freq < Nyquist "
                         f"({sfreq/2:g} Hz). Lower pre_filter.h_freq or set it to null.")
    lower, upper = raw.info["highpass"] or 0., raw.info["lowpass"] or sfreq/2
    effective = [max(lower, lo), min(upper, hi if hi is not None else upper)]
    if effective[0] >= effective[1]:
        raise ValueError("OPM input bandwidth does not overlap the requested pre_filter.")
    if lower > lo or (hi and upper < hi):
        logger.warning("OPM input already filtered to %s–%s Hz; lost frequencies cannot be restored.",
                       lower, upper)
    raw.load_data()
    if lo > lower:
        _filter(raw, picks, lo, None)
    report = detect_pre_bads(raw, picks, options.get("bad_channels", {}))
    good = np.array([i for i in picks if raw.ch_names[i] not in raw.info["bads"]], int)
    if not len(good):
        raise ValueError("No good OPM channels remain after pre-screening.")
    loc = np.array([raw.info["chs"][i]["loc"] for i in good])
    validate_geometry(loc[:, :3], loc[:, 9:])
    if hi is not None and hi < upper:
        _filter(raw, picks, None, hi)
    return good, dict(method=options["method"], parameters=params, pre_filter=dict(l_freq=lo, h_freq=hi),
                      effective_band_hz=effective, bad_channels=report, sfreq=sfreq,
                      coil_model=coil_model, good_channel_count=len(good),
                      first_samp=int(raw.first_samp), n_times=int(raw.n_times),
                      coord_frame=int(raw.info["chs"][good[0]]["coord_frame"]))


def make_stage(result):
    """Collect sidecars in memory; publish them only after successful OSL I/O."""
    def opm_denoise(dataset, userargs):
        try:
            raw = dataset["raw"]
            good, qc = prepare(raw, userargs)
            if qc["method"] == "hfc":
                from .hfc import apply_hfc as denoise
            else:
                from .amm import apply_amm as denoise
            raw, model = denoise(raw, good, **qc["parameters"])
            if qc["method"] == "amm":
                qc["requested_li"] = qc["parameters"]["li"]
                qc["parameters"]["li"] = model["li"]
                qc["rejected_orders"] = model.pop("rejected_orders")
            from .model import attach_model
            result.update(attach_model(raw, good, qc, model))
            dataset["raw"] = raw
            return dataset
        except Exception as error:
            result["error"] = str(error)
            raise
    return opm_denoise
