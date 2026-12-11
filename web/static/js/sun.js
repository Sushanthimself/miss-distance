// Kessler Lookout — sunlight: the Sun's direction, the Earth's shadow on the
// globe and its objects, and the selected object's sunlight / eclipse times.
//
// Sun: Astronomical Almanac low-precision formula (≈0.01°), equatorial frame
// of date, turned Earth-fixed with GMST (IAU 1982, as SGP4 uses). Shadow:
// conical umbra/penumbra of the Earth (Montenbruck & Gill §3.4), evaluated on
// the GPU for every dot.

let sunOn = true;
let sunReport = null;          // /api/satellite/<id>/sun of the selected object
let sunFetching = false;

function gmst1982(unix) {
  const t = (unix / 86400 + 2440587.5 - 2451545.0) / 36525;
  const sec = 67310.54841 + (876600 * 3600 + 8640184.812866) * t + 0.093104 * t * t - 6.2e-6 * t * t * t;
  return ((((sec % 86400) + 86400) % 86400) / 86400) * 2 * Math.PI;
}

// Unit vector to the Sun, equatorial frame of date
function sunEci(unix) {
  const n = unix / 86400 + 2440587.5 - 2451545.0;
  const rad = Math.PI / 180;
  const L = (280.460 + 0.9856474 * n) * rad, g = (357.528 + 0.9856003 * n) * rad;
  const lam = L + 1.915 * rad * Math.sin(g) + 0.020 * rad * Math.sin(2 * g);
  const eps = (23.439 - 0.0000004 * n) * rad;
  return [Math.cos(lam), Math.cos(eps) * Math.sin(lam), Math.sin(eps) * Math.sin(lam)];
}

// Sun direction in scene coordinates (Earth-fixed, mapped (x, z, −y))
function sunDirScene(unix, out = new THREE.Vector3()) {
  const [x, y, z] = sunEci(unix);
  const th = gmst1982(unix), c = Math.cos(th), s = Math.sin(th);
  return out.set(c * x + s * y, z, -(-s * x + c * y)).normalize();
}

// Fraction of the Sun seen from a scene-space point (1 lit, 0 umbra), the
// same conical edges the GPU uses for the dots
function sceneShade(p, sun) {
  const s = p.dot(sun);
  if (s >= 0) return 1;
  const d = Math.sqrt(Math.max(p.lengthSq() - s * s, 0)), behind = -s;
  const lo = 1 - 0.0046 * behind, hi = 1 + 0.0047 * behind + 1e-4;
  const x = Math.min(Math.max((d - lo) / (hi - lo), 0), 1);
  return x * x * (3 - 2 * x);
}

// GLSL: dims a Points material's colour where the dot is in the Earth's shadow
const SHADOW_VERTEX = `
  { float s = dot(position, sunDir);
    float behind = max(-s, 0.0);
    float d = length(position - s * sunDir);
    float lit = smoothstep(1.0 - 0.0046 * behind, 1.0 + 0.0047 * behind + 1e-4, d);
    vShade = s >= 0.0 ? 1.0 : mix(1.0, lit, shadowOn); }`;

function withShadow(material, uniforms) {
  material.onBeforeCompile = (sh) => {
    sh.uniforms.sunDir = uniforms.sunDir;
    sh.uniforms.shadowOn = uniforms.shadowOn;
    sh.vertexShader = 'uniform vec3 sunDir;\nuniform float shadowOn;\nvarying float vShade;\n' +
      sh.vertexShader.replace('#include <begin_vertex>', `#include <begin_vertex>\n${SHADOW_VERTEX}`);
    sh.fragmentShader = 'varying float vShade;\n' +
      sh.fragmentShader.replace('#include <color_fragment>', '#include <color_fragment>\n  diffuseColor.rgb *= mix(0.32, 1.0, vShade);');
  };
  material.customProgramCacheKey = () => 'earth-shadow';
  return material;
}

function initSunLighting(view) {
  view.onFrame(() => {
    if (typeof simNow === 'function') sunDirScene(simNow(), view.sunUniforms.sunDir.value);
    refreshSunState();
  });
  setSunlight(true);
}

function setSunlight(on) {
  sunOn = on;
  if (earthView) earthView.setDayNight(on);
  const b = $('sunBtn');
  if (b) { b.classList.toggle('active', on); b.setAttribute('aria-pressed', String(on)); }
  const lg = $('lgShadow');
  if (lg) lg.hidden = !on;
}

// ---------------------------------------------------------------------------
// Details panel: sunlight of the selected object
// ---------------------------------------------------------------------------
const SUN_STATE = {
  SUNLIT: { label: 'In sunlight', color: '#ffd166' },
  PENUMBRA: { label: 'In penumbra', color: '#c9a35a' },
  UMBRA: { label: "In the Earth's shadow", color: '#8fa3c0' },
};

async function loadSun(norad, t = null) {
  const box = $('sunBox');
  if (!box || sunFetching === norad) return;
  sunFetching = norad;
  const at = t ?? (typeof simNow === 'function' ? simNow() : Date.now() / 1000);
  try {
    const d = await fetchJSON(`/api/satellite/${norad}/sun?t=${at}`);
    if (norad !== selectedNorad) return;
    sunReport = d;
    renderSun();
  } catch (e) {
    if (norad === selectedNorad) box.innerHTML = `<div class="fine">Unavailable: ${escapeHtml(e.message || String(e))}</div>`;
  } finally {
    if (sunFetching === norad) sunFetching = false;
  }
}

function fmtMinutes(s) {
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`;
}

function liveSunState() {
  // State of the selected object at the displayed time, from its marker on the globe
  if (!earthView || !earthView.marker.visible) return null;
  const a = earthView.marker.geometry.attributes.position;
  const p = new THREE.Vector3(a.getX(0), a.getY(0), a.getZ(0));
  const nu = sceneShade(p, earthView.sunUniforms.sunDir.value);
  return nu > 0.999 ? 'SUNLIT' : nu < 0.001 ? 'UMBRA' : 'PENUMBRA';
}

function renderSun() {
  const d = sunReport, box = $('sunBox');
  if (!d || !box) return;
  const t = typeof simNow === 'function' ? simNow() : d.t_unix;
  const state = liveSunState() || d.state;
  const st = SUN_STATE[state];
  const ecl = d.eclipse_fraction_sampled ?? d.eclipse_fraction;
  const next = [];
  if (d.next_entry_unix && d.next_entry_unix > t) next.push(['Next shadow entry', d.next_entry_unix]);
  if (d.next_exit_unix && d.next_exit_unix > t) next.push(['Next shadow exit', d.next_exit_unix]);
  next.sort((x, y) => x[1] - y[1]);
  box.innerHTML = `
    <div class="sun-state" style="--c:${st.color}"><i></i><span id="sunState">${st.label}</span></div>
    <dl class="kv">
      <dt>β angle</dt><dd>${d.beta_deg.toFixed(1)}° <span class="dim">· Sun above the orbit plane</span></dd>
      <dt>Eclipse</dt><dd>${ecl ? `${(ecl * 100).toFixed(0)}% of each orbit <span class="dim">· ≈ ${fmtMinutes(ecl * d.period_min * 60)} in shadow</span>` : 'none: sunlit all orbit'}</dd>
      ${next.map(([k, u]) => `<dt>${k}</dt><dd>${fmtUtc(u).replace(' UTC', '')} UTC <span class="dim">· in ${fmtMinutes(u - t)}</span></dd>`).join('')}
    </dl>`;
}

function refreshSunState() {
  if (!sunReport || !selectedNorad || sunReport.norad_id !== selectedNorad) return;
  const t = typeof simNow === 'function' ? simNow() : 0;
  const el = $('sunState');
  if (el) {
    const st = SUN_STATE[liveSunState() || sunReport.state];
    if (el.textContent !== st.label) { el.textContent = st.label; el.parentElement.style.setProperty('--c', st.color); }
  }
  // Refetch once both reported crossings are behind us, or when the clock jumps back
  const crossings = [sunReport.next_entry_unix, sunReport.next_exit_unix].filter(Boolean);
  const passed = crossings.length > 0 && crossings.every((u) => u < t);
  if (!sunFetching && (passed || t < sunReport.t_unix - 60 || t - sunReport.t_unix > 6 * 3600)) loadSun(selectedNorad, t);
}

setInterval(() => { if (sunReport && $('sunBox') && sunReport.norad_id === selectedNorad) renderSun(); }, 5000);
