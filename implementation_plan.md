# Web Dashboard — Implementation Plan

Build a cinematic 3D satellite visualization dashboard with interactive collision risk analysis, matching the reference design.

## Architecture Overview

```mermaid
flowchart LR
    subgraph Backend["Flask Backend (web/server.py)"]
        A["REST API"] --> B["src/ modules"]
        B --> C["Catalog Parser"]
        B --> D["SGP4 Propagator"]
        B --> E["Screening Pipeline"]
        B --> F["Risk Classifier"]
    end
    subgraph Frontend["Browser (Three.js)"]
        G["3D Globe"] --> H["31K Satellite Particles"]
        I["Telemetry Panel"] --> J["Orbital Data"]
        K["Search Sidebar"] --> L["Satellite List"]
        M["Risk Report Modal"] --> N["Conjunction Table"]
    end
    Frontend <-->|"REST JSON"| Backend
```

---

## Proposed Changes

### Backend

#### [NEW] `web/server.py`

Flask API server with these endpoints:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/` | GET | Serve `index.html` |
| `/api/catalog` | GET | Return all satellite metadata (name, NORAD, perigee, apogee, inclination) |
| `/api/positions` | GET | Propagate all satellites to current time, return ECEF XYZ positions for globe rendering |
| `/api/satellite/<norad_id>` | GET | Detailed metadata for one satellite |
| `/api/analyze/<norad_id>` | POST | Run full collision risk pipeline for given satellite, return classified events |

> [!NOTE]
> `/api/positions` propagates all ~31K satellites via SGP4 to the current moment and converts TEME to geodetic (lat/lon/alt) for globe placement. This takes ~2-3s server-side and is cached for 60s.

---

### Frontend

#### [NEW] `web/static/index.html`
Single-page app shell with semantic structure:
- Three.js canvas (full viewport)
- Glassmorphism overlay panels (telemetry, search, risk report)
- Google Font: Inter

#### [NEW] `web/static/css/style.css`
Dark cinematic theme matching the reference image:
- Background: deep navy `#0a0e1a`
- Accent: cyan/teal `#00e5ff`
- Panels: glassmorphism with `backdrop-filter: blur(16px)` + semi-transparent navy backgrounds
- Monospace telemetry readouts (JetBrains Mono)
- Risk badges: HIGH=red, MEDIUM=amber, LOW=cyan
- Smooth micro-animations on hover, panel transitions

#### [NEW] `web/static/js/globe.js`
Three.js 3D Earth globe renderer:
- Earth sphere with high-res texture (procedurally generated or fetched)
- Atmosphere glow shader (blue halo effect)
- OrbitControls for mouse drag/zoom/pan
- Star field particle background
- Ambient + directional lighting for realistic Earth shading

#### [NEW] `web/static/js/satellites.js`
Satellite rendering and interaction layer:
- **Points geometry** for 31K satellites (single draw call, GPU-efficient)
- Color-coded by orbital regime: LEO=cyan, MEO=yellow, GEO=orange, HEO=purple
- Click raycasting to select individual satellites
- Selected satellite: enlarged + glowing ring
- Orbital path trace (great circle for selected satellite)

#### [NEW] `web/static/js/ui.js`
UI panels and application state:
- **Telemetry Panel** (left): shows locked satellite's NORAD ID, inclination, apogee/perigee, velocity, lat/lon/alt
- **Search Sidebar** (right): searchable/scrollable satellite list with radio selection
- **Risk Analysis Modal**: triggered by "ANALYZE RISK" button, shows conjunction events table with risk badges
- **Header Bar**: tracking count, status indicators, live clock

#### [NEW] `web/static/js/app.js`
Main application orchestrator:
- Fetches catalog + positions from API
- Initializes globe, satellite layer, UI panels
- Wires click/search events to API calls
- Handles analysis lifecycle (loading spinner → results)

---

## Design Specification

Matching the reference image:

| Element | Design |
|---------|--------|
| Background | Deep navy `#0a0e1a` with star particles |
| Header bar | Semi-transparent, uppercase monospace, tracking count |
| Globe | Earth texture with atmosphere glow, rotatable |
| Satellite dots | Cyan particles, ~31K rendered |
| Selected satellite | Enlarged dot + pulsing ring + orbital path |
| Telemetry panel | Left side, glassmorphism, monospace data readout |
| Search panel | Right side, scrollable list with radio buttons |
| Risk modal | Center overlay, sortable conjunction table with color-coded risk |
| Typography | Inter for UI, JetBrains Mono for data values |
| Animations | Panel slide-in, particle pulse, loading spinner |

---

## Open Questions

> [!IMPORTANT]
> **Earth texture**: I'll generate a stylized dark Earth texture using the image generation tool to match the cinematic look. The reference shows a realistic but dark-toned Earth.

> [!NOTE]
> **Performance**: 31K satellite particles render efficiently as a single Three.js `Points` object. The API pre-computes positions server-side so the browser only receives `[x, y, z]` coordinates — no SGP4 in the browser.

---

## Verification Plan

### Manual Verification
1. Start Flask server → verify `http://localhost:5000` loads the globe
2. Verify ~31K dots appear on the globe
3. Click a satellite dot → telemetry panel populates
4. Search "STARLINK" → filtered list appears
5. Click "ANALYZE RISK" → loading spinner → risk table with HIGH/MEDIUM/LOW badges
6. Verify globe rotates smoothly at 60fps with all particles
