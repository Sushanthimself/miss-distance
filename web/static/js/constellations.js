// Kessler Lookout — constellation picker: highlight one constellation on the globe,
// filter the catalog list to it and summarise its orbital shells.

let constellations = [];     // [{ key, label, operator, purpose, count }]
let activeConst = null;      // summary of the shown constellation, including norad_ids
let activeConstIdx = null;   // its members' catalog indices (positions.bin order)

function fmtKm(km) {
  return `${Math.round(km).toLocaleString()} km`;
}

async function loadConstellations() {
  try {
    constellations = (await fetchJSON('/api/constellations')).constellations;
  } catch (e) {
    console.warn('Constellations unavailable', e);
    constellations = [];
  }
  const sel = $('constSelect');
  sel.innerHTML = '<option value="">All objects</option>' + constellations.map((c) =>
    `<option value="${c.key}">${escapeHtml(c.label)} (${c.count.toLocaleString()})</option>`).join('');
  // Keep the current choice across catalog reloads, re-reading its members
  if (activeConst) {
    if (constellations.some((c) => c.key === activeConst.key)) await setConstellation(activeConst.key, { keepView: true });
    else await setConstellation('');
  }
}

async function setConstellation(key, { keepView = false } = {}) {
  key = key || '';
  const sel = $('constSelect');
  sel.value = key;
  sel.classList.toggle('on', !!key);
  currentConstellation = key;
  displayLimit = 200;
  syncConstellationUrl(key);

  if (!key) {
    activeConst = activeConstIdx = null;
    applyConstellationHighlight();
    renderRightPanel();
    await reloadList();
    return;
  }
  try {
    activeConst = await fetchJSON(`/api/constellations/${key}`);
  } catch (e) {
    alert('Could not load the constellation: ' + e.message);
    return setConstellation('');
  }
  applyConstellationHighlight();
  if (selectedNorad) clearSelection();   // the summary takes over the right panel
  else renderRightPanel();
  if (!keepView) fitConstellation();
  await reloadList();
  $('satList').scrollTop = 0;
}

function applyConstellationHighlight() {
  if (typeof earthView === 'undefined' || !earthView) return;
  activeConstIdx = null;
  if (activeConst && catalogIndex) {
    const idx = [];
    for (const id of activeConst.norad_ids) {
      const i = noradToIndex.get(id);
      if (i !== undefined) idx.push(i);
    }
    activeConstIdx = Int32Array.from(idx);
  }
  // The re-entry watch owns the highlight while its tab is open
  if (typeof reShown !== 'undefined' && reShown) { applyReentryHighlight(); return; }
  earthView.setHighlight(activeConstIdx);
  updateConstPositioned();
}

// Zoom out far enough to see the whole constellation (GPS sits at 4 Earth radii)
function fitConstellation() {
  if (!activeConst || !earthView) return;
  const a = activeConst.altitude_km;
  const r = 1 + (a ? a.median : 500) / R_EARTH_KM;
  earthView.flyTo(earthView.camLat, earthView.camLon, Math.max(4.3, Math.min(14, r * 3.1)));
}

function clearTool() {
  if (typeof clearDebrisCloud === 'function' && clearDebrisCloud()) return;
  if (selectedNorad) clearSelection();
  else if (typeof reShown !== 'undefined' && reShown) showTab('catalog');
  else if (activeConst) setConstellation('');
}

// Right panel: object details when something is selected, else the re-entry
// summary (while its tab is open), else the constellation summary
function renderRightPanel() {
  const showRe = typeof reShown !== 'undefined' && reShown && !selectedNorad;
  const showConst = !showRe && !!activeConst && !selectedNorad;
  $('constSummary').hidden = !showConst;
  $('reSummary').hidden = !showRe;
  $('detailsEmpty').hidden = !!selectedNorad || showConst || showRe;
  setText('rightTitle', showRe ? 'Re-entry watch' : showConst ? 'Constellation' : 'Object details');
  if (showConst) renderConstSummary();
  if (showRe) renderReSummary();
}

function renderConstSummary() {
  const c = activeConst;
  const a = c.altitude_km;
  const maxShell = Math.max(1, ...c.shells.map((s) => s.count));
  $('constSummary').innerHTML = `
    <span class="type-badge">CONSTELLATION</span>
    <h2 class="obj-title">${escapeHtml(c.label)}</h2>
    <div class="obj-sub">${escapeHtml(c.operator)} · ${escapeHtml(c.purpose)}</div>
    <div class="callout">${c.count.toLocaleString()} satellites highlighted on the globe. Click one to see its details.</div>
    <dl class="kv">
      <dt>Satellites</dt><dd>${c.count.toLocaleString()}</dd>
      <dt>Positioned</dt><dd id="constPositioned">—</dd>
      <dt>Operator</dt><dd>${escapeHtml(c.operator)}</dd>
      <dt>Purpose</dt><dd>${escapeHtml(c.purpose)}</dd>
      <dt>Altitude</dt><dd>${a ? `${fmtKm(a.median)} median<br><span class="dim">${fmtKm(a.min)} – ${fmtKm(a.max)}</span>` : '—'}</dd>
    </dl>
    <div class="section">
      <div class="section-head"><span>Orbital shells</span><span class="tag">INCL. · ALTITUDE</span></div>
      ${c.shells.map((s) => `
        <div class="shell-row">
          <span class="shell-name">${s.inclination_deg.toFixed(1)}° · ${fmtKm(s.altitude_km)}</span>
          <span class="rs-bar"><div style="width:${(s.count / maxShell) * 100}%"></div></span>
          <span class="rs-n">${s.count.toLocaleString()}</span>
        </div>`).join('')}
      ${c.other_count ? `<div class="fine">${c.other_count.toLocaleString()} more sit between shells, for example while raising or lowering their orbit.</div>` : ''}
    </div>
    <div class="fine">Members are recognised from catalog names; debris and rocket bodies are left out.
      Altitude is the mean of perigee and apogee from each TLE.</div>
    <button class="btn-ghost wide" type="button" onclick="setConstellation('')">Show all objects</button>`;
  updateConstPositioned();
}

// How many members have a valid SGP4 position in the snapshot on screen
function updateConstPositioned() {
  const el = $('constPositioned');
  if (!el || !activeConstIdx || typeof snaps === 'undefined') return;
  const s = snaps.get(shownSnap);
  if (!s || !s.data) return;
  let n = 0;
  for (const i of activeConstIdx) if (s.data[i * 6] === s.data[i * 6]) n++;   // NaN check
  el.textContent = `${n.toLocaleString()} at displayed time`;
}

function onSnapshotShown() {
  if (activeConst) updateConstPositioned();
}

// Shareable link: ?constellation=starlink
function syncConstellationUrl(key) {
  const url = new URL(location.href);
  if (key) url.searchParams.set('constellation', key);
  else url.searchParams.delete('constellation');
  history.replaceState(null, '', url);
}

function initConstellations() {
  $('constSelect').addEventListener('change', (e) => setConstellation(e.target.value));
}
