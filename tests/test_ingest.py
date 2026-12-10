from sgp4.api import Satrec

from src.ingest import _decode_alpha5, classify_object_type, parse_tle_string

ISS = """ISS (ZARYA)
1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9005
2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537"""


def test_parse_3le_celestrak():
    [sat] = parse_tle_string(ISS)
    assert sat.name == "ISS (ZARYA)"
    assert sat.norad_id == 25544
    assert abs(sat.inclination_deg - 51.6416) < 1e-9
    assert 300 < sat.perigee_km < sat.apogee_km < 400


def test_parse_spacetrack_prefix_and_2le():
    st = "0 " + ISS
    assert parse_tle_string(st)[0].name == "ISS (ZARYA)"
    two = "\n".join(ISS.splitlines()[1:])
    assert parse_tle_string(two)[0].name == "NORAD-25544"


def test_parse_ignores_noise_around_tle():
    text = "```\nsome note\n" + ISS + "\n```\nmore text"
    assert len(parse_tle_string(text)) == 1


def test_alpha5():
    assert _decode_alpha5("A0000") == 100000
    assert _decode_alpha5("Z9999") == 359999
    assert _decode_alpha5("25544") == 25544


def test_epoch_jd_matches_sgp4():
    [sat] = parse_tle_string(ISS)
    rec = Satrec.twoline2rv(sat.line1, sat.line2)
    assert abs(sat.epoch_jd - (rec.jdsatepoch + rec.jdsatepochF)) < 1e-8


def test_object_type():
    assert classify_object_type("CZ-6A DEB") == "DEBRIS"
    assert classify_object_type("FALCON 9 R/B") == "ROCKET_BODY"
    assert classify_object_type("STARLINK-1234") == "PAYLOAD"
    assert classify_object_type("NORAD-99999") == "UNKNOWN"
