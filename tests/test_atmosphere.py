import math

import numpy as np
import pytest

from src import atmosphere
from src.atmosphere import (
    Atmosphere, SpaceWeather, StaticCira, cira_density, flattening_factor, scale_height_km,
)
from src.reentry import R_E, decay_rates, orbit_lifetimes_days


def _table():
    """A synthetic table: log ρ linear in each axis, so interpolation is exact."""
    h = np.arange(80.0, 1000.0 + 1e-9, 10.0)
    f = np.array([70.0, 150.0, 250.0])
    ap = np.array([4.0, 15.0, 50.0])
    inc = np.array([0.0, 45.0, 90.0])
    H, F, A, I = np.meshgrid(h, f, np.log(ap), inc, indexing="ij")
    log_rho = -10.0 - (H - 200.0) / 50.0 + 0.01 * F + 0.1 * A - 0.001 * I
    return {"h_km": h, "f107": f, "ap": ap, "incl_deg": inc, "log_rho": log_rho}


def test_table_interpolation_reproduces_grid_and_linear_values():
    t = _table()
    atm = Atmosphere(t, SpaceWeather.constant(150.0, 15.0))
    rho = atm.density(np.array([[400.0]]), np.array([45.0]), np.array([0.0]))
    assert rho[0, 0] == pytest.approx(math.exp(-10 - 4 + 1.5 + 0.1 * math.log(15) - 0.045))
    # between grid points the log-density is interpolated linearly in every axis
    atm2 = Atmosphere(t, SpaceWeather.constant(200.0, 30.0))
    got = atm2.density(np.array([[405.0]]), np.array([60.0]), np.array([0.0]))[0, 0]
    want = math.exp(-10 - 4.1 + 2.0 + 0.1 * math.log(30) - 0.06)
    assert got == pytest.approx(want, rel=1e-9)


def test_retrograde_inclinations_fold_onto_prograde():
    atm = Atmosphere(_table(), SpaceWeather.constant())
    h = np.array([[300.0, 500.0]])
    assert np.allclose(atm.density(h, np.array([120.0]), None), atm.density(h, np.array([60.0]), None))


def test_flattening_factor_matches_a_numeric_orbit_average():
    for h, inc in [(200.0, 53.0), (400.0, 97.6), (150.0, 90.0)]:
        H = float(scale_height_km(h))
        u = np.linspace(0, 2 * np.pi, 20001)[:-1]
        numeric = np.mean(np.exp(-21.385 * math.sin(math.radians(inc)) ** 2 * np.sin(u) ** 2 / H))
        assert float(flattening_factor(h, inc)) == pytest.approx(numeric, rel=1e-6)
    assert float(flattening_factor(300.0, 0.0)) == pytest.approx(1.0)


def test_space_weather_file(tmp_path):
    csv = tmp_path / "sw.csv"
    csv.write_text(
        "DATE,AP_AVG,F10.7_OBS,F10.7_OBS_CENTER81,F10.7_DATA_TYPE\n"
        "2026-01-01,10,150.0,140.0,OBS\n"
        "2026-01-02,20,160.0,142.0,OBS\n"
        "2026-02-01,,,130.0,PRM\n")
    sw = SpaceWeather.from_csv(str(csv))
    f, ap = sw.at(sw.day_unix)
    assert list(f) == [140.0, 142.0, 130.0]          # the 81-day mean, not the daily value
    assert list(ap) == [10.0, 20.0, 15.0]            # monthly forecasts get the recent mean Ap
    mid, _ = sw.at((sw.day_unix[1] + sw.day_unix[2]) / 2)
    assert 130.0 < mid < 142.0


def test_more_solar_activity_shortens_the_lifetime():
    table = atmosphere.load_table(atmosphere.DEFAULT_TABLE) or _table()
    quiet = Atmosphere(table, SpaceWeather.constant(70.0, 8.0))
    active = Atmosphere(table, SpaceWeather.constant(220.0, 20.0))
    a, e, B = np.array([R_E / 1e3 + 450.0]), np.array([0.001]), np.array([0.02])
    lq = orbit_lifetimes_days(a, e, B, 30 * 365.25, incl_deg=[53.0], t0_unix=[0.0], density_fn=quiet)[0]
    la = orbit_lifetimes_days(a, e, B, 30 * 365.25, incl_deg=[53.0], t0_unix=[0.0], density_fn=active)[0]
    assert la < lq / 3


def test_corotation_slows_prograde_decay():
    atm = Atmosphere(None, SpaceWeather.constant())        # CIRA-72 fallback
    a, e, B = np.array([R_E + 400e3] * 2), np.array([0.0] * 2), np.array([0.01] * 2)
    da, _ = decay_rates(a, e, B, atm, incl_deg=np.array([0.0, 180.0]))
    v = math.sqrt(3.986004418e14 / a[0])
    x = a[0] * atmosphere.OMEGA_EARTH / v
    assert da[0] / da[1] == pytest.approx(((1 - x) / (1 + x)) ** 2, rel=1e-6)
    static, _ = decay_rates(a, e, B, StaticCira(), incl_deg=np.array([0.0, 180.0]))
    assert static[0] == pytest.approx(static[1])


def test_real_table_is_physical():
    table = atmosphere.load_table(atmosphere.DEFAULT_TABLE)
    if table is None:
        pytest.skip("data/atmosphere/msis_profiles.npz not built")
    atm = Atmosphere(table, SpaceWeather.constant(150.0, 15.0))
    h = np.arange(150.0, 1000.0, 50.0)[None, :]
    rho = atm.density(h, np.array([50.0]), np.array([0.0]))[0]
    assert np.all(np.diff(rho) < 0)
    # Within a factor of three of CIRA-72 (a mean-activity model) at mean activity
    ratio = rho / cira_density(h[0])
    assert np.all((ratio > 1 / 3) & (ratio < 3))
