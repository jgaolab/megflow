"""Point-sensor geometry in one frame; only AMM uses the rotated copy."""
import numpy as np


def validate_geometry(pos_m, ori):
    pos, n = np.asarray(pos_m, float), np.asarray(ori, float)
    if (pos.ndim != 2 or pos.shape[1] != 3 or not len(pos) or n.shape != pos.shape
            or not np.isfinite(pos).all() or not np.isfinite(n).all()):
        raise ValueError("OPM requires finite N x 3 sensor locations and orientations.")
    if not np.allclose(np.linalg.norm(n, axis=1), 1.0, atol=1e-4):
        raise ValueError("OPM requires unit measurement directions in loc[9:12].")
    if not 0 < np.ptp(pos, axis=0).max() < 2:
        raise ValueError("Check OPM sensor positions and units (metres, not millimetres).")
    return pos, n


def _candidate(v, axis):
    """Fit an axially symmetric quadratic surface, with coordinates in mm."""
    norm2 = np.sum(v * v, axis=1)
    design = np.column_stack((norm2 - 3 * v[:, axis]**2, 2 * v, np.ones(len(v))))
    beta, _, rank, _ = np.linalg.lstsq(design, norm2, rcond=None)
    if rank < 5:
        return None
    d = np.full(3, 1 - beta[0])
    d[axis] = 1 + 2 * beta[0]
    if np.any(d <= 0):
        return None
    center = beta[1:4] / d
    r2 = (beta[4] + d @ (center**2)) / d
    if not np.all(np.isfinite(r2)) or np.any(r2 <= 0):
        return None
    if r2[axis] <= r2[(axis + 1) % 3] * (1 + 1e-10):
        return None
    distance = np.sum((v - center)**2 / r2, axis=1)
    return float(distance.std(ddof=1)), center, np.sqrt(r2)


def fit_spm_geometry(pos_m, ori):
    """Choose the best prolate fit, rotate positions AND axes, refit on Y.

    The long axis depends on the fitted surface, not helmet coverage. Returned
    centers/radii are in metres, in the rotated frame. No transform is written
    to the recording. See spm_opm_amm (SPM 65aff394).
    """
    pos, ori = validate_geometry(pos_m, ori)
    v = 1000 * pos
    fits = [_candidate(v, k) for k in range(3)]
    scores = [fit[0] if fit else None for fit in fits]
    if not any(fits):
        raise ValueError("AMM: no valid prolate spheroid; check geometry and good channels.")
    axis = min((i for i, fit in enumerate(fits) if fit), key=scores.__getitem__)
    rotations = np.array([[[0, -1, 0], [1, 0, 0], [0, 0, 1]],
                          [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                          [[1, 0, 0], [0, 0, -1], [0, 1, 0]]])
    rot = rotations[axis]
    xyz = v @ rot.T
    refit = _candidate(xyz, 1)
    if refit is None:
        raise ValueError("AMM: invalid Y-axis refit after rotation.")
    _, center, before = refit
    radii = before.copy()
    step = before.max() * 0.005
    while np.any(np.sum(((xyz - center) / radii)**2, axis=1) <= 1):
        radii -= step
        if np.any(radii <= 0):
            raise ValueError("AMM: cannot fit a positive spheroid inside the array.")
    return dict(axis=axis, scores=scores, R=rot, pos=xyz / 1000, ori=ori @ rot.T,
                center=center / 1000, radii=radii / 1000, initial_radii=before / 1000)
