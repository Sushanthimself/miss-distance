# Kessler Lookout: Satellite Collision Risk Analyzer

*Named after the Kessler syndrome: Donald Kessler's 1978 warning that collisions in low Earth orbit could cascade, each one making debris for the next. This project keeps a lookout for the close calls.*

This tool screens one satellite against a TLE catalog and finds every close approach in a forecast window. It ranks each approach on a five-level composite risk scale and shows the encounter in a web dashboard.

> **Limitation.** Predictions come from public TLEs and SGP4, and use an *assumed* covariance. Re-entry times are drag-model estimates with wide windows. Treat the results as situational awareness and a way to rank events. They are **not** for operational manoeuvre decisions.

![Dashboard with STARLINK-32648 selected: catalog list, globe of 31,769 tracked objects, orbit and live object details](docs/screenshots/overview.png)

## How it works

1. **Broad phase.** A vectorised apogee/perigee overlap filter removes objects whose altitude bands can never meet (about 65% of the catalog for a Starlink satellite).
2. **Narrow phase.** All remaining candidates are propagated together with `sgp4.api.SatrecArray` on a coarse UTC grid. Every local minimum of separation is found (where `r·v` changes sign), and an interval is kept when a conservative lower bound on its distance (`d − |v|·Δt/2 − ½·a·(Δt/2)²`) is under the threshold. Each kept interval is refined by bisection to a TCA accurate to 1 ms.
3. **Encounter geometry.** For each event the tool computes:
   - the miss vector in the primary satellite's radial / in-track / cross-track frame;
   - the relative speed;
   - the age of each object's TLE at TCA;
   - an estimated **Pc** (2-D Foster/Chan). Pc uses a covariance that grows with TLE age (`config/settings.yaml → covariance`).
4. **Classification** (`src/risk.py`):

| Level | Rule (either one) |
|---|---|
| CRITICAL | Pc ≥ 1e-4 or miss < 1 km |
| HIGH | Pc ≥ 1e-5 or miss < 5 km |
| MEDIUM | Pc ≥ 1e-7 or miss < 15 km |
| LOW | miss < 30 km |
| NEGLIGIBLE | anything else under the screening threshold |

Two modifiers adjust the level:
- **Promotion.** Raised one level when the radial gap is under 0.5 km and TCA is less than 12 h away.
- **Demotion.** Lowered one level (never below LOW) when a TLE is more than 7 days old at TCA. These events are flagged low confidence.

Every event also carries a 0–100 score and the list of reasons behind its level.

If the catalog is older than 3 days, the forecast window starts at the catalog's median epoch instead of now (`propagation.start: auto`). The UI says so whenever this happens.

### Re-entry prediction

`src/reentry.py` estimates when atmospheric drag brings each low object down:

1. **Drag model.** Orbit-averaged Gauss equations for drag give how fast the semi-major axis and eccentricity shrink, with density from the CIRA-72 exponential atmosphere.
2. **Calibration.** The TLE's first derivative of mean motion (ṅ) says how fast the orbit is already decaying. That fixes the object's ballistic coefficient (Cd·A/m) and also absorbs today's solar activity. When ṅ is unusable, the SGP4 B* term is used instead.
3. **Integration.** The orbit is stepped forward until its mean altitude drops below 120 km or its perigee below 85 km.

Each prediction carries a window of ±30 % of the time left (±50 % from B* or for highly elliptical orbits, where the Sun and Moon move the perigee). Orbits that drop faster than drag alone explains are flagged as probably lowered by thrusters. These are estimates in the same spirit as the Pc: satellites that manoeuvre, and active constellation members, do not follow them.

## Dashboard

- **Header and KPIs.** Catalog source and age, the number of objects with a valid position at the displayed time, and when that position snapshot was taken.
- **Object catalog.** Search by name or NORAD ID and filter by payload, debris or rocket body. The Conjunctions tab lists the last analysis by risk level; clicking an event replays the close approach on the globe.
- **Globe.** Every catalog object is drawn as a dot coloured by type. The browser fetches a position snapshot every 5 minutes of displayed time and interpolates between snapshots, so the cloud moves smoothly. Click a dot to select it. The selected object shows its orbit (fixed in space) or its Earth-relative path.
- **Constellations.** Pick one of about 30 constellations (Starlink, OneWeb, Kuiper, GPS, Galileo, Iridium…) to highlight only its satellites on the globe and filter the list to them. The side panel then shows the operator, the altitude range and the main orbital shells (for Starlink: 53°, 43°, 97° and 70°). Members are recognised from catalog names, and debris such as `IRIDIUM 33 DEB` is left out. Links like `/?constellation=starlink` open straight to one.
- **Re-entry watch.** The Re-entries tab lists objects predicted to come down within 24 h, 7 days, 30 days, 90 days or a year, grouped by urgency ("probably down already", "window open now", next 24 hours…). They are coloured by urgency on the globe while everything else fades. The side panel shows when they fall, a per-day histogram, the next re-entry and a breakdown by object type. With the catalog snapshot in `data/raw`, the 7-day view lists 33 objects and the 30-day view 143. Links like `/?reentries=7` open straight to it.
- **Orbital decay.** Every selected object gets a lifetime estimate: the predicted re-entry time with its window, a perigee/apogee decay chart, the drag source and Cd·A/m. Objects above about 2,000 km are marked as outside the drag zone.
- **Timeline.** Play, pause, change speed or drag through the forecast window. Medium and higher conjunctions are marked on the slider, and re-entries inside the window are marked with ▼ above it.
- **Object details.** Live altitude, speed and sub-point; orbital elements and their age at the displayed time; risk analysis with settings.

The Earth texture is loaded from the unpkg CDN; without it the globe falls back to a plain colour.

**Close-approach replay.** Run an analysis, then click an event: the globe jumps to the encounter and plays both objects through it, and the timeline marks every MEDIUM-or-higher event.

![Conjunctions tab with a 3.24 km HIGH-risk approach replayed on the globe](docs/screenshots/conjunctions.png)

**Event detail.** Score and reasons, the miss vector in the primary's radial / in-track / cross-track frame, separation over ±30 min on a log scale, and a 3D view you can scrub.

![Event detail window for STARLINK-32648 vs STARLINK-32268](docs/screenshots/event-detail.png)

**Full report.** Sortable and filterable by level, type, name or NORAD ID, with JSON and CSV export.

![Conjunction risk report table](docs/screenshots/report.png)

**Constellations.** Picking Starlink highlights its 10,915 satellites, filters the list to them and breaks them down into orbital shells.

![Starlink constellation highlighted on the globe, with operator, altitude and orbital shells](docs/screenshots/constellations.png)

**Re-entry watch.** Objects about to fall back are coloured by urgency on the globe. Selecting one shows its predicted re-entry, window and decay curve; the ▼ marks on the timeline are re-entries inside the forecast window.

![Re-entry watch: STARLINK-2019 predicted to re-enter in about 6 hours, with its decay curve and window](docs/screenshots/reentry.png)

## Run

```bash
git clone https://github.com/Sushanthimself/miss-distance.git && cd miss-distance
```

```bash
python -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

Web dashboard (http://127.0.0.1:5000):

```bash
.venv/bin/python web/server.py
```

Command line:

```bash
.venv/bin/python scripts/run_analyzer.py --input-tle data/raw/input_sat.tle --catalog-tle data/raw/3le.txt
```

Tests:

```bash
.venv/bin/python -m pytest -q
```

Docker:

```bash
docker build -t kessler-lookout . && docker run -p 5000:5000 kessler-lookout
```

Environment variables:
- `PORT`: the port to listen on.
- `SSA_HOST`: the bind address. The default is `127.0.0.1`; set `0.0.0.0` to serve your LAN.
- `SSA_ALLOWED_ORIGINS`: a comma-separated CORS allow-list. Leave it empty for same-origin only.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/catalog?q=&limit=&type=&constellation=` | Search by name or NORAD ID; `type` is PAYLOAD, DEBRIS, ROCKET_BODY or UNKNOWN; `constellation` is a key from `/api/constellations` |
| GET | `/api/constellations` | Constellations found in the catalog, with operator, purpose and member count |
| GET | `/api/constellations/<key>` | One constellation's NORAD IDs, altitude range and main orbital shells |
| GET | `/api/reentries?days=` | Objects predicted to re-enter within `days` (default 30, at most 365) of the forecast start, soonest first, with window, status and method |
| GET | `/api/catalog/status` | Catalog size, TLE epochs and age, object types, forecast start |
| GET | `/api/config` | Default settings, limits and thresholds |
| GET | `/api/satellite/<id>` | Satellite metadata and orbital elements |
| GET | `/api/satellite/<id>/track?t=` | Orbit ring and Earth-relative path around time `t` (Unix seconds), in Earth-fixed km |
| GET | `/api/satellite/<id>/state?t=` | Earth-fixed position, latitude/longitude/altitude and speed at `t` |
| GET | `/api/satellite/<id>/decay` | Orbital lifetime estimate (up to 100 years) with its window and perigee/apogee decay curve |
| GET | `/api/catalog/index` | NORAD IDs and object types, in the same order as `positions.bin` |
| GET | `/api/positions.bin?t=` | Every object's Earth-fixed position and velocity at `t`: little-endian float32, 6 values per object, NaN where SGP4 fails |
| POST | `/api/catalog/reload` | Re-read the catalog file from disk |
| POST | `/api/analyze/<id>` | Start an analysis (`{"settings": {...}}`). Returns a job; add `?sync=1` to wait for it |
| POST | `/api/analyze_tle` | Import a pasted TLE and start an analysis |
| GET | `/api/jobs/<job_id>` | Status, stage, progress and result |
| GET | `/api/encounter/<id>/<id>?tca=` | Both tracks (inertial and Earth-fixed) and the separation within ±30 min of TCA |

Results are cached for 10 minutes. The cache key is the TLE, the catalog checksum and the settings.

## Configuration

Everything lives in `config/settings.yaml`:
- the catalog path and optional CelesTrak auto-refresh (off by default, at most every 2 h);
- screening thresholds;
- window and step;
- risk thresholds and modifiers;
- covariance assumptions.

## Layout

```
src/ingest.py            TLE parsing (2LE/3LE, alpha-5), object type, epochs, CelesTrak download
src/propagate.py         UTC grids, vectorised SGP4
src/conjunction_math.py  bracket detection, TCA refinement, RTN, Pc
src/constellations.py    constellation definitions, name matching, shell summary
src/reentry.py           drag decay model, ṅ/B* calibration, re-entry prediction
src/screening.py         broad + narrow phase, encounter tracks
src/risk.py              five-level classification, JSON/CSV export
src/pipeline.py          shared analysis used by the CLI and the server
web/server.py            Flask API with background jobs
web/static/css/app.css   dashboard theme
web/static/js/           core (catalog, details), globe (Three.js views), timeline (clock,
                         positions, overlays), constellations (picker, highlight, summary),
                         reentry (watch list, decay chart), results (analysis, conjunctions,
                         report), modal
tests/                   pytest suite
```

## License

MIT. See [LICENSE](LICENSE).
