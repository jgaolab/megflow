"""Fixed spatial correction for OPM source imaging, in physical sensor order."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json

import mne
import numpy as np

from .analysis import detach_applied_opm, info_marker
from .model import load_opm_model, marker


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class SourceModel:
    """Physical input basis and rows of Pin mapped to the final good sensors."""
    info: mne.Info
    channels: list
    operator: np.ndarray
    identity: dict
    fitted: dict

    def project(self, physical):
        basis = mne.pick_channels_forward(physical, include=self.info.ch_names, ordered=True)
        result = mne.pick_channels_forward(basis, include=self.channels, ordered=True)
        for key in ("sol", "sol_grad"):
            if basis.get(key) is not None:
                result[key]["data"] = self.operator @ basis[key]["data"]
                # MNE writes the original (Cartesian) orientation to FIF.
                original = "_orig_" + key
                result[original] = self.operator @ basis[original]
        with result["info"]._unlock():
            result["info"]["projs"] = []
        return result

    def record_forward(self, path):
        record = dict(self.identity, channels=self.channels, forward_sha256=file_digest(path))
        Path(path).with_suffix(".opm.json").write_text(json.dumps(record, indent=2) + "\n")


def _check_sensors(info, physical, keep, *, check_head=True):
    sensors = {ch["ch_name"]: ch for ch in physical["chs"]}
    for ch in info["chs"]:
        name = ch["ch_name"]
        if name not in keep:
            continue
        ref = sensors.get(name)
        if (ref is None or ch["coord_frame"] != ref["coord_frame"]
                or ch["kind"] != ref["kind"] or ch["unit"] != ref["unit"]
                or ch["coil_type"] != ref["coil_type"]
                or not np.array_equal(ch["loc"].astype("f4"), ref["loc"].astype("f4"),
                                      equal_nan=True)):
            raise ValueError(f"OPM geometry or channel outside the fitted basis: {name}.")
    if not check_head:  # An empty room has no participant head transform.
        return
    a, b = info["dev_head_t"], physical["dev_head_t"]
    if ((a is None) != (b is None)
            or a is not None and not np.allclose(a["trans"], b["trans"], atol=1e-7, rtol=0)):
        raise ValueError("OPM device-to-head transform differs from preprocessing.")


def _check_projectors(info, basis, method):
    for proj in info["projs"]:
        if basis.intersection(proj["data"]["col_names"]) and (
                not proj["active"] or not proj["desc"].startswith(method.upper() + ":")):
            raise ValueError("OPM source imaging cannot use pending or additional spatial projections.")


def load_source_model(info, preproc_file=None):
    """Verify the marked recording and reconstruct S @ Pin, never S @ Pin @ S.T."""
    tag = info_marker(info)
    if not tag and not preproc_file:
        return None
    if not tag or not preproc_file:
        raise ValueError("OPM source imaging requires a marked target and --opm_preproc_file.")
    with mne.io.read_raw_fif(preproc_file, preload=False, verbose=False) as raw:
        model = load_opm_model(preproc_file, raw)
        if model is None or marker(raw) != tag:
            raise ValueError("OPM model does not belong to this analysis recording.")
        physical = mne.pick_info(raw.info, model["good_indices"])
    names = model["good_ch_names"].tolist()
    # Forward gets the full recording Info, which may include other types.
    # analysis_model checks that *selected* data contain exactly these rows.
    picks = mne.pick_types(info, meg="mag", ref_meg=False, exclude="bads")
    keep = [info.ch_names[i] for i in picks]
    if not keep:
        raise ValueError("OPM source imaging requires only fitted magnetometers.")
    _check_sensors(info, physical, set(keep))
    _check_projectors(info, set(names), model["qc"]["method"])
    physical["bads"] = []
    with physical._unlock():
        physical["projs"] = []
    selected = model["Pin"][[names.index(name) for name in keep]]
    s = np.linalg.svd(selected, compute_uv=False)
    bound = int(np.count_nonzero(s > s[0] * 1e-6))
    if not 0 < bound <= int(model["rank"]):
        raise ValueError("Invalid OPM spatial rank after channel selection.")
    identity = {k: model["qc"][k] for k in ("id", "method", "model_sha256")}
    return SourceModel(physical, keep, selected, dict(identity, spatial_rank=bound), model)


def analysis_model(inst, preproc_file, noise_mode="epochs"):
    """Fail closed for marked data, including direct CLI runs outside Nextflow."""
    model = load_source_model(inst.info, preproc_file)
    if model is not None:
        if noise_mode not in {"epochs", "raw", "ad_hoc"}:
            raise ValueError("OPM requires noise_covariance_mode='epochs', 'raw' or 'ad_hoc'.")
        if inst.ch_names != model.channels:
            raise ValueError("OPM source inputs must contain fitted magnetometers only.")
        if isinstance(inst, mne.BaseEpochs) and inst.info["projs"]:
            raise ValueError("OPM epochs contain spatial projections; regenerate epochs from clean Raw.")
        detach_applied_opm(inst)
    return model


def empirical_rank(covariance, *, use_shoulder=True):
    """Numerical rank, optionally with the src_tra spectral shoulder.

    Look for a clear spectral cliff, then take the shoulder BEFORE that cliff.
    Never let an arbitrary slope of the numerical floor choose the rank.
    """
    sigma = np.sqrt(np.linalg.svd(covariance.data, compute_uv=False))
    if not len(sigma) or sigma[0] <= 0 or not np.isfinite(sigma).all():
        raise ValueError("OPM covariance has no usable signal for rank estimation.")
    size = int(np.count_nonzero(sigma > sigma[0] * 1e-6))
    if not use_shoulder or size < 2:
        return size
    spec = np.log10(np.maximum(sigma[:size + 1], sigma[0] * 1e-12))
    drops = -np.diff(spec)
    index = int(drops.argmax())
    first, last = max(0, index - 1), index + 2
    nearby = drops[first:last]
    steep = nearby >= max(.5 * drops[index], 3 * np.median(drops))
    right = index + 1
    if drops[index] < np.log10(3.):
        if steep.sum() < 2 or nearby[steep].sum() < np.log10(3.):
            return size
        right = first + int(np.flatnonzero(steep)[-1]) + 1
    curve = spec[:right + 1]
    distance = (curve - curve[-1]) / (curve[0] - curve[-1]) - np.linspace(1., 0., right + 1)
    if index >= 1 and distance[1:index + 1].max() > np.finfo(float).eps:
        return int(distance[1:index + 1].argmax()) + 2
    return index + 1


def check_rank(kwargs, resolved):
    """No function-level override may silently undo the common whitening rank."""
    if kwargs.get("rank") != resolved:
        raise ValueError("OPM requires one shared rank; remove local rank overrides "
                         "and configure rank_policy instead.")


def _window_rank(inst, options, *, use_shoulder=True):
    # Never infer the signal dimension from shrinkage/diagonal regularisation.
    if isinstance(inst, mne.io.BaseRaw):
        compute = mne.compute_raw_covariance
    else:
        compute = mne.compute_covariance
    kwargs = dict(options, rank=None, method="empirical")
    for key in ("method_params", "return_estimators", "cv"):
        kwargs.pop(key, None)
    return empirical_rank(compute(inst, **kwargs), use_shoulder=use_shoulder)


def resolve_opm_rank(model, target, noise, policy, noise_options, data_options):
    """Use the restrictive empirical window and the fixed operator's row rank."""
    from utils import normalize_rank_policy
    policy = normalize_rank_policy(policy)
    stats = dict(model.identity)
    # A positive diagonal physical covariance has rank(A D A.T) = rank(A).
    if noise is None:
        stats["noise_rank"] = stats["spatial_rank"]
    else:
        # Raw noise is an independent room. A large environmental component
        # can produce a leading spectral gap without reducing sensor rank.
        stats["noise_rank"] = _window_rank(
            noise, noise_options, use_shoulder=not isinstance(noise, mne.io.BaseRaw))
    if data_options is not None:
        stats["data_rank"] = _window_rank(target, data_options)
    else:
        stats["data_rank"] = int(mne.compute_rank(
            target, tol=1e-6, tol_kind="relative", proj=False)["mag"])
    limit = min(stats[k] for k in ("spatial_rank", "data_rank", "noise_rank"))
    if policy == "auto":
        value = limit
    elif isinstance(policy, dict) and set(policy) in ({"mag"}, {"meg"}):
        value = next(iter(policy.values()))
    else:
        raise ValueError("OPM rank_policy must be 'auto' or an explicit magnetometer rank.")
    if not 0 < value <= limit:
        raise ValueError(f"OPM rank must be in 1..{limit}, got {value}; check data and covariance.")
    return {"mag": value}, stats


def verify_source_inputs(inst, preproc, mode, forward, rank_file, rank, noise, data):
    """Validate fixed projection and FIF identities even for equally named sensors."""
    opm = analysis_model(inst, preproc, mode)
    if opm is None:
        return False
    path = Path(forward).with_suffix(".opm.json")
    if not rank_file or not path.is_file():
        raise ValueError("OPM forward metadata and resolved rank required; regenerate both.")
    record = json.loads(path.read_text(encoding="utf-8"))
    payload = json.loads(Path(rank_file).read_text(encoding="utf-8"))
    stats = payload.get("opm") or {}
    if (record != dict(opm.identity, channels=opm.channels, forward_sha256=file_digest(forward))
            or any(stats.get(k) != v for k, v in opm.identity.items())
            or stats.get("noise_covariance_mode", "epochs") != mode
            or payload.get("channels") != opm.channels
            or not noise or stats.get("noise_sha256") != file_digest(noise)
            or (data and stats.get("data_sha256") != file_digest(data))):
        raise ValueError("OPM forward, covariance or model mismatch; regenerate source inputs.")
    limit = min(stats.get(k, 0) for k in ("spatial_rank", "noise_rank", "data_rank"))
    if not rank or set(rank) != {"mag"} or not 0 < rank["mag"] <= limit:
        raise ValueError("OPM rank exceeds the shared spatial and empirical subspace.")
    return True
