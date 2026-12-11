import pytest

from src.risk import LEVELS, assess


@pytest.mark.parametrize("miss,pc,expected", [
    (0.5, 0.0, "CRITICAL"),
    (20.0, 2e-4, "CRITICAL"),     # Pc alone is enough
    (3.0, 0.0, "HIGH"),
    (20.0, 2e-5, "HIGH"),
    (10.0, 0.0, "MEDIUM"),
    (20.0, 1e-6, "MEDIUM"),
    (20.0, 0.0, "LOW"),
    (40.0, 0.0, "NEGLIGIBLE"),
])
def test_base_levels(miss, pc, expected):
    a = assess(miss, pc, radial_km=5.0, hours_to_tca=24.0, tle_age_days=1.0)
    assert a["risk_level"] == expected
    assert a["confidence"] == "HIGH"


def test_small_radial_gap_soon_promotes():
    a = assess(10.0, 0.0, radial_km=0.2, hours_to_tca=3.0, tle_age_days=1.0)
    assert a["risk_level"] == "HIGH"
    assert any("Raised" in r for r in a["reasons"])


def test_small_radial_gap_far_future_does_not_promote():
    assert assess(10.0, 0.0, 0.2, 20.0, 1.0)["risk_level"] == "MEDIUM"


def test_stale_tle_demotes_but_not_below_low():
    a = assess(0.5, 0.0, 5.0, 24.0, tle_age_days=10.0)
    assert a["risk_level"] == "HIGH" and a["confidence"] == "LOW"
    assert assess(20.0, 0.0, 5.0, 24.0, 10.0)["risk_level"] == "LOW"
    assert assess(40.0, 0.0, 5.0, 24.0, 10.0)["risk_level"] == "NEGLIGIBLE"


def test_score_monotonic_in_distance():
    s = [assess(d, 0.0, 5.0, 24.0, 1.0)["score"] for d in (0.5, 2, 10, 30)]
    assert s == sorted(s, reverse=True)
    assert all(0 <= v <= 100 for v in s)


def test_thresholds_come_from_config():
    cfg = {"risk_levels": {"critical": {"pc": 1e-4, "miss_km": 5.0}}}
    assert assess(3.0, 0.0, 5.0, 24.0, 1.0, cfg)["risk_level"] == "CRITICAL"


def test_levels_order():
    assert LEVELS == ["CRITICAL", "HIGH", "MEDIUM", "LOW", "NEGLIGIBLE"]


def test_dilution_adds_a_reason_without_changing_the_level():
    plain = assess(20.0, 1e-9, 3.0, 5.0, 1.0, {})
    diluted = assess(20.0, 1e-9, 3.0, 5.0, 1.0, {}, pc_max=3e-5, dilution=True)
    assert plain["risk_level"] == diluted["risk_level"] == "LOW"
    assert any("Dilution region" in r for r in diluted["reasons"])
    assert not any("Dilution region" in r for r in plain["reasons"])
