// Kessler Lookout — shared state, API helpers, catalog list, object details, TLE import

let selectedNorad = null;
let selectedSatData = null;
let analysisResult = null;
let activeRiskFilter = 'ALL';      // report table filter
let catalogStatus = null;

let currentQuery = '';
let currentType = 'ALL';
let currentConstellation = '';
let displayLimit = 200;
let listTotal = 0;
let listLoading = false;
let searchTimeout = null;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function $(id) { return document.getElementById(id); }

function setText(id, text) {
  const el = $(id);
  if (el) el.textContent = text;
}

function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function fetchJSON(url, opts = {}) {
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new Error((data && data.error) || `API error ${res.status}`);
  return data;
}

function typeLabel(t) {
  return { PAYLOAD: 'Payload', DEBRIS: 'Debris', ROCKET_BODY: 'Rocket body', UNKNOWN: 'Unclassified' }[t] || t || '—';
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function fmtUtc(unix, withSeconds = false) {
  const d = new Date(unix * 1000);
  const hm = d.toISOString().slice(11, withSeconds ? 19 : 16);
  return `${String(d.getUTCDate()).padStart(2, '0')} ${MONTHS[d.getUTCMonth()]}, ${hm} UTC`;
}

function fmtAge(days) {
  const a = Math.abs(days);
  if (a < 1 / 24) return `${Math.round(a * 1440)} min`;
  if (a < 2) return `${(a * 24).toFixed(0)}h`;
  return `${a.toFixed(a < 10 ? 1 : 0)} d`;
}

// Real-time UTC clock in the header
function updateClock() { setText('clock', new Date().toISOString().slice(11, 19)); }
setInterval(updateClock, 1000);
updateClock();

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
const TABS = { catalog: ['tabCatalog', 'panelCatalog'], conj: ['tabConj', 'panelConj'], reentry: ['tabReentry', 'panelReentry'] };

function showTab(name) {
  for (const [key, [tab, panel]] of Object.entries(TABS)) {
    const on = key === name;
    $(tab).classList.toggle('active', on);
    $(tab).setAttribute('aria-selected', String(on));
    $(panel).hidden = !on;
  }
  if (typeof setReentryShown === 'function') setReentryShown(name === 'reentry');
}

// ---------------------------------------------------------------------------
// Catalog status, header and KPIs
// ---------------------------------------------------------------------------
async function loadCatalogStatus() {
  try {
    catalogStatus = await fetchJSON('/api/catalog/status');
    catalogStatus.loadedWall = Date.now() / 1000;
  } catch (e) {
    setText('sourceText', 'CATALOG UNAVAILABLE');
    return null;
  }
  const c = catalogStatus;
  const file = (c.path || 'catalog').split('/').pop();
  setText('kpiObjects', (c.object_count || 0).toLocaleString());
  setText('catalogCount', (c.object_count || 0).toLocaleString());
  setText('kpiObjectsNote', `TLE elements · ${file}`);

  const pill = $('sourcePill');
  const age = c.median_age_days;
  if (c.stale) {
    pill.className = 'pill pill-amber';
    setText('sourceText', `TLE · ${Math.round(age)} D OLD`);
    $('staleBanner').hidden = false;
    $('staleBanner').innerHTML = `&#9888; ${escapeHtml(c.forecast_start_note)}`;
  } else {
    pill.className = 'pill pill-green';
    setText('sourceText', `TLE · ${file.toUpperCase()}`);
    $('staleBanner').hidden = true;
  }
  pill.title = `Median TLE epoch ${c.median_epoch_utc} · newest ${c.newest_epoch_utc}`;
  return c;
}

async function refreshData() {
  const btn = $('refreshBtn');
  btn.disabled = true;
  try {
    catalogStatus = await fetchJSON('/api/catalog/reload', { method: 'POST' });
    await loadCatalogStatus();
    await reloadPositions();
    await loadConstellations();
    await reloadList();
    await loadReentries();
  } catch (e) {
    alert('Refresh failed: ' + e.message);
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Catalog list
// ---------------------------------------------------------------------------
async function loadCatalog(query = '', limit = 200, type = 'ALL', constellation = '') {
  const params = new URLSearchParams({ limit });
  if (query) params.set('q', query);
  if (type && type !== 'ALL') params.set('type', type);
  if (constellation) params.set('constellation', constellation);
  return fetchJSON(`/api/catalog?${params}`);
}

async function reloadList() {
  listLoading = true;
  try {
    const data = await loadCatalog(currentQuery, displayLimit, currentType, currentConstellation);
    listTotal = data.total_matches;
    renderSatList(data.satellites, data.total_matches, data.total_catalog);
  } catch (e) {
    $('satList').innerHTML = `<div class="list-status">Could not load the catalog: ${escapeHtml(e.message)}</div>`;
  } finally {
    listLoading = false;
  }
}

function renderSatList(sats, total, totalCatalog) {
  const box = $('satList');
  if (!sats.length) {
    box.innerHTML = `<div class="list-status">${currentQuery ? `No objects match “${escapeHtml(currentQuery)}”` : 'No objects'}</div>`;
  } else {
    const keepScroll = box.scrollTop;
    box.innerHTML = sats.map((s) => `
      <button class="obj-item ${s.norad_id === selectedNorad ? 'active' : ''}" type="button" id="sat-${s.norad_id}"
        onclick="selectSatellite(${s.norad_id})">
        <span class="obj-type-dot t-${s.object_type}" aria-hidden="true"></span>
        <span class="obj-main">
          <span class="obj-name-row">${escapeHtml(s.name)}${s.is_custom ? '<span class="obj-tag">IMPORTED</span>' : ''}</span>
          <span class="obj-meta" style="display:block">NORAD ${s.norad_id}<span class="sep">·</span>${typeLabel(s.object_type)}</span>
        </span>
        <span class="chev" aria-hidden="true">›</span>
      </button>`).join('');
    box.scrollTop = keepScroll;
  }
  setText('listFoot', `${sats.length.toLocaleString()} of ${total.toLocaleString()} objects`);
  if (totalCatalog) setText('catalogCount', totalCatalog.toLocaleString());
}

function onSearchInput(value, immediate = false) {
  clearTimeout(searchTimeout);
  currentQuery = (value || '').trim();
  displayLimit = 200;
  searchTimeout = setTimeout(async () => {
    await reloadList();
    $('satList').scrollTop = 0;
    // Enter on an exact NORAD ID selects it straight away
    if (immediate && /^\d+$/.test(currentQuery)) {
      const first = document.querySelector('#satList .obj-item');
      if (first && first.id === `sat-${currentQuery}`) selectSatellite(Number(currentQuery));
    }
  }, immediate ? 0 : 160);
}

function initCatalogControls() {
  $('searchInput').addEventListener('input', (e) => onSearchInput(e.target.value));
  document.querySelectorAll('#typeChips .chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('#typeChips .chip').forEach((c) => c.classList.toggle('active', c === chip));
      currentType = chip.dataset.type;
      displayLimit = 200;
      reloadList();
    });
  });
  // Infinite scroll
  $('satList').addEventListener('scroll', (e) => {
    const el = e.target;
    if (!listLoading && el.scrollTop + el.clientHeight > el.scrollHeight - 300 && displayLimit < listTotal) {
      displayLimit += 200;
      reloadList();
    }
  });
}

// ---------------------------------------------------------------------------
// Selection and details
// ---------------------------------------------------------------------------
async function selectSatellite(noradId, satOverride = null) {
  let sat = satOverride;
  if (!sat) {
    try {
      sat = await fetchJSON(`/api/satellite/${noradId}`);
    } catch (e) {
      alert('Could not load object: ' + e.message);
      return;
    }
  }
  selectedNorad = Number(noradId);
  selectedSatData = sat;

  document.querySelectorAll('#satList .obj-item, #reList .obj-item').forEach((el) => {
    el.classList.toggle('active', el.id === `sat-${noradId}` || el.id === `re-${noradId}`);
  });
  const item = $(`sat-${noradId}`);
  if (item) item.scrollIntoView({ block: 'nearest' });
  const reItem = $(`re-${noradId}`);
  if (reItem) reItem.scrollIntoView({ block: 'nearest' });

  renderDetails(sat);
  renderRiskSummary();
  if (typeof loadDecay === 'function') loadDecay(selectedNorad);
  if (typeof loadObjectEnvironment === 'function') loadObjectEnvironment(selectedNorad);
  if (typeof loadSun === 'function') { sunReport = null; $('sunBox').innerHTML = '<div class="fine">Computing…</div>'; loadSun(selectedNorad); }
  if (typeof onSelectionChanged === 'function') onSelectionChanged(sat);
}

function clearSelection() {
  selectedNorad = null;
  selectedSatData = null;
  document.querySelectorAll('#satList .obj-item.active, #reList .obj-item.active').forEach((el) => el.classList.remove('active'));
  $('details').hidden = true;
  renderRightPanel();
  if (typeof onSelectionChanged === 'function') onSelectionChanged(null);
}

function kvRows(rows) {
  return rows.map(([k, v, id]) => `<dt>${k}</dt><dd${id ? ` id="${id}"` : ''}>${v}</dd>`).join('');
}

function renderDetails(sat) {
  $('detailsEmpty').hidden = true;
  $('constSummary').hidden = true;
  $('reSummary').hidden = true;
  $('details').hidden = false;
  setText('rightTitle', 'Object details');
  const badge = $('dType');
  badge.textContent = typeLabel(sat.object_type).toUpperCase();
  badge.className = `type-badge ${sat.object_type}`;
  setText('dName', sat.name);
  setText('dSub', sat.is_custom ? 'Imported TLE elements' : 'TLE orbital elements');

  $('dKv').innerHTML = kvRows([
    ['NORAD', sat.norad_id],
    ['Int. designator', sat.intl_designator || '—'],
    ['Type', typeLabel(sat.object_type)],
    ['Constellation', sat.constellation
      ? `<button class="link" type="button" onclick="setConstellation('${sat.constellation}')" title="Show every ${escapeHtml(sat.constellation_label)} satellite">${escapeHtml(sat.constellation_label)} ›</button>`
      : '—'],
    ...(sat.physical && sat.physical.ops_status ? [['Status', escapeHtml(sat.physical.ops_status)]] : []),
    ['Altitude', '—', 'dAlt'],
    ['Speed', '—', 'dSpeed'],
    ['Sub-point', '—', 'dSubpoint'],
    ['Perigee / apogee', `≈ ${Math.round(sat.perigee_km)} / ${Math.round(sat.apogee_km)} km`],
    ['Period', sat.period_minutes ? `${sat.period_minutes.toFixed(1)} min` : '—'],
    ['Inclination', `${sat.inclination_deg.toFixed(2)}°`],
    ['Eccentricity', sat.eccentricity.toFixed(7)],
    ['Elements epoch', `${(sat.epoch_utc || '').replace('T', ' ').replace('Z', '')} UTC<br><span class="dim" id="dEpochAge"></span>`],
    ['Elements from', escapeHtml(sat.source_file || '—')],
  ]);
  $('dMore').innerHTML = kvRows([
    ['Semi-major axis', `${sat.semi_major_axis_km.toFixed(1)} km`],
    ['Mean motion', `${sat.mean_motion_revday.toFixed(8)} rev/day`],
    ['RAAN', sat.raan_deg != null ? `${sat.raan_deg.toFixed(4)}°` : '—'],
    ['Arg. of perigee', sat.arg_perigee_deg != null ? `${sat.arg_perigee_deg.toFixed(4)}°` : '—'],
    ['Mean anomaly', sat.mean_anomaly_deg != null ? `${sat.mean_anomaly_deg.toFixed(4)}°` : '—'],
    ['B* drag term', sat.bstar != null ? sat.bstar.toExponential(4) : '—'],
    ['Revolution #', sat.rev_number ?? '—'],
    ...physicalRows(sat.physical),
  ]);
  updateElementsAge();
}

function physicalRows(p) {
  if (!p) return [];
  const src = (s, fam) => `<span class="dim">${fam ? escapeHtml(fam) : escapeHtml(s)}${fam ? '' : ' estimate'}</span>`;
  const mass = p.mass_kg >= 1000 ? `${Math.round(p.mass_kg).toLocaleString()} kg` : `${+p.mass_kg.toPrecision(3)} kg`;
  return [
    ['Size (radius)', `${+p.radius_m.toPrecision(3)} m<br>${p.radius_source === 'RCS'
      ? `<span class="dim">from radar cross-section ${p.rcs_m2.toPrecision(3)} m²</span>` : src(p.radius_source, p.family)}`],
    ['Mass', `${mass}<br>${src(p.mass_source === 'RCS' ? 'size' : p.mass_source, p.family)}`],
    ...(p.launch_date ? [['Launched', p.launch_date + (p.owner ? ` · ${escapeHtml(p.owner)}` : '')]] : []),
  ];
}

// Elements age relative to the displayed (simulated) time
function updateElementsAge() {
  if (!selectedSatData || typeof simNow !== 'function') return;
  const epoch = Date.parse(selectedSatData.epoch_utc) / 1000;
  const ageDays = (simNow() - epoch) / 86400;
  setText('dEpochAge', `${fmtAge(ageDays)} ${ageDays >= 0 ? 'old' : 'before epoch'} at displayed time`);
  const call = $('dCallout');
  if (Math.abs(ageDays) > 7) {
    call.className = 'callout warn';
    call.textContent = `Elements are ${fmtAge(ageDays)} from the displayed time: positions are unreliable.`;
  } else {
    call.className = 'callout';
    call.textContent = 'Propagated with SGP4 from recent elements';
  }
}

function updateLiveState(st) {
  if (!st || st.norad_id !== selectedNorad) return;
  setText('dAlt', `${Math.round(st.alt_km).toLocaleString()} km`);
  setText('dSpeed', `${st.speed_kms.toFixed(2)} km/s`);
  const lat = `${Math.abs(st.lat_deg).toFixed(2)}°${st.lat_deg >= 0 ? 'N' : 'S'}`;
  const lon = `${Math.abs(st.lon_deg).toFixed(2)}°${st.lon_deg >= 0 ? 'E' : 'W'}`;
  setText('dSubpoint', `${lat}, ${lon}`);
  setText('dFine', `Altitude, inertial speed and sub-point at ${new Date(st.t_unix * 1000).toISOString().slice(11, 19)} UTC from SGP4. Perigee / apogee are approximate mean-orbit altitudes.`);
  updateElementsAge();
}

// ---------------------------------------------------------------------------
// TLE import
// ---------------------------------------------------------------------------
function openTleModal() {
  $('tleModal').classList.add('visible');
  $('tleErrorMsg').style.display = 'none';
  setTimeout(() => $('tleTextArea').focus(), 50);
}

function closeTleModal(event) {
  if (event && event.target !== event.currentTarget) return;
  $('tleModal').classList.remove('visible');
}

function loadSampleTle() {
  $('tleTextArea').value = `0 STARLINK-32648
1 62301U 24239A   26221.63251098  .00008157  00000-0  25227-3 0  9991
2 62301  53.1592 189.0689 0001711  91.9214 268.1984 15.34404431 93005`;
}

function handleTleFileUpload(e) {
  const file = e.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = (evt) => { $('tleTextArea').value = evt.target.result; $('tleErrorMsg').style.display = 'none'; };
  reader.onerror = () => { $('tleErrorMsg').textContent = 'Could not read the selected file.'; $('tleErrorMsg').style.display = 'block'; };
  reader.readAsText(file);
  e.target.value = '';
}

async function submitCustomTle() {
  const text = $('tleTextArea').value.trim();
  const errEl = $('tleErrorMsg');
  const btn = $('tleImportBtn');
  errEl.style.display = 'none';
  if (!text) {
    errEl.textContent = 'Paste TLE text or choose a file first.';
    errEl.style.display = 'block';
    return;
  }
  btn.disabled = true;
  btn.textContent = 'Importing…';
  try {
    const job = await fetchJSON('/api/analyze_tle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tle_text: text, settings: currentSettings() }),
    });
    const sat = job.satellite;
    closeTleModal();
    $('searchInput').value = String(sat.norad_id);
    currentQuery = String(sat.norad_id);
    await reloadList();
    await selectSatellite(sat.norad_id, sat);
    await followJob(job);
  } catch (err) {
    errEl.textContent = 'Error: ' + err.message;
    errEl.style.display = 'block';
  } finally {
    btn.disabled = false;
    btn.textContent = 'Import & analyze';
  }
}
