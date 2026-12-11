// Kessler Lookout — re-entry watch: objects that atmospheric drag brings down soon,
// highlighted on the globe by urgency, and the orbital-decay estimate of the selected object.

const RE_STATUS = {
  PAST: { label: 'Probably down already', color: '#7f8c9d' },
  DUE: { label: 'Window open now', color: '#ff2d95' },
  '24H': { label: 'Next 24 hours', color: '#ff4d5e' },
  WEEK: { label: 'Next 7 days', color: '#ffb020' },
  MONTH: { label: 'Next 30 days', color: '#3ec5ff' },
  LATER: { label: 'Later', color: '#8da2bf' },
};
const RE_ORDER = ['PAST', 'DUE', '24H', 'WEEK', 'MONTH', 'LATER'];
const RE_HORIZON_LABEL = { 1: '24 hours', 7: '7 days', 30: '30 days', 90: '90 days', 365: '1 year' };
const RE_METHOD = {
  ndot: 'Measured decay rate (TLE ṅ)',
  bstar: 'B* drag term',
  elements: 'Perigee already below 85 km',
  none: '—',
};

let reData = null;         // /api/reentries response
let reDays = 30;
let reShown = false;       // the Re-entries tab is open
let reRequest = 0;
let decayData = null;      // /api/satellite/<id>/decay of the selected object

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------
function fmtSpan(days) {
  const d = Math.abs(days);
  if (d < 1 / 24) return `${Math.max(1, Math.round(d * 1440))} min`;
  if (d < 2) return `${(d * 24).toFixed(d < 0.5 ? 1 : 0)} h`;
  if (d < 60) return `${d.toFixed(d < 10 ? 1 : 0)} d`;
  if (d < 730) return `${Math.round(d / 30.44)} months`;
  return `${(d / 365.25).toFixed(1)} years`;
}

function fmtDate(unix, withTime = true) {
  const d = new Date(unix * 1000);
  const base = `${String(d.getUTCDate()).padStart(2, '0')} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
  return withTime ? `${base}, ${d.toISOString().slice(11, 16)} UTC` : base;
}

// "in 6 h", "due now", "≈ 3 d ago" for one prediction, seen from time t
function reRelative(o, t) {
  if (o.window_end_unix < t) return `≈ ${fmtSpan((t - o.predicted_unix) / 86400)} ago`;
  if (o.window_start_unix <= t) return 'due now';
  return `in ${fmtSpan((o.predicted_unix - t) / 86400)}`;
}

function reNow() {
  return typeof simNow === 'function' ? simNow() : Date.now() / 1000;
}

// ---------------------------------------------------------------------------
// Data
// ---------------------------------------------------------------------------
async function loadReentries(days = reDays) {
  reDays = days;
  document.querySelectorAll('#reHorizon .chip').forEach((c) => c.classList.toggle('active', Number(c.dataset.days) === days));
  const req = ++reRequest;
  if (!reData) $('reList').innerHTML = '<div class="list-status">Loading predictions…</div>';
  try {
    const data = await fetchJSON(`/api/reentries?days=${days}`);
    if (req !== reRequest) return;
    reData = data;
  } catch (e) {
    if (req !== reRequest) return;
    reData = null;
    $('reList').innerHTML = `<div class="list-status">Could not load predictions: ${escapeHtml(e.message)}</div>`;
    return;
  }
  const tc = $('reTabCount');
  tc.textContent = reData.count.toLocaleString();
  tc.hidden = false;
  setText('reCount', reData.count.toLocaleString());
  setText('reFoot', `From ${fmtUtc(reData.reference_unix)}`);
  renderReList();
  renderReTimelineMarks();
  if (reShown) {
    applyReentryHighlight();
    renderRightPanel();
    syncReentryUrl();
  }
}

// ---------------------------------------------------------------------------
// Tab, globe highlight and list
// ---------------------------------------------------------------------------
function setReentryShown(on) {
  if (reShown === on) return;
  reShown = on;
  applyReentryHighlight();
  if (on) {
    if (!reData) loadReentries();
    // everything in the list sits in low orbit: come in close if the camera is far out
    if (earthView && earthView.camDist > 6) earthView.flyTo(earthView.camLat, earthView.camLon, 4.3);
  }
  renderRightPanel();
  syncReentryUrl();
}

function applyReentryHighlight() {
  if (typeof earthView === 'undefined' || !earthView) return;
  if (!reShown) { applyConstellationHighlight(); return; }
  if (!reData || !catalogIndex) { earthView.setHighlight(null); return; }
  const idx = [], col = [];
  const c = new THREE.Color();
  for (const o of reData.objects) {
    const i = noradToIndex.get(o.norad_id);
    if (i === undefined) continue;
    idx.push(i);
    c.set(RE_STATUS[o.status].color);
    col.push(c.r, c.g, c.b);
  }
  // few objects: bigger dots over a fainter cloud so they stand out
  earthView.setHighlight(Int32Array.from(idx), Float32Array.from(col), { size: 7, fade: 0.07 });
}

function reGroups() {
  const groups = new Map(RE_ORDER.map((s) => [s, []]));
  for (const o of reData.objects) groups.get(o.status).push(o);
  return groups;
}

function renderReList() {
  const box = $('reList');
  if (!reData) return;
  if (!reData.objects.length) {
    box.innerHTML = `<div class="list-status">No re-entries predicted within ${RE_HORIZON_LABEL[reDays] || `${reDays} days`}.</div>`;
    return;
  }
  const t = reNow();
  let html = '';
  for (const [status, objs] of reGroups()) {
    if (!objs.length) continue;
    const st = RE_STATUS[status];
    html += `<div class="re-group" id="reg-${status}" style="--c:${st.color}"><span>${st.label}</span><span>${objs.length}</span></div>`;
    html += objs.map((o) => `
      <button class="obj-item re-item ${o.norad_id === selectedNorad ? 'active' : ''}" type="button" id="re-${o.norad_id}"
        onclick="selectSatellite(${o.norad_id})" title="${escapeHtml(o.name)} · ${fmtDate(o.predicted_unix)}">
        <span class="re-dot" style="--c:${st.color}" aria-hidden="true"></span>
        <span class="obj-main">
          <span class="obj-name-row">${escapeHtml(o.name)}</span>
          <span class="obj-meta" style="display:block">${typeLabel(o.object_type)}<span class="sep">·</span>${Math.round(o.perigee_km)} × ${Math.round(o.apogee_km).toLocaleString()} km${o.confidence === 'LOW' ? '<span class="sep">·</span><span class="re-low">rough</span>' : ''}</span>
        </span>
        <span class="re-when">
          <span class="re-rel" data-norad="${o.norad_id}" style="color:${st.color}">${reRelative(o, t)}</span>
          <span class="re-date">${fmtUtc(o.predicted_unix)}</span>
        </span>
      </button>`).join('');
  }
  box.innerHTML = html;
}

// Keep "in 6 h" labels current while the clock runs
function refreshReRelative() {
  if (!reShown || !reData) return;
  const t = reNow();
  const byId = new Map(reData.objects.map((o) => [o.norad_id, o]));
  document.querySelectorAll('#reList .re-rel').forEach((el) => {
    const o = byId.get(Number(el.dataset.norad));
    if (o) el.textContent = reRelative(o, t);
  });
  const next = $('reNextRel');
  if (next && next.dataset.norad) {
    const o = byId.get(Number(next.dataset.norad));
    if (o) next.textContent = reRelative(o, t);
  }
}
setInterval(refreshReRelative, 2000);

function renderReTimelineMarks() {
  const box = $('tlReMarks');
  if (!box) return;
  if (!reData || typeof windowStart === 'undefined') { box.innerHTML = ''; return; }
  const span = windowHours * 3600;
  box.innerHTML = reData.objects.map((o) => {
    const f = (o.predicted_unix - windowStart) / span;
    if (f < 0 || f > 1) return '';
    return `<span class="tl-mark re" style="left:${(f * 100).toFixed(3)}%; --c:${RE_STATUS[o.status].color}" title="Re-entry · ${escapeHtml(o.name)} · ${fmtUtc(o.predicted_unix)}"></span>`;
  }).join('');
}

function reCaption() {
  if (!reShown || !reData) return '';
  return `Re-entry watch · ${reData.count.toLocaleString()} objects · ${RE_HORIZON_LABEL[reDays] || `${reDays} d`}`;
}

// ---------------------------------------------------------------------------
// Right panel: summary when nothing is selected
// ---------------------------------------------------------------------------
function renderReSummary() {
  const box = $('reSummary');
  if (!reData) { box.innerHTML = '<div class="empty">Loading predictions…</div>'; return; }
  const groups = reGroups();
  const upcoming = reData.objects.filter((o) => o.status !== 'PAST');
  const next = upcoming[0];
  const maxN = Math.max(1, ...RE_ORDER.map((s) => groups.get(s).length));
  const types = reData.object_types || {};
  const horizon = RE_HORIZON_LABEL[reDays] || `${reDays} days`;
  box.innerHTML = `
    <span class="type-badge REENTRY">RE-ENTRY WATCH</span>
    <h2 class="obj-title">Next ${horizon}</h2>
    <div class="obj-sub">Atmospheric drag predictions from TLE decay rates</div>
    <div class="callout">${reData.count.toLocaleString()} objects are predicted to come down within ${horizon} of
      ${fmtUtc(reData.reference_unix)}. They are coloured by urgency on the globe; click one for its decay curve.</div>
    ${next ? `
    <button class="re-next" type="button" onclick="selectSatellite(${next.norad_id})">
      <span class="eyebrow">Next re-entry</span>
      <span class="re-next-name">${escapeHtml(next.name)}</span>
      <span class="re-next-when"><span id="reNextRel" data-norad="${next.norad_id}" style="color:${RE_STATUS[next.status].color}">${reRelative(next, reNow())}</span>
        · ${fmtUtc(next.predicted_unix)}</span>
    </button>` : ''}
    <div class="section">
      <div class="section-head"><span>When</span><span class="tag">± WINDOW</span></div>
      ${reHistogram()}
      ${RE_ORDER.filter((s) => groups.get(s).length).map((s) => `
        <div class="shell-row re-row" role="button" tabindex="0" onclick="scrollReGroup('${s}')"
             onkeydown="if(event.key==='Enter') scrollReGroup('${s}')">
          <span class="shell-name">${RE_STATUS[s].label}</span>
          <span class="rs-bar"><div style="width:${(groups.get(s).length / maxN) * 100}%; background:${RE_STATUS[s].color}"></div></span>
          <span class="rs-n">${groups.get(s).length.toLocaleString()}</span>
        </div>`).join('')}
    </div>
    <div class="section">
      <div class="section-head"><span>What</span><span class="tag">OBJECT TYPE</span></div>
      <dl class="kv">
        ${['PAYLOAD', 'ROCKET_BODY', 'DEBRIS', 'UNKNOWN'].filter((t) => types[t]).map((t) =>
          `<dt><span class="obj-type-dot t-${t}" style="display:inline-block;margin-right:6px"></span>${typeLabel(t)}</dt><dd>${types[t].toLocaleString()}</dd>`).join('')}
      </dl>
    </div>
    <div class="fine">Each orbit is decayed through NRLMSIS 2.1 air density averaged along the orbit, following the
      forecast solar cycle, with the drag strength calibrated from how fast the TLE says the orbit is already
      shrinking. Windows are ±30&nbsp;% of the time left (±50&nbsp;% when only B* is available or the orbit is highly
      elliptical): in a backtest against real re-entries, ±30&nbsp;% caught 9 in 10 uncontrolled objects. Satellites that use thrusters, such as active
      constellation members, can stay up longer or be brought down on purpose.</div>
    <button class="btn-ghost wide" type="button" onclick="showTab('catalog')">Back to the catalog</button>`;
}

// Re-entries per day (per week / month for longer horizons) from the reference time
function reHistogram() {
  const ref = reData.reference_unix;
  const binDays = reDays <= 1 ? 1 / 12 : reDays <= 30 ? 1 : reDays <= 90 ? 7 : 30.44;
  const nBins = Math.max(1, Math.ceil(reDays / binDays));
  const bins = new Array(nBins).fill(0);
  let before = 0;
  for (const o of reData.objects) {
    const d = (o.predicted_unix - ref) / 86400;
    if (d < 0) before++;
    else bins[Math.min(nBins - 1, Math.floor(d / binDays))]++;
  }
  const W = 300, H = 74, pad = 14, gap = 1;
  const all = [before, ...bins];
  const max = Math.max(1, ...all);
  const bw = (W - pad) / all.length;
  const colorAt = (k) => {
    if (k === 0) return RE_STATUS.PAST.color;
    const d = (k - 1) * binDays;
    return d < 1 ? RE_STATUS['24H'].color : d < 7 ? RE_STATUS.WEEK.color : d < 30 ? RE_STATUS.MONTH.color : RE_STATUS.LATER.color;
  };
  const bars = all.map((n, k) => {
    const h = n ? Math.max(2, (n / max) * (H - 22)) : 0;
    return `<rect x="${(pad + k * bw + gap / 2).toFixed(2)}" y="${(H - 12 - h).toFixed(2)}" width="${Math.max(1, bw - gap).toFixed(2)}" height="${h.toFixed(2)}" fill="${colorAt(k)}" rx="1"><title>${k === 0 ? 'Before the reference time' : `${fmtDate(ref + (k - 1) * binDays * 86400, binDays < 1)}`}: ${n}</title></rect>`;
  }).join('');
  const unit = binDays < 1 ? '2 h' : binDays === 1 ? 'day' : binDays === 7 ? 'week' : 'month';
  return `<svg class="re-hist" viewBox="0 0 ${W} ${H}" role="img" aria-label="Predicted re-entries per ${unit}">
      <line x1="${pad}" x2="${W}" y1="${H - 12}" y2="${H - 12}" class="axis" />
      ${bars}
      <text x="${pad}" y="${H - 2}">now</text>
      <text x="${W}" y="${H - 2}" text-anchor="end">+${RE_HORIZON_LABEL[reDays] || `${reDays} d`}</text>
      <text x="0" y="10">${max}</text>
    </svg>
    <div class="fine" style="margin-top:2px">Predicted re-entries per ${unit}. The first bar holds those already due.</div>`;
}

function scrollReGroup(status) {
  const el = $(`reg-${status}`);
  if (el) el.scrollIntoView({ block: 'start', behavior: 'smooth' });
}

// ---------------------------------------------------------------------------
// Details panel: orbital decay of the selected object
// ---------------------------------------------------------------------------
async function loadDecay(norad) {
  decayData = null;
  if (earthView) earthView.setReentryGround(null);
  $('decayBox').innerHTML = '<div class="fine">Estimating…</div>';
  try {
    const d = await fetchJSON(`/api/satellite/${norad}/decay`);
    if (norad !== selectedNorad) return;
    decayData = d;
    renderDecay(d);
  } catch (e) {
    if (norad === selectedNorad) $('decayBox').innerHTML = `<div class="fine">Decay estimate unavailable: ${escapeHtml(e.message)}</div>`;
  }
}

function renderDecay(d) {
  const box = $('decayBox');
  if (d.lifetime_days == null) {
    const msg = d.method === 'none'
      ? (d.notes.join(' ') || 'No usable drag information.')
      : `Stays up for more than ${d.horizon_years} years at the current decay rate.`;
    box.innerHTML = `<div class="decay-when">${d.method === 'none' && /negligible/.test(msg) ? 'Above the drag zone' : 'Long-lived orbit'}</div>
      <div class="fine" style="margin-top:6px">${escapeHtml(msg)}</div>`;
    return;
  }
  const st = RE_STATUS[d.status] || RE_STATUS.LATER;
  const half = (d.window_end_unix - d.window_start_unix) / 2 / 86400;
  const g = d.ground_track;
  // Draw the ground track only while the re-entry is within reach of the timeline (two weeks)
  if (earthView) earthView.setReentryGround(g && d.lifetime_days != null && Math.abs(d.predicted_unix - reNow()) < 14 * 86400 ? g : null);
  const f = d.f107;
  box.innerHTML = `
    <div class="decay-when">Re-entry ≈ ${fmtDate(d.predicted_unix)}</div>
    <div class="decay-rel" style="color:${st.color}"><span id="decayRel">${reRelative(d, reNow())}</span> · ± ${fmtSpan(half)}</div>
    ${decayChart(d)}
    <dl class="kv">
      <dt>Window</dt><dd>${fmtDate(d.window_start_unix)}<br>${fmtDate(d.window_end_unix)}</dd>
      <dt>Lifetime</dt><dd>${fmtSpan(d.lifetime_days)} <span class="dim">from the TLE epoch</span></dd>
      <dt>Drag from</dt><dd>${RE_METHOD[d.method] || d.method}</dd>
      <dt>Cd·A/m</dt><dd>${d.ballistic_m2kg ? `${d.ballistic_m2kg.toFixed(4)} m²/kg` : '—'}</dd>
      ${f ? `<dt>Solar flux</dt><dd>F10.7 ${Math.round(f.epoch)} → ${Math.round(f.reentry)} <span class="dim">· 81-day mean, epoch → re-entry</span></dd>` : ''}
      ${g ? `<dt>Could fall</dt><dd>${g.orbits_in_window > 1.5 ? `anywhere between ${g.lat_limit_deg.toFixed(0)}°N and ${g.lat_limit_deg.toFixed(0)}°S` : 'along the red track'} ${g.orbits_in_window <= 50 ? `<span class="dim">· window ≈ ${g.orbits_in_window} orbits</span>` : ''}</dd>` : ''}
      <dt>Confidence</dt><dd>${d.confidence === 'LOW' ? '<span class="re-low">Low</span>' : 'Medium'} <span class="dim">· ±${d.uncertainty_pct}% of time left</span></dd>
    </dl>
    ${d.notes.map((n) => `<div class="fine">${escapeHtml(n)}</div>`).join('')}
    ${d.atmosphere ? `<div class="fine dim">Atmosphere: ${escapeHtml(d.atmosphere.model)}.</div>` : ''}`;
}

function refreshDecayRelative() {
  const el = $('decayRel');
  if (el && decayData && decayData.norad_id === selectedNorad) el.textContent = reRelative(decayData, reNow());
}
setInterval(refreshDecayRelative, 2000);

// Perigee and apogee altitude from the TLE epoch down to re-entry, with the
// uncertainty window and the displayed time marked.
function decayChart(d) {
  const pts = d.curve || [];
  if (pts.length < 2) return '';
  const W = 300, H = 132, L = 34, R = 6, T = 8, B = 18;
  const t0 = pts[0][0], t1 = Math.max(d.window_end_unix, pts[pts.length - 1][0]);
  const maxPer = Math.max(...pts.map((p) => p[1]));
  const maxApo = Math.max(...pts.map((p) => p[2]));
  const top = Math.min(maxApo, Math.max(maxPer * 2, maxPer + 120));
  const yMax = Math.ceil(top / 50) * 50, yMin = 80;
  const x = (t) => L + ((t - t0) / (t1 - t0 || 1)) * (W - L - R);
  const y = (h) => T + (1 - (Math.min(h, yMax) - yMin) / (yMax - yMin)) * (H - T - B);
  const line = (k) => pts.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[k]).toFixed(1)}`).join('');
  const band = `${line(2)}${pts.slice().reverse().map((p) => `L${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join('')}Z`;
  const st = RE_STATUS[d.status] || RE_STATUS.LATER;
  const now = reNow();
  const showNow = now > t0 && now < t1;
  const spanDays = (t1 - t0) / 86400;
  const lbl = (t) => spanDays < 2 ? new Date(t * 1000).toISOString().slice(11, 16)
    : spanDays < 400 ? `${String(new Date(t * 1000).getUTCDate()).padStart(2, '0')} ${MONTHS[new Date(t * 1000).getUTCMonth()]}`
      : `${MONTHS[new Date(t * 1000).getUTCMonth()]} ${new Date(t * 1000).getUTCFullYear()}`;
  return `<svg class="decay-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Predicted perigee and apogee altitude until re-entry">
    <rect x="${x(d.window_start_unix).toFixed(1)}" y="${T}" width="${Math.max(1.5, x(d.window_end_unix) - x(d.window_start_unix)).toFixed(1)}" height="${H - T - B}" fill="${st.color}" opacity=".16" />
    <line x1="${L}" x2="${W - R}" y1="${y(120).toFixed(1)}" y2="${y(120).toFixed(1)}" class="grid" />
    <text x="${L - 4}" y="${(y(120) + 3).toFixed(1)}" text-anchor="end">120</text>
    <text x="${L - 4}" y="${T + 6}" text-anchor="end">${yMax}</text>
    <text x="2" y="${T + 6}">km</text>
    <path d="${band}" fill="var(--accent)" opacity=".12" />
    <path d="${line(2)}" class="apo" />
    <path d="${line(1)}" class="per" />
    <line x1="${x(d.predicted_unix).toFixed(1)}" x2="${x(d.predicted_unix).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="${st.color}" stroke-width="1.2" />
    ${showNow ? `<line x1="${x(now).toFixed(1)}" x2="${x(now).toFixed(1)}" y1="${T}" y2="${H - B}" class="now" /><text x="${(x(now) + 3).toFixed(1)}" y="${T + 6}" class="now-t">now</text>` : ''}
    <text x="${L}" y="${H - 5}">${lbl(t0)}</text>
    <text x="${W - R}" y="${H - 5}" text-anchor="end">${lbl(t1)}</text>
  </svg>
  <div class="decay-legend"><span class="per-k">Perigee</span><span class="apo-k">Apogee</span><span style="--c:${st.color}" class="win-k">Re-entry window</span></div>`;
}

// ---------------------------------------------------------------------------
// Links and start-up
// ---------------------------------------------------------------------------
function syncReentryUrl() {
  const url = new URL(location.href);
  if (reShown) url.searchParams.set('reentries', String(reDays));
  else url.searchParams.delete('reentries');
  history.replaceState(null, '', url);
}

function initReentries() {
  document.querySelectorAll('#reHorizon .chip').forEach((chip) => {
    chip.addEventListener('click', async () => {
      await loadReentries(Number(chip.dataset.days));
      $('reList').scrollTop = 0;
    });
  });
}
