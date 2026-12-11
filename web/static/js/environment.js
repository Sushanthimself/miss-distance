// Kessler Lookout — debris environment: how crowded each altitude shell is,
// how often catalogued objects there should collide (kinetic gas theory), and
// the background collision rate of the selected object.

const ENV_TYPES = [
  // validated order (adjacent pairs separable); Unclassified also dashed
  { key: 'PAYLOAD', label: 'Payload', color: 'var(--type-payload)' },
  { key: 'ROCKET_BODY', label: 'Rocket body', color: 'var(--type-rocket)' },
  { key: 'DEBRIS', label: 'Debris', color: 'var(--type-debris)' },
  { key: 'UNKNOWN', label: 'Unclassified', color: 'var(--type-unknown)', dash: '5 3' },
];
let envData = null;
let envObject = null;          // /api/satellite/<id>/environment of the selected object

const SUP = { '-': '⁻', 0: '⁰', 1: '¹', 2: '²', 3: '³', 4: '⁴', 5: '⁵', 6: '⁶', 7: '⁷', 8: '⁸', 9: '⁹' };
const pow10 = (e) => `10${String(e).split('').map((c) => SUP[c]).join('')}`;

function fmtSci(x) {
  if (!x) return '0';
  const e = Math.floor(Math.log10(x));
  const m = x / 10 ** e;
  return `${m.toFixed(1)} × ${pow10(e)}`;
}

function fmtYears(perYear) {
  if (!perYear) return 'never';
  const y = 1 / perYear;
  if (y < 1) return `${perYear.toFixed(perYear < 10 ? 1 : 0)} a year`;
  return `1 every ${y < 10 ? y.toFixed(1) : Math.round(y).toLocaleString()} years`;
}

async function fetchEnvironment() {
  if (envData && catalogIndex && envData.version === catalogIndex.version) return envData;
  envData = await fetchJSON('/api/environment');
  return envData;
}

// ---------------------------------------------------------------------------
// Details panel: the selected object's background collision rate
// ---------------------------------------------------------------------------
async function loadObjectEnvironment(norad) {
  const box = $('envBox');
  if (!box) return;
  envObject = null;
  box.innerHTML = '<div class="fine">Estimating…</div>';
  try {
    const o = await fetchJSON(`/api/satellite/${norad}/environment`);
    if (norad !== selectedNorad) return;
    envObject = o;
    if (!o.covered) {
      box.innerHTML = `<div class="fine">Above the 200–2,000 km range of the density model.</div>
        <button class="link" type="button" onclick="openEnvModal()">Open the debris environment ›</button>`;
      return;
    }
    box.innerHTML = `
      <div class="decay-when">${o.collisions_per_year ? `≈ ${fmtYears(o.collisions_per_year)}` : 'No crossings'}</div>
      <div class="fine">Expected collisions with catalogued objects that cannot dodge it
        (debris, rocket bodies, satellites without thrusters), from the density of its altitude shells.
        ${o.steered ? 'Other satellites of steered constellations are left out: they manoeuvre around each other.' : ''}
        Size: ${+o.radius_m.toPrecision(3)} m radius (${escapeHtml(o.radius_source)}).</div>
      <button class="link" type="button" onclick="openEnvModal()">Open the debris environment ›</button>`;
  } catch (e) {
    if (norad === selectedNorad) box.innerHTML = `<div class="fine">Unavailable: ${escapeHtml(e.message || String(e))}</div>`;
  }
}

// ---------------------------------------------------------------------------
// Modal
// ---------------------------------------------------------------------------
async function openEnvModal() {
  $('envModal').classList.add('visible');
  $('envBody').innerHTML = '<div class="fine">Building the shell model…</div>';
  try {
    const d = await fetchEnvironment();
    renderEnv(d);
  } catch (e) {
    $('envBody').innerHTML = `<div class="fine">Unavailable: ${escapeHtml(e.message || String(e))}</div>`;
  }
}

function closeEnvModal(e) {
  if (e && e.target && e.target !== e.currentTarget) return;
  $('envModal').classList.remove('visible');
}

function envMarker() {
  const s = selectedSatData;
  if (!s || s.perigee_km == null) return null;
  const alt = (s.perigee_km + s.apogee_km) / 2;
  return alt >= 200 && alt <= 2000 ? { km: alt, name: s.name } : null;
}

function renderEnv(d) {
  const peak = d.mid_km.indexOf(d.peak_density_km);
  const half = (d.edges_km[1] - d.edges_km[0]) / 2;
  const shell = (i) => `${Math.round(d.mid_km[i] - half)}–${Math.round(d.mid_km[i] + half)} km`;
  const mark = envMarker();
  $('envBody').innerHTML = `
    <div class="env-tiles">
      <div class="env-tile"><div class="env-big">${fmtYears(d.total_collisions_per_year)}</div>
        <div class="env-l">expected collisions between catalogued objects that cannot steer, 200–2,000 km</div></div>
      <div class="env-tile"><div class="env-big">${Math.round(d.total_collisions_per_year_unmanaged).toLocaleString()} a year</div>
        <div class="env-l">if nobody manoeuvred, counting the constellations too</div></div>
      <div class="env-tile"><div class="env-big">${d.objects_in_range.toLocaleString()}</div>
        <div class="env-l">objects between 200 and 2,000 km (time-averaged)</div></div>
      <div class="env-tile"><div class="env-big">${shell(peak)}</div>
        <div class="env-l">most crowded shell: ${fmtSci(d.total_density_per_km3[peak])} objects per km³</div></div>
    </div>

    <div class="section-title">Spatial density by altitude <span class="dim">· objects per km³, log scale</span></div>
    <div class="env-legend">${ENV_TYPES.map((t) => `<span><svg width="18" height="8" aria-hidden="true"><line x1="0" y1="4" x2="18" y2="4" stroke="${t.color}" stroke-width="2" ${t.dash ? `stroke-dasharray="${t.dash}"` : ''}/></svg>${t.label}</span>`).join('')}</div>
    <div class="env-chart" id="envDensity">${densitySvg(d, mark)}<div class="env-tip" hidden></div></div>

    <div class="section-title">Expected collisions per year in each 20 km shell <span class="dim">· between objects that cannot steer</span></div>
    <div class="env-chart" id="envRate">${rateSvg(d, mark)}<div class="env-tip" hidden></div></div>

    <div class="fine env-note">Catalogued objects only (larger than about 10 cm): the far more numerous smaller fragments are
      not tracked, so the real rate of damaging impacts is higher. Kinetic gas model: each shell's objects are spread evenly and
      meet at the mean crossing speed of their inclination mix; objects are spheres of the hard-body radius used for conjunctions,
      which over-states flat solar arrays. Satellites of ${d.steered_constellations.length} steered constellations
      (${d.steered_constellations.join(', ')}) are assumed to dodge, so only collisions between objects that cannot steer are counted.</div>

    <details class="env-table"><summary>▸ Table of shells</summary>
      <table><thead><tr><th>Shell</th><th>Objects</th><th>Steered</th><th>Density / km³</th><th>Mean crossing speed</th><th>Collisions / year</th></tr></thead>
      <tbody>${d.mid_km.map((_, i) => {
        const n = Object.values(d.objects).reduce((a, v) => a + v[i], 0);
        if (n < 0.5) return '';
        return `<tr><td>${shell(i)}</td><td>${Math.round(n).toLocaleString()}</td><td>${Math.round(d.steered_objects[i]).toLocaleString()}</td>
          <td>${fmtSci(d.total_density_per_km3[i])}</td><td>${d.v_rel_kms[i].toFixed(1)} km/s</td><td>${d.collisions_per_year[i].toPrecision(2)}</td></tr>`;
      }).join('')}</tbody></table>
    </details>`;
  bindEnvHover('envDensity', (i) => `<b>${shell(i)}</b>
    ${ENV_TYPES.map((t) => `<div><i style="background:${t.color}"></i>${t.label}<span>${fmtSci(d.density_per_km3[t.key][i])}</span></div>`).join('')}
    <div class="tot">All<span>${fmtSci(d.total_density_per_km3[i])} /km³</span></div>`);
  bindEnvHover('envRate', (i) => {
    const n = Object.values(d.objects).reduce((a, v) => a + v[i], 0);
    return `<b>${shell(i)}</b>
      <div>Collisions<span>${d.collisions_per_year[i] ? fmtYears(d.collisions_per_year[i]) : 'none'}</span></div>
      <div>Objects<span>${Math.round(n).toLocaleString()} (${Math.round(d.steered_objects[i]).toLocaleString()} steered)</span></div>
      <div>Crossing speed<span>${d.v_rel_kms[i].toFixed(1)} km/s</span></div>`;
  });
}

const ENV_W = 760, ENV_H = 220, ENV_PAD = { l: 58, r: 84, t: 12, b: 26 };
const envX = (km) => ENV_PAD.l + ((km - 200) / 1800) * (ENV_W - ENV_PAD.l - ENV_PAD.r);

function envAxisX() {
  let g = '';
  for (let km = 200; km <= 2000; km += 200) {
    g += `<text x="${envX(km)}" y="${ENV_H - 8}" text-anchor="middle">${km.toLocaleString()} km</text>`;
  }
  return g;
}

function envMarkSvg(mark, top) {
  if (!mark) return '';
  const x = envX(mark.km);
  return `<line class="mark" x1="${x}" x2="${x}" y1="${top}" y2="${ENV_H - ENV_PAD.b}"/>
    <text class="mark-l" x="${x + 4}" y="${top + 9}">${escapeHtml(mark.name)}</text>`;
}

function densitySvg(d, mark) {
  const tot = d.total_density_per_km3;
  const top = Math.max(...tot);
  const e1 = Math.ceil(Math.log10(top)), e0 = e1 - 5;
  const Y = (v) => ENV_H - ENV_PAD.b - ((Math.log10(v) - e0) / (e1 - e0)) * (ENV_H - ENV_PAD.t - ENV_PAD.b);
  let grid = '';
  for (let e = e0; e <= e1; e++) {
    grid += `<line class="grid" x1="${ENV_PAD.l}" x2="${ENV_W - ENV_PAD.r}" y1="${Y(10 ** e)}" y2="${Y(10 ** e)}"/>
      <text x="${ENV_PAD.l - 6}" y="${Y(10 ** e) + 3}" text-anchor="end">${pow10(e)}</text>`;
  }
  const ends = [];
  const lines = ENV_TYPES.map((t) => {
    const v = d.density_per_km3[t.key];
    let path = '', pen = false, last = null;
    v.forEach((x, i) => {
      if (x >= 10 ** e0) {
        path += `${pen ? 'L' : 'M'}${envX(d.mid_km[i]).toFixed(1)},${Y(x).toFixed(1)}`;
        pen = true; last = Y(x);
      } else pen = false;
    });
    if (last != null) ends.push({ t, y: last });
    return `<path d="${path}" fill="none" stroke="${t.color}" stroke-width="2" stroke-linejoin="round" ${t.dash ? `stroke-dasharray="${t.dash}"` : ''}/>`;
  }).join('');
  // Direct labels at the right edge, nudged apart
  ends.sort((a, b) => a.y - b.y);
  for (let k = 1; k < ends.length; k++) ends[k].y = Math.max(ends[k].y, ends[k - 1].y + 11);
  const labels = ends.map(({ t, y }) => `<text class="end-l" x="${ENV_W - ENV_PAD.r + 6}" y="${y + 3}">${t.label}</text>`).join('');
  return `<svg viewBox="0 0 ${ENV_W} ${ENV_H}" class="env-svg" role="img" aria-label="Objects per cubic kilometre against altitude, by object type, log scale">
    ${grid}${envAxisX()}
    ${lines}${labels}${envMarkSvg(mark, ENV_PAD.t)}
    <line class="cross" x1="0" x2="0" y1="${ENV_PAD.t}" y2="${ENV_H - ENV_PAD.b}" visibility="hidden"/>
    <rect class="hit" x="${ENV_PAD.l}" y="0" width="${ENV_W - ENV_PAD.l - ENV_PAD.r}" height="${ENV_H}"/></svg>`;
}

function niceMax(v) {
  const e = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map((m) => m * e).find((m) => m >= v);
}

function rateSvg(d, mark) {
  const r = d.collisions_per_year;
  const top = niceMax(Math.max(...r) || 1e-6);
  const Y = (v) => ENV_H - ENV_PAD.b - (v / top) * (ENV_H - ENV_PAD.t - ENV_PAD.b);
  let grid = '';
  for (let k = 0; k <= 4; k++) {
    const v = (top * k) / 4;
    grid += `<line class="grid" x1="${ENV_PAD.l}" x2="${ENV_W - ENV_PAD.r}" y1="${Y(v)}" y2="${Y(v)}"/>
      <text x="${ENV_PAD.l - 6}" y="${Y(v) + 3}" text-anchor="end">${+v.toPrecision(2)}</text>`;
  }
  const step = envX(d.edges_km[1]) - envX(d.edges_km[0]);
  const w = Math.max(1, step - 2);
  const bars = r.map((v, i) => {
    if (!v) return '';
    const x = envX(d.edges_km[i]) + 1, y = Y(v), h = ENV_H - ENV_PAD.b - y;
    const rx = Math.min(2, w / 2, h / 2);
    // rounded data-end, square on the baseline
    return `<path class="bar" d="M${x},${ENV_H - ENV_PAD.b}V${y + rx}Q${x},${y} ${x + rx},${y}H${x + w - rx}Q${x + w},${y} ${x + w},${y + rx}V${ENV_H - ENV_PAD.b}Z"/>`;
  }).join('');
  return `<svg viewBox="0 0 ${ENV_W} ${ENV_H}" class="env-svg" role="img" aria-label="Expected collisions per year in each 20 km altitude shell">
    ${grid}${envAxisX()}
    ${bars}${envMarkSvg(mark, ENV_PAD.t)}
    <line class="cross" x1="0" x2="0" y1="${ENV_PAD.t}" y2="${ENV_H - ENV_PAD.b}" visibility="hidden"/>
    <rect class="hit" x="${ENV_PAD.l}" y="0" width="${ENV_W - ENV_PAD.l - ENV_PAD.r}" height="${ENV_H}"/></svg>`;
}

function bindEnvHover(id, html) {
  const wrap = $(id);
  const svg = wrap.querySelector('svg'), tip = wrap.querySelector('.env-tip'), cross = svg.querySelector('.cross');
  const hit = svg.querySelector('.hit');
  const n = envData.mid_km.length;
  hit.addEventListener('mousemove', (e) => {
    const box = svg.getBoundingClientRect();
    const fx = ((e.clientX - box.left) / box.width) * ENV_W;
    const km = 200 + ((fx - ENV_PAD.l) / (ENV_W - ENV_PAD.l - ENV_PAD.r)) * 1800;
    const i = Math.max(0, Math.min(n - 1, Math.floor((km - 200) / 20)));
    const x = envX(envData.mid_km[i]);
    cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
    tip.innerHTML = html(i);
    tip.hidden = false;
    const px = (x / ENV_W) * box.width;
    tip.style.left = `${px + (px > box.width * 0.6 ? -tip.offsetWidth - 12 : 12)}px`;
    tip.style.top = '8px';
  });
  hit.addEventListener('mouseleave', () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); });
}
