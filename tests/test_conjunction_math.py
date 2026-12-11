import math

import numpy as np
import pytest

from src.conjunction_math import (
    bracket_lower_bound,
    estimate_pc,
    find_minimum_brackets,
    refine_tca,
    rtn_components,
)

DAY = 86400.0


class LinearSat:
    """Stand-in for sgp4.api.Satrec: straight-line motion, r = r0 + v t."""

    def __init__(self, r0, v):
        self.r0, self.v = np.array(r0, float), np.array(v, float)

    def sgp4(self, jd, fr):
        t = ((jd - 2460000.0) + fr) * DAY
        return 0, tuple(self.r0 + self.v * t), tuple(self.v)


def crossing_pair(miss_km=2.0, speed=10.0, t_ca=30.0):
    """A at rest, B passes it at *speed* km/s with closest approach *miss_km*
    at *t_ca* seconds after jd 2460000.0."""
    a = LinearSat([7000.0, 0.0, 0.0], [0.0, 0.0, 0.0])
    b = LinearSat([7000.0 + miss_km, -speed * t_ca, 0.0], [0.0, speed, 0.0])
    return a, b


def test_refine_tca_recovers_exact_miss_and_time():
    a, b = crossing_pair(miss_km=2.0, speed=10.0, t_ca=30.0)
    ap = refine_tca(a, b, 2460000.0, 0.0, 60.0 / DAY)
    assert ap.distance_km == pytest.approx(2.0, abs=0.01)     # within 10 m
    assert ap.fr * DAY == pytest.approx(30.0, abs=0.002)
    assert ap.rel_speed_kms == pytest.approx(10.0)


def test_coarse_grid_alone_misses_the_approach():
    """The old method: sample every 60 s and take the minimum."""
    a, b = crossing_pair(miss_km=2.0, speed=10.0, t_ca=30.0)
    samples = []
    for t in (0.0, 60.0):
        _, ra, _ = a.sgp4(2460000.0, t / DAY)
        _, rb, _ = b.sgp4(2460000.0, t / DAY)
        samples.append(np.linalg.norm(np.subtract(rb, ra)))
    assert min(samples) > 250          # ~300 km reported instead of 2 km


def test_lower_bound_is_conservative():
    lb = bracket_lower_bound(300.0, 300.0, vrel_kms=10.0, dt_s=60.0, accel_guard_kms2=0.02)
    assert lb <= 2.0


def test_find_minimum_brackets_including_ends():
    t = np.linspace(-5, 5, 11)
    d = np.abs(t) + 1
    rdot = t                                       # negative then positive
    assert find_minimum_brackets(d, rdot) == [(5, 6)] or find_minimum_brackets(d, rdot) == [(4, 5)]
    # separating from the start, closing at the end
    assert find_minimum_brackets(np.array([1, 2, 1.0]), np.array([1, 0.1, -1.0])) == [(0, 0), (2, 2)]


def test_rtn_components_circular_orbit():
    r = np.array([7000.0, 0, 0])
    v = np.array([0, 7.5, 0])
    radial, intrack, cross = rtn_components(r, v, np.array([1.0, 2.0, 3.0]))
    assert (radial, intrack, cross) == pytest.approx((1.0, 2.0, 3.0))


def test_pc_head_on_matches_closed_form():
    sigma, hbr = 0.1, 0.02
    cov = np.eye(3) * sigma ** 2
    pc = estimate_pc(np.zeros(3), np.array([0, 10.0, 0]), cov, hbr)
    assert pc == pytest.approx(1 - math.exp(-hbr ** 2 / (2 * sigma ** 2)), rel=1e-3)


def test_pc_offset_small_body_approximation():
    sigma, hbr, miss = 1.0, 0.01, 1.5
    cov = np.eye(3) * sigma ** 2
    pc = estimate_pc(np.array([miss, 0, 0]), np.array([0, 10.0, 0]), cov, hbr)
    approx = math.pi * hbr ** 2 * math.exp(-miss ** 2 / (2 * sigma ** 2)) / (2 * math.pi * sigma ** 2)
    assert pc == pytest.approx(approx, rel=1e-3)


def test_pc_ignores_along_velocity_offset():
    cov = np.eye(3) * 0.01
    v = np.array([0, 10.0, 0])
    assert estimate_pc(np.array([0, 5.0, 0]), v, cov, 0.02) == pytest.approx(
        estimate_pc(np.zeros(3), v, cov, 0.02))


# ---------------------------------------------------------------------------
# Modelled TLE covariance and maximum Pc
# ---------------------------------------------------------------------------
from types import SimpleNamespace

from src.conjunction_math import (
    DEFAULT_REGIME_ERRORS,
    covariance_eci,
    max_pc,
    orbit_regime,
    pc_2d,
    tle_covariance_rtn,
)


def _leo_sat(ndot_half=0.0):
    line1 = f"1 99999U 26001A   26221.50000000 {(' ' if ndot_half >= 0 else '-')}{abs(ndot_half):.8f}"[:43]
    line1 = line1.replace(" 0.", " .").replace("-0.", "-.")
    return SimpleNamespace(perigee_km=540.0, apogee_km=560.0, eccentricity=0.0014,
                           semi_major_axis_km=6928.0, mean_motion_revday=15.1, line1=line1.ljust(69))


def test_orbit_regimes():
    assert orbit_regime(400, 420, 0.001) == "leo"
    assert orbit_regime(1100, 1300, 0.01) == "leo_high"
    assert orbit_regime(20000, 20400, 0.01) == "meo"
    assert orbit_regime(35700, 35800, 0.0003) == "geo"
    assert orbit_regime(500, 39000, 0.74) == "heo"


def test_covariance_at_epoch_is_regime_diagonal():
    C = tle_covariance_rtn(_leo_sat(), 0.0)
    e = DEFAULT_REGIME_ERRORS["leo"]
    assert np.allclose(np.diag(C), [e["radial"] ** 2 + e["sma"] ** 2, e["intrack"] ** 2, e["crosstrack"] ** 2])
    assert C[0, 1] == 0.0


def test_radial_intrack_correlation_has_sign_of_minus_n_t():
    sat = _leo_sat()
    n = sat.mean_motion_revday * 2 * math.pi / DAY
    sa = DEFAULT_REGIME_ERRORS["leo"]["sma"]
    for days in (1.0, -1.0):
        C = tle_covariance_rtn(sat, days)
        assert np.sign(C[0, 1]) == np.sign(-1.5 * n * days * DAY)
        assert C[0, 1] == pytest.approx(-1.5 * n * days * DAY * sa ** 2)


def test_drag_term_grows_with_time_squared():
    quiet, draggy = _leo_sat(0.0), _leo_sat(0.0005)
    extra = [math.sqrt(tle_covariance_rtn(draggy, d)[1, 1] - tle_covariance_rtn(quiet, d)[1, 1])
             for d in (1.0, 2.0)]
    assert extra[1] / extra[0] == pytest.approx(4.0, rel=1e-6)       # σ ∝ t²
    ndot = 2 * 0.0005 * 2 * math.pi / DAY ** 2
    assert extra[0] == pytest.approx(0.2 * 0.5 * 6928.0 * ndot * DAY ** 2, rel=1e-6)


def test_covariance_eci_accepts_sigmas_or_matrix():
    r, v = np.array([7000.0, 0, 0]), np.array([0, 7.5, 0])
    sig = np.array([0.1, 0.5, 0.2])
    assert np.allclose(covariance_eci(r, v, sig), covariance_eci(r, v, np.diag(sig ** 2)))


def test_max_pc_isotropic_closed_form():
    # For a small hard body, max over scale of HBR²/(2σ²)·exp(-d²/2σ²) is HBR²/(e·d²)
    for d, hbr in ((3.0, 0.02), (1.0, 0.005), (10.0, 0.03)):
        m = max_pc(np.array([d, 0.0]), np.eye(2) * 0.3 ** 2, hbr)
        assert m.pc_max == pytest.approx(hbr ** 2 / (math.e * d ** 2), rel=1e-4)
        assert m.k_star == pytest.approx(d / 0.3 / math.sqrt(2), rel=1e-2)


def test_dilution_flag_follows_scale_factor():
    miss = np.array([1.0, 0.0])
    tight = max_pc(miss, np.eye(2) * 0.1 ** 2, 0.02)      # k* = 7: more uncertainty would raise Pc
    loose = max_pc(miss, np.eye(2) * 5.0 ** 2, 0.02)      # k* = 0.14: dilution region
    assert not tight.dilution and tight.k_star > 1
    assert loose.dilution and loose.k_star < 1
    assert loose.pc_max > pc_2d(miss, np.eye(2) * 5.0 ** 2, 0.02)


def test_pc_2d_does_not_underflow_far_from_the_disc():
    from src.conjunction_math import log_pc_2d
    lp = log_pc_2d(np.array([5.0, 0.0]), np.eye(2) * 0.1 ** 2, 0.02)
    assert np.isfinite(lp) and lp < -1000
