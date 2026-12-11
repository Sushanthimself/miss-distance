// Kessler Lookout — simulation clock, catalog positions, selected-object and encounter overlays
//
// Positions: the server returns Earth-fixed position + velocity for every object
// at snapshot times SNAP_STEP apart. Between snapshots the browser uses cubic
// Hermite interpolation, which stays well under a kilometre for LEO.

const SNAP_STEP = 300;                 // seconds between position snapshots
const OMEGA_EARTH = 7.292115146706979e-5;

let catalogIndex = null;               // { version, norad_ids, types }
let noradToIndex = new Map();
const snaps = new Map();               // t -> { data: Float32Array | null, valid }
let snapVersion = null;
let shownSnap = null;

const sim = { base: 0, real: 0, speed: 1, playing: true, dragging: false };
let windowStart = 0;
let windowHours = 24;

let selTrack = null;                   // track around the selected object
let selTrackLoading = false;
let viewMode = 'inertial';
let encounter = null;                  // focused conjunction overlay
let lastUiUpdate = 0;
let lastStateFetch = 0;
let stateFetching = false;

// ---------------------------------------------------------------------------
// Clock
// ---------------------------------------------------------------------------
function simNow() {
  if (!sim.playing) return sim.base;
  return sim.base + (performance.now() / 1000 - sim.real) * sim.speed;
}

function setSim(t, { play } = {}) {
  sim.base = t;
  sim.real = performance.now() / 1000;
  if (play !== undefined) sim.playing = play;
  syncPlayButton();
}

// "Now" in the forecast: wall-clock now, or the catalog epoch plus elapsed
// time when the catalog is too old to propagate to today.
function liveTime() {
  if (!catalogStatus) return Date.now() / 1000;
  return catalogStatus.forecast_start_unix + (Date.now() / 1000 - catalogStatus.loadedWall);
}

function goLive() {
  sim.speed = 1;
  $('speedSel').value = '1';
  setSim(liveTime(), { play: true });
}

function togglePlay() {
  setSim(simNow(), { play: !sim.playing });
}

function setSpeed(s) {
  const now = simNow();
  sim.speed = s;
  setSim(now);
}

function syncPlayButton() {
  const b = $('playBtn');
  b.textContent = sim.playing ? '❚❚' : '▶';
  b.setAttribute('aria-label', sim.playing ? 'Pause' : 'Play');
}

function isLive() {
  return sim.playing && sim.speed === 1 && Math.abs(simNow() - liveTime()) < 5;
}

function initTimeline() {
  windowStart = catalogStatus ? catalogStatus.forecast_start_unix : Date.now() / 1000;
  windowHours = catalogStatus ? catalogStatus.forecast_hours : 24;
  const slider = $('timeSlider');
  slider.max = String(windowHours * 60);
  setText('tlStart', fmtUtc(windowStart));
  setText('tlEnd', fmtUtc(windowStart + windowHours * 3600));
  slider.addEventListener('input', () => {
    sim.dragging = true;
    setSim(windowStart + Number(slider.value) * 60);
  });
  slider.addEventListener('change', () => { sim.dragging = false; });
  goLive();
}

// ---------------------------------------------------------------------------
// Catalog positions
// ---------------------------------------------------------------------------
async function loadIndex() {
  catalogIndex = await fetchJSON('/api/catalog/index');
  noradToIndex = new Map(catalogIndex.norad_ids.map((id, i) => [id, i]));
  earthView.setObjects(catalogIndex.types);
  if (typeof applyConstellationHighlight === 'function') applyConstellationHighlight();
  snaps.clear();
  shownSnap = null;
  snapVersion = catalogIndex.version;
}

async function reloadPositions() {
  await loadIndex();
}

function setConn(ok, text) {
  const el = $('connStatus');
  el.className = `conn ${ok ? 'ok' : 'err'}`;
  setText('connText', text);
}

async function fetchSnap(t) {
  const entry = { data: null, valid: 0 };
  snaps.set(t, entry);
  try {
    const res = await fetch(`/api/positions.bin?t=${t}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (res.headers.get('X-Catalog-Version') !== snapVersion) {
      // Catalog changed on the server: rebuild the index first
      await loadIndex();
      return;
    }
    entry.data = new Float32Array(await res.arrayBuffer());
    entry.valid = Number(res.headers.get('X-Valid') || 0);
    setConn(true, 'Updates connected');
    $('globeLoading').hidden = true;
  } catch (e) {
    snaps.delete(t);                    // retry on a later frame
    setConn(false, 'Updates unavailable');
  }
}

function ensureSnaps(t) {
  const k0 = Math.floor(t / SNAP_STEP) * SNAP_STEP;
  for (const k of [k0, k0 + SNAP_STEP, k0 + 2 * SNAP_STEP]) {
    if (!snaps.has(k)) fetchSnap(k);
  }
  for (const k of snaps.keys()) {
    if (k < k0 - SNAP_STEP || k > k0 + 3 * SNAP_STEP) snaps.delete(k);
  }
  return k0;
}

function interpolateCloud(t) {
  if (!catalogIndex || !earthView.positions) return;
  const k0 = ensureSnaps(t);
  const a = snaps.get(k0), b = snaps.get(k0 + SNAP_STEP);
  if (!a || !a.data) return;
  if (shownSnap !== k0) {
    shownSnap = k0;
    setText('kpiPositions', a.valid.toLocaleString());
    setText('kpiRefresh', new Date(k0 * 1000).toISOString().slice(11, 19));
    setText('sampleCount', `${a.valid.toLocaleString()} position samples`);
    if (typeof onSnapshotShown === 'function') onSnapshotShown();
  }
  const out = earthView.positions;
  const n = earthView.count;
  const A = a.data, R = R_EARTH_KM;
  const dt = t - k0;

  if (b && b.data) {
    const B = b.data, h = SNAP_STEP, s = dt / h, s2 = s * s, s3 = s2 * s;
    const h00 = 2 * s3 - 3 * s2 + 1, h10 = (s3 - 2 * s2 + s) * h, h01 = -2 * s3 + 3 * s2, h11 = (s3 - s2) * h;
    for (let i = 0; i < n; i++) {
      const j = i * 6;
      const x0 = A[j];
      if (x0 !== x0) { out[i * 3] = out[i * 3 + 1] = out[i * 3 + 2] = 0; continue; }   // NaN: hide inside Earth
      const x = h00 * x0 + h10 * A[j + 3] + h01 * B[j] + h11 * B[j + 3];
      const y = h00 * A[j + 1] + h10 * A[j + 4] + h01 * B[j + 1] + h11 * B[j + 4];
      const z = h00 * A[j + 2] + h10 * A[j + 5] + h01 * B[j + 2] + h11 * B[j + 5];
      out[i * 3] = x / R; out[i * 3 + 1] = z / R; out[i * 3 + 2] = -y / R;
    }
  } else {
    for (let i = 0; i < n; i++) {
      const j = i * 6;
      if (A[j] !== A[j]) { out[i * 3] = out[i * 3 + 1] = out[i * 3 + 2] = 0; continue; }
      out[i * 3] = (A[j] + A[j + 3] * dt) / R;
      out[i * 3 + 1] = (A[j + 2] + A[j + 5] * dt) / R;
      out[i * 3 + 2] = -(A[j + 1] + A[j + 4] * dt) / R;
    }
  }
  earthView.positionsUpdated();
}

// ---------------------------------------------------------------------------
// Selected object: orbit ring / Earth-relative path / marker / live state
// ---------------------------------------------------------------------------
function onSelectionChanged(sat) {
  if (!earthView) return;
  selTrack = null;
  clearEncounter();
  earthView.ring.visible = earthView.path.visible = false;
  earthView.setReentryGround(null);
  earthView.setMarker(earthView.marker, null);
  $('satLabel').hidden = true;
  lastStateFetch = 0;
  earthView.setFocusMode(!!sat);
  if (sat) loadSelectedTrack(true);
}

async function loadSelectedTrack(fly = false) {
  if (!selectedNorad || selTrackLoading) return;
  selTrackLoading = true;
  const norad = selectedNorad;
  const t = simNow();
  try {
    const tr = await fetchJSON(`/api/satellite/${norad}/track?t=${t}`);
    if (norad !== selectedNorad) return;
    selTrack = tr;
    earthView.setLine(earthView.ring, tr.inertial_ecef_km.concat([tr.inertial_ecef_km[0]]));
    earthView.setLine(earthView.path, tr.ground_ecef_km);
    applyViewMode();
    if (fly) focusSelected();
  } catch (e) {
    console.warn('Track unavailable', e);
  } finally {
    selTrackLoading = false;
  }
}

function trackPosition(t) {
  if (!selTrack) return null;
  const ts = selTrack.ground_t_unix, pts = selTrack.ground_ecef_km;
  if (t < ts[0] || t > ts[ts.length - 1]) return null;
  const step = ts[1] - ts[0];
  const i = Math.min(ts.length - 2, Math.floor((t - ts[0]) / step));
  const a = pts[i], b = pts[i + 1];
  if (!a || !b) return null;
  const f = (t - ts[i]) / step;
  return ecefToScene([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]);
}

function applyViewMode() {
  const has = !!selTrack && !encounter;
  earthView.ring.visible = has && viewMode === 'inertial';
  earthView.path.visible = has && viewMode === 'ground';
}

function initViewMode() {
  document.querySelectorAll('#viewMode button').forEach((b) => {
    b.addEventListener('click', () => {
      viewMode = b.dataset.mode;
      document.querySelectorAll('#viewMode button').forEach((x) => x.classList.toggle('active', x === b));
      applyViewMode();
    });
  });
}

function updateSelected(t) {
  if (!selectedNorad || encounter) return;
  if (!selTrack) return;
  const P = selTrack.period_minutes * 60;
  if (t < selTrack.at_unix - 0.7 * P || t > selTrack.at_unix + 0.7 * P) loadSelectedTrack();

  // The inertial ring is fixed in space, so it turns westward in the Earth-fixed frame
  earthView.ring.rotation.y = -OMEGA_EARTH * (t - selTrack.at_unix);

  const p = trackPosition(t);
  earthView.setMarker(earthView.marker, p);
  earthView.placeLabel($('satLabel'), p, selectedSatData ? selectedSatData.name : '');
  pollLiveState(t);
}

// Refresh the details panel's altitude, speed and sub-point (at most every 2 s)
function pollLiveState(t) {
  const nowReal = performance.now();
  if (!selectedNorad || stateFetching || nowReal - lastStateFetch < 2000) return;
  lastStateFetch = nowReal;
  stateFetching = true;
  fetchJSON(`/api/satellite/${selectedNorad}/state?t=${t}`)
    .then(updateLiveState).catch(() => {}).finally(() => { stateFetching = false; });
}

// Look at the selected object from about 35 degrees off its orbit plane, so the
// orbit reads as an ellipse instead of an edge-on line.
function focusSelected() {
  if (encounter && encounter.tcaPoint) return earthView.flyToScenePoint(encounter.tcaPoint, 2.2);
  const p = trackPosition(simNow());
  if (!p) {
    if (typeof reShown !== 'undefined' && reShown) earthView.flyTo(earthView.camLat, earthView.camLon, 4.3);
    else if (typeof activeConst !== 'undefined' && activeConst) fitConstellation();
    return;
  }
  const ring = selTrack.inertial_ecef_km;
  const n = ecefToScene(ring[0]).cross(ecefToScene(ring[1])).normalize();
  if (n.dot(earthView.camera.position) < 0) n.negate();
  const tilt = 0.45;
  earthView.flyToScenePoint(p.clone().normalize().multiplyScalar(Math.cos(tilt)).add(n.multiplyScalar(Math.sin(tilt))));
}

// ---------------------------------------------------------------------------
// Conjunction overlay on the main globe
// ---------------------------------------------------------------------------
async function focusEvent(ev) {
  if (!analysisResult) return;
  const span = 15;
  try {
    const tr = await fetchJSON(`/api/encounter/${analysisResult.input_norad}/${ev.candidate_norad}?tca=${encodeURIComponent(ev.tca_utc)}&span_min=${span}&step_s=10`);
    const tca = Date.parse(ev.tca_utc) / 1000;
    encounter = { ev, tr, t0: tca - span * 60, step: 10, tca };
    const color = new THREE.Color(getComputedStyle(document.documentElement).getPropertyValue(`--risk-${ev.risk_level.toLowerCase()}`).trim());
    earthView.encB.material.color = color;
    earthView.markerB.material.color = color;
    earthView.setLine(earthView.encA, tr.primary_ecef_km);
    earthView.setLine(earthView.encB, tr.secondary_ecef_km);
    earthView.encA.visible = earthView.encB.visible = true;
    const mid = Math.floor(tr.primary_ecef_km.length / 2);
    encounter.tcaPoint = ecefToScene(tr.primary_ecef_km[mid]);
    $('satLabel2').style.color = `#${color.getHexString()}`;
    applyViewMode();
    setSim(tca - 90, { play: true });
    lastStateFetch = 0;
    sim.speed = 1; $('speedSel').value = '1';
    earthView.flyToScenePoint(encounter.tcaPoint, 2.2);
  } catch (e) {
    console.warn('Encounter overlay unavailable', e);
  }
}

function clearEncounter() {
  encounter = null;
  earthView.encA.visible = earthView.encB.visible = false;
  earthView.setMarker(earthView.markerB, null);
  $('satLabel2').hidden = true;
  document.querySelectorAll('.conj-item.active').forEach((el) => el.classList.remove('active'));
  applyViewMode();
}

function encounterPoint(arr, t) {
  const e = encounter;
  const x = (t - e.t0) / e.step;
  if (x < 0 || x > arr.length - 1) return null;
  const i = Math.min(arr.length - 2, Math.floor(x)), f = x - i;
  const a = arr[i], b = arr[i + 1];
  return ecefToScene([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]);
}

function updateEncounter(t) {
  if (!encounter) return;
  const pa = encounterPoint(encounter.tr.primary_ecef_km, t);
  const pb = encounterPoint(encounter.tr.secondary_ecef_km, t);
  earthView.setMarker(earthView.marker, pa);
  earthView.setMarker(earthView.markerB, pb);
  earthView.placeLabel($('satLabel'), pa, analysisResult ? analysisResult.input_name : '');
  pollLiveState(t);
  // Offset the second label below the first one so they do not overlap at TCA
  earthView.placeLabel($('satLabel2'), pb, encounter.ev.candidate_name);
  if (!pa && !pb && t > encounter.tca + 900) {
    // Left the encounter window: go back to the normal selected view
    clearEncounter();
  }
}

// ---------------------------------------------------------------------------
// Frame loop and UI text
// ---------------------------------------------------------------------------
function frame(now) {
  const t = simNow();
  interpolateCloud(t);
  updateSelected(t);
  updateEncounter(t);

  if (now - lastUiUpdate > 200) {
    lastUiUpdate = now;
    const d = new Date(t * 1000);
    setText('simTime', d.toISOString().slice(11, 19));
    setText('simDate', `${String(d.getUTCDate()).padStart(2, '0')} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`);
    const frac = (t - windowStart) / (windowHours * 3600);
    const slider = $('timeSlider');
    if (!sim.dragging) slider.value = String(Math.max(0, Math.min(windowHours * 60, (t - windowStart) / 60)));
    slider.style.setProperty('--p', `${Math.max(0, Math.min(100, frac * 100))}%`);
    const live = isLive();
    $('nowBtn').classList.toggle('idle', !live);
    let caption = (typeof reCaption === 'function' && reCaption())
      || (activeConst ? `${activeConst.label} · ${activeConst.count.toLocaleString()} satellites` : 'Current prediction');
    if (typeof debrisCaption === 'function' && debrisCaption()) caption = debrisCaption();
    else if (encounter) caption = `Close approach · ${encounter.ev.candidate_name}`;
    else if (!sim.playing) caption = `Paused · T${frac >= 0 ? '+' : ''}${(frac * windowHours).toFixed(2)} h`;
    else if (!live) caption = `Forecast · T${frac >= 0 ? '+' : ''}${(frac * windowHours).toFixed(2)} h · ${sim.speed}×`;
    setText('viewCaption', caption);
  }
}

function renderTimelineMarks(data) {
  const box = $('tlMarks');
  if (!data) { box.innerHTML = ''; return; }
  const span = windowHours * 3600;
  box.innerHTML = data.events
    .filter((e) => ['CRITICAL', 'HIGH', 'MEDIUM'].includes(e.risk_level))
    .map((e) => {
      const f = (Date.parse(e.tca_utc) / 1000 - windowStart) / span;
      if (f < 0 || f > 1) return '';
      return `<span class="tl-mark ${e.risk_level}" style="left:${(f * 100).toFixed(3)}%" title="${escapeHtml(e.candidate_name)} · ${e.min_distance_km.toFixed(2)} km"></span>`;
    }).join('');
}

function initGlobe() {
  earthView = new EarthView($('globeCanvas'));
  earthView.onFrame(frame);
  initSunLighting(earthView);
  earthView.onPick = (idx) => {
    if (!catalogIndex) return;
    selectSatellite(catalogIndex.norad_ids[idx]);
  };
  initViewMode();
}
