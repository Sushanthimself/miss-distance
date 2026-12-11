"""
src/maneuver.py
Collision-avoidance manoeuvre planning: the smallest velocity change that
turns a close approach into a safe one.

Model (linear, two-body):

1.  Burn time. The primary fires an impulse Δv (in its own radial /
    in-track / cross-track frame) a lead time τ before TCA, from its SGP4
    state at that time.
2.  Sensitivity. Over τ the burn moves the primary at TCA by
    δr = Φ_rv(τ)·Δv, where Φ_rv = ∂r(t+τ)/∂v(t) is the position-velocity
    block of the two-body state-transition matrix. It is built by central
    finite differences of an exact Kepler propagation (universal variables),
    so it holds for any orbit shape and lead time.
3.  Encounter plane. Only the part of δr perpendicular to the relative
    velocity matters (an along-velocity shift only moves TCA), so the miss
    vector m moves to m + G·Δv with G = −P·Φ_rv·Mᵀ (P projects onto the
    encounter plane, M is the RTN basis at the burn).
4.  Smallest burn. A target is a boundary in the encounter plane: a circle
    |m'| = D for a miss distance, or the ellipse m'ᵀC⁻¹m' = d² on which the
    small-body Pc equals the target. Reaching a point d needs at least
    |Δv| = √((d−m)ᵀ(GGᵀ)⁻¹(d−m)), with Δv = Gᵀ(GGᵀ)⁻¹(d−m). The cheapest
    boundary point is found by sampling the boundary and refining.

Limits: the sensitivity ignores J2 and drag over τ, the burn is impulsive,
and the new orbit is not re-screened against the rest of the catalog.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from src.conjunction_math import pc_2d, rtn_basis

MU_KM = 398600.4418           # km^3/s^2
G0 = 9.80665                  # m/s^2


# ---------------------------------------------------------------------------
# Two-body propagation (universal variables)
# ---------------------------------------------------------------------------
def _stumpff(z: float) -> Tuple[float, float]:
    """Stumpff functions C(z), S(z)."""
    if z > 1e-8:
        sz = math.sqrt(z)
        return (1.0 - math.cos(sz)) / z, (sz - math.sin(sz)) / (sz ** 3)
    if z < -1e-8:
        sz = math.sqrt(-z)
        return (math.cosh(sz) - 1.0) / (-z), (math.sinh(sz) - sz) / (sz ** 3)
    return 0.5 - z / 24.0, 1.0 / 6.0 - z / 120.0


def kepler_propagate(r0: np.ndarray, v0: np.ndarray, dt: float, mu: float = MU_KM) -> Tuple[np.ndarray, np.ndarray]:
    """Exact two-body state after *dt* seconds (Curtis, algorithm 3.4)."""
    r0 = np.asarray(r0, dtype=float)
    v0 = np.asarray(v0, dtype=float)
    r0n = float(np.linalg.norm(r0))
    vr0 = float(np.dot(r0, v0)) / r0n
    alpha = 2.0 / r0n - float(np.dot(v0, v0)) / mu
    smu = math.sqrt(mu)

    chi = smu * abs(alpha) * dt if alpha > 1e-12 else smu * dt / r0n
    for _ in range(60):
        z = alpha * chi * chi
        C, S = _stumpff(z)
        F = (r0n * vr0 / smu) * chi * chi * C + (1.0 - alpha * r0n) * chi ** 3 * S + r0n * chi - smu * dt
        dF = (r0n * vr0 / smu) * chi * (1.0 - z * S) + (1.0 - alpha * r0n) * chi * chi * C + r0n
        step = F / dF
        chi -= step
        if abs(step) < 1e-12 * max(1.0, abs(chi)):
            break

    z = alpha * chi * chi
    C, S = _stumpff(z)
    f = 1.0 - chi * chi / r0n * C
    g = dt - chi ** 3 / smu * S
    r = f * r0 + g * v0
    rn = float(np.linalg.norm(r))
    fdot = smu / (rn * r0n) * (z * S - 1.0) * chi
    gdot = 1.0 - chi * chi / rn * C
    return r, fdot * r0 + gdot * v0


def position_sensitivity(r0: np.ndarray, v0: np.ndarray, tau: float, h: float = 1e-5) -> np.ndarray:
    """Φ_rv = ∂r(τ)/∂v(0) (s), by central differences of the Kepler solution."""
    phi = np.zeros((3, 3))
    for j in range(3):
        dv = np.zeros(3)
        dv[j] = h
        rp, _ = kepler_propagate(r0, v0 + dv, tau)
        rm, _ = kepler_propagate(r0, v0 - dv, tau)
        phi[:, j] = (rp - rm) / (2.0 * h)
    return phi


# ---------------------------------------------------------------------------
# Smallest burn to a target boundary
# ---------------------------------------------------------------------------
@dataclass
class Target:
    """Either a miss distance (km) or a probability of collision."""
    miss_km: Optional[float] = None
    pc: Optional[float] = None

    def describe(self) -> str:
        return f"miss ≥ {self.miss_km:g} km" if self.miss_km is not None else f"Pc ≤ {self.pc:.0e}"


def pc_ellipse_radius2(cov2: np.ndarray, hbr_km: float, pc_target: float) -> float:
    """Mahalanobis radius² d² where the small-body Pc equals *pc_target*:
    Pc ≈ HBR²/(2·√det C)·exp(−d²/2). ≤ 0 means no miss can reach the target
    (Pc is already below it everywhere)."""
    det = float(np.linalg.det(cov2))
    if det <= 0 or hbr_km <= 0:
        return 0.0
    return 2.0 * math.log(hbr_km ** 2 / (2.0 * math.sqrt(det) * pc_target))


def _boundary(target: Target, cov2: np.ndarray, hbr_km: float):
    """Function θ -> boundary point, and an 'already safe' test for a miss vector."""
    if target.miss_km is not None:
        D = float(target.miss_km)
        return (lambda th: D * np.array([math.cos(th), math.sin(th)]),
                lambda m: float(np.linalg.norm(m)) >= D)
    d2 = pc_ellipse_radius2(cov2, hbr_km, float(target.pc))
    if d2 <= 0:
        return None, lambda m: True
    L = np.linalg.cholesky(cov2)
    Cinv = np.linalg.inv(cov2)
    dm = math.sqrt(d2)
    return (lambda th: L @ (dm * np.array([math.cos(th), math.sin(th)])),
            lambda m: float(m @ Cinv @ m) >= d2)


def _rank1_solution(G: np.ndarray, miss: np.ndarray, target: Target, cov2: np.ndarray, hbr_km: float):
    """When the burn can only move the miss along one line (e.g. whole orbits
    of lead time), solve for the nearer crossing of the boundary."""
    U, S, Vt = np.linalg.svd(G)
    u, sig, v = U[:, 0], S[0], Vt[0]
    if target.miss_km is not None:
        Q, rhs = np.eye(2), float(target.miss_km) ** 2
    else:
        Q, rhs = np.linalg.inv(cov2), pc_ellipse_radius2(cov2, hbr_km, float(target.pc))
    # (m + s·u)ᵀQ(m + s·u) = rhs
    a, b, c = float(u @ Q @ u), 2.0 * float(miss @ Q @ u), float(miss @ Q @ miss) - rhs
    disc = b * b - 4 * a * c
    if a <= 0 or disc < 0:
        return None
    roots = [(-b + sgn * math.sqrt(disc)) / (2 * a) for sgn in (1, -1)]
    s = min(roots, key=abs)
    return (s / sig) * v


def minimum_burn(G: np.ndarray, miss: np.ndarray, target: Target, cov2: np.ndarray,
                 hbr_km: float, n_samples: int = 720) -> np.ndarray:
    """Smallest Δv (km/s, RTN at the burn) that puts the encounter-plane miss
    vector on the target boundary. Zero if the target is already met."""
    miss = np.asarray(miss, dtype=float)
    point, safe = _boundary(target, cov2, hbr_km)
    if point is None or safe(miss):
        return np.zeros(3)
    S = np.linalg.svd(G, compute_uv=False)
    if S[0] <= 0:
        return np.full(3, np.nan)
    if S[1] < 1e-6 * S[0]:
        dv = _rank1_solution(G, miss, target, cov2, hbr_km)
        return dv if dv is not None else np.full(3, np.nan)

    A = np.linalg.inv(G @ G.T)

    def cost(th: float) -> float:
        d = point(th) - miss
        return float(d @ A @ d)

    ths = np.linspace(0.0, 2 * math.pi, n_samples, endpoint=False)
    costs = np.array([cost(t) for t in ths])
    k = int(np.argmin(costs))
    lo, hi = ths[k] - 2 * math.pi / n_samples, ths[k] + 2 * math.pi / n_samples
    g = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(60):
        c, d = hi - g * (hi - lo), lo + g * (hi - lo)
        if cost(c) <= cost(d):
            hi = d
        else:
            lo = c
    th = 0.5 * (lo + hi)
    return G.T @ A @ (point(th) - miss)


def direction_label(dv_rtn: np.ndarray) -> str:
    """Plain-language direction of a burn, by its largest component."""
    names = (("radially outward", "radially inward"), ("prograde", "retrograde"),
             ("cross-track (+N)", "cross-track (−N)"))
    i = int(np.argmax(np.abs(dv_rtn)))
    return names[i][0] if dv_rtn[i] >= 0 else names[i][1]


def propellant_kg(dv_ms: float, mass_kg: float, isp_s: float) -> float:
    """Rocket equation: propellant for a burn of *dv_ms* on a *mass_kg* spacecraft."""
    return mass_kg * (1.0 - math.exp(-dv_ms / (isp_s * G0)))


# ---------------------------------------------------------------------------
# Δv against lead time
# ---------------------------------------------------------------------------
def lead_times_s(max_lead_s: float, min_lead_s: float = 900.0, count: int = 48) -> np.ndarray:
    max_lead_s = max(float(max_lead_s), 60.0)
    lo = min(min_lead_s, max_lead_s / 2.0)
    return np.geomspace(lo, max_lead_s, count)


def avoidance_curve(states_before: Sequence[Tuple[float, np.ndarray, np.ndarray]],
                    P: np.ndarray, miss: np.ndarray, cov2: np.ndarray, hbr_km: float,
                    target: Target, mass_kg: float, isp_s: float) -> List[Dict]:
    """One point per lead time: the smallest burn and what it achieves.

    *states_before*: (τ seconds, r, v) of the primary τ before TCA (TEME).
    *P*, *miss*, *cov2*: the encounter plane at TCA.
    """
    out = []
    for tau, r0, v0 in states_before:
        r0, v0 = np.asarray(r0, dtype=float), np.asarray(v0, dtype=float)
        M = rtn_basis(r0, v0)                              # rows R, T, N
        G = -P @ position_sensitivity(r0, v0, tau) @ M.T   # 2x3: miss change per Δv_rtn
        dv = minimum_burn(G, miss, target, cov2, hbr_km)
        if not np.all(np.isfinite(dv)):
            continue
        new_miss = miss + G @ dv
        dv_ms = float(np.linalg.norm(dv)) * 1000.0
        out.append({
            "lead_s": float(tau),
            "dv_ms": dv_ms,
            "dv_rtn_ms": [float(x) * 1000.0 for x in dv],
            "direction": direction_label(dv) if dv_ms > 0 else "none needed",
            "miss_km": float(np.linalg.norm(new_miss)),
            "pc": pc_2d(new_miss, cov2, hbr_km),
            "propellant_kg": propellant_kg(dv_ms, mass_kg, isp_s),
        })
    return out


# ---------------------------------------------------------------------------
# One event, end to end
# ---------------------------------------------------------------------------
def plan_avoidance(sat_a, sat_b, tca, start, target: Target, cov_cfg: Dict,
                   isp_s: float = 220.0, max_lead_h: float = 72.0, mass_kg: Optional[float] = None) -> Dict:
    """Δv against lead time for the primary *sat_a* to clear *sat_b* at *tca*.

    Lead times run up to *max_lead_h* or back to *start* (the forecast start:
    a burn cannot happen before "now"), whichever is shorter.
    """
    from datetime import timedelta

    from src import objects
    from src.propagate import datetime_to_jd, satrec_from_lines
    from src.screening import approach_near, collision_geometry

    ap = approach_near(sat_a, sat_b, tca)
    if ap is None:
        raise ValueError("SGP4 cannot propagate both objects at this TCA")
    tca_jd = ap.jd + ap.fr
    geo = collision_geometry(sat_a, sat_b, ap.r_a, ap.v_a, ap.r_b, ap.v_b, tca_jd, cov_cfg)
    plane = geo["plane"]
    if plane is None:
        raise ValueError("The objects move together: there is no short encounter to plan for")

    max_lead_s = min(max_lead_h * 3600.0, (tca - start).total_seconds())
    if max_lead_s < 120.0:
        raise ValueError("TCA is less than two minutes after the forecast start: no time to plan a burn")
    if mass_kg is None:
        mass_kg, mass_src = objects.mass_kg(sat_a)
    else:
        mass_src = "given"

    rec = satrec_from_lines(sat_a.line1, sat_a.line2)
    states = []
    for tau in lead_times_s(max_lead_s):
        jd, fr = datetime_to_jd(tca - timedelta(seconds=float(tau)))
        err, r, v = rec.sgp4(jd, fr)
        if not err:
            states.append((float(tau), np.asarray(r), np.asarray(v)))
    curve = avoidance_curve(states, plane.P, plane.miss, plane.cov, geo["hbr_km"], target, mass_kg, isp_s)

    # Suggested point: 12 h ahead if the window allows, else the longest lead
    pick = None
    if curve:
        want = min(12 * 3600.0, curve[-1]["lead_s"])
        pick = int(np.argmin([abs(math.log(p["lead_s"] / want)) for p in curve]))
    return {
        "target": target.describe(),
        "current": {"miss_km": float(plane.miss[0]), "pc": geo["pc"], "pc_max": geo["pc_max"]},
        "hbr_m": geo["hbr_km"] * 1000.0,
        "mass_kg": mass_kg, "mass_source": mass_src, "isp_s": isp_s,
        "max_lead_s": max_lead_s,
        "curve": curve,
        "suggested": pick,
    }
