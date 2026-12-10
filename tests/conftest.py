import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CATALOG = os.path.join(ROOT, "data", "raw", "3le.txt")
INPUT = os.path.join(ROOT, "data", "raw", "input_sat.tle")

needs_catalog = pytest.mark.skipif(not os.path.exists(CATALOG), reason="data/raw/3le.txt not present")


@pytest.fixture(scope="session")
def config():
    from src.utils import load_settings
    return load_settings(os.path.join(ROOT, "config", "settings.yaml"))


@pytest.fixture(scope="session")
def catalog():
    from src.ingest import parse_tle_catalog
    return parse_tle_catalog(CATALOG)


@pytest.fixture(scope="session")
def input_sat():
    from src.ingest import load_input_satellite
    return load_input_satellite(INPUT)
