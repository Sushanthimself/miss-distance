"""
src/breakup.py
What a collision would leave behind: the NASA Standard Breakup Model
(Johnson, Krisko, Liou & Anz-Meador 2001, "NASA's new breakup model of
EVOLVE 4.0", Adv. Space Res. 28(9); collision branch).

1.  Severity. The projectile (lighter object) brings E = ½·m_p·v² to the
    target. Above 40 J per gram of target the collision is *catastrophic*:
    both objects are shattered.
2.  How many pieces. The number of fragments larger than a characteristic
    length Lc (m) is  N(>Lc) = 0.1·M^0.75·Lc^−1.71,  with M = m_t + m_p
    (kg) for a catastrophic collision, otherwise M = m_p·v² (v in km/s).
3.  Each piece. Area-to-mass ratio A/M from the model's size-dependent
    (bimodal above 11 cm) log-normal distributions, separate for spacecraft
    and rocket bodies; area from the model's A(Lc) fit; the velocity kick
    Δv from log10 Δv[m/s] ~ N(0.9·log10(A/M) + 2.9, 0.4), in a random
    direction.
4.  Where they go. Each fragment starts at its parent's position with the
    parent's velocity plus its kick; its orbit follows from that state, and
    its lifetime from the drag model in src/reentry.py with Cd·A/M = 2.2·A/M.

Validation: Iridium 33 (560 kg) and Cosmos 2251 (900 kg) at 11.7 km/s give
N(>10 cm) ≈ 1,200 (tests/test_breakup.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

MU_KM = 398600.4418
R_E_KM = 6378.137
J2 = 1.08262668e-3
CATASTROPHIC_J_PER_G = 40.0
DRAG_CD = 2.2
REENTRY_PERIGEE_KM = 100.0         # perigee below this: down within a revolution


# ---------------------------------------------------------------------------
# Severity and fragment counts
# ---------------------------------------------------------------------------
def energy_to_mass_j_per_g(m_target: float, m_projectile: float, v_kms: float) -> float:
    """Projectile kinetic energy per gram of target."""
    return 0.5 * m_projectile * (v_kms * 1000.0) ** 2 / (m_target * 1000.0)


def fragment_mass_parameter(m_a: float, m_b: float, v_kms: float):
    """(M in kg, catastrophic?, target mass, projectile mass) for N(Lc)."""
    m_t, m_p = max(m_a, m_b), min(m_a, m_b)
    catastrophic = energy_to_mass_j_per_g(m_t, m_p, v_kms) >= CATASTROPHIC_J_PER_G
    M = m_t + m_p if catastrophic else m_p * v_kms ** 2
    return M, catastrophic, m_t, m_p


def n_larger_than(lc_m, M: float):
    """Cumulative number of fragments larger than *lc_m* metres."""
    return 0.1 * M ** 0.75 * np.asarray(lc_m, dtype=float) ** -1.71


def area_m2(lc_m):
    """Average cross-sectional area of a fragment of size Lc (m²)."""
    lc = np.asarray(lc_m, dtype=float)
    return np.where(lc < 0.00167, 0.540424 * lc ** 2, 0.556945 * lc ** 2.0047077)


# ---------------------------------------------------------------------------
# Area-to-mass distribution, χ = log10(A/M [m²/kg]), λ = log10(Lc [m])
# ---------------------------------------------------------------------------
def _ramp(lam, lo, hi, y_lo, y_hi):
    """Piecewise linear: y_lo below lo, y_hi above hi, linear between."""
    t = np.clip((np.asarray(lam, dtype=float) - lo) / (hi - lo), 0.0, 1.0)
    return y_lo + t * (y_hi - y_lo)


def am_params_large(lam, kind: str):
    """Bimodal parameters (α, μ1, σ1, μ2, σ2) for Lc > 11 cm."""
    lam = np.asarray(lam, dtype=float)
    if kind == "rb":
        alpha = _ramp(lam, -1.4, 0.0, 1.0, 0.5)
        mu1 = _ramp(lam, -0.5, 0.0, -0.45, -0.9)
        sig1 = np.full_like(lam, 0.55)
        mu2 = np.full_like(lam, -0.9)
        sig2 = _ramp(lam, -1.0, 0.1, 0.28, 0.1)
    else:
        alpha = _ramp(lam, -1.95, 0.55, 0.0, 1.0)
        mu1 = _ramp(lam, -1.1, 0.0, -0.6, -0.95)
        sig1 = _ramp(lam, -1.3, -0.3, 0.1, 0.3)
        mu2 = _ramp(lam, -0.7, -0.1, -1.2, -2.0)
        sig2 = _ramp(lam, -0.5, -0.3, 0.5, 0.3)
    return alpha, mu1, sig1, mu2, sig2


def am_params_small(lam):
    """Normal parameters (μ, σ) for Lc < 8 cm (both object types)."""
    lam = np.asarray(lam, dtype=float)
    mu = _ramp(lam, -1.75, -1.25, -0.3, -1.0)
    sig = np.where(lam <= -3.5, 0.2, 0.2 + 0.1333 * (lam + 3.5))
    return mu, sig


def sample_chi(lc_m, kind: str, rng: np.random.Generator) -> np.ndarray:
    """Draw log10(A/M) for fragments of the given sizes."""
    lam = np.log10(np.asarray(lc_m, dtype=float))
    n = lam.size
    alpha, mu1, s1, mu2, s2 = am_params_large(lam, kind)
    first = rng.random(n) < alpha
    large = np.where(first, rng.normal(mu1, s1), rng.normal(mu2, s2))
    mu, sig = am_params_small(lam)
    small = rng.normal(mu, sig)
    # 8-11 cm: bridge, the share drawn from the large-fragment law grows with size
    lo, hi = math.log10(0.08), math.log10(0.11)
    p_large = np.clip((lam - lo) / (hi - lo), 0.0, 1.0)
    return np.where(rng.random(n) < p_large, large, small)


def sample_dv_ms(chi: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Ejection speed (m/s) for collision fragments."""
    return 10.0 ** rng.normal(0.9 * chi + 2.9, 0.4)


def sample_lengths(n: int, lc_min: float, lc_max: float, rng: np.random.Generator) -> np.ndarray:
    """Sizes from the N(>Lc) ∝ Lc^−1.71 power law, truncated to [lc_min, lc_max]."""
    u = rng.random(n)
    tail = (lc_min / lc_max) ** 1.71
    return lc_min * (1.0 - u * (1.0 - tail)) ** (-1.0 / 1.71)


# ---------------------------------------------------------------------------
# Orbits
# ---------------------------------------------------------------------------
def state_to_elements(r: np.ndarray, v: np.ndarray) -> Dict[str, np.ndarray]:
    """Osculating Keplerian elements of N states (TEME, km and km/s).

    Returns a (km), e, i, raan, argp, mean anomaly (rad). Unbound states get
    a = nan.
    """
    r, v = np.atleast_2d(r).astype(float), np.atleast_2d(v).astype(float)
    rn = np.linalg.norm(r, axis=1)
    vn2 = np.einsum("ij,ij->i", v, v)
    h = np.cross(r, v)
    hn = np.linalg.norm(h, axis=1)
    k = np.array([0.0, 0.0, 1.0])
    node = np.cross(k, h)
    nn = np.linalg.norm(node, axis=1)
    rv = np.einsum("ij,ij->i", r, v)
    evec = ((vn2 - MU_KM / rn)[:, None] * r - rv[:, None] * v) / MU_KM
    e = np.linalg.norm(evec, axis=1)
    energy = 0.5 * vn2 - MU_KM / rn
    with np.errstate(divide="ignore", invalid="ignore"):
        a = np.where(energy < 0, -MU_KM / (2 * energy), np.nan)
        inc = np.arccos(np.clip(h[:, 2] / hn, -1, 1))
        raan = np.where(nn > 1e-9, np.arctan2(node[:, 1], node[:, 0]), 0.0) % (2 * np.pi)
        # argument of perigee and true anomaly (circular orbits: measured from the node)
        nunit = np.where(nn[:, None] > 1e-9, node / np.maximum(nn, 1e-12)[:, None], [1.0, 0.0, 0.0])
        eunit = np.where(e[:, None] > 1e-9, evec / np.maximum(e, 1e-12)[:, None], nunit)
        argp = np.arctan2(np.einsum("ij,ij->i", np.cross(nunit, eunit), h / hn[:, None]),
                          np.einsum("ij,ij->i", nunit, eunit)) % (2 * np.pi)
        nu = np.arctan2(np.einsum("ij,ij->i", np.cross(eunit, r), h / hn[:, None]),
                        np.einsum("ij,ij->i", eunit, r)) % (2 * np.pi)
        ec = np.minimum(e, 0.999999)
        E = 2 * np.arctan2(np.sqrt(1 - ec) * np.sin(nu / 2), np.sqrt(1 + ec) * np.cos(nu / 2))
        M = (E - ec * np.sin(E)) % (2 * np.pi)
    return {"a": a, "e": e, "i": inc, "raan": raan, "argp": argp, "M": M}


def j2_rates(a_km, e, inc):
    """Secular J2 drift of RAAN, argument of perigee and mean anomaly (rad/s)."""
    a, e, inc = (np.asarray(x, dtype=float) for x in (a_km, e, inc))
    n = np.sqrt(MU_KM / a ** 3)
    p = a * (1 - e * e)
    k = 1.5 * J2 * (R_E_KM / p) ** 2 * n
    c = np.cos(inc)
    return -k * c, 0.5 * k * (5 * c * c - 1), n + 0.5 * k * np.sqrt(1 - e * e) * (3 * c * c - 1)


# ---------------------------------------------------------------------------
# The whole event
# ---------------------------------------------------------------------------
@dataclass
class Parent:
    name: str
    mass_kg: float
    kind: str                 # "sc" spacecraft or "rb" rocket body
    r: np.ndarray             # TEME km at the collision
    v: np.ndarray             # TEME km/s


@dataclass
class BreakupResult:
    impact_speed_kms: float
    energy_j_per_g: float
    catastrophic: bool
    mass_parameter_kg: float
    counts: Dict[str, float]              # fragments larger than 10 cm, 1 cm, 1 mm
    represented: int                      # sampled fragments ≥ lc_min
    weight: float                         # real fragments per sampled one
    fragments: Dict[str, np.ndarray] = field(default_factory=dict)


def simulate_collision(a: Parent, b: Parent, lc_min: float = 0.1, lc_max: float = 2.0,
                       max_fragments: int = 2500, seed: int = 0) -> BreakupResult:
    """Sample the fragments of a collision between *a* and *b*.

    At most *max_fragments* are sampled; each then stands for ``weight``
    real fragments. Sizes are capped at *lc_max* (the largest pieces of a
    satellite-sized breakup are around a metre or two).
    """
    rng = np.random.default_rng(seed)
    v_imp = float(np.linalg.norm(np.asarray(b.v) - np.asarray(a.v)))
    M, catastrophic, m_t, m_p = fragment_mass_parameter(a.mass_kg, b.mass_kg, v_imp)
    counts = {">10cm": float(n_larger_than(0.1, M)), ">1cm": float(n_larger_than(0.01, M)),
              ">1mm": float(n_larger_than(0.001, M))}
    n_real = float(n_larger_than(lc_min, M))
    n = int(max(1, min(max_fragments, round(n_real))))

    lc = sample_lengths(n, lc_min, max(lc_max, lc_min * 1.01), rng)
    # Parent by mass share (catastrophic: both shatter; otherwise the
    # ejecta are split the same way, which only matters for the start velocity)
    parent = (rng.random(n) >= a.mass_kg / (a.mass_kg + b.mass_kg)).astype(int)
    chi = np.empty(n)
    for idx, par in ((0, a), (1, b)):
        sel = parent == idx
        if sel.any():
            chi[sel] = sample_chi(lc[sel], par.kind, rng)
    am = 10.0 ** chi
    dv = sample_dv_ms(chi, rng) / 1000.0                         # km/s
    direction = rng.normal(size=(n, 3))
    direction /= np.linalg.norm(direction, axis=1)[:, None]
    r0 = np.where(parent[:, None] == 0, a.r, b.r)
    v0 = np.where(parent[:, None] == 0, a.v, b.v) + dv[:, None] * direction
    el = state_to_elements(r0, v0)
    frag = {"lc_m": lc, "am_m2kg": am, "dv_ms": dv * 1000.0, "parent": parent, **el}
    return BreakupResult(
        impact_speed_kms=v_imp,
        energy_j_per_g=energy_to_mass_j_per_g(m_t, m_p, v_imp),
        catastrophic=catastrophic,
        mass_parameter_kg=M,
        counts=counts,
        represented=n,
        weight=n_real / n,
        fragments=frag,
    )


def fragment_fates(res: BreakupResult, lifetimes_days: Optional[np.ndarray]) -> Dict[str, float]:
    """Share of the ≥ lc_min fragments by fate, scaled to real numbers."""
    f = res.fragments
    a, e = f["a"], f["e"]
    perigee = a * (1 - e) - R_E_KM
    escaped = ~np.isfinite(a) | (e >= 1)
    immediate = ~escaped & (perigee < REENTRY_PERIGEE_KM)
    life = np.full(len(a), np.inf) if lifetimes_days is None else np.asarray(lifetimes_days, dtype=float)
    rest = ~escaped & ~immediate
    within_year = rest & (life <= 365.25)
    within_25 = rest & (life > 365.25) & (life <= 25 * 365.25)
    longer = rest & (life > 25 * 365.25)
    w = res.weight
    return {
        "escaped": float(escaped.sum() * w),
        "reentered_at_once": float(immediate.sum() * w),
        "within_1_year": float(within_year.sum() * w),
        "within_25_years": float(within_25.sum() * w),
        "beyond_25_years": float(longer.sum() * w),
    }


def gabbard_points(res: BreakupResult) -> List[List[float]]:
    """[period min, perigee km, apogee km] per sampled bound fragment."""
    f = res.fragments
    ok = np.isfinite(f["a"]) & (f["e"] < 1)
    a, e = f["a"][ok], f["e"][ok]
    period = 2 * np.pi * np.sqrt(a ** 3 / MU_KM) / 60.0
    return np.round(np.column_stack([period, a * (1 - e) - R_E_KM, a * (1 + e) - R_E_KM]), 2).tolist()
