// The 3D world for a region: terrain, plinth, roads, buildings, landmark labels.
// Units are metres. Three.js space: X = east, Z = -north, Y = (elev - e0) * exaggeration.
import * as THREE from "three";

const MESH_MAX = 520;          // terrain mesh samples per side; finer detail lives in the hillshade texture
const ROAD_LIFT = 0.35;
const ROAD_STYLE = {
  major: { color: 0x9aa7a1, order: 3 },
  minor: { color: 0x66746f, order: 2 },
  service: { color: 0x4a5652, order: 1 },
};

export function metresPerDegree(lat) {
  const p = (lat * Math.PI) / 180;
  return [
    111412.84 * Math.cos(p) - 93.5 * Math.cos(3 * p) + 0.118 * Math.cos(5 * p),
    111132.92 - 559.82 * Math.cos(2 * p) + 1.175 * Math.cos(4 * p),
  ];
}

export function createWorld(world, stage, { exag = 1 } = {}) {
  const [nx, ny] = world.terrain.grid;
  const s = world.terrain.spacing_m;
  const W = (nx - 1) * s, H = (ny - 1) * s;
  const e0 = world.terrain.min;
  const heights = world.heights;
  const size = Math.max(W, H);
  const group = new THREE.Group();
  let ex = exag;

  // ---- coarse mesh grid (everything drapes on this surface so nothing floats or sinks)
  const step = Math.max(1, Math.ceil(Math.max(nx, ny) / MESH_MAX));
  const mx = Math.floor((nx - 1) / step) + 1, my = Math.floor((ny - 1) / step) + 1;
  const ms = s * step;
  const coarse = new Float32Array(mx * my);
  for (let j = 0; j < my; j++) for (let i = 0; i < mx; i++) coarse[j * mx + i] = heights[j * step * nx + i * step];
  const mW = (mx - 1) * ms, mH = (my - 1) * ms;

  /** Absolute elevation (m) of the draped surface at local metres (x east, y north). */
  function elevAt(x, y) {
    let u = (x + W / 2) / ms, v = (H / 2 - y) / ms;
    u = Math.min(Math.max(u, 0), mx - 1.001); v = Math.min(Math.max(v, 0), my - 1.001);
    const i = u | 0, j = v | 0, fu = u - i, fv = v - j, k = j * mx + i;
    return coarse[k] * (1 - fu) * (1 - fv) + coarse[k + 1] * fu * (1 - fv) + coarse[k + mx] * (1 - fu) * fv + coarse[k + mx + 1] * fu * fv;
  }
  const yOf = (elev) => (elev - e0) * ex;
  const inside = (x, y) => Math.abs(x) <= W / 2 && Math.abs(y) <= H / 2;

  // ---- terrain mesh
  const tgeo = new THREE.PlaneGeometry(mW, mH, mx - 1, my - 1);
  tgeo.rotateX(-Math.PI / 2);
  tgeo.translate(-(W - mW) / 2, 0, -(H - mH) / 2);
  const tex = makeGroundTexture(world, stage, { W, H });
  const terrain = new THREE.Mesh(tgeo, new THREE.MeshLambertMaterial({ map: tex }));
  terrain.name = "terrain";
  group.add(terrain);

  // ---- plinth
  const plinthGeo = new THREE.BufferGeometry();
  const edgeCount = 2 * (mx + my) - 4;
  plinthGeo.setAttribute("position", new THREE.BufferAttribute(new Float32Array((edgeCount + 1) * 2 * 3), 3));
  const pIdx = [];
  for (let i = 0; i < edgeCount; i++) { const a = i * 2; pIdx.push(a, a + 1, a + 2, a + 2, a + 1, a + 3); }
  plinthGeo.setIndex(pIdx);
  const edge = [];
  for (let i = 0; i < mx; i++) edge.push([i, 0]);
  for (let j = 1; j < my; j++) edge.push([mx - 1, j]);
  for (let i = mx - 2; i >= 0; i--) edge.push([i, my - 1]);
  for (let j = my - 2; j >= 0; j--) edge.push([0, j]);
  const plinth = new THREE.Mesh(plinthGeo, new THREE.MeshLambertMaterial({ color: 0x18211f, side: THREE.DoubleSide }));
  group.add(plinth);

  // ---- roads as draped ribbons
  const roads = new THREE.Group();
  const roadSets = [];
  for (const cls of ["service", "minor", "major"]) {
    const items = world.roads.filter((r) => r.cls === cls);
    if (!items.length) continue;
    const g = ribbonGeometry(items, elevAt, ms);
    const m = new THREE.MeshBasicMaterial({ color: ROAD_STYLE[cls].color, side: THREE.DoubleSide, polygonOffset: true,
      polygonOffsetFactor: -2 - ROAD_STYLE[cls].order, polygonOffsetUnits: -4 });
    const mesh = new THREE.Mesh(g.geometry, m);
    mesh.renderOrder = 1;
    roads.add(mesh);
    roadSets.push({ geometry: g.geometry, elev: g.elev });
  }
  group.add(roads);

  // ---- buildings: one merged, extruded mesh at true height
  const b = buildingGeometry(world.buildings || []);
  const buildings = new THREE.Mesh(b.geometry, new THREE.MeshLambertMaterial({ vertexColors: true }));
  buildings.name = "buildings";
  group.add(buildings);

  function setExag(value) {
    ex = value;
    const pos = tgeo.attributes.position;
    for (let k = 0; k < mx * my; k++) pos.setY(k, yOf(coarse[k]));
    pos.needsUpdate = true;
    tgeo.computeVertexNormals();
    tgeo.computeBoundingSphere();
    tgeo.computeBoundingBox();

    const pp = plinthGeo.attributes.position, base = -size * 0.02;
    edge.concat([edge[0]]).forEach(([i, j], n) => {
      const k = j * mx + i, x = -W / 2 + i * ms, z = -(H / 2 - j * ms);
      pp.setXYZ(n * 2, x, yOf(coarse[k]), z);
      pp.setXYZ(n * 2 + 1, x, base, z);
    });
    pp.needsUpdate = true;
    plinthGeo.computeVertexNormals();
    plinthGeo.computeBoundingSphere();

    for (const r of roadSets) {
      const p = r.geometry.attributes.position;
      for (let k = 0; k < r.elev.length; k++) p.setY(k, yOf(r.elev[k]) + ROAD_LIFT);
      p.needsUpdate = true;
      r.geometry.computeBoundingSphere();
    }

    const bp = b.geometry.attributes.position;
    for (let k = 0; k < b.base.length; k++) bp.setY(k, yOf(b.base[k]) + b.local[k]);
    bp.needsUpdate = true;
    b.geometry.computeBoundingSphere();
  }
  setExag(ex);

  // ---- landmark labels (DOM), rank-filtered by zoom and de-overlapped
  const labelEls = (world.landmarks || []).map((l) => {
    const el = document.createElement("div");
    el.className = `lbl r${l.rank} k-${l.kind}`;
    el.textContent = l.name;
    el.hidden = true;
    stage.labelsEl.appendChild(el);
    return { l, el, w: 0 };
  });
  let lastLabel = 0, labelsOn = true;
  const _v = new THREE.Vector3();
  function updateLabels(now) {
    if (now - lastLabel < 90) return;
    lastLabel = now;
    if (!labelsOn) { labelEls.forEach((o) => (o.el.hidden = true)); return; }
    const dist = stage.camera.position.distanceTo(stage.controls.target);
    const maxRank = dist < size * 0.18 ? 3 : dist < size * 0.35 ? 2 : dist < size * 0.7 ? 1 : 0;
    const placed = [];
    const sorted = labelEls.filter((o) => o.l.rank <= maxRank).sort((a, b) => a.l.rank - b.l.rank);
    const shown = new Set();
    for (const o of sorted) {
      _v.set(o.l.x, yOf(elevAt(o.l.x, o.l.y)) + 6, -o.l.y);
      const p = stage.project(_v);
      if (!p || p.x < 0 || p.y < 20 || p.x > stage.size.w || p.y > stage.size.h) continue;
      if (!o.w) o.w = o.l.name.length * (o.l.rank === 0 ? 7.2 : 6.4) + 8;
      const box = [p.x - o.w / 2, p.y - 20, p.x + o.w / 2, p.y];
      if (placed.some((q) => box[0] < q[2] && box[2] > q[0] && box[1] < q[3] && box[3] > q[1])) continue;
      placed.push(box);
      shown.add(o);
      o.el.style.transform = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px) translate(-50%, -100%)`;
    }
    labelEls.forEach((o) => (o.el.hidden = !shown.has(o)));
  }

  return {
    group, size, W, H, e0, terrain, buildings, roads,
    get exag() { return ex; },
    elevAt, inside, setExag, updateLabels,
    setLayer(name, on) {
      if (name === "buildings") buildings.visible = on;
      else if (name === "roads") roads.visible = on;
      else if (name === "labels") { labelsOn = on; lastLabel = 0; }
    },
    /** Local metres -> three.js position at the current exaggeration. */
    toVec(x, y, lift = 0, out = new THREE.Vector3()) { return out.set(x, yOf(elevAt(x, y)) + lift, -y); },
    /** Offset (metres) from another local frame's centre to this world's centre. */
    offsetFrom([lat, lon]) {
      const [kx, ky] = metresPerDegree(world.center[0]);
      return [(lon - world.center[1]) * kx, (lat - world.center[0]) * ky];
    },
    stats: world.stats,
  };
}

// ---------------------------------------------------------------------------------

function makeGroundTexture(world, stage, { W, H }) {
  const [nx, ny] = world.terrain.grid;
  const hts = world.heights, lo = world.terrain.min, hi = world.terrain.max, s = world.terrain.spacing_m;
  const TS = Math.min(4096, stage.maxTex, innerWidth < 760 ? 2048 : 4096);
  const cv = document.createElement("canvas");
  cv.width = cv.height = TS;
  const ctx = cv.getContext("2d");

  // Hypsometric tint x hillshade from the full-resolution heightmap.
  const sm = document.createElement("canvas");
  sm.width = nx; sm.height = ny;
  const sctx = sm.getContext("2d");
  const img = sctx.createImageData(nx, ny);
  const range = hi - lo || 1;
  const z = 2.2; // hillshade z-factor: makes 1 m lidar texture legible on flat ground
  const az = (315 * Math.PI) / 180, alt = (40 * Math.PI) / 180;
  const lx = Math.sin(az) * Math.cos(alt), ly = Math.cos(az) * Math.cos(alt), lz = Math.sin(alt);
  for (let j = 0; j < ny; j++) {
    const jn = Math.max(0, j - 1), js = Math.min(ny - 1, j + 1);
    for (let i = 0; i < nx; i++) {
      const iw = Math.max(0, i - 1), ie = Math.min(nx - 1, i + 1);
      const dzdx = ((hts[j * nx + ie] - hts[j * nx + iw]) / ((ie - iw) * s)) * z;
      const dzdy = ((hts[jn * nx + i] - hts[js * nx + i]) / ((js - jn) * s)) * z;
      const len = Math.hypot(dzdx, dzdy, 1);
      const shade = Math.max(0, (-dzdx * lx - dzdy * ly + lz) / len);
      const t = (hts[j * nx + i] - lo) / range;
      const k = (j * nx + i) * 4, f = 0.55 + 0.6 * shade;
      img.data[k] = (22 + 26 * t) * f;
      img.data[k + 1] = (36 + 22 * t) * f;
      img.data[k + 2] = (32 + 12 * t) * f;
      img.data[k + 3] = 255;
    }
  }
  sctx.putImageData(img, 0, 0);
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(sm, 0, 0, TS, TS);

  const sx = TS / W, sy = TS / H;
  const P = (x, y) => [(x + W / 2) * sx, (H / 2 - y) * sy];
  const path = (arr, close) => {
    ctx.beginPath();
    for (const f of arr) {
      for (let i = 0; i < f.length; i += 2) { const [px, py] = P(f[i], f[i + 1]); i ? ctx.lineTo(px, py) : ctx.moveTo(px, py); }
      if (close) ctx.closePath();
    }
  };
  if (world.green?.length) { path(world.green, true); ctx.fillStyle = "rgba(78, 128, 74, .30)"; ctx.fill("evenodd"); }
  if (world.water?.length) { path(world.water, true); ctx.fillStyle = "#16394a"; ctx.fill("evenodd"); }
  ctx.lineCap = ctx.lineJoin = "round";
  for (const w of world.waterways || []) {
    path([w.pts]); ctx.strokeStyle = "#24596c"; ctx.lineWidth = Math.max(1, w.w * sx); ctx.stroke();
  }
  const lines = (cls, style, minPx, dash) => {
    const items = world.roads.filter((r) => r.cls === cls);
    if (!items.length) return;
    ctx.setLineDash(dash || []);
    for (const r of items) { path([r.pts]); ctx.strokeStyle = style; ctx.lineWidth = Math.max(minPx, r.w * sx); ctx.stroke(); }
    ctx.setLineDash([]);
  };
  lines("path", "rgba(184, 198, 176, .45)", 1, [4, 4]);
  lines("track", "rgba(204, 104, 76, .85)", 1.5);

  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = stage.maxAniso;
  return tex;
}

function ribbonGeometry(items, elevAt, maxSeg) {
  const pos = [], elev = [], idx = [];
  let v = 0;
  for (const r of items) {
    const p = r.pts, pts = [];
    for (let i = 0; i < p.length; i += 2) {
      if (i) {
        const x0 = p[i - 2], y0 = p[i - 1], x1 = p[i], y1 = p[i + 1];
        const n = Math.max(1, Math.ceil(Math.hypot(x1 - x0, y1 - y0) / maxSeg));
        for (let k = 1; k < n; k++) pts.push([x0 + ((x1 - x0) * k) / n, y0 + ((y1 - y0) * k) / n]);
      }
      pts.push([p[i], p[i + 1]]);
    }
    if (pts.length < 2) continue;
    const hw = Math.max(1.2, r.w / 2);
    for (let i = 0; i < pts.length; i++) {
      const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)];
      let dx = b[0] - a[0], dy = b[1] - a[1];
      const L = Math.hypot(dx, dy) || 1; dx /= L; dy /= L;
      const [x, y] = pts[i];
      for (const side of [-1, 1]) {
        const px = x - dy * hw * side, py = y + dx * hw * side;
        pos.push(px, 0, -py);
        elev.push(elevAt(px, py));
      }
      if (i) idx.push(v - 2, v - 1, v, v, v - 1, v + 1);
      v += 2;
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geometry.setIndex(idx);
  return { geometry, elev: Float32Array.from(elev) };
}

function buildingGeometry(list) {
  const pos = [], nrm = [], col = [], base = [], local = [];
  const c = new THREE.Color();
  const push = (x, yLocal, y, n, color, b) => {
    pos.push(x, 0, -y); nrm.push(n[0], n[1], n[2]); col.push(color.r, color.g, color.b); base.push(b); local.push(yLocal);
  };
  for (const bd of list) {
    const ring = toVec2(bd.pts);
    if (ring.length < 3) continue;
    if (THREE.ShapeUtils.isClockWise(ring)) ring.reverse();
    const holes = (bd.holes || []).map(toVec2).filter((h) => h.length >= 3);
    holes.forEach((h) => { if (!THREE.ShapeUtils.isClockWise(h)) h.reverse(); });
    const h = bd.h, b = bd.base;
    // Subtle per-building variation; taller buildings a touch lighter.
    const tint = 0.21 + Math.min(0.09, h / 400) + hash(bd.pts[0], bd.pts[1]) * 0.05;
    const roof = c.clone().setRGB(tint * 1.05, tint * 1.18, tint * 1.14, THREE.SRGBColorSpace);
    const wall = c.clone().setRGB(tint * 0.82, tint * 0.95, tint * 0.93, THREE.SRGBColorSpace);
    const all = ring.concat(...holes);
    for (let [a, b2, c2] of THREE.ShapeUtils.triangulateShape(ring, holes)) {
      // Counter-clockwise in map space faces +Y (up) after the (x, -y) flip.
      const area = (all[b2].x - all[a].x) * (all[c2].y - all[a].y) - (all[b2].y - all[a].y) * (all[c2].x - all[a].x);
      if (area < 0) [b2, c2] = [c2, b2];
      for (const k of [a, b2, c2]) push(all[k].x, h, all[k].y, [0, 1, 0], roof, b);
    }
    for (const r of [ring, ...holes]) {
      for (let i = 0; i < r.length; i++) {
        const p = r[i], q = r[(i + 1) % r.length];
        const dx = q.x - p.x, dy = q.y - p.y, L = Math.hypot(dx, dy) || 1;
        const n = [dy / L, 0, dx / L]; // outward for CCW ring in (x, -y) space
        push(p.x, -1, p.y, n, wall, b); push(q.x, -1, q.y, n, wall, b); push(q.x, h, q.y, n, wall, b);
        push(p.x, -1, p.y, n, wall, b); push(q.x, h, q.y, n, wall, b); push(p.x, h, p.y, n, wall, b);
      }
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geometry.setAttribute("normal", new THREE.Float32BufferAttribute(nrm, 3));
  geometry.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
  return { geometry, base: Float32Array.from(base), local: Float32Array.from(local) };
}

const toVec2 = (flat) => {
  const out = [];
  for (let i = 0; i < flat.length; i += 2) out.push(new THREE.Vector2(flat[i], flat[i + 1]));
  return out;
};
const hash = (a, b) => { const x = Math.sin(a * 12.9898 + b * 78.233) * 43758.5453; return x - Math.floor(x); };
