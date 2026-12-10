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
