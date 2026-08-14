"""
src/screening.py
Two-stage collision screening pipeline.

Stage 1 — Broad-phase (apogee/perigee altitude overlap):
    Vectorised NumPy filter that eliminates satellites whose orbital
    altitude envelopes cannot intersect the input satellite's envelope.
    Runs in ~100 ms on 30 000+ satellites.

Stage 2 — Narrow-phase (SGP4 vector distance):
    Propagates surviving candidates and the input satellite through a
    time window, finds minimum miss distance, TCA, and relative velocity.
"""

from __future__ import annotations

import sys
import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List

import numpy as np

from src.ingest import SatRecord
from src.propagate import (
    build_time_array,
    create_satellite_object,
    propagate_satellite,
)


# ---------------------------------------------------------------------------
# Data class for conjunction events
# ---------------------------------------------------------------------------
@dataclass
class ConjunctionEvent:
    """Result of narrow-phase screening for one candidate satellite."""
    candidate: SatRecord
    min_distance_km: float
    tca_utc: str              # ISO-8601 timestamp
    relative_velocity_kms: float


# ---------------------------------------------------------------------------
# Stage 1 — Broad-phase altitude filter
# ---------------------------------------------------------------------------
def apogee_perigee_filter(
    input_sat: SatRecord,
    catalog: List[SatRecord],
    margin_km: float = 50.0,
) -> List[SatRecord]:
    """Return catalog satellites whose altitude envelopes overlap the
    input satellite's envelope (±margin), excluding self-matches.

    Overlap condition (vectorised):
        max(h_p_cat, h_p_input − Δh)  ≤  min(h_a_cat, h_a_input + Δh)
    """
    if not catalog:
        return []

    # Build NumPy arrays for the catalog
    norad_ids = np.array([s.norad_id for s in catalog], dtype=np.int64)
    perigees  = np.array([s.perigee_km for s in catalog], dtype=np.float64)
    apogees   = np.array([s.apogee_km  for s in catalog], dtype=np.float64)

    lower = input_sat.perigee_km - margin_km
    upper = input_sat.apogee_km  + margin_km

    # Overlap test
    overlap_mask = (np.maximum(perigees, lower) <= np.minimum(apogees, upper))

    # Self-exclusion
    self_mask = norad_ids != input_sat.norad_id

    keep = overlap_mask & self_mask

    return [catalog[i] for i in np.where(keep)[0]]


# ---------------------------------------------------------------------------
# Stage 2 — Narrow-phase vector distance screening
# ---------------------------------------------------------------------------
def vector_conjunction_screen(
    input_sat: SatRecord,
    candidates: List[SatRecord],
    ts,
    forecast_hours: float = 24.0,
    step_seconds: float = 60.0,
    threshold_km: float = 50.0,
) -> List[ConjunctionEvent]:
    """Propagate *input_sat* and every candidate over [now, now+hours],
    find minimum Euclidean distance, TCA (UTC), and |v_rel|.

    Returns only events whose minimum miss distance < *threshold_km*.
    """
    if not candidates:
        return []

    t0 = ts.now()
    times = build_time_array(ts, t0, forecast_hours, step_seconds)

    # Pre-propagate the input satellite once
    input_obj = create_satellite_object(
        input_sat.name, input_sat.line1, input_sat.line2, ts
    )
    pos_input, vel_input = propagate_satellite(input_obj, times)

    # Convert the Skyfield time array to Python datetime objects for TCA
    # We'll derive UTC datetimes from the Julian dates
    jd_total = times.tt  # numpy array of Julian dates (TT)

    events: List[ConjunctionEvent] = []
    total = len(candidates)
    t_start = _time.perf_counter()

    for idx, cand in enumerate(candidates):
        # Progress indicator every 2000 satellites
        if idx % 2000 == 0 and idx > 0:
            elapsed = _time.perf_counter() - t_start
            rate = idx / elapsed
            eta = (total - idx) / rate
            print(
                f"  Narrow-phase: {idx}/{total} processed "
                f"({elapsed:.1f}s elapsed, ~{eta:.0f}s remaining)",
                flush=True,
            )

        try:
            cand_obj = create_satellite_object(
                cand.name, cand.line1, cand.line2, ts
            )
            pos_cand, vel_cand = propagate_satellite(cand_obj, times)
        except Exception:
            # Skip satellites that fail SGP4 propagation (decayed, etc.)
            continue

        # Pairwise Euclidean distance at each timestep
        diff = pos_cand - pos_input                     # (3, N)
        dists = np.linalg.norm(diff, axis=0)            # (N,)

        min_idx = int(np.argmin(dists))
        min_dist = float(dists[min_idx])

        if min_dist < threshold_km:
            # Relative velocity magnitude at TCA
            vel_diff = vel_cand - vel_input              # (3, N)
            rel_vel = float(np.linalg.norm(vel_diff[:, min_idx]))

            # TCA as UTC ISO-8601 string
            tca_time = times[min_idx]
            tca_dt = tca_time.utc_datetime()
            tca_str = tca_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

            events.append(ConjunctionEvent(
                candidate=cand,
                min_distance_km=round(min_dist, 4),
                tca_utc=tca_str,
                relative_velocity_kms=round(rel_vel, 4),
            ))

    elapsed_total = _time.perf_counter() - t_start
    print(
        f"  Narrow-phase complete: {total} candidates in {elapsed_total:.2f}s, "
        f"{len(events)} events below {threshold_km} km",
        flush=True,
    )

    # Sort results by closest approach first
    events.sort(key=lambda e: e.min_distance_km)
    return events
