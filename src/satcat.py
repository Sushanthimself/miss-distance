"""
src/satcat.py
Optional CelesTrak SATCAT (satellite catalog) data, keyed by NORAD ID.

SATCAT adds what TLEs lack: radar cross-section (RCS, m², a size proxy),
the authoritative object type, operational status, owner, and launch and
decay dates. Fetch it with ``python scripts/fetch_data.py satcat``.

Everything here is optional: without the file :func:`get` returns None and
callers fall back to name- and type-based defaults.
"""

from __future__ import annotations

import csv
import logging
import os
import threading
from dataclasses import dataclass
from typing import Dict, Optional

log = logging.getLogger(__name__)

# SATCAT OBJECT_TYPE codes -> the names used elsewhere in this project
TYPE_NAMES = {"PAY": "PAYLOAD", "R/B": "ROCKET_BODY", "DEB": "DEBRIS", "UNK": "UNKNOWN"}

# OPS_STATUS_CODE meanings (https://celestrak.org/satcat/status.php)
OPS_STATUS = {
    "+": "Operational", "-": "Nonoperational", "P": "Partially operational",
    "B": "Backup/standby", "S": "Spare", "X": "Extended mission",
    "D": "Decayed", "?": "Unknown",
}


@dataclass(frozen=True)
class SatcatEntry:
    norad_id: int
    name: str
    object_type: str          # PAYLOAD / ROCKET_BODY / DEBRIS / UNKNOWN
    ops_status: str           # one-letter code, see OPS_STATUS
    owner: str
    launch_date: str          # YYYY-MM-DD or ""
    decay_date: str           # YYYY-MM-DD or "" if still in orbit
    rcs_m2: Optional[float]   # radar cross-section, None if not published

    @property
    def ops_status_label(self) -> str:
        return OPS_STATUS.get(self.ops_status, "")


_LOCK = threading.Lock()
_ENTRIES: Dict[int, SatcatEntry] = {}
_META: Dict[str, object] = {}


def _float(text: str) -> Optional[float]:
    try:
        val = float(text)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def parse_satcat(path: str) -> Dict[int, SatcatEntry]:
    """Read a CelesTrak ``satcat.csv`` into a dict keyed by NORAD ID."""
    out: Dict[int, SatcatEntry] = {}
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            try:
                nid = int(row["NORAD_CAT_ID"])
            except (KeyError, TypeError, ValueError):
                continue
            out[nid] = SatcatEntry(
                norad_id=nid,
                name=(row.get("OBJECT_NAME") or "").strip(),
                object_type=TYPE_NAMES.get((row.get("OBJECT_TYPE") or "").strip(), "UNKNOWN"),
                ops_status=(row.get("OPS_STATUS_CODE") or "").strip(),
                owner=(row.get("OWNER") or "").strip(),
                launch_date=(row.get("LAUNCH_DATE") or "").strip(),
                decay_date=(row.get("DECAY_DATE") or "").strip(),
                rcs_m2=_float(row.get("RCS")),
            )
    return out


def load(path: str) -> int:
    """Load *path* as the process-wide SATCAT. Missing file -> empty, no error."""
    entries: Dict[int, SatcatEntry] = {}
    if path and os.path.exists(path):
        try:
            entries = parse_satcat(path)
        except Exception as exc:                 # a bad file must not break the app
            log.warning("Could not read SATCAT %s: %s", path, exc)
    with _LOCK:
        _ENTRIES.clear()
        _ENTRIES.update(entries)
        _META.clear()
        if entries:
            _META.update(path=path, count=len(entries), modified=os.path.getmtime(path))
    if entries:
        log.info("Loaded SATCAT: %d entries", len(entries))
    return len(entries)


def get(norad_id: int) -> Optional[SatcatEntry]:
    return _ENTRIES.get(norad_id)


def loaded() -> bool:
    return bool(_ENTRIES)


def meta() -> Dict[str, object]:
    return dict(_META)


def entries() -> Dict[int, SatcatEntry]:
    return dict(_ENTRIES)


def set_entries(new: Dict[int, SatcatEntry]) -> None:
    """Replace the loaded SATCAT (for tests)."""
    with _LOCK:
        _ENTRIES.clear()
        _ENTRIES.update(new)
