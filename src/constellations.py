"""Named satellite constellations, recognised from catalog object names.

Catalogs (CelesTrak / Space-Track) name constellation members consistently,
e.g. "STARLINK-32648", "ONEWEB-0012" or "COSMOS 2584 (GLONASS)". Membership is
decided from the name, and debris or rocket bodies that carry a constellation
name ("IRIDIUM 33 DEB") are left out.
"""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass(frozen=True)
class Constellation:
    key: str
    label: str
    pattern: str          # regex matched against the upper-case object name
    operator: str
    purpose: str


CONSTELLATIONS: tuple[Constellation, ...] = (
    # Broadband and communications
    Constellation("starlink", "Starlink", r"^STARLINK", "SpaceX", "Broadband internet"),
    Constellation("oneweb", "OneWeb", r"^ONEWEB", "Eutelsat OneWeb", "Broadband internet"),
    Constellation("kuiper", "Project Kuiper", r"^KUIPER", "Amazon", "Broadband internet"),
    Constellation("qianfan", "Qianfan (Thousand Sails)", r"^QIANFAN", "Spacesail", "Broadband internet"),
    Constellation("guowang", "Guowang", r"^HULIANWANG", "China SatNet", "Broadband internet"),
    Constellation("rassvet", "Rassvet", r"^RASSVET", "Bureau 1440", "Broadband internet"),
    Constellation("o3b", "O3b", r"^O3B", "SES", "Broadband internet (MEO)"),
    Constellation("iridium", "Iridium", r"^IRIDIUM", "Iridium", "Voice and data"),
    Constellation("globalstar", "Globalstar", r"^GLOBALSTAR", "Globalstar", "Voice and data"),
    Constellation("orbcomm", "ORBCOMM", r"^ORBCOMM", "ORBCOMM", "IoT messaging"),
    Constellation("kineis", "Kinéis", r"^KINEIS", "Kinéis", "IoT messaging"),
    Constellation("tianqi", "Tianqi", r"^TIANQI", "Guodian Gaoke", "IoT messaging"),
    Constellation("gonets", "Gonets", r"^GONETS", "Roscosmos", "Messaging"),
    Constellation("molniya", "Molniya", r"^MOLNIYA", "USSR / Russia", "Communications (Molniya orbit)"),
    Constellation("sda", "SDA Tranches", r"^SDA\b", "U.S. Space Development Agency", "Military data transport"),
    # Navigation
    Constellation("gps", "GPS", r"^NAVSTAR", "U.S. Space Force", "Navigation"),
    Constellation("glonass", "GLONASS", r"GLONASS", "Roscosmos", "Navigation"),
    Constellation("galileo", "Galileo", r"^GALILEO", "European Union", "Navigation"),
    Constellation("beidou", "BeiDou", r"BEIDOU", "China", "Navigation"),
    Constellation("centispace", "CentiSpace", r"^CENTISPACE", "Future Navigation", "Navigation augmentation"),
    Constellation("geesat", "GEESAT", r"^GEESAT", "Geespace", "Positioning and IoT"),
    # Earth observation and sensing
    Constellation("planet", "Planet (Flock / SkySat)", r"^(?:FLOCK|SKYSAT)", "Planet Labs", "Earth imaging"),
    Constellation("jilin", "Jilin-1", r"^JILIN", "Chang Guang Satellite", "Earth imaging"),
    Constellation("satellogic", "Satellogic (NuSat)", r"^NUSAT", "Satellogic", "Earth imaging"),
    Constellation("iceye", "ICEYE", r"^ICEYE", "ICEYE", "Radar imaging"),
    Constellation("capella", "Capella", r"^CAPELLA", "Capella Space", "Radar imaging"),
    Constellation("yaogan", "Yaogan", r"^YAOGAN", "China", "Remote sensing"),
    Constellation("spire", "Spire (Lemur)", r"^LEMUR", "Spire Global", "Weather and tracking data"),
    Constellation("tianmu", "Tianmu", r"^TIANMU", "China", "Weather (radio occultation)"),
    Constellation("hawkeye", "HawkEye 360", r"^HAWK-", "HawkEye 360", "Radio-frequency geolocation"),
)

BY_KEY: dict[str, Constellation] = {c.key: c for c in CONSTELLATIONS}

# One alternation with a named group per constellation: a single regex pass per name.
_MATCHER = re.compile("|".join(f"(?P<{c.key}>{c.pattern})" for c in CONSTELLATIONS))
_EXCLUDED_TYPES = {"DEBRIS", "ROCKET_BODY"}


def constellation_of(name: str, object_type: str = "PAYLOAD") -> Optional[str]:
    """Key of the constellation an object belongs to, or None."""
    if object_type in _EXCLUDED_TYPES:
        return None
    m = _MATCHER.search(name.upper().strip())
    return m.lastgroup if m else None


def group_members(catalog: Iterable) -> dict[str, list]:
    """Map constellation key -> catalog records (SatRecord-like objects)."""
    groups: dict[str, list] = {}
    for sat in catalog:
        key = constellation_of(sat.name, sat.object_type)
        if key:
            groups.setdefault(key, []).append(sat)
    return groups


def _inclination_clusters(incs: list[float], gap_deg: float = 1.0) -> list[int]:
    """Cluster id per value: sorted inclinations split wherever the gap exceeds gap_deg.

    Members of one plane family drift by a degree or so (GPS sits anywhere in
    54-56.5 deg), so a gap rule groups them better than fixed bins.
    """
    order = sorted(range(len(incs)), key=incs.__getitem__)
    labels = [0] * len(incs)
    cid = 0
    for prev, cur in zip(order, order[1:]):
        if incs[cur] - incs[prev] > gap_deg:
            cid += 1
        labels[cur] = cid
    return labels


def _altitude_step(alt_km: float) -> int:
    return 25 if alt_km < 2000 else 100


def _altitude_peaks(alts: list[float]) -> list[int]:
    """Histogram peak (bin centre, km) that each altitude belongs to.

    Altitudes are binned (25 km in LEO, 100 km above 2000 km) and every bin
    climbs to its taller neighbour until it reaches a local peak, so a shell
    spread across a few bins (OneWeb at 1175-1225 km) counts as one.
    """
    bins = [int(round(a / _altitude_step(a))) * _altitude_step(a) for a in alts]
    hist = Counter(bins)
    peak_of: dict[int, int] = {}

    def climb(b: int) -> int:
        path = []
        while b not in peak_of:
            path.append(b)
            step = _altitude_step(b)
            best = max((b - step, b + step), key=lambda x: hist.get(x, 0))
            if hist.get(best, 0) > hist[b]:
                b = best
            else:
                peak_of[b] = b
        for x in path:
            peak_of[x] = peak_of[b]
        return peak_of[b]

    return [climb(b) for b in bins]


def summarize(key: str, members: list, max_shells: int = 6) -> dict:
    """Counts, altitude range and the main orbital shells of one constellation.

    A shell is one inclination cluster (gaps over 1 deg separate clusters) at
    one altitude peak; its altitude is the median of its members.
    """
    c = BY_KEY[key]
    incs = [s.inclination_deg for s in members]
    alts = [(s.perigee_km + s.apogee_km) / 2.0 for s in members]
    shells: dict[tuple[int, int], list[int]] = {}
    for i, key_ in enumerate(zip(_inclination_clusters(incs), _altitude_peaks(alts))):
        shells.setdefault(key_, []).append(i)
    # Stragglers (a satellite or two mid-manoeuvre) go to "other", not into the shell list
    min_count = max(2, math.ceil(0.01 * len(members)))
    ranked = [idx for idx in sorted(shells.values(), key=len, reverse=True) if len(idx) >= min_count]
    top = []
    for idx in ranked[:max_shells]:
        alt = statistics.median(alts[i] for i in idx)
        step = 5 if alt < 2000 else 50
        top.append(((round(statistics.median(incs[i] for i in idx), 1), int(round(alt / step) * step)), len(idx)))
    return {
        "key": c.key,
        "label": c.label,
        "operator": c.operator,
        "purpose": c.purpose,
        "count": len(members),
        "altitude_km": {
            "min": round(min(alts), 1),
            "median": round(statistics.median(alts), 1),
            "max": round(max(alts), 1),
        } if alts else None,
        "shells": [
            {"inclination_deg": inc, "altitude_km": alt, "count": n} for (inc, alt), n in top
        ],
        "other_count": len(members) - sum(n for _, n in top),
        "norad_ids": [s.norad_id for s in members],
    }
