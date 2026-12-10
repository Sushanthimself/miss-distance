"""
src/reentry.py
Orbital decay and re-entry prediction from the drag terms in a TLE.

Atmospheric drag shrinks a low orbit a little on every pass, and the thicker
air lower down makes it shrink faster and faster until the object falls back.
This module estimates when that happens:

1.  Drag model. Orbit-averaged Gauss equations for drag only, with the
    density at each point of the orbit taken from the CIRA-72 exponential
    atmosphere (Vallado, Fundamentals of Astrodynamics, table 8-4). They give
    the rate of change of the semi-major axis a and eccentricity e for a
    ballistic coefficient B = Cd·A/m (m²/kg).

2.  Calibration. The TLE says how fast the orbit is already decaying: its
    first derivative of mean motion (ndot). That fixes B for this object
    *and* absorbs the difference between the textbook atmosphere and today's
    solar activity. When ndot is missing or unusable, B comes from the SGP4
    drag term B* (B = 12.741621·B*), which is noisier.

3.  Integration. a and e are stepped forward (midpoint rule, step sizes tied
    to the local density scale height) until the mean altitude drops below
    120 km or the perigee below 85 km. From there the final plunge takes
    less than one revolution.

Accuracy: TLE-based lifetime estimates are rough. The usual rule of thumb is
±20–30 % of the time remaining (±30 % is used here, ±50 % from B*), more for highly elliptical orbits where the
Sun and Moon move the perigee (not modelled here). Satellites that hold their
orbit with thrusters do not follow these predictions while they are active.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np

MU = 3.986004418e14          # m^3 / s^2
R_E = 6378.137e3             # m
SECONDS_PER_DAY = 86400.0

REENTRY_MEAN_ALT_KM = 120.0  # below this mean altitude the object is down within a revolution
PERIGEE_FLOOR_KM = 85.0      # ... and the same for a perigee this deep
BSTAR_TO_B = 12.741621       # Cd·A/m (m²/kg) per unit B* (1/Earth radii), Vallado eq. 8-3
B_RANGE_NDOT = (1e-4, 1.0)   # plausible Cd·A/m (m²/kg) from ndot
B_RANGE_BSTAR = (1e-5, 2.0)
DRAG_PERIGEE_LIMIT_KM = 2000.0   # above this perigee, drag is negligible on any timescale
# Cd·A/m above which the decay is probably not natural (thrusters, or very light debris)
HEAVY_DRAG_B = {"PAYLOAD": 0.3, "ROCKET_BODY": 0.1, "UNKNOWN": 0.5, "DEBRIS": 1.0}

# CIRA-72 exponential atmosphere: base altitude (km), density (kg/m³), scale height (km)
_ATMOS = np.array([
    (0, 1.225, 7.249), (25, 3.899e-2, 6.349), (30, 1.774e-2, 6.682), (40, 3.972e-3, 7.554),
    (50, 1.057e-3, 8.382), (60, 3.206e-4, 7.714), (70, 8.770e-5, 6.549), (80, 1.905e-5, 5.799),
    (90, 3.396e-6, 5.382), (100, 5.297e-7, 5.877), (110, 9.661e-8, 7.263), (120, 2.438e-8, 9.473),
    (130, 8.484e-9, 12.636), (140, 3.845e-9, 16.149), (150, 2.070e-9, 22.523), (180, 5.464e-10, 29.740),
    (200, 2.789e-10, 37.105), (250, 7.248e-11, 45.546), (300, 2.418e-11, 53.628), (350, 9.518e-12, 53.298),
    (400, 3.725e-12, 58.515), (450, 1.585e-12, 60.828), (500, 6.967e-13, 63.822), (600, 1.454e-13, 71.835),
    (700, 3.614e-14, 88.667), (800, 1.170e-14, 124.64), (900, 5.245e-15, 181.05), (1000, 3.019e-15, 268.00),
])
_BASE, _RHO0, _H = _ATMOS[:, 0], _ATMOS[:, 1], _ATMOS[:, 2]

# Eccentric-anomaly samples for the orbit average
_N_E = 48
_COS_E = np.cos((np.arange(_N_E) + 0.5) * 2.0 * math.pi / _N_E)


def density(h_km) -> np.ndarray:
    """Atmospheric density (kg/m³) at geometric altitude *h_km*."""
    h = np.maximum(np.asarray(h_km, dtype=float), 0.0)
    i = np.clip(np.searchsorted(_BASE, h, side="right") - 1, 0, len(_BASE) - 1)
    return _RHO0[i] * np.exp(-(h - _BASE[i]) / _H[i])


def scale_height_km(h_km) -> np.ndarray:
    h = np.maximum(np.asarray(h_km, dtype=float), 0.0)
    return _H[np.clip(np.searchsorted(_BASE, h, side="right") - 1, 0, len(_BASE) - 1)]


def decay_rates(a_m, e, B, density_fn=density):
    """Orbit-averaged drag rates: da/dt (m/s) and de/dt (1/s).

    Gauss's equations with a tangential drag acceleration ½·ρ·B·v², averaged
    over one revolution (uniform in mean anomaly, sampled in eccentric anomaly).
    """
    a = np.asarray(a_m, dtype=float)[:, None]
    ecc = np.asarray(e, dtype=float)[:, None]
    ce = _COS_E[None, :]
    one_m = 1.0 - ecc * ce                    # r/a, also dM/dE
    r = a * one_m
    v = np.sqrt(MU / a * (1.0 + ecc * ce) / one_m)
    rho = density_fn((r - R_E) / 1000.0)
    da = -(a * a * rho * v ** 3 / MU) * one_m
    de = -(rho * v * ce * (1.0 - ecc * ecc) / one_m) * one_m
    B = np.asarray(B, dtype=float)
    return B * da.mean(axis=1), B * de.mean(axis=1)


def _tle_exp(field: str) -> float:
    """Decode the TLE 'assumed decimal point' format, e.g. ' 25227-3' -> 0.25227e-3."""
    s = field.strip()
    if not s:
        return 0.0
    sign = -1.0 if s[0] == "-" else 1.0
    s = s.lstrip("+-")
    mant, exp = (s[:-2], s[-2:]) if len(s) > 2 and s[-2] in "+-" else (s, "0")
    try:
        return sign * float("0." + mant.replace(" ", "")) * 10.0 ** int(exp)
    except ValueError:
        return 0.0


def tle_drag_terms(line1: str) -> tuple[float, float]:
    """(ndot/2 in rev/day², B* in 1/Earth radii) from TLE line 1."""
    try:
        ndot_half = float(line1[33:43])
    except ValueError:
        ndot_half = 0.0
    return ndot_half, _tle_exp(line1[53:61])


# ---------------------------------------------------------------------------
# Prediction
# ---------------------------------------------------------------------------
@dataclass
class DecayEstimate:
    norad_id: int
    lifetime_days: Optional[float]      # from the TLE epoch; None = not within the horizon
    method: str                         # "ndot", "bstar", "elements" or "none"
    ballistic_m2kg: Optional[float]
    uncertainty_frac: float             # ± fraction of the time from epoch to re-entry
    confidence: str                     # MEDIUM or LOW
    notes: List[str] = field(default_factory=list)
    curve: Optional[list] = None        # [(days from epoch, perigee km, apogee km)]

    def window_days(self) -> Optional[tuple[float, float]]:
        if self.lifetime_days is None:
            return None
        half = max(self.lifetime_days * self.uncertainty_frac, 2.0 / 24.0)
        return max(0.0, self.lifetime_days - half), self.lifetime_days + half


def _ballistic(a_km, e, n_revday, ndot_half, bstar):
    """Calibrated Cd·A/m per object and the method that produced it."""
    a_m = np.asarray(a_km, dtype=float) * 1000.0
    n = np.asarray(n_revday, dtype=float) * 2.0 * math.pi / SECONDS_PER_DAY
    ndot = 2.0 * np.asarray(ndot_half, dtype=float) * 2.0 * math.pi / SECONDS_PER_DAY ** 2
    da_obs = -(2.0 / 3.0) * a_m * ndot / n                 # m/s
    da_unit, _ = decay_rates(a_m, e, np.ones_like(a_m))     # m/s per (m²/kg)
    with np.errstate(divide="ignore", invalid="ignore"):
        b_ndot = np.where(da_unit < 0, da_obs / da_unit, np.nan)
    b_bstar = BSTAR_TO_B * np.asarray(bstar, dtype=float)

    ok_n = np.isfinite(b_ndot) & (b_ndot >= B_RANGE_NDOT[0]) & (b_ndot <= B_RANGE_NDOT[1])
    ok_b = (b_bstar >= B_RANGE_BSTAR[0]) & (b_bstar <= B_RANGE_BSTAR[1])
    B = np.where(ok_n, b_ndot, np.where(ok_b, b_bstar, np.nan))
    method = np.where(ok_n, "ndot", np.where(ok_b, "bstar", "none"))
    return B, method


def _integrate(a_m, e, B, max_s, record=False, max_steps=6000, density_fn=density):
    """Step every orbit forward until it re-enters or *max_s* seconds pass."""
    a, e = a_m.astype(float).copy(), e.astype(float).copy()
    n = len(a)
    t = np.zeros(n)
    life = np.full(n, np.inf)
    curves = [[(0.0, a[i] * (1 - e[i]), a[i] * (1 + e[i]))] for i in range(n)] if record else None

    def down(A, E):
        return ((A - R_E) / 1000.0 < REENTRY_MEAN_ALT_KM) | ((A * (1 - E) - R_E) / 1000.0 < PERIGEE_FLOOR_KM)

    hit0 = down(a, e)
    life[hit0] = 0.0
    active = ~hit0 & np.isfinite(B) & (B > 0)
    for _ in range(max_steps):
        idx = np.nonzero(active & (t < max_s))[0]
        if not len(idx):
            break
        A, E, Bb = a[idx], e[idx], B[idx]
        da, de = decay_rates(A, E, Bb, density_fn)
        dq = da * (1 - E) - A * de                       # perigee radius rate
        H = scale_height_km((A * (1 - E) - R_E) / 1000.0) * 1000.0
        with np.errstate(divide="ignore"):
            dt = np.minimum(0.01 * (A - R_E) / np.abs(da), 0.2 * H / np.abs(dq))
        dt = np.clip(np.nan_to_num(dt, nan=max_s, posinf=max_s), 30.0, None)
        dt = np.minimum(dt, max_s - t[idx])
        da2, de2 = decay_rates(A + 0.5 * dt * da, np.clip(E + 0.5 * dt * de, 0.0, 0.99), Bb, density_fn)
        a[idx] = A + dt * da2
        e[idx] = np.clip(E + dt * de2, 0.0, 0.99)
        t[idx] += dt
        hit = down(a[idx], e[idx])
        life[idx[hit]] = t[idx[hit]]
        active[idx[hit]] = False
        if record:
            for k, i in enumerate(idx):
                curves[i].append((t[i], a[i] * (1 - e[i]), a[i] * (1 + e[i])))
    return life, curves


def estimate_decay(sats: Sequence, max_days: float = 365.0, record_curve: bool = False) -> List[DecayEstimate]:
    """Re-entry estimates for TLE records (anything with line1, norad_id,
    semi_major_axis_km, eccentricity, mean_motion_revday, perigee_km, apogee_km)."""
    if not sats:
        return []
    drag = [tle_drag_terms(s.line1) for s in sats]
    a_km = np.array([s.semi_major_axis_km for s in sats])
    e = np.array([s.eccentricity for s in sats])
    n_rev = np.array([s.mean_motion_revday for s in sats])
    B, method = _ballistic(a_km, e, n_rev, [d[0] for d in drag], [d[1] for d in drag])

    perigee = np.array([s.perigee_km for s in sats])
    in_drag = perigee < DRAG_PERIGEE_LIMIT_KM
    B = np.where(in_drag, B, np.nan)
    life_s, curves = _integrate(a_km * 1000.0, e, B, max_days * SECONDS_PER_DAY, record=record_curve)

    out = []
    for i, s in enumerate(sats):
        notes = []
        m = str(method[i]) if in_drag[i] else "none"
        life = life_s[i] / SECONDS_PER_DAY if np.isfinite(life_s[i]) else None
        if life == 0.0 and perigee[i] < PERIGEE_FLOOR_KM:
            m = "elements"
            notes.append(f"The elements already put the perigee at {perigee[i]:.0f} km.")
        eccentric = s.apogee_km > 2000.0
        frac = 0.3 if m in ("ndot", "elements") else 0.5
        low = eccentric or m not in ("ndot", "elements")
        if eccentric:
            frac = 0.5
            notes.append("Highly elliptical orbit: the Sun and Moon also move the perigee, which is not modelled.")
        if m == "bstar":
            notes.append("The TLE has no usable decay rate, so drag comes from the noisier B* term.")
        if np.isfinite(B[i]) and B[i] > HEAVY_DRAG_B.get(getattr(s, "object_type", ""), 1.0):
            low = True
            notes.append("The orbit is dropping faster than drag alone explains: it may be lowered with "
                         "thrusters (a controlled de-orbit), so the timing is up to the operator.")
        if m == "none":
            notes.append("Drag is negligible at this altitude." if not in_drag[i]
                         else "The TLE carries no usable drag information.")
        curve = None
        if record_curve and curves is not None:
            pts = curves[i]
            step = max(1, len(pts) // 240)
            pts = pts[::step] + ([pts[-1]] if (len(pts) - 1) % step else [])
            curve = [(round(t / SECONDS_PER_DAY, 5), round((q - R_E) / 1000.0, 2), round((Q - R_E) / 1000.0, 2))
                     for t, q, Q in pts]
        out.append(DecayEstimate(
            norad_id=s.norad_id,
            lifetime_days=life,
            method=m,
            ballistic_m2kg=float(B[i]) if np.isfinite(B[i]) else None,
            uncertainty_frac=frac,
            confidence="LOW" if low or m == "none" else "MEDIUM",
            notes=notes,
            curve=curve,
        ))
    return out


def watch_candidates(catalog: Sequence, perigee_max_km: float = 700.0) -> list:
    """Objects low enough that drag could bring them down within about a year."""
    return [s for s in catalog if s.perigee_km < perigee_max_km]
