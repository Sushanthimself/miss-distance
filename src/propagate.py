"""
src/propagate.py
Orbital propagation using SGP4 (via the ``sgp4`` library that Skyfield wraps).

Provides:
  - create_satellite_object : TLE -> Skyfield EarthSatellite (kept for compatibility)
  - build_time_array        : uniform Skyfield time grid
  - propagate_satellite     : position + velocity of one satellite over a Skyfield grid
  - UtcGrid / utc_grid      : uniform UTC grid as (jd, fr) arrays for raw sgp4
  - propagate_many          : vectorised propagation of many satellites at once
  - epoch_jd / jd_to_datetime / datetime_to_jd : time helpers

Time scale: SGP4 expects UTC Julian dates. Skyfield does the same internally
(``tai_fraction - leap_seconds``); passing TT would shift every result by
about 69 seconds.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from typing import List, Sequence, Tuple

import numpy as np
from sgp4.api import Satrec, SatrecArray, jday
from skyfield.api import EarthSatellite

SECONDS_PER_DAY = 86400.0
_JD_UNIX_EPOCH = 2440587.5


# ---------------------------------------------------------------------------
# Skyfield-based helpers (kept for compatibility)
# ---------------------------------------------------------------------------
def create_satellite_object(name: str, line1: str, line2: str, ts):
    """Creates a Skyfield EarthSatellite object from TLE strings."""
    return EarthSatellite(line1, line2, name, ts)


def build_time_array(ts, start_time, hours: float, step_seconds: float):
    """Return a Skyfield Time array spanning *hours* from *start_time*."""
    n_steps = int(hours * 3600.0 / step_seconds) + 1
    offsets = np.arange(n_steps) * (step_seconds / SECONDS_PER_DAY)
    return ts.tt_jd(start_time.tt + offsets)


def _utc_fraction(times) -> np.ndarray:
    """UTC day fraction matching ``times.whole``, as Skyfield computes it."""
    return times.tai_fraction - times._leap_seconds() / SECONDS_PER_DAY


def propagate_satellite(sat_obj: EarthSatellite, times):
    """Propagate *sat_obj* over a Skyfield *times* array.

    Returns TEME positions (3, N) in km and velocities (3, N) in km/s.
    Samples where SGP4 reports an error are set to NaN.
    """
    err, pos, vel = sat_obj.model.sgp4_array(times.whole, _utc_fraction(times))
    pos = np.asarray(pos, dtype=float)
    vel = np.asarray(vel, dtype=float)
    bad = np.asarray(err) != 0
    pos[bad] = np.nan
    vel[bad] = np.nan
    return pos.T, vel.T


# ---------------------------------------------------------------------------
# Raw-sgp4 time grid
# ---------------------------------------------------------------------------
def datetime_to_jd(dt: datetime) -> Tuple[float, float]:
    dt = dt.astimezone(timezone.utc)
    return jday(dt.year, dt.month, dt.day, dt.hour, dt.minute,
                dt.second + dt.microsecond * 1e-6)


def jd_to_datetime(jd: float, fr: float = 0.0) -> datetime:
    days = (jd - _JD_UNIX_EPOCH) + fr
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=days)


def jd_to_iso(jd: float, fr: float = 0.0) -> str:
    dt = jd_to_datetime(jd, fr)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def epoch_jd(epoch_year: int, epoch_day: float) -> float:
    """Full UTC Julian date of a TLE epoch (year + fractional day-of-year)."""
    jd0, fr0 = jday(epoch_year, 1, 1, 0, 0, 0.0)
    return jd0 + fr0 + epoch_day - 1.0


@dataclass
class UtcGrid:
    jd: float                # whole Julian date of the start
    fr: np.ndarray           # day fractions (may exceed 1)
    step_seconds: float

    @property
    def n(self) -> int:
        return len(self.fr)

    def jd_array(self) -> np.ndarray:
        return np.full(self.n, self.jd)

    def iso(self, k: float) -> str:
        """ISO time at (possibly fractional) grid index ``k``."""
        return jd_to_iso(self.jd, self.fr[0] + k * self.step_seconds / SECONDS_PER_DAY)


def utc_grid(start: datetime, hours: float, step_seconds: float) -> UtcGrid:
    jd, fr = datetime_to_jd(start)
    n_steps = int(hours * 3600.0 / step_seconds) + 1
    offsets = np.arange(n_steps) * (step_seconds / SECONDS_PER_DAY)
    return UtcGrid(jd=jd, fr=fr + offsets, step_seconds=step_seconds)


# ---------------------------------------------------------------------------
# Vectorised propagation
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def satrec_from_lines(line1: str, line2: str) -> Satrec:
    """Parse a TLE into an sgp4 Satrec (cached: catalogs are reused across runs)."""
    return Satrec.twoline2rv(line1, line2)


def propagate_many(satrecs: Sequence[Satrec], grid: UtcGrid):
    """Propagate many satellites over the same grid in one C call.

    Returns ``err (n, N)``, ``r (n, N, 3)`` and ``v (n, N, 3)`` in km, km/s.
    """
    arr = SatrecArray(list(satrecs))
    err, r, v = arr.sgp4(grid.jd_array(), grid.fr)
    return err, r, v


def propagate_one(satrec: Satrec, grid: UtcGrid):
    err, r, v = satrec.sgp4_array(grid.jd_array(), grid.fr)
    return np.asarray(err), np.asarray(r), np.asarray(v)


# ---------------------------------------------------------------------------
# Earth-fixed conversion (for display)
# ---------------------------------------------------------------------------
OMEGA_EARTH = 7.292115146706979e-5      # rad/s
WGS84_A = 6378.137
WGS84_F = 1 / 298.257223563


def unix_to_jd(t_unix: float) -> Tuple[float, float]:
    """UTC unix seconds -> (whole jd, fraction) as sgp4 expects."""
    days = t_unix / SECONDS_PER_DAY
    whole = np.floor(days)
    return _JD_UNIX_EPOCH + whole, days - whole


def teme_to_ecef(r: np.ndarray, v, jd, fr):
    """Rotate TEME states into the Earth-fixed (pseudo-Earth-fixed) frame.

    Uses GMST 1982 like SGP4 itself and ignores polar motion (metres-level),
    which is fine for display. ``v`` may be None. ``jd``/``fr`` broadcast
    against ``r[..., 0]``.
    """
    from skyfield.sgp4lib import theta_GMST1982

    theta, _ = theta_GMST1982(jd, fr)
    c, s = np.cos(theta), np.sin(theta)
    x = c * r[..., 0] + s * r[..., 1]
    y = -s * r[..., 0] + c * r[..., 1]
    r_e = np.stack([x, y, r[..., 2]], axis=-1)
    if v is None:
        return r_e, None
    vx = c * v[..., 0] + s * v[..., 1] + OMEGA_EARTH * y
    vy = -s * v[..., 0] + c * v[..., 1] - OMEGA_EARTH * x
    return r_e, np.stack([vx, vy, v[..., 2]], axis=-1)


def ecef_to_geodetic(r: np.ndarray) -> Tuple[float, float, float]:
    """WGS-84 latitude, longitude (deg) and altitude (km) of an ECEF point."""
    x, y, z = (float(c) for c in r)
    e2 = WGS84_F * (2 - WGS84_F)
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1 - e2))
    for _ in range(5):
        n = WGS84_A / np.sqrt(1 - e2 * np.sin(lat) ** 2)
        alt = p / max(np.cos(lat), 1e-12) - n
        lat = np.arctan2(z, p * (1 - e2 * n / (n + alt)))
    n = WGS84_A / np.sqrt(1 - e2 * np.sin(lat) ** 2)
    alt = p / max(np.cos(lat), 1e-12) - n
    return float(np.degrees(lat)), float(np.degrees(lon)), float(alt)
