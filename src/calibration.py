"""
src/calibration.py
Fit the TLE error model of src/conjunction_math.tle_covariance_rtn from data.

Take two catalogs a few days apart. For every object in both, propagate the
older TLE to the newer TLE's epoch and compare it with the newer TLE there,
in the newer state's RTN frame. The newer TLE is not truth either, so each
residual carries the epoch error twice:

    δR² ≈ 2·σR² + σa² + k²·((2/3)·a·ṅ·t/n)²
    δT² ≈ 2·σT² + σa²·(1.5·n·t)² + k²·(½·a·ṅ·t²)²
    δN² ≈ 2·σN²

with t the age of the older TLE. These are linear in the unknown variances,
so a non-negative least-squares fit per orbit regime recovers them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Sequence

import numpy as np

from src.conjunction_math import SECONDS_PER_DAY, _ndot_rad_s2, orbit_regime, rtn_basis
from src.propagate import satrec_from_lines


@dataclass
class Residual:
    regime: str
    age_days: float
    n_rad_s: float
    a_km: float
    ndot_rad_s2: float
    dr: float          # km, older TLE minus newer, newer's RTN frame
    dt: float
    dn: float


def residuals(old_catalog: Sequence, new_catalog: Sequence,
              min_age_days: float = 0.1, max_age_days: float = 30.0) -> List[Residual]:
    """RTN differences of the older TLE propagated to the newer TLE's epoch."""
    new_by_id = {s.norad_id: s for s in new_catalog}
    out: List[Residual] = []
    for old in old_catalog:
        new = new_by_id.get(old.norad_id)
        if new is None:
            continue
        age = new.epoch_jd - old.epoch_jd
        if not (min_age_days <= age <= max_age_days):
            continue
        try:
            rec_old = satrec_from_lines(old.line1, old.line2)
            rec_new = satrec_from_lines(new.line1, new.line2)
        except Exception:
            continue
        jd = math.floor(new.epoch_jd - 0.5) + 0.5
        fr = new.epoch_jd - jd
        e1, r1, _ = rec_old.sgp4(jd, fr)
        e2, r2, v2 = rec_new.sgp4(jd, fr)
        if e1 or e2:
            continue
        d = rtn_basis(np.asarray(r2), np.asarray(v2)) @ (np.asarray(r1) - np.asarray(r2))
        out.append(Residual(
            regime=orbit_regime(old.perigee_km, old.apogee_km, old.eccentricity),
            age_days=age,
            n_rad_s=old.mean_motion_revday * 2 * math.pi / SECONDS_PER_DAY,
            a_km=old.semi_major_axis_km,
            ndot_rad_s2=_ndot_rad_s2(old.line1),
            dr=float(d[0]), dt=float(d[1]), dn=float(d[2]),
        ))
    return out


def _nnls(X: np.ndarray, y: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Weighted least squares with non-negative coefficients (few columns:
    drop the most negative and refit)."""
    sw = np.sqrt(w)
    active = list(range(X.shape[1]))
    coef = np.zeros(X.shape[1])
    while active:
        sol, *_ = np.linalg.lstsq(X[:, active] * sw[:, None], y * sw, rcond=None)
        if np.all(sol >= 0):
            coef[active] = sol
            break
        active.pop(int(np.argmin(sol)))
    return coef


def _variance_fit(X: np.ndarray, sq: np.ndarray, iterations: int = 6, clip: float = 25.0):
    """Fit sq ≈ X·coef where sq are squared Gaussian residuals.

    A squared residual has variance 2·σ⁴, so rows are weighted by
    1/predicted² (iteratively reweighted), and residuals beyond 5σ of their
    own prediction (manoeuvres, cross-tagged TLEs) are dropped.
    """
    keep = np.ones(len(sq), dtype=bool)
    coef = _nnls(X, sq, np.ones(len(sq)))
    for _ in range(iterations):
        pred = np.maximum((X * coef).sum(axis=1), 1e-12)
        keep = sq <= clip * pred
        coef = _nnls(X[keep], sq[keep], 1.0 / pred[keep] ** 2)
    return coef, keep


def fit_error_model(rows: Sequence[Residual], min_objects: int = 30) -> Dict[str, Dict[str, float]]:
    """Per-regime fit: {regime: {radial, intrack, crosstrack, sma, density_uncertainty, objects}}."""
    fits: Dict[str, Dict[str, float]] = {}
    for regime in sorted({r.regime for r in rows}):
        sel = [r for r in rows if r.regime == regime]
        if len(sel) < min_objects:
            continue
        t = np.array([r.age_days for r in sel]) * SECONDS_PER_DAY
        n = np.array([r.n_rad_s for r in sel])
        a = np.array([r.a_km for r in sel])
        nd = np.array([r.ndot_rad_s2 for r in sel])
        dr, dt, dn = (np.array([getattr(r, c) for r in sel]) for c in ("dr", "dt", "dn"))

        # in-track: 2σT², σa², k²
        Xt = np.column_stack([np.full_like(t, 2.0), (1.5 * n * t) ** 2, (0.5 * a * nd * t * t) ** 2])
        (var_t0, var_a, k2), keep = _variance_fit(Xt, dt ** 2)
        # radial: 2σR², with the σa and drag parts known from the in-track fit
        known_r = var_a + k2 * ((2.0 / 3.0) * a * nd * t / n) ** 2
        (var_r0,), _ = _variance_fit(np.full((len(t), 1), 2.0), np.maximum(dr ** 2 - known_r, 0.0))
        (var_n0,), _ = _variance_fit(np.full((len(t), 1), 2.0), dn ** 2)
        fits[regime] = {
            "radial": round(math.sqrt(var_r0), 4),
            "intrack": round(math.sqrt(var_t0), 4),
            "crosstrack": round(math.sqrt(var_n0), 4),
            "sma": round(math.sqrt(var_a), 5),
            "density_uncertainty": round(math.sqrt(k2), 3),
            "objects": int(keep.sum()),
        }
    return fits


def to_yaml(fits: Dict[str, Dict[str, float]]) -> str:
    """A covariance block for config/settings.yaml."""
    leo = fits.get("leo") or next(iter(fits.values()), None)
    lines = ["covariance:", "  hard_body_radius_m: auto"]
    if leo and leo["density_uncertainty"] > 0:
        lines.append(f"  density_uncertainty: {leo['density_uncertainty']}")
    lines.append("  regimes:")
    for regime, f in fits.items():
        lines.append(f"    {regime + ':':9s} {{radial: {f['radial']}, intrack: {f['intrack']}, "
                     f"crosstrack: {f['crosstrack']}, sma: {f['sma']}}}   # {f['objects']} objects")
    return "\n".join(lines)
