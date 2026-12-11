# Kessler Lookout: Satellite Collision Risk Analyzer

*Named after the Kessler syndrome: Donald Kessler's 1978 warning that collisions in low Earth orbit could cascade, each one making debris for the next. This project keeps a lookout for the close calls.*

This tool screens one satellite against a TLE catalog and finds every close approach in a forecast window. It ranks each approach on a five-level composite risk scale and shows the encounter in a web dashboard. Around that it models the physics of the problem: a collision probability from a modelled TLE covariance, the smallest burn that avoids an approach, the debris a collision would leave, re-entry through a solar-cycle-aware atmosphere, the collision rate of the whole catalog, and sunlight and eclipses. See [Physics](#physics).

> **Limitation.** Predictions come from public TLEs and SGP4, with a *modelled* covariance rather than an operator's. Re-entry times are drag-model estimates with wide windows. Treat the results as situational awareness and a way to rank events. They are **not** for operational manoeuvre decisions.

![Dashboard with STARLINK-32648 selected: catalog list, globe of 31,769 tracked objects, orbit and live object details](docs/screenshots/overview.png)

## How it works

1. **Broad phase.** A vectorised apogee/perigee overlap filter removes objects whose altitude bands can never meet (about 65% of the catalog for a Starlink satellite).
2. **Narrow phase.** All remaining candidates are propagated together with `sgp4.api.SatrecArray` on a coarse UTC grid. Every local minimum of separation is found (where `r·v` changes sign), and an interval is kept when a conservative lower bound on its distance (`d − |v|·Δt/2 − ½·a·(Δt/2)²`) is under the threshold. Each kept interval is refined by bisection to a TCA accurate to 1 ms.
3. **Encounter geometry.** For each event the tool computes:
   - the miss vector in the primary satellite's radial / in-track / cross-track frame;
   - the relative speed;
   - the age of each object's TLE at TCA;
   - the collision probability **Pc** and the **maximum Pc** over any covariance size, from a modelled TLE covariance and the two objects' hard-body radius (see [Physics](#physics)).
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

1. **Drag model.** Orbit-averaged Gauss equations for drag give how fast the semi-major axis and eccentricity shrink. The density is NRLMSIS 2.1 averaged along an orbit of the object's inclination, for the solar flux and geomagnetic activity forecast at each date, in air that turns with the Earth (see [Physics](#physics)).
2. **Calibration.** The TLE's first derivative of mean motion (ṅ) says how fast the orbit is already decaying. Matching it against the model density at the TLE epoch fixes the object's ballistic coefficient (Cd·A/m). When ṅ is unusable, the SGP4 B* term is used instead.
3. **Integration.** The orbit is stepped forward until its mean altitude drops below 120 km or its perigee below 85 km.

Each prediction carries a window of ±30 % of the time left (±50 % from B* or for highly elliptical orbits, where the Sun and Moon move the perigee). A backtest against real re-entries sets these widths. Orbits that drop faster than drag alone explains are flagged as probably lowered by thrusters. These are estimates in the same spirit as the Pc: satellites that manoeuvre, and active constellation members, do not follow them. Near the end, the panel shows where the object could come down: its nominal last-orbit ground track, and the band of latitudes it covers when the window spans more than an orbit.

## Dashboard

- **Header and KPIs.** Catalog source and age, the number of objects with a valid position at the displayed time, and when that position snapshot was taken.
- **Object catalog.** Search by name or NORAD ID and filter by payload, debris or rocket body. The Conjunctions tab lists the last analysis by risk level; clicking an event replays the close approach on the globe.
- **Globe.** Every catalog object is drawn as a dot coloured by type. The browser fetches a position snapshot every 5 minutes of displayed time and interpolates between snapshots, so the cloud moves smoothly. Click a dot to select it. The selected object shows its orbit (fixed in space) or its Earth-relative path.
- **Constellations.** Pick one of about 30 constellations (Starlink, OneWeb, Kuiper, GPS, Galileo, Iridium…) to highlight only its satellites on the globe and filter the list to them. The side panel then shows the operator, the altitude range and the main orbital shells (for Starlink: 53°, 43°, 97° and 70°). Members are recognised from catalog names, and debris such as `IRIDIUM 33 DEB` is left out. Links like `/?constellation=starlink` open straight to one.
- **Re-entry watch.** The Re-entries tab lists objects predicted to come down within 24 h, 7 days, 30 days, 90 days or a year, grouped by urgency ("probably down already", "window open now", next 24 hours…). They are coloured by urgency on the globe while everything else fades. The side panel shows when they fall, a per-day histogram, the next re-entry and a breakdown by object type. With the catalog snapshot in `data/raw`, the 7-day view lists 33 objects and the 30-day view 143. Links like `/?reentries=7` open straight to it.
- **Orbital decay.** Every selected object gets a lifetime estimate: the predicted re-entry time with its window, a perigee/apogee decay chart, the drag source, Cd·A/m and the solar flux from epoch to re-entry. When re-entry is close, its last-orbit ground track and latitude band are drawn in red on the globe. Objects above about 2,000 km are marked as outside the drag zone.
- **Sunlight.** The Earth is lit by the Sun at the displayed time, with city lights on the night side, and dots in the Earth's shadow are dimmed. The selected object shows whether it is in sunlight, penumbra or umbra, its β angle, the share of each orbit in shadow and its next shadow entry and exit. The sun button turns this off.
- **Background collision rate and debris environment.** Every selected object gets its expected collision rate with catalogued objects that cannot dodge. The chart button opens the debris environment: density by altitude and object type, and expected collisions per year in each 20 km shell.
- **Timeline.** Play, pause, change speed or drag through the forecast window. Medium and higher conjunctions are marked on the slider, and re-entries inside the window are marked with ▼ above it.
- **Object details.** Live altitude, speed and sub-point; orbital elements and their age at the displayed time; risk analysis with settings.

The Earth day and night textures are loaded from the unpkg CDN; without them the globe falls back to a plain colour.

**Close-approach replay.** Run an analysis, then click an event: the globe jumps to the encounter and plays both objects through it, and the timeline marks every MEDIUM-or-higher event.

![Conjunctions tab with a 3.24 km HIGH-risk approach replayed on the globe](docs/screenshots/conjunctions.png)

**Event detail.** Score and reasons; Pc and maximum Pc with the hard-body radius and combined 1σ, and the encounter plane with the miss point, 1/2/3σ ellipses and the hard body. Further down: the miss vector in the primary's radial / in-track / cross-track frame, separation over ±30 min on a log scale, and a 3D view you can scrub.

![Event detail window for STARLINK-32648 vs STARLINK-32268: Pc, maximum Pc and the encounter plane](docs/screenshots/event-detail.png)

**Avoidance manoeuvre and collision consequences.** Pick a target (a miss distance or a Pc) and the window shows the smallest burn that reaches it, against lead time. Here 2.9 cm/s retrograde 11 h before TCA moves the miss to 5 km for about 11 g of propellant. Below that comes what a collision would leave behind, from the NASA standard breakup model.

![Avoidance chart: burn size against lead time, then the collision energy and fragment counts](docs/screenshots/avoidance.png)

![If they collided: catastrophic badge, fragment counts, where the fragments end up and a Gabbard diagram](docs/screenshots/breakup.png)

**Debris cloud.** "Show debris cloud on the globe" draws the simulated fragments and plays them forward from the collision at 300×. They spread along both parents' orbits within hours.

![Simulated debris cloud three hours after a hypothetical collision](docs/screenshots/debris-cloud.png)

**Full report.** Sortable and filterable by level, type, name or NORAD ID, with JSON and CSV export.

![Conjunction risk report table](docs/screenshots/report.png)

**Constellations.** Picking Starlink highlights its 10,915 satellites, filters the list to them and breaks them down into orbital shells.

![Starlink constellation highlighted on the globe, with operator, altitude and orbital shells](docs/screenshots/constellations.png)

**Re-entry watch.** Objects about to fall back are coloured by urgency on the globe. Selecting one shows its predicted re-entry, window and decay curve; the ▼ marks on the timeline are re-entries inside the forecast window.

![Re-entry watch: STARLINK-2019 predicted to re-enter in about 7.5 hours, with its decay curve, window, last-orbit track and the latitude band it could fall in](docs/screenshots/reentry.png)

**Debris environment.** Density by altitude for each object type (hover for the numbers), and expected collisions per year in each shell, with the selected object's altitude marked.

![Debris environment: spatial density by altitude and expected collisions per shell](docs/screenshots/environment.png)

## Physics

Every model below is a standard, published one; each has unit tests against an analytic result or a published value (`tests/`).

### Collision probability (`src/conjunction_math.py`)

- **Covariance.** A TLE carries no covariance, so one is modelled in each object's radial / in-track / cross-track (RTN) frame as the sum of three terms:
  1. an error at the epoch, by orbit regime (LEO, LEO above 1,000 km, MEO, GEO, HEO), set in `config/settings.yaml → covariance.regimes`;
  2. a semi-major-axis error σa, which grows an in-track drift of −1.5·n·σa·t, so radial and in-track errors are correlated;
  3. a drag forecast error. With density known to ±20 %, the in-track error grows as ½·a·k·|ṅ|·t² (ṅ from the TLE).

  The defaults follow published TLE accuracy studies (Flohrer et al. 2008). `scripts/calibrate_tle_errors.py` refits them from two catalogs a few days apart: it propagates each older TLE to the newer epoch and fits the residuals against age. Every catalog download keeps a dated copy in `data/raw/history/` for this.
- **Pc.** The combined covariance is projected onto the encounter plane (normal to the relative velocity), and the 2-D Gaussian is integrated over the hard-body disc (Foster & Estes 1992). The sum is kept in log space so tiny values do not underflow; the app shows anything below 10⁻²⁰ as "<1e-20".
- **Hard-body radius.** This is the sum of the two objects' sizes (`src/objects.py`). Known families (ISS, Starlink V1 and V2 Mini, OneWeb, Iridium, common rocket stages…) come from a table. Other objects use the radar cross-section from SATCAT (r = √(RCS/π)), and failing that a default for their type. Each value shows its source.
- **Maximum Pc and dilution.** Scaling the covariance by k and maximising Pc over k gives the worst case for any uncertainty (Alfano 2005). When the maximum lies at k* < 1, the event is in the *dilution region*: Pc is low because the orbits are poorly known, not because the objects are far apart. Such events get a reason, a "d" flag in the report and a DILUTED badge in the event window.

For the top event in the screenshots (3.24 km, mostly radial), Pc is below 10⁻²⁰ but the maximum Pc is 1.3·10⁻⁵ at k* = 8.5. The miss is large compared with the modelled 0.2 / 1.0 / 0.8 km 1σ, so a better-known orbit can only lower Pc.

### Avoidance manoeuvre (`src/maneuver.py`)

- **Sensitivity.** A burn Δv at lead time τ before TCA moves the miss vector by G·Δv. Here G = P·Φᵣᵥ·Mᵀ: Φᵣᵥ is the two-body state-transition block (universal-variable Kepler, central differences), M the RTN frame and P the projection onto the encounter plane.
- **Minimum burn.** For a target miss distance D, the burn is the smallest |Δv| that puts the new miss on the circle |m| = D. For a target Pc it lands on the ellipse mᵀC⁻¹m = 2·ln(HBR²/(2√det C · Pc*)). The burn is Δv = Gᵀ(GGᵀ)⁻¹(d − m₀), minimised over the target boundary; the rank-1 case is solved separately.
- **Propellant.** m·(1 − e^(−Δv/(Isp·g₀))), with mass from `src/objects.py` and an editable Isp.
- **Test.** The sensitivity reproduces Clohessy–Wiltshire: an along-track burn shifts the position by −3·τ·Δv after whole orbits, within 1 %.
- **Limits.** The model is linear, two-body and single-burn. The new orbit is not re-screened against the catalog.

### Collision consequences (`src/breakup.py`)

The NASA standard breakup model (Johnson et al. 2001; Krisko 2011):

- **Catastrophic or not.** A collision is catastrophic when the energy per mass of the target, E* = ½·mₚ·v²/Mₜ, reaches 40 J/g.
- **Fragment count.** N(>L) = 0.1·M^0.75·L^−1.71. M is the total mass when catastrophic, otherwise mₚ·v² (v in km/s).
- **Area-to-mass ratio.** log₁₀ A/M has a bimodal distribution, with separate spacecraft and rocket-body parameters, above 11 cm. Below 8 cm it follows a single normal, with a bridge in between. The area comes from the model's fit A(L).
- **Ejection speed.** log₁₀ Δv ~ N(0.9·log₁₀(A/M) + 2.9, 0.4) m/s, in a random direction.

Fragments ≥ 10 cm are sampled (at most 2,500, each standing for its share). Each is added to its parent's SGP4 state at TCA and turned into orbital elements. Its lifetime comes from the re-entry model, with Cd·A/m = 2.2·A/M.

Checks:
- Iridium 33 (560 kg) against Cosmos 2251 (900 kg) at 11.7 km/s gives 1,211 fragments ≥ 10 cm, in line with NASA's estimate of about 1,200.
- For the top event above (800 kg each, 11.1 km/s) the model gives:
  - 1,297 fragments ≥ 10 cm, 66,541 ≥ 1 cm and 3.4 million ≥ 1 mm;
  - 15 % of the ≥ 10 cm fragments re-entering at once, 55 % within a year, 28 % in 1–25 years and 1 % staying up longer.

The browser moves the fragments analytically: Kepler's equation plus the secular J2 drift of node, perigee and mean anomaly, then TEME → Earth-fixed with GMST 1982.

### Re-entry and the atmosphere (`src/atmosphere.py`, `src/reentry.py`)

- **Density.** `scripts/build_atmosphere_table.py` runs NRLMSIS 2.1 (Emmert et al. 2021/2022, through `pymsis`) once on a grid of altitude, F10.7, Ap and inclination. It averages over local time, season and the latitudes an orbit of that inclination covers (sin φ = sin i·sin u). Each point's geodetic altitude is used, so the Earth's flattening is included. The result is a 42 KB table, `data/atmosphere/msis_profiles.npz`. Without the table the model falls back to CIRA-72 times the orbit-averaged flattening factor e^(−c/2)·I₀(c/2), with c = 21.4 km·sin²i/H.
- **Space weather.** F10.7 (81-day mean) and Ap come from CelesTrak's `SW-All.csv`: observed values, then the daily and monthly forecasts out to 2041. A long prediction therefore follows the solar cycle. Without the file the model uses F10.7 = 150 and Ap = 15.
- **Co-rotation.** The air turns with the Earth, so drag is scaled by (1 − r·ω⊕·cos i / v)² (King-Hele 1987).
- **Backtest.** `scripts/backtest_reentry.py` predicts every low object of the 2026-08-09 catalog and compares the predictions with the re-entry dates SATCAT has recorded since (up to 2026-12-10). Objects are chosen by their prediction (due within half the time watched), so a late re-entry counts against the model instead of dropping out. The error is (predicted − actual) / predicted time left, the same units as the window. The headline group leaves out satellites that can steer (large constellations, crewed stations and visiting vehicles), whose re-entries are planned de-orbits, and orbits whose TLE already shows thrusting. Every object in it had a usable ṅ.

| Atmosphere | Objects | Median error | Bias | Inside ±30 % |
|---|---|---|---|---|
| CIRA-72, static | 85 | 13 % | +10 % | 88 % |
| NRLMSIS 2.1 + space weather | 77 | 15 % | +14 % | 90 % |

  A positive bias means objects came down a little earlier than predicted. The calibrated ṅ already absorbs most of the atmosphere over these short horizons, so the new model does not beat the old one there; the difference is within the noise. The ±30 % window holds about 9 in 10 re-entries, and ±22 % would hold 8 in 10. The newer model matters where density cannot be calibrated, such as breakup fragments, and over years, where the solar cycle dominates. Two caveats: SATCAT records the re-entry day, not the time, and the backtest uses the space weather observed since, which a forecast made at the TLE epoch would not have had.

### Debris environment (`src/environment.py`)

- **Time in each shell.** Below radius r an orbit spends the fraction M(E)/π of its time, with cos E = (1 − r/a)/e. Summing over objects and dividing by shell volume gives the spatial density S in each 20 km shell from 200 to 2,000 km, by object type.
- **Collision rate.** Kinetic gas theory (Kessler 1981; Klinkrad 2006) gives Γ = ½·N²/V·σ̄·v̄ per shell:
  - σ̄ = π·E[(rᵢ + rⱼ)²], from the objects' hard-body sizes;
  - v̄ = mean of 2·v·sin(γ/2) over the shell's inclination mix and a uniform node difference, with cos γ = cos i₁ cos i₂ + sin i₁ sin i₂ cos ΔΩ.
- **Steered constellations.** Starlink, OneWeb, Kuiper, Iridium and similar satellites dodge each other and the debris, so the headline counts only pairs of objects that cannot steer.
- **Results.** For the snapshot in `data/raw` that is about 0.8 collisions a year (one every 1.2 years) among catalogued objects. Counting every pair as if nobody manoeuvred gives 870 a year, almost all of them inside the Starlink shells, which shows how much the large constellations rely on avoidance. The densest shell is 460–480 km at 4.3·10⁻⁷ objects/km³.
- **Per object.** Each object's rate sums, over the shells it crosses, its time fraction × S(others) × crossing speed × cross-section.
- **Limits.** Only catalogued objects (≳ 10 cm) count, so real damaging impacts are more frequent. Treating each object as a sphere of its hard-body radius over-states the cross-section of flat solar arrays.

### Sunlight (`src/sun.py`, `web/static/js/sun.js`)

- **Sun position.** The Astronomical Almanac's low-precision formula, within 0.01° of Meeus's example 25.a, turned Earth-fixed with GMST.
- **Earth's shadow.** A conical umbra and penumbra (Montenbruck & Gill 2000, §3.4) gives the visible fraction of the Sun's disc. The globe evaluates it on the GPU for every dot, every frame.
- **Eclipse fraction** of a circular orbit: (1/π)·acos(√(h² + 2Rh)/((R + h)·cos β)), which is 0.39 at 400 km with the Sun in the orbit plane. The details panel samples one orbit with SGP4 for the eclipse share and bisects for the next shadow entry and exit.

### References

- Foster, J. L. & Estes, H. S. (1992). *A parametric analysis of orbital debris collision probability and maneuver rate for space vehicles.* NASA JSC-25898.
- Alfano, S. (2005). Relating position uncertainty to maximum conjunction probability. *Journal of the Astronautical Sciences* 53(2).
- Flohrer, T., Krag, H. & Klinkrad, H. (2008). Assessment and categorization of TLE orbit errors for the US SSN catalogue. *AMOS Conference.*
- Johnson, N. L., Krisko, P. H., Liou, J.-C. & Anz-Meador, P. D. (2001). NASA's new breakup model of EVOLVE 4.0. *Advances in Space Research* 28(9).
- Krisko, P. H. (2011). Proper implementation of the 1998 NASA breakup model. *Orbital Debris Quarterly News* 15(4).
- Emmert, J. T. et al. (2021). NRLMSIS 2.0: a whole-atmosphere empirical model of temperature and neutral species densities. *Earth and Space Science* 8; NRLMSIS 2.1 update (2022).
- King-Hele, D. (1987). *Satellite Orbits in an Atmosphere: Theory and Applications.* Blackie.
- Vallado, D. A. (2013). *Fundamentals of Astrodynamics and Applications*, 4th ed. (CIRA-72 table, drag).
- Kessler, D. J. (1981). Derivation of the collision probability between orbiting objects. *Icarus* 48.
- Klinkrad, H. (2006). *Space Debris: Models and Risk Analysis.* Springer.
- Montenbruck, O. & Gill, E. (2000). *Satellite Orbits.* Springer.
- Meeus, J. (1998). *Astronomical Algorithms*, 2nd ed.
- Clohessy, W. H. & Wiltshire, R. S. (1960). Terminal guidance system for satellite rendezvous. *Journal of the Aerospace Sciences* 27(9).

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

Optional reference data (SATCAT for object sizes, status and decay dates; space weather for the atmosphere). Without them the app falls back to defaults:

```bash
.venv/bin/python scripts/fetch_data.py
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

Physics tools (the table build needs Python ≥ 3.10 for `pymsis`; [uv](https://docs.astral.sh/uv/) fetches it without touching the venv):

```bash
uv run --python 3.12 --with pymsis --with numpy scripts/build_atmosphere_table.py
```

```bash
.venv/bin/python scripts/backtest_reentry.py
```

TLE error calibration, from two catalogs a few days apart (each download is kept in `data/raw/history/`):

```bash
.venv/bin/python scripts/calibrate_tle_errors.py data/raw/history/3le-20261201.txt data/raw/history/3le-20261205.txt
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
| GET | `/api/satellite/<id>/decay` | Orbital lifetime estimate (up to 100 years) with its window, perigee/apogee decay curve, solar flux, atmosphere model and last-orbit ground track |
| GET | `/api/satellite/<id>/sun?t=` | Sunlit / penumbra / umbra at `t`, β angle, eclipse fraction and the next shadow entry and exit |
| GET | `/api/satellite/<id>/environment` | Expected collisions per year with catalogued objects that cannot dodge |
| GET | `/api/environment` | Spatial density by object type and expected collisions per year in each 20 km shell, 200–2,000 km |
| GET | `/api/catalog/index` | NORAD IDs and object types, in the same order as `positions.bin` |
| GET | `/api/positions.bin?t=` | Every object's Earth-fixed position and velocity at `t`: little-endian float32, 6 values per object, NaN where SGP4 fails |
| POST | `/api/catalog/reload` | Re-read the catalog file from disk |
| POST | `/api/analyze/<id>` | Start an analysis (`{"settings": {...}}`). Returns a job; add `?sync=1` to wait for it |
| POST | `/api/analyze_tle` | Import a pasted TLE and start an analysis |
| GET | `/api/jobs/<job_id>` | Status, stage, progress and result |
| GET | `/api/encounter/<id>/<id>?tca=` | Both tracks (inertial and Earth-fixed) and the separation within ±30 min of TCA |
| GET | `/api/avoidance/<id>/<id>?tca=&target_km=` or `&target_pc=` `&isp=&mass=` | Smallest burn by the first object against lead time, to reach a miss distance or a Pc |
| GET | `/api/breakup/<id>/<id>?tca=&mass_a=&mass_b=` | NASA standard breakup model of a collision at TCA: energy, fragment counts, fates, Gabbard diagram and the fragments' elements |

Results are cached for 10 minutes. The cache key is the TLE, the catalog checksum and the settings.

## Configuration

Everything lives in `config/settings.yaml`:
- the catalog path and optional CelesTrak auto-refresh (off by default, at most every 2 h);
- screening thresholds;
- window and step;
- risk thresholds and modifiers;
- the covariance model: hard-body radius (`auto` or metres), density uncertainty, and the TLE error per orbit regime;
- the re-entry window widths (`reentry.window`);
- paths to the reference data (`reference_data`: SATCAT, space weather, atmosphere table).

## Layout

```
src/ingest.py            TLE parsing (2LE/3LE, alpha-5), object type, epochs, CelesTrak download
src/propagate.py         UTC grids, vectorised SGP4
src/conjunction_math.py  bracket detection, TCA refinement, RTN, TLE covariance model, Pc, max Pc
src/constellations.py    constellation definitions, name matching, shell summary
src/satcat.py            CelesTrak SATCAT: radar cross-section, status, launch and decay dates
src/objects.py           object size and mass (family table, RCS, type defaults), hard-body radius
src/calibration.py       TLE error fit from two catalogs
src/maneuver.py          two-body sensitivity, minimum avoidance burn, propellant
src/breakup.py           NASA standard breakup model, fragment orbits and fates
src/atmosphere.py        NRLMSIS 2.1 table / CIRA-72, space weather, flattening
src/reentry.py           drag decay model, ṅ/B* calibration, re-entry prediction, ground track
src/environment.py       spatial density and kinetic-theory collision rates by shell
src/sun.py               Sun position, conical shadow, β angle, eclipses
src/screening.py         broad + narrow phase, encounter tracks
src/risk.py              five-level classification, JSON/CSV export
src/pipeline.py          shared analysis used by the CLI and the server
web/server.py            Flask API with background jobs
web/static/css/app.css   dashboard theme
web/static/js/           core (catalog, details), globe (Three.js views), timeline (clock,
                         positions, overlays), constellations (picker, highlight, summary),
                         reentry (watch list, decay chart), results (analysis, conjunctions,
                         report), modal (event detail, Pc, avoidance, breakup), debris (fragment
                         cloud), environment (density modal), sun (lighting, shadow, eclipses)
scripts/                 CLI, data fetch, atmosphere table build, re-entry backtest, TLE error calibration
data/atmosphere/         orbit-averaged NRLMSIS 2.1 density table
tests/                   pytest suite
```

## License

MIT. See [LICENSE](LICENSE).
