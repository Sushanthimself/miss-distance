from dataclasses import dataclass

import pytest

from src.constellations import (
    BY_KEY,
    CONSTELLATIONS,
    _inclination_clusters,
    constellation_of,
    group_members,
    summarize,
)


@dataclass
class FakeSat:
    norad_id: int
    name: str
    inclination_deg: float
    perigee_km: float
    apogee_km: float
    object_type: str = "PAYLOAD"


@pytest.mark.parametrize("name, object_type, expected", [
    ("STARLINK-32648", "PAYLOAD", "starlink"),
    ("ONEWEB-0012", "PAYLOAD", "oneweb"),
    ("COSMOS 2584(GLONASS)", "PAYLOAD", "glonass"),
    ("CHINASAT 32 (BEIDOU 1)", "PAYLOAD", "beidou"),
    ("NAVSTAR 83 (USA 440)", "PAYLOAD", "gps"),
    ("FLOCK 4G 8", "PAYLOAD", "planet"),
    ("SKYSAT C4", "PAYLOAD", "planet"),
    ("HULIANWANG DIGUI-01", "PAYLOAD", "guowang"),
    ("starlink-1007", "PAYLOAD", "starlink"),          # case-insensitive
    ("IRIDIUM 33 DEB", "DEBRIS", None),                 # debris keeps the name but is not a member
    ("STARLINK-34343 DEB", "DEBRIS", None),
    ("ISS (ZARYA)", "PAYLOAD", None),
    ("COSMOS 2251", "PAYLOAD", None),
    ("SDARIUS", "PAYLOAD", None),                        # ^SDA\b needs a word break
])
def test_constellation_of(name, object_type, expected):
    assert constellation_of(name, object_type) == expected


def test_keys_are_unique_and_regex_safe():
    keys = [c.key for c in CONSTELLATIONS]
    assert len(keys) == len(set(keys)) == len(BY_KEY)
    assert all(k.isidentifier() for k in keys)


def test_inclination_clusters_split_on_gaps():
    incs = [53.0, 53.2, 43.0, 97.6, 53.05, 54.1, 55.0]
    labels = _inclination_clusters(incs)
    assert labels[0] == labels[1] == labels[4] == labels[5] == labels[6]   # 53-55 chained by gaps under 1 deg
    assert len({labels[0], labels[2], labels[3]}) == 3


def test_summarize_merges_a_shell_spread_over_bins():
    # 30 satellites spread 1170-1230 km at 87.9 deg are one shell, not three
    sats = [FakeSat(i, f"ONEWEB-{i:04d}", 87.9, 1170 + 2 * i, 1170 + 2 * i) for i in range(30)]
    sats.append(FakeSat(99, "ONEWEB-0099", 87.9, 600, 600))           # one straggler
    s = summarize("oneweb", sats)
    assert s["count"] == 31
    assert len(s["shells"]) == 1
    assert s["shells"][0]["count"] == 30 and 1190 <= s["shells"][0]["altitude_km"] <= 1210
    assert s["other_count"] == 1
    assert s["altitude_km"]["min"] == 600


def test_group_members_skips_non_members():
    sats = [
        FakeSat(1, "STARLINK-1", 53, 550, 550),
        FakeSat(2, "IRIDIUM 33 DEB", 86, 700, 800, "DEBRIS"),
        FakeSat(3, "ISS (ZARYA)", 51.6, 410, 420),
    ]
    assert {k: [s.norad_id for s in v] for k, v in group_members(sats).items()} == {"starlink": [1]}
