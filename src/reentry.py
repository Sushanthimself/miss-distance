"""
src/reentry.py
Orbital decay and re-entry prediction from the drag terms in a TLE.

Atmospheric drag shrinks a low orbit a little on every pass, and the thicker
air lower down makes it shrink faster and faster until the object falls back.
This module estimates when that happens:

1.  Drag model. Orbit-averaged Gauss equations for drag only. They give
    the rate of change of the semi-major axis a and eccentricity e for a
    ballistic coefficient B = Cd·A/m (m²/kg). The density at each point of
    the orbit comes from src/atmosphere.py: NRLMSIS 2.1 averaged along an
    orbit of the object's inclination, for the solar flux and geomagnetic
    activity forecast at that date (so a decay that runs into solar maximum
    speeds up), with the air co-rotating with the Earth.

2.  Calibration. The TLE says how fast the orbit is already decaying: its
    first derivative of mean motion (ndot). Matching it against the model
    density at the TLE epoch fixes B for this object. When ndot is missing or
    unusable, B comes from the SGP4 drag term B* (B = 12.741621·B*), which is
    noisier.

3.  Integration. a and e are stepped forward (midpoint rule, step sizes tied
    to the local density scale height) until the mean altitude drops below
    120 km or the perigee below 85 km. From there the final plunge takes
    less than one revolution.

Accuracy: TLE-based lifetime estimates are rough. The window reported is a
fixed fraction of the time remaining (DEFAULT_WINDOW, or reentry.window in
settings.yaml), wider for B* and for highly elliptical orbits where the Sun
and Moon move the perigee (not modelled here). scripts/backtest_reentry.py
measures it against re-entries that have since happened. Satellites that hold their
orbit with thrusters do not follow these predictions while they are active.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np

from src import atmosphere
from src.atmosphere import DEFAULT_INCL, cira_density, scale_height_km

MU = 3.986004418e14          # m^3 / s^2
R_E = 6378.137e3             # m
SECONDS_PER_DAY = 86400.0

REENTRY_MEAN_ALT_KM = 120.0  # below this mean altitude the object is down within a revolution
PERIGEE_FLOOR_KM = 85.0      # ... and the same for a perigee this deep
BSTAR_TO_B = 12.741621       # Cd·A/m (m²/kg) per unit B* (1/Earth radii), Vallado eq. 8-3
B_RANGE_NDOT = (1e-4, 1.0)   # plausible Cd·A/m (m²/kg) from ndot
B_RANGE_BSTAR = (1e-5, 2.0)
DRAG_PERIGEE_LIMIT_KM = 2000.0   # above this perigee, drag is negligible on any timescale
# ± fraction of the remaining time reported as the prediction window, by how
# B was found (settings.yaml reentry.window overrides; see scripts/backtest_reentry.py)
DEFAULT_WINDOW = {"ndot": 0.3, "bstar": 0.5, "eccentric": 0.5}
# Cd·A/m above which the decay is probably not natural (thrusters, or very light debris)
HEAVY_DRAG_B = {"PAYLOAD": 0.3, "ROCKET_BODY": 0.1, "UNKNOWN": 0.5, "DEBRIS": 1.0}

# Eccentric-anomaly samples for the orbit average
_N_E = 48
_COS_E = np.cos((np.arange(_N_E) + 0.5) * 2.0 * math.pi / _N_E)

density = cira_density          # the static CIRA-72 table, kept for callers and tests


class _FunctionModel:
    """Adapter so a plain density(h_km) function can stand in for a model."""
    corotation = False

    def __init__(self, fn):
        self.fn = fn
        self.name = getattr(fn, "__name__", "custom")

    def density(self, h_km, incl_deg=None, t_unix=None):
        return self.fn(h_km)


def _model(density_fn):
    if density_fn is None:
        return atmosphere.default_model()
    return density_fn if hasattr(density_fn, "density") else _FunctionModel(density_fn)


def decay_rates(a_m, e, B, density_fn=None, incl_deg=None, t_unix=None):
    """Orbit-averaged drag rates: da/dt (m/s) and de/dt (1/s).

    Gauss's equations with a tangential drag acceleration ½·ρ·B·v², averaged
    over one revolution (uniform in mean anomaly, sampled in eccentric
    anomaly). *density_fn* is an atmosphere model (src/atmosphere.py; default
    the process-wide one) or a plain function of altitude. *incl_deg* and
    *t_unix* (per object) select the orbit-averaged density for that
    inclination and the space weather at that time. Models that co-rotate
    with the Earth scale drag by (1 − r·ω⊕·cos i / v)².
    """
    model = _model(density_fn)
    a = np.asarray(a_m, dtype=float)[:, None]
    ecc = np.asarray(e, dtype=float)[:, None]
    ce = _COS_E[None, :]
    one_m = 1.0 - ecc * ce                    # r/a, also dM/dE
    r = a * one_m
    v = np.sqrt(MU / a * (1.0 + ecc * ce) / one_m)
    rho = model.density((r - R_E) / 1000.0, incl_deg, t_unix)
    if getattr(model, "corotation", False):
        cos_i = np.cos(np.radians(np.asarray(DEFAULT_INCL if incl_deg is None else incl_deg, dtype=float)))
        cos_i = np.broadcast_to(cos_i, (a.shape[0],))[:, None]
        rho = rho * (1.0 - r * atmosphere.OMEGA_EARTH * cos_i / v) ** 2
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


def _ballistic(a_km, e, n_revday, ndot_half, bstar, incl_deg=None, t_unix=None, density_fn=None):
    """Calibrated Cd·A/m per object and the method that produced it. The
    observed decay rate is matched against the model atmosphere at the TLE
    epoch (*t_unix*), for the object's inclination."""
    a_m = np.asarray(a_km, dtype=float) * 1000.0
    n = np.asarray(n_revday, dtype=float) * 2.0 * math.pi / SECONDS_PER_DAY
    ndot = 2.0 * np.asarray(ndot_half, dtype=float) * 2.0 * math.pi / SECONDS_PER_DAY ** 2
    da_obs = -(2.0 / 3.0) * a_m * ndot / n                 # m/s
    da_unit, _ = decay_rates(a_m, e, np.ones_like(a_m), density_fn, incl_deg, t_unix)    # m/s per (m²/kg)
    with np.errstate(divide="ignore", invalid="ignore"):
        b_ndot = np.where(da_unit < 0, da_obs / da_unit, np.nan)
    b_bstar = BSTAR_TO_B * np.asarray(bstar, dtype=float)

    ok_n = np.isfinite(b_ndot) & (b_ndot >= B_RANGE_NDOT[0]) & (b_ndot <= B_RANGE_NDOT[1])
    ok_b = (b_bstar >= B_RANGE_BSTAR[0]) & (b_bstar <= B_RANGE_BSTAR[1])
    B = np.where(ok_n, b_ndot, np.where(ok_b, b_bstar, np.nan))
    method = np.where(ok_n, "ndot", np.where(ok_b, "bstar", "none"))
    return B, method


def _integrate(a_m, e, B, max_s, record=False, max_steps=6000, density_fn=None, incl_deg=None, t0_unix=None):
    """Step every orbit forward until it re-enters or *max_s* seconds pass.
    *t0_unix* (per object) is the start time, so the density follows the
    predicted space weather; None keeps the model's default conditions."""
    model = _model(density_fn)
    a, e = a_m.astype(float).copy(), e.astype(float).copy()
    n = len(a)
    incl = None if incl_deg is None else np.broadcast_to(np.asarray(incl_deg, dtype=float), (n,))
    t0 = None if t0_unix is None else np.broadcast_to(np.asarray(t0_unix, dtype=float), (n,))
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
        inc = None if incl is None else incl[idx]
        now = None if t0 is None else t0[idx] + t[idx]
        da, de = decay_rates(A, E, Bb, model, inc, now)
        dq = da * (1 - E) - A * de                       # perigee radius rate
        H = scale_height_km((A * (1 - E) - R_E) / 1000.0) * 1000.0
        with np.errstate(divide="ignore"):
            dt = np.minimum(0.01 * (A - R_E) / np.abs(da), 0.2 * H / np.abs(dq))
        dt = np.clip(np.nan_to_num(dt, nan=max_s, posinf=max_s), 30.0, None)
        dt = np.minimum(dt, max_s - t[idx])
        mid = None if now is None else now + 0.5 * dt
        da2, de2 = decay_rates(A + 0.5 * dt * da, np.clip(E + 0.5 * dt * de, 0.0, 0.99), Bb, model, inc, mid)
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


def orbit_lifetimes_days(a_km, e, B, max_days: float, incl_deg=None, t0_unix=None, density_fn=None) -> np.ndarray:
    """Days until re-entry for orbits with ballistic coefficients *B*
    (Cd·A/m, m²/kg) starting at *t0_unix*; inf if not within *max_days* or
    above the drag region."""
    a_km = np.asarray(a_km, dtype=float)
    e = np.clip(np.asarray(e, dtype=float), 0.0, 0.99)
    B = np.asarray(B, dtype=float)
    perigee = a_km * (1 - e) - R_E / 1000.0
    B = np.where(perigee < DRAG_PERIGEE_LIMIT_KM, B, np.nan)
    life, _ = _integrate(a_km * 1000.0, e, B, max_days * SECONDS_PER_DAY,
                         density_fn=density_fn, incl_deg=incl_deg, t0_unix=t0_unix)
    return life / SECONDS_PER_DAY


def _epoch_unix(s) -> Optional[float]:
    jd = getattr(s, "epoch_jd", None)
    return None if jd is None else (float(jd) - 2440587.5) * SECONDS_PER_DAY


def estimate_decay(sats: Sequence, max_days: float = 365.0, record_curve: bool = False,
                   density_fn=None, window: Optional[dict] = None) -> List[DecayEstimate]:
    """Re-entry estimates for TLE records (anything with line1, norad_id,
    semi_major_axis_km, eccentricity, mean_motion_revday, perigee_km,
    apogee_km; inclination_deg and epoch_jd when available).

    *window* sets the ± fraction of the remaining time reported as the
    uncertainty, by method: {"ndot": 0.3, "bstar": 0.5, "eccentric": 0.5}."""
    if not sats:
        return []
    win = {**DEFAULT_WINDOW, **(window or {})}
    model = _model(density_fn)
    drag = [tle_drag_terms(s.line1) for s in sats]
    a_km = np.array([s.semi_major_axis_km for s in sats])
    e = np.array([s.eccentricity for s in sats])
    n_rev = np.array([s.mean_motion_revday for s in sats])
    incl = np.array([float(getattr(s, "inclination_deg", DEFAULT_INCL)) for s in sats])
    epochs = [_epoch_unix(s) for s in sats]
    t0 = None if any(t is None for t in epochs) else np.array(epochs)
    B, method = _ballistic(a_km, e, n_rev, [d[0] for d in drag], [d[1] for d in drag], incl, t0, model)

    perigee = np.array([s.perigee_km for s in sats])
    in_drag = perigee < DRAG_PERIGEE_LIMIT_KM
    B = np.where(in_drag, B, np.nan)
    life_s, curves = _integrate(a_km * 1000.0, e, B, max_days * SECONDS_PER_DAY, record=record_curve,
                                density_fn=model, incl_deg=incl, t0_unix=t0)

    out = []
    for i, s in enumerate(sats):
        notes = []
        m = str(method[i]) if in_drag[i] else "none"
        life = life_s[i] / SECONDS_PER_DAY if np.isfinite(life_s[i]) else None
        if life == 0.0 and perigee[i] < PERIGEE_FLOOR_KM:
            m = "elements"
            notes.append(f"The elements already put the perigee at {perigee[i]:.0f} km.")
        eccentric = s.apogee_km > 2000.0
        frac = win["ndot"] if m in ("ndot", "elements") else win["bstar"]
        low = eccentric or m not in ("ndot", "elements")
        if eccentric:
            frac = max(frac, win["eccentric"])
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


# ---------------------------------------------------------------------------
# Where it could come down
# ---------------------------------------------------------------------------
J2 = 1.08262668e-3


def _line2_angles(line2: str):
    """RAAN, argument of perigee and mean anomaly (rad) from TLE line 2."""
    return tuple(math.radians(float(line2[a:b])) for a, b in ((17, 25), (34, 42), (43, 51)))


def final_ground_track(sat, est: DecayEstimate, n_points: int = 240) -> Optional[dict]:
    """The nominal ground track around the predicted re-entry, and the band
    of latitudes the orbit covers.

    The orbit plane drifts with the secular J2 rates, and the position along
    it follows the mean motion of the predicted decay (integrated along
    est.curve), so the track is consistent with the prediction. Its timing is
    only as good as the window: when that spans more than an orbit, the
    object could come down anywhere under the orbit, i.e. between the
    latitudes ±i (±(180° − i) when retrograde).
    """
    from src.propagate import teme_to_ecef, unix_to_jd

    if est.lifetime_days is None or not est.curve or len(est.curve) < 2:
        return None
    epoch_unix = (sat.epoch_jd - 2440587.5) * SECONDS_PER_DAY
    t_d, per, apo = (np.array(x, dtype=float) for x in zip(*est.curve))
    a = R_E / 1000.0 + (per + apo) / 2.0                                    # km
    e = np.clip((apo - per) / (2.0 * a), 0.0, 0.99)
    inc = math.radians(sat.inclination_deg)
    mu_km = MU / 1e9
    n = np.sqrt(mu_km / a ** 3)
    k = 1.5 * J2 * ((R_E / 1000.0) / (a * (1 - e * e))) ** 2 * n
    c = math.cos(inc)
    raan_dot = -k * c
    u_dot = n + 0.5 * k * (5 * c * c - 1) + 0.5 * k * np.sqrt(1 - e * e) * (3 * c * c - 1)
    ts = t_d * SECONDS_PER_DAY
    steps = np.diff(ts)

    def cumulative(rate):
        return np.concatenate([[0.0], np.cumsum((rate[1:] + rate[:-1]) / 2 * steps)])

    raan_c, u_c = cumulative(raan_dot), cumulative(u_dot)
    raan0, argp0, m0 = _line2_angles(sat.line2)

    life_s = est.lifetime_days * SECONDS_PER_DAY
    period = 2 * math.pi / float(u_dot[-1])
    lo, hi = est.window_days()
    t0 = max(life_s - period, lo * SECONDS_PER_DAY, 0.0)
    t1 = min(life_s + period, hi * SECONDS_PER_DAY)
    t = np.linspace(t0, t1, n_points)
    beyond = np.maximum(t - ts[-1], 0.0)                     # past the end of the curve: hold the last rates
    raan = raan0 + np.interp(t, ts, raan_c) + raan_dot[-1] * beyond
    u = argp0 + m0 + np.interp(t, ts, u_c) + u_dot[-1] * beyond
    r = np.interp(t, ts, a)
    cw, sw, cu, su = np.cos(raan), np.sin(raan), np.cos(u), np.sin(u)
    teme = np.stack([r * (cw * cu - sw * su * c), r * (sw * cu + cw * su * c), r * su * math.sin(inc)], axis=-1)
    jd, fr = unix_to_jd(epoch_unix + t)
    ecef, _ = teme_to_ecef(teme, None, jd, fr)

    lat_limit = sat.inclination_deg if sat.inclination_deg <= 90 else 180.0 - sat.inclination_deg
    return {
        "start_unix": round(epoch_unix + t0, 1),
        "end_unix": round(epoch_unix + t1, 1),
        "period_min": round(period / 60.0, 2),
        "orbits_in_window": round((hi - lo) * SECONDS_PER_DAY / period, 1),
        "lat_limit_deg": round(lat_limit, 2),
        "ecef_km": np.round(ecef, 1).tolist(),
    }
