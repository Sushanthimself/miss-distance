#!/usr/bin/env python3
"""
Download the optional reference data used by the physics models:

  data/raw/satcat.csv     CelesTrak satellite catalog: radar cross-section
                          (object size), operational status, launch and decay
                          dates. Used for hard-body radius, masses and the
                          re-entry backtest.
  data/raw/SW-All.csv     CelesTrak space weather: observed and predicted solar
                          flux (F10.7) and geomagnetic index (Ap). Drives the
                          atmosphere in the re-entry predictions.

Both are optional: without them the app falls back to name-based sizes and a
constant solar flux. CelesTrak asks clients not to re-download more than
needed, so run this at most a few times a day.

    python scripts/fetch_data.py                 # both
    python scripts/fetch_data.py satcat          # one of them
"""

from __future__ import annotations

import logging
import os
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, _ROOT)

from src.ingest import download_file  # noqa: E402

SOURCES = {
    "satcat": ("https://celestrak.org/pub/satcat.csv", "data/raw/satcat.csv", "NORAD_CAT_ID"),
    "spaceweather": ("https://celestrak.org/SpaceData/SW-All.csv", "data/raw/SW-All.csv", "F10.7_OBS"),
}


def _expect_header(column: str):
    def check(data: bytes):
        lines = data[:4096].decode("utf-8", errors="ignore").splitlines()
        if not lines or column not in lines[0]:
            raise ValueError(f"Unexpected file: no {column} column in the header")
    return check


def main(names):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for name in names or SOURCES:
        url, rel, column = SOURCES[name]
        data = download_file(url, os.path.join(_ROOT, rel), _expect_header(column))
        print(f"{name}: {len(data) / 1e6:.1f} MB -> {rel}")


if __name__ == "__main__":
    unknown = set(sys.argv[1:]) - set(SOURCES)
    if unknown:
        sys.exit(f"Unknown source(s): {', '.join(sorted(unknown))}. Choose from {', '.join(SOURCES)}.")
    main(sys.argv[1:])
