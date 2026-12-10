import math
from types import SimpleNamespace

import numpy as np
import pytest

from src.ingest import parse_tle_string
from src.reentry import (
    MU, R_E, SECONDS_PER_DAY, _ballistic, _integrate, _tle_exp, decay_rates, density, estimate_decay,
    tle_drag_terms,
)
from tests.conftest import needs_catalog


def _ndot_field(x):
    """TLE columns 34-43, e.g. ' .00008157'."""
    return ("-" if x < 0 else " ") + f"{abs(x):.8f}"[1:]


def _exp_field(x):
    """TLE assumed-decimal field, e.g. 2e-4 -> ' 20000-3'."""
    if x == 0:
        return " 00000-0"
    exp = math.floor(math.log10(abs(x))) + 1
    return ("-" if x < 0 else " ") + f"{round(abs(x) / 10 ** exp * 1e5):05d}{exp:+d}"


def _sat(perigee_km, apogee_km, ndot_half=0.0, bstar=0.0, norad=99999, object_type="DEBRIS"):
    """Minimal stand-in for a SatRecord with the given orbit and TLE drag terms."""
    a = R_E / 1000 + (perigee_km + apogee_km) / 2
    e = (apogee_km - perigee_km) / (2 * a)
    n = 86400 / (2 * math.pi * math.sqrt(a ** 3 / (MU / 1e9)))
    line1 = (f"1 {norad:05d}U 26001A   26221.50000000 {_ndot_field(ndot_half)} {_exp_field(0.0)} "
             f"{_exp_field(bstar)} 0  9990")
    return SimpleNamespace(norad_id=norad, line1=line1, semi_major_axis_km=a, eccentricity=e,
                           mean_motion_revday=n, perigee_km=perigee_km, apogee_km=apogee_km,
                           object_type=object_type)


def test_density_follows_the_table():
    assert density(0.0) == pytest.approx(1.225)
    assert density(400.0) == pytest.approx(3.725e-12)
    h = np.linspace(100, 1000, 500)
    assert np.all(np.diff(density(h)) < 0)


@pytest.mark.parametrize("field,value", [
    (" 25227-3", 0.25227e-3), ("-11606-4", -0.11606e-4), (" 00000-0", 0.0), ("        ", 0.0),
])
def test_tle_assumed_decimal(field, value):
    assert _tle_exp(field) == pytest.approx(value)


def test_drag_terms_from_a_real_tle():
    sat = parse_tle_string("""0 STARLINK-32648
1 62301U 24239A   26221.63251098  .00008157  00000-0  25227-3 0  9991
2 62301  53.1592 189.0689 0001711  91.9214 268.1984 15.34404431 93005""")[0]
    ndot, bstar = tle_drag_terms(sat.line1)
    assert ndot == pytest.approx(8.157e-5) and bstar == pytest.approx(2.5227e-4)


def test_circular_lifetime_matches_the_analytic_integral():
    # Single exponential layer: da/dt = -B·ρ0·exp(-(a-a0)/H)·sqrt(μa) has a closed-form time to 120 km
    a0, H, rho0, B = R_E + 300e3, 50e3, 2.4e-11, 0.01

    def rho(h_km):
        return rho0 * np.exp(-(np.asarray(h_km) * 1e3 + R_E - a0) / H)

    life, _ = _integrate(np.array([a0]), np.array([0.0]), np.array([B]), 1e9, density_fn=rho)
    a = np.linspace(R_E + 120e3, a0, 200001)
    f = 1.0 / (B * rho0 * np.exp(-(a - a0) / H) * np.sqrt(MU * a))
    exact = float(np.sum((f[1:] + f[:-1]) / 2 * np.diff(a)))
    assert life[0] == pytest.approx(exact, rel=0.01)


def test_ndot_calibration_recovers_the_ballistic_coefficient():
    a_km, B_true = R_E / 1000 + 350, 0.02
    da, _ = decay_rates(np.array([a_km * 1e3]), np.array([0.001]), np.array([B_true]))
    n = math.sqrt(MU / (a_km * 1e3) ** 3)                       # rad/s
    ndot = -1.5 * n * da[0] / (a_km * 1e3)                       # rad/s²
    ndot_half = ndot / 2 * SECONDS_PER_DAY ** 2 / (2 * math.pi)  # rev/day²
    B, method = _ballistic([a_km], [0.001], [n * SECONDS_PER_DAY / (2 * math.pi)], [ndot_half], [0.0])
    assert method[0] == "ndot" and B[0] == pytest.approx(B_true, rel=1e-6)


def test_more_drag_or_lower_orbits_come_down_sooner():
    est = estimate_decay([
        _sat(300, 310, bstar=1e-4, norad=1),
        _sat(300, 310, bstar=1e-3, norad=2),
        _sat(250, 260, bstar=1e-4, norad=3),
    ], max_days=3650)
    life = {e.norad_id: e.lifetime_days for e in est}
    assert all(e.method == "bstar" for e in est)
    assert life[2] < life[1] and life[3] < life[1]


def test_elliptical_orbit_loses_apogee_first():
    est = estimate_decay([_sat(180, 2500, bstar=5e-4)], max_days=3650, record_curve=True)[0]
    assert est.lifetime_days is not None
    t, per, apo = zip(*est.curve)
    mid = len(t) // 2
    assert apo[0] - apo[mid] > 10 * (per[0] - per[mid])
    assert est.confidence == "LOW"          # Sun/Moon perturbations are not modelled


def test_edge_cases():
    deep, high, dragless = estimate_decay([
        _sat(60, 5000, bstar=1e-4, norad=1),     # perigee already inside the atmosphere
        _sat(2500, 2600, bstar=1e-4, norad=2),   # far above the drag zone
        _sat(400, 410, norad=3),                 # no ndot and no B*
    ])
    assert deep.lifetime_days == 0 and deep.method == "elements"
    assert high.lifetime_days is None and high.method == "none"
    assert dragless.lifetime_days is None and dragless.method == "none"


def test_window_scales_with_time_left():
    est = estimate_decay([_sat(200, 210, bstar=2e-4)], max_days=3650)[0]
    lo, hi = est.window_days()
    assert lo < est.lifetime_days < hi
    assert hi - est.lifetime_days == pytest.approx(est.lifetime_days * est.uncertainty_frac)


@needs_catalog
def test_catalog_predictions(catalog):
    by_name = {s.name: s for s in catalog}
    starlink, iss = by_name["STARLINK-2342"], by_name["ISS (ZARYA)"]
    s_est, iss_est = estimate_decay([starlink, iss], max_days=36525)
    assert starlink.perigee_km < 160 and s_est.lifetime_days < 2
    assert s_est.method == "ndot" and s_est.confidence == "MEDIUM"
    assert iss_est.lifetime_days > 365
