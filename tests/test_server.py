import pytest

from tests.conftest import needs_catalog

pytestmark = needs_catalog

TLE = """0 STARLINK-32648
1 62301U 24239A   26221.63251098  .00008157  00000-0  25227-3 0  9991
2 62301  53.1592 189.0689 0001711  91.9214 268.1984 15.34404431 93005"""


@pytest.fixture(scope="module")
def client():
    from web.server import app
    return app.test_client()


def test_catalog_status(client):
    s = client.get("/api/catalog/status").get_json()
    assert s["object_count"] > 1000
    assert {"median_epoch_utc", "forecast_start_utc", "object_types"} <= s.keys()


def test_search(client):
    data = client.get("/api/catalog?q=62301&limit=5").get_json()
    assert data["satellites"][0]["norad_id"] == 62301


def test_unknown_satellite(client):
    assert client.get("/api/satellite/1").status_code == 404
    assert client.post("/api/analyze/1").status_code == 404


def test_analyze_sync_and_job_lookup(client):
    r = client.post("/api/analyze/62301?sync=1", json={"settings": {"forecast_hours": 2}})
    job = r.get_json()
    assert r.status_code == 200 and job["status"] == "done"
    res = job["result"]
    assert res["forecast_hours"] == 2
    assert sum(res[k] for k in ("critical", "high", "medium", "low", "negligible")) == res["total_events"]
    again = client.get(f"/api/jobs/{job['job_id']}").get_json()
    assert again["status"] == "done"
    # identical request is served from cache
    cached = client.post("/api/analyze/62301", json={"settings": {"forecast_hours": 2}}).get_json()
    assert cached["cached"] is True


def test_settings_validation(client):
    r = client.post("/api/analyze/62301", json={"settings": {"forecast_hours": 999}})
    assert r.status_code == 400


def test_custom_tle_and_upload_limit(client):
    r = client.post("/api/custom_tle", json={"tle_text": TLE})
    assert r.get_json()["norad_id"] == 62301
    assert client.post("/api/custom_tle", json={"tle_text": "nonsense"}).status_code == 400
    big = client.post("/api/custom_tle", data={"tle_text": "x" * 400_000})
    assert big.status_code == 413


def test_encounter_and_track(client):
    t = client.get("/api/encounter/62301/60372?tca=2026-08-10T02:44:25.067Z").get_json()
    assert min(t["distance_km"]) == pytest.approx(3.238, abs=0.01)
    track = client.get("/api/satellite/62301/track").get_json()
    assert track["frame"] == "ECEF"
    assert len(track["inertial_ecef_km"]) > 100
    assert len(track["ground_ecef_km"]) == len(track["ground_t_unix"]) > 100
    assert client.get("/api/encounter/62301/60372?tca=bad").status_code == 400


def test_no_wildcard_cors(client):
    r = client.get("/api/catalog/status", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in r.headers


def test_satellite_state(client):
    s = client.get("/api/satellite/62301/state").get_json()
    assert 300 < s["alt_km"] < 600
    assert 7.0 < s["speed_kms"] < 8.0
    assert -90 <= s["lat_deg"] <= 90 and -180 <= s["lon_deg"] <= 180
    assert client.get("/api/satellite/1/state").status_code == 404


def test_catalog_type_filter(client):
    data = client.get("/api/catalog?type=DEBRIS&limit=20").get_json()
    assert data["satellites"] and all(s["object_type"] == "DEBRIS" for s in data["satellites"])


def test_positions_binary_matches_index(client):
    import numpy as np

    idx = client.get("/api/catalog/index").get_json()
    assert len(idx["norad_ids"]) == len(idx["types"]) == idx["count"]
    r = client.get("/api/positions.bin")
    assert r.status_code == 200
    assert r.headers["X-Catalog-Version"] == idx["version"]
    arr = np.frombuffer(r.data, dtype="<f4").reshape(-1, 6)
    assert arr.shape[0] == idx["count"]
    valid = ~np.isnan(arr[:, 0])
    assert int(r.headers["X-Valid"]) == valid.sum() > 0.9 * idx["count"]
    radius = np.linalg.norm(arr[valid, :3], axis=1)
    assert radius.min() > 6378 * 0.95

    # The binary snapshot agrees with the per-object state endpoint
    t = float(r.headers["X-Time-Unix"])
    i = idx["norad_ids"].index(62301)
    state = client.get(f"/api/satellite/62301/state?t={t}").get_json()
    assert np.allclose(arr[i, :3], state["ecef_km"], atol=0.05)


def test_catalog_reload(client):
    s = client.post("/api/catalog/reload").get_json()
    assert s["object_count"] > 1000


def test_constellations_list_and_detail(client):
    found = client.get("/api/constellations").get_json()["constellations"]
    counts = [c["count"] for c in found]
    assert counts == sorted(counts, reverse=True)
    keys = {c["key"] for c in found}
    assert {"starlink", "oneweb", "gps"} <= keys

    star = client.get("/api/constellations/starlink").get_json()
    assert star["operator"] == "SpaceX" and 62301 in star["norad_ids"]
    assert star["count"] == len(star["norad_ids"])
    assert sum(s["count"] for s in star["shells"]) + star["other_count"] == star["count"]

    listed = client.get("/api/catalog?constellation=starlink&type=PAYLOAD&limit=5").get_json()
    assert listed["total_matches"] >= star["count"]
    assert all(s["constellation"] == "starlink" for s in listed["satellites"])

    assert client.get("/api/constellations/nope").status_code == 404
    assert client.get("/api/catalog?constellation=nope").status_code == 400
    assert client.get("/api/satellite/62301").get_json()["constellation_label"] == "Starlink"


def test_reentry_watch(client):
    data = client.get("/api/reentries?days=30").get_json()
    objs = data["objects"]
    assert data["count"] == len(objs) > 0
    assert sum(data["counts"].values()) == data["count"]
    statuses = ["PAST", "DUE", "24H", "WEEK", "MONTH", "LATER"]
    assert all(o["status"] in statuses for o in objs)
    assert [o["predicted_unix"] for o in objs] == sorted(o["predicted_unix"] for o in objs)
    assert all(o["window_start_unix"] <= o["predicted_unix"] <= o["window_end_unix"] for o in objs)
    assert all(-30 <= o["days_from_reference"] <= 30 for o in objs)

    week = client.get("/api/reentries?days=7").get_json()
    assert week["count"] <= data["count"]
    assert client.get("/api/reentries?days=soon").status_code == 400
    assert client.get("/api/reentries?days=9999").get_json()["horizon_days"] == 365


def test_satellite_decay(client):
    soon = client.get("/api/reentries?days=1").get_json()["objects"][-1]
    d = client.get(f"/api/satellite/{soon['norad_id']}/decay").get_json()
    assert d["predicted_unix"] == pytest.approx(soon["predicted_unix"])
    perigees = [p[1] for p in d["curve"]]
    assert perigees[0] > perigees[-1] and len(d["curve"]) >= 2

    gps = client.get("/api/catalog?constellation=gps&limit=1").get_json()["satellites"][0]
    far = client.get(f"/api/satellite/{gps['norad_id']}/decay").get_json()
    assert far["lifetime_days"] is None and far["method"] == "none"
    assert client.get("/api/satellite/1/decay").status_code == 404


def test_decay_has_atmosphere_and_ground_track(client):
    soon = client.get("/api/reentries?days=1").get_json()["objects"][-1]
    d = client.get(f"/api/satellite/{soon['norad_id']}/decay").get_json()
    assert "NRLMSIS" in d["atmosphere"]["model"] or "CIRA" in d["atmosphere"]["model"]
    assert d["f107"]["epoch"] > 50 and len(d["f107"]["series"]) == 60
    g = d["ground_track"]
    radius = [sum(c * c for c in p) ** 0.5 for p in g["ecef_km"]]
    assert all(6400 < r < 6900 for r in radius)                    # inside the last few hundred km
    lat = [abs(p[2]) / r for p, r in zip(g["ecef_km"], radius)]
    import math
    assert max(lat) <= math.sin(math.radians(g["lat_limit_deg"])) + 1e-3
    assert d["window_start_unix"] - 1 <= g["start_unix"] < g["end_unix"] <= d["window_end_unix"] + 1


def _top_event(client):
    r = client.post("/api/analyze/62301?sync=1", json={"settings": {"forecast_hours": 24}})
    return r.get_json()["result"]["events"][0]


def test_avoidance_endpoint(client):
    ev = _top_event(client)
    base = f"/api/avoidance/62301/{ev['candidate_norad']}?tca={ev['tca_utc']}"
    assert client.get(base).status_code == 400                     # no target
    assert client.get(base + "&target_km=5&target_pc=1e-5").status_code == 400
    assert client.get(base + "&target_km=-1").status_code == 400
    d = client.get(base + f"&target_km={ev['min_distance_km'] + 2}").get_json()
    assert d["curve"][d["suggested"]]["miss_km"] == pytest.approx(ev["min_distance_km"] + 2, rel=1e-3)
    assert all(p["dv_ms"] > 0 for p in d["curve"])
    assert client.get(f"/api/avoidance/62301/1?tca={ev['tca_utc']}&target_km=5").status_code == 404


def test_breakup_endpoint(client):
    ev = _top_event(client)
    base = f"/api/breakup/62301/{ev['candidate_norad']}?tca={ev['tca_utc']}"
    d = client.get(base).get_json()
    assert d["catastrophic"] and d["energy_j_per_g"] > 40
    assert d["counts"][">1mm"] > d["counts"][">1cm"] > d["counts"][">10cm"] > 100
    assert sum(d["fates"].values()) == pytest.approx(d["counts"][">10cm"], rel=1e-6)
    assert len(d["fragments"]["a_km"]) == d["represented"] == len(d["gabbard"])
    again = client.get(base).get_json()
    assert again["fragments"]["a_km"] == d["fragments"]["a_km"]    # seeded: same cloud every time
    light = client.get(base + "&mass_a=1&mass_b=1").get_json()
    assert light["masses"]["a"]["source"] == "given" and light["counts"][">10cm"] < d["counts"][">10cm"]
    assert client.get(base + "&mass_a=-3").status_code == 400
    assert client.get(f"/api/breakup/62301/{ev['candidate_norad']}").status_code == 400


def test_environment_endpoints(client):
    d = client.get("/api/environment").get_json()
    assert len(d["mid_km"]) == len(d["collisions_per_year"]) == len(d["edges_km"]) - 1
    assert d["total_collisions_per_year"] > 0 and d["mean_years_between_collisions"] > 0
    o = client.get("/api/satellite/25544/environment").get_json()
    assert o["covered"] and o["collisions_per_year"] > 0 and o["radius_source"] == "family"
    assert client.get("/api/satellite/1/environment").status_code == 404


def test_sun_endpoint(client):
    d = client.get("/api/satellite/62301/sun?t=1786291260").get_json()
    assert d["state"] in ("SUNLIT", "PENUMBRA", "UMBRA") and -90 <= d["beta_deg"] <= 90
    assert 0 <= d["eclipse_fraction"] <= 0.5 and d["next_entry_unix"] > 1786291260
    assert client.get("/api/satellite/62301/sun?t=soon").status_code == 400
    assert client.get("/api/satellite/1/sun").status_code == 404
