import math

import numpy as np
import pytest

from src.conjunction_math import pc_2d
from src.maneuver import (
    MU_KM,
    Target,
    direction_label,
    kepler_propagate,
    lead_times_s,
    minimum_burn,
    position_sensitivity,
    propellant_kg,
)

R0 = 7000.0
V_CIRC = math.sqrt(MU_KM / R0)
PERIOD = 2 * math.pi * math.sqrt(R0 ** 3 / MU_KM)


def test_circular_orbit_returns_after_one_period_and_flips_at_half():
    r0, v0 = np.array([R0, 0, 0]), np.array([0, V_CIRC, 0])
    r, v = kepler_propagate(r0, v0, PERIOD)
    assert np.allclose(r, r0, atol=1e-6) and np.allclose(v, v0, atol=1e-9)
    r, _ = kepler_propagate(r0, v0, PERIOD / 2)
    assert np.allclose(r, -r0, atol=1e-6)


def test_elliptical_orbit_conserves_energy_and_momentum():
    r0, v0 = np.array([R0, 0, 0]), np.array([0, 1.25 * V_CIRC, 0.6])
    r, v = kepler_propagate(r0, v0, 12345.0)
    energy = lambda r, v: 0.5 * v @ v - MU_KM / np.linalg.norm(r)
    assert energy(r, v) == pytest.approx(energy(r0, v0), rel=1e-10)
    assert np.allclose(np.cross(r, v), np.cross(r0, v0), rtol=1e-10)


@pytest.mark.parametrize("orbits", [1, 3, 10])
def test_along_track_burn_matches_clohessy_wiltshire(orbits):
    """CW: after whole orbits an along-track Δv shifts the object by −3·τ·Δv
    along track and not at all radially."""
    r0, v0 = np.array([R0, 0, 0]), np.array([0, V_CIRC, 0])
    tau = orbits * PERIOD
    phi = position_sensitivity(r0, v0, tau)
    along = phi @ np.array([0, 1.0, 0])         # km per km/s
    assert along[1] == pytest.approx(-3 * tau, rel=0.01)
    assert abs(along[0]) < 1e-3 * 3 * tau


def _plane_case():
    # A sensitivity that moves the miss mostly along x, partly along y
    G = np.array([[-3000.0, 50.0, 0.0], [400.0, 0.0, 900.0]])
    miss = np.array([0.8, 0.0])
    cov2 = np.array([[0.09, 0.02], [0.02, 0.5]])
    return G, miss, cov2


def test_minimum_burn_hits_a_miss_target_exactly():
    G, miss, cov2 = _plane_case()
    dv = minimum_burn(G, miss, Target(miss_km=5.0), cov2, 0.02)
    assert np.linalg.norm(miss + G @ dv) == pytest.approx(5.0, rel=1e-6)
    # cheaper than reaching the same circle straight along the miss direction
    straight = np.linalg.pinv(G) @ (np.array([5.0, 0.0]) - miss)
    assert np.linalg.norm(dv) <= np.linalg.norm(straight) + 1e-12


def test_minimum_burn_reaches_a_pc_target():
    G, miss, cov2 = _plane_case()
    hbr = 0.02
    assert pc_2d(miss, cov2, hbr) > 1e-5
    dv = minimum_burn(G, miss, Target(pc=1e-5), cov2, hbr)
    assert pc_2d(miss + G @ dv, cov2, hbr) == pytest.approx(1e-5, rel=0.05)


def test_no_burn_when_the_target_is_already_met():
    G, miss, cov2 = _plane_case()
    assert not np.any(minimum_burn(G, miss, Target(miss_km=0.5), cov2, 0.02))
    assert not np.any(minimum_burn(G, np.array([20.0, 0.0]), Target(pc=1e-6), cov2, 0.02))


def test_rank_one_sensitivity_still_meets_the_target():
    G = np.outer([0.6, 0.8], [0.0, -2000.0, 0.0])      # only along-track burns matter
    miss = np.array([0.3, -0.2])
    dv = minimum_burn(G, miss, Target(miss_km=2.0), np.eye(2) * 0.04, 0.02)
    assert np.linalg.norm(miss + G @ dv) == pytest.approx(2.0, rel=1e-9)
    assert dv[0] == 0 and dv[2] == 0


def test_propellant_and_labels():
    assert propellant_kg(1.0, 800.0, 220.0) == pytest.approx(800 * (1 - math.exp(-1 / (220 * 9.80665))))
    assert direction_label(np.array([0.0, -2.0, 0.5])) == "retrograde"
    assert direction_label(np.array([3.0, -2.0, 0.5])) == "radially outward"
    lt = lead_times_s(36 * 3600)
    assert lt[0] == pytest.approx(900) and lt[-1] == pytest.approx(36 * 3600)
