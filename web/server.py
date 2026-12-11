"""
web/server.py
Flask backend serving satellite data and collision risk analysis.

Run:
    python web/server.py           -> http://localhost:5000
    gunicorn -w 1 --threads 8 -b 0.0.0.0:5000 web.server:app

Analyses run as background jobs:
    POST /api/analyze/<norad>    -> {"job_id": ...}   (?sync=1 waits and returns the result)
    GET  /api/jobs/<job_id>      -> status, stage, progress, result
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import statistics
import sys
import threading
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np
from flask import Flask, Response, jsonify, render_template, request
from sgp4.api import SatrecArray

from src import atmosphere, environment, objects, satcat, sun
from src.constellations import BY_KEY as CONSTELLATION_BY_KEY
from src.constellations import CONSTELLATIONS, constellation_of, group_members
from src.constellations import summarize as summarize_constellation
from src.ingest import SatRecord, download_tle_catalog, parse_tle_catalog, parse_tle_string
from src.breakup import CATASTROPHIC_J_PER_G, DRAG_CD, Parent, fragment_fates, gabbard_points, simulate_collision
from src.maneuver import Target, plan_avoidance
from src.pipeline import effective_params, run_analysis
from src.reentry import estimate_decay, final_ground_track, orbit_lifetimes_days, watch_candidates
from src.propagate import (
    ecef_to_geodetic,
    jd_to_datetime,
    satrec_from_lines,
    teme_to_ecef,
    unix_to_jd,
)
from src.screening import approach_near, encounter_track, orbit_track, resolve_start_time
from src.utils import load_settings

log = logging.getLogger("ssa.server")

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
_WEB_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(_WEB_DIR, "templates"),
    static_folder=os.path.join(_WEB_DIR, "static"),
)
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024          # TLE uploads are tiny

# Comma-separated list of allowed cross-origin callers; empty = same origin only.
_ALLOWED_ORIGINS = {o.strip() for o in os.environ.get("SSA_ALLOWED_ORIGINS", "").split(",") if o.strip()}

# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------
CATALOG: list[SatRecord] = []
CATALOG_INDEX: dict[int, SatRecord] = {}   # norad_id -> SatRecord
CUSTOM_SATS: dict[int, SatRecord] = {}     # norad_id -> SatRecord for user-input TLEs
CATALOG_SORTED: list[SatRecord] = []      # catalog in natural name order (STARLINK-2 before STARLINK-10)
CONSTELLATION_MEMBERS: dict[str, list[SatRecord]] = {}   # key -> members, natural name order
CONFIG: dict = {}
CATALOG_META: dict = {}
_STATE_LOCK = threading.RLock()

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analysis")
JOBS: dict[str, dict] = {}
_RESULT_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_S = 600
_MAX_JOBS = 200


def _catalog_path() -> str:
    rel = CONFIG.get("catalog", {}).get("path", "data/raw/3le.txt")
    return rel if os.path.isabs(rel) else os.path.join(_ROOT, rel)


def _reference_path(key: str, default: str) -> str:
    rel = (CONFIG.get("reference_data") or {}).get(key, default)
    return rel if os.path.isabs(rel) else os.path.join(_ROOT, rel)


def _natural_key(name: str) -> list:
    """Sort key that orders embedded numbers numerically."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.upper())]


def _constellation_fields(sat: SatRecord) -> dict:
    key = constellation_of(sat.name, sat.object_type)
    return {"constellation": key, "constellation_label": CONSTELLATION_BY_KEY[key].label if key else None}


def _satellite_payload(sat: SatRecord) -> dict:
    """Return JSON-safe satellite metadata for the UI."""
    epoch = jd_to_datetime(sat.epoch_jd)
    return {
        "norad_id": sat.norad_id,
        "name": sat.name,
        "object_type": sat.object_type,
        **_constellation_fields(sat),
        "perigee_km": round(sat.perigee_km, 2),
        "apogee_km": round(sat.apogee_km, 2),
        "inclination_deg": round(sat.inclination_deg, 4),
        "eccentricity": round(sat.eccentricity, 7),
        "mean_motion_revday": round(sat.mean_motion_revday, 8),
        "semi_major_axis_km": round(sat.semi_major_axis_km, 2),
        "period_minutes": round(1440.0 / sat.mean_motion_revday, 2) if sat.mean_motion_revday else None,
        "epoch_year": sat.epoch_year,
        "epoch_day": round(sat.epoch_day, 8),
        "epoch_utc": epoch.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tle_age_days": round((datetime.now(timezone.utc) - epoch).total_seconds() / 86400.0, 1),
        "is_custom": sat.norad_id in CUSTOM_SATS,
        **_extra_elements(sat),
        "physical": _physical_payload(sat),
    }


def _physical_payload(sat: SatRecord) -> dict:
    """Size and mass estimates, plus SATCAT status when available."""
    out = objects.properties(sat).as_dict()
    entry = satcat.get(sat.norad_id)
    if entry:
        out.update(ops_status=entry.ops_status_label or None, owner=entry.owner or None,
                   launch_date=entry.launch_date or None, decay_date=entry.decay_date or None)
    return out


def _intl_designator(line1: str) -> str:
    raw = line1[9:17].strip()
    if len(raw) < 5 or not raw[:2].isdigit():
        return ""
    yy = int(raw[:2])
    year = 2000 + yy if yy < 57 else 1900 + yy
    return f"{year}-{raw[2:]}"


def _extra_elements(sat: SatRecord) -> dict:
    def num(text: str):
        try:
            return float(text)
        except ValueError:
            return None
    try:
        bstar = satrec_from_lines(sat.line1, sat.line2).bstar
    except Exception:
        bstar = None
    rev = sat.line2[63:68].strip()
    return {
        "intl_designator": _intl_designator(sat.line1),
        "raan_deg": num(sat.line2[17:25]),
        "arg_perigee_deg": num(sat.line2[34:42]),
        "mean_anomaly_deg": num(sat.line2[43:51]),
        "bstar": bstar,
        "rev_number": int(rev) if rev.isdigit() else None,
        "source_file": CATALOG_META.get("path", "") if sat.norad_id not in CUSTOM_SATS else "imported TLE",
    }


def _find_sat(norad_id: int):
    return CUSTOM_SATS.get(norad_id) or CATALOG_INDEX.get(norad_id)


def _load_catalog():
    global CATALOG, CATALOG_INDEX, CONFIG, CATALOG_META, CATALOG_SORTED, CONSTELLATION_MEMBERS
    CONFIG = load_settings(os.path.join(_ROOT, "config", "settings.yaml"))
    path = _catalog_path()
    if not os.path.exists(path):
        log.warning("Catalog not found at %s", path)
        return

    t0 = time.perf_counter()
    satcat.load(_reference_path("satcat", "data/raw/satcat.csv"))
    atmosphere.configure(_reference_path("atmosphere_table", "data/atmosphere/msis_profiles.npz"),
                         _reference_path("space_weather", "data/raw/SW-All.csv"))
    catalog = parse_tle_catalog(path)
    with open(path, "rb") as f:
        digest = hashlib.sha1(f.read()).hexdigest()[:12]
    epochs = sorted(s.epoch_jd for s in catalog)
    by_name = sorted(catalog, key=lambda s: _natural_key(s.name))
    members = group_members(by_name)
    with _STATE_LOCK:
        CATALOG = catalog
        CATALOG_INDEX = {s.norad_id: s for s in catalog}
        CATALOG_SORTED = by_name
        CONSTELLATION_MEMBERS = members
        _RESULT_CACHE.clear()
        CATALOG_META = {
            "path": os.path.relpath(path, _ROOT),
            "checksum": digest,
            "loaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "file_modified": datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "median_epoch_jd": statistics.median(epochs) if epochs else None,
            "newest_epoch_jd": epochs[-1] if epochs else None,
            "oldest_epoch_jd": epochs[0] if epochs else None,
        }
    log.info("Loaded %d objects from %s in %.2fs", len(catalog), path, time.perf_counter() - t0)


def _refresh_loop():
    cfg = CONFIG.get("catalog", {})
    hours = max(float(cfg.get("refresh_hours", 2.0)), 2.0)    # CelesTrak etiquette
    while True:
        try:
            download_tle_catalog(_catalog_path(), cfg.get("refresh_url", ""))
            _load_catalog()
        except Exception as exc:                 # keep the old catalog on failure
            log.warning("Catalog refresh failed, keeping existing data: %s", exc)
        time.sleep(hours * 3600)


_refresh_started = False


def _ensure_loaded():
    global _refresh_started
    with _STATE_LOCK:
        if not CATALOG:
            _load_catalog()
        if CONFIG.get("catalog", {}).get("auto_refresh") and not _refresh_started:
            _refresh_started = True
            threading.Thread(target=_refresh_loop, daemon=True, name="catalog-refresh").start()


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
def _cache_key(sat: SatRecord, params: dict) -> str:
    raw = json.dumps([sat.line1, sat.line2, CATALOG_META.get("checksum"), params,
                      CONFIG.get("risk_levels"), CONFIG.get("covariance"), satcat.meta()],
                     sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()


def _run_job(job_id: str, sat: SatRecord, overrides: dict, key: str):
    job = JOBS[job_id]

    def progress(stage: str, frac: float):
        job["stage"] = stage
        weights = {"broad_phase": (0, 5), "narrow_phase": (5, 95), "classification": (95, 100)}
        lo, hi = weights.get(stage, (0, 100))
        job["progress"] = round(lo + (hi - lo) * frac, 1)

    job["status"] = "running"
    try:
        result = run_analysis(sat, CATALOG, CONFIG, overrides, progress,
                              catalog_label=CATALOG_META.get("path", ""))
        _RESULT_CACHE[key] = (time.time(), result)
        job.update(status="done", stage="done", progress=100.0, result=result)
    except Exception as exc:
        log.exception("Analysis failed for %s", sat.norad_id)
        job.update(status="error", error=str(exc))
    job["finished_at"] = time.time()


def _start_job(sat: SatRecord, overrides: dict) -> dict:
    params = effective_params(CONFIG, overrides)        # raises ValueError
    key = _cache_key(sat, params)
    job_id = uuid.uuid4().hex[:12]
    job = {"job_id": job_id, "norad_id": sat.norad_id, "name": sat.name,
           "status": "queued", "stage": "queued", "progress": 0.0,
           "created_at": time.time(), "cached": False}

    hit = _RESULT_CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL_S:
        job.update(status="done", stage="done", progress=100.0, result=hit[1], cached=True)
        JOBS[job_id] = job
        return job

    # Drop the oldest finished jobs
    if len(JOBS) >= _MAX_JOBS:
        for old in sorted(JOBS, key=lambda j: JOBS[j]["created_at"])[: len(JOBS) - _MAX_JOBS + 1]:
            if JOBS[old]["status"] in ("done", "error"):
                JOBS.pop(old, None)
    JOBS[job_id] = job
    job["future"] = _EXECUTOR.submit(_run_job, job_id, sat, overrides, key)
    return job


def _job_payload(job: dict) -> dict:
    return {k: v for k, v in job.items() if k != "future"}


def _analysis_response(sat: SatRecord, overrides: dict, extra: dict | None = None):
    try:
        job = _start_job(sat, overrides)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if request.args.get("sync") == "1" and "future" in job:
        job["future"].result()
    payload = _job_payload(job)
    if extra:
        payload.update(extra)
    status = 200 if payload["status"] in ("done", "error") else 202
    return jsonify(payload), status


def _read_overrides() -> dict:
    body = request.get_json(silent=True) if request.is_json else None
    if isinstance(body, dict):
        return body.get("settings") or {}
    return {}


def _read_tle_text() -> str:
    if request.files and "file" in request.files:
        return request.files["file"].read().decode("utf-8", errors="ignore")
    if request.is_json:
        body = request.get_json(silent=True) or {}
        return body.get("tle_text", "") if isinstance(body, dict) else ""
    return request.form.get("tle_text", "")


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------
@app.before_request
def _ensure_catalog_loaded():
    _ensure_loaded()


@app.after_request
def _add_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    origin = request.headers.get("Origin")
    if origin and origin in _ALLOWED_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


@app.errorhandler(413)
def _too_large(_e):
    return jsonify({"error": "Upload too large (max 256 KB)"}), 413


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/config")
def api_config():
    """Defaults and limits for the settings drawer, plus risk thresholds for the legend."""
    from src.pipeline import LIMITS
    return jsonify({
        "defaults": effective_params(CONFIG),
        "limits": LIMITS,
        "risk_levels": CONFIG.get("risk_levels", {}),
        "covariance": CONFIG.get("covariance", {}),
    })


@app.route("/api/catalog/status")
def api_catalog_status():
    meta = dict(CATALOG_META)
    now = datetime.now(timezone.utc)
    for key in ("median_epoch_jd", "newest_epoch_jd", "oldest_epoch_jd"):
        jd = meta.pop(key, None)
        if jd is not None:
            name = key.replace("_jd", "")
            meta[name + "_utc"] = jd_to_datetime(jd).strftime("%Y-%m-%dT%H:%M:%SZ")
            if name == "median_epoch":
                meta["median_age_days"] = round((now - jd_to_datetime(jd)).total_seconds() / 86400.0, 1)
    start, note = resolve_start_time(effective_params(CONFIG)["start"], CATALOG,
                                     CONFIG.get("propagation", {}).get("stale_catalog_days", 3.0))
    counts: dict[str, int] = {}
    for s in CATALOG:
        counts[s.object_type] = counts.get(s.object_type, 0) + 1
    meta.update({
        "object_count": len(CATALOG),
        "custom_count": len(CUSTOM_SATS),
        "object_types": counts,
        "forecast_start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "forecast_start_unix": start.timestamp(),
        "forecast_hours": effective_params(CONFIG)["forecast_hours"],
        "stale": bool(note),
        "forecast_start_note": note,
        "auto_refresh": bool(CONFIG.get("catalog", {}).get("auto_refresh")),
    })
    return jsonify(meta)


@app.route("/api/custom_tle", methods=["POST"])
def api_custom_tle():
    """Parse a custom TLE string or uploaded file and store it for analysis."""
    tle_text = _read_tle_text()
    if not tle_text.strip():
        return jsonify({"error": "No TLE content provided"}), 400
    try:
        records = parse_tle_string(tle_text)
    except Exception as e:
        return jsonify({"error": f"Failed to parse TLE: {e}"}), 400
    if not records:
        return jsonify({"error": "Could not parse valid TLE lines"}), 400

    sat = records[0]
    CUSTOM_SATS[sat.norad_id] = sat
    response = {"success": True, **_satellite_payload(sat)}
    if len(records) > 1:
        response["warning"] = f"Parsed {len(records)} TLE entries; using the first ({sat.name})."
    return jsonify(response)


@app.route("/api/catalog")
def api_catalog():
    """Return lightweight satellite list for the search sidebar with smart search."""
    import re
    query_raw = request.args.get("q", "").strip()
    query_str = query_raw.upper()
    limit = max(1, min(int(request.args.get("limit", 200) or 200), 2000))

    type_filter = request.args.get("type", "").strip().upper()
    const_filter = request.args.get("constellation", "").strip().lower()
    if const_filter and const_filter not in CONSTELLATION_BY_KEY:
        return jsonify({"error": f"Unknown constellation '{const_filter}'"}), 400

    if not query_str:
        custom_ids = set(CUSTOM_SATS.keys())
        base = CONSTELLATION_MEMBERS.get(const_filter, []) if const_filter else CATALOG_SORTED
        matched = list(CUSTOM_SATS.values()) + [s for s in base if s.norad_id not in custom_ids]
    else:
        # Split search into alphanumeric terms (e.g. "STARLINK 32648" -> ["STARLINK", "32648"])
        terms = [t for t in re.split(r'[^A-Z0-9]+', query_str) if t]
        matched = []
        custom_ids = set(CUSTOM_SATS.keys())
        all_sats = list(CUSTOM_SATS.values()) + [
            s for s in CATALOG if s.norad_id not in custom_ids
        ]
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

    if type_filter and type_filter != "ALL":
        matched = [s for s in matched if s.object_type == type_filter]
    if const_filter:
        matched = [s for s in matched if constellation_of(s.name, s.object_type) == const_filter]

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
            "object_type": s.object_type,
            "is_custom": s.norad_id in CUSTOM_SATS,
            **_constellation_fields(s),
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
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    return jsonify(_satellite_payload(sat))


@app.route("/api/satellite/<int:norad_id>/track")
def api_satellite_track(norad_id):
    """Orbit ring and Earth-relative path (Earth-fixed km) around ?t=<unix s>."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    try:
        at = _time_arg()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"norad_id": norad_id, **orbit_track(sat, at)})


def _forecast_start() -> datetime:
    start, _ = resolve_start_time(effective_params(CONFIG)["start"], CATALOG,
                                  CONFIG.get("propagation", {}).get("stale_catalog_days", 3.0))
    return start


def _time_arg() -> datetime:
    """?t=<unix seconds>; defaults to the forecast start."""
    raw = request.args.get("t", "")
    if not raw:
        return _forecast_start()
    t = float(raw)
    if not 0 < t < 4.1e9:
        raise ValueError("t must be unix seconds")
    return datetime.fromtimestamp(t, timezone.utc)


@app.route("/api/satellite/<int:norad_id>/state")
def api_satellite_state(norad_id):
    """Position, altitude and speed at ?t=<unix s> (Earth-fixed + geodetic)."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    try:
        at = _time_arg()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    jd, fr = unix_to_jd(at.timestamp())
    err, r, v = satrec_from_lines(sat.line1, sat.line2).sgp4(jd, fr)
    if err:
        return jsonify({"error": f"SGP4 cannot propagate this object at that time (code {err})"}), 422
    r_e, v_e = teme_to_ecef(np.array(r), np.array(v), jd, fr)
    lat, lon, alt = ecef_to_geodetic(r_e)
    return jsonify({
        "norad_id": norad_id,
        "t_unix": at.timestamp(),
        "ecef_km": np.round(r_e, 3).tolist(),
        "lat_deg": round(lat, 4), "lon_deg": round(lon, 4), "alt_km": round(alt, 2),
        "speed_kms": round(float(np.linalg.norm(v)), 4),          # inertial
        "ground_speed_kms": round(float(np.linalg.norm(v_e)), 4),
        "elements_age_days": round((at.timestamp() / 86400.0 + 2440587.5 - sat.epoch_jd), 2),
    })


# ---------------------------------------------------------------------------
# Whole-catalog positions for the globe
# ---------------------------------------------------------------------------
_TYPE_CODES = {"PAYLOAD": "P", "DEBRIS": "D", "ROCKET_BODY": "R", "UNKNOWN": "U"}
_POS_STATE: dict = {"version": None, "array": None}
_POS_LOCK = threading.Lock()
_REENTRY_STATE: dict = {"version": None, "estimates": {}}
_REENTRY_LOCK = threading.Lock()
_REENTRY_MAX_DAYS = 760.0          # a year past the newest TLE epoch, with room for stale catalogs
_REENTRY_PAST_DAYS = 30.0          # also list predictions up to this far before the reference time


def _catalog_satrec_array():
    with _POS_LOCK:
        version = CATALOG_META.get("checksum")
        if _POS_STATE["version"] != version or _POS_STATE["array"] is None:
            recs = [satrec_from_lines(s.line1, s.line2) for s in CATALOG]
            _POS_STATE.update(version=version, array=SatrecArray(recs) if recs else None)
        return _POS_STATE["array"], version


@app.route("/api/catalog/index")
def api_catalog_index():
    """NORAD ids and type codes in the same order as /api/positions.bin."""
    return jsonify({
        "version": CATALOG_META.get("checksum"),
        "count": len(CATALOG),
        "norad_ids": [s.norad_id for s in CATALOG],
        "types": "".join(_TYPE_CODES.get(s.object_type, "U") for s in CATALOG),
    })


@app.route("/api/constellations")
def api_constellations():
    """Constellations present in the loaded catalog, largest first."""
    found = [
        {"key": c.key, "label": c.label, "operator": c.operator, "purpose": c.purpose,
         "count": len(CONSTELLATION_MEMBERS[c.key])}
        for c in CONSTELLATIONS if CONSTELLATION_MEMBERS.get(c.key)
    ]
    found.sort(key=lambda c: -c["count"])
    return jsonify({"version": CATALOG_META.get("checksum"), "constellations": found})


@app.route("/api/constellations/<key>")
def api_constellation(key):
    """Members (NORAD ids), altitude range and main orbital shells of one constellation."""
    key = key.lower()
    if key not in CONSTELLATION_BY_KEY:
        return jsonify({"error": f"Unknown constellation '{key}'"}), 404
    members = CONSTELLATION_MEMBERS.get(key, [])
    if not members:
        return jsonify({"error": f"No {CONSTELLATION_BY_KEY[key].label} satellites in the loaded catalog"}), 404
    return jsonify({"version": CATALOG_META.get("checksum"), **summarize_constellation(key, members)})


# ---------------------------------------------------------------------------
# Re-entry watch
# ---------------------------------------------------------------------------
def _reentry_window() -> dict:
    return (CONFIG.get("reentry") or {}).get("window") or {}


def _reentry_estimates() -> dict:
    """Decay estimates (norad -> DecayEstimate) for the low part of the catalog,
    computed once per catalog version and atmosphere."""
    with _REENTRY_LOCK:
        version = (CATALOG_META.get("checksum"), id(atmosphere.default_model()))
        if _REENTRY_STATE["version"] != version:
            t0 = time.perf_counter()
            est = estimate_decay(watch_candidates(CATALOG), max_days=_REENTRY_MAX_DAYS, window=_reentry_window())
            _REENTRY_STATE.update(version=version,
                                  estimates={e.norad_id: e for e in est if e.lifetime_days is not None})
            log.info("Re-entry estimates for %d objects in %.2fs", len(est), time.perf_counter() - t0)
        return _REENTRY_STATE["estimates"]


def _reentry_status(lo_unix: float, pred_unix: float, hi_unix: float, ref_unix: float) -> str:
    if hi_unix < ref_unix:
        return "PAST"                   # the whole window is over: probably already down
    if lo_unix <= ref_unix:
        return "DUE"                    # inside the window right now
    days = (pred_unix - ref_unix) / 86400.0
    return "24H" if days < 1 else "WEEK" if days < 7 else "MONTH" if days < 30 else "LATER"


def _reentry_payload(sat: SatRecord, est, ref_unix: float) -> dict:
    epoch_unix = (sat.epoch_jd - 2440587.5) * 86400.0
    out = {
        "method": est.method,
        "confidence": est.confidence,
        "ballistic_m2kg": round(est.ballistic_m2kg, 5) if est.ballistic_m2kg else None,
        "uncertainty_pct": round(est.uncertainty_frac * 100),
        "notes": list(est.notes),
        "lifetime_days": None if est.lifetime_days is None else round(est.lifetime_days, 3),
    }
    if est.lifetime_days is not None and constellation_of(sat.name, sat.object_type):
        out["notes"].append("Part of an active constellation: the operator can raise or lower this orbit, "
                            "so it only follows the prediction once it is no longer controlled.")
    elif est.lifetime_days is not None and sat.object_type == "PAYLOAD":
        out["notes"].append("Assumes no thruster firings: a satellite that manoeuvres or is reboosted "
                            "stays up longer, or can be brought down on purpose.")
    if est.lifetime_days is not None:
        lo, hi = est.window_days()
        pred = epoch_unix + est.lifetime_days * 86400.0
        out.update({
            "predicted_unix": round(pred, 1),
            "predicted_utc": datetime.fromtimestamp(pred, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_start_unix": round(epoch_unix + lo * 86400.0, 1),
            "window_end_unix": round(epoch_unix + hi * 86400.0, 1),
            "days_from_reference": round((pred - ref_unix) / 86400.0, 3),
            "status": _reentry_status(epoch_unix + lo * 86400.0, pred, epoch_unix + hi * 86400.0, ref_unix),
        })
    return out


@app.route("/api/reentries")
def api_reentries():
    """Objects predicted to re-enter within ?days= (default 30) of the forecast start."""
    try:
        days = float(request.args.get("days", 30))
    except ValueError:
        return jsonify({"error": "days must be a number"}), 400
    days = max(0.25, min(days, 365.0))
    ref = _forecast_start().timestamp()
    objects = []
    for norad, est in _reentry_estimates().items():
        sat = CATALOG_INDEX.get(norad)
        if sat is None:
            continue
        info = _reentry_payload(sat, est, ref)
        if not -_REENTRY_PAST_DAYS <= info["days_from_reference"] <= days:
            continue
        objects.append({
            "norad_id": sat.norad_id, "name": sat.name, "object_type": sat.object_type,
            "perigee_km": round(sat.perigee_km, 1), "apogee_km": round(sat.apogee_km, 1),
            "inclination_deg": round(sat.inclination_deg, 2),
            "epoch_utc": jd_to_datetime(sat.epoch_jd).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **info,
        })
    objects.sort(key=lambda o: o["predicted_unix"])
    counts = {k: 0 for k in ("PAST", "DUE", "24H", "WEEK", "MONTH", "LATER")}
    types: dict[str, int] = {}
    for o in objects:
        counts[o["status"]] += 1
        types[o["object_type"]] = types.get(o["object_type"], 0) + 1
    return jsonify({
        "version": CATALOG_META.get("checksum"),
        "reference_unix": ref,
        "reference_utc": datetime.fromtimestamp(ref, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "horizon_days": days,
        "count": len(objects),
        "counts": counts,
        "object_types": types,
        "objects": objects,
    })


@app.route("/api/satellite/<int:norad_id>/decay")
def api_satellite_decay(norad_id):
    """Orbital lifetime estimate for one object, with its predicted perigee/apogee decay curve."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    est = estimate_decay([sat], max_days=36525.0, record_curve=True, window=_reentry_window())[0]
    ref = _forecast_start().timestamp()
    epoch_unix = (sat.epoch_jd - 2440587.5) * 86400.0
    model = atmosphere.default_model()
    payload = {"norad_id": norad_id, "horizon_years": 100,
               "epoch_unix": epoch_unix, "reference_unix": ref,
               "atmosphere": atmosphere.describe(model),
               **_reentry_payload(sat, est, ref)}
    if est.lifetime_days is not None and est.curve:
        payload["curve"] = [[round(epoch_unix + d * 86400.0, 1), q, Q] for d, q, Q in est.curve]
        end = epoch_unix + est.lifetime_days * 86400.0
        f_now, f_end = (float(x) for x in model.sw.at([epoch_unix, end])[0])
        payload["f107"] = {"epoch": round(f_now, 1), "reentry": round(f_end, 1),
                           "series": atmosphere.f107_series(epoch_unix, end, 60, model)}
        payload["ground_track"] = final_ground_track(sat, est)
    return jsonify(payload)


# ---------------------------------------------------------------------------
# Debris environment
# ---------------------------------------------------------------------------
_ENV_STATE: dict = {"version": None, "env": None, "payload": None}
_ENV_LOCK = threading.Lock()


def _environment():
    """The catalog's altitude-shell environment, built once per catalog version."""
    with _ENV_LOCK:
        version = (CATALOG_META.get("checksum"), str(satcat.meta()))
        if _ENV_STATE["version"] != version:
            t0 = time.perf_counter()
            env = environment.build(CATALOG)
            _ENV_STATE.update(version=version, env=env,
                              payload={"version": CATALOG_META.get("checksum"), **env.as_dict()})
            log.info("Debris environment built in %.2fs", time.perf_counter() - t0)
        return _ENV_STATE["env"], _ENV_STATE["payload"]


@app.route("/api/environment")
def api_environment():
    """Spatial density and expected collision rate per 20 km altitude shell (200–2000 km)."""
    if not CATALOG:
        return jsonify({"error": "No catalog loaded"}), 503
    return jsonify(_environment()[1])


@app.route("/api/satellite/<int:norad_id>/environment")
def api_satellite_environment(norad_id):
    """Background collision rate of one object with catalogued objects that cannot steer."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    if not CATALOG:
        return jsonify({"error": "No catalog loaded"}), 503
    env, _ = _environment()
    return jsonify({"norad_id": norad_id, **environment.object_rate(env, sat)})


@app.route("/api/satellite/<int:norad_id>/sun")
def api_satellite_sun(norad_id):
    """Sunlit / penumbra / umbra at ?t=, the β angle, the eclipse fraction per
    orbit, and the next shadow entry and exit."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    try:
        at = _time_arg()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    rep = sun.sun_report(satrec_from_lines(sat.line1, sat.line2), at.timestamp())
    if rep is None:
        return jsonify({"error": "SGP4 cannot propagate this object at that time"}), 422
    return jsonify({"norad_id": norad_id, **rep})


@app.route("/api/positions.bin")
def api_positions():
    """Earth-fixed position and velocity of every catalog object at ?t=<unix s>.

    Body: little-endian float32, 6 per object [x, y, z (km), vx, vy, vz (km/s)],
    NaN where SGP4 fails. Header X-Catalog-Version matches /api/catalog/index.
    """
    try:
        at = _time_arg()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    arr, version = _catalog_satrec_array()
    if arr is None:
        return jsonify({"error": "Catalog not loaded"}), 503
    jd, fr = unix_to_jd(at.timestamp())
    err, r, v = arr.sgp4(np.array([jd]), np.array([fr]))
    r, v = r[:, 0, :], v[:, 0, :]
    r_e, v_e = teme_to_ecef(r, v, jd, fr)
    bad = (err[:, 0] != 0) | ~np.isfinite(r_e).all(axis=1) | (np.linalg.norm(r_e, axis=1) > 5e5)
    out = np.concatenate([r_e, v_e], axis=1).astype("<f4")
    out[bad] = np.nan
    return Response(out.tobytes(), mimetype="application/octet-stream", headers={
        "X-Catalog-Version": str(version),
        "X-Count": str(len(out)),
        "X-Valid": str(int((~bad).sum())),
        "X-Time-Unix": str(at.timestamp()),
    })


@app.route("/api/catalog/reload", methods=["POST"])
def api_catalog_reload():
    """Re-read the catalog file from disk (e.g. after replacing it)."""
    _load_catalog()
    return api_catalog_status()


@app.route("/api/encounter/<int:input_id>/<int:cand_id>")
def api_encounter(input_id, cand_id):
    """Both objects' TEME tracks and separation around a TCA (?tca=ISO)."""
    a, b = _find_sat(input_id), _find_sat(cand_id)
    if not a or not b:
        return jsonify({"error": "Satellite not found"}), 404
    tca_raw = request.args.get("tca", "")
    try:
        tca = datetime.fromisoformat(tca_raw.replace("Z", "+00:00"))
        if tca.tzinfo is None:
            tca = tca.replace(tzinfo=timezone.utc)
        span = max(1.0, min(float(request.args.get("span_min", 30)), 120.0))
        step = max(1.0, min(float(request.args.get("step_s", 10)), 120.0))
    except ValueError:
        return jsonify({"error": "tca must be an ISO-8601 time"}), 400
    return jsonify({"input_norad": input_id, "candidate_norad": cand_id, "tca_utc": tca_raw,
                    **encounter_track(a, b, tca, span, step)})


def _tca_arg() -> datetime:
    tca = datetime.fromisoformat(request.args.get("tca", "").replace("Z", "+00:00"))
    return tca if tca.tzinfo else tca.replace(tzinfo=timezone.utc)


def _bounded(name: str, lo: float, hi: float, default=None):
    raw = request.args.get(name, "")
    if raw == "":
        return default
    val = float(raw)
    if not (lo < val <= hi):
        raise ValueError(f"{name} must be in ({lo:g}, {hi:g}]")
    return val


@app.route("/api/avoidance/<int:input_id>/<int:cand_id>")
def api_avoidance(input_id, cand_id):
    """Smallest avoidance burn against lead time.

    ?tca=ISO and one of ?target_km=<miss km> or ?target_pc=<Pc>; optional
    ?isp=<s> (default 220, hydrazine) and ?mass=<kg> for the primary.
    """
    a, b = _find_sat(input_id), _find_sat(cand_id)
    if not a or not b:
        return jsonify({"error": "Satellite not found"}), 404
    try:
        tca = _tca_arg()
        target_km = _bounded("target_km", 0.0, 1000.0)
        target_pc = _bounded("target_pc", 0.0, 0.5)
        isp = _bounded("isp", 1.0, 20000.0, 220.0)
        mass = _bounded("mass", 0.0, 1e7)
        if (target_km is None) == (target_pc is None):
            raise ValueError("give exactly one of target_km or target_pc")
    except ValueError as exc:
        return jsonify({"error": f"Bad request: {exc}"}), 400
    try:
        plan = plan_avoidance(a, b, tca, _forecast_start(), Target(miss_km=target_km, pc=target_pc),
                              CONFIG.get("covariance", {}), isp_s=isp, mass_kg=mass)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    return jsonify({"input_norad": input_id, "candidate_norad": cand_id, "tca_utc": request.args["tca"], **plan})


@app.route("/api/breakup/<int:input_id>/<int:cand_id>")
def api_breakup(input_id, cand_id):
    """What a collision at ?tca=ISO would leave behind (NASA standard breakup
    model). Optional ?mass_a= / ?mass_b= (kg) override the estimated masses."""
    a, b = _find_sat(input_id), _find_sat(cand_id)
    if not a or not b:
        return jsonify({"error": "Satellite not found"}), 404
    try:
        tca_raw = request.args.get("tca", "")
        tca = _tca_arg()
        mass_a = _bounded("mass_a", 0.0, 1e7)
        mass_b = _bounded("mass_b", 0.0, 1e7)
    except ValueError as exc:
        return jsonify({"error": f"Bad request: {exc}"}), 400
    ap = approach_near(a, b, tca)
    if ap is None:
        return jsonify({"error": "SGP4 cannot propagate both objects at this TCA"}), 422

    pa, pb = objects.properties(a), objects.properties(b)
    masses = {
        "a": {"kg": mass_a if mass_a else pa.mass_kg, "source": "given" if mass_a else pa.mass_source},
        "b": {"kg": mass_b if mass_b else pb.mass_kg, "source": "given" if mass_b else pb.mass_source},
    }
    kind = lambda p: "rb" if p.object_type == "ROCKET_BODY" else "sc"      # noqa: E731
    seed = zlib.crc32(f"{input_id}/{cand_id}/{tca_raw}".encode())
    res = simulate_collision(
        Parent(a.name, masses["a"]["kg"], kind(pa), ap.r_a, ap.v_a),
        Parent(b.name, masses["b"]["kg"], kind(pb), ap.r_b, ap.v_b), seed=seed)
    f = res.fragments
    life = orbit_lifetimes_days(f["a"], f["e"], DRAG_CD * f["am_m2kg"], 100 * 365.25,
                                incl_deg=np.degrees(f["i"]), t0_unix=(ap.jd - 2440587.5 + ap.fr) * 86400.0)

    def rounded(x, nd):
        return [round(float(v), nd) if np.isfinite(v) else None for v in x]

    return jsonify({
        "input_norad": input_id, "candidate_norad": cand_id, "tca_utc": tca_raw,
        "tca_unix": (ap.jd - 2440587.5 + ap.fr) * 86400.0,
        "names": {"a": a.name, "b": b.name},
        "masses": masses,
        "impact_speed_kms": res.impact_speed_kms,
        "energy_j_per_g": res.energy_j_per_g,
        "catastrophic_threshold_j_per_g": CATASTROPHIC_J_PER_G,
        "catastrophic": res.catastrophic,
        "mass_parameter_kg": res.mass_parameter_kg,
        "counts": res.counts,
        "represented": res.represented,
        "weight": res.weight,
        "fates": fragment_fates(res, life),
        "gabbard": gabbard_points(res),
        "fragments": {
            "a_km": rounded(f["a"], 3), "e": rounded(f["e"], 6), "i": rounded(f["i"], 6),
            "raan": rounded(f["raan"], 6), "argp": rounded(f["argp"], 6), "M": rounded(f["M"], 6),
            "lifetime_days": rounded(life, 2), "lc_m": rounded(f["lc_m"], 3),
        },
    })


@app.route("/api/analyze/<int:norad_id>", methods=["POST"])
def api_analyze(norad_id):
    """Start the collision risk pipeline for a satellite (catalog or custom)."""
    sat = _find_sat(norad_id)
    if not sat:
        return jsonify({"error": "Satellite not found"}), 404
    return _analysis_response(sat, _read_overrides())


@app.route("/api/analyze_tle", methods=["POST"])
def api_analyze_tle():
    """Parse pasted TLE text and start an analysis for it."""
    tle_text = _read_tle_text()
    if not tle_text.strip():
        return jsonify({"error": "No TLE content provided"}), 400
    try:
        records = parse_tle_string(tle_text)
    except Exception as e:
        return jsonify({"error": f"Failed to parse TLE: {e}"}), 400
    if not records:
        return jsonify({"error": "Could not parse valid TLE lines"}), 400

    sat = records[0]
    CUSTOM_SATS[sat.norad_id] = sat
    extra = {"satellite": _satellite_payload(sat)}
    if len(records) > 1:
        extra["warning"] = f"Parsed {len(records)} TLE entries; using the first ({sat.name})."
    return _analysis_response(sat, _read_overrides(), extra)


@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(_job_payload(job))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _ensure_loaded()
    app.run(host=os.environ.get("SSA_HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)), debug=False)
