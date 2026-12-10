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
  --step         Coarse grid step (s)
  --start        auto | now | catalog_epoch
  --output-json  Path to save JSON report
  --output-csv   Path to save CSV report
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

# Ensure the project root is on sys.path so ``src`` is importable
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.ingest import load_input_satellite, parse_tle_catalog
from src.pipeline import run_analysis
from src.risk import LEVELS, export_csv, export_json
from src.utils import load_settings


# ---------------------------------------------------------------------------
# Pretty-print helpers
# ---------------------------------------------------------------------------
_DIVIDER = "=" * 96


def _banner(title: str) -> None:
    print(f"\n{_DIVIDER}")
    print(f"  {title}")
    print(_DIVIDER)


def _print_summary_table(classified: list, limit: int = 50) -> None:
    if not classified:
        print("  (no conjunction events found)")
        return
    print(
        f"  {'Risk':<10} {'NORAD':>7}  {'Name':<24} {'TCA (UTC)':<25} "
        f"{'Dist km':>9} {'Radial':>8} {'Vrel':>7} {'Pc':>9}"
    )
    print("  " + "-" * 104)
    for rec in classified[:limit]:
        print(
            f"  {rec['risk_level']:<10} {rec['candidate_norad']:>7}  "
            f"{rec['candidate_name'][:24]:<24} {rec['tca_utc']:<25} "
            f"{rec['min_distance_km']:>9.3f} {rec['radial_km']:>8.3f} "
            f"{rec['relative_velocity_kms']:>7.3f} {rec['pc']:>9.1e}"
        )
    if len(classified) > limit:
        print(f"  ... {len(classified) - limit} more in the exported files")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(description="Satellite Collision Risk Analyzer")
    parser.add_argument("--input-tle", required=True,
                        help="Path to the input satellite TLE file (single satellite).")
    parser.add_argument("--catalog-tle", required=True,
                        help="Path to the catalog TLE file (e.g. data/raw/3le.txt).")
    parser.add_argument("--config", default="config/settings.yaml", help="Path to settings YAML.")
    parser.add_argument("--hours", type=float, default=None, help="Forecast window (hours).")
    parser.add_argument("--step", type=float, default=None, help="Coarse grid step (seconds).")
    parser.add_argument("--margin", type=float, default=None, help="Broad-phase altitude margin (km).")
    parser.add_argument("--threshold", type=float, default=None, help="Reporting threshold (km).")
    parser.add_argument("--start", choices=["auto", "now", "catalog_epoch"], default=None,
                        help="Where the forecast window starts.")
    parser.add_argument("--output-json", default=None, help="Path to save JSON report.")
    parser.add_argument("--output-csv", default=None, help="Path to save CSV report.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="  %(levelname)s %(name)s: %(message)s")

    cfg = load_settings(args.config)
    out = cfg["output"]
    overrides = {
        "forecast_hours": args.hours,
        "time_step_seconds": args.step,
        "altitude_margin_km": args.margin,
        "miss_distance_threshold_km": args.threshold,
        "start": args.start,
    }

    _banner("Input satellite")
    input_sat = load_input_satellite(args.input_tle)
    print(f"  {input_sat.name} (NORAD {input_sat.norad_id}), "
          f"{input_sat.perigee_km:.1f} x {input_sat.apogee_km:.1f} km, "
          f"i={input_sat.inclination_deg:.2f} deg")

    _banner("Catalog")
    t0 = time.perf_counter()
    catalog = parse_tle_catalog(args.catalog_tle)
    print(f"  Loaded {len(catalog)} objects in {time.perf_counter() - t0:.2f}s")

    _banner("Screening")
    result = run_analysis(input_sat, catalog, cfg, overrides, catalog_label=args.catalog_tle)
    print(f"  Window       : {result['window_start_utc']} + {result['forecast_hours']:g} h "
          f"@ {result['time_step_seconds']:g} s (refined to ms)")
    print(f"  Broad phase  : {result['broad_phase_candidates']} candidates "
          f"({result['eliminated_pct']}% eliminated)")
    print(f"  Events       : {result['total_events']} under {result['threshold_km']:g} km "
          f"in {result['elapsed_seconds']}s")
    for lvl in LEVELS:
        print(f"    {lvl:<10} {result[lvl.lower()]}")
    for note in result["notes"]:
        print(f"  NOTE: {note}")

    _banner("Export")
    classified = result["events"]
    print(f"  JSON => {export_json(classified, input_sat, args.output_json or out['default_json_path'])}")
    print(f"  CSV  => {export_csv(classified, input_sat, args.output_csv or out['default_csv_path'])}")

    _banner("Conjunction summary (most severe first)")
    _print_summary_table(classified)
    print(f"\n{_DIVIDER}\n  Analysis complete.\n{_DIVIDER}")


if __name__ == "__main__":
    main()
