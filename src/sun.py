"""
src/sun.py
Sunlight and the Earth's shadow.

Sun position: the Astronomical Almanac's low-precision formula (good to
about 0.01° in 1950–2050). With n = JD − 2451545.0:
    L = 280.460° + 0.9856474°·n        mean longitude
    g = 357.528° + 0.9856003°·n        mean anomaly
    λ = L + 1.915°·sin g + 0.020°·sin 2g
    ε = 23.439° − 0.0000004°·n
    R = 1.00014 − 0.01671·cos g − 0.00014·cos 2g   AU
giving the direction (cos λ, cos ε·sin λ, sin ε·sin λ) in the equatorial
frame of date, which is close enough to SGP4's TEME for shadows.

Shadow: the conical model of Montenbruck & Gill (Satellite Orbits, §3.4.2).
Seen from the satellite the Sun is a disc of angular radius
a = asin(R_sun/|s − r|), the Earth one of b = asin(R_E/|r|), their centres
c apart. The fraction of the Sun's disc left visible is ν: 1 when c ≥ a + b
(sunlit), 0 when c ≤ b − a (umbra), the overlap of two discs in between
(penumbra).

Eclipse fraction of a circular orbit at altitude h with the Sun at β above
the orbit plane (cylindrical shadow):
    f = (1/π)·acos( √(h² + 2·R·h) / ((R + h)·cos β) ),  0 if |β| > asin(R/(R + h)).
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

AU_KM = 149597870.7
R_SUN_KM = 696000.0
R_E_KM = 6378.137


def sun_position_km(jd) -> np.ndarray:
    """Sun position (km) in the equatorial frame of date, for Julian date(s)."""
    n = np.asarray(jd, dtype=float) - 2451545.0
    L = np.radians(280.460 + 0.9856474 * n)
    g = np.radians(357.528 + 0.9856003 * n)
    lam = L + np.radians(1.915) * np.sin(g) + np.radians(0.020) * np.sin(2 * g)
    eps = np.radians(23.439 - 0.0000004 * n)
    R = (1.00014 - 0.01671 * np.cos(g) - 0.00014 * np.cos(2 * g)) * AU_KM
    return np.stack([R * np.cos(lam), R * np.cos(eps) * np.sin(lam), R * np.sin(eps) * np.sin(lam)], axis=-1)


def right_ascension_declination(jd):
    s = sun_position_km(jd)
    return (math.degrees(math.atan2(s[1], s[0])) % 360.0,
            math.degrees(math.asin(s[2] / np.linalg.norm(s))))


def shadow_fraction(r_km, sun_km) -> np.ndarray:
    """Visible fraction ν of the Sun's disc (1 sunlit, 0 umbra) at position(s) r."""
    r = np.atleast_2d(np.asarray(r_km, dtype=float))
    s = np.atleast_2d(np.asarray(sun_km, dtype=float))
    d = s - r
    rn, dn = np.linalg.norm(r, axis=-1), np.linalg.norm(d, axis=-1)
    a = np.arcsin(np.clip(R_SUN_KM / dn, -1, 1))
    b = np.arcsin(np.clip(R_E_KM / rn, -1, 1))
    c = np.arccos(np.clip(-np.sum(r * d, axis=-1) / (rn * dn), -1, 1))
    nu = np.ones_like(c)
    umbra = c <= b - a
    partial = (c > np.abs(a - b)) & (c < a + b)
    nu[umbra] = 0.0
    x = (c ** 2 + a ** 2 - b ** 2) / (2 * np.where(c > 0, c, 1.0))
    y = np.sqrt(np.clip(a ** 2 - x ** 2, 0, None))
    area = (a ** 2 * np.arccos(np.clip(x / a, -1, 1)) + b ** 2 * np.arccos(np.clip((c - x) / b, -1, 1)) - c * y)
    nu = np.where(partial, 1.0 - area / (math.pi * a ** 2), nu)
    # (an annular eclipse, b < a, needs the observer far beyond the Moon's distance)
    return nu if np.ndim(r_km) > 1 else nu[0]


def beta_angle_deg(r_km, v_km_s, sun_km) -> float:
    """Angle of the Sun above the orbit plane (deg), positive on the angular-momentum side."""
    h = np.cross(r_km, v_km_s)
    s = np.asarray(sun_km, dtype=float)
    return math.degrees(math.asin(float(np.dot(h, s) / (np.linalg.norm(h) * np.linalg.norm(s)))))


def eclipse_fraction(alt_km: float, beta_deg: float) -> float:
    """Fraction of a circular orbit spent in the Earth's (cylindrical) shadow."""
    r = R_E_KM + alt_km
    beta = math.radians(beta_deg)
    if abs(math.sin(beta)) >= R_E_KM / r:
        return 0.0
    return math.acos(math.sqrt(alt_km ** 2 + 2 * R_E_KM * alt_km) / (r * math.cos(beta))) / math.pi


def _state(nu: float) -> str:
    return "SUNLIT" if nu >= 0.999 else "UMBRA" if nu <= 0.001 else "PENUMBRA"


def sun_report(satrec, t_unix: float, max_hours: float = 4.0, step_s: float = 20.0) -> Optional[dict]:
    """Sunlight state at *t_unix*, β angle, eclipse fraction, and the next
    shadow entry and exit (SGP4 samples, refined by bisection)."""

    def at(t):
        days = np.asarray(t, dtype=float) / 86400.0
        jd = 2440587.5 + np.floor(days)
        fr = days - np.floor(days)
        err, r, v = satrec.sgp4_array(np.atleast_1d(jd), np.atleast_1d(fr))
        sun = sun_position_km(np.atleast_1d(jd) + np.atleast_1d(fr))
        return np.asarray(err), np.asarray(r), np.asarray(v), sun

    err, r, v, sun = at([t_unix])
    if err[0]:
        return None
    nu0 = float(shadow_fraction(r[0], sun[0]))
    beta = beta_angle_deg(r[0], v[0], sun[0])
    alt = float(np.linalg.norm(r[0])) - R_E_KM
    mu = 398600.4418
    a = 1.0 / (2.0 / np.linalg.norm(r[0]) - np.dot(v[0], v[0]) / mu)
    period = 2 * math.pi * math.sqrt(a ** 3 / mu) if a > 0 else None

    # One orbit (or max_hours) of samples for the numeric eclipse fraction and the crossings
    span = min(max_hours * 3600.0, 2.2 * period) if period else max_hours * 3600.0
    ts = t_unix + np.arange(0.0, span + step_s, step_s)
    err_s, rs, _, suns = at(ts)
    ok = err_s == 0
    nus = np.where(ok, shadow_fraction(rs, suns), np.nan)
    one = ts <= t_unix + (period or span)
    frac_numeric = float(np.nanmean(nus[one & ok] < 0.5)) if np.any(one & ok) else None

    def bisect(t_lo, t_hi, inside_lo):
        for _ in range(30):
            mid = 0.5 * (t_lo + t_hi)
            e, rr, _, ss = at([mid])
            inside = bool(shadow_fraction(rr[0], ss[0]) < 0.999) if not e[0] else inside_lo
            if inside == inside_lo:
                t_lo = mid
            else:
                t_hi = mid
            if t_hi - t_lo < 0.5:
                break
        return 0.5 * (t_lo + t_hi)

    shadow = nus < 0.999
    valid = ok[1:] & ok[:-1]
    goes_in = np.nonzero(valid & ~shadow[:-1] & shadow[1:])[0] + 1
    goes_out = np.nonzero(valid & shadow[:-1] & ~shadow[1:])[0] + 1
    if shadow[0]:                      # in shadow now: the exit comes first
        k_out = goes_out[0] if len(goes_out) else None
        k_in = next((k for k in goes_in if k_out is not None and k > k_out), None)
    else:
        k_in = goes_in[0] if len(goes_in) else None
        k_out = next((k for k in goes_out if k_in is not None and k > k_in), None)
    entry = None if k_in is None else bisect(ts[k_in - 1], ts[k_in], False)
    exit_ = None if k_out is None else bisect(ts[k_out - 1], ts[k_out], True)
    return {
        "t_unix": t_unix,
        "state": _state(nu0),
        "sun_fraction": round(nu0, 4),
        "beta_deg": round(beta, 2),
        "altitude_km": round(alt, 1),
        "period_min": round(period / 60.0, 2) if period else None,
        "eclipse_fraction": round(eclipse_fraction(alt, beta), 4) if alt > 0 else None,
        "eclipse_fraction_sampled": None if frac_numeric is None else round(frac_numeric, 4),
        "next_entry_unix": None if entry is None else round(float(entry), 1),
        "next_exit_unix": None if exit_ is None else round(float(exit_), 1),
    }
