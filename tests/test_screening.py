from datetime import datetime, timedelta, timezone

import pytest

from src.ingest import parse_tle_string
from src.screening import apogee_perigee_filter, resolve_start_time, screen_conjunctions
from tests.conftest import needs_catalog

LEO = parse_tle_string("""LEO
1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9005
2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537""")[0]
GEO = parse_tle_string("""GEO
1 41866U 16071A   24001.50000000 -.00000096  00000-0  00000-0 0  9990
2 41866   0.0176 270.4800 0001000 170.0000 100.0000  1.00271000 26000""")[0]


def test_broad_phase_overlap_and_self_exclusion():
    out = apogee_perigee_filter(LEO, [LEO, GEO], margin_km=50)
    assert out == []                        # self excluded, GEO far away
    out = apogee_perigee_filter(GEO, [LEO, GEO], margin_km=50)
    assert out == []


def test_resolve_start_time_modes(catalog=None):
    now = datetime(2024, 3, 1, tzinfo=timezone.utc)
    start, note = resolve_start_time("auto", [LEO], stale_days=3, now=now)
    assert start.date() == datetime(2024, 1, 1).date() and "days old" in note
    start, _ = resolve_start_time("now", [LEO], now=now)
    assert start == now
    fresh = datetime(2024, 1, 2, tzinfo=timezone.utc)
    assert resolve_start_time("auto", [LEO], stale_days=3, now=fresh)[0] == fresh


@needs_catalog
def test_known_close_approach_is_found(input_sat, catalog, config):
    """Regression: STARLINK-32648 vs STARLINK-32268 pass ~3.24 km apart.
    The old 60 s grid reported nothing closer than ~13 km for this satellite."""
    cand = [s for s in catalog if s.norad_id == 60372]
    start, _ = resolve_start_time("catalog_epoch", catalog)
    events, stats = screen_conjunctions(input_sat, cand, 24, 60, 50, start=start, config=config)
    closest = min(events, key=lambda e: e.min_distance_km)
    assert closest.min_distance_km == pytest.approx(3.238, abs=0.01)
    assert len(events) >= 2                 # repeat passes are kept
    assert stats.skipped_objects == 0
    for e in events:
        assert 0 <= e.hours_from_start <= 24
        assert (e.radial_km ** 2 + e.intrack_km ** 2 + e.crosstrack_km ** 2) ** 0.5 == pytest.approx(
            e.min_distance_km, abs=1e-3)


@needs_catalog
def test_step_size_does_not_change_results(input_sat, catalog, config):
    cand = [s for s in catalog if s.norad_id == 60372]
    start, _ = resolve_start_time("catalog_epoch", catalog)
    a, _ = screen_conjunctions(input_sat, cand, 6, 30, 50, start=start, config=config)
    b, _ = screen_conjunctions(input_sat, cand, 6, 120, 50, start=start, config=config)
    assert [round(e.min_distance_km, 3) for e in a] == [round(e.min_distance_km, 3) for e in b]
