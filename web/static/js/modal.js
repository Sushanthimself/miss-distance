// Kessler Lookout — event detail modal: score, reasons, RTN, distance chart, 3D encounter

let encounterGlobe = null;
let encounterState = null;

function openInfoModal(title, html) {
  document.getElementById('modalTitle').textContent = title;
  document.getElementById('modalBody').innerHTML = html;
  document.getElementById('eventModal').classList.add('visible');
}

function closeModal(e) {
  if (e && e.target && e.target !== e.currentTarget) return;
  document.getElementById('eventModal').classList.remove('visible');
  if (encounterGlobe) encounterGlobe.stop();
  encounterState = null;
}

// Escape closes the top-most open modal only
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (document.getElementById('eventModal').classList.contains('visible')) return closeModal();
  if (document.getElementById('tleModal').classList.contains('visible')) return closeTleModal();
  if (document.getElementById('envModal').classList.contains('visible')) return closeEnvModal();
  closeReportModal();
});

function levelColor(level) {
  return getComputedStyle(document.documentElement).getPropertyValue(`--risk-${level.toLowerCase()}`).trim() || '#00e5ff';
}

function rtnBar(label, value, scale) {
  const pct = Math.min(50, (Math.abs(value) / scale) * 50);
  const side = value >= 0 ? `left:50%; width:${pct}%` : `left:${50 - pct}%; width:${pct}%`;
  return `
    <div class="rtn-row">
      <span class="rtn-label">${label}</span>
      <div class="rtn-track"><div class="rtn-zero"></div><div class="rtn-fill" style="${side}"></div></div>
      <span class="rtn-val">${value >= 0 ? '+' : ''}${value.toFixed(3)} km</span>
    </div>`;
}

async function openEventModal(candidateNorad, tcaUtc) {
  if (!analysisResult) return;
  const ev = analysisResult.events.find((e) =>
    e.candidate_norad == candidateNorad && (!tcaUtc || e.tca_utc === tcaUtc));
  if (!ev) return;

  const color = levelColor(ev.risk_level);
  const scale = Math.max(Math.abs(ev.radial_km), Math.abs(ev.intrack_km), Math.abs(ev.crosstrack_km), 0.001);

  openInfoModal(`${analysisResult.input_name} vs ${ev.candidate_name}`, `
    <div class="ev-head">
      <div class="score-gauge" style="--score:${ev.score}; --c:${color}" role="img" aria-label="Risk score ${ev.score} of 100">
        <div class="score-inner"><div class="score-num">${Math.round(ev.score)}</div><div class="score-cap">score</div></div>
      </div>
      <div class="ev-head-text">
        <div>${riskBadge(ev.risk_level, 'style="font-size:12px; padding:6px 14px;"')}
          <span class="conf-badge conf-${ev.confidence}">${ev.confidence} confidence</span></div>
        <ul class="reasons">${ev.reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join('')}</ul>
      </div>
    </div>

    <div class="modal-grid four">
      <div class="modal-item"><div class="modal-label">TCA (UTC)</div><div class="modal-val small">${ev.tca_utc}</div></div>
      <div class="modal-item"><div class="modal-label">Miss distance</div><div class="modal-val" style="color:${color}">${ev.min_distance_km.toFixed(3)} km</div></div>
      <div class="modal-item"><div class="modal-label">Relative speed</div><div class="modal-val">${ev.relative_velocity_kms.toFixed(3)} km/s</div></div>
      <div class="modal-item"><div class="modal-label">Estimated Pc</div><div class="modal-val">${fmtPc(ev.pc)}</div></div>
      <div class="modal-item"><div class="modal-label">Maximum Pc</div><div class="modal-val">${fmtPc(ev.pc_max)}${ev.dilution ? ' <span class="dil-badge" title="Dilution region: Pc is low because the positions are uncertain">DILUTED</span>' : ''}</div></div>
      <div class="modal-item"><div class="modal-label">Object</div><div class="modal-val small">${ev.candidate_norad} · ${typeLabel(ev.object_type)}</div></div>
      <div class="modal-item"><div class="modal-label">Window offset</div><div class="modal-val small">T+${ev.hours_from_start.toFixed(2)} h</div></div>
      <div class="modal-item"><div class="modal-label">Worst TLE age at TCA</div><div class="modal-val small">${ev.tle_age_days.toFixed(1)} days</div></div>
    </div>

    ${pcSection(ev)}
    ${avoidSection(ev)}
    ${breakupSection(ev)}

    <div class="section-title">Miss vector in ${escapeHtml(analysisResult.input_name)}'s frame</div>
    <div class="rtn-box">
      ${rtnBar('Radial', ev.radial_km, scale)}
      ${rtnBar('In-track', ev.intrack_km, scale)}
      ${rtnBar('Cross-track', ev.crosstrack_km, scale)}
    </div>

    <div class="ev-viz">
      <div>
        <div class="section-title">Separation ±30 min around TCA</div>
        <canvas id="distChart" width="420" height="200" aria-label="Distance over time chart"></canvas>
      </div>
      <div>
        <div class="section-title">Encounter geometry (drag to rotate, scroll to zoom)</div>
        <canvas id="encounterCanvas" width="320" height="200"></canvas>
        <div class="player">
          <button type="button" class="export-btn" id="encPlayBtn" onclick="toggleEncounterPlay()" aria-label="Play or pause">&#9654;</button>
          <input type="range" id="scrub" min="0" max="100" value="50" aria-label="Time around TCA" oninput="scrubTo(this.value)" />
          <span id="scrubLabel" class="mono">T 0s</span>
        </div>
      </div>
    </div>
    <div class="assessment-note">
      TLEs carry no uncertainty data, so Pc uses a <strong>modelled</strong> covariance: typical TLE errors for the orbit,
      plus along-track drift from the period error and the drag forecast, growing with TLE age.
      Use it to rank events, not to decide on a manoeuvre.
    </div>`);

  try {
    const track = await fetchJSON(
      `/api/encounter/${analysisResult.input_norad}/${ev.candidate_norad}?tca=${encodeURIComponent(ev.tca_utc)}&span_min=30&step_s=10`);
    drawDistanceChart(track, ev);
    drawEncounter3D(track, ev);
  } catch (e) {
    console.warn('Encounter detail unavailable:', e);
  }
  loadAvoidance();
  loadBreakup();
}

// ---------------------------------------------------------------------------
// Avoidance manoeuvre: smallest burn against lead time
// ---------------------------------------------------------------------------
const AVOID_TARGETS = [
  ['target_km=1', 'Miss ≥ 1 km'], ['target_km=2', '≥ 2 km'], ['target_km=5', '≥ 5 km'],
  ['target_km=10', '≥ 10 km'], ['target_km=15', '≥ 15 km'], ['target_km=30', '≥ 30 km'],
  ['target_pc=1e-4', 'Pc ≤ 1e-4'], ['target_pc=1e-5', '≤ 1e-5'], ['target_pc=1e-6', '≤ 1e-6'],
];
let avoidState = null;

function avoidSection(ev) {
  // Default: the next miss distance up, so there is always something to plan
  const next = AVOID_TARGETS.find(([q]) => q.startsWith('target_km') && Number(q.split('=')[1]) > ev.min_distance_km);
  avoidState = { ev, query: next ? next[0] : 'target_km=30', data: null };
  return `
    <div class="section-title">Avoidance manoeuvre · smallest burn by ${escapeHtml(analysisResult.input_name)}</div>
    <div class="avoid-box">
      <div class="avoid-controls">
        <div class="chips" id="avoidTargets" role="group" aria-label="Avoidance target">
          ${AVOID_TARGETS.map(([q, label]) => `<button type="button" class="chip ${q === avoidState.query ? 'active' : ''}" data-q="${q}" onclick="setAvoidTarget('${q}')">${label}</button>`).join('')}
        </div>
        <label class="avoid-isp">Isp <input id="avoidIsp" type="number" min="1" max="20000" step="10" value="220" onchange="loadAvoidance()" aria-label="Thruster specific impulse in seconds" /> s</label>
      </div>
      <div class="avoid-answer" id="avoidAnswer">Planning…</div>
      <div id="avoidChart"></div>
      <p class="pc-note">Linear two-body estimate of a single impulsive burn: no J2 or drag over the lead time, and the new orbit is not re-screened against other objects.
        Bumps near whole orbits are real: a radial push returns to zero after each revolution, leaving only the slower along-track drift.
        Isp 220 s ≈ hydrazine; electric thrusters reach 1,500 s or more.</p>
    </div>`;
}

function setAvoidTarget(q) {
  if (!avoidState) return;
  avoidState.query = q;
  document.querySelectorAll('#avoidTargets .chip').forEach((b) => b.classList.toggle('active', b.dataset.q === q));
  loadAvoidance();
}

async function loadAvoidance() {
  const st = avoidState;
  if (!st || !$('avoidAnswer')) return;
  const isp = Number($('avoidIsp').value) || 220;
  const query = st.query;
  $('avoidAnswer').textContent = 'Planning…';
  try {
    const data = await fetchJSON(`/api/avoidance/${analysisResult.input_norad}/${st.ev.candidate_norad}` +
      `?tca=${encodeURIComponent(st.ev.tca_utc)}&${query}&isp=${isp}`);
    if (avoidState !== st || st.query !== query) return;      // superseded
    st.data = data;
    renderAvoidance(data.suggested);
  } catch (e) {
    $('avoidAnswer').textContent = `No plan: ${e.message || e}`;
    $('avoidChart').innerHTML = '';
  }
}

function fmtDv(ms) {
  return ms < 1 ? `${(ms * 100).toPrecision(2)} cm/s` : `${ms.toPrecision(3)} m/s`;
}

function fmtLead(s) {
  return s < 3600 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(s < 36000 ? 1 : 0)} h`;
}

function renderAvoidance(idx) {
  const d = avoidState && avoidState.data;
  if (!d) return;
  const curve = d.curve;
  if (!curve.length) {
    $('avoidAnswer').textContent = 'SGP4 could not propagate the primary before TCA.';
    return;
  }
  if (curve.every((p) => p.dv_ms === 0)) {
    $('avoidAnswer').innerHTML = `<strong>No burn needed</strong>: the approach already meets ${escapeHtml(d.target)} ` +
      `(miss ${d.current.miss_km.toFixed(2)} km, Pc ${fmtPc(d.current.pc)}).`;
    $('avoidChart').innerHTML = '';
    return;
  }
  const p = curve[idx == null ? d.suggested : idx];
  const prop = p.propellant_kg >= 1 ? `${p.propellant_kg.toFixed(2)} kg` : `${(p.propellant_kg * 1000).toPrecision(3)} g`;
  $('avoidAnswer').innerHTML =
    `<strong>${fmtDv(p.dv_ms)} ${escapeHtml(p.direction)}</strong>, ${fmtLead(p.lead_s)} before TCA ` +
    `→ miss ${p.miss_km.toFixed(2)} km, Pc ${fmtPc(p.pc)}` +
    `<span class="dim"> · ≈ ${prop} of propellant (${Math.round(d.mass_kg).toLocaleString()} kg, ${escapeHtml(d.mass_source)} mass, Isp ${d.isp_s} s)</span>`;
  $('avoidChart').innerHTML = avoidChartSvg(curve, idx == null ? d.suggested : idx);
}

function avoidChartSvg(curve, sel) {
  const W = 560, H = 170, pad = { l: 52, r: 12, t: 10, b: 26 };
  const pts = curve.filter((p) => p.dv_ms > 0);
  const xs = pts.map((p) => Math.log10(p.lead_s / 3600));
  const ys = pts.map((p) => Math.log10(p.dv_ms * 100));
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const y0 = Math.floor(Math.min(...ys)), y1 = Math.max(Math.ceil(Math.max(...ys)), y0 + 1);
  const X = (v) => pad.l + ((v - x0) / (x1 - x0 || 1)) * (W - pad.l - pad.r);
  const Y = (v) => H - pad.b - ((v - y0) / (y1 - y0)) * (H - pad.t - pad.b);
  let grid = '';
  for (let e = y0; e <= y1; e++) {
    const label = e >= 2 ? `${10 ** (e - 2)} m/s` : `${10 ** e} cm/s`;
    grid += `<line class="grid" x1="${pad.l}" x2="${W - pad.r}" y1="${Y(e)}" y2="${Y(e)}"/><text x="${pad.l - 6}" y="${Y(e) + 3}" text-anchor="end">${label}</text>`;
  }
  for (const h of [0.25, 0.5, 1, 2, 6, 12, 24, 48, 72]) {
    const lx = Math.log10(h);
    if (lx < x0 - 1e-6 || lx > x1 + 1e-6) continue;
    grid += `<line class="grid v" x1="${X(lx)}" x2="${X(lx)}" y1="${pad.t}" y2="${H - pad.b}"/><text x="${X(lx)}" y="${H - 8}" text-anchor="middle">${h < 1 ? `${h * 60}m` : `${h}h`}</text>`;
  }
  const path = pts.map((p, i) => `${i ? 'L' : 'M'}${X(xs[i]).toFixed(1)},${Y(ys[i]).toFixed(1)}`).join('');
  const s = curve[sel];
  const sx = X(Math.log10(s.lead_s / 3600)), sy = Y(Math.log10(Math.max(s.dv_ms, 1e-9) * 100));
  return `<svg viewBox="0 0 ${W} ${H}" class="avoid-chart" onmousemove="avoidHover(event)" onmouseleave="renderAvoidance()" role="img" aria-label="Burn size against lead time">
    ${grid}<path class="curve" d="${path}"/>
    <circle cx="${sx}" cy="${sy}" r="4" class="sel"/>
    <text x="${W - pad.r}" y="${pad.t + 8}" text-anchor="end">Δv (log) against lead time before TCA (log) · hover to read</text>
  </svg>`;
}

function avoidHover(e) {
  const d = avoidState && avoidState.data;
  if (!d) return;
  const svg = e.currentTarget, box = svg.getBoundingClientRect();
  const W = 560, pad = { l: 52, r: 12 };
  const fx = ((e.clientX - box.left) / box.width) * W;
  const pts = d.curve.filter((p) => p.dv_ms > 0);
  const xs = pts.map((p) => Math.log10(p.lead_s / 3600));
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const lx = x0 + ((fx - pad.l) / (W - pad.l - pad.r)) * (x1 - x0);
  let best = 0;
  d.curve.forEach((p, i) => {
    if (Math.abs(Math.log10(p.lead_s / 3600) - lx) < Math.abs(Math.log10(d.curve[best].lead_s / 3600) - lx)) best = i;
  });
  renderAvoidance(best);
}

// ---------------------------------------------------------------------------
// Probability of collision: numbers and the encounter-plane picture
// ---------------------------------------------------------------------------
function pcSection(ev) {
  if (!ev.encounter) return '';
  const [sR, sT, sN] = ev.sigma_rtn_km || [0, 0, 0];
  const k = ev.encounter.k_star;
  const kText = k >= 1
    ? `Pc would peak if the uncertainty were ${k.toFixed(k < 10 ? 1 : 0)}× larger, so a better-known orbit can only lower it.`
    : `Pc would peak if the uncertainty were ${(1 / k).toFixed(1 / k < 10 ? 1 : 0)}× smaller: better tracking could raise it towards ${fmtPc(ev.pc_max)}.`;
  return `
    <div class="section-title">Collision probability</div>
    <div class="pc-box">
      <div class="pc-stats">
        <div class="pc-row"><span>Estimated Pc</span><span class="mono">${fmtPc(ev.pc)}</span></div>
        <div class="pc-row"><span>Maximum Pc (any uncertainty)</span><span class="mono">${fmtPc(ev.pc_max)}</span></div>
        <div class="pc-row"><span>Hard-body radius</span><span class="mono">${ev.hbr_m.toFixed(1)} m <span class="dim">(${escapeHtml(ev.hbr_source)})</span></span></div>
        <div class="pc-row"><span>Combined 1σ R / T / N</span><span class="mono">${sR.toFixed(2)} / ${sT.toFixed(2)} / ${sN.toFixed(2)} km</span></div>
        <p class="pc-note">${ev.dilution ? '<strong>Dilution region.</strong> ' : ''}${kText}</p>
      </div>
      <div class="pc-plot">${encounterPlaneSvg(ev)}</div>
    </div>`;
}

function ellipseAxes(c) {
  const [[a, b], [, d]] = c;
  const mid = (a + d) / 2, rad = Math.sqrt(((a - d) / 2) ** 2 + b * b);
  return { l1: Math.max(mid + rad, 0), l2: Math.max(mid - rad, 0), ang: 0.5 * Math.atan2(2 * b, a - d) };
}

function encounterPlaneSvg(ev) {
  const W = 300, H = 210, cx = W / 2, cy = H / 2;
  const m = ev.encounter.miss_km[0];
  const e = ellipseAxes(ev.encounter.cov_km2);
  const s1 = Math.sqrt(e.l1), s2 = Math.sqrt(e.l2);
  // Centre the view between the primary (origin) and the miss point
  const reach = Math.max(m / 2 + 3 * s1, 3 * s1, 0.05);
  const scale = (Math.min(W, H) / 2 - 12) / reach;
  const ox = cx - (m / 2) * scale;
  const px = ox + m * scale;
  const deg = (-e.ang * 180) / Math.PI;
  const ell = (k, cls) => `<ellipse class="${cls}" cx="${px}" cy="${cy}" rx="${Math.max(k * s1 * scale, 0.5)}" ry="${Math.max(k * s2 * scale, 0.5)}" transform="rotate(${deg} ${px} ${cy})"/>`;
  const k = ev.encounter.k_star;
  const hbr = Math.max((ev.hbr_m / 1000) * scale, 2.5);
  const color = levelColor(ev.risk_level);
  return `<svg viewBox="0 0 ${W} ${H}" class="bplane" role="img" aria-label="Encounter plane: miss point and uncertainty ellipses">
    <line class="axis" x1="0" y1="${cy}" x2="${W}" y2="${cy}"/><line class="axis" x1="${ox}" y1="0" x2="${ox}" y2="${H}"/>
    ${ell(3, 'sig3')}${ell(2, 'sig2')}${ell(1, 'sig1')}
    ${k > 0 && k <= 3 ? ell(k, 'kstar') : ''}
    <circle class="hbr" cx="${ox}" cy="${cy}" r="${hbr}"/>
    <circle cx="${px}" cy="${cy}" r="3" fill="${color}"/>
    <text x="${ox - 5}" y="${cy + 16}" class="lbl" text-anchor="end">${escapeHtml(analysisResult.input_name)}</text>
    <text x="${px + 6}" y="${cy + 14}" class="lbl" fill="${color}">${m.toFixed(2)} km</text>
    <text x="6" y="${H - 6}" class="lbl dim">1σ 2σ 3σ${k <= 3 ? ' · dashed: max-Pc size' : ''} · ring: hard body</text>
  </svg>`;
}

// ---------------------------------------------------------------------------
// Distance vs time
// ---------------------------------------------------------------------------
function drawDistanceChart(track, ev, cursorIdx = null) {
  const c = document.getElementById('distChart');
  if (!c) return;
  const ctx = c.getContext('2d');
  const W = c.width, H = c.height, pad = { l: 60, r: 10, t: 10, b: 24 };
  const t = track.t_seconds, d = track.distance_km;
  const tMin = t[0], tMax = t[t.length - 1];
  // Log scale: separations span km near TCA to thousands of km at ±30 min.
  const lo = Math.floor(Math.log10(Math.max(1e-3, Math.min(ev.min_distance_km, ...d))));
  const hi = Math.ceil(Math.log10(Math.max(...d, 1)));
  const x = (v) => pad.l + ((v - tMin) / (tMax - tMin)) * (W - pad.l - pad.r);
  const y = (v) => H - pad.b - ((Math.log10(Math.max(v, 1e-3)) - lo) / (hi - lo || 1)) * (H - pad.t - pad.b);
  ctx.clearRect(0, 0, W, H);

  ctx.strokeStyle = 'rgba(122,139,168,0.25)';
  ctx.fillStyle = '#7a8ba8';
  ctx.font = '9px "JetBrains Mono", monospace';
  ctx.lineWidth = 1;
  for (let e = lo; e <= hi; e++) {
    const v = Math.pow(10, e);
    ctx.beginPath(); ctx.moveTo(pad.l, y(v)); ctx.lineTo(W - pad.r, y(v)); ctx.stroke();
    ctx.fillText(v >= 1 ? `${v.toLocaleString()} km` : `${v} km`, 2, y(v) + 3);
  }
  for (const m of [-30, -15, 0, 15, 30]) {
    ctx.fillText(`${m}m`, x(m * 60) - 8, H - 8);
  }

  // Risk threshold bands from the level the event got
  ctx.strokeStyle = levelColor(ev.risk_level);
  ctx.setLineDash([3, 3]);
  ctx.beginPath(); ctx.moveTo(x(0), pad.t); ctx.lineTo(x(0), H - pad.b); ctx.stroke();
  ctx.setLineDash([]);

  ctx.strokeStyle = '#00e5ff';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  t.forEach((tv, i) => (i ? ctx.lineTo(x(tv), y(d[i])) : ctx.moveTo(x(tv), y(d[i]))));
  ctx.stroke();

  ctx.fillStyle = levelColor(ev.risk_level);
  ctx.beginPath(); ctx.arc(x(0), y(ev.min_distance_km), 4, 0, Math.PI * 2); ctx.fill();
  ctx.fillText(`${ev.min_distance_km.toFixed(2)} km`, x(0) + 6, y(ev.min_distance_km) - 6);

  if (cursorIdx != null) {
    ctx.strokeStyle = 'rgba(255,255,255,0.6)';
    ctx.beginPath(); ctx.moveTo(x(t[cursorIdx]), pad.t); ctx.lineTo(x(t[cursorIdx]), H - pad.b); ctx.stroke();
  }
}

// ---------------------------------------------------------------------------
// 3D encounter with play / scrub
// ---------------------------------------------------------------------------
function drawEncounter3D(track, ev) {
  const canvas = document.getElementById('encounterCanvas');
  if (!window.THREE || !canvas) return;
  // The modal body is rebuilt each time, so the canvas is new: rebuild the view.
  if (encounterGlobe) encounterGlobe.stop();
  encounterGlobe = new GlobeView(canvas, canvas.width, canvas.height, { camDist: 5.5, spin: false });

  const color = new THREE.Color(levelColor(ev.risk_level));
  encounterGlobe.addTrack(track.primary_km, 0x00e5ff);
  encounterGlobe.addTrack(track.secondary_km, color.getHex());
  const mA = encounterGlobe.addMarker(0x00e5ff, 0.06);
  const mB = encounterGlobe.addMarker(color.getHex(), 0.06);
  const mid = Math.floor(track.t_seconds.length / 2);
  const tcaMark = encounterGlobe.addMarker(0xffffff, 0.035);
  tcaMark.position.copy(temeToScene(track.primary_km[mid]));

  // Face the camera toward the TCA point
  const p = temeToScene(track.primary_km[mid]);
  encounterGlobe.yaw = Math.atan2(p.x, p.z);
  encounterGlobe.pitch = Math.asin(Math.max(-1, Math.min(1, p.y / p.length())));
  encounterGlobe._placeCamera();

  encounterState = { track, ev, idx: mid, playing: false, mA, mB };
  const n = track.t_seconds.length;
  document.getElementById('scrub').max = String(n - 1);
  document.getElementById('scrub').value = String(mid);

  encounterGlobe.onFrame(() => {
    const s = encounterState;
    if (!s) return;
    if (s.playing) {
      s.idx = (s.idx + 0.5) % n;
      document.getElementById('scrub').value = String(Math.floor(s.idx));
      updateScrubLabel();
    }
    const i = Math.floor(s.idx);
    s.mA.position.copy(temeToScene(track.primary_km[i]));
    s.mB.position.copy(temeToScene(track.secondary_km[i]));
  });
  encounterGlobe.start();
  updateScrubLabel();
}

function updateScrubLabel() {
  const s = encounterState;
  if (!s) return;
  const i = Math.floor(s.idx);
  const t = s.track.t_seconds[i];
  setText('scrubLabel', `T${t >= 0 ? '+' : ''}${Math.round(t)}s · ${s.track.distance_km[i].toFixed(1)} km`);
  drawDistanceChart(s.track, s.ev, i);
}

function toggleEncounterPlay() {
  if (!encounterState) return;
  encounterState.playing = !encounterState.playing;
  document.getElementById('encPlayBtn').innerHTML = encounterState.playing ? '&#10074;&#10074;' : '&#9654;';
}

function scrubTo(v) {
  if (!encounterState) return;
  encounterState.idx = Number(v);
  updateScrubLabel();
}

// ---------------------------------------------------------------------------
// If they collided: NASA standard breakup model
// ---------------------------------------------------------------------------
let breakupState = null;

function breakupSection(ev) {
  breakupState = { ev, data: null };
  return `
    <div class="section-title">If they collided · NASA standard breakup model</div>
    <div class="bk-box">
      <div class="bk-masses">
        <label>${escapeHtml(analysisResult.input_name)} <input id="bkMassA" type="number" min="0.1" step="any" aria-label="Mass of ${escapeHtml(analysisResult.input_name)} in kg" /> kg <span class="dim" id="bkSrcA"></span></label>
        <label>${escapeHtml(ev.candidate_name)} <input id="bkMassB" type="number" min="0.1" step="any" aria-label="Mass of ${escapeHtml(ev.candidate_name)} in kg" /> kg <span class="dim" id="bkSrcB"></span></label>
        <button type="button" class="export-btn" onclick="loadBreakup(true)">Recompute</button>
      </div>
      <div id="bkBody" class="bk-body">Simulating…</div>
    </div>`;
}

async function loadBreakup(useMasses = false) {
  const st = breakupState;
  if (!st || !$('bkBody')) return;
  let q = `tca=${encodeURIComponent(st.ev.tca_utc)}`;
  if (useMasses) {
    const ma = Number($('bkMassA').value), mb = Number($('bkMassB').value);
    if (ma > 0) q += `&mass_a=${ma}`;
    if (mb > 0) q += `&mass_b=${mb}`;
  }
  $('bkBody').textContent = 'Simulating…';
  try {
    const d = await fetchJSON(`/api/breakup/${analysisResult.input_norad}/${st.ev.candidate_norad}?${q}`);
    if (breakupState !== st) return;
    st.data = d;
    $('bkMassA').value = +d.masses.a.kg.toPrecision(4);
    $('bkMassB').value = +d.masses.b.kg.toPrecision(4);
    setText('bkSrcA', `(${d.masses.a.source})`);
    setText('bkSrcB', `(${d.masses.b.source})`);
    renderBreakup(d);
  } catch (e) {
    $('bkBody').textContent = `Unavailable: ${e.message || e}`;
  }
}

function fmtCount(n) {
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} million`;
  return Math.round(n).toLocaleString();
}

function renderBreakup(d) {
  const ratio = d.energy_j_per_g / d.catastrophic_threshold_j_per_g;
  // Energy bar on a log scale from 0.01 to 10,000 × the threshold
  const pos = (x) => Math.max(0, Math.min(100, ((Math.log10(x) + 2) / 6) * 100));
  const fates = d.fates;
  const total = Object.values(fates).reduce((a, b) => a + b, 0) || 1;
  const segs = [
    ['reentered_at_once', 'Down at once', '#7f8c9d'], ['within_1_year', '< 1 year', '#3ec5ff'],
    ['within_25_years', '1–25 years', '#ffb020'], ['beyond_25_years', '> 25 years', '#ff4d5e'],
    ['escaped', 'Escaped', '#b69cf0'],
  ].filter(([k]) => fates[k] > 0);
  $('bkBody').innerHTML = `
    <div class="bk-energy">
      <div class="bk-energy-head">
        <span class="bk-badge ${d.catastrophic ? 'cat' : 'crater'}">${d.catastrophic ? 'CATASTROPHIC' : 'CRATERING'}</span>
        <span>${d.impact_speed_kms.toFixed(1)} km/s impact · ${fmtCount(d.energy_j_per_g)} J per gram of the heavier object
          (${ratio >= 1 ? `${fmtCount(ratio)}× the` : `${(ratio * 100).toFixed(0)}% of the`} 40 J/g threshold)</span>
      </div>
      <div class="bk-bar"><div class="bk-fill" style="width:${pos(ratio)}%"></div><div class="bk-mark" style="left:${pos(1)}%"><span>40 J/g</span></div></div>
    </div>
    <div class="bk-counts">
      <div><div class="bk-n">${fmtCount(d.counts['>10cm'])}</div><div class="bk-l">≥ 10 cm · tracked by radar</div></div>
      <div><div class="bk-n">${fmtCount(d.counts['>1cm'])}</div><div class="bk-l">≥ 1 cm · lethal, mostly untracked</div></div>
      <div><div class="bk-n">${fmtCount(d.counts['>1mm'])}</div><div class="bk-l">≥ 1 mm · damaging</div></div>
    </div>
    <div class="bk-fates">
      <div class="bk-l">Where the ≥ 10 cm fragments end up (drag lifetimes from the re-entry model)</div>
      <div class="bk-stack">${segs.map(([k, , c]) => `<span style="flex:${fates[k]}; background:${c}" title="${fmtCount(fates[k])}"></span>`).join('')}</div>
      <div class="bk-legend">${segs.map(([k, l, c]) => `<span><i style="background:${c}"></i>${l} <b>${((fates[k] / total) * 100).toFixed(0)}%</b></span>`).join('')}</div>
    </div>
    <div class="bk-gabbard">
      <div class="bk-l">Gabbard diagram: each fragment's perigee (dot) and apogee (ring) against its orbital period</div>
      ${gabbardSvg(d)}
    </div>
    <div class="bk-actions">
      <button type="button" class="pill pill-green" onclick="showDebrisCloud(breakupState.data)">Show debris cloud on the globe</button>
      <span class="dim">${d.represented < Math.round(d.counts['>10cm']) ? `${d.represented.toLocaleString()} sampled fragments, each standing for ${d.weight.toFixed(1)}` : `${d.represented.toLocaleString()} sampled fragments`} · Kepler + J2 motion at 300×</span>
    </div>`;
}

function gabbardSvg(d) {
  const W = 560, H = 190, pad = { l: 48, r: 10, t: 10, b: 26 };
  const g = d.gabbard;
  if (!g.length) return '';
  const per = g.map((p) => p[0]).sort((a, b) => a - b);
  const alt = g.flatMap((p) => [p[1], p[2]]).sort((a, b) => a - b);
  const q = (arr, f) => arr[Math.min(arr.length - 1, Math.floor(f * arr.length))];
  const x0 = Math.floor(q(per, 0.01) - 1), x1 = Math.ceil(q(per, 0.99) + 1);
  const y0 = Math.max(0, Math.floor(q(alt, 0.01) / 100) * 100 - 100), y1 = Math.ceil(q(alt, 0.99) / 100) * 100 + 100;
  const X = (v) => pad.l + ((v - x0) / (x1 - x0)) * (W - pad.l - pad.r);
  const Y = (v) => H - pad.b - ((v - y0) / (y1 - y0)) * (H - pad.t - pad.b);
  const inside = (p, v) => p >= x0 && p <= x1 && v >= y0 && v <= y1;
  let grid = '';
  const ystep = (y1 - y0) > 1600 ? 500 : (y1 - y0) > 600 ? 200 : 100;
  for (let v = Math.ceil(y0 / ystep) * ystep; v <= y1; v += ystep) {
    grid += `<line class="grid" x1="${pad.l}" x2="${W - pad.r}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${pad.l - 6}" y="${Y(v) + 3}" text-anchor="end">${v} km</text>`;
  }
  const xstep = (x1 - x0) > 40 ? 10 : (x1 - x0) > 16 ? 5 : 2;
  for (let v = Math.ceil(x0 / xstep) * xstep; v <= x1; v += xstep) {
    grid += `<text x="${X(v)}" y="${H - 8}" text-anchor="middle">${v} min</text>`;
  }
  let dots = '';
  for (const [p, lo, hi] of g) {
    if (inside(p, hi)) dots += `<circle class="apo" cx="${X(p).toFixed(1)}" cy="${Y(hi).toFixed(1)}" r="1.6"/>`;
    if (inside(p, lo)) dots += `<circle class="peri" cx="${X(p).toFixed(1)}" cy="${Y(lo).toFixed(1)}" r="1.3"/>`;
  }
  return `<svg viewBox="0 0 ${W} ${H}" class="gabbard" role="img" aria-label="Gabbard diagram of the simulated fragments">
    ${grid}<line class="axis" x1="${pad.l}" x2="${pad.l}" y1="${pad.t}" y2="${H - pad.b}"/>${dots}</svg>`;
}
