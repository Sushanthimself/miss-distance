#!/usr/bin/env python3
"""
Backtest the re-entry predictions against re-entries that have happened.

Predicts every low object of an old TLE catalog with the old atmosphere
(static CIRA-72) and the current one (NRLMSIS 2.1 table, space weather,
co-rotation), and compares the predictions with the re-entry dates that
CelesTrak's SATCAT has recorded since. Objects are chosen by their
*prediction* (due within half the time watched), not by whether they came
down, so late re-entries stay in the sample: one still in orbit counts as
more than 100 % late.

    python scripts/backtest_reentry.py [--catalog data/raw/3le.txt] [--satcat data/raw/satcat.csv]

The "uncontrolled" set leaves out satellites that can steer (large
constellations and crewed stations, whose re-entries are planned
de-orbits) and objects whose TLE already shows thrusting. The error of an
object is (predicted − actual) / predicted, in units of the predicted time
left: the window reported in the app is ± that fraction, so its quantiles
say how wide the window must be to catch a given share of re-entries.

Caveats: SATCAT gives the re-entry day, not the time, so objects predicted
to have less than --min-days to go are skipped; and the space weather used is what was
observed since, which a forecast made at the TLE epoch would not have had.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
from datetime import datetime, time, timezone

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from src import atmosphere, satcat  # noqa: E402
from src.ingest import parse_tle_catalog  # noqa: E402
from src.reentry import HEAVY_DRAG_B, SECONDS_PER_DAY, estimate_decay  # noqa: E402

STEERABLE = re.compile(r"^(STARLINK|ONEWEB|KUIPER|QIANFAN|GUOWANG|ISS \(|CSS \(|TIANZHOU|SHENZHOU|PROGRESS|SOYUZ|DRAGON|CYGNUS)")


def _decay_unix(date_text: str) -> float:
    d = datetime.strptime(date_text, "%Y-%m-%d").date()
    return datetime.combine(d, time(12), tzinfo=timezone.utc).timestamp()


def _stats(err: np.ndarray, current: np.ndarray) -> dict:
    a = np.abs(err)
    return {
        "n": int(len(err)),
        "bias": float(np.median(err)) if len(err) else math.nan,
        "median_abs": float(np.median(a)) if len(err) else math.nan,
        "inside_window": float(np.mean(a <= current)) if len(err) else math.nan,
        "q68": float(np.quantile(a, 0.68)) if len(err) else math.nan,
        "q80": float(np.quantile(a, 0.80)) if len(err) else math.nan,
        "q90": float(np.quantile(a, 0.90)) if len(err) else math.nan,
    }


def run(catalog_path: str, satcat_path: str, min_days: float) -> dict:
    satcat.load(satcat_path)
    if not satcat.loaded():
        raise SystemExit(f"No SATCAT at {satcat_path}: run scripts/fetch_data.py first")
    decays = [e.decay_date for e in satcat.entries().values() if e.decay_date]
    observed_until = _decay_unix(max(decays)) + 0.5 * SECONDS_PER_DAY
    cat = [s for s in parse_tle_catalog(catalog_path) if s.perigee_km < 700.0]

    epoch = np.array([(s.epoch_jd - 2440587.5) * SECONDS_PER_DAY for s in cat])
    span = (observed_until - epoch) / SECONDS_PER_DAY            # days each object has been watched
    actual = np.full(len(cat), np.inf)                            # inf: still up when SATCAT was made
    for k, s in enumerate(cat):
        e = satcat.get(s.norad_id)
        if e and e.decay_date:
            actual[k] = (_decay_unix(e.decay_date) - epoch[k]) / SECONDS_PER_DAY
    steer = np.array([bool(STEERABLE.match(s.name)) for s in cat])

    models = {"static CIRA-72": atmosphere.StaticCira(), "NRLMSIS 2.1 + space weather": atmosphere.configure()}
    out = {"observed_until": datetime.fromtimestamp(observed_until, timezone.utc).strftime("%Y-%m-%d"),
           "models": {}}
    for name, model in models.items():
        est = estimate_decay(cat, max_days=float(np.max(span)), density_fn=model)
        pred = np.array([np.nan if x.lifetime_days is None else x.lifetime_days for x in est])
        method = np.array([x.method for x in est])
        frac = np.array([x.uncertainty_frac for x in est])
        thrust = np.array([x.ballistic_m2kg is not None and x.ballistic_m2kg > HEAVY_DRAG_B.get(s.object_type, 1.0)
                           for x, s in zip(est, cat)])
        # Chosen by the prediction, so a late re-entry cannot drop out of the sample:
        # predicted within half the watched span, and not already down before the epoch
        chosen = (np.isfinite(pred) & (pred >= min_days) & (pred <= span / 2)
                  & np.isin(method, ["ndot", "bstar"]) & (actual > 0))
        late = chosen & ~np.isfinite(actual)
        with np.errstate(divide="ignore", invalid="ignore"):
            # still up: at least (span − pred)/pred late, which is beyond ±100 %
            err = np.where(np.isfinite(actual), (pred - actual) / pred, -(span - pred) / pred)
        groups = {}
        for label, mask in [("all", chosen), ("uncontrolled", chosen & ~steer & ~thrust)]:
            groups[label] = {"any": _stats(err[mask], frac[mask]), "still_up": int(np.sum(late & mask))}
            for m in ("ndot", "bstar"):
                sel = mask & (method == m)
                groups[label][m] = _stats(err[sel], frac[sel])
        out["models"][name] = groups
    return out


def _fmt(st: dict) -> str:
    if not st["n"]:
        return "   0"
    return (f"{st['n']:4d}  bias {st['bias']:+6.0%}  median |err| {st['median_abs']:5.0%}  "
            f"inside window {st['inside_window']:4.0%}  needed for 68/80/90 %: "
            f"±{st['q68']:.0%} / ±{st['q80']:.0%} / ±{st['q90']:.0%}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--catalog", default=os.path.join(ROOT, "data", "raw", "3le.txt"))
    ap.add_argument("--satcat", default=os.path.join(ROOT, "data", "raw", "satcat.csv"))
    ap.add_argument("--min-days", type=float, default=2.0)
    args = ap.parse_args()
    res = run(args.catalog, args.satcat, args.min_days)
    print(f"Objects predicted to re-enter within half the time watched (SATCAT up to {res['observed_until']})\n")
    for name, groups in res["models"].items():
        print(name)
        for label in ("uncontrolled", "all"):
            for key in ("any", "ndot", "bstar"):
                print(f"  {label:12s} {key:5s} {_fmt(groups[label][key])}")
            print(f"  {label:12s} still in orbit (more than twice as late as predicted): {groups[label]['still_up']}")
        print()
    new = list(res["models"].values())[-1]["uncontrolled"]
    sug = {m: math.ceil(new[m]["q80"] * 20) / 20 for m in ("ndot", "bstar") if new[m]["n"] >= 10}
    if sug:
        print("Window covering 80 % of uncontrolled re-entries (settings.yaml reentry.window):")
        for m, v in sug.items():
            print(f"  {m}: {v:.2f}")


if __name__ == "__main__":
    main()
