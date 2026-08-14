"""
src/ingest.py
Multi-format TLE ingestion with orbital metadata extraction.

Supports:
  - Space-Track 3LE  (line 0 starts with "0 ")
  - CelesTrak 3LE    (name line without "0 " prefix)
  - Standard 2LE     (no name lines; auto-names from NORAD ID)
  - Single-satellite TLE files (1-entry 3LE or 2LE)
"""

from __future__ import annotations

import math
import ssl
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import List

# ---------------------------------------------------------------------------
# Physical constants
# ---------------------------------------------------------------------------
MU_EARTH = 398600.4418          # km^3 / s^2
R_EARTH  = 6378.137             # km

# ---------------------------------------------------------------------------
# CelesTrak download (kept from original implementation)
# ---------------------------------------------------------------------------
CELESTRAK_ACTIVE_URL = (
    "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle"
)


def download_tle_catalog(output_path: str = "data/raw/active.tle") -> str:
    """Downloads the latest active TLE catalog from CelesTrak,
    bypassing local SSL inspection if needed."""
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    print("Downloading TLEs from CelesTrak...")

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(
        CELESTRAK_ACTIVE_URL,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, context=ctx) as response, \
         open(output_path, "wb") as f:
        f.write(response.read())

    print(f"Saved TLE catalog to {output_path}")
    return output_path


# ---------------------------------------------------------------------------
# Data class for parsed satellites
# ---------------------------------------------------------------------------
@dataclass
class SatRecord:
    """All metadata extracted from a single TLE entry."""
    name: str
    norad_id: int
    line1: str
    line2: str
    epoch_year: int
    epoch_day: float
    inclination_deg: float
    eccentricity: float
    mean_motion_revday: float
    semi_major_axis_km: float
    perigee_km: float
    apogee_km: float


# ---------------------------------------------------------------------------
# Orbital-element helpers
# ---------------------------------------------------------------------------
def _compute_orbital_params(mean_motion_revday: float, eccentricity: float):
    """Derive a, h_p, h_a from TLE mean motion (rev/day) and eccentricity.

    Returns (semi_major_axis_km, perigee_alt_km, apogee_alt_km).
    """
    n_rad_s = mean_motion_revday * 2.0 * math.pi / 86400.0
    a = (MU_EARTH / (n_rad_s ** 2)) ** (1.0 / 3.0)
    h_p = a * (1.0 - eccentricity) - R_EARTH
    h_a = a * (1.0 + eccentricity) - R_EARTH
    return a, h_p, h_a


def _decode_alpha5(raw: str) -> int:
    """Decode a 5-character NORAD ID that may use alpha-5 encoding.

    Space-Track encodes catalog numbers ≥ 100,000 by replacing the first
    digit with a letter: A→10, B→11, … Z→35.  For example ``A0000``
    maps to 100000 and ``Z9999`` maps to 359999.

    Plain numeric strings (≤ 99999) are returned as-is.
    """
    raw = raw.strip()
    if raw[0].isdigit():
        return int(raw)
    base = (ord(raw[0].upper()) - ord('A') + 10) * 10000
    return base + int(raw[1:])


def _parse_tle_pair(name: str, line1: str, line2: str) -> SatRecord:
    """Build a SatRecord from a name + TLE line-1 / line-2 pair."""
    norad_id       = _decode_alpha5(line1[2:7])
    epoch_year_raw = int(line1[18:20].strip())
    epoch_year     = 2000 + epoch_year_raw if epoch_year_raw < 57 else 1900 + epoch_year_raw
    epoch_day      = float(line1[20:32].strip())

    inclination    = float(line2[8:16].strip())
    ecc_str        = line2[26:33].strip()
    eccentricity   = float(f"0.{ecc_str}")
    mean_motion    = float(line2[52:63].strip())

    a, h_p, h_a = _compute_orbital_params(mean_motion, eccentricity)

    return SatRecord(
        name=name,
        norad_id=norad_id,
        line1=line1,
        line2=line2,
        epoch_year=epoch_year,
        epoch_day=epoch_day,
        inclination_deg=inclination,
        eccentricity=eccentricity,
        mean_motion_revday=mean_motion,
        semi_major_axis_km=a,
        perigee_km=h_p,
        apogee_km=h_a,
    )


# ---------------------------------------------------------------------------
# Format detection
# ---------------------------------------------------------------------------
def _detect_format(lines: List[str]) -> str:
    """Return '3le_spacetrack', '3le_celestrak', or '2le'."""
    for line in lines:
        if line.startswith("0 "):
            return "3le_spacetrack"
    # Check whether non-TLE name lines exist
    for line in lines:
        if not line.startswith("1 ") and not line.startswith("2 "):
            return "3le_celestrak"
    return "2le"


# ---------------------------------------------------------------------------
# Catalog parser (public API)
# ---------------------------------------------------------------------------
def parse_tle_lines(lines: List[str]) -> List[SatRecord]:
    """Parse a list of non-empty TLE lines into SatRecord objects."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    if not lines:
        return []

    fmt = _detect_format(lines)
    satellites: List[SatRecord] = []

    if fmt in ("3le_spacetrack", "3le_celestrak"):
        i = 0
        while i < len(lines):
            if i + 2 >= len(lines):
                break
            name_raw = lines[i]
            line1 = lines[i + 1]
            line2 = lines[i + 2]

            if not line1.startswith("1 ") or not line2.startswith("2 "):
                i += 1
                continue

            if name_raw.startswith("0 "):
                name = name_raw[2:].strip()
            else:
                name = name_raw.strip()

            satellites.append(_parse_tle_pair(name, line1, line2))
            i += 3
    else:
        i = 0
        while i + 1 < len(lines):
            line1 = lines[i]
            line2 = lines[i + 1]
            if line1.startswith("1 ") and line2.startswith("2 "):
                norad_id = _decode_alpha5(line1[2:7])
                name = f"NORAD-{norad_id}"
                satellites.append(_parse_tle_pair(name, line1, line2))
                i += 2
            else:
                i += 1

    return satellites


def parse_tle_string(tle_text: str) -> List[SatRecord]:
    """Parse a raw TLE string into a list of SatRecord objects."""
    lines = tle_text.splitlines()
    return parse_tle_lines(lines)


def parse_tle_catalog(filepath: str) -> List[SatRecord]:
    """Parse a TLE catalog file into a list of SatRecord objects."""
    with open(filepath, "r", encoding="utf-8") as f:
        lines = f.readlines()
    return parse_tle_lines(lines)


def load_input_satellite(filepath: str) -> SatRecord:
    """Load a single-satellite TLE file (3LE or 2LE) and return one SatRecord."""
    records = parse_tle_catalog(filepath)
    if not records:
        raise ValueError(f"No valid TLE entry found in {filepath}")
    return records[0]
    return records[0]


# ---------------------------------------------------------------------------
# Legacy wrapper (backwards compat with test_run.py)
# ---------------------------------------------------------------------------
def parse_tle_file(filepath: str):
    """Parses a TLE file into a list of (name, line1, line2) tuples.

    Retained for backwards compatibility with scripts/test_run.py.
    """
    records = parse_tle_catalog(filepath)
    return [(r.name, r.line1, r.line2) for r in records]