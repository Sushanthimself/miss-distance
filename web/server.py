"""
web/server.py
Flask backend serving satellite data and collision risk analysis.

Run:
    python web/server.py
    -> http://localhost:5000
"""

from __future__ import annotations

import json
import os
import sys
import time

# Ensure the project root is on sys.path
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from flask import Flask, jsonify, render_template, request

from src.ingest import SatRecord, parse_tle_catalog
from src.propagate import create_satellite_object, propagate_satellite, build_time_array
from src.screening import apogee_perigee_filter, vector_conjunction_screen
from src.risk import classify_risk
from src.utils import get_timescale, load_settings

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
_WEB_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(_WEB_DIR, "templates"),
    static_folder=os.path.join(_WEB_DIR, "static"),
)

# ---------------------------------------------------------------------------
# Global state (loaded once at startup)
# ---------------------------------------------------------------------------
CATALOG: list[SatRecord] = []
CATALOG_INDEX: dict[int, SatRecord] = {}   # norad_id -> SatRecord
CUSTOM_SATS: dict[int, SatRecord] = {}     # norad_id -> SatRecord for user-input TLEs
CONFIG: dict = {}


def _load_catalog():
    global CATALOG, CATALOG_INDEX, CONFIG
    cfg_path = os.path.join(_ROOT, "config", "settings.yaml")
    CONFIG = load_settings(cfg_path)

    tle_path = os.path.join(_ROOT, "data", "raw", "3le.txt")
    if not os.path.exists(tle_path):
        print(f"WARNING: catalog not found at {tle_path}")
        return

    print(f"Loading catalog from {tle_path} ...")
    t0 = time.perf_counter()
    CATALOG = parse_tle_catalog(tle_path)
    CATALOG_INDEX = {s.norad_id: s for s in CATALOG}
    elapsed = time.perf_counter() - t0
    print(f"Loaded {len(CATALOG)} satellites in {elapsed:.2f}s")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.before_request
def _ensure_catalog_loaded():
    if not CATALOG:
        _load_catalog()


@app.after_request
def _add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/custom_tle", methods=["POST"])
def api_custom_tle():
    """Parse a custom TLE string or uploaded file and store it for analysis."""
    tle_text = ""
    if request.files and "file" in request.files:
        file = request.files["file"]
        tle_text = file.read().decode("utf-8", errors="ignore")
    elif request.is_json and request.json:
        tle_text = request.json.get("tle_text", "")
    else:
        tle_text = request.form.get("tle_text", "")

    if not tle_text.strip():
        return jsonify({"error": "No TLE content provided"}), 400

    try:
        from src.ingest import parse_tle_string
        records = parse_tle_string(tle_text)
        if not records:
            return jsonify({"error": "Could not parse valid TLE lines"}), 400

        sat = records[0]
        CUSTOM_SATS[sat.norad_id] = sat

        return jsonify({
            "success": True,
            "norad_id": sat.norad_id,
            "name": sat.name,
            "perigee_km": round(sat.perigee_km, 2),
            "apogee_km": round(sat.apogee_km, 2),
            "inclination_deg": round(sat.inclination_deg, 4),
            "eccentricity": round(sat.eccentricity, 7),
            "mean_motion_revday": round(sat.mean_motion_revday, 8),
            "semi_major_axis_km": round(sat.semi_major_axis_km, 2),
            "epoch_year": sat.epoch_year,
            "epoch_day": round(sat.epoch_day, 8),
        })
    except Exception as e:
        return jsonify({"error": f"Failed to parse TLE: {str(e)}"}), 400


@app.route("/api/catalog")
def api_catalog():
    """Return lightweight satellite list for the search sidebar with smart search."""
    import re
    query_raw = request.args.get("q", "").strip()
    query_str = query_raw.upper()
    limit = int(request.args.get("limit", 200))

    if not query_str:
        matched = list(CATALOG)
    else:
        # Split search into alphanumeric terms (e.g. "STARLINK 32648" -> ["STARLINK", "32648"])
        terms = [t for t in re.split(r'[^A-Z0-9]+', query_str) if t]
        matched = []
        all_sats = list(CUSTOM_SATS.values()) + CATALOG
        for s in all_sats:
            s_name_upper = s.name.upper()
            s_id_str = str(s.norad_id)
            if query_str in s_name_upper or query_str in s_id_str:
                matched.append(s)
            elif terms and all(t in s_name_upper or t in s_id_str for t in terms):
                matched.append(s)

        def _match_score(s: SatRecord) -> tuple[int, int, str]:
            s_name = s.name.upper()
            s_id = str(s.norad_id)
            clean_q = query_str.strip()

            # 0: Exact NORAD ID match
            if s_id == clean_q:
                return (0, 0, s_name)
            # 1: Exact Satellite Name match
            if s_name == clean_q:
                return (1, 0, s_name)
            # 2: Name starts with query (e.g., "ISS ")
            if s_name.startswith(clean_q + " ") or s_name.startswith(clean_q + "-") or s_name.startswith(clean_q + "("):
                return (2, 0, s_name)
            # 3: Name starts with query string
            if s_name.startswith(clean_q):
                return (3, 0, s_name)
            # 4: NORAD ID starts with query string
            if s_id.startswith(clean_q):
                return (4, 0, s_name)
            # 5: All search terms match exact words or prefixes
            if terms and all(t in s_name or t in s_id for t in terms):
                term_penalty = sum(0 if (t in s_id or re.search(r'\b' + re.escape(t), s_name)) else 1 for t in terms)
                return (5, term_penalty, s_name)
            # 6: General word boundary match
            if re.search(r'\b' + re.escape(clean_q) + r'\b', s_name):
                return (6, 0, s_name)
            return (7, len(s_name), s_name)

        matched.sort(key=_match_score)

    total_matches = len(matched)
    slice_sats = matched[:limit]

    results = []
    for s in slice_sats:
        results.append({
            "norad_id": s.norad_id,
            "name": s.name,
            "perigee_km": round(s.perigee_km, 2),
            "apogee_km": round(s.apogee_km, 2),
            "inclination_deg": round(s.inclination_deg, 4),
        })

    return jsonify({
        "count": len(results),
        "total_matches": total_matches,
        "total_catalog": len(CATALOG),
        "satellites": results,
    })


@app.route("/api/satellite/<int:norad_id>")
def api_satellite(norad_id):
    """Return full metadata for a single satellite (catalog or custom)."""
    sat = CUSTOM_SATS.get(norad_id) or CATALOG_INDEX.get(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404

    return jsonify({
        "norad_id": sat.norad_id,
        "name": sat.name,
        "perigee_km": round(sat.perigee_km, 2),
        "apogee_km": round(sat.apogee_km, 2),
        "inclination_deg": round(sat.inclination_deg, 4),
        "eccentricity": round(sat.eccentricity, 7),
        "mean_motion_revday": round(sat.mean_motion_revday, 8),
        "semi_major_axis_km": round(sat.semi_major_axis_km, 2),
        "epoch_year": sat.epoch_year,
        "epoch_day": round(sat.epoch_day, 8),
    })


@app.route("/api/analyze/<int:norad_id>", methods=["POST"])
def api_analyze(norad_id):
    """Run the full collision risk pipeline for a satellite (catalog or custom)."""
    sat = CUSTOM_SATS.get(norad_id) or CATALOG_INDEX.get(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404

    scr = CONFIG.get("screening", {})
    prop = CONFIG.get("propagation", {})
    margin_km = scr.get("altitude_margin_km", 50.0)
    threshold_km = scr.get("miss_distance_threshold_km", 50.0)
    hours = prop.get("forecast_hours", 24.0)
    step_sec = prop.get("time_step_seconds", 60.0)

    t_start = time.perf_counter()

    # Stage 1: Broad-phase
    candidates = apogee_perigee_filter(sat, CATALOG, margin_km)
    broad_count = len(candidates)
    eliminated = len(CATALOG) - broad_count - 1  # -1 for self-exclusion

    # Stage 2: Narrow-phase
    ts = get_timescale()
    events = vector_conjunction_screen(
        sat, candidates, ts,
        forecast_hours=hours,
        step_seconds=step_sec,
        threshold_km=threshold_km,
    )

    # Stage 3: Risk classification
    classified = classify_risk(events, CONFIG)

    elapsed = time.perf_counter() - t_start

    high = sum(1 for r in classified if r["risk_level"] == "HIGH")
    medium = sum(1 for r in classified if r["risk_level"] == "MEDIUM")
    low = sum(1 for r in classified if r["risk_level"] == "LOW")

    return jsonify({
        "input_norad": sat.norad_id,
        "input_name": sat.name,
        "catalog_size": len(CATALOG),
        "broad_phase_candidates": broad_count,
        "eliminated_pct": round(eliminated / max(len(CATALOG), 1) * 100, 1),
        "total_events": len(classified),
        "high": high,
        "medium": medium,
        "low": low,
        "elapsed_seconds": round(elapsed, 2),
        "forecast_hours": hours,
        "threshold_km": threshold_km,
        "events": classified,
    })


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    _load_catalog()
    app.run(host="0.0.0.0", port=5000, debug=False)
