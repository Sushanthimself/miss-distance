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
      <div class="modal-item"><div class="modal-label">Object</div><div class="modal-val small">${ev.candidate_norad} · ${typeLabel(ev.object_type)}</div></div>
      <div class="modal-item"><div class="modal-label">Window offset</div><div class="modal-val small">T+${ev.hours_from_start.toFixed(2)} h</div></div>
      <div class="modal-item"><div class="modal-label">Worst TLE age at TCA</div><div class="modal-val small">${ev.tle_age_days.toFixed(1)} days</div></div>
      <div class="modal-item"><div class="modal-label">Score</div><div class="modal-val small">${ev.score} / 100</div></div>
    </div>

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
      Pc uses an <strong>assumed</strong> covariance that grows with TLE age, because TLEs carry no uncertainty data.
      Use it to rank events, not to decide on a maneuver.
    </div>`);

  try {
    const track = await fetchJSON(
      `/api/encounter/${analysisResult.input_norad}/${ev.candidate_norad}?tca=${encodeURIComponent(ev.tca_utc)}&span_min=30&step_s=10`);
    drawDistanceChart(track, ev);
    drawEncounter3D(track, ev);
  } catch (e) {
    console.warn('Encounter detail unavailable:', e);
  }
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
