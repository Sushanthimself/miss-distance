"""
src/risk.py
Five-level composite risk classification and result export (JSON + CSV).

Levels, from most to least severe:
  CRITICAL   — estimated Pc ≥ 1e-4  or  miss < 1 km
  HIGH       — estimated Pc ≥ 1e-5  or  miss < 5 km
  MEDIUM     — estimated Pc ≥ 1e-7  or  miss < 15 km
  LOW        — miss < 30 km
  NEGLIGIBLE — anything else inside the screening threshold

Modifiers (thresholds in config/settings.yaml → risk_levels.modifiers):
  +1 level   radial separation < 0.5 km and TCA within 12 h
             (a small radial gap is the hardest to dodge and least uncertain)
  −1 level   worst TLE age at TCA > 7 days (never below LOW) — low confidence

Each event also gets a 0–100 ``score``, a ``confidence`` grade and a list of
``reasons`` explaining the level.
"""

from __future__ import annotations

import csv
import json
import math
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

from src.ingest import SatRecord
from src.screening import ConjunctionEvent

LEVELS = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "NEGLIGIBLE"]   # most severe first

_DEFAULTS = {
    "critical": {"pc": 1e-4, "miss_km": 1.0},
    "high": {"pc": 1e-5, "miss_km": 5.0},
    "medium": {"pc": 1e-7, "miss_km": 15.0},
    "low": {"miss_km": 30.0},
    "modifiers": {
        "promote_radial_km": 0.5,
        "promote_within_hours": 12.0,
        "stale_tle_days": 7.0,
        "confidence_high_days": 2.0,
    },
}


def _level_cfg(config: Dict) -> Dict:
    user = (config or {}).get("risk_levels", {}) or {}
    merged = {}
    for key, default in _DEFAULTS.items():
        val = user.get(key)
        merged[key] = {**default, **val} if isinstance(val, dict) else dict(default)
    return merged


def _fmt_pc(pc: float) -> str:
    return f"{pc:.1e}" if pc > 0 else "0"


def assess(miss_km: float, pc: float, radial_km: float, hours_to_tca: float,
           tle_age_days: float, config: Optional[Dict] = None,
           pc_max: float = 0.0, dilution: bool = False) -> Dict:
    """Classify a single encounter. Pure function, easy to test.

    *pc_max* and *dilution* (from the maximum-Pc analysis) do not change the
    level; they add a warning when a low Pc only reflects a large uncertainty.
    """
    cfg = _level_cfg(config or {})
    mod = cfg["modifiers"]
    reasons: List[str] = []

    if pc >= cfg["critical"]["pc"] or miss_km < cfg["critical"]["miss_km"]:
        idx = 0
    elif pc >= cfg["high"]["pc"] or miss_km < cfg["high"]["miss_km"]:
        idx = 1
    elif pc >= cfg["medium"]["pc"] or miss_km < cfg["medium"]["miss_km"]:
        idx = 2
    elif miss_km < cfg["low"]["miss_km"]:
        idx = 3
    else:
        idx = 4

    # Explain the base level by the rule(s) that triggered it
    if idx < 4:
        name = LEVELS[idx].lower()
        hits = []
        if "pc" in cfg[name] and pc >= cfg[name]["pc"]:
            hits.append(f"estimated Pc {_fmt_pc(pc)} ≥ {_fmt_pc(cfg[name]['pc'])}")
        if miss_km < cfg[name]["miss_km"]:
            hits.append(f"miss distance {miss_km:.3f} km < {cfg[name]['miss_km']:g} km")
        reasons.append(f"{LEVELS[idx]}: " + " and ".join(hits))
    else:
        reasons.append(f"NEGLIGIBLE: miss distance {miss_km:.2f} km ≥ {cfg['low']['miss_km']:g} km")

    if abs(radial_km) < mod["promote_radial_km"] and 0 <= hours_to_tca < mod["promote_within_hours"] and idx > 0:
        idx -= 1
        reasons.append(
            f"Raised to {LEVELS[idx]}: radial gap {abs(radial_km):.3f} km < "
            f"{mod['promote_radial_km']:g} km with TCA in {hours_to_tca:.1f} h"
        )

    if tle_age_days > mod["stale_tle_days"]:
        confidence = "LOW"
        if idx < 3:
            idx += 1
            reasons.append(
                f"Lowered to {LEVELS[idx]}: TLE data is {tle_age_days:.1f} days old at TCA, "
                f"so the prediction is unreliable"
            )
    elif tle_age_days > mod["confidence_high_days"]:
        confidence = "MEDIUM"
    else:
        confidence = "HIGH"

    if dilution and pc_max > pc and pc_max >= cfg["medium"]["pc"]:
        reasons.append(
            f"Dilution region: Pc {_fmt_pc(pc)} is low because the positions are uncertain, "
            f"not because the paths are far apart; with better tracking it could reach {_fmt_pc(pc_max)}"
        )

    s_dist = 100.0 * math.exp(-miss_km / 10.0)
    s_pc = 0.0 if pc <= 0 else max(0.0, min(100.0, (math.log10(pc) + 10.0) / 7.0 * 100.0))
    score = round(max(s_dist, s_pc), 1)

    return {"risk_level": LEVELS[idx], "score": score,
            "confidence": confidence, "reasons": reasons}


# ---------------------------------------------------------------------------
# Batch classification
# ---------------------------------------------------------------------------
def classify_risk(events: List[ConjunctionEvent], config: Dict) -> List[Dict]:
    """Assign a risk level to each event and return enriched dicts,
    ordered from most to least severe."""
    classified: List[Dict] = []
    for ev in events:
        a = assess(ev.min_distance_km, ev.pc, ev.radial_km, ev.hours_from_start,
                   ev.tle_age_days, config, pc_max=ev.pc_max, dilution=ev.dilution)
        classified.append({
            "candidate_norad": ev.candidate.norad_id,
            "candidate_name": ev.candidate.name,
            "object_type": ev.object_type,
            "tca_utc": ev.tca_utc,
            "hours_from_start": ev.hours_from_start,
            "min_distance_km": ev.min_distance_km,
            "relative_velocity_kms": ev.relative_velocity_kms,
            "radial_km": ev.radial_km,
            "intrack_km": ev.intrack_km,
            "crosstrack_km": ev.crosstrack_km,
            "pc": ev.pc,
            "pc_max": ev.pc_max,
            "dilution": ev.dilution,
            "hbr_m": ev.hbr_m,
            "hbr_source": ev.hbr_source,
            "sigma_rtn_km": list(ev.sigma_rtn_km),
            "encounter": ev.encounter,
            "tle_age_days": ev.tle_age_days,
            **a,
        })
    classified.sort(key=lambda r: (LEVELS.index(r["risk_level"]), -r["score"], r["min_distance_km"]))
    return classified


def count_levels(classified: List[Dict]) -> Dict[str, int]:
    c = Counter(r["risk_level"] for r in classified)
    return {lvl.lower(): c.get(lvl, 0) for lvl in LEVELS}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
_CSV_FIELDS = [
    "input_norad", "input_name", "candidate_norad", "candidate_name", "object_type",
    "tca_utc", "hours_from_start", "min_distance_km", "relative_velocity_kms",
    "radial_km", "intrack_km", "crosstrack_km", "pc", "pc_max", "dilution", "hbr_m",
    "tle_age_days", "risk_level", "score", "confidence", "reasons",
]


def _rows(classified: List[Dict], input_sat: SatRecord) -> List[Dict]:
    return [{"input_norad": input_sat.norad_id, "input_name": input_sat.name, **rec}
            for rec in classified]


def export_json(classified: List[Dict], input_sat: SatRecord, path: str) -> str:
    """Write classified events to JSON; returns the absolute path."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_rows(classified, input_sat), f, indent=2, ensure_ascii=False)
    return str(Path(path).resolve())


def export_csv(classified: List[Dict], input_sat: SatRecord, path: str) -> str:
    """Write classified events to CSV; returns the absolute path."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        for row in _rows(classified, input_sat):
            writer.writerow({k: (" | ".join(v) if k == "reasons" else v)
                             for k, v in row.items() if k in _CSV_FIELDS})
    return str(Path(path).resolve())
