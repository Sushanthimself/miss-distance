// Kessler Lookout — 3D views (Three.js)
//
//  EarthView : the main Earth-fixed globe with every catalog object
//  GlobeView : the small inertial (TEME) view in the event modal
//
// Axis mapping: ECEF/TEME (X, Y, Z) with Z = spin axis  ->  scene (x, z, -y), y-up.

const R_EARTH_KM = 6378.137;
const EARTH_TEXTURE_URL = 'https://unpkg.com/three-globe@2.31.1/example/img/earth-blue-marble.jpg';
const EARTH_NIGHT_URL = 'https://unpkg.com/three-globe@2.31.1/example/img/earth-night.jpg';

// Day/night Earth: the day texture lit by the Sun, city lights on the night side
const EARTH_DN_VERTEX = `
  varying vec2 vUv; varying vec3 vN;
  void main() { vUv = uv; vN = normalize((modelMatrix * vec4(position, 0.0)).xyz);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
const EARTH_DN_FRAGMENT = `
  uniform sampler2D dayTex; uniform sampler2D nightTex; uniform float hasDay; uniform float hasNight;
  uniform vec3 sunDir; varying vec2 vUv; varying vec3 vN;
  void main() {
    float l = dot(normalize(vN), sunDir);
    vec3 base = hasDay > 0.5 ? texture2D(dayTex, vUv).rgb : vec3(0.11, 0.23, 0.34);
    vec3 lights = hasNight > 0.5 ? texture2D(nightTex, vUv).rgb : vec3(0.0);
    float day = smoothstep(-0.08, 0.10, l);
    vec3 dayc = base * (0.62 + 0.55 * max(l, 0.0));
    vec3 nightc = base * 0.17 + lights * vec3(1.0, 0.86, 0.62) * 0.85;
    gl_FragColor = vec4(mix(nightc, dayc, day), 1.0);
  }`;
const TYPE_COLORS = { P: 0x6fe3a5, D: 0xf5a524, R: 0xb69cf0, U: 0x93a1b3 };

function ecefToScene(p, out = new THREE.Vector3()) {
  return out.set(p[0] / R_EARTH_KM, p[2] / R_EARTH_KM, -p[1] / R_EARTH_KM);
}

function dotTexture(ring = true) {
  const c = document.createElement('canvas');
  c.width = c.height = 64;
  const g = c.getContext('2d');
  if (ring) {
    g.fillStyle = 'rgba(4, 8, 14, 0.85)';
    g.beginPath(); g.arc(32, 32, 30, 0, Math.PI * 2); g.fill();
  }
  g.fillStyle = '#ffffff';
  g.beginPath(); g.arc(32, 32, ring ? 20 : 30, 0, Math.PI * 2); g.fill();
  const t = new THREE.CanvasTexture(c);
  t.minFilter = THREE.LinearFilter;
  return t;
}

// ---------------------------------------------------------------------------
// Main Earth-fixed globe
// ---------------------------------------------------------------------------
class EarthView {
  constructor(canvas) {
    this.canvas = canvas;
    this.stage = canvas.parentElement;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    this.renderer.setPixelRatio(this.dpr);
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(34, 1, 0.01, 100);
    this.camLat = 12; this.camLon = -50; this.camDist = 4.3;
    this.frameHooks = [];
    this.onPick = null;
    this._tween = null;
    this.dotMap = dotTexture(true);
    this.hl = null;             // highlighted subset (a constellation or the re-entry watch), drawn on top of the dimmed cloud
    this.hlIdx = null;          // catalog indices of the highlighted objects
    this._focus = false;

    // Lighting: soft headlight so the whole visible disc is readable
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.72));
    this.headlight = new THREE.DirectionalLight(0xffffff, 0.55);
    this.scene.add(this.headlight);

    // Sun direction (scene coordinates) and shadow switch, shared by the Earth and every dot layer
    this.sunUniforms = { sunDir: { value: new THREE.Vector3(1, 0, 0) }, shadowOn: { value: 1.0 } };

    // Earth: flat-lit (headlight) or day/night
    const earthMat = new THREE.MeshPhongMaterial({ color: 0x1d3b57, shininess: 6, specular: 0x111111 });
    this.earthFlat = earthMat;
    this.earthDayNight = new THREE.ShaderMaterial({
      uniforms: { dayTex: { value: null }, nightTex: { value: null }, hasDay: { value: 0 }, hasNight: { value: 0 },
        sunDir: this.sunUniforms.sunDir },
      vertexShader: EARTH_DN_VERTEX, fragmentShader: EARTH_DN_FRAGMENT,
    });
    this.earth = new THREE.Mesh(new THREE.SphereGeometry(1, 96, 64), earthMat);
    this.scene.add(this.earth);
    const loader = new THREE.TextureLoader().setCrossOrigin('anonymous');
    loader.load(EARTH_TEXTURE_URL, (tex) => {
      tex.anisotropy = this.renderer.capabilities.getMaxAnisotropy();
      earthMat.map = tex;
      earthMat.color.set(0xffffff);
      earthMat.needsUpdate = true;
      this.earthDayNight.uniforms.dayTex.value = tex;
      this.earthDayNight.uniforms.hasDay.value = 1;
    }, undefined, () => console.warn('Earth texture unavailable; using a plain globe'));
    loader.load(EARTH_NIGHT_URL, (tex) => {
      tex.anisotropy = this.renderer.capabilities.getMaxAnisotropy();
      this.earthDayNight.uniforms.nightTex.value = tex;
      this.earthDayNight.uniforms.hasNight.value = 1;
    }, undefined, () => console.warn('Night-lights texture unavailable'));

    // Atmosphere rim
    const atmo = new THREE.Mesh(new THREE.SphereGeometry(1.03, 64, 48), new THREE.ShaderMaterial({
      vertexShader: 'varying vec3 vN; void main(){ vN = normalize(normalMatrix * normal); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: 'varying vec3 vN; void main(){ float i = pow(max(0.0, 0.62 - dot(vN, vec3(0.0, 0.0, 1.0))), 2.2); gl_FragColor = vec4(0.45, 0.78, 1.0, 1.0) * i; }',
      blending: THREE.AdditiveBlending, side: THREE.BackSide, transparent: true, depthWrite: false,
    }));
    this.scene.add(atmo);

    // Catalog cloud (filled by setObjects / positions)
    this.points = null;
    this.count = 0;

    // Selected object: orbit ring, Earth-relative path, marker
    const lineMat = (color, opacity) => new THREE.LineBasicMaterial({ color, transparent: true, opacity });
    this.ring = new THREE.Line(new THREE.BufferGeometry(), lineMat(0x8affc8, 1.0));
    this.path = new THREE.Line(new THREE.BufferGeometry(), lineMat(0x8affc8, 1.0));
    this.ring.renderOrder = this.path.renderOrder = 4;
    this.ring.visible = this.path.visible = false;
    this.ring.frustumCulled = this.path.frustumCulled = false;
    this.scene.add(this.ring, this.path);
    this.marker = this._makeMarker(0xeafff4, 11);
    this.markerB = this._makeMarker(0xff4d5e, 11);
    this.encA = new THREE.Line(new THREE.BufferGeometry(), lineMat(0x5fe3a1, 0.95));
    this.encB = new THREE.Line(new THREE.BufferGeometry(), lineMat(0xff4d5e, 0.95));
    this.encA.visible = this.encB.visible = false;
    this.encA.frustumCulled = this.encB.frustumCulled = false;
    this.scene.add(this.encA, this.encB);

    // Re-entry: nominal last-orbit ground track and the ±inclination band it can fall in
    this.reTrack = new THREE.Line(new THREE.BufferGeometry(), lineMat(0xff4d5e, 0.95));
    this.reTrack.renderOrder = 4;
    this.reTrack.frustumCulled = false;
    this.reBand = new THREE.Group();
    const bandMat = new THREE.LineDashedMaterial({ color: 0xff4d5e, transparent: true, opacity: 0.7, dashSize: 0.03, gapSize: 0.02 });
    for (let k = 0; k < 2; k++) {
      const ring = new THREE.LineLoop(new THREE.BufferGeometry(), bandMat);
      ring.frustumCulled = false;
      this.reBand.add(ring);
    }
    this.reTrack.visible = this.reBand.visible = false;
    this.scene.add(this.reTrack, this.reBand);

    this._bindControls();
    new ResizeObserver(() => this.resize()).observe(this.stage);
    this.resize();
    this._placeCamera();
    this._loop();
  }

  _makeMarker(color, sizePx) {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute([0, 0, 0], 3));
    const m = new THREE.Points(g, new THREE.PointsMaterial({
      color, size: sizePx * this.dpr, sizeAttenuation: false, map: dotTexture(true),
      transparent: true, alphaTest: 0.2, depthTest: true,
    }));
    m.visible = false;
    m.renderOrder = 5;
    this.scene.add(m);
    return m;
  }

  setMarker(marker, vec) {
    if (!vec) { marker.visible = false; return; }
    marker.geometry.attributes.position.setXYZ(0, vec.x, vec.y, vec.z);
    marker.geometry.attributes.position.needsUpdate = true;
    marker.visible = true;
  }

  // types: string of P/D/R/U, one per object
  setObjects(types) {
    this.setHighlight(null);
    if (this.points) { this.scene.remove(this.points); this.points.geometry.dispose(); }
    this.count = types.length;
    const pos = new Float32Array(this.count * 3);
    const col = new Float32Array(this.count * 3);
    const c = new THREE.Color();
    for (let i = 0; i < this.count; i++) {
      c.setHex(TYPE_COLORS[types[i]] || TYPE_COLORS.U);
      col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3).setUsage(THREE.DynamicDrawUsage));
    g.setAttribute('color', new THREE.BufferAttribute(col, 3));
    g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 20);
    this.points = new THREE.Points(g, withShadow(new THREE.PointsMaterial({
      size: 3.8 * this.dpr, sizeAttenuation: false, vertexColors: true, map: this.dotMap,
      // low alpha cut-off so the cloud still shows when faded behind a highlighted constellation
      transparent: true, alphaTest: 0.01, depthWrite: false,
    }), this.sunUniforms));
    this.scene.add(this.points);
    this.positions = pos;
    this._applyOpacity();
  }

  // Draw only these catalog indices at full strength and fade the rest (null clears it).
  // colors: optional Float32Array (r, g, b per highlighted object); default = type colours.
  // size: dot size in CSS px; fade: opacity of the rest of the cloud.
  setHighlight(indices, colors = null, { size = 4.6, fade = 0.16 } = {}) {
    this.hlFade = fade;
    if (this.hl) {
      this.scene.remove(this.hl);
      this.hl.geometry.dispose();
      this.hl.material.dispose();
      this.hl = this.hlIdx = null;
    }
    if (indices && indices.length && this.points) {
      const n = indices.length;
      let col = colors;
      if (!col) {
        col = new Float32Array(n * 3);
        const src = this.points.geometry.attributes.color.array;
        for (let k = 0; k < n; k++) {
          const i = indices[k] * 3;
          col[k * 3] = src[i]; col[k * 3 + 1] = src[i + 1]; col[k * 3 + 2] = src[i + 2];
        }
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3).setUsage(THREE.DynamicDrawUsage));
      g.setAttribute('color', new THREE.BufferAttribute(col, 3));
      g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 20);
      this.hl = new THREE.Points(g, withShadow(new THREE.PointsMaterial({
        size: size * this.dpr, sizeAttenuation: false, vertexColors: true, map: this.dotMap,
        transparent: true, alphaTest: 0.2, depthWrite: false,
      }), this.sunUniforms));
      this.hl.renderOrder = 3;
      this.hlIdx = indices;
      this.scene.add(this.hl);
      this._copyHighlight();
    }
    this._applyOpacity();
  }

  _copyHighlight() {
    if (!this.hl) return;
    const out = this.hl.geometry.attributes.position.array, src = this.positions, idx = this.hlIdx;
    for (let k = 0; k < idx.length; k++) {
      const i = idx[k] * 3;
      out[k * 3] = src[i]; out[k * 3 + 1] = src[i + 1]; out[k * 3 + 2] = src[i + 2];
    }
    this.hl.geometry.attributes.position.needsUpdate = true;
  }

  _applyOpacity() {
    if (this.points) this.points.material.opacity = this.hl ? this.hlFade : (this._focus ? 0.45 : 1.0);
  }

  // Fade the cloud while something is selected so its path stands out
  setFocusMode(on) {
    this._focus = on;
    this._applyOpacity();
  }

  positionsUpdated() {
    if (this.points) this.points.geometry.attributes.position.needsUpdate = true;
    this._copyHighlight();
  }

  setLine(line, points) {
    // points: array of [x,y,z] km or null (gap); gaps are bridged by skipping
    const v = [];
    for (const p of points) if (p) v.push(ecefToScene(p));
    line.geometry.dispose();
    line.geometry = new THREE.BufferGeometry().setFromPoints(v);
  }

  // Sunlight on: day/night Earth and dots dimmed in the Earth's shadow; off: flat headlight
  setDayNight(on) {
    this.earth.material = on ? this.earthDayNight : this.earthFlat;
    this.sunUniforms.shadowOn.value = on ? 1.0 : 0.0;
  }

  setReentryGround(track) {
    // track: ground_track from /api/satellite/<id>/decay, or null to hide
    if (!track) { this.reTrack.visible = this.reBand.visible = false; return; }
    this.setLine(this.reTrack, track.ecef_km);
    this.reTrack.visible = true;
    const lat = THREE.MathUtils.degToRad(track.lat_limit_deg), r = 1.004;
    this.reBand.children.forEach((ring, k) => {
      const y = (k ? -1 : 1) * Math.sin(lat) * r, rho = Math.cos(lat) * r, pts = [];
      for (let j = 0; j < 180; j++) {
        const a = (j / 180) * Math.PI * 2;
        pts.push(new THREE.Vector3(rho * Math.cos(a), y, rho * Math.sin(a)));
      }
      ring.geometry.dispose();
      ring.geometry = new THREE.BufferGeometry().setFromPoints(pts);
      ring.computeLineDistances();
    });
    // When the window spans more than an orbit, it could come down anywhere under the orbit
    this.reBand.visible = track.orbits_in_window > 1.5;
  }

  // ------------------------------------------------------------ camera
  _placeCamera() {
    const lat = THREE.MathUtils.degToRad(this.camLat), lon = THREE.MathUtils.degToRad(this.camLon);
    const dir = [Math.cos(lat) * Math.cos(lon), Math.cos(lat) * Math.sin(lon), Math.sin(lat)];
    this.camera.position.set(dir[0], dir[2], -dir[1]).multiplyScalar(this.camDist);
    this.camera.lookAt(0, 0, 0);
    this.headlight.position.copy(this.camera.position);
  }

  resetView() { this.flyTo(12, -50, 4.3); }

  flyTo(lat, lon, dist = this.camDist) {
    const from = { lat: this.camLat, lon: this.camLon, dist: this.camDist };
    let dLon = ((lon - from.lon + 540) % 360) - 180;
    const start = performance.now();
    this._tween = (now) => {
      const k = Math.min(1, (now - start) / 700);
      const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
      this.camLat = from.lat + (lat - from.lat) * e;
      this.camLon = from.lon + dLon * e;
      this.camDist = from.dist + (dist - from.dist) * e;
      this._placeCamera();
      if (k >= 1) this._tween = null;
    };
  }

  flyToScenePoint(v, dist) {
    const lat = THREE.MathUtils.radToDeg(Math.asin(v.y / v.length()));
    const lon = THREE.MathUtils.radToDeg(Math.atan2(-v.z, v.x));
    this.flyTo(lat, lon, dist ?? Math.min(this.camDist, 3.4));
  }

  _bindControls() {
    const el = this.canvas;
    let down = null;
    el.addEventListener('pointerdown', (e) => {
      down = { x: e.clientX, y: e.clientY, lat: this.camLat, lon: this.camLon, moved: false };
      el.setPointerCapture(e.pointerId);
      this._tween = null;
    });
    el.addEventListener('pointermove', (e) => {
      if (!down) return;
      const dx = e.clientX - down.x, dy = e.clientY - down.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) { down.moved = true; el.classList.add('dragging'); }
      const k = 0.25 * (this.camDist - 1) / 2.6;
      this.camLon = down.lon - dx * k;
      this.camLat = Math.max(-85, Math.min(85, down.lat + dy * k));
      this._placeCamera();
    });
    const up = (e) => {
      if (down && !down.moved && this.onPick) {
        const idx = this.pick(e.clientX, e.clientY);
        if (idx != null) this.onPick(idx);
      }
      down = null;
      el.classList.remove('dragging');
    };
    el.addEventListener('pointerup', up);
    el.addEventListener('pointercancel', () => { down = null; el.classList.remove('dragging'); });
    el.addEventListener('wheel', (e) => {
      e.preventDefault();
      this._tween = null;
      this.camDist = Math.max(1.25, Math.min(14, this.camDist * (e.deltaY > 0 ? 1.08 : 0.92)));
      this._placeCamera();
    }, { passive: false });
  }

  // Distance along a camera ray to the Earth's surface (Infinity if missed)
  _earthHit(origin, dir) {
    const b = origin.dot(dir), c = origin.lengthSq() - 1;
    const disc = b * b - c;
    return disc < 0 ? Infinity : -b - Math.sqrt(disc);
  }

  isOccluded(v) {
    const o = this.camera.position;
    const d = v.clone().sub(o);
    const len = d.length();
    return this._earthHit(o, d.divideScalar(len)) < len - 1e-4;
  }

  pick(clientX, clientY) {
    if (!this.points) return null;
    const r = this.canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, this.camera);
    ray.params.Points.threshold = 0.012 * this.camDist / 3;
    const tEarth = this._earthHit(ray.ray.origin, ray.ray.direction);
    // With a constellation highlighted, only its members can be picked
    const target = this.hl || this.points;
    const hits = ray.intersectObject(target).filter((h) => h.distance < tEarth + 1e-3);
    if (!hits.length) return null;
    hits.sort((a, b) => a.distanceToRay - b.distanceToRay);
    return this.hl ? this.hlIdx[hits[0].index] : hits[0].index;
  }

  // Place an HTML label above a scene point (hidden when behind Earth)
  placeLabel(el, v, text) {
    if (!v) { el.hidden = true; return; }
    const p = v.clone().project(this.camera);
    if (p.z > 1 || this.isOccluded(v)) { el.hidden = true; return; }
    const w = this.stage.clientWidth, h = this.stage.clientHeight;
    el.style.left = `${((p.x + 1) / 2) * w}px`;
    el.style.top = `${((1 - p.y) / 2) * h}px`;
    if (el.textContent !== text) el.textContent = text;
    el.hidden = false;
  }

  resize() {
    const w = this.stage.clientWidth, h = this.stage.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  onFrame(fn) { this.frameHooks.push(fn); }

  _loop() {
    const tick = (now) => {
      if (this._tween) this._tween(now);
      for (const fn of this.frameHooks) {
        try { fn(now); } catch (e) { console.error(e); }
      }
      this.renderer.render(this.scene, this.camera);
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }
}

// ---------------------------------------------------------------------------
// Small inertial view used by the event modal (TEME positions, exaggerated altitude)
// ---------------------------------------------------------------------------
const EARTH_UNITS = 1.6;
const ALT_EXAGGERATION = 2.5;

function temeToScene(p) {
  const r = Math.hypot(p[0], p[1], p[2]) || 1;
  const rs = EARTH_UNITS * (1 + ((r - R_EARTH_KM) / R_EARTH_KM) * ALT_EXAGGERATION);
  return new THREE.Vector3((p[0] / r) * rs, (p[2] / r) * rs, (-p[1] / r) * rs);
}

class GlobeView {
  constructor(canvas, width, height, opts = {}) {
    this.canvas = canvas;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(45, width / height, 0.01, 1000);
    this.camDist = opts.camDist || 6.2;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    this.renderer.setSize(width, height, false);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.yaw = 0.6;
    this.pitch = 0.35;
    this.objects = [];
    this.frameHooks = [];
    this.raf = null;

    this.scene.add(new THREE.AmbientLight(0x9fb4c8, 0.9));
    const sun = new THREE.DirectionalLight(0xffffff, 0.7);
    sun.position.set(5, 3, 5);
    this.scene.add(sun);

    this.world = new THREE.Group();
    this.scene.add(this.world);
    const mat = new THREE.MeshPhongMaterial({ color: 0x1d3b57, shininess: 6 });
    if (earthView && earthView.earth.material.map) {
      mat.map = earthView.earth.material.map;
      mat.color.set(0xffffff);
    }
    this.earth = new THREE.Mesh(new THREE.SphereGeometry(EARTH_UNITS, 48, 32), mat);
    this.world.add(this.earth);

    this._bindDrag();
    this._placeCamera();
  }

  _bindDrag() {
    let dragging = false, lx = 0, ly = 0;
    this.canvas.style.cursor = 'grab';
    this.canvas.addEventListener('pointerdown', (e) => {
      dragging = true; lx = e.clientX; ly = e.clientY;
      this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      this.yaw -= (e.clientX - lx) * 0.01;
      this.pitch = Math.max(-1.4, Math.min(1.4, this.pitch + (e.clientY - ly) * 0.01));
      lx = e.clientX; ly = e.clientY;
      this._placeCamera();
    });
    const stop = () => { dragging = false; };
    this.canvas.addEventListener('pointerup', stop);
    this.canvas.addEventListener('pointercancel', stop);
    this.canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      this.camDist = Math.max(2.2, Math.min(14, this.camDist * (e.deltaY > 0 ? 1.1 : 0.9)));
      this._placeCamera();
    }, { passive: false });
  }

  _placeCamera() {
    const d = this.camDist;
    this.camera.position.set(
      d * Math.cos(this.pitch) * Math.sin(this.yaw),
      d * Math.sin(this.pitch),
      d * Math.cos(this.pitch) * Math.cos(this.yaw)
    );
    this.camera.lookAt(0, 0, 0);
  }

  addTrack(points, color, opacity = 0.9) {
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(points.map(temeToScene)),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity }));
    this.world.add(line);
    this.objects.push(line);
    return line;
  }

  addMarker(color, size = 0.07) {
    const m = new THREE.Mesh(new THREE.SphereGeometry(size, 16, 16), new THREE.MeshBasicMaterial({ color }));
    this.world.add(m);
    this.objects.push(m);
    return m;
  }

  onFrame(fn) { this.frameHooks.push(fn); }

  start() {
    this.stop();
    const loop = () => {
      for (const fn of this.frameHooks) fn();
      this.renderer.render(this.scene, this.camera);
      this.raf = requestAnimationFrame(loop);
    };
    loop();
  }

  stop() {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
  }
}

let earthView = null;
