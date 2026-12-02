// Route lines drawn in screen space on the draped world, with progressive reveal
// (routes grow from their start as the replay passes them) and a marker at the tip.
// Each route has a type: an index into the palette (one entry per activity category).
import * as THREE from "three";

const MAX_TYPES = 6;
const DEFAULT_PALETTE = ["#ff7448", "#63c7d8"];

const VERT = /* glsl */ `
attribute vec3 aA; attribute vec3 aB; attribute float aSide; attribute float aEnd;
attribute vec4 aInfo;   // route ordinal, type (0 run / 1 walk), along at A, along at B
attribute vec3 aColA; attribute vec3 aColB;
uniform float uExag, uE0, uLift, uCut, uWidth, uHi, uHalfW, uHalfH, uMax, uGlow, uHeatOn, uDim;
uniform float uShow[${MAX_TYPES}]; uniform vec3 uCol[${MAX_TYPES}];
uniform vec2 uRes, uSpan; uniform sampler2D uHeat;
varying vec3 vCol; varying float vA; varying float vEdge;
vec3 wp(vec3 a){ return vec3(a.x, (a.z - uE0) * uExag + uLift, a.y); }
vec3 ramp(float n, vec3 c0, vec3 c1, vec3 c2, vec3 c3){
  return n < .3 ? mix(c0, c1, n / .3) : n < .68 ? mix(c1, c2, (n - .3) / .38) : mix(c2, c3, (n - .68) / .32);
}
void main(){
  float k = aInfo.x;
  int ti = int(aInfo.y + .5);
  float show = uShow[ti];
  float a0 = k + aInfo.z, a1 = k + aInfo.w;
  if (show < .5 || a0 >= uCut) { gl_Position = vec4(2., 2., 2., 1.); return; }
  // Grow the segment that straddles the replay cut.
  float t = aInfo.w > aInfo.z ? clamp((uCut - a0) / (a1 - a0), 0., 1.) : 1.;
  vec3 A = aA, B = mix(aA, aB, t);
  bool hi = abs(k - uHi) < .5;
  vec3 P = mix(A, B, aEnd);
  float n = 0.;
  if (uHeatOn > .5) {
    // P.y holds -north; heat rows run south to north.
    vec2 uv = vec2((P.x + uHalfW) / uSpan.x, (uHalfH - P.y) / uSpan.y);
    float cnt = texture2D(uHeat, uv).r * 255.;
    n = clamp(log(1. + cnt) / log(1. + max(uMax, 1.)), 0., 1.);
  }
  vec4 ca = projectionMatrix * modelViewMatrix * vec4(wp(A), 1.);
  vec4 cb = projectionMatrix * modelViewMatrix * vec4(wp(B), 1.);
  if (ca.w <= 0. || cb.w <= 0.) { gl_Position = vec4(2., 2., 2., 1.); return; }
  vec2 sa = ca.xy / ca.w * uRes, sb = cb.xy / cb.w * uRes, dir = sb - sa;
  float L = length(dir); dir = L > 1e-4 ? dir / L : vec2(1., 0.);
  vec2 nrm = vec2(-dir.y, dir.x);
  vec4 c = mix(ca, cb, aEnd);
  float w = uWidth * (hi ? 2.0 : (0.75 + 1.05 * n)) * (uGlow > .5 ? 3.4 : 1.);
  c.xy += (nrm * aSide + dir * (aEnd * 2. - 1.)) * (w * .5) / uRes * c.w;
  gl_Position = c;
  vec3 col;
  // Heat ramp per category: a dim version of its colour, the colour, a pale tint, then white-hot.
  vec3 base = uCol[ti];
  if (uHeatOn > .5) col = ramp(n, base * .45, base, mix(base, vec3(1.), .5), vec3(1., .98, .94));
  else col = mix(aColA, aColB, aEnd * t);
  float recent = exp(-max(uCut - a1, 0.) * 2.5) * uDim;
  if (uGlow > .5) { vA = (uHi >= 0. && !hi) ? 0. : (hi ? .3 : .05 + .22 * n * n) + recent * .25; vCol = hi ? vec3(1.) : col; }
  else { vA = uHi >= 0. ? (hi ? 1. : .14) : (.55 + .45 * n); vCol = hi ? vec3(1., .97, .9) : min(col * (1. + recent * .9), vec3(1.)); }
  vEdge = aSide;
}`;

const FRAG = /* glsl */ `
uniform float uGlow; varying vec3 vCol; varying float vA; varying float vEdge;
void main(){ float d = abs(vEdge); float e = uGlow > .5 ? pow(1. - d, 1.8) : 1. - smoothstep(.5, 1., d); gl_FragColor = vec4(vCol, vA * e); }`;

/**
 * routes: [{ xy: Float32Array|number[] (local metres, world frame), type: 0|1, colors?: Float32Array (rgb per point) }]
 * Route i is revealed while uCut passes i..i+1.
 */
export function createRouteLayer(world, stage, routes, { heat = true, width = 3.2, glow = true,
                                  palette = DEFAULT_PALETTE, icons = [] } = {}) {
  const seg = Math.max(6, world.size / 520);
  const A = [], B = [], side = [], end = [], info = [], colA = [], colB = [], index = [];
  const paths = [];
  let v = 0;
  routes.forEach((r, k) => {
    const pts = [], cols = [];
    const p = r.xy;
    for (let i = 0; i < p.length; i += 2) {
      if (i) {
        const x0 = p[i - 2], y0 = p[i - 1], x1 = p[i], y1 = p[i + 1];
        const n = Math.max(1, Math.ceil(Math.hypot(x1 - x0, y1 - y0) / seg));
        for (let s = 1; s < n; s++) {
          const f = s / n;
          pts.push([x0 + (x1 - x0) * f, y0 + (y1 - y0) * f]);
          if (r.colors) cols.push(lerp3(r.colors, i / 2 - 1, i / 2, f));
        }
      }
      pts.push([p[i], p[i + 1]]);
      if (r.colors) cols.push([r.colors[(i / 2) * 3], r.colors[(i / 2) * 3 + 1], r.colors[(i / 2) * 3 + 2]]);
    }
    const cum = [0];
    for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    const total = cum[cum.length - 1] || 1;
    paths.push({ pts, cum, total });
    const elev = pts.map(([x, y]) => world.elevAt(x, y));
    for (let i = 0; i < pts.length - 1; i++) {
      const P = [pts[i][0], -pts[i][1], elev[i]], Q = [pts[i + 1][0], -pts[i + 1][1], elev[i + 1]];
      const ca = cols[i] || [0, 0, 0], cb = cols[i + 1] || [0, 0, 0];
      for (let q = 0; q < 4; q++) {
        A.push(...P); B.push(...Q); side.push(q & 1 ? 1 : -1); end.push(q >> 1);
        info.push(k, r.type || 0, cum[i] / total, cum[i + 1] / total);
        colA.push(...ca); colB.push(...cb);
      }
      index.push(v, v + 1, v + 2, v + 2, v + 1, v + 3);
      v += 4;
    }
  });

  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(A, 3));
  g.setAttribute("aA", new THREE.Float32BufferAttribute(A, 3));
  g.setAttribute("aB", new THREE.Float32BufferAttribute(B, 3));
  g.setAttribute("aSide", new THREE.Float32BufferAttribute(side, 1));
  g.setAttribute("aEnd", new THREE.Float32BufferAttribute(end, 1));
  g.setAttribute("aInfo", new THREE.Float32BufferAttribute(info, 4));
  g.setAttribute("aColA", new THREE.Float32BufferAttribute(colA, 3));
  g.setAttribute("aColB", new THREE.Float32BufferAttribute(colB, 3));
  g.setIndex(index);

  // Heat grid: distinct routes per ~cell, dilated one cell so parallel GPS traces merge.
  const cs = Math.max(8, world.size / 450);
  const halfW = world.W / 2, halfH = world.H / 2;
  const hx = Math.ceil(world.W / cs), hy = Math.ceil(world.H / cs);
  const heatData = new Uint8Array(hx * hy);
  const heatTex = new THREE.DataTexture(heatData, hx, hy, THREE.RedFormat, THREE.UnsignedByteType);
  heatTex.magFilter = heatTex.minFilter = THREE.LinearFilter;
  heatTex.unpackAlignment = 1;
  heatTex.flipY = false;
  heatTex.needsUpdate = true;
  const cellRoutes = new Map(); // cell -> sorted route ordinals
  const cellOf = (x, y) => {
    const i = Math.floor((x + halfW) / cs), j = Math.floor((y + halfH) / cs);
    return i < 0 || j < 0 || i >= hx || j >= hy ? -1 : j * hx + i;
  };
  paths.forEach((p, k) => {
    const set = new Set();
    for (let i = 0; i < p.pts.length; i++) {
      const c = cellOf(p.pts[i][0], p.pts[i][1]);
      if (c < 0) continue;
      const ci = c % hx, cj = (c / hx) | 0;
      for (let dj = -1; dj <= 1; dj++) for (let di = -1; di <= 1; di++) {
        const I = ci + di, J = cj + dj;
        if (I >= 0 && J >= 0 && I < hx && J < hy) set.add(J * hx + I);
      }
    }
    for (const c of set) { let a = cellRoutes.get(c); if (!a) cellRoutes.set(c, (a = [])); a.push(k); }
  });
  let fullMax = 1;
  for (const a of cellRoutes.values()) fullMax = Math.max(fullMax, a.length);

  const U = {
    uExag: { value: world.exag }, uE0: { value: world.e0 }, uLift: { value: 0.9 }, uCut: { value: routes.length },
    uWidth: { value: width }, uHi: { value: -1 },
    uShow: { value: new Array(MAX_TYPES).fill(1) },
    uCol: { value: Array.from({ length: MAX_TYPES }, (_, i) => new THREE.Color(palette[i] || palette[palette.length - 1])) },
    uRes: { value: new THREE.Vector2(1, 1) },
    uHeat: { value: heatTex }, uHalfW: { value: halfW }, uHalfH: { value: halfH }, uSpan: { value: new THREE.Vector2(hx * cs, hy * cs) }, uMax: { value: fullMax },
    uGlow: { value: 0 }, uHeatOn: { value: heat ? 1 : 0 }, uDim: { value: 0 },
  };
  const mk = (glowPass) => new THREE.ShaderMaterial({
    uniforms: glowPass ? { ...U, uGlow: { value: 1 } } : U, vertexShader: VERT, fragmentShader: FRAG,
    transparent: true, depthWrite: false, side: THREE.DoubleSide,
    blending: glowPass ? THREE.AdditiveBlending : THREE.NormalBlending,
  });
  const group = new THREE.Group();
  if (glow) { const gm = new THREE.Mesh(g, mk(true)); gm.frustumCulled = false; gm.renderOrder = 4; group.add(gm); }
  const mesh = new THREE.Mesh(g, mk(false));
  mesh.frustumCulled = false; mesh.renderOrder = 5;
  group.add(mesh);

  // Runner marker at the growing tip.
  // One marker sprite per icon (runner, bike); the one matching the current route is shown.
  const markers = {};
  for (const [t, color] of palette.entries()) {
    const icon = icons[t] || "runner";
    if (!markers[icon]) { markers[icon] = makeMarkerSprite(icon, color); markers[icon].visible = false; group.add(markers[icon]); }
  }
  if (!Object.keys(markers).length) { markers.runner = makeMarkerSprite("runner", palette[0]); markers.runner.visible = false; group.add(markers.runner); }
  const hideMarkers = () => Object.values(markers).forEach((m) => (m.visible = false));

  const typeShown = (k) => U.uShow.value[routes[k].type || 0] > 0.5;
  let heatCut = -1;
  function updateHeat(cut, force = false) {
    const done = Math.floor(cut);
    if (done === heatCut && !force) return;
    heatCut = done;
    heatData.fill(0);
    let mx = 0;
    for (const [c, list] of cellRoutes) {
      let n = 0;
      for (const k of list) { if (k >= done) break; if (typeShown(k)) n++; }
      heatData[c] = Math.min(n, 255);
      if (n > mx) mx = n;
    }
    heatTex.needsUpdate = true;
    layer.maxHeat = mx;
  }

  const _v = new THREE.Vector3();
  function pointAt(k, frac) {
    const p = paths[k];
    if (!p || p.pts.length < 2) return null;
    const d = frac * p.total;
    let i = 1;
    while (i < p.cum.length - 1 && p.cum[i] < d) i++;
    const f = (d - p.cum[i - 1]) / ((p.cum[i] - p.cum[i - 1]) || 1);
    const x = p.pts[i - 1][0] + (p.pts[i][0] - p.pts[i - 1][0]) * Math.min(1, Math.max(0, f));
    const y = p.pts[i - 1][1] + (p.pts[i][1] - p.pts[i - 1][1]) * Math.min(1, Math.max(0, f));
    return { x, y };
  }

  const layer = {
    group, routes, paths, uniforms: U, maxHeat: fullMax, fullMax,
    resize() {
      U.uRes.value.set((stage.size.w * stage.size.pr) / 2, (stage.size.h * stage.size.pr) / 2);
      U.uWidth.value = width * stage.size.pr;
      Object.values(markers).forEach((m) => m.scale.setScalar(RUNNER_PX / stage.size.h));
    },
    setCut(cut, { replaying = false } = {}) {
      U.uCut.value = cut;
      U.uDim.value = replaying ? 1 : 0;
      if (heat) updateHeat(cut);
      const k = Math.floor(cut);
      if (replaying && k < routes.length && typeShown(k)) layer.placeRunner(k, cut - k);
      else hideMarkers();
    },
    placeRunner(k, frac) {
      const p = pointAt(k, frac);
      hideMarkers();
      if (!p) return;
      const m = markers[icons[routes[k].type || 0] || "runner"] || Object.values(markers)[0];
      world.toVec(p.x, p.y, 2.5, m.position);
      m.visible = true;
    },
    hideRunner: hideMarkers,
    setHighlight(k) { U.uHi.value = k; },
    /** shown: array of booleans per type index. */
    setTypes(shown) {
      U.uShow.value = Array.from({ length: MAX_TYPES }, (_, i) => (shown[i] ? 1 : 0));
      if (!heat) return;
      updateHeat(routes.length, true);
      U.uMax.value = layer.fullMax = Math.max(1, layer.maxHeat);
      updateHeat(U.uCut.value, true);
    },
    setExag(ex) { U.uExag.value = ex; },
    pointAt,
    /** Nearest visible route to local (x, y) within tol metres. */
    nearest(x, y, tol) {
      let best = -1, bd = tol;
      paths.forEach((p, k) => {
        if (k + 1 > U.uCut.value + 1e-6 || !typeShown(k)) return;
        for (let i = 1; i < p.pts.length; i++) {
          const [ax, ay] = p.pts[i - 1], [bx, by] = p.pts[i];
          const dx = bx - ax, dy = by - ay, L2 = dx * dx + dy * dy;
          let f = L2 ? ((x - ax) * dx + (y - ay) * dy) / L2 : 0;
          f = Math.max(0, Math.min(1, f));
          const d = Math.hypot(x - ax - dx * f, y - ay - dy * f);
          if (d < bd) { bd = d; best = k; }
        }
      });
      return best;
    },
    heatAt(x, y) { const c = cellOf(x, y); return c < 0 ? 0 : heatData[c]; },
  };
  layer.resize();
  if (heat) updateHeat(routes.length);
  return layer;
}

const RUNNER_PX = 46;

function lerp3(arr, i0, i1, f) {
  return [0, 1, 2].map((c) => arr[i0 * 3 + c] + (arr[i1 * 3 + c] - arr[i0 * 3 + c]) * f);
}

/** A pin in the category's colour with a runner or cyclist, constant pixel size, always facing the camera. */
function makeMarkerSprite(icon, color) {
  const S = 128, cv = document.createElement("canvas");
  cv.width = cv.height = S;
  const c = cv.getContext("2d");
  // pin: circle + pointer
  c.fillStyle = "rgba(0,0,0,.35)";
  c.beginPath(); c.ellipse(64, 122, 16, 4, 0, 0, Math.PI * 2); c.fill();
  c.fillStyle = color; c.strokeStyle = "#0b1112"; c.lineWidth = 6;
  c.beginPath(); c.arc(64, 50, 40, 0, Math.PI * 2); c.moveTo(48, 86); c.lineTo(64, 118); c.lineTo(80, 86); c.closePath();
  c.stroke(); c.fill();
  c.strokeStyle = "#fffaf3"; c.fillStyle = "#fffaf3"; c.lineWidth = 7; c.lineCap = c.lineJoin = "round";
  if (icon === "bike") drawCyclist(c); else drawRunner(c);
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  const m = new THREE.SpriteMaterial({ map: tex, sizeAttenuation: false, depthTest: false, transparent: true });
  const s = new THREE.Sprite(m);
  s.center.set(0.5, 0.04);
  s.renderOrder = 10;
  return s;
}

function drawCyclist(c) {
  c.lineWidth = 5;
  c.beginPath(); c.arc(44, 64, 13, 0, Math.PI * 2); c.stroke();                   // back wheel
  c.beginPath(); c.arc(86, 64, 13, 0, Math.PI * 2); c.stroke();                   // front wheel
  c.lineWidth = 5.5;
  c.beginPath(); c.moveTo(44, 64); c.lineTo(60, 64); c.lineTo(78, 44); c.lineTo(54, 44); c.lineTo(44, 64); c.stroke(); // frame
  c.beginPath(); c.moveTo(78, 44); c.lineTo(86, 64); c.stroke();                  // fork
  c.lineWidth = 6.5;
  c.beginPath(); c.moveTo(56, 40); c.lineTo(70, 26); c.lineTo(80, 38); c.stroke(); // back + arm to bars
  c.beginPath(); c.moveTo(56, 40); c.lineTo(64, 52); c.lineTo(60, 64); c.stroke(); // leg
  c.beginPath(); c.arc(76, 18, 7, 0, Math.PI * 2); c.fill();                       // head
}

function drawRunner(c) {
  c.beginPath(); c.arc(72, 24, 7.5, 0, Math.PI * 2); c.fill();
  c.beginPath(); c.moveTo(68, 36); c.lineTo(60, 58); c.stroke();                  // torso
  c.beginPath(); c.moveTo(66, 40); c.lineTo(80, 50); c.lineTo(88, 44); c.stroke(); // front arm
  c.beginPath(); c.moveTo(66, 40); c.lineTo(52, 44); c.lineTo(44, 54); c.stroke(); // back arm
  c.beginPath(); c.moveTo(60, 58); c.lineTo(74, 68); c.lineTo(70, 82); c.stroke(); // front leg
  c.beginPath(); c.moveTo(60, 58); c.lineTo(50, 72); c.lineTo(38, 70); c.stroke(); // back leg
}
