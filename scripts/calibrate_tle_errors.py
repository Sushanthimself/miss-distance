#!/usr/bin/env python3
"""
Fit the TLE position-error model used for the probability of collision.

Give it two TLE catalogs downloaded a few days apart (with
``catalog.auto_refresh`` on, every download is kept in data/raw/history/):

    python scripts/calibrate_tle_errors.py data/raw/history/3le-20261201.txt \\
                                           data/raw/history/3le-20261205.txt

It propagates each object's older TLE to the epoch of its newer one,
compares positions in the radial / in-track / cross-track frame, fits the
epoch errors, semi-major-axis error and drag uncertainty per orbit regime,
and prints a ``covariance`` block to paste into config/settings.yaml.
"""

from __future__ import annotations

import os
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, _ROOT)

from src.calibration import fit_error_model, residuals, to_yaml  # noqa: E402
from src.ingest import parse_tle_catalog  # noqa: E402


def main(old_path: str, new_path: str) -> int:
    old, new = parse_tle_catalog(old_path), parse_tle_catalog(new_path)
    rows = residuals(old, new)
    if not rows:
        print("No objects with an older TLE in the first catalog and a newer one in the second.")
        return 1
    fits = fit_error_model(rows)
    if not fits:
        print(f"Only {len(rows)} usable pairs: too few to fit any orbit regime.")
        return 1
    print(f"# {len(rows)} TLE pairs from {os.path.basename(old_path)} -> {os.path.basename(new_path)}")
    print(to_yaml(fits))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
