"""OSL-Dynamics AMM harmonic kernels, adapted for MEGFlow; see NOTICE.

Geometry has already been rotated to the SPM Y-long frame. Inputs are
metres. Internally the radial functions use millimetres as in SPM.
"""
# Copyright 2020-2025 University of Oxford, Oxford, UK. Apache-2.0.
from __future__ import annotations

from collections.abc import Callable

import numpy as np
from scipy.special import gammaln


def _associated_legendre(x: np.ndarray, l: int, m: int) -> np.ndarray:
    """Compute associated Legendre polynomial P_l^m(x).

    Uses (-1)^m Condon-Shortley phase, matching spm_slm.m lines 64-76.

    Parameters
    ----------
    x : ndarray, shape (n,)
        cos(theta) values.
    l : int
        Degree.
    m : int
        Order (non-negative).

    Returns
    -------
    pl : ndarray, shape (n,)
    """
    b = (-1) ** m * 2**l
    pl = np.zeros_like(x, dtype=float)
    xsq = (1 - x**2) ** (m / 2)

    for k in range(m, l + 1):
        tmp = (l + k - 1) / 2 - np.arange(l)
        val = np.prod(tmp) if len(tmp) > 0 else 1.0
        vals2 = np.prod(l - np.arange(k)) if k > 0 else 1.0
        log_c = (
            gammaln(k + 1)
            - gammaln(k - m + 1)
            + np.log(np.abs(vals2) + 1e-300)
            - gammaln(k + 1)
            + np.log(np.abs(val) + 1e-300)
            - gammaln(l + 1)
        )
        sign_c = np.sign(vals2) * np.sign(val)
        c = sign_c * np.exp(log_c)
        pl = pl + b * xsq * c * x ** (k - m)

    return pl


def _associated_legendre_deriv(theta: np.ndarray, l: int, m: int) -> np.ndarray:
    """Compute dP_l^m/dtheta.

    Translated from spm_slm.m lines 50-62.

    Parameters
    ----------
    theta : ndarray, shape (n,)
        Colatitude in radians.
    l : int
        Degree.
    m : int
        Order (non-negative).

    Returns
    -------
    dpl : ndarray, shape (n,)
    """
    b = (-1) ** m * 2**l
    cos_t = np.cos(theta)
    sin_t = np.sin(theta)
    dpl = np.zeros_like(theta, dtype=float)

    for k in range(m, l + 1):
        tmp = (l + k - 1) / 2 - np.arange(l)
        val = np.prod(tmp) if len(tmp) > 0 else 1.0
        vals2 = np.prod(l - np.arange(k)) if k > 0 else 1.0
        log_c = (
            gammaln(k + 1)
            - gammaln(k - m + 1)
            + np.log(np.abs(vals2) + 1e-300)
            - gammaln(k + 1)
            + np.log(np.abs(val) + 1e-300)
            - gammaln(l + 1)
        )
        sign_c = np.sign(vals2) * np.sign(val)
        c = sign_c * np.exp(log_c)

        # Differentiate without forming 0 * 0**(-1) on an axis.
        term = m * cos_t ** (k - m + 1) * sin_t ** (m - 1) if m else 0.
        if k != m:
            term = term - (k - m) * sin_t ** (m + 1) * cos_t ** (k - m - 1)
        dpl = dpl + b * c * term

    return dpl


def _spherical_harmonics(
    theta: np.ndarray, phi: np.ndarray, L: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute real spherical harmonics and angular derivatives.

    Parameters
    ----------
    theta : ndarray, shape (n,)
        Colatitude in radians.
    phi : ndarray, shape (n,)
        Longitude in radians.
    L : int
        Maximum harmonic order.

    Returns
    -------
    slm : ndarray, shape (n, L^2+2L)
    dslm_dphi : ndarray, shape (n, L^2+2L)
    dslm_dtheta : ndarray, shape (n, L^2+2L)
    """
    n_cols = L**2 + 2 * L
    n_ch = len(theta)
    slm = np.zeros((n_ch, n_cols))
    dslm_dphi = np.zeros((n_ch, n_cols))
    dslm_dtheta = np.zeros((n_ch, n_cols))

    count = 0
    for l in range(1, L + 1):
        for m in range(-l, l + 1):
            am = abs(m)
            a = (-1) ** m * np.sqrt(
                (2 * l + 1)
                / (2 * np.pi)
                * np.exp(gammaln(l - am + 1) - gammaln(l + am + 1))
            )

            if m < 0:
                Lval = _associated_legendre(np.cos(theta), l, am)
                slm[:, count] = a * Lval * np.sin(am * phi)
                dslm_dphi[:, count] = am * a * Lval * np.cos(am * phi)
                Ld = _associated_legendre_deriv(theta, l, am)
                dslm_dtheta[:, count] = a * Ld * np.sin(am * phi)

            elif m == 0:
                Lval = _associated_legendre(np.cos(theta), l, 0)
                norm = np.sqrt((2 * l + 1) / (4 * np.pi))
                slm[:, count] = norm * Lval
                dslm_dphi[:, count] = 0.0
                Ld = _associated_legendre_deriv(theta, l, 0)
                dslm_dtheta[:, count] = norm * Ld

            else:  # m > 0
                Lval = _associated_legendre(np.cos(theta), l, m)
                slm[:, count] = a * Lval * np.cos(m * phi)
                dslm_dphi[:, count] = (-m) * a * Lval * np.sin(m * phi)
                Ld = _associated_legendre_deriv(theta, l, m)
                dslm_dtheta[:, count] = a * Ld * np.cos(m * phi)

            count += 1

    return slm, dslm_dphi, dslm_dtheta


def _cartesian_to_prolate(
    positions_m: np.ndarray,
    orientations: np.ndarray,
    center_m: np.ndarray,
    a_m: float,
    b_m: float,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Convert Cartesian sensor coords to prolate spheroidal coords.

    Parameters
    ----------
    positions_m : ndarray, shape (n, 3)
        Sensor positions in metres.
    orientations : ndarray, shape (n, 3)
        Sensor orientations (unit vectors).
    center_m : ndarray, shape (3,)
        Spheroid centre in metres.
    a_m : float
        Semi-major axis length in metres.
    b_m : float
        Semi-minor axis length in metres.

    Returns
    -------
    major : ndarray, shape (n,)
    nabla : ndarray, shape (n,)
    phi : ndarray, shape (n,)
    emajor : ndarray, shape (n,)
        Projection of major unit vector onto sensor orientation.
    enabla : ndarray, shape (n,)
        Projection of nabla unit vector onto sensor orientation.
    ephi : ndarray, shape (n,)
        Projection of phi unit vector onto sensor orientation.
    hmajor : ndarray, shape (n,)
    hnabla : ndarray, shape (n,)
    hphi : ndarray, shape (n,)
    """
    # Work in mm
    v = (positions_m - center_m) * 1000.0
    a = a_m * 1000.0
    b = b_m * 1000.0
    n = orientations.copy()

    # Inputs are already in the right-handed Y-long frame.
    # Focus
    c = np.sqrt(a**2 - b**2)
    T = np.sum(v**2, axis=1) + c**2

    # Prolate coordinates
    major = np.sqrt(T + np.sqrt(T**2 - 4 * v[:, 1] ** 2 * c**2)) / np.sqrt(2)
    phi = np.arctan2(v[:, 2], v[:, 0])

    tmp = v[:, 1] / major
    tmp = np.clip(tmp, -1, 1)
    nabla = np.arccos(tmp)

    # Unit vector projections onto sensor orientations
    denom = np.sqrt(major**2 - c**2 * np.cos(nabla) ** 2)
    minor = np.sqrt(major**2 - c**2)

    emajor = (
        major * np.sin(nabla) * np.cos(phi) * n[:, 0]
        + major * np.sin(nabla) * np.sin(phi) * n[:, 2]
        + minor * np.cos(nabla) * n[:, 1]
    )
    emajor /= denom

    enabla = (
        minor * np.cos(nabla) * np.cos(phi) * n[:, 0]
        + minor * np.cos(nabla) * np.sin(phi) * n[:, 2]
        - major * np.sin(nabla) * n[:, 1]
    )
    enabla /= denom

    ephi = np.cos(phi) * n[:, 2] - np.sin(phi) * n[:, 0]

    # Metric coefficients
    hmajor = np.sqrt((major**2 - c**2 * np.cos(nabla) ** 2) / (major**2 - c**2))
    hnabla = np.sqrt(major**2 - c**2 * np.cos(nabla) ** 2)
    hphi = np.sqrt(major**2 - c**2) * np.sin(nabla)

    return major, nabla, phi, emajor, enabla, ephi, hmajor, hnabla, hphi


def _compute_radial_functions(
    major: np.ndarray, a: float, c: float, L: int, func: Callable
) -> np.ndarray:
    """Compute radial function for all (l, m) pairs.

    Parameters
    ----------
    major : ndarray, shape (n,)
    a, c : float
    L : int
    func : callable
        One of _qlm_hat, _d_qlm_hat_dmajor, _plm_hat, _d_plm_hat_dmajor.

    Returns
    -------
    result : ndarray, shape (n, L^2+2L)
    """
    n_cols = L**2 + 2 * L
    result = np.zeros((len(major), n_cols))
    count = 0
    for l in range(1, L + 1):
        for m in range(-l, l + 1):
            result[:, count] = func(major, a, c, l, m)
            count += 1
    return result


def _qlm_hat(major: np.ndarray, a: float, c: float, l: int, m: int) -> np.ndarray:
    """Internal radial function via infinite series.

    Translated from spm_ipharm.m lines 84-113.

    Parameters
    ----------
    major : ndarray, shape (n,)
        Major coordinate values (mm).
    a : float
        Semi-major axis (mm).
    c : float
        Focus distance (mm).
    l : int
        Degree.
    m : int
        Order (uses abs(m)).

    Returns
    -------
    qlm : ndarray, shape (n,)
    """
    m = abs(m)

    if c == 0:
        lt1t2 = (-l - m - 1) * np.log(major / a) + m / 2 * np.log(
            (major**2 - c**2) / (a**2 - c**2 + 1e-32)
        )
        return np.exp(lt1t2)

    # k = 0
    lg = gammaln((1 + l + m) / 2) + gammaln((2 + l + m) / 2) - gammaln(l + 1.5)
    F1 = np.full_like(major, np.exp(lg))
    F2 = np.exp(lg)

    k = 0
    F1_tmp = np.exp(lg + 2 * k * np.log(c / major))
    F2_tmp = np.exp(lg + 2 * k * np.log(c / a))
    F1 = F1_tmp.copy()
    F2_scalar = F2_tmp

    check_max = max(np.max(F1_tmp), F2_tmp)

    k = 1
    while check_max > 1e-32 and k < 5000:
        lg = (
            gammaln((1 + l + m) / 2 + k)
            + gammaln((2 + l + m) / 2 + k)
            - gammaln(l + 1.5 + k)
            - np.sum(np.log(np.arange(1, k + 1)))
        )
        F1_tmp = np.exp(lg + 2 * k * np.log(c / major))
        F1 += F1_tmp
        F2_tmp = np.exp(lg + 2 * k * np.log(c / a))
        F2_scalar += F2_tmp
        check_max = max(np.max(F1_tmp), F2_tmp)
        k += 1

    lt1t2 = (-l - m - 1) * np.log(major / a) + m / 2 * np.log(
        (major**2 - c**2) / (a**2 - c**2)
    )
    qlm = np.exp(lt1t2 + np.log(F1) - np.log(F2_scalar))

    return qlm


def _d_qlm_hat_dmajor(
    major: np.ndarray, a: float, c: float, l: int, m: int
) -> np.ndarray:
    """Derivative of internal radial function w.r.t. major.

    Translated from spm_ipharm.m lines 129-182.

    Parameters
    ----------
    major : ndarray, shape (n,)
    a, c : float
    l, m : int

    Returns
    -------
    dqlm : ndarray, shape (n,)
    """
    m = abs(m)
    c = c + 1e-32  # avoid log(0)

    # Compute F1, F2 (same series as _qlm_hat but with 1e-16 convergence)
    k = 0
    lg = (
        gammaln((1 + l + m) / 2 + k)
        + gammaln((2 + l + m) / 2 + k)
        - gammaln(l + 1.5 + k)
    )
    F1 = np.exp(lg + 2 * k * np.log(c / major))
    F2_scalar = np.exp(lg + 2 * k * np.log(c / a))

    check_max = max(
        np.max(np.exp(lg + 2 * k * np.log(c / major))),
        np.exp(lg + 2 * k * np.log(c / a)),
    )

    k = 1
    while check_max > 1e-16 and k < 5000:
        lg = (
            gammaln((1 + l + m) / 2 + k)
            + gammaln((2 + l + m) / 2 + k)
            - gammaln(l + 1.5 + k)
            - np.sum(np.log(np.arange(1, k + 1)))
        )
        F1_tmp = np.exp(lg + 2 * k * np.log(c / major))
        F1 += F1_tmp
        F2_tmp = np.exp(lg + 2 * k * np.log(c / a))
        F2_scalar += F2_tmp
        check_max = max(np.max(F1_tmp), F2_tmp)
        k += 1

    lt1t2 = (-l - m - 1) * np.log(major / a) + m / 2 * np.log(
        (major**2 - c**2) / (a**2 - c**2)
    )
    u = np.exp(lt1t2)
    v = F1 / F2_scalar

    # In MATLAB, dvdmajor is always 0 (the loop never executes).
    # We replicate this behavior exactly.
    dvdmajor = np.zeros_like(major)

    # Compute dudmajor
    minor = np.sqrt(major**2 - c**2)

    lt1 = (
        (-l - m - 2) * np.log(major)
        + m * np.log(minor)
        - (-l - m - 1) * np.log(a)
        - m / 2 * np.log(a**2 - c**2)
    )
    lt2 = (
        np.log(m + 1e-32)
        + (-l - m) * np.log(major)
        + (m - 2) * np.log(minor)
        - (-l - m - 1) * np.log(a)
        - m / 2 * np.log(a**2 - c**2)
    )

    dudmajor = (-l - m - 1) * np.exp(lt1) + np.exp(lt2)

    dqlm = u * dvdmajor + v * dudmajor

    return dqlm


def _plm_hat(major: np.ndarray, a: float, c: float, l: int, m: int) -> np.ndarray:
    """External radial function via finite series.

    Translated from spm_epharm.m lines 84-107.

    Parameters
    ----------
    major : ndarray, shape (n,)
        Major coordinate values (mm).
    a : float
        Semi-major axis (mm).
    c : float
        Focus distance (mm).
    l : int
        Degree.
    m : int
        Order (uses abs(m)).

    Returns
    -------
    plm : ndarray, shape (n,)
    """
    c = c + 1e-16  # avoid log(0)
    m = abs(m)

    # k = 0
    lg = gammaln(2 * l + 1) - gammaln(1) - gammaln(l + 1) - gammaln(l - m + 1)
    num = np.full_like(major, lg)
    denom = lg  # scalar

    for k in range(1, l // 2 + 1):
        if (l - 2 * k - m + 1) > 0:
            lg_k = (
                gammaln(2 * l - 2 * k + 1)
                - gammaln(k + 1)
                - gammaln(l - k + 1)
                - gammaln(l - 2 * k - m + 1)
            )
            lnumtmp = lg_k + 2 * k * np.log(c / major)
            ldenomtmp = lg_k + 2 * k * np.log(c / a)

            # Log-sum-exp with alternating signs
            num = num + np.log(1 + ((-1) ** k) * np.exp(lnumtmp - num))
            denom = denom + np.log(1 + ((-1) ** k) * np.exp(ldenomtmp - denom))

    series = num - denom
    lt1t2 = (l - m) * np.log(major / a) + m / 2 * np.log(
        (major**2 - c**2) / (a**2 - c**2)
    )
    plm = np.exp(lt1t2 + series)

    return plm


def _d_plm_hat_dmajor(
    major: np.ndarray, a: float, c: float, l: int, m: int
) -> np.ndarray:
    """Derivative of external radial function w.r.t. major.

    Translated from spm_epharm.m lines 122-171.

    Parameters
    ----------
    major : ndarray, shape (n,)
    a, c : float
    l, m : int

    Returns
    -------
    dplm : ndarray, shape (n,)
    """
    c = c + 1e-16
    m = abs(m)

    # u = exp(lt1t2)
    lt1t2 = (l - m) * np.log(major / a) + m / 2 * np.log(
        (major**2 - c**2) / (a**2 - c**2)
    )
    u = np.exp(lt1t2)

    # dudr
    minor = np.sqrt(major**2 - c**2)
    minorref = np.sqrt(a**2 - c**2)
    dudr1 = (
        np.log(np.maximum(l - m, 1e-32))
        + (l - m - 1) * np.log(major)
        + m * np.log(minor)
        - (l - m) * np.log(a)
        - m * np.log(minorref)
    )
    dudr2 = (
        np.log(np.maximum(m, 1e-32))
        + (l - m + 1) * np.log(major)
        + (m - 2) * np.log(minor)
        - (l - m) * np.log(a)
        - m * np.log(minorref)
    )
    dudr = np.exp(dudr1) + np.exp(dudr2)

    # v and dvdr
    lg0 = gammaln(2 * l + 1) - gammaln(1) - gammaln(l + 1) - gammaln(l - m + 1)
    num = np.full_like(major, lg0)
    denom = lg0
    num2 = np.zeros_like(major)

    for k in range(1, l // 2 + 1):
        if (l - 2 * k - m + 1) > 0:
            lg_k = (
                gammaln(2 * l - 2 * k + 1)
                - gammaln(k + 1)
                - gammaln(l - k + 1)
                - gammaln(l - 2 * k - m + 1)
            )

            lnumtmp = lg_k + 2 * k * np.log(c / major)
            num = num + np.log(1 + ((-1) ** k) * np.exp(lnumtmp - num))

            ldenomtmp = lg_k + 2 * k * np.log(c / a)
            denom = denom + np.log(1 + ((-1) ** k) * np.exp(ldenomtmp - denom))

            lnumtmp2 = (
                (-1) ** k
                * np.exp(lg_k)
                * (-2 * k)
                * (c / major) ** (2 * k)
                * (1 / major)
            )
            num2 += lnumtmp2

    v = np.exp(num - denom)
    dvdr = num2 / np.exp(denom)

    dplm = v * dudr + u * dvdr

    return dplm


def _compute_harmonic_basis(
    positions_m: np.ndarray,
    orientations: np.ndarray,
    a_m: float,
    b_m: float,
    L: int,
    center_m: np.ndarray,
    radial_func: Callable,
    radial_deriv_func: Callable,
) -> np.ndarray:
    """Compute prolate spheroidal harmonic basis (internal or external).

    Parameters
    ----------
    positions_m : ndarray, shape (n, 3)
        Sensor positions in metres.
    orientations : ndarray, shape (n, 3)
        Sensor orientations.
    a_m : float
        Semi-major axis in metres.
    b_m : float
        Semi-minor axis in metres.
    L : int
        Harmonic order.
    center_m : ndarray, shape (3,)
        Spheroid centre in metres.
    radial_func : callable
        Radial function (_qlm_hat or _plm_hat).
    radial_deriv_func : callable
        Radial derivative (_d_qlm_hat_dmajor or _d_plm_hat_dmajor).

    Returns
    -------
    harmonics : ndarray, shape (n, L^2+2L)
        Normalized harmonic basis.
    """
    # _cartesian_to_prolate works internally in mm; major and metric
    # coefficients are returned in mm.
    a = a_m * 1000.0
    b = b_m * 1000.0
    c = np.sqrt(a**2 - b**2)

    major, nabla, phi, emajor, enabla, ephi, hmajor, hnabla, hphi = (
        _cartesian_to_prolate(
            positions_m, orientations, center_m, a_m, b_m
        )
    )
    # major, hmajor, hnabla, hphi are already in mm

    # Spherical harmonics
    slm, dslm_dphi, dslm_dnabla = _spherical_harmonics(nabla, phi, L)

    # Radial functions (all in mm)
    rl = _compute_radial_functions(major, a, c, L, radial_func)
    drl = _compute_radial_functions(major, a, c, L, radial_deriv_func)

    # Prolate harmonic derivatives
    dpslm_dphi = rl * dslm_dphi
    dpslm_dnabla = rl * dslm_dnabla
    dpslm_dmajor = drl * slm

    # Gradient assembly
    if np.any(hphi == 0):
        raise ValueError("AMM: a sensor lies on a singular spheroidal pole.")
    Gphi = (ephi / hphi)[:, np.newaxis] * dpslm_dphi
    Gnabla = (enabla / hnabla)[:, np.newaxis] * dpslm_dnabla
    Gmajor = (emajor / hmajor)[:, np.newaxis] * dpslm_dmajor

    harmonics = Gmajor + Gphi + Gnabla

    if not np.isfinite(harmonics).all():
        raise ValueError("Non-finite AMM harmonic basis.")
    harmonics -= np.mean(harmonics, axis=0, keepdims=True)
    std = np.std(harmonics, axis=0, keepdims=True, ddof=1)
    if np.any(std == 0):
        raise ValueError("AMM: constant harmonic column; check sensor directions.")
    return harmonics / std
