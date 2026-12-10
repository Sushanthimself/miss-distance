"""
src/pipeline.py
The full analysis for one satellite, shared by the CLI and the web server.
"""

from __future__ import annotations

import time
from typing import Callable, Dict, List, Optional

from src.ingest import SatRecord
from src.risk import classify_risk, count_levels
from src.screening import apogee_perigee_filter, resolve_start_time, screen_conjunctions

ProgressFn = Callable[[str, float], None]

# Allowed ranges for user overrides (web settings drawer / CLI flags)
LIMITS = {
    "forecast_hours": (1.0, 72.0),
    "time_step_seconds": (10.0, 300.0),
    "miss_distance_threshold_km": (1.0, 200.0),
    "altitude_margin_km": (0.0, 500.0),
}


def effective_params(config: Dict, overrides: Optional[Dict] = None) -> Dict:
    """Merge config with validated overrides. Raises ValueError when out of range."""
    scr = config.get("screening", {})
    prop = config.get("propagation", {})
    params = {
        "forecast_hours": float(prop.get("forecast_hours", 24.0)),
        "time_step_seconds": float(prop.get("time_step_seconds", 60.0)),
        "miss_distance_threshold_km": float(scr.get("miss_distance_threshold_km", 50.0)),
        "altitude_margin_km": float(scr.get("altitude_margin_km", 50.0)),
        "start": str(prop.get("start", "auto")),
    }
    for key, value in (overrides or {}).items():
        if value in (None, ""):
            continue
        if key == "start":
            if value not in ("auto", "now", "catalog_epoch"):
                raise ValueError("start must be auto, now or catalog_epoch")
            params["start"] = value
        elif key in LIMITS:
            lo, hi = LIMITS[key]
            v = float(value)
            if not lo <= v <= hi:
                raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
            params[key] = v
    return params


def run_analysis(sat: SatRecord, catalog: List[SatRecord], config: Dict,
                 overrides: Optional[Dict] = None,
                 progress: Optional[ProgressFn] = None,
                 catalog_label: str = "") -> Dict:
    """Broad phase → narrow phase → classification. Returns a JSON-safe dict."""
    report = progress or (lambda stage, frac: None)
    p = effective_params(config, overrides)
    t0 = time.perf_counter()

    report("broad_phase", 0.0)
    candidates = apogee_perigee_filter(sat, catalog, p["altitude_margin_km"])
    eliminated = max(len(catalog) - len(candidates) - 1, 0)

    start, start_note = resolve_start_time(
        p["start"], catalog, config.get("propagation", {}).get("stale_catalog_days", 3.0))

    report("narrow_phase", 0.0)
    events, stats = screen_conjunctions(
        sat, candidates,
        forecast_hours=p["forecast_hours"],
        step_seconds=p["time_step_seconds"],
        threshold_km=p["miss_distance_threshold_km"],
        start=start, config=config, progress=report,
    )

    report("classification", 1.0)
    classified = classify_risk(events, config)
    counts = count_levels(classified)

    input_age_days = (start.timestamp() / 86400.0 + 2440587.5) - sat.epoch_jd
    notes = [n for n in [start_note] if n] + stats.notes
    stale_tle = sum(1 for e in classified if e["confidence"] == "LOW")
    if abs(input_age_days) > 7:
        notes.append(f"The input satellite's TLE is {abs(input_age_days):.0f} days from the "
                     f"forecast start; its predictions are low-confidence.")

    return {
        "input_norad": sat.norad_id,
        "input_name": sat.name,
        "catalog_file": catalog_label,
        "catalog_size": len(catalog),
        "broad_phase_candidates": len(candidates),
        "eliminated_pct": round(eliminated / max(len(catalog), 1) * 100, 1),
        "skipped_objects": stats.skipped_objects,
        "stale_tle_events": stale_tle,
        "window_start_utc": stats.start_utc,
        "forecast_hours": p["forecast_hours"],
        "time_step_seconds": p["time_step_seconds"],
        "threshold_km": p["miss_distance_threshold_km"],
        "altitude_margin_km": p["altitude_margin_km"],
        "total_events": len(classified),
        **counts,
        "notes": notes,
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "events": classified,
    }
