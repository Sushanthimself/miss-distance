"""
scripts/run_analyzer.py
Main CLI entrypoint for the Satellite Collision Risk Analyzer.

Usage
-----
  python scripts/run_analyzer.py \
      --input-tle data/raw/input_sat.tle \
      --catalog-tle data/raw/3le.txt

Optional overrides:
  --hours        Propagation window (hours, default from config)
  --margin       Altitude margin for broad-phase filter (km)
  --threshold    Miss-distance screening threshold for narrow-phase (km)
  --output-json  Path to save JSON report
  --output-csv   Path to save CSV report
"""

from __future__ import annotations

import argparse
import os
import sys
import time

# Ensure the project root is on sys.path so ``src`` is importable
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.ingest import load_input_satellite, parse_tle_catalog
from src.propagate import build_time_array
from src.risk import classify_risk, export_csv, export_json
from src.screening import apogee_perigee_filter, vector_conjunction_screen
from src.utils import get_timescale, load_settings


# ---------------------------------------------------------------------------
# Pretty-print helpers
# ---------------------------------------------------------------------------
_DIVIDER = "=" * 72

def _banner(title: str) -> None:
    print(f"\n{_DIVIDER}")
    print(f"  {title}")
    print(_DIVIDER)


def _print_summary_table(classified: list) -> None:
    """Print a compact results table to stdout."""
    if not classified:
        print("  (no conjunction events found)")
        return

    # Header
    print(
        f"  {'NORAD':>7}  {'Name':<24} {'TCA (UTC)':<22} "
        f"{'Dist (km)':>10} {'Vrel (km/s)':>12} {'Risk':>6}"
    )
    print("  " + "-" * 90)

    for rec in classified:
        print(
            f"  {rec['candidate_norad']:>7}  {rec['candidate_name']:<24} "
            f"{rec['tca_utc']:<22} {rec['min_distance_km']:>10.4f} "
            f"{rec['relative_velocity_kms']:>12.4f} {rec['risk_level']:>6}"
        )


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Satellite Collision Risk Analyzer",
    )
    parser.add_argument(
        "--input-tle", required=True,
        help="Path to the input satellite TLE file (single satellite).",
    )
    parser.add_argument(
        "--catalog-tle", required=True,
        help="Path to the catalog TLE file (e.g. data/raw/3le.txt).",
    )
    parser.add_argument("--config", default="config/settings.yaml",
                        help="Path to settings YAML.")
    parser.add_argument("--hours", type=float, default=None,
                        help="Propagation forecast window in hours.")
    parser.add_argument("--margin", type=float, default=None,
                        help="Altitude margin in km for broad-phase filter.")
    parser.add_argument("--threshold", type=float, default=None,
                        help="Miss distance risk threshold in km.")
    parser.add_argument("--output-json", default=None,
                        help="Path to save JSON report.")
    parser.add_argument("--output-csv", default=None,
                        help="Path to save CSV report.")

    args = parser.parse_args(argv)

    # ------------------------------------------------------------------
    # 0. Load configuration
    # ------------------------------------------------------------------
    cfg = load_settings(args.config)
    scr = cfg["screening"]
    prop = cfg["propagation"]
    out = cfg["output"]

    margin_km    = args.margin     or scr["altitude_margin_km"]
    threshold_km = args.threshold  or scr["miss_distance_threshold_km"]
    hours        = args.hours      or prop["forecast_hours"]
    step_sec     = prop["time_step_seconds"]
    json_path    = args.output_json or out["default_json_path"]
    csv_path     = args.output_csv  or out["default_csv_path"]

    # ------------------------------------------------------------------
    # 1. Parse input satellite
    # ------------------------------------------------------------------
    _banner("STEP 1 — Loading input satellite")
    input_sat = load_input_satellite(args.input_tle)
    print(f"  Name      : {input_sat.name}")
    print(f"  NORAD ID  : {input_sat.norad_id}")
    print(f"  Perigee   : {input_sat.perigee_km:.2f} km")
    print(f"  Apogee    : {input_sat.apogee_km:.2f} km")
    print(f"  Incl.     : {input_sat.inclination_deg:.4f}°")
    print(f"  Ecc.      : {input_sat.eccentricity:.7f}")
    print(f"  Mean Mot. : {input_sat.mean_motion_revday:.8f} rev/day")

    # ------------------------------------------------------------------
    # 2. Parse catalog
    # ------------------------------------------------------------------
    _banner("STEP 2 — Parsing satellite catalog")
    t0 = time.perf_counter()
    catalog = parse_tle_catalog(args.catalog_tle)
    t_parse = time.perf_counter() - t0
    print(f"  Loaded {len(catalog)} satellites in {t_parse:.3f}s")

    # ------------------------------------------------------------------
    # 3. Broad-phase altitude screening
    # ------------------------------------------------------------------
    _banner("STEP 3 — Broad-phase altitude screening")
    t0 = time.perf_counter()
    candidates = apogee_perigee_filter(input_sat, catalog, margin_km)
    t_broad = time.perf_counter() - t0
    eliminated = len(catalog) - len(candidates)
    pct = eliminated / max(len(catalog), 1) * 100
    print(f"  Margin         : ±{margin_km} km")
    print(f"  Catalog size   : {len(catalog)}")
    print(f"  Eliminated     : {eliminated} ({pct:.1f}%)")
    print(f"  Candidates     : {len(candidates)}")
    print(f"  Time           : {t_broad*1000:.1f} ms")

    # ------------------------------------------------------------------
    # 4. Narrow-phase vector distance screening
    # ------------------------------------------------------------------
    _banner("STEP 4 — Narrow-phase SGP4 vector screening")
    ts = get_timescale()
    print(f"  Forecast       : {hours} hours @ {step_sec}s steps")
    print(f"  Threshold      : {threshold_km} km")
    print(f"  Candidates in  : {len(candidates)}")

    t0 = time.perf_counter()
    events = vector_conjunction_screen(
        input_sat, candidates, ts,
        forecast_hours=hours,
        step_seconds=step_sec,
        threshold_km=threshold_km,
    )
    t_narrow = time.perf_counter() - t0
    print(f"  Events found   : {len(events)}")
    print(f"  Time           : {t_narrow:.2f}s")

    # ------------------------------------------------------------------
    # 5. Risk classification
    # ------------------------------------------------------------------
    _banner("STEP 5 — Risk classification")
    classified = classify_risk(events, cfg)

    high   = sum(1 for r in classified if r["risk_level"] == "HIGH")
    medium = sum(1 for r in classified if r["risk_level"] == "MEDIUM")
    low    = sum(1 for r in classified if r["risk_level"] == "LOW")
    print(f"  HIGH   : {high}")
    print(f"  MEDIUM : {medium}")
    print(f"  LOW    : {low}")

    # ------------------------------------------------------------------
    # 6. Export
    # ------------------------------------------------------------------
    _banner("STEP 6 — Exporting results")
    jp = export_json(classified, input_sat, json_path)
    cp = export_csv(classified, input_sat, csv_path)
    print(f"  JSON => {jp}")
    print(f"  CSV  => {cp}")

    # ------------------------------------------------------------------
    # 7. Summary table
    # ------------------------------------------------------------------
    _banner("CONJUNCTION SUMMARY")
    _print_summary_table(classified)

    print(f"\n{_DIVIDER}")
    print("  Analysis complete.")
    print(_DIVIDER)


if __name__ == "__main__":
    main()
