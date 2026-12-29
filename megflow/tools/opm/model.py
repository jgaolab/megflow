"""Persist the fitted spatial basis, never the participant's time series."""
import hashlib
import json
import tempfile
from pathlib import Path
from uuid import uuid4

import mne
import numpy as np


_MARK = "MEGFlow-OPM-v1:"


def marker(raw):
    description = raw.info.get("description") or ""
    for line in description.splitlines():
        if line.startswith(_MARK):
            return json.loads(line[len(_MARK):])
    return None


def check_exclusions(raw, channels):
    tag = marker(raw)
    if tag:
        missing = set(tag["excluded"]) - set(channels)
        if missing:
            raise ValueError("OPM channels not projected cannot be restored from a downstream "
                             f"bad-channel list: {sorted(missing)}. Correct pre-screening and "
                             "rerun opm_denoise, or keep them excluded.")


def _fingerprint(info, indices):
    # FIF digitizes loc as floats. Compare the on-disk precision.
    loc = np.array([info["chs"][i]["loc"] for i in indices], dtype="<f4")
    return hashlib.sha256(loc.tobytes()).hexdigest()


def attach_model(raw, good, qc, model):
    tag = dict(id=uuid4().hex, excluded=qc["bad_channels"]["excluded"])
    if marker(raw):
        raise ValueError("OPM already applied to this recording; start with the original FIF.")
    raw.info["description"] = (raw.info["description"] or "") + "\n" + _MARK + json.dumps(tag) + "\n"
    qc.update(schema_version=1, id=tag["id"], mne_version=mne.__version__,
              rank=model["rank"], geometry_sha256=_fingerprint(raw.info, good),
              good_ch_names=[raw.ch_names[i] for i in good])
    model.update(id=tag["id"], good_indices=good, good_ch_names=np.asarray(qc["good_ch_names"]),
                 coil_types=np.array([raw.info["chs"][i]["coil_type"] for i in good], dtype=int),
                 coil_model=json.dumps(qc["coil_model"], sort_keys=True),
                 method=qc["method"], parameters=json.dumps(qc["parameters"], sort_keys=True),
                 geometry_sha256=qc["geometry_sha256"], coord_frame=qc["coord_frame"])
    for key in ("scores", "windows"):
        if key in model:
            qc[key] = model.pop(key)
    for key in ("axis", "R", "center", "radii", "initial_radii", "singular_values"):
        if key in model:
            qc[key] = np.asarray(model[key]).tolist()
    return dict(model=model, qc=qc)


def _paths(path):
    path = Path(path)
    stem = path.name.removesuffix("_preproc-raw.fif")
    return path.with_name(stem + "_opm_model.npz"), path.with_name(stem + "_opm_qc.json")


def _validate(raw, model, qc):
    indices = model["good_indices"]
    count = len(indices)
    tag = marker(raw)
    # Older models predate coil provenance and retain their existing checks.
    if "coil_types" in model and (
            model["coil_types"].tolist() != [raw.info["chs"][i]["coil_type"] for i in indices]
            or json.loads(str(model["coil_model"])) != qc.get("coil_model")
            or qc.get("good_channel_count") != count):
        raise ValueError("OPM coil model does not match the fitted FIF or QC; rerun preprocessing.")
    if (not tag or tag["id"] != qc["id"] or str(model["id"]) != qc["id"]
            or tag["excluded"] != qc["bad_channels"]["excluded"]
            or str(model["geometry_sha256"]) != qc["geometry_sha256"]
            or str(model["method"]) != qc["method"]
            or json.loads(str(model["parameters"])) != qc["parameters"]
            or int(model["rank"]) != qc["rank"]
            or any(raw.info["chs"][i]["coord_frame"] != int(model["coord_frame"]) for i in indices)
            or model["good_ch_names"].tolist() != qc["good_ch_names"]
            or [raw.ch_names[i] for i in indices] != qc["good_ch_names"]
            or qc["geometry_sha256"] != _fingerprint(raw.info, indices)
            or model["Pin"].shape != (count, count)
            or not np.isfinite(model["Pin"]).all()):
        raise ValueError("OPM model and FIF do not match; rerun preprocessing.")
    check_exclusions(raw, raw.info["bads"])


def publish_model(path, result):
    """Pair only with this invocation's FIF. Commit the QC record last."""
    model, qc = result["model"], result["qc"]
    raw = mne.io.read_raw_fif(path, preload=False, verbose=False)
    if not marker(raw):
        raise ValueError("OPM metadata missing in preprocessing output.")
    _validate(raw, model, qc)
    qc.update(output_sfreq=raw.info["sfreq"], output_samples=int(raw.n_times))
    npz, meta = _paths(path)
    with tempfile.TemporaryDirectory(dir=npz.parent) as directory:
        staged = Path(directory) / npz.name
        info = Path(directory) / meta.name
        np.savez_compressed(staged, **model)
        qc["model_sha256"] = hashlib.sha256(staged.read_bytes()).hexdigest()
        info.write_text(json.dumps(qc, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        staged.replace(npz)
        info.replace(meta)


def load_opm_model(preproc_file, raw=None):
    """Ordinary recordings ignore stale sidecars, marked recordings require both."""
    if raw is None:
        raw = mne.io.read_raw_fif(preproc_file, preload=False, verbose=False)
    if not marker(raw):
        return None
    npz, meta = _paths(preproc_file)
    if not npz.is_file() or not meta.is_file():
        raise ValueError("OPM model or QC missing; rerun opm_denoise.")
    qc = json.loads(meta.read_text(encoding="utf-8"))
    if hashlib.sha256(npz.read_bytes()).hexdigest() != qc["model_sha256"]:
        raise ValueError("OPM model checksum mismatch; rerun opm_denoise.")
    with np.load(npz, allow_pickle=False) as ar:
        model = dict(ar)
    _validate(raw, model, qc)
    return dict(**model, qc=qc)


def ica_rank(raw, picks, model):
    """Bound ICA by both S @ P and the centered, BAD-omitted signal.

    Use a streaming covariance to avoid retaining a second full recording.
    Normalize channel scales for mixed units. A float32-FIF precision floor
    avoids interpreting round-off outside the projected subspace as signal.
    """
    index = {name: i for i, name in enumerate(model["good_ch_names"])}
    rows = [index[raw.ch_names[i]] for i in picks if raw.ch_names[i] in index]
    upper = len(picks) - len(rows)
    if rows:
        upper += int(np.linalg.matrix_rank(model["Pin"][rows]))
    gram = np.zeros((len(picks), len(picks)))
    offset = np.zeros(len(picks))
    count = 0
    for start in range(0, raw.n_times, 16384):
        block = raw.get_data(picks, start=start, stop=min(start+16384, raw.n_times),
                             reject_by_annotation="omit", verbose=False)
        n = block.shape[1]
        if not n:
            continue
        mean = block.mean(axis=1)
        shift = mean - offset
        block = block - mean[:, None]
        gram += block @ block.T + np.outer(shift, shift) * (count * n / (count + n))
        offset += shift * n / (count + n)
        count += n
    scale = np.sqrt(np.maximum(gram.diagonal(), 0))
    scale[scale == 0] = 1.
    powers = np.linalg.eigvalsh(gram / np.outer(scale, scale))
    signal_rank = int(np.sum(powers > powers[-1] * (10*np.finfo(np.float32).eps)**2))
    return min(upper, signal_rank), upper
