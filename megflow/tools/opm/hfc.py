"""Homogeneous / harmonic field correction on a good-channel basis."""
import mne
import numpy as np


def apply_hfc(raw, good, *, order=1):
    """Apply MNE's point-magnetometer projector without mixing excluded data."""
    count = len(good)
    if count <= order * (order + 2):
        raise ValueError(f"HFC order {order} requires more good OPM channels.")
    info = mne.pick_info(raw.info, good)
    projs = mne.preprocessing.compute_proj_hfc(
        info, order=order, picks="mag", exclude="bads", accuracy="point")
    # Derive the exact operator on an identity matrix, rather than copying
    # potentially hours of samples into another Raw object.
    probe = mne.io.RawArray(np.eye(count), info, verbose=False)
    probe.add_proj(projs).apply_proj()
    pin = probe.get_data()
    rank = np.linalg.matrix_rank(pin)
    if count - rank != order * (order + 2):
        raise ValueError("Rank-deficient HFC basis; check sensor directions or reduce order.")
    for start in range(0, raw.n_times, 16384):
        block = slice(start, start + 16384)
        raw._data[good, block] = pin @ raw._data[good, block]
    # Raw.add_proj() marks projectors as pending, even if already applied.
    raw.info["projs"].extend(probe.info["projs"])
    return raw, dict(Pin=pin, rank=int(rank))
