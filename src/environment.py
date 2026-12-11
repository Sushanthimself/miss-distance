"""
src/environment.py
The orbital debris environment of the catalog: how crowded each altitude is
and how often catalogued objects there should hit each other.

1.  Time in each altitude shell, per object, from Kepler's equation. Below
    radius r an orbit (semi-major axis a, eccentricity e) spends the
    fraction F(r) = M(E)/π of its time, with cos E = (1 − r/a)/e and
    M = E − e·sin E; F is 0 at perigee and 1 at apogee. A circular orbit
    spends all its time in one shell.

2.  Spatial density S of a shell = Σ time fractions / shell volume
    (objects per km³), by object type. Orbits are spread evenly over the
    shell (no latitude structure), the usual shell-average assumption.

3.  Collision rate from kinetic gas theory (e.g. Kessler 1981; Klinkrad,
    Space Debris, ch. 4): a shell of volume V holding N objects sees
        Γ = ½ · N²/V · σ̄ · v̄_rel     collisions per second,
    with σ̄ = π·E[(r_i + r_j)²] the mean collision cross-section (object radii
    from src/objects.py) and v̄_rel the mean relative speed. Two circular
    orbits of speed v whose planes cross at angle γ meet at
    v_rel = 2·v·sin(γ/2), with cos γ = cos i₁·cos i₂ + sin i₁·sin i₂·cos ΔΩ;
    v̄_rel averages that over the shell's inclination mix and a uniform ΔΩ
    (the node lines drift apart with J2, so all are equally likely).

4.  The background collision rate of one object: Σ over shells of
    (its time fraction) × S(others) × v̄_rel(its inclination vs theirs) ×
    π·E[(r + r_j)²].

Kinetic theory treats the objects as a gas. That fails for the large
constellations: their satellites fly in phased planes and dodge each other,
and the debris, with thrusters. So the headline rate counts only pairs of
objects that cannot steer (anything outside the MANOEUVRING constellations:
debris, rocket bodies, dead or propulsion-less satellites), the collisions
nobody can prevent; all pairs together are reported as "if nobody
manoeuvred". Objects are
spheres of the hard-body radius used for conjunctions (src/objects.py),
which over-states the cross-section of flat solar arrays.

Only catalogued objects (roughly > 10 cm in LEO) count: the many smaller
fragments that can still disable a satellite are not in the catalog.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Sequence

import numpy as np

from src import objects
from src.constellations import constellation_of

MU_KM = 398600.4418
R_E_KM = 6378.137
SECONDS_PER_YEAR = 365.25 * 86400.0
TYPES = ("PAYLOAD", "ROCKET_BODY", "DEBRIS", "UNKNOWN")

LEO_EDGES_KM = np.arange(200.0, 2000.0 + 1e-9, 20.0)
INCL_EDGES_DEG = np.arange(0.0, 180.0 + 1e-9, 10.0)
_N_NODE = 72                                   # ΔΩ samples for the relative-speed average
# Constellations whose satellites hold their slots and avoid collisions with thrusters
MANOEUVRING = {"starlink", "oneweb", "kuiper", "qianfan", "guowang", "rassvet", "o3b", "iridium",
               "globalstar", "sda"}


def manoeuvring(sat) -> bool:
    return constellation_of(sat.name, sat.object_type) in MANOEUVRING


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------
def fraction_below(r_km, a_km, e) -> np.ndarray:
    """Fraction of an orbit's time spent below radius *r_km* (broadcasts)."""
    r, a, e = np.broadcast_arrays(*(np.asarray(x, dtype=float) for x in (r_km, a_km, e)))
    q, Q = a * (1 - e), a * (1 + e)
    out = np.where(r >= Q, 1.0, 0.0)
    inside = (r > q) & (r < Q) & (e > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        cos_e = np.clip((1 - r / a) / np.where(e > 0, e, 1.0), -1.0, 1.0)
    E = np.arccos(cos_e)
    return np.where(inside, (E - e * np.sin(E)) / math.pi, out)


def shell_fractions(a_km, e, edges_km) -> np.ndarray:
    """(n objects, n shells) time fractions for altitude shells *edges_km*."""
    a = np.asarray(a_km, dtype=float)[:, None]
    ecc = np.asarray(e, dtype=float)[:, None]
    F = fraction_below(R_E_KM + np.asarray(edges_km, dtype=float)[None, :], a, ecc)
    frac = np.diff(F, axis=1)
    # Circular (or nearly) orbits: F jumps from 0 to 1 at one radius, handled above,
    # except an exactly circular orbit sitting on an edge; clean up rounding.
    return np.clip(frac, 0.0, 1.0)


def shell_volumes_km3(edges_km) -> np.ndarray:
    r = R_E_KM + np.asarray(edges_km, dtype=float)
    return 4.0 / 3.0 * math.pi * np.diff(r ** 3)


def crossing_speed_table(incl_edges_deg=INCL_EDGES_DEG, n_node: int = _N_NODE) -> np.ndarray:
    """Mean of 2·sin(γ/2) between orbits in each pair of inclination bins,
    over a uniform node difference: multiply by v for the relative speed."""
    mid = np.radians((incl_edges_deg[1:] + incl_edges_deg[:-1]) / 2)
    dnode = (np.arange(n_node) + 0.5) * 2 * math.pi / n_node
    c1, c2 = np.cos(mid)[:, None, None], np.cos(mid)[None, :, None]
    s1, s2 = np.sin(mid)[:, None, None], np.sin(mid)[None, :, None]
    cos_g = c1 * c2 + s1 * s2 * np.cos(dnode)[None, None, :]
    return np.sqrt(np.clip(2.0 * (1.0 - cos_g), 0.0, 4.0)).mean(axis=2)


_SPEED_TABLE = crossing_speed_table()


def incl_bin(incl_deg) -> np.ndarray:
    return np.clip(np.digitize(incl_deg, INCL_EDGES_DEG) - 1, 0, len(INCL_EDGES_DEG) - 2)


# ---------------------------------------------------------------------------
# The environment
# ---------------------------------------------------------------------------
@dataclass
class ShellStats:
    """Time-weighted sums over a set of objects, per shell."""
    n: np.ndarray            # objects
    r1: np.ndarray           # Σ f·radius (m)
    r2: np.ndarray           # Σ f·radius² (m²)
    hist: np.ndarray         # (shell, inclination bin) Σ f

    @classmethod
    def of(cls, frac: np.ndarray, radius: np.ndarray, bins: np.ndarray, n_shells: int) -> "ShellStats":
        nb = len(INCL_EDGES_DEG) - 1
        hist = np.zeros((n_shells, nb))
        for b in range(nb):
            sel = bins == b
            if sel.any():
                hist[:, b] = frac[sel].sum(axis=0)
        return cls(frac.sum(axis=0), (frac * radius[:, None]).sum(axis=0),
                   (frac * radius[:, None] ** 2).sum(axis=0), hist)

    def minus(self, f: np.ndarray, radius: float, b: int) -> "ShellStats":
        hist = self.hist.copy()
        hist[:, b] -= f
        return ShellStats(np.maximum(self.n - f, 0.0), np.maximum(self.r1 - f * radius, 0.0),
                          np.maximum(self.r2 - f * radius ** 2, 0.0), np.maximum(hist, 0.0))

    def mean_radii(self):
        with np.errstate(invalid="ignore", divide="ignore"):
            return (np.where(self.n > 0, self.r1 / self.n, 0.0), np.where(self.n > 0, self.r2 / self.n, 0.0))

    def rate_within(self, volume: np.ndarray, v_circ: np.ndarray) -> np.ndarray:
        """Collisions per year among these objects, per shell."""
        with np.errstate(invalid="ignore", divide="ignore"):
            pair = (np.einsum("sa,ab->sb", self.hist, _SPEED_TABLE) * self.hist).sum(axis=1)
            v_rel = np.where(self.n > 0, pair / self.n ** 2, 0.0) * v_circ
        m1, m2 = self.mean_radii()
        sigma_km2 = math.pi * (2 * m2 + 2 * m1 ** 2) * 1e-6              # π·E[(r_i + r_j)²]
        return 0.5 * self.n ** 2 / volume * sigma_km2 * v_rel * SECONDS_PER_YEAR

    def v_rel(self, v_circ: np.ndarray) -> np.ndarray:
        with np.errstate(invalid="ignore", divide="ignore"):
            pair = (np.einsum("sa,ab->sb", self.hist, _SPEED_TABLE) * self.hist).sum(axis=1)
            return np.where(self.n > 0, pair / self.n ** 2, 0.0) * v_circ


@dataclass
class Environment:
    edges_km: np.ndarray
    volume_km3: np.ndarray
    counts: Dict[str, np.ndarray]          # time-averaged objects per shell, by type
    every: ShellStats                      # all catalogued objects
    free: ShellStats                       # everything but the steered constellations
    v_circ_kms: np.ndarray
    rate_per_year: np.ndarray              # expected collisions per year per shell between objects that cannot steer
    rate_all_per_year: np.ndarray          # ... if nobody manoeuvred
    n_objects: int
    regimes: Dict[str, int]

    @property
    def total(self) -> np.ndarray:
        return self.every.n

    @property
    def total_rate_per_year(self) -> float:
        return float(self.rate_per_year.sum())

    def object_rate_per_year(self, a_km: float, e: float, incl_deg: float, radius_m: float,
                             steered: bool = False, in_catalog: bool = True) -> float:
        """Expected collisions per year of one object with the objects that
        cannot steer out of its way; *in_catalog* removes the object itself
        from the shells it occupies."""
        f = shell_fractions([a_km], [e], self.edges_km)[0]
        if not f.any():
            return 0.0
        b = int(incl_bin(incl_deg))
        others = self.free
        if in_catalog and not steered:
            others = others.minus(f, radius_m, b)
        m1, m2 = others.mean_radii()
        with np.errstate(invalid="ignore", divide="ignore"):
            speed = np.where(others.n > 0, (others.hist * _SPEED_TABLE[b]).sum(axis=1) / np.where(others.n > 0, others.n, 1.0), 0.0)
        sigma_km2 = math.pi * (radius_m ** 2 + 2 * radius_m * m1 + m2) * 1e-6
        return float(np.sum(f * others.n / self.volume_km3 * speed * self.v_circ_kms * sigma_km2) * SECONDS_PER_YEAR)

    def as_dict(self) -> dict:
        mid = (self.edges_km[1:] + self.edges_km[:-1]) / 2
        dens = self.total / self.volume_km3
        peak, busiest = int(np.argmax(dens)), int(np.argmax(self.rate_per_year))
        g = lambda x: float(f"{x:.4g}")                      # noqa: E731
        total = self.total_rate_per_year
        return {
            "edges_km": self.edges_km.round(1).tolist(),
            "mid_km": mid.round(1).tolist(),
            "density_per_km3": {t: [g(x) for x in self.counts[t] / self.volume_km3] for t in TYPES},
            "total_density_per_km3": [g(x) for x in dens],
            "objects": {t: self.counts[t].round(2).tolist() for t in TYPES},
            "steered_objects": (self.every.n - self.free.n).round(2).tolist(),
            "v_rel_kms": self.every.v_rel(self.v_circ_kms).round(2).tolist(),
            "collisions_per_year": [g(x) for x in self.rate_per_year],
            "collisions_per_year_unmanaged": [g(x) for x in self.rate_all_per_year],
            "total_collisions_per_year": g(total),
            "total_collisions_per_year_unmanaged": g(float(self.rate_all_per_year.sum())),
            "mean_years_between_collisions": g(1 / total) if total > 0 else None,
            "peak_density_km": float(mid[peak]),
            "peak_rate_km": float(mid[busiest]),
            "objects_in_range": int(round(float(self.total.sum()))),
            "n_objects": self.n_objects,
            "regimes": self.regimes,
            "steered_constellations": sorted(MANOEUVRING),
        }


def _regime(perigee: float, apogee: float) -> str:
    if apogee < 2000:
        return "LEO"
    if perigee < 2000:
        return "HEO" if apogee > 30000 else "LEO-MEO"
    if 35286 <= perigee and apogee <= 36286:
        return "GEO"
    return "MEO" if apogee < 30000 else "HEO/GEO region"


def build(catalog: Sequence, edges_km=LEO_EDGES_KM) -> Environment:
    """The environment of a list of TLE records (semi_major_axis_km,
    eccentricity, inclination_deg, perigee_km, apogee_km, object_type, name)."""
    edges = np.asarray(edges_km, dtype=float)
    n_shells = len(edges) - 1
    a = np.array([s.semi_major_axis_km for s in catalog], dtype=float)
    e = np.clip(np.array([s.eccentricity for s in catalog], dtype=float), 0.0, 0.999)
    inc = np.array([s.inclination_deg for s in catalog], dtype=float)
    types = np.array([s.object_type if s.object_type in TYPES else "UNKNOWN" for s in catalog])
    radius = np.array([objects.size_m(s)[0] for s in catalog], dtype=float)
    steered = np.array([manoeuvring(s) for s in catalog], dtype=bool)
    bins = incl_bin(inc)

    frac = shell_fractions(a, e, edges) if len(catalog) else np.zeros((0, n_shells))
    volume = shell_volumes_km3(edges)
    counts = {t: frac[types == t].sum(axis=0) for t in TYPES}
    every = ShellStats.of(frac, radius, bins, n_shells)
    free = ShellStats.of(frac[~steered], radius[~steered], bins[~steered], n_shells)

    v_circ = np.sqrt(MU_KM / (R_E_KM + (edges[1:] + edges[:-1]) / 2))
    rate_all = every.rate_within(volume, v_circ)
    rate = free.rate_within(volume, v_circ)

    regimes: Dict[str, int] = {}
    for s in catalog:
        k = _regime(s.perigee_km, s.apogee_km)
        regimes[k] = regimes.get(k, 0) + 1
    return Environment(edges, volume, counts, every, free, v_circ, rate, rate_all, len(catalog), regimes)


def object_rate(env: Environment, sat) -> dict:
    """Background collision rate of one TLE record, for the details panel."""
    radius, source = objects.size_m(sat)
    steered = manoeuvring(sat)
    rate = env.object_rate_per_year(sat.semi_major_axis_km, min(sat.eccentricity, 0.999),
                                    sat.inclination_deg, radius, steered=steered)
    in_range = env.edges_km[0] <= sat.perigee_km <= env.edges_km[-1] or \
        env.edges_km[0] <= sat.apogee_km <= env.edges_km[-1]
    return {
        "collisions_per_year": float(f"{rate:.4g}"),
        "one_in_years": float(f"{1 / rate:.4g}") if rate > 0 else None,
        "radius_m": radius,
        "radius_source": source,
        "steered": steered,
        "covered": bool(in_range),
    }


__all__ = ["Environment", "ShellStats", "build", "manoeuvring", "object_rate", "fraction_below", "shell_fractions",
           "shell_volumes_km3", "crossing_speed_table", "LEO_EDGES_KM"]
