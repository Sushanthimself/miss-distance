import math

import numpy as np
import pytest

from src.calibration import Residual, fit_error_model, residuals, to_yaml

DAY = 86400.0


def test_fit_recovers_known_error_model():
    rng = np.random.default_rng(7)
    true = {"radial": 0.15, "intrack": 0.6, "crosstrack": 0.2, "sma": 0.01, "k": 0.25}
    rows = []
    n, a = 15.1 * 2 * math.pi / DAY, 6928.0
    for _ in range(4000):
        age = rng.uniform(0.2, 6.0)
        t = age * DAY
        nd = rng.uniform(0, 4e-13)
        da = rng.normal(0, true["sma"])
        kd = rng.normal(0, true["k"])
        dr = math.sqrt(2) * rng.normal(0, true["radial"]) + da - kd * (2 / 3) * a * nd * t / n
        dt = math.sqrt(2) * rng.normal(0, true["intrack"]) - 1.5 * n * da * t + kd * 0.5 * a * nd * t * t
        dn = math.sqrt(2) * rng.normal(0, true["crosstrack"])
        rows.append(Residual("leo", age, n, a, nd, dr, dt, dn))
    fit = fit_error_model(rows)["leo"]
    for key in ("radial", "intrack", "crosstrack", "sma"):
        assert fit[key] == pytest.approx(true[key], rel=0.15), key
    assert fit["density_uncertainty"] == pytest.approx(true["k"], rel=0.2)
    assert "leo:" in to_yaml({"leo": fit})


def test_identical_catalogs_give_no_pairs(catalog):
    assert residuals(catalog[:50], catalog[:50]) == []
