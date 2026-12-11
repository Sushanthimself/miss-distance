import math
from types import SimpleNamespace

import pytest

from src import objects, satcat
from src.satcat import SatcatEntry


def _sat(name, otype, norad=90000):
    return SimpleNamespace(name=name, object_type=otype, norad_id=norad)


@pytest.fixture(autouse=True)
def empty_satcat():
    saved = satcat.entries()
    satcat.set_entries({})
    yield
    satcat.set_entries(saved)


def test_family_beats_rcs_and_defaults():
    satcat.set_entries({25544: SatcatEntry(25544, "ISS (ZARYA)", "PAYLOAD", "+", "ISS", "1998-11-20", "", 399.0)})
    p = objects.properties(_sat("ISS (ZARYA)", "PAYLOAD", 25544))
    assert (p.radius_source, p.mass_source, p.family) == ("family", "family", "International Space Station")
    assert p.radius_m == 55.0 and p.mass_kg == 420_000.0
    assert p.rcs_m2 == 399.0


def test_starlink_generations():
    assert objects.properties(_sat("STARLINK-31234", "PAYLOAD")).family == "Starlink V2 Mini"
    assert objects.properties(_sat("STARLINK-1007", "PAYLOAD")).family == "Starlink V1/V1.5"


def test_rocket_body_family_only_matches_rocket_bodies():
    assert objects.properties(_sat("FALCON 9 R/B", "ROCKET_BODY")).mass_kg == 4000.0
    # A debris piece named after the stage is not the stage
    deb = objects.properties(_sat("FALCON 9 DEB", "DEBRIS"))
    assert deb.family is None and deb.radius_source == "default"


def test_rcs_gives_equivalent_radius_and_debris_mass():
    satcat.set_entries({1: SatcatEntry(1, "SL-8 DEB", "DEBRIS", "", "CIS", "", "", 0.5)})
    p = objects.properties(_sat("SL-8 DEB", "DEBRIS", 1))
    assert p.radius_source == "RCS"
    assert p.radius_m == pytest.approx(math.sqrt(0.5 / math.pi))
    # mass from area with A/M = 0.1 m²/kg
    assert p.mass_kg == pytest.approx(0.5 / objects.DEBRIS_AREA_TO_MASS)
    assert p.mass_source == "RCS"


def test_satcat_type_overrides_name_guess():
    satcat.set_entries({7: SatcatEntry(7, "OBJECT A", "PAYLOAD", "+", "US", "", "", None)})
    p = objects.properties(_sat("OBJECT A", "UNKNOWN", 7))
    assert p.object_type == "PAYLOAD"
    assert (p.radius_m, p.mass_kg) == objects.TYPE_DEFAULTS["PAYLOAD"]


def test_hard_body_radius_sums_and_labels():
    hbr, src = objects.hard_body_radius_m(_sat("IRIDIUM 33", "PAYLOAD"), _sat("COSMOS 2251 DEB", "DEBRIS"))
    assert hbr == pytest.approx(4.0 + objects.TYPE_DEFAULTS["DEBRIS"][0])
    assert src == "family + default"


def test_satcat_parse(tmp_path):
    path = tmp_path / "satcat.csv"
    path.write_text(
        "OBJECT_NAME,OBJECT_ID,NORAD_CAT_ID,OBJECT_TYPE,OPS_STATUS_CODE,OWNER,LAUNCH_DATE,LAUNCH_SITE,"
        "DECAY_DATE,PERIOD,INCLINATION,APOGEE,PERIGEE,RCS,DATA_STATUS_CODE,ORBIT_CENTER,ORBIT_TYPE\n"
        "IRIDIUM 33,1997-051C,24946,PAY,-,US,1997-09-14,PKMTR,,100.0,86.4,780,770,2.5190,,EA,ORB\n"
        "STARLINK-1080,2020-001A,44937,PAY,D,US,2020-01-07,AFETR,2026-12-09,,,,,,,EA,IMP\n"
    )
    entries = satcat.parse_satcat(str(path))
    assert entries[24946].rcs_m2 == pytest.approx(2.519)
    assert entries[24946].ops_status_label == "Nonoperational"
    assert entries[44937].decay_date == "2026-12-09" and entries[44937].rcs_m2 is None
    assert satcat.load(str(tmp_path / "missing.csv")) == 0 and not satcat.loaded()
