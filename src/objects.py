"""
src/objects.py
Physical size and mass estimates for catalogued objects.

TLEs carry neither, yet both matter: the hard-body radius sets the
probability of collision, and the masses set how much debris a collision
would make. Each estimate comes from the best of three sources, and says
which one it used:

  "family"   a known spacecraft or rocket-stage family, from published
             dimensions (radius = half the largest dimension, solar arrays
             included) and dry or typical on-orbit mass
  "RCS"      CelesTrak SATCAT radar cross-section: equivalent radius
             √(RCS/π). Radar sees small objects poorly, so this is a rough
             size, and is used for size only (mass for debris is then
             derived from the area, below)
  "default"  a typical value for the object type

Debris mass follows from its area with a typical area-to-mass ratio of
0.1 m²/kg (NASA standard breakup model, 10–50 cm fragments).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional, Tuple

from src import satcat

DEBRIS_AREA_TO_MASS = 0.1          # m²/kg


@dataclass(frozen=True)
class Family:
    label: str
    pattern: str                   # regex on the upper-case name
    types: Tuple[str, ...]         # object types it applies to
    radius_m: float
    mass_kg: float


_P = ("PAYLOAD", "UNKNOWN")
_R = ("ROCKET_BODY",)

# Order matters: the first match wins.
FAMILIES = [
    # Crewed stations and large observatories
    Family("International Space Station", r"^ISS \(ZARYA\)", _P, 55.0, 420_000.0),
    Family("Tiangong space station", r"^CSS \(TIANHE", _P, 25.0, 100_000.0),
    Family("Hubble Space Telescope", r"^HST$", _P, 7.0, 11_110.0),
    # Broadband constellations (STARLINK-3xxxx are V2 Mini)
    Family("Starlink V2 Mini", r"^STARLINK-3\d{4}\b", _P, 15.0, 800.0),
    Family("Starlink V1/V1.5", r"^STARLINK", _P, 5.5, 300.0),
    Family("OneWeb", r"^ONEWEB", _P, 3.0, 150.0),
    Family("Project Kuiper", r"^KUIPER", _P, 5.0, 600.0),
    Family("Iridium NEXT", r"^IRIDIUM 1\d\d\b", _P, 5.0, 860.0),
    Family("Iridium (first generation)", r"^IRIDIUM", _P, 4.0, 560.0),
    Family("Globalstar", r"^GLOBALSTAR", _P, 4.0, 700.0),
    Family("ORBCOMM", r"^ORBCOMM", _P, 2.0, 150.0),
    Family("Planet Dove (3U CubeSat)", r"^FLOCK", _P, 0.5, 5.0),
    Family("Planet SkySat", r"^SKYSAT", _P, 1.5, 110.0),
    Family("Spire Lemur (3U CubeSat)", r"^LEMUR", _P, 0.5, 4.0),
    Family("GPS", r"^NAVSTAR", _P, 9.0, 2_000.0),
    # Upper stages (dry mass)
    Family("Falcon 9 second stage", r"^FALCON 9 R/B", _R, 7.0, 4_000.0),
    Family("Zenit second stage (SL-16)", r"^SL-16 R/B", _R, 5.5, 9_000.0),
    Family("Kosmos-3M second stage (SL-8)", r"^SL-8 R/B", _R, 3.3, 1_400.0),
    Family("Vostok upper stage (SL-3)", r"^SL-3 R/B", _R, 2.0, 1_100.0),
    Family("Soyuz core stage (SL-4)", r"^SL-4 R/B", _R, 4.0, 2_400.0),
    Family("Tsyklon-3 third stage (SL-14)", r"^SL-14 R/B", _R, 2.0, 1_400.0),
    Family("Long March 2C/2D second stage", r"^CZ-2[CD] R/B", _R, 4.5, 4_000.0),
    Family("Long March 4 third stage", r"^CZ-4[BC]? R/B", _R, 2.5, 1_000.0),
    Family("Centaur upper stage", r"CENTAUR R/B", _R, 6.3, 2_100.0),
    Family("Delta II second stage", r"^DELTA 2 R/B", _R, 3.0, 950.0),
    Family("H-IIA second stage", r"^H-2A R/B", _R, 5.0, 3_000.0),
    Family("Ariane 5 upper stage", r"^ARIANE 5 R/B", _R, 3.6, 4_500.0),
    Family("PSLV fourth stage", r"^PSLV R/B", _R, 2.0, 1_000.0),
    Family("Electron kick stage", r"^ELECTRON KICK STAGE", _R, 0.6, 40.0),
]
_COMPILED = [(re.compile(f.pattern), f) for f in FAMILIES]

# Typical values when nothing better is known: (radius m, mass kg)
TYPE_DEFAULTS = {
    "PAYLOAD": (2.0, 500.0),
    "ROCKET_BODY": (3.0, 1_500.0),
    "DEBRIS": (0.1, None),         # median SATCAT debris RCS ≈ 0.017 m² → r ≈ 0.07 m
    "UNKNOWN": (1.0, 100.0),
}


@dataclass(frozen=True)
class PhysicalProperties:
    object_type: str               # SATCAT type when known, else from the name
    radius_m: float
    radius_source: str             # family / RCS / default
    mass_kg: float
    mass_source: str
    family: Optional[str] = None
    rcs_m2: Optional[float] = None

    def as_dict(self) -> dict:
        return {
            "object_type": self.object_type,
            "radius_m": round(self.radius_m, 3),
            "radius_source": self.radius_source,
            "mass_kg": round(self.mass_kg, 3),
            "mass_source": self.mass_source,
            "family": self.family,
            "rcs_m2": self.rcs_m2,
        }


def family_of(name: str, object_type: str) -> Optional[Family]:
    n = (name or "").upper().strip()
    for rx, fam in _COMPILED:
        if object_type in fam.types and rx.search(n):
            return fam
    return None


def _debris_mass(radius_m: float) -> float:
    return math.pi * radius_m ** 2 / DEBRIS_AREA_TO_MASS


def properties(sat) -> PhysicalProperties:
    """Size and mass of a ``SatRecord`` (anything with ``name``,
    ``norad_id`` and ``object_type``)."""
    entry = satcat.get(getattr(sat, "norad_id", -1))
    otype = entry.object_type if entry and entry.object_type != "UNKNOWN" else sat.object_type
    rcs = entry.rcs_m2 if entry else None

    fam = family_of(sat.name, otype) or family_of(sat.name, sat.object_type)
    if fam:
        return PhysicalProperties(otype, fam.radius_m, "family", fam.mass_kg, "family",
                                  family=fam.label, rcs_m2=rcs)

    r_def, m_def = TYPE_DEFAULTS.get(otype, TYPE_DEFAULTS["UNKNOWN"])
    if rcs:
        radius, r_src = math.sqrt(rcs / math.pi), "RCS"
    else:
        radius, r_src = r_def, "default"
    if otype == "DEBRIS":
        mass, m_src = _debris_mass(radius), r_src
    else:
        mass, m_src = m_def, "default"
    return PhysicalProperties(otype, radius, r_src, mass, m_src, rcs_m2=rcs)


def size_m(sat) -> Tuple[float, str]:
    p = properties(sat)
    return p.radius_m, p.radius_source


def mass_kg(sat) -> Tuple[float, str]:
    p = properties(sat)
    return p.mass_kg, p.mass_source


def hard_body_radius_m(sat_a, sat_b) -> Tuple[float, str]:
    """Combined hard-body radius of two objects, and a short source note."""
    pa, pb = properties(sat_a), properties(sat_b)
    src = pa.radius_source if pa.radius_source == pb.radius_source else f"{pa.radius_source} + {pb.radius_source}"
    return pa.radius_m + pb.radius_m, src
