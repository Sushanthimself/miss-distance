"""
src/risk.py
Risk classification and result export (JSON + CSV).

Risk levels:
  HIGH   — miss distance < 10 km
  MEDIUM — miss distance 10–25 km
  LOW    — miss distance 25–50 km
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Dict, List

from src.ingest import SatRecord
from src.screening import ConjunctionEvent


# ---------------------------------------------------------------------------
# Risk classification
# ---------------------------------------------------------------------------
def classify_risk(
    events: List[ConjunctionEvent],
    config: Dict,
) -> List[Dict]:
    """Assign a risk level to each conjunction event and return enriched dicts.

    Parameters
    ----------
    events : list of ConjunctionEvent
    config : parsed settings.yaml dict (needs ``risk_levels`` section)

    Returns
    -------
    list of dicts, each containing all output fields + ``risk_level``.
    """
    levels = config.get("risk_levels", {})
    high_km   = levels.get("high_km", 10.0)
    medium_km = levels.get("medium_km", 25.0)
    # low_km is implicitly everything up to the screening threshold

    classified: List[Dict] = []
    for ev in events:
        d = ev.min_distance_km
        if d < high_km:
            risk = "HIGH"
        elif d < medium_km:
            risk = "MEDIUM"
        else:
            risk = "LOW"

        classified.append({
            "candidate_norad": ev.candidate.norad_id,
            "candidate_name":  ev.candidate.name,
            "tca_utc":         ev.tca_utc,
            "min_distance_km": ev.min_distance_km,
            "relative_velocity_kms": ev.relative_velocity_kms,
            "risk_level":      risk,
        })

    return classified


# ---------------------------------------------------------------------------
# JSON export
# ---------------------------------------------------------------------------
def export_json(
    classified: List[Dict],
    input_sat: SatRecord,
    path: str,
) -> str:
    """Write classified conjunction events to a JSON file.

    Each record includes input satellite info + candidate conjunction data.
    Returns the absolute path written.
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    output = []
    for rec in classified:
        output.append({
            "input_norad": input_sat.norad_id,
            "input_name":  input_sat.name,
            **rec,
        })

    with open(path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    return str(Path(path).resolve())


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------
_CSV_FIELDS = [
    "input_norad",
    "input_name",
    "candidate_norad",
    "candidate_name",
    "tca_utc",
    "min_distance_km",
    "relative_velocity_kms",
    "risk_level",
]


def export_csv(
    classified: List[Dict],
    input_sat: SatRecord,
    path: str,
) -> str:
    """Write classified conjunction events to a CSV file.

    Returns the absolute path written.
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for rec in classified:
            row = {
                "input_norad": input_sat.norad_id,
                "input_name":  input_sat.name,
                **rec,
            }
            writer.writerow(row)

    return str(Path(path).resolve())
