import math
from types import SimpleNamespace

import numpy as np
import pytest

from src import environment
from src.environment import (
    R_E_KM, SECONDS_PER_YEAR, build, crossing_speed_table, fraction_below, shell_fractions,
    shell_volumes_km3,
)
from tests.conftest import needs_catalog


def _obj(alt_km, incl, ecc=0.0, name="OBJECT X DEB", norad=1):
    a = R_E_KM + alt_km
    return SimpleNamespace(norad_id=norad, name=name, object_type="DEBRIS", semi_major_axis_km=a,
                           eccentricity=ecc, inclination_deg=incl, perigee_km=a * (1 - ecc) - R_E_KM,
                           apogee_km=a * (1 + ecc) - R_E_KM, line1="", line2="")


def test_time_below_a_radius_follows_keplers_equation():
    a, e = 7000.0, 0.05
    assert fraction_below(a * (1 - e), a, e) == pytest.approx(0.0)
    assert fraction_below(a * (1 + e), a, e) == pytest.approx(1.0)
    # at r = a: E = 90°, M = 90° − e rad, so the time below is ½ − e/π
    assert fraction_below(a, a, e) == pytest.approx(0.5 - e / math.pi)


def test_fractions_sum_to_one_and_circular_orbits_sit_in_one_shell():
    edges = np.arange(200.0, 2001.0, 20.0)
    f = shell_fractions([R_E_KM + 550.0, R_E_KM + 800.0, R_E_KM + 1500.0], [0.0, 0.03, 0.001], edges)
    assert f.sum(axis=1) == pytest.approx([1.0, 1.0, 1.0])
    assert np.count_nonzero(f[0]) == 1 and f[0][np.searchsorted(edges, 550.0, side="right") - 1] == 1.0
    assert np.count_nonzero(f[1]) > 20


def test_uniform_shell_density_and_kinetic_rate():
    # 400 debris objects at 805 km, half at 5° and half at 175° (head-on crossings)
    objs = [_obj(805.0, 5.0 if k % 2 else 175.0, norad=k) for k in range(400)]
    env = build(objs, edges_km=[800.0, 810.0])
    vol = shell_volumes_km3([800.0, 810.0])[0]
    assert env.total[0] == pytest.approx(400)
    assert env.as_dict()["total_density_per_km3"][0] == pytest.approx(400 / vol, rel=1e-3)

    v = math.sqrt(environment.MU_KM / (R_E_KM + 805.0))
    table = crossing_speed_table()
    # pair mix: ¼ (5,5) + ¼ (175,175) + ½ (5,175)
    v_rel = v * (0.25 * table[0, 0] + 0.25 * table[-1, -1] + 0.5 * table[0, -1])
    r = environment.objects.size_m(objs[0])[0]     # debris default radius (m) from src/objects.py
    sigma = math.pi * (2 * r) ** 2 * 1e-6
    want = 0.5 * 400 ** 2 / vol * sigma * v_rel * SECONDS_PER_YEAR
    assert env.rate_per_year[0] == pytest.approx(want, rel=1e-9)
    assert env.rate_all_per_year[0] == pytest.approx(want, rel=1e-9)     # nobody here can steer


def test_crossing_speeds():
    t = crossing_speed_table()
    assert np.allclose(t, t.T)
    assert t[0, -1] == pytest.approx(2.0, abs=0.01)           # opposite directions: 2v
    assert t[0, 0] < 0.2                                       # nearly co-planar: slow
    # two near-polar orbits with random nodes cross at γ ≈ ΔΩ: mean of 2·sin(ΔΩ/2) is 4/π
    assert t[8, 8] == pytest.approx(4 / math.pi, rel=0.01)


def test_steered_constellations_are_left_out_of_the_headline():
    free = [_obj(550.0, 53.0 + k % 5, norad=k) for k in range(100)]
    steered = [_obj(550.0, 53.0, name=f"STARLINK-{1000 + k}", norad=1000 + k) for k in range(300)]
    for s in steered:
        s.object_type = "PAYLOAD"
    env = build(free + steered, edges_km=[540.0, 560.0])
    only_free = build(free, edges_km=[540.0, 560.0])
    assert env.rate_per_year[0] == pytest.approx(only_free.rate_per_year[0])
    assert env.rate_all_per_year[0] > 10 * env.rate_per_year[0]


def test_object_rate_against_a_uniform_shell():
    objs = [_obj(805.0, 98.0 if k % 2 else 82.0, norad=k) for k in range(1000)]
    env = build(objs, edges_km=[800.0, 810.0])
    probe = _obj(805.0, 98.0)
    r = environment.objects.size_m(probe)[0]
    got = env.object_rate_per_year(probe.semi_major_axis_km, 0.0, 98.0, r, in_catalog=False)
    v = math.sqrt(environment.MU_KM / (R_E_KM + 805.0))
    t = crossing_speed_table()
    b98, b82 = int(environment.incl_bin(98.0)), int(environment.incl_bin(82.0))
    speed = v * 0.5 * (t[b98, b98] + t[b98, b82])
    want = 1000 / shell_volumes_km3([800.0, 810.0])[0] * speed * math.pi * (2 * r) ** 2 * 1e-6 * SECONDS_PER_YEAR
    assert got == pytest.approx(want, rel=1e-9)


@needs_catalog
def test_catalog_environment(catalog):
    d = build(catalog).as_dict()
    assert 440 <= d["peak_density_km"] <= 600                  # the Starlink shells
    assert 0.01 < d["total_collisions_per_year"] < 10
    assert d["total_collisions_per_year_unmanaged"] > d["total_collisions_per_year"]
    assert sum(d["regimes"].values()) == d["n_objects"] == len(catalog)
