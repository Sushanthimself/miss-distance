import math

import numpy as np
import pytest

from src.propagate import satrec_from_lines
from src.sun import (
    AU_KM, R_E_KM, eclipse_fraction, right_ascension_declination, shadow_fraction, sun_position_km,
    sun_report,
)

L1 = "1 62301U 24239A   26221.63251098  .00008157  00000-0  25227-3 0  9991"
L2 = "2 62301  53.1592 189.0689 0001711  91.9214 268.1984 15.34404431 93005"


def test_sun_matches_meeus_example_25a():
    # 1992 October 13.0 TD: α = 13h13m31.4s = 198.38083°, δ = −7°47'06" = −7.78507°
    ra, dec = right_ascension_declination(2448908.5)
    assert ra == pytest.approx(198.38083, abs=0.01)
    assert dec == pytest.approx(-7.78507, abs=0.01)
    assert np.linalg.norm(sun_position_km(2448908.5)) / AU_KM == pytest.approx(0.99766, abs=1e-4)


def test_shadow_fraction():
    s = np.array([AU_KM, 0.0, 0.0])
    assert shadow_fraction([-7000.0, 0, 0], s) == 0.0            # straight behind the Earth
    assert shadow_fraction([7000.0, 0, 0], s) == 1.0             # between the Earth and the Sun
    assert shadow_fraction([0, 7000.0, 0], s) == 1.0             # beside it
    # across the edge of the shadow the visible fraction rises steadily from 0 to 1
    ys = np.linspace(R_E_KM - 60, R_E_KM + 60, 61)
    nu = shadow_fraction(np.stack([np.full_like(ys, -7000.0), ys, np.zeros_like(ys)], axis=-1), s)
    assert nu[0] == 0.0 and nu[-1] == 1.0 and np.all(np.diff(nu) >= -1e-12)
    assert 0.0 < nu[30] < 1.0


def test_eclipse_fraction():
    assert eclipse_fraction(400.0, 0.0) == pytest.approx(0.390, abs=0.002)
    limit = math.degrees(math.asin(R_E_KM / (R_E_KM + 400.0)))
    assert eclipse_fraction(400.0, limit + 0.5) == 0.0
    assert eclipse_fraction(400.0, 30.0) < eclipse_fraction(400.0, 0.0)


def test_report_is_consistent_with_sgp4_samples():
    rec = satrec_from_lines(L1, L2)
    t0 = 1786291260.0
    rep = sun_report(rec, t0)
    assert rep["eclipse_fraction_sampled"] == pytest.approx(rep["eclipse_fraction"], abs=0.02)
    for key, before_in in (("next_entry_unix", False), ("next_exit_unix", True)):
        t = rep[key]
        assert t is not None and t > t0
        e1 = sun_report(rec, t - 3)["sun_fraction"]
        e2 = sun_report(rec, t + 3)["sun_fraction"]
        assert (e1 < 0.999) == before_in and (e2 < 0.999) != before_in
