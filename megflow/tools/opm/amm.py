"""Adaptive multipole model (Tierney et al., 2024; doi:10.1002/hbm.26596)."""
import mne
import numpy as np
from mne.annotations import _annotations_starts_stops
from scipy.linalg import orth

from . import _harmonics as basis
from .geometry import fit_spm_geometry


def spatial_model(pos_m, ori, li, le):
    """Construct internal/external projectors on *only* the retained sensors."""
    count = len(pos_m)
    if le * (le + 2) + li * (li + 2) >= count:
        raise ValueError(f"AMM orders li={li}, le={le} leave no residual space for "
                         f"{count} channels. Reduce the orders or check bad channels.")
    geom = fit_spm_geometry(pos_m, ori)
    r = geom["radii"]
    args = (geom.pop("pos"), geom.pop("ori"), r.max(), r.min())
    external = basis._compute_harmonic_basis(
        *args, le, geom["center"], basis._plm_hat, basis._d_plm_hat_dmajor)
    internal = basis._compute_harmonic_basis(
        *args, li, geom["center"], basis._qlm_hat, basis._d_qlm_hat_dmajor)
    qout = orth(external)
    pout = qout @ qout.T
    complement = np.eye(count) - pout
    u, singular, _ = np.linalg.svd(complement @ internal, full_matrices=False)
    rank = int(np.sum(singular > max(internal.shape) * np.finfo(float).eps * singular[0]))
    if qout.shape[1] < external.shape[1] or rank < internal.shape[1]:
        raise ValueError("Rank-deficient AMM basis. Check geometry or reduce harmonic orders.")
    pin = u[:, :rank] @ u[:, :rank].T
    if not np.allclose(pin @ pout, 0., atol=1e-9):
        raise ValueError("AMM internal/external separation is unstable for this geometry.")
    return dict(**geom, Pin=pin, Pout=pout, external=external, rank=rank,
                singular_values=singular)


def _denoise_window(data, model, corr_lim):
    inner = model["Pin"] @ data
    if corr_lim == 1:
        return inner, "spatial_only", 0
    residual = data - inner - model["Pout"] @ data
    if np.linalg.norm(residual) <= 1e-6 * np.linalg.norm(data):
        return inner, "negligible_residual", 0
    qi, qr = orth(inner.T), orth(residual.T)
    if qi.shape[1] + qr.shape[1] >= data.shape[1]:
        # A sufficiently short tail forces an intersection even for clean data.
        return inner, "short", 0
    _, s, vh = np.linalg.svd(qi.T @ qr, full_matrices=False)
    noise = qr @ vh[s > corr_lim].T
    clean = inner - (inner @ noise) @ noise.T
    # A low-rank input can be fully shared by the two subspaces. In that
    # case fitting ICA to float32 round-off would give a spurious full rank.
    if noise.size and np.linalg.norm(clean) <= np.finfo(np.float32).eps * np.linalg.norm(inner):
        raise ValueError("AMM CCA reduced the signal to numerical precision; "
                         "check the input rank or explicitly use corr_lim=1.")
    return clean, "cca", noise.shape[1]


def apply_amm(raw, good, *, li=9, le=2, window=10., corr_lim=.98):
    """Denoise a preloaded Raw in place. Window bounds are local samples."""
    width = int(round(window * raw.info["sfreq"]))
    if width < 1 or (corr_lim < 1 and width <= len(good) - le * (le + 2)):
        raise ValueError("AMM window is too short; increase window or use corr_lim=1.")
    loc = np.array([raw.info["chs"][i]["loc"] for i in good])
    model = spatial_model(loc[:, :3], loc[:, 9:12], li, le)
    model["windows"] = apply_amm_windows(raw, good, model, width, corr_lim)
    # These SSPs represent the external space only. Pin is saved separately.
    names = [raw.ch_names[i] for i in good]
    for i, vector in enumerate(model["external"].T):
        vector = vector / np.linalg.norm(vector)
        proj = mne.Projection(
            active=True, desc=f"AMM: external {i + 1}",
            data=dict(col_names=names, nrow=1, ncol=len(good), row_names=None,
                      data=vector[None, :]))
        raw.info["projs"].append(proj)
    return raw, model


def apply_amm_windows(raw, good, model, width, corr_lim):
    """Reuse a fixed spatial model but estimate CCA on this recording only."""
    windows = []
    starts, stops = _annotations_starts_stops(raw, ("edge", "bad_acq_skip"), invert=True)
    for left, right in zip(starts, stops):
        for start in range(int(left), int(right), width):
            stop = min(start + width, int(right))
            x = raw._data[good, start:stop]
            y, status, n = _denoise_window(x, model, corr_lim)
            if not np.isfinite(y).all():
                raise ValueError(f"Non-finite AMM output at samples [{start}, {stop}).")
            raw._data[good, start:stop] = y
            windows.append(dict(start=start, stop=stop, status=status, removed=n))
    if not windows:
        raise ValueError("No valid acquisition intervals for AMM.")
    return windows
