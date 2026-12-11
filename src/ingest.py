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

import logging
import math
import ssl
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List

log = logging.getLogger(__name__)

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


def download_file(url: str, output_path: str, validate=None, timeout: float = 120.0) -> bytes:
    """Download *url* and replace *output_path* atomically.

    ``validate(data: bytes)`` may raise to refuse the download, so a good
    file is never replaced by an error page.
    """
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    log.info("Downloading %s", url)

    # Certificate verification stays on. If a corporate proxy intercepts TLS,
    # point SSL_CERT_FILE at its CA bundle instead of disabling checks.
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()

    req = urllib.request.Request(url, headers={"User-Agent": "ssa-collision-analyzer/1.0"})
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as response:
        data = response.read()
    if validate:
        validate(data)

    tmp = Path(output_path).with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(output_path)
    log.info("Saved %s", output_path)
    return data


def download_tle_catalog(output_path: str = "data/raw/active.tle", url: str = "",
                         history_dir: str | None = None) -> str:
    """Download a TLE catalog (CelesTrak active by default) and replace
    *output_path* atomically, only if the download parses.

    Each download is also kept as ``<history_dir>/3le-YYYYMMDD.txt`` (default:
    ``history/`` next to the catalog), so catalogs a few days apart build up
    for ``scripts/calibrate_tle_errors.py``.
    """
    def _check(data: bytes):
        # Refuse to replace a good catalog with something that is not TLE text.
        if not parse_tle_string(data.decode("utf-8", errors="ignore")):
            raise ValueError("Downloaded data contains no valid TLE entries")

    data = download_file(url or CELESTRAK_ACTIVE_URL, output_path, _check, timeout=60)
    hist = Path(history_dir) if history_dir else Path(output_path).parent / "history"
    hist.mkdir(parents=True, exist_ok=True)
    (hist / f"3le-{datetime.now(timezone.utc):%Y%m%d}.txt").write_bytes(data)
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

    @property
    def epoch_jd(self) -> float:
        """Full UTC Julian date of the TLE epoch."""
        return _epoch_jd(self.epoch_year, self.epoch_day)

    @property
    def object_type(self) -> str:
        """PAYLOAD, ROCKET_BODY, DEBRIS or UNKNOWN, inferred from the name."""
        return classify_object_type(self.name)


def classify_object_type(name: str) -> str:
    n = f" {name.upper().strip()} "
    if " DEB" in n or "DEBRIS" in n:
        return "DEBRIS"
    if " R/B" in n or "ROCKET BODY" in n:
        return "ROCKET_BODY"
    if n.strip().startswith("NORAD-") or n.strip().startswith("OBJECT "):
        return "UNKNOWN"
    return "PAYLOAD"


def _epoch_jd(epoch_year: int, epoch_day: float) -> float:
    return _jd_jan1(epoch_year) + epoch_day - 1.0


def _jd_jan1(year: int) -> float:
    """Julian date of 1 January 00:00 UTC of *year* (Gregorian)."""
    a = (14 - 1) // 12
    y = year + 4800 - a
    m = 1 + 12 * a - 3
    jdn = 1 + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045
    return jdn - 0.5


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
    """Parse a list of non-empty TLE lines into SatRecord objects.

    The parser accepts clean 2LE/3LE files and pasted text that may contain
    surrounding labels, markdown fences, or notes. It scans for valid line-1
    and line-2 pairs and uses the nearest preceding non-TLE line as the name.
    """
    lines = [ln.strip().strip("\ufeff") for ln in lines if ln.strip()]
    if not lines:
        return []

    satellites: List[SatRecord] = []

    i = 0
    while i + 1 < len(lines):
        line1 = lines[i]
        line2 = lines[i + 1]

        if line1.startswith("1 ") and line2.startswith("2 "):
            name = ""
            if i > 0:
                previous = lines[i - 1]
                if not previous.startswith(("1 ", "2 ", "```")):
                    name = previous[2:].strip() if previous.startswith("0 ") else previous

            if not name:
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


# ---------------------------------------------------------------------------
# Legacy wrapper (backwards compat with test_run.py)
# ---------------------------------------------------------------------------
def parse_tle_file(filepath: str):
    """Parses a TLE file into a list of (name, line1, line2) tuples.

    Retained for backwards compatibility with scripts/test_run.py.
    """
    records = parse_tle_catalog(filepath)
    return [(r.name, r.line1, r.line2) for r in records]
