"""
src/conjunction_math.py
Encounter geometry: closest-approach refinement, RTN decomposition and an
estimated probability of collision (Pc).

All positions are TEME, in km; velocities in km/s; times are UTC Julian
dates split into (jd, fr) the way the ``sgp4`` library expects.

Limitations (stated in the UI as well): TLEs carry no covariance, so the
covariance used for Pc is *modelled* from typical TLE errors, the orbit
period error and the drag forecast error (see tle_covariance_rtn). Treat Pc
as an indicator for ranking, not an operational number.
"""

from __future__ import annotations

import math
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
# TLE position uncertainty
# ---------------------------------------------------------------------------
# 1-sigma errors at the TLE epoch (km) and of the mean semi-major axis (km),
# per orbit regime. Approximate values in line with published TLE accuracy
# studies (e.g. Flohrer, Krag & Klinkrad 2008); scripts/calibrate_tle_errors.py
# fits them from two catalogs. Override any of them in settings.yaml.
DEFAULT_REGIME_ERRORS = {
    "leo":      {"radial": 0.15, "intrack": 0.6, "crosstrack": 0.2,  "sma": 0.010},
    "leo_high": {"radial": 0.10, "intrack": 0.4, "crosstrack": 0.15, "sma": 0.006},
    "meo":      {"radial": 0.5,  "intrack": 2.5, "crosstrack": 0.6,  "sma": 0.02},
    "geo":      {"radial": 0.6,  "intrack": 3.0, "crosstrack": 1.0,  "sma": 0.02},
    "heo":      {"radial": 1.0,  "intrack": 5.0, "crosstrack": 1.5,  "sma": 0.05},
}
DEFAULT_DENSITY_UNCERTAINTY = 0.2      # 1-sigma fractional error of the forecast drag


def orbit_regime(perigee_km: float, apogee_km: float, eccentricity: float) -> str:
    """leo (< 1000 km), leo_high (< 2000 km), meo, geo, or heo (e > 0.25)."""
    if eccentricity > 0.25:
        return "heo"
    mean_alt = 0.5 * (perigee_km + apogee_km)
    if mean_alt < 1000.0:
        return "leo"
    if mean_alt < 2000.0:
        return "leo_high"
    if mean_alt < 30000.0:
        return "meo"
    return "geo"


def regime_errors(regime: str, cov_cfg: Optional[Dict] = None) -> Dict[str, float]:
    user = ((cov_cfg or {}).get("regimes") or {}).get(regime) or {}
    return {**DEFAULT_REGIME_ERRORS[regime], **user}


def _ndot_rad_s2(line1: str) -> float:
    """|dn/dt| from TLE line 1 (columns 34-43 hold ndot/2 in rev/day²), in rad/s²."""
    try:
        ndot_half = float(line1[33:43])
    except (TypeError, ValueError):
        return 0.0
    return abs(2.0 * ndot_half) * 2.0 * np.pi / SECONDS_PER_DAY ** 2


def tle_covariance_rtn(sat, age_days: float, cov_cfg: Optional[Dict] = None) -> np.ndarray:
    """3x3 position covariance (km²) in the object's RTN frame, *age_days*
    from its TLE epoch (negative = before the epoch).

    Three physical terms:

    1. Error at the epoch: diagonal, per orbit regime.
    2. Semi-major-axis error σa. A wrong a means a wrong period, so the
       object drifts along track by δs = −1.5·n·δa·t while sitting δa off
       radially. The two are fully correlated (negative R–T correlation
       for t > 0).
    3. Drag forecast error. The air density is uncertain by a fraction k,
       so dn/dt is off by k·ṅ: the along-track error grows as ½·a·k·ṅ·t²
       and the radius falls by (2/3)·a·k·ṅ·t/n (again correlated).
    """
    errs = regime_errors(orbit_regime(sat.perigee_km, sat.apogee_km, sat.eccentricity), cov_cfg)
    t = float(age_days) * SECONDS_PER_DAY
    a = float(sat.semi_major_axis_km)
    n = float(sat.mean_motion_revday) * 2.0 * np.pi / SECONDS_PER_DAY        # rad/s

    C = np.diag([errs["radial"] ** 2, errs["intrack"] ** 2, errs["crosstrack"] ** 2])
    g = np.array([1.0, -1.5 * n * t, 0.0])
    C = C + errs["sma"] ** 2 * np.outer(g, g)

    k = float((cov_cfg or {}).get("density_uncertainty", DEFAULT_DENSITY_UNCERTAINTY))
    ndot = _ndot_rad_s2(getattr(sat, "line1", ""))
    if k > 0 and ndot > 0 and n > 0:
        d = np.array([-(2.0 / 3.0) * a * ndot * t / n, 0.5 * a * ndot * t * t, 0.0])
        C = C + k * k * np.outer(d, d)
    return C


def covariance_eci(r: np.ndarray, v: np.ndarray, cov_rtn: np.ndarray) -> np.ndarray:
    """Rotate an RTN covariance into the inertial (TEME) frame.

    *cov_rtn* is a 3x3 matrix, or a vector of three 1-sigma values for a
    diagonal one.
    """
    cov_rtn = np.asarray(cov_rtn, dtype=float)
    if cov_rtn.ndim == 1:
        cov_rtn = np.diag(cov_rtn ** 2)
    M = rtn_basis(r, v).T            # columns R, T, N
    return M @ cov_rtn @ M.T


def sigma_rtn(r: np.ndarray, v: np.ndarray, cov_eci: np.ndarray) -> np.ndarray:
    """1-sigma radial, in-track and cross-track spread of an inertial covariance."""
    M = rtn_basis(r, v)
    return np.sqrt(np.maximum(np.diag(M @ cov_eci @ M.T), 0.0))


# ---------------------------------------------------------------------------
# Probability of collision
# ---------------------------------------------------------------------------
@dataclass
class EncounterPlane:
    """The short-encounter view: everything perpendicular to the relative velocity."""
    P: np.ndarray        # 2x3, rows x (towards the miss) and y = z × x
    miss: np.ndarray     # 2-vector, km (x = miss distance, y = 0)
    cov: np.ndarray      # 2x2 combined covariance, km²


def encounter_plane(r_rel: np.ndarray, v_rel: np.ndarray, cov_combined: np.ndarray) -> Optional[EncounterPlane]:
    """Project the miss vector and combined covariance onto the encounter
    plane. None if the relative speed is ~0 (no short-encounter geometry)."""
    speed = np.linalg.norm(v_rel)
    if speed < 1e-9:
        return None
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
    return EncounterPlane(P=P, miss=np.array([miss_norm, 0.0]), cov=P @ cov_combined @ P.T)


_GL = {}


def _gauss_legendre(n: int):
    if n not in _GL:
        _GL[n] = np.polynomial.legendre.leggauss(n)
    return _GL[n]


def log_pc_2d(miss2: np.ndarray, cov2: np.ndarray, hbr_km: float,
              n_r: int = 48, n_theta: int = 96) -> float:
    """Natural log of the 2-D Pc: the Gaussian (mean *miss2*, covariance
    *cov2*) integrated over a disc of radius *hbr_km* at the origin.

    Polar quadrature (Gauss-Legendre in radius, uniform in angle), summed in
    log space so that very small probabilities do not underflow.
    """
    det = float(np.linalg.det(cov2))
    if hbr_km <= 0 or det <= 0:
        return -np.inf
    Cinv = np.linalg.inv(cov2)
    gl_x, gl_w = _gauss_legendre(n_r)
    rr = 0.5 * hbr_km * (gl_x + 1.0)
    wr = 0.5 * hbr_km * gl_w
    th = np.linspace(0.0, 2 * np.pi, n_theta, endpoint=False)
    R, TH = np.meshgrid(rr, th, indexing="ij")
    U = np.stack([R * np.cos(TH), R * np.sin(TH)], axis=-1) - np.asarray(miss2, dtype=float)
    q = np.einsum("...i,ij,...j->...", U, Cinv, U)
    log_terms = -0.5 * q + np.log(R * wr[:, None] * (2 * np.pi / n_theta))
    peak = float(np.max(log_terms))
    return peak + float(np.log(np.sum(np.exp(log_terms - peak)))) - np.log(2 * np.pi * np.sqrt(det))


def pc_2d(miss2: np.ndarray, cov2: np.ndarray, hbr_km: float, **kw) -> float:
    return float(min(max(np.exp(log_pc_2d(miss2, cov2, hbr_km, **kw)), 0.0), 1.0))


def estimate_pc(r_rel: np.ndarray, v_rel: np.ndarray, cov_combined: np.ndarray,
                hbr_km: float, n_r: int = 48, n_theta: int = 96) -> float:
    """2-D probability of collision (Foster/Chan short-encounter model).

    Projects the miss vector and the combined covariance onto the encounter
    plane (perpendicular to the relative velocity) and integrates the
    Gaussian over a disc of radius ``hbr_km``.
    """
    plane = encounter_plane(r_rel, v_rel, cov_combined)
    if plane is None or hbr_km <= 0:
        return 0.0
    return pc_2d(plane.miss, plane.cov, hbr_km, n_r=n_r, n_theta=n_theta)


@dataclass
class MaxPc:
    pc_max: float        # the largest Pc over any scaling of the covariance
    k_star: float        # sigma scale factor that gives it
    dilution: bool       # k* < 1: the real covariance is already "too big"


def max_pc(miss2: np.ndarray, cov2: np.ndarray, hbr_km: float,
           log10_k_range: Tuple[float, float] = (-3.0, 3.0), tol: float = 1e-3) -> MaxPc:
    """Alfano's maximum Pc: scale the covariance's sigmas by k (shape kept)
    and find the k that maximises Pc.

    If k* < 1 the event is in the *dilution region*: there the Pc is low
    because the position is poorly known, not because the objects are far
    apart, and better tracking could raise it towards ``pc_max``.

    For a small hard body Pc(k) ≈ HBR²/(2k²√det C)·exp(−q/2k²) with
    q = mᵀC⁻¹m, peaking at k₀ = √(q/2). A golden-section search on the full
    integral (coarse quadrature) refines k within a decade of k₀; the final
    value uses the full quadrature.
    """
    lo_lim, hi_lim = log10_k_range
    det = float(np.linalg.det(cov2))
    if hbr_km <= 0 or det <= 0:
        return MaxPc(0.0, 1.0, False)
    m = np.asarray(miss2, dtype=float)
    q = float(m @ np.linalg.solve(cov2, m))
    centre = min(max(0.5 * math.log10(max(q / 2.0, 1e-12)), lo_lim), hi_lim)
    lo, hi = max(lo_lim, centre - 1.0), min(hi_lim, centre + 1.0)

    def f(log10_k: float) -> float:
        return log_pc_2d(m, cov2 * 10.0 ** (2 * log10_k), hbr_km, n_r=16, n_theta=32)

    g = (math.sqrt(5.0) - 1.0) / 2.0
    c, d = hi - g * (hi - lo), lo + g * (hi - lo)
    fc, fd = f(c), f(d)
    while hi - lo > tol:
        if fc >= fd:
            hi, d, fd = d, c, fc
            c = hi - g * (hi - lo)
            fc = f(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + g * (hi - lo)
            fd = f(d)
    best = 0.5 * (lo + hi)
    k_star = 10.0 ** best
    pc = pc_2d(m, cov2 * k_star ** 2, hbr_km)
    return MaxPc(pc_max=pc, k_star=k_star, dilution=k_star < 1.0)
