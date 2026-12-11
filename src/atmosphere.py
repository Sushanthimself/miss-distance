"""
src/atmosphere.py
Upper-atmosphere density for the orbital-decay model (src/reentry.py).

Two models:

``Atmosphere`` (default)
    Orbit-averaged NRLMSIS 2.1 density from data/atmosphere/msis_profiles.npz
    (built by scripts/build_atmosphere_table.py), interpolated in altitude,
    solar flux F10.7, geomagnetic index Ap and inclination. F10.7 and Ap come
    from CelesTrak's space-weather file (data/raw/SW-All.csv): observed
    values in the past, then the daily and monthly forecasts of the solar
    cycle, so a prediction follows the Sun's activity over the object's
    remaining life. The table already includes the Earth's flattening.

    Without the table it falls back to CIRA-72 with a closed-form
    flattening correction: a point at geocentric altitude h and latitude φ
    sits about 21.4·sin²φ km higher above the ellipsoid, and averaging
    exp(−21.4·sin²φ / H) along an orbit (sin φ = sin i · sin u) gives
    exp(−c/2)·I₀(c/2) with c = 21.385·sin²i / H.

``StaticCira``
    The CIRA-72 exponential atmosphere alone (Vallado, table 8-4): no solar
    cycle, spherical Earth, no co-rotation. Kept for comparison
    (scripts/backtest_reentry.py).

Both report whether the decay model should apply the co-rotating
atmosphere: air turns with the Earth, so an object in a prograde orbit
meets it at v·(1 − r·ω⊕·cos i / v), and drag scales with the square of that.
"""

from __future__ import annotations

import csv
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Optional

import numpy as np

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_TABLE = os.path.join(_ROOT, "data", "atmosphere", "msis_profiles.npz")
DEFAULT_SPACE_WEATHER = os.path.join(_ROOT, "data", "raw", "SW-All.csv")

OMEGA_EARTH = 7.292115146706979e-5     # rad/s
FLATTENING_KM = 21.385                 # R_eq − R_polar
DEFAULT_F107, DEFAULT_AP, DEFAULT_INCL = 150.0, 15.0, 50.0

# CIRA-72 exponential atmosphere: base altitude (km), density (kg/m³), scale height (km)
_CIRA = np.array([
    (0, 1.225, 7.249), (25, 3.899e-2, 6.349), (30, 1.774e-2, 6.682), (40, 3.972e-3, 7.554),
    (50, 1.057e-3, 8.382), (60, 3.206e-4, 7.714), (70, 8.770e-5, 6.549), (80, 1.905e-5, 5.799),
    (90, 3.396e-6, 5.382), (100, 5.297e-7, 5.877), (110, 9.661e-8, 7.263), (120, 2.438e-8, 9.473),
    (130, 8.484e-9, 12.636), (140, 3.845e-9, 16.149), (150, 2.070e-9, 22.523), (180, 5.464e-10, 29.740),
    (200, 2.789e-10, 37.105), (250, 7.248e-11, 45.546), (300, 2.418e-11, 53.628), (350, 9.518e-12, 53.298),
    (400, 3.725e-12, 58.515), (450, 1.585e-12, 60.828), (500, 6.967e-13, 63.822), (600, 1.454e-13, 71.835),
    (700, 3.614e-14, 88.667), (800, 1.170e-14, 124.64), (900, 5.245e-15, 181.05), (1000, 3.019e-15, 268.00),
])
_BASE, _RHO0, _H = _CIRA[:, 0], _CIRA[:, 1], _CIRA[:, 2]


def cira_density(h_km) -> np.ndarray:
    """CIRA-72 density (kg/m³) at geometric altitude *h_km*."""
    h = np.maximum(np.asarray(h_km, dtype=float), 0.0)
    i = np.clip(np.searchsorted(_BASE, h, side="right") - 1, 0, len(_BASE) - 1)
    return _RHO0[i] * np.exp(-(h - _BASE[i]) / _H[i])


def scale_height_km(h_km) -> np.ndarray:
    h = np.maximum(np.asarray(h_km, dtype=float), 0.0)
    return _H[np.clip(np.searchsorted(_BASE, h, side="right") - 1, 0, len(_BASE) - 1)]


def flattening_factor(h_km, incl_deg) -> np.ndarray:
    """Orbit-averaged density change from the Earth's flattening, for an
    exponential layer of the local scale height: exp(−c/2)·I₀(c/2)."""
    c = FLATTENING_KM * np.sin(np.radians(np.asarray(incl_deg, dtype=float))) ** 2 / scale_height_km(h_km)
    return np.exp(-c / 2.0) * np.i0(c / 2.0)


def _fold_incl(incl_deg) -> np.ndarray:
    i = np.abs(np.asarray(incl_deg, dtype=float)) % 180.0
    return np.where(i > 90.0, 180.0 - i, i)


# ---------------------------------------------------------------------------
# Space weather
# ---------------------------------------------------------------------------
class SpaceWeather:
    """Daily 81-day-mean F10.7 and Ap against time, from CelesTrak SW-All.csv."""

    def __init__(self, day_unix: np.ndarray, f107: np.ndarray, ap: np.ndarray, source: str = ""):
        self.day_unix, self.f107, self.ap, self.source = day_unix, f107, ap, source

    @classmethod
    def constant(cls, f107: float = DEFAULT_F107, ap: float = DEFAULT_AP) -> "SpaceWeather":
        return cls(np.array([0.0]), np.array([f107]), np.array([ap]), "constant")

    @classmethod
    def from_csv(cls, path: str) -> "SpaceWeather":
        days, f107, ap, kinds = [], [], [], []
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.DictReader(f):
                try:
                    day = datetime.strptime(row["DATE"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except (KeyError, ValueError):
                    continue
                flux = _num(row.get("F10.7_OBS_CENTER81")) or _num(row.get("F10.7_OBS_LAST81")) or _num(row.get("F10.7_OBS"))
                if not flux:
                    continue
                days.append(day.timestamp() + 43200.0)
                f107.append(flux)
                ap.append(_num(row.get("AP_AVG")))
                kinds.append(row.get("F10.7_DATA_TYPE", ""))
        if not days:
            raise ValueError("no usable rows")
        ap_arr = np.array([np.nan if a is None else a for a in ap], dtype=float)
        # Monthly forecasts carry no Ap: use the mean of the last three observed years
        obs = np.isfinite(ap_arr)
        recent = ap_arr[obs][-3 * 365:]
        ap_arr[~obs] = float(np.mean(recent)) if len(recent) else DEFAULT_AP
        sw = cls(np.array(days), np.array(f107), ap_arr, os.path.basename(path))
        sw.observed_until = max((d for d, k in zip(days, kinds) if k.strip() == "OBS"), default=None)
        return sw

    def at(self, t_unix):
        """(F10.7, Ap) at unix time(s); flat beyond the ends of the file."""
        t = np.asarray(t_unix, dtype=float)
        return np.interp(t, self.day_unix, self.f107), np.interp(t, self.day_unix, self.ap)


def _num(text) -> Optional[float]:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class StaticCira:
    name = "CIRA-72 exponential (static, spherical Earth)"
    corotation = False

    def density(self, h_km, incl_deg=None, t_unix=None) -> np.ndarray:
        return cira_density(h_km)


class Atmosphere:
    corotation = True

    def __init__(self, table: Optional[dict] = None, space_weather: Optional[SpaceWeather] = None):
        self.sw = space_weather or SpaceWeather.constant()
        self.table = None
        if table is not None:
            h = np.asarray(table["h_km"], dtype=float)
            self.h0, self.dh, self.nh = float(h[0]), float(h[1] - h[0]), len(h)
            self.f_grid = np.asarray(table["f107"], dtype=float)
            self.ap_grid = np.log(np.asarray(table["ap"], dtype=float))
            self.i_grid = np.asarray(table["incl_deg"], dtype=float)
            lr = np.asarray(table["log_rho"], dtype=float)             # (h, f, ap, i)
            self.flat = np.ascontiguousarray(lr.transpose(1, 2, 3, 0)).reshape(-1, self.nh)
            self.table = table

    @property
    def name(self) -> str:
        sw = f"space weather from {self.sw.source}" if self.sw.source != "constant" else \
            f"constant F10.7 {DEFAULT_F107:g}, Ap {DEFAULT_AP:g}"
        base = "NRLMSIS 2.1 (orbit-averaged table)" if self.table is not None else \
            "CIRA-72 with flattening correction"
        return f"{base}, {sw}, co-rotating"

    @staticmethod
    def _axis(grid: np.ndarray, x: np.ndarray):
        idx = np.clip(np.searchsorted(grid, x, side="right") - 1, 0, len(grid) - 2)
        w = np.clip((x - grid[idx]) / (grid[idx + 1] - grid[idx]), 0.0, 1.0)
        return idx, w

    def density(self, h_km, incl_deg=None, t_unix=None) -> np.ndarray:
        """Density (kg/m³). *h_km* has shape (n, m) or (n,); *incl_deg* and
        *t_unix* are per object (n,) or None for the defaults."""
        h = np.asarray(h_km, dtype=float)
        squeeze = h.ndim == 1
        if squeeze:
            h = h[:, None]
        n = h.shape[0]
        incl = np.full(n, DEFAULT_INCL) if incl_deg is None else np.broadcast_to(_fold_incl(incl_deg), (n,))
        if t_unix is None:
            f107, ap = np.full(n, DEFAULT_F107), np.full(n, DEFAULT_AP)
        else:
            f107, ap = self.sw.at(np.broadcast_to(np.asarray(t_unix, dtype=float), (n,)))

        if self.table is None:
            out = cira_density(h) * flattening_factor(h, incl[:, None])
            return out[:, 0] if squeeze else out

        fi, fw = self._axis(self.f_grid, f107)
        ai, aw = self._axis(self.ap_grid, np.log(np.maximum(ap, 1e-3)))
        ii, iw = self._axis(self.i_grid, incl)
        n_ap, n_i = len(self.ap_grid), len(self.i_grid)
        corners = np.empty((n, 8), dtype=np.intp)
        weights = np.empty((n, 8))
        k = 0
        for df, wf in ((0, 1 - fw), (1, fw)):
            for da, wa in ((0, 1 - aw), (1, aw)):
                for di, wi in ((0, 1 - iw), (1, iw)):
                    corners[:, k] = ((fi + df) * n_ap + (ai + da)) * n_i + (ii + di)
                    weights[:, k] = wf * wa * wi
                    k += 1

        x = (np.clip(h, 0.0, 3000.0) - self.h0) / self.dh
        hi = np.clip(np.floor(x).astype(np.intp), 0, self.nh - 2)
        hw = x - hi                                          # <0 or >1: log-linear extrapolation
        lo_v = self.flat[corners[:, :, None], hi[:, None, :]]
        hi_v = self.flat[corners[:, :, None], hi[:, None, :] + 1]
        log_rho = np.einsum("nk,nkm->nm", weights, lo_v + (hi_v - lo_v) * hw[:, None, :])
        out = np.exp(log_rho)
        return out[:, 0] if squeeze else out


# ---------------------------------------------------------------------------
# Process-wide default
# ---------------------------------------------------------------------------
_LOCK = threading.Lock()
_DEFAULT: Optional[Atmosphere] = None


def load_table(path: str) -> Optional[dict]:
    if not path or not os.path.exists(path):
        return None
    try:
        with np.load(path) as d:
            return {k: d[k] for k in ("h_km", "f107", "ap", "incl_deg", "log_rho")}
    except Exception as exc:
        log.warning("Could not read atmosphere table %s: %s", path, exc)
        return None


def load_space_weather(path: str) -> Optional[SpaceWeather]:
    if not path or not os.path.exists(path):
        return None
    try:
        return SpaceWeather.from_csv(path)
    except Exception as exc:
        log.warning("Could not read space weather %s: %s", path, exc)
        return None


def configure(table_path: str = DEFAULT_TABLE, space_weather_path: str = DEFAULT_SPACE_WEATHER) -> Atmosphere:
    """(Re)build the default model from files; missing files fall back quietly."""
    global _DEFAULT
    model = Atmosphere(load_table(table_path), load_space_weather(space_weather_path))
    with _LOCK:
        _DEFAULT = model
    return model


def default_model() -> Atmosphere:
    with _LOCK:
        model = _DEFAULT
    return model if model is not None else configure()


def describe(model=None) -> dict:
    m = model or default_model()
    sw = getattr(m, "sw", None)
    out = {"model": m.name}
    if sw is not None and sw.source != "constant":
        until = getattr(sw, "observed_until", None)
        out["space_weather_observed_until"] = (
            datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%d") if until else None)
        out["space_weather_until"] = datetime.fromtimestamp(float(sw.day_unix[-1]), timezone.utc).strftime("%Y-%m-%d")
    return out


def f107_series(start_unix: float, end_unix: float, n: int = 120, model=None):
    """[(unix, F10.7)] over a span, for plots."""
    m = model or default_model()
    t = np.linspace(start_unix, end_unix, n)
    f, _ = m.sw.at(t)
    return list(zip(t.tolist(), np.round(f, 1).tolist()))


__all__ = [
    "Atmosphere", "StaticCira", "SpaceWeather", "cira_density", "scale_height_km", "flattening_factor",
    "configure", "default_model", "describe", "f107_series", "OMEGA_EARTH",
]
