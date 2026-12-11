import math

import numpy as np
import pytest

from src.breakup import (
    CATASTROPHIC_J_PER_G,
    MU_KM,
    Parent,
    am_params_large,
    am_params_small,
    area_m2,
    energy_to_mass_j_per_g,
    fragment_fates,
    fragment_mass_parameter,
    j2_rates,
    n_larger_than,
    sample_chi,
    sample_dv_ms,
    sample_lengths,
    simulate_collision,
    state_to_elements,
)


def test_fragment_count_formula():
    assert n_larger_than(0.1, 1000.0) == pytest.approx(0.1 * 1000 ** 0.75 * 0.1 ** -1.71)
    assert n_larger_than(0.01, 1000.0) / n_larger_than(0.1, 1000.0) == pytest.approx(10 ** 1.71)


def test_iridium_cosmos_gives_about_1200_large_fragments():
    M, catastrophic, m_t, m_p = fragment_mass_parameter(560.0, 900.0, 11.7)
    assert catastrophic and (m_t, m_p) == (900.0, 560.0) and M == 1460.0
    assert n_larger_than(0.1, M) == pytest.approx(1211, rel=0.01)


def test_catastrophic_threshold_is_40_j_per_g():
    # v at which ½·m_p·v² / m_t is exactly 40 J/g for 1 kg into 1000 kg
    v_crit = math.sqrt(2 * CATASTROPHIC_J_PER_G * 1000 * 1000.0 / 1.0) / 1000.0     # km/s
    assert energy_to_mass_j_per_g(1000.0, 1.0, v_crit) == pytest.approx(40.0)
    below = fragment_mass_parameter(1000.0, 1.0, v_crit * 0.99)
    above = fragment_mass_parameter(1000.0, 1.0, v_crit * 1.01)
    assert not below[1] and above[1]
    assert below[0] == pytest.approx(1.0 * (v_crit * 0.99) ** 2)      # m_p·v² when cratering
    assert above[0] == 1001.0


def test_area_fit_is_continuous_at_the_switch():
    assert area_m2(0.00167 - 1e-9) == pytest.approx(area_m2(0.00167 + 1e-9), rel=1e-3)


def test_parameter_ramps_are_continuous():
    lam = np.array([-1.95, -1.1, -0.7, -0.5, -0.3, -0.1, 0.0, 0.55])
    for kind in ("sc", "rb"):
        a, b = np.array(am_params_large(lam - 1e-9, kind)), np.array(am_params_large(lam + 1e-9, kind))
        assert np.allclose(a, b, atol=1e-6)
    mu, sig = am_params_small(np.array([-1.75, -1.25]))
    assert np.allclose(mu, [-0.3, -1.0])


@pytest.mark.parametrize("lc,kind", [(0.5, "sc"), (0.5, "rb"), (0.02, "sc")])
def test_sampled_area_to_mass_and_speed_match_the_model(lc, kind):
    rng = np.random.default_rng(3)
    n = 200_000
    chi = sample_chi(np.full(n, lc), kind, rng)
    lam = math.log10(lc)
    if lc > 0.11:
        a, m1, s1, m2, s2 = (float(x) for x in am_params_large(lam, kind))
        mean = a * m1 + (1 - a) * m2
        var = a * (s1 ** 2 + m1 ** 2) + (1 - a) * (s2 ** 2 + m2 ** 2) - mean ** 2
    else:
        mean, sd = (float(x) for x in am_params_small(lam))
        var = sd ** 2
    assert chi.mean() == pytest.approx(mean, abs=0.01)
    assert chi.var() == pytest.approx(var, rel=0.03)
    nu = np.log10(sample_dv_ms(chi, rng))
    assert nu.mean() == pytest.approx(0.9 * mean + 2.9, abs=0.01)
    assert (nu - (0.9 * chi + 2.9)).std() == pytest.approx(0.4, rel=0.02)


def test_sizes_follow_the_power_law():
    rng = np.random.default_rng(5)
    lc = sample_lengths(400_000, 0.1, 100.0, rng)
    # Share above 1 m should be N(>1)/N(>0.1) = 10^-1.71
    assert (lc > 1.0).mean() == pytest.approx(10 ** -1.71, rel=0.05)


def test_elements_of_a_circular_orbit_and_j2_drift():
    r, v = np.array([[7000.0, 0, 0]]), np.array([[0, 0, math.sqrt(MU_KM / 7000.0)]])
    el = state_to_elements(r, v)
    assert el["a"][0] == pytest.approx(7000.0) and el["e"][0] < 1e-9
    assert el["i"][0] == pytest.approx(math.pi / 2)
    raan_dot, argp_dot, m_dot = j2_rates(7000.0, 0.0, math.radians(98.0))
    # Sun-synchronous-ish: about +1 degree per day
    assert math.degrees(raan_dot) * 86400 == pytest.approx(0.99, abs=0.1)


def test_simulation_is_reproducible_and_conserves_counts():
    r = np.array([7168.0, 0.0, 0.0])
    a = Parent("A", 560.0, "sc", r, np.array([0.0, 0.47, 7.44]))
    b = Parent("B", 900.0, "sc", r, np.array([0.0, -6.0, 4.4]))
    one, two = simulate_collision(a, b, seed=4), simulate_collision(a, b, seed=4)
    assert np.array_equal(one.fragments["a"], two.fragments["a"], equal_nan=True)
    assert one.catastrophic and one.represented * one.weight == pytest.approx(one.counts[">10cm"])
    fates = fragment_fates(one, np.full(one.represented, 10.0))
    assert sum(fates.values()) == pytest.approx(one.counts[">10cm"])
