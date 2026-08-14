"""
src/propagate.py
Orbital propagation using Skyfield / SGP4.

Provides:
  - create_satellite_object : TLE → Skyfield EarthSatellite
  - build_time_array        : construct a uniform Skyfield time grid
  - propagate_satellite     : vectorised position + velocity over a time grid
"""

from __future__ import annotations

import numpy as np
from skyfield.api import EarthSatellite


# ---------------------------------------------------------------------------
# Satellite construction (original, kept intact)
# ---------------------------------------------------------------------------
def create_satellite_object(name: str, line1: str, line2: str, ts):
    """Creates a Skyfield EarthSatellite object from TLE strings."""
    return EarthSatellite(line1, line2, name, ts)


# ---------------------------------------------------------------------------
# Time-grid builder
# ---------------------------------------------------------------------------
def build_time_array(ts, start_time, hours: float, step_seconds: float):
    """Return a Skyfield Time array spanning *hours* from *start_time*
    with the given step size.

    Parameters
    ----------
    ts          : skyfield.timelib.Timescale
    start_time  : skyfield.timelib.Time  (e.g. ts.now())
    hours       : propagation window length in hours
    step_seconds: interval between samples in seconds

    Returns
    -------
    skyfield.timelib.Time  — vectorised time array
    """
    n_steps = int(hours * 3600.0 / step_seconds) + 1
    jd = start_time.tt                       # Julian date (TT)
    offsets = np.arange(n_steps) * (step_seconds / 86400.0)
    return ts.tt_jd(jd + offsets)


# ---------------------------------------------------------------------------
# Batch propagation
# ---------------------------------------------------------------------------
def propagate_satellite(sat_obj: EarthSatellite, times):
    """Propagate *sat_obj* over a Skyfield *times* array.

    Uses the underlying SGP4 model for both position and velocity so we
    stay entirely in TEME (True Equator Mean Equinox) — sufficient for
    miss-distance magnitude comparisons.

    Returns
    -------
    positions : np.ndarray, shape (3, N)  — TEME position in km
    velocities: np.ndarray, shape (3, N)  — TEME velocity in km/s
    """
    # Skyfield exposes jd + fraction arrays on the Time object
    jd_array = times.whole
    fr_array = times.tt_fraction

    # sgp4_array returns (pos [N,3] in km) and (vel [N,3] in km/s)
    # using the underlying sgp4 satellite model
    err, pos, vel = sat_obj.model.sgp4_array(jd_array, fr_array)

    # Transpose to (3, N) for convenient vectorised distance calculations
    positions  = np.asarray(pos).T      # (3, N)
    velocities = np.asarray(vel).T      # (3, N)

    return positions, velocities