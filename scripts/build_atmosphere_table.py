#!/usr/bin/env python3
"""
Build data/atmosphere/msis_profiles.npz: orbit-averaged NRLMSIS 2.1 air
density for the re-entry model (src/atmosphere.py).

NRLMSIS needs Python ≥ 3.10 and a compiled extension, so this runs once,
outside the app's own environment:

    uv run --python 3.12 --with pymsis --with numpy scripts/build_atmosphere_table.py

The table holds log density (kg/m³) on a grid of
    h     "altitude" r − R_eq of a point at geocentric radius r, 80–1000 km
    F10.7 solar radio flux (used for both the daily and 81-day value)
    Ap    daily geomagnetic index
    i     orbit inclination
Each value is the mean density over an orbit of that inclination: the
argument of latitude u is sampled uniformly (geocentric latitude
sin φ = sin i · sin u), local solar time uniformly, and four seasons. At
every sample the point's *geodetic* latitude and altitude above the WGS-84
ellipsoid go into the model, so the Earth's flattening (21 km lower surface
at the poles) is part of the average.
"""

from __future__ import annotations

import os
import sys
import time

import numpy as np
import pymsis

R_EQ = 6378.137
F_WGS84 = 1 / 298.257223563
E2 = F_WGS84 * (2 - F_WGS84)

H_KM = np.arange(80.0, 1000.0 + 1e-9, 10.0)
F107 = np.array([65.0, 80.0, 100.0, 125.0, 150.0, 175.0, 200.0, 250.0, 300.0])
AP = np.array([4.0, 15.0, 50.0])
INCL = np.array([0.0, 30.0, 50.0, 70.0, 90.0])
N_U, N_LT = 24, 24
SEASONS = ["2020-03-20T12:00", "2020-06-21T12:00", "2020-09-22T12:00", "2020-12-21T12:00"]


def geocentric_to_geodetic(r_km: np.ndarray, lat_gc: np.ndarray):
    """Geodetic latitude (deg) and altitude (km) of points at geocentric
    radius *r_km* and latitude *lat_gc* (rad)."""
    p = r_km * np.cos(lat_gc)
    z = r_km * np.sin(lat_gc)
    lat = np.arctan2(z, p * (1 - E2))
    for _ in range(6):
        n = R_EQ / np.sqrt(1 - E2 * np.sin(lat) ** 2)
        alt = p / np.cos(lat) - n
        lat = np.arctan2(z, p * (1 - E2 * n / (n + alt)))
    n = R_EQ / np.sqrt(1 - E2 * np.sin(lat) ** 2)
    alt = p / np.cos(lat) - n
    return np.degrees(lat), alt


def main(out_path: str) -> None:
    t0 = time.perf_counter()
    u = (np.arange(N_U) + 0.5) * 2 * np.pi / N_U
    lons = (np.arange(N_LT) + 0.5) * 360.0 / N_LT - 180.0      # at 12 UT: local time = 12 h + lon/15
    dates = np.array(SEASONS, dtype="datetime64[m]")

    # Points: (incl, h, u, lon, date), flattened; geodetic coordinates once
    I, H, U, L, D = np.meshgrid(np.radians(INCL), H_KM, u, lons, np.arange(len(dates)), indexing="ij")
    lat_gc = np.arcsin(np.sin(I) * np.sin(U))
    glat, galt = geocentric_to_geodetic(R_EQ + H, lat_gc)
    shape = I.shape
    flat = dict(dates=dates[D.ravel()], lons=L.ravel(), lats=glat.ravel(), alts=galt.ravel())
    npts = I.size

    log_rho = np.empty((len(H_KM), len(F107), len(AP), len(INCL)), dtype=np.float32)
    for fi, f in enumerate(F107):
        for ai, ap in enumerate(AP):
            out = pymsis.calculate(flat["dates"], flat["lons"], flat["lats"], flat["alts"],
                                   f107s=np.full(npts, f), f107as=np.full(npts, f),
                                   aps=np.full((npts, 7), ap), version=2.1)
            rho = out[:, pymsis.Variable.MASS_DENSITY].reshape(shape)
            mean = rho.mean(axis=(2, 3, 4))                          # over u, local time, season
            log_rho[:, fi, ai, :] = np.log(mean).T
        print(f"F10.7 {f:5.0f} done ({time.perf_counter() - t0:.0f} s)", flush=True)

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    np.savez_compressed(out_path, h_km=H_KM, f107=F107, ap=AP, incl_deg=INCL, log_rho=log_rho,
                        model=np.array("NRLMSIS 2.1 via pymsis " + pymsis.__version__))
    print(f"Wrote {out_path} ({os.path.getsize(out_path) / 1024:.0f} KB) in {time.perf_counter() - t0:.0f} s")


if __name__ == "__main__":
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "data", "atmosphere", "msis_profiles.npz"))
