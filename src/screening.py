"""
src/screening.py
Two-stage collision screening pipeline.

Stage 1 — Broad phase (apogee/perigee altitude overlap):
    Vectorised NumPy filter that removes objects whose altitude envelopes
    cannot intersect the input satellite's envelope.

Stage 2 — Narrow phase (SGP4, vectorised + refined):
    1. Propagate the input and all candidates together on a coarse UTC grid
       (``sgp4.api.SatrecArray``, chunked to bound memory).
    2. Find every local minimum of separation (sign change of r_rel . v_rel),
       keeping a bracket only if a *conservative lower bound* on the distance
       inside it is under the threshold. This avoids the classic coarse-grid
       miss where a fast pass happens between two samples.
    3. Refine each bracket to millisecond TCA by bisection, then compute the
       RTN miss components and an estimated Pc.
"""

from __future__ import annotations

import logging
import statistics
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from src import objects
from src.conjunction_math import (
    bracket_lower_bound,
    covariance_eci,
    encounter_plane,
    find_minimum_brackets,
    max_pc,
    pc_2d,
    refine_tca,
    rtn_components,
    sigma_rtn,
    tle_covariance_rtn,
)
from src.ingest import SatRecord
from src.propagate import (
    SECONDS_PER_DAY,
    jd_to_datetime,
    jd_to_iso,
    propagate_many,
    propagate_one,
    satrec_from_lines,
    teme_to_ecef,
    utc_grid,
)

log = logging.getLogger(__name__)

ProgressFn = Callable[[str, float], None]


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass
class ConjunctionEvent:
    """One close approach between the input satellite and a candidate."""
    candidate: SatRecord
    min_distance_km: float
    tca_utc: str                       # ISO-8601, millisecond precision
    relative_velocity_kms: float
    tca_jd: float = 0.0
    radial_km: float = 0.0
    intrack_km: float = 0.0
    crosstrack_km: float = 0.0
    pc: float = 0.0                    # estimated, modelled covariance
    tle_age_days: float = 0.0          # worse of the two objects, at TCA
    hours_from_start: float = 0.0
    object_type: str = "UNKNOWN"
    pc_max: float = 0.0                # Alfano maximum over covariance scaling
    dilution: bool = False             # Pc low because of large uncertainty
    hbr_m: float = 0.0                 # combined hard-body radius
    hbr_source: str = ""
    sigma_rtn_km: Tuple[float, float, float] = (0.0, 0.0, 0.0)   # combined, primary's RTN
    encounter: Optional[Dict] = None   # encounter-plane miss and covariance, for plots


@dataclass
class ScreeningStats:
    candidates: int = 0
    skipped_objects: int = 0           # SGP4 failed (decayed, bad elements)
    brackets_checked: int = 0
    refined: int = 0
    start_utc: str = ""
    elapsed_seconds: float = 0.0
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Analysis start time
# ---------------------------------------------------------------------------
def catalog_reference_epoch(catalog: List[SatRecord]) -> Optional[datetime]:
    """Median TLE epoch of a catalog, or None for an empty one."""
    if not catalog:
        return None
    return jd_to_datetime(statistics.median(s.epoch_jd for s in catalog))


def resolve_start_time(mode: str, catalog: List[SatRecord],
                       stale_days: float = 3.0,
                       now: Optional[datetime] = None) -> Tuple[datetime, str]:
    """Pick the start of the forecast window.

    ``now``            — wall-clock time.
    ``catalog_epoch``  — the catalog's median TLE epoch.
    ``auto`` (default) — now, unless the catalog is older than *stale_days*,
                         in which case propagating from today would be
                         meaningless, so the catalog epoch is used.
    Returns the start time and a human-readable note (empty if none).
    """
    now = now or datetime.now(timezone.utc)
    ref = catalog_reference_epoch(catalog)
    mode = (mode or "auto").lower()
    if mode == "now" or ref is None:
        return now, ""
    if mode == "catalog_epoch":
        return ref, f"Forecast starts at the catalog epoch ({ref:%Y-%m-%d %H:%M} UTC)."
    age_days = (now - ref).total_seconds() / SECONDS_PER_DAY
    if age_days > stale_days:
        return ref, (
            f"Catalog TLEs are {age_days:.0f} days old, so the forecast starts at "
            f"the catalog epoch ({ref:%Y-%m-%d %H:%M} UTC) instead of now. "
            f"Refresh the catalog for a current forecast."
        )
    return now, ""


# ---------------------------------------------------------------------------
# Stage 1 — Broad-phase altitude filter
# ---------------------------------------------------------------------------
def apogee_perigee_filter(
    input_sat: SatRecord,
    catalog: List[SatRecord],
    margin_km: float = 50.0,
) -> List[SatRecord]:
    """Return catalog satellites whose altitude envelopes overlap the input
    satellite's envelope (± margin), excluding the input itself.

    Overlap: max(h_p_cat, h_p_in − Δh) ≤ min(h_a_cat, h_a_in + Δh)
    """
    if not catalog:
        return []

    norad_ids = np.array([s.norad_id for s in catalog], dtype=np.int64)
    perigees = np.array([s.perigee_km for s in catalog], dtype=np.float64)
    apogees = np.array([s.apogee_km for s in catalog], dtype=np.float64)

    lower = input_sat.perigee_km - margin_km
    upper = input_sat.apogee_km + margin_km

    keep = (np.maximum(perigees, lower) <= np.minimum(apogees, upper)) & (
        norad_ids != input_sat.norad_id
    )
    return [catalog[i] for i in np.where(keep)[0]]


# ---------------------------------------------------------------------------
# Stage 2 — Narrow phase
# ---------------------------------------------------------------------------
def screen_conjunctions(
    input_sat: SatRecord,
    candidates: List[SatRecord],
    forecast_hours: float = 24.0,
    step_seconds: float = 60.0,
    threshold_km: float = 50.0,
    start: Optional[datetime] = None,
    config: Optional[Dict] = None,
    progress: Optional[ProgressFn] = None,
    chunk_size: int = 1000,
) -> Tuple[List[ConjunctionEvent], ScreeningStats]:
    """Find every close approach under *threshold_km* in the window."""
    config = config or {}
    cov_cfg = config.get("covariance", {})
    accel_guard = config.get("screening", {}).get("relative_accel_guard_ms2", 20.0) / 1000.0

    stats = ScreeningStats(candidates=len(candidates))
    t_start = _time.perf_counter()
    start = start or datetime.now(timezone.utc)
    grid = utc_grid(start, forecast_hours, step_seconds)
    start_jd = grid.jd + grid.fr[0]
    stats.start_utc = jd_to_iso(grid.jd, grid.fr[0])
    report = progress or (lambda stage, frac: None)

    in_rec = satrec_from_lines(input_sat.line1, input_sat.line2)
    err_in, r_in, v_in = propagate_one(in_rec, grid)
    if np.all(err_in != 0):
        raise ValueError(f"SGP4 cannot propagate {input_sat.name} over this window")
    in_bad = err_in != 0

    events: List[ConjunctionEvent] = []
    total = len(candidates)

    for c0 in range(0, total, chunk_size):
        chunk = candidates[c0:c0 + chunk_size]
        recs, sats = [], []
        for sat in chunk:
            try:
                recs.append(satrec_from_lines(sat.line1, sat.line2))
                sats.append(sat)
            except Exception:
                stats.skipped_objects += 1
        if not recs:
            continue

        err, r, v = propagate_many(recs, grid)
        rr = r - r_in[None, :, :]
        vv = v - v_in[None, :, :]
        dist = np.linalg.norm(rr, axis=2)
        speed = np.linalg.norm(vv, axis=2)
        rdot = np.einsum("ijk,ijk->ij", rr, vv)

        bad_rows = np.any(err != 0, axis=1)
        stats.skipped_objects += int(bad_rows.sum())
        if in_bad.any():
            dist[:, in_bad] = np.inf

        # Cheap row filter: can this satellite get under the threshold at all?
        half = 0.5 * step_seconds
        row_lb = np.nanmin(dist - speed * half - 0.5 * accel_guard * half * half, axis=1)
        rows = np.where((row_lb < threshold_km) & ~bad_rows)[0]

        for i in rows:
            sat = sats[i]
            for k_lo, k_hi in find_minimum_brackets(dist[i], rdot[i]):
                if k_lo == k_hi:
                    lb = dist[i, k_lo]
                else:
                    lb = bracket_lower_bound(dist[i, k_lo], dist[i, k_hi],
                                             max(speed[i, k_lo], speed[i, k_hi]),
                                             step_seconds, accel_guard)
                stats.brackets_checked += 1
                if not np.isfinite(lb) or lb >= threshold_km:
                    continue
                ap = refine_tca(in_rec, recs[i], grid.jd, grid.fr[k_lo], grid.fr[k_hi])
                stats.refined += 1
                if ap is None or ap.distance_km >= threshold_km:
                    continue
                events.append(_build_event(input_sat, sat, ap, start_jd, cov_cfg))

        done = min(c0 + chunk_size, total)
        report("narrow_phase", done / max(total, 1))
        log.debug("Narrow phase %d/%d", done, total)

    stats.elapsed_seconds = round(_time.perf_counter() - t_start, 3)
    if stats.skipped_objects:
        stats.notes.append(
            f"{stats.skipped_objects} objects could not be propagated (decayed or "
            f"invalid elements) and were not screened."
        )
    log.info("Narrow phase: %d candidates, %d brackets, %d refined, %d events in %.2fs",
             total, stats.brackets_checked, stats.refined, len(events), stats.elapsed_seconds)

    events.sort(key=lambda e: e.min_distance_km)
    return events, stats


def hard_body_radius_km(sat_a: SatRecord, sat_b: SatRecord, cov_cfg: Dict) -> Tuple[float, str]:
    """Combined hard-body radius (km) and where it came from.

    ``covariance.hard_body_radius_m`` in the settings: a number fixes it,
    ``auto`` (default) sums the two objects' sizes (src/objects.py).
    """
    fixed = (cov_cfg or {}).get("hard_body_radius_m", "auto")
    if isinstance(fixed, (int, float)) and not isinstance(fixed, bool):
        return float(fixed) / 1000.0, "settings"
    metres, source = objects.hard_body_radius_m(sat_a, sat_b)
    return metres / 1000.0, source


def combined_covariance(sat_a: SatRecord, sat_b: SatRecord, r_a, v_a, r_b, v_b,
                        tca_jd: float, cov_cfg: Dict) -> np.ndarray:
    """Sum of both objects' modelled position covariances at TCA (TEME, km²)."""
    return (covariance_eci(r_a, v_a, tle_covariance_rtn(sat_a, tca_jd - sat_a.epoch_jd, cov_cfg))
            + covariance_eci(r_b, v_b, tle_covariance_rtn(sat_b, tca_jd - sat_b.epoch_jd, cov_cfg)))


def collision_geometry(sat_a: SatRecord, sat_b: SatRecord, r_a, v_a, r_b, v_b,
                       tca_jd: float, cov_cfg: Dict) -> Dict:
    """Encounter plane, Pc, maximum Pc and hard-body radius of one approach."""
    r_a, v_a, r_b, v_b = (np.asarray(x, dtype=float) for x in (r_a, v_a, r_b, v_b))
    cov = combined_covariance(sat_a, sat_b, r_a, v_a, r_b, v_b, tca_jd, cov_cfg)
    hbr_km, hbr_src = hard_body_radius_km(sat_a, sat_b, cov_cfg)
    plane = encounter_plane(r_b - r_a, v_b - v_a, cov)
    out = {"cov": cov, "plane": plane, "hbr_km": hbr_km, "hbr_source": hbr_src,
           "sigma_rtn_km": sigma_rtn(r_a, v_a, cov), "pc": 0.0, "pc_max": 0.0, "dilution": False}
    if plane is not None:
        out["pc"] = pc_2d(plane.miss, plane.cov, hbr_km)
        mx = max_pc(plane.miss, plane.cov, hbr_km)
        out.update(pc_max=max(mx.pc_max, out["pc"]), dilution=mx.dilution, k_star=mx.k_star)
    return out


def approach_near(sat_a: SatRecord, sat_b: SatRecord, tca: datetime, search_s: float = 30.0):
    """Re-find the closest approach within ±*search_s* of a reported TCA
    (the reported time is rounded to the millisecond)."""
    from src.propagate import datetime_to_jd
    jd, fr = datetime_to_jd(tca)
    rec_a = satrec_from_lines(sat_a.line1, sat_a.line2)
    rec_b = satrec_from_lines(sat_b.line1, sat_b.line2)
    half = search_s / SECONDS_PER_DAY

    def rdot(f):
        ea, ra, va = rec_a.sgp4(jd, f)
        eb, rb, vb = rec_b.sgp4(jd, f)
        return np.dot(np.subtract(rb, ra), np.subtract(vb, va)) if not (ea or eb) else np.nan

    lo, hi = rdot(fr - half), rdot(fr + half)
    if lo < 0 <= hi:
        return refine_tca(rec_a, rec_b, jd, fr - half, fr + half)
    return refine_tca(rec_a, rec_b, jd, fr, fr)


def _build_event(input_sat: SatRecord, cand: SatRecord, ap, start_jd: float,
                 cov_cfg: Dict) -> ConjunctionEvent:
    tca_jd = ap.jd + ap.fr
    r_rel = ap.r_b - ap.r_a
    radial, intrack, cross = rtn_components(ap.r_a, ap.v_a, r_rel)

    age_a = tca_jd - input_sat.epoch_jd
    age_b = tca_jd - cand.epoch_jd
    geo = collision_geometry(input_sat, cand, ap.r_a, ap.v_a, ap.r_b, ap.v_b, tca_jd, cov_cfg)
    plane = geo["plane"]

    return ConjunctionEvent(
        candidate=cand,
        min_distance_km=round(ap.distance_km, 4),
        tca_utc=jd_to_iso(ap.jd, ap.fr),
        relative_velocity_kms=round(ap.rel_speed_kms, 4),
        tca_jd=tca_jd,
        radial_km=round(radial, 4),
        intrack_km=round(intrack, 4),
        crosstrack_km=round(cross, 4),
        pc=float(f"{geo['pc']:.3e}"),
        tle_age_days=round(max(abs(age_a), abs(age_b)), 2),
        hours_from_start=round((tca_jd - start_jd) * 24.0, 3),
        object_type=cand.object_type,
        pc_max=float(f"{geo['pc_max']:.3e}"),
        dilution=bool(geo["dilution"]),
        hbr_m=round(geo["hbr_km"] * 1000.0, 2),
        hbr_source=geo["hbr_source"],
        sigma_rtn_km=tuple(round(float(x), 4) for x in geo["sigma_rtn_km"]),
        encounter=None if plane is None else {
            "miss_km": [round(float(x), 5) for x in plane.miss],
            "cov_km2": [[round(float(x), 8) for x in row] for row in plane.cov],
            "k_star": round(float(geo.get("k_star", 1.0)), 4),
        },
    )


def vector_conjunction_screen(
    input_sat: SatRecord,
    candidates: List[SatRecord],
    ts=None,
    forecast_hours: float = 24.0,
    step_seconds: float = 60.0,
    threshold_km: float = 50.0,
    **kwargs,
) -> List[ConjunctionEvent]:
    """Backwards-compatible wrapper around :func:`screen_conjunctions`."""
    events, _ = screen_conjunctions(
        input_sat, candidates, forecast_hours=forecast_hours,
        step_seconds=step_seconds, threshold_km=threshold_km, **kwargs,
    )
    return events


# ---------------------------------------------------------------------------
# Tracks for plots and the 3D views
# ---------------------------------------------------------------------------
def _ecef_samples(r: np.ndarray, grid) -> np.ndarray:
    """TEME samples on *grid* -> Earth-fixed, each with its own time."""
    r_e, _ = teme_to_ecef(r, None, grid.jd_array(), grid.fr)
    return r_e


def encounter_track(sat_a: SatRecord, sat_b: SatRecord, tca: datetime,
                    span_minutes: float = 30.0, step_seconds: float = 10.0) -> Dict:
    """Both objects' positions (TEME and Earth-fixed) and their separation around a TCA."""
    from datetime import timedelta
    start = tca - timedelta(minutes=span_minutes)
    grid = utc_grid(start, 2 * span_minutes / 60.0, step_seconds)
    rec_a = satrec_from_lines(sat_a.line1, sat_a.line2)
    rec_b = satrec_from_lines(sat_b.line1, sat_b.line2)
    _, ra, _ = propagate_one(rec_a, grid)
    _, rb, _ = propagate_one(rec_b, grid)
    t_rel = (np.arange(grid.n) * step_seconds - span_minutes * 60.0)
    return {
        "frame": "TEME",
        "t_seconds": t_rel.round(1).tolist(),
        "primary_km": np.round(ra, 2).tolist(),
        "secondary_km": np.round(rb, 2).tolist(),
        "primary_ecef_km": np.round(_ecef_samples(ra, grid), 2).tolist(),
        "secondary_ecef_km": np.round(_ecef_samples(rb, grid), 2).tolist(),
        "distance_km": np.round(np.linalg.norm(rb - ra, axis=1), 4).tolist(),
    }


def orbit_track(sat: SatRecord, at: datetime, n_points: int = 180) -> Dict:
    """Display tracks around time *at* (Earth-fixed, km).

    ``inertial_ecef_km``: one revolution in the inertial frame, rotated into
    the Earth-fixed frame at *at* (the orbit as a ring around Earth).
    ``ground_ecef_km`` with ``ground_t_unix``: the Earth-relative path from
    one period before to one period after *at*.
    """
    from datetime import timedelta
    rec = satrec_from_lines(sat.line1, sat.line2)
    period_min = 1440.0 / max(sat.mean_motion_revday, 1e-6)
    step = period_min * 60.0 / n_points

    ring_grid = utc_grid(at, period_min / 60.0, step)
    _, r, _ = propagate_one(rec, ring_grid)
    jd0, fr0 = ring_grid.jd, ring_grid.fr[0]
    ring, _ = teme_to_ecef(r, None, jd0, fr0)

    g_start = at - timedelta(minutes=period_min)
    g_grid = utc_grid(g_start, 2 * period_min / 60.0, step)
    err, rg, _ = propagate_one(rec, g_grid)
    ground = _ecef_samples(rg, g_grid)
    ok = np.asarray(err) == 0
    t0 = g_start.timestamp()
    return {
        "frame": "ECEF",
        "period_minutes": round(period_min, 2),
        "at_unix": at.timestamp(),
        "inertial_ecef_km": np.round(ring, 1).tolist(),
        # JSON has no NaN: failed samples become null
        "ground_ecef_km": [row if good else None
                           for row, good in zip(np.round(ground, 1).tolist(), ok)],
        "ground_t_unix": [round(t0 + k * step, 2) for k in range(g_grid.n)],
    }
