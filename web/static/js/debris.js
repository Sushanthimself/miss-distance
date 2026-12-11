// Kessler Lookout — simulated debris cloud of a hypothetical collision
//
// The server samples the fragments (NASA standard breakup model) and returns
// each one's orbital elements at the collision. Here every fragment is moved
// analytically: Kepler's equation plus the secular J2 drift of the node,
// perigee and mean anomaly, then rotated from TEME to Earth-fixed with GMST
// (IAU 1982, as SGP4 uses; gmst1982 in sun.js). Fragments are hidden once past their predicted
// re-entry.

const DEBRIS_COLOR = 0xff6b3d;
const MU_KM3 = 398600.4418;
const J2_EARTH = 1.08262668e-3;
let debris = null;
let debrisHooked = false;

function showDebrisCloud(data) {
  if (!earthView || !data) return;
  clearDebrisCloud();
  const f = data.fragments;
  const keep = [];
  for (let k = 0; k < f.a_km.length; k++) if (f.a_km[k] != null && f.e[k] < 1) keep.push(k);
  const n = keep.length;
  const el = new Float64Array(n * 9);        // a, e, i, raan, argp, M0, dRaan, dArgp, dM
  const life = new Float64Array(n);
  keep.forEach((k, j) => {
    const a = f.a_km[k], e = f.e[k], i = f.i[k];
    const nMean = Math.sqrt(MU_KM3 / (a * a * a));
    const p = a * (1 - e * e);
    const q = 1.5 * J2_EARTH * (R_EARTH_KM / p) ** 2 * nMean;
    const c = Math.cos(i);
    el.set([a, e, i, f.raan[k], f.argp[k], f.M[k], -q * c, 0.5 * q * (5 * c * c - 1),
      nMean + 0.5 * q * Math.sqrt(1 - e * e) * (3 * c * c - 1)], j * 9);
    life[j] = f.lifetime_days[k] == null ? Infinity : f.lifetime_days[k] * 86400;
  });

  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3).setUsage(THREE.DynamicDrawUsage));
  g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 20);
  const pts = new THREE.Points(g, withShadow(new THREE.PointsMaterial({
    color: DEBRIS_COLOR, size: 3.4 * earthView.dpr, sizeAttenuation: false, map: earthView.dotMap,
    transparent: true, alphaTest: 0.2, depthWrite: false,
  }), earthView.sunUniforms));
  pts.renderOrder = 3;
  earthView.scene.add(pts);
  debris = { data, n, el, life, pts, epoch: data.tca_unix, real: Math.round(data.counts['>10cm']) };
  if (!debrisHooked) earthView.onFrame(() => updateDebris(simNow()));
  debrisHooked = true;

  $('debrisBanner').hidden = false;
  $('lgDebris').hidden = false;
  if (typeof closeModal === 'function') closeModal();
  setSim(debris.epoch - 45, { play: true });
  setSpeed(300);
  $('speedSel').value = '300';
  syncPlayButton();
  updateDebris(debris.epoch);
  const p0 = pts.geometry.attributes.position.array;
  earthView.flyToScenePoint(new THREE.Vector3(p0[0], p0[1], p0[2]), 3.0);
}

function updateDebris(t) {
  const d = debris;
  if (!d) return;
  const dt = t - d.epoch;
  const out = d.pts.geometry.attributes.position.array;
  d.pts.visible = dt >= 0;
  if (dt < 0) return;
  const th = gmst1982(t), ct = Math.cos(th), st = Math.sin(th), R = R_EARTH_KM;
  let alive = 0;
  for (let j = 0; j < d.n; j++) {
    const o = j * 9, el = d.el;
    if (dt > d.life[j]) { out[j * 3] = out[j * 3 + 1] = out[j * 3 + 2] = 0; continue; }
    alive++;
    const a = el[o], e = el[o + 1], inc = el[o + 2];
    const W = el[o + 3] + el[o + 6] * dt, w = el[o + 4] + el[o + 7] * dt;
    const M = (el[o + 5] + el[o + 8] * dt) % (2 * Math.PI);
    let E = e < 0.8 ? M : Math.PI;
    for (let it = 0; it < 8; it++) E -= (E - e * Math.sin(E) - M) / (1 - e * Math.cos(E));
    const xp = a * (Math.cos(E) - e), yp = a * Math.sqrt(1 - e * e) * Math.sin(E);
    const cW = Math.cos(W), sW = Math.sin(W), cw = Math.cos(w), sw = Math.sin(w), ci = Math.cos(inc), si = Math.sin(inc);
    const X = (cW * cw - sW * sw * ci) * xp + (-cW * sw - sW * cw * ci) * yp;
    const Y = (sW * cw + cW * sw * ci) * xp + (-sW * sw + cW * cw * ci) * yp;
    const Z = sw * si * xp + cw * si * yp;
    const xe = ct * X + st * Y, ye = -st * X + ct * Y;
    out[j * 3] = xe / R; out[j * 3 + 1] = Z / R; out[j * 3 + 2] = -ye / R;
  }
  d.pts.geometry.attributes.position.needsUpdate = true;
  d.alive = alive;
}

function debrisCaption() {
  const d = debris;
  if (!d) return '';
  const dt = simNow() - d.epoch;
  const shown = d.n < d.real ? `${d.n.toLocaleString()} of ${d.real.toLocaleString()}` : d.real.toLocaleString();
  if (dt < 0) return `Simulated debris cloud · collision in ${Math.ceil(-dt)} s`;
  const h = Math.floor(dt / 3600), m = Math.floor((dt % 3600) / 60);
  const days = dt >= 86400 ? `${Math.floor(dt / 86400)} d ` : '';
  return `Simulated debris cloud · ${shown} fragments ≥ 10 cm · T+${days}${String(h % 24).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

function clearDebrisCloud() {
  if (!debris) return false;
  earthView.scene.remove(debris.pts);
  debris.pts.geometry.dispose();
  debris.pts.material.dispose();
  debris = null;
  $('debrisBanner').hidden = true;
  $('lgDebris').hidden = true;
  return true;
}
