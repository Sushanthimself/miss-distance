"""
src/conjunction_math.py
Encounter geometry: closest-approach refinement, RTN decomposition and an
estimated probability of collision (Pc).

All positions are TEME, in km; velocities in km/s; times are UTC Julian
dates split into (jd, fr) the way the ``sgp4`` library expects.

Limitations (stated in the UI as well): TLEs carry no covariance, so the
covariance used for Pc is an *assumption* that grows with TLE age. Treat Pc
as an indicator for ranking, not an operational number.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

SECONDS_PER_DAY = 86400.0


# ---------------------------------------------------------------------------
# Coarse-grid bracket detection
# ---------------------------------------------------------------------------
def find_minimum_brackets(dist: np.ndarray, rdot: np.ndarray) -> List[Tuple[int, int]]:
    """Return ``(k_lo, k_hi)`` index pairs that bracket a local minimum of the
    separation on a uniform grid.

    ``rdot`` is ``r_rel . v_rel`` (half the derivative of distance squared).
    A minimum lies in ``[k, k+1]`` when ``rdot`` goes from negative to
    non-negative. The window ends are one-sided minima: the start counts if
    the objects are already separating, the end if they are still closing.
    """
    n = len(dist)
    if n == 0:
        return []
    if n == 1:
        return [(0, 0)]
    brackets: List[Tuple[int, int]] = []
    if rdot[0] >= 0:
        brackets.append((0, 0))
    crossings = np.where((rdot[:-1] < 0) & (rdot[1:] >= 0))[0]
    brackets.extend((int(k), int(k) + 1) for k in crossings)
    if rdot[-1] < 0:
        brackets.append((n - 1, n - 1))
    return brackets


def bracket_lower_bound(d_lo: float, d_hi: float, vrel_kms: float,
                        dt_s: float, accel_guard_kms2: float) -> float:
    """Conservative lower bound on the true minimum distance inside a grid
    interval of length ``dt_s``.

    The minimum sits within ``dt/2`` of the nearer sample. Under
    constant relative velocity it can be at most ``|v| dt / 2`` closer than
    that sample; ``accel_guard`` adds ``0.5 a (dt/2)^2`` for curvature.
    """
    half = 0.5 * dt_s
    return min(d_lo, d_hi) - vrel_kms * half - 0.5 * accel_guard_kms2 * half * half


# ---------------------------------------------------------------------------
# Refinement
# ---------------------------------------------------------------------------
def _state(satrec, jd: float, fr: float) -> Tuple[np.ndarray, np.ndarray, int]:
    err, r, v = satrec.sgp4(jd, fr)
    return np.asarray(r), np.asarray(v), err


def _rel(sat_a, sat_b, jd: float, fr: float):
    ra, va, ea = _state(sat_a, jd, fr)
    rb, vb, eb = _state(sat_b, jd, fr)
    return ra, va, rb, vb, (ea or eb)


@dataclass
class RefinedApproach:
    jd: float
    fr: float                  # fraction; tca = jd + fr
    distance_km: float
    rel_speed_kms: float
    r_a: np.ndarray            # primary state at TCA (TEME)
    v_a: np.ndarray
    r_b: np.ndarray            # secondary state at TCA
    v_b: np.ndarray


def refine_tca(sat_a, sat_b, jd: float, fr_lo: float, fr_hi: float,
               tol_s: float = 1e-3, max_iter: int = 60) -> Optional[RefinedApproach]:
    """Find the time of closest approach of two ``sgp4.api.Satrec`` objects
    in ``[jd+fr_lo, jd+fr_hi]``.

    Uses bisection on the sign of ``r_rel . v_rel`` (zero at a minimum of
    distance), converging to ``tol_s`` seconds. A zero-length interval is
    an endpoint minimum and is just evaluated.
    """
    def rdot(fr: float) -> Tuple[float, int]:
        ra, va, rb, vb, err = _rel(sat_a, sat_b, jd, fr)
        return float(np.dot(rb - ra, vb - va)), err

    lo, hi = fr_lo, fr_hi
    if hi > lo:
        f_lo, e1 = rdot(lo)
        f_hi, e2 = rdot(hi)
        if e1 or e2:
            return None
        if f_lo < 0 <= f_hi:
            tol = tol_s / SECONDS_PER_DAY
            for _ in range(max_iter):
                if hi - lo <= tol:
                    break
                mid = 0.5 * (lo + hi)
                f_mid, err = rdot(mid)
                if err:
                    return None
                if f_mid < 0:
                    lo = mid
                else:
                    hi = mid
            fr_tca = 0.5 * (lo + hi)
        else:
            # Not a clean sign change (can happen with rounding); keep the closer end.
            ra, _, rb, _, _ = _rel(sat_a, sat_b, jd, lo)
            ra2, _, rb2, _, _ = _rel(sat_a, sat_b, jd, hi)
            fr_tca = lo if np.linalg.norm(rb - ra) <= np.linalg.norm(rb2 - ra2) else hi
    else:
        fr_tca = lo

    ra, va, rb, vb, err = _rel(sat_a, sat_b, jd, fr_tca)
    if err:
        return None
    return RefinedApproach(
        jd=jd, fr=fr_tca,
        distance_km=float(np.linalg.norm(rb - ra)),
        rel_speed_kms=float(np.linalg.norm(vb - va)),
        r_a=ra, v_a=va, r_b=rb, v_b=vb,
    )


# ---------------------------------------------------------------------------
# RTN frame
# ---------------------------------------------------------------------------
def rtn_basis(r: np.ndarray, v: np.ndarray) -> np.ndarray:
    """3x3 matrix whose *rows* are the R, T, N unit vectors of an orbit state."""
    R = r / np.linalg.norm(r)
    N = np.cross(r, v)
    N = N / np.linalg.norm(N)
    T = np.cross(N, R)
    return np.vstack([R, T, N])


def rtn_components(r_a: np.ndarray, v_a: np.ndarray, r_rel: np.ndarray) -> Tuple[float, float, float]:
    """Radial, in-track and cross-track parts of ``r_rel`` in the primary's RTN frame (km)."""
    comps = rtn_basis(r_a, v_a) @ r_rel
    return float(comps[0]), float(comps[1]), float(comps[2])


# ---------------------------------------------------------------------------
# Assumed covariance and Pc
# ---------------------------------------------------------------------------
def assumed_sigma_rtn(age_days: float, cov_cfg: Dict) -> np.ndarray:
    """1-sigma position uncertainty (km) in R, T, N for a TLE of the given age."""
    s0 = cov_cfg.get("sigma0_km", {})
    g = cov_cfg.get("growth_km_per_day", {})
    age = abs(age_days)
    return np.array([
        s0.get("radial", 0.1) + g.get("radial", 0.05) * age,
        s0.get("intrack", 0.5) + g.get("intrack", 1.0) * age,
        s0.get("crosstrack", 0.2) + g.get("crosstrack", 0.1) * age,
    ])


def covariance_eci(r: np.ndarray, v: np.ndarray, sigma_rtn: np.ndarray) -> np.ndarray:
    """Rotate a diagonal RTN covariance into the inertial (TEME) frame."""
    M = rtn_basis(r, v).T            # columns R, T, N
    return M @ np.diag(sigma_rtn ** 2) @ M.T


def estimate_pc(r_rel: np.ndarray, v_rel: np.ndarray, cov_combined: np.ndarray,
                hbr_km: float, n_r: int = 48, n_theta: int = 96) -> float:
    """2-D probability of collision (Foster/Chan short-encounter model).

    Projects the miss vector and the combined covariance onto the encounter
    plane (perpendicular to the relative velocity) and integrates the
    Gaussian over a disc of radius ``hbr_km`` with polar quadrature.
    """
    speed = np.linalg.norm(v_rel)
    if speed < 1e-9 or hbr_km <= 0:
        return 0.0
    z = v_rel / speed
    miss = r_rel - np.dot(r_rel, z) * z
    miss_norm = np.linalg.norm(miss)
    if miss_norm > 1e-12:
        x = miss / miss_norm
    else:
        x = np.cross(z, [1.0, 0.0, 0.0])
        if np.linalg.norm(x) < 1e-6:
            x = np.cross(z, [0.0, 1.0, 0.0])
        x = x / np.linalg.norm(x)
    y = np.cross(z, x)
    P = np.vstack([x, y])
    C = P @ cov_combined @ P.T
    det = float(np.linalg.det(C))
    if det <= 0:
        return 0.0
    Cinv = np.linalg.inv(C)
    m = np.array([miss_norm, 0.0])

    # Gauss-Legendre in radius, uniform in angle
    gl_x, gl_w = np.polynomial.legendre.leggauss(n_r)
    rr = 0.5 * hbr_km * (gl_x + 1.0)
    wr = 0.5 * hbr_km * gl_w
    th = np.linspace(0.0, 2 * np.pi, n_theta, endpoint=False)
    wt = 2 * np.pi / n_theta
    R, TH = np.meshgrid(rr, th, indexing="ij")
    U = np.stack([R * np.cos(TH), R * np.sin(TH)], axis=-1) - m
    q = np.einsum("...i,ij,...j->...", U, Cinv, U)
    f = np.exp(-0.5 * q) / (2 * np.pi * np.sqrt(det))
    pc = float(np.sum(f * R * wr[:, None]) * wt)
    return min(max(pc, 0.0), 1.0)
