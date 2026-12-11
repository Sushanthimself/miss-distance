// Kessler Lookout — settings, analysis jobs, risk summary, conjunctions tab, report table, export

const RISK_LEVELS = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'NEGLIGIBLE'];
const STAGE_LABELS = {
  queued: 'Queued…',
  running: 'Starting…',
  broad_phase: 'Broad phase · altitude-envelope filter',
  narrow_phase: 'Narrow phase · SGP4 propagation and TCA refinement',
  classification: 'Classifying risk',
  done: 'Done',
};
let sortState = { key: null, dir: 1 };
let configDefaults = null;
let conjFilter = 'ALL';
let jobRunning = false;

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------
const SETTING_FIELDS = {
  setHours: 'forecast_hours',
  setStep: 'time_step_seconds',
  setThreshold: 'miss_distance_threshold_km',
  setMargin: 'altitude_margin_km',
  setStart: 'start',
};

async function loadConfigDefaults() {
  try {
    const cfg = await fetchJSON('/api/config');
    configDefaults = cfg.defaults;
    resetSettings();
  } catch (e) {
    console.warn('Could not load config defaults', e);
  }
}

function resetSettings() {
  if (!configDefaults) return;
  for (const [id, key] of Object.entries(SETTING_FIELDS)) {
    const el = $(id);
    if (el) el.value = configDefaults[key];
  }
}

function currentSettings() {
  const out = {};
  for (const [id, key] of Object.entries(SETTING_FIELDS)) {
    const el = $(id);
    if (!el || el.value === '') continue;
    out[key] = key === 'start' ? el.value : Number(el.value);
  }
  return out;
}

function toggleSettings() {
  const d = $('settingsDrawer');
  d.hidden = !d.hidden;
  $('settingsToggle').setAttribute('aria-expanded', String(!d.hidden));
}

// ---------------------------------------------------------------------------
// Jobs
// ---------------------------------------------------------------------------
function setProgress(stage, pct) {
  setText('loadingStage', `${STAGE_LABELS[stage] || stage} · ${Math.round(pct || 0)}%`);
  $('progressFill').style.width = `${Math.max(2, pct || 0)}%`;
  $('progressBar').setAttribute('aria-valuenow', String(Math.round(pct || 0)));
}

async function waitForJob(job) {
  setProgress(job.stage || 'queued', job.progress || 0);
  while (job.status !== 'done' && job.status !== 'error') {
    await new Promise((r) => setTimeout(r, 350));
    job = await fetchJSON(`/api/jobs/${job.job_id}`);
    setProgress(job.stage, job.progress);
  }
  if (job.status === 'error') throw new Error(job.error || 'Analysis failed');
  return job.result;
}

// Show progress for a started job, then render its result
async function followJob(job) {
  jobRunning = true;
  $('analyzeBtn').disabled = true;
  $('analysisProgress').hidden = false;
  try {
    const data = await waitForJob(job);
    setAnalysis(data);
  } catch (e) {
    alert('Analysis failed: ' + e.message);
  } finally {
    jobRunning = false;
    $('analyzeBtn').disabled = false;
    $('analysisProgress').hidden = true;
  }
}

async function runAnalysis() {
  if (!selectedNorad || jobRunning) return;
  try {
    const job = await fetchJSON(`/api/analyze/${selectedNorad}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ settings: currentSettings() }),
    });
    await followJob(job);
  } catch (e) {
    alert('Analysis failed: ' + e.message);
  }
}

function setAnalysis(data) {
  analysisResult = data;
  conjFilter = 'ALL';
  activeRiskFilter = 'ALL';
  sortState = { key: null, dir: 1 };
  renderRiskSummary();
  renderConjunctions();
  renderTimelineMarks(data);
  const badge = $('conjCount');
  badge.hidden = false;
  badge.textContent = data.total_events;
  showTab('conj');
}

// ---------------------------------------------------------------------------
// Right panel summary
// ---------------------------------------------------------------------------
function riskBadge(level, extra = '') {
  return `<span class="risk-badge ${level}" ${extra}>${level}</span>`;
}

// Below 1e-20 a Gaussian error model is far outside where it holds, so the
// exact figure means nothing.
const PC_FLOOR = 1e-20;

function fmtPc(pc) {
  if (!pc || pc < PC_FLOOR) return '<span class="muted">&lt;1e-20</span>';
  return pc.toExponential(1);
}

function renderRiskSummary() {
  const box = $('riskSummary');
  const d = analysisResult;
  if (!d || d.input_norad !== selectedNorad) {
    box.innerHTML = d
      ? `<div class="rs-closest">The last analysis was for <strong>${escapeHtml(d.input_name)}</strong>. Run one for this object to see its risk.</div>`
      : `<div class="rs-closest">Screens this object against the whole catalog over the forecast window and grades every close approach on five levels.</div>`;
    return;
  }
  const max = Math.max(1, ...RISK_LEVELS.map((l) => d[l.toLowerCase()] || 0));
  const closest = d.events.reduce((m, e) => (!m || e.min_distance_km < m.min_distance_km ? e : m), null);
  box.innerHTML = RISK_LEVELS.map((l) => {
    const n = d[l.toLowerCase()] || 0;
    return `<div class="rs-row" role="button" tabindex="0" onclick="setConjFilter('${l}'); showTab('conj')"
              onkeydown="if(event.key==='Enter'){setConjFilter('${l}'); showTab('conj')}">
      <span class="rs-name">${l}</span>
      <span class="rs-bar"><div class="bg-${l}" style="width:${(n / max) * 100}%"></div></span>
      <span class="rs-n">${n}</span></div>`;
  }).join('') + `
    <div class="rs-closest">${d.total_events} approaches under ${d.threshold_km} km in ${d.forecast_hours} h
      (${d.elapsed_seconds}s).${closest ? ` Closest: <strong>${closest.min_distance_km.toFixed(3)} km</strong> with
      ${escapeHtml(closest.candidate_name)} at ${closest.tca_utc.slice(11, 19)} UTC.` : ''}
      <button class="link" type="button" onclick="showTab('conj')">View conjunctions ›</button></div>`;
}

// ---------------------------------------------------------------------------
// Conjunctions tab
// ---------------------------------------------------------------------------
function setConjFilter(level) {
  conjFilter = level;
  renderConjunctions();
}

function renderConjunctions() {
  const d = analysisResult;
  $('conjEmpty').hidden = !!d;
  $('conjContent').hidden = !d;
  if (!d) return;
  setText('conjTitle', d.input_name);
  setText('conjTotal', `${d.total_events} in ${d.forecast_hours} h`);

  $('levelChips').innerHTML = [`<button class="lvl-chip ALL ${conjFilter === 'ALL' ? 'active' : ''}" type="button" onclick="setConjFilter('ALL')">ALL ${d.total_events}</button>`]
    .concat(RISK_LEVELS.map((l) => `<button class="lvl-chip ${l} ${conjFilter === l ? 'active' : ''}" type="button" onclick="setConjFilter('${l}')">${l} ${d[l.toLowerCase()] || 0}</button>`))
    .join('');

  // The page-wide banner already explains a stale catalog
  const notes = (d.notes || []).filter((n) => !catalogStatus || n !== catalogStatus.forecast_start_note);
  if (d.stale_tle_events) notes.push(`${d.stale_tle_events} event(s) use stale TLEs and are marked low confidence.`);
  const nb = $('notesBanner');
  nb.hidden = notes.length === 0;
  nb.innerHTML = notes.map((n) => `<div>&#9888; ${escapeHtml(n)}</div>`).join('');

  const rows = d.events.filter((e) => conjFilter === 'ALL' || e.risk_level === conjFilter);
  const MAX = 400;
  $('conjList').innerHTML = rows.length ? rows.slice(0, MAX).map((e) => {
    const i = d.events.indexOf(e);
    return `
    <div class="conj-item" id="conj-${i}" role="button" tabindex="0" onclick="onConjClick(${i})"
         onkeydown="if(event.key==='Enter') onConjClick(${i})">
      <span class="risk-dot ${e.risk_level}" aria-hidden="true"></span>
      <span class="obj-main">
        <span class="obj-name-row" style="display:block">${escapeHtml(e.candidate_name)}</span>
        <span class="obj-meta" style="display:block" title="${typeLabel(e.object_type)} · TCA ${e.tca_utc}">T+${e.hours_from_start.toFixed(1)} h<span class="sep">·</span>${e.tca_utc.slice(11, 16)} UTC</span>
      </span>
      <span class="conj-right">
        <span class="conj-dist">${e.min_distance_km.toFixed(2)} km</span>
        ${riskBadge(e.risk_level)}
      </span>
      <button class="conj-open" type="button" title="Open analysis" aria-label="Open analysis"
        onclick="event.stopPropagation(); openEventModal(${e.candidate_norad}, '${e.tca_utc}')">›</button>
    </div>`;
  }).join('') + (rows.length > MAX ? `<div class="list-status">Showing ${MAX} of ${rows.length}. Use the full report for the rest.</div>` : '')
    : `<div class="list-status">No ${conjFilter === 'ALL' ? '' : conjFilter + ' '}events</div>`;
}

async function onConjClick(i) {
  const ev = analysisResult.events[i];
  document.querySelectorAll('.conj-item').forEach((el) => el.classList.toggle('active', el.id === `conj-${i}`));
  if (selectedNorad !== analysisResult.input_norad) {
    await selectSatellite(analysisResult.input_norad);
  }
  await focusEvent(ev);
  document.querySelectorAll('.conj-item').forEach((el) => el.classList.toggle('active', el.id === `conj-${i}`));
}

// ---------------------------------------------------------------------------
// Full report modal (sortable table)
// ---------------------------------------------------------------------------
function openReportModal() {
  if (!analysisResult) return;
  const d = analysisResult;
  setText('reportTitle', `Conjunction risk report · ${d.input_name}`);
  renderReportLevels();
  renderResultsTable(d);
  $('resultsFooter').innerHTML =
    `<span>Catalog: ${d.catalog_size.toLocaleString()} objects</span>
     <span>Broad-phase candidates: ${d.broad_phase_candidates.toLocaleString()} (${d.eliminated_pct}% filtered out)</span>
     <span>Window: ${d.window_start_utc} + ${d.forecast_hours} h</span>
     <span>Reported under ${d.threshold_km} km</span>
     ${d.skipped_objects ? `<span>Not propagated: ${d.skipped_objects}</span>` : ''}
     <span>Pc uses a modelled TLE covariance · max Pc: worst case over its size · d: dilution region</span>`;
  $('reportModal').classList.add('visible');
}

function closeReportModal(e) {
  if (e && e.target && e.target !== e.currentTarget) return;
  $('reportModal').classList.remove('visible');
}

function renderReportLevels() {
  const d = analysisResult;
  $('reportLevels').innerHTML = ['ALL', ...RISK_LEVELS].map((l) => {
    const n = l === 'ALL' ? d.total_events : (d[l.toLowerCase()] || 0);
    return `<button class="lvl-chip ${l} ${activeRiskFilter === l ? 'active' : ''}" type="button" onclick="filterRisk('${l}')">${l} ${n}</button>`;
  }).join('');
}

function filterRisk(level) {
  activeRiskFilter = level;
  renderReportLevels();
  renderResultsTable(analysisResult);
}

function filteredEvents(data) {
  const q = ($('tableSearch').value || '').trim().toUpperCase();
  const type = $('typeFilter').value || 'ALL';
  let rows = data.events.filter((e) =>
    (activeRiskFilter === 'ALL' || e.risk_level === activeRiskFilter) &&
    (type === 'ALL' || e.object_type === type) &&
    (!q || e.candidate_name.toUpperCase().includes(q) || String(e.candidate_norad).includes(q)));
  if (sortState.key) {
    const k = sortState.key;
    rows = [...rows].sort((a, b) => {
      let va = a[k], vb = b[k];
      if (k === 'risk_level') { va = RISK_LEVELS.indexOf(va); vb = RISK_LEVELS.indexOf(vb); }
      if (k === 'radial_km') { va = Math.abs(va); vb = Math.abs(vb); }
      return (va > vb ? 1 : va < vb ? -1 : 0) * sortState.dir;
    });
  }
  return rows;
}

function renderResultsTable(data) {
  if (!data) return;
  const rows = filteredEvents(data);
  document.querySelectorAll('#resultsHead th').forEach((th) => {
    const active = th.dataset.sort === sortState.key;
    th.classList.toggle('sorted', active);
    th.setAttribute('aria-sort', active ? (sortState.dir > 0 ? 'ascending' : 'descending') : 'none');
  });
  const tbody = $('resultsBody');
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="12" class="empty-row">No matching conjunction events</td></tr>';
    return;
  }
  const MAX = 500;
  tbody.innerHTML = rows.slice(0, MAX).map((ev) => `
    <tr tabindex="0" onclick="openEventModal(${ev.candidate_norad}, '${ev.tca_utc}')"
        onkeydown="if(event.key==='Enter') openEventModal(${ev.candidate_norad}, '${ev.tca_utc}')">
      <td>${riskBadge(ev.risk_level)}${ev.confidence === 'LOW' ? '<span class="conf-flag" title="Low confidence: stale TLE">?</span>' : ''}</td>
      <td class="num" style="text-align:left">${ev.candidate_norad}</td>
      <td title="${escapeHtml(ev.candidate_name)}">${escapeHtml(ev.candidate_name)}</td>
      <td>${typeLabel(ev.object_type)}</td>
      <td class="num" style="text-align:left">${ev.tca_utc.replace('T', ' ').replace('Z', '')}</td>
      <td class="num">${ev.hours_from_start.toFixed(1)}</td>
      <td class="num">${ev.min_distance_km.toFixed(3)}</td>
      <td class="num">${ev.radial_km.toFixed(3)}</td>
      <td class="num">${ev.relative_velocity_kms.toFixed(2)}</td>
      <td class="num">${fmtPc(ev.pc)}</td>
      <td class="num">${fmtPc(ev.pc_max)}${ev.dilution ? '<span class="conf-flag" title="Dilution region: Pc is low because of the uncertainty">d</span>' : ''}</td>
      <td class="num">${ev.tle_age_days.toFixed(1)}</td>
    </tr>`).join('') + (rows.length > MAX
      ? `<tr><td colspan="12" class="empty-row">Showing ${MAX} of ${rows.length}. Narrow the filter or export to see all.</td></tr>` : '');
}

function initTableSorting() {
  document.querySelectorAll('#resultsHead th[data-sort]').forEach((th) => {
    th.tabIndex = 0;
    const go = () => {
      const key = th.dataset.sort;
      sortState = sortState.key === key ? { key, dir: -sortState.dir } : { key, dir: 1 };
      renderResultsTable(analysisResult);
    };
    th.addEventListener('click', go);
    th.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  });
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------
function downloadExport(type) {
  if (!analysisResult) return;
  const filename = `conjunction_report_${analysisResult.input_norad}.${type}`;
  let content;
  if (type === 'json') {
    content = JSON.stringify(analysisResult, null, 2);
  } else {
    const cols = ['candidate_norad', 'candidate_name', 'object_type', 'tca_utc', 'hours_from_start',
      'min_distance_km', 'relative_velocity_kms', 'radial_km', 'intrack_km', 'crosstrack_km',
      'pc', 'pc_max', 'dilution', 'hbr_m', 'tle_age_days', 'risk_level', 'score', 'confidence', 'reasons'];
    const q = (v) => {
      const s = Array.isArray(v) ? v.join(' | ') : String(v ?? '');
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const rows = analysisResult.events.map((e) =>
      [analysisResult.input_norad, analysisResult.input_name, ...cols.map((c) => e[c])].map(q).join(','));
    content = [['input_norad', 'input_name', ...cols].join(','), ...rows].join('\n');
  }
  const blob = new Blob([content], { type: type === 'json' ? 'application/json' : 'text/csv' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
