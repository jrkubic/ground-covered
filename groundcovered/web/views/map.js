// Map view: every route in a region on the 3D world, heat-coloured, with a replay
// that draws each route from its start while a runner marks the tip.
import * as THREE from "three";
import { api } from "../lib/api.js";
import { createWorld } from "../lib/world.js";
import { createRouteLayer } from "../lib/routes.js";
import { units, fmtDist, fmtDur, fmtDate, fmtMonth, fmtLong, fmtRate, fmtElev, esc } from "../lib/units.js";
import { cats } from "../lib/sports.js";

/** Heat ramp for a category colour, matching the shader: dim, colour, pale tint, white-hot. */
function rampCss(hex) {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const mix = (f, t) => `rgb(${c.map((v) => Math.round(v * f + 255 * t)).join(",")})`;
  return `linear-gradient(90deg, ${mix(0.45, 0)}, ${hex} 30%, ${mix(0.5, 0.5)} 68%, #fffaf0)`;
}

const SPEEDS = [0.75, 3, 12]; // routes per second

export async function mount(el, { stage, params }) {
  el.innerHTML = `
  <aside class="panel side" aria-label="Map controls">
    <div class="side-head">
      <label class="label" for="region">Region</label>
      <select class="field" id="region"></select>
    </div>
    <div class="side-scroll">
      <div class="stats">
        <div class="stat"><b id="sCount">–</b><small>Activities</small></div>
        <div class="stat"><b id="sDist">–</b><small id="sDistLbl">Distance</small></div>
        <div class="stat"><b id="sHot">–</b><small>Hottest stretch</small></div>
        <div class="stat"><b id="sBld">–</b><small id="sBldLbl">Buildings</small></div>
      </div>
      <div class="sect">
        <span class="label">Show</span>
        <div class="chips">
          <span id="catChips" class="chips" style="display:contents"></span>
          <button class="chip" id="cBld" aria-pressed="true" style="--c:#b8c8c2"><i></i>Buildings</button>
          <button class="chip" id="cRoad" aria-pressed="true" style="--c:#b8c8c2"><i></i>Roads</button>
          <button class="chip" id="cLbl" aria-pressed="true" style="--c:#b8c8c2"><i></i>Landmarks</button>
        </div>
      </div>
      <div class="sect">
        <span class="label">Heat · times a stretch was covered</span>
        <div id="ramps" style="display:grid;gap:6px"></div>
        <div class="row between ramp-lbl"><span>1×</span><span id="heatMid"></span><span id="heatTop"></span></div>
      </div>
      <div class="sect">
        <div class="row between"><label class="label" for="exag">Vertical scale</label><span class="val" id="exagVal">1× true</span></div>
        <input type="range" id="exag" min="1" max="10" step="0.5" value="1">
        <p class="note" id="reliefNote"></p>
        <p class="note" id="worldNote"></p>
      </div>
      <div class="sect" style="border-bottom:0;padding-bottom:4px"><div class="row between"><span class="label">In view</span><span class="val" id="listCount"></span></div></div>
      <ul class="list" id="list" aria-label="Activities"></ul>
    </div>
  </aside>
  <div class="panel card" id="card" hidden></div>
  <div class="views">
    <button class="btn" id="vNorth" title="Face north">N ↑</button>
    <button class="btn" id="vTop">Top-down</button>
    <button class="btn" id="vReset">Reset view</button>
  </div>
  <div class="panel timeline">
    <button class="play" id="play" aria-label="Replay routes"><svg viewBox="0 0 16 16" id="playIcon"><path d="M3 1.5v13l11-6.5z"/></svg></button>
    <div class="tl-top"><span id="tlStart"></span><b id="tlLabel"></b><span class="row" style="gap:10px"><span id="tlEnd"></span>
      <span class="seg" role="group" aria-label="Replay speed">${SPEEDS.map((s, i) => `<button data-speed="${i}" aria-pressed="${i === 1}">${["1×", "4×", "16×"][i]}</button>`).join("")}</span></span></div>
    <div class="track"><canvas id="ticks"></canvas><input type="range" id="cut" min="0" max="1000" value="1000" aria-label="Replay position"></div>
  </div>
  <div class="overlay-msg" id="loading" hidden><div class="panel"><b id="loadTitle">Building the 3D world…</b><div class="bar"><i id="loadBar"></i></div><span class="note" id="loadMsg"></span></div></div>`;

  const $ = (s) => el.querySelector(s);
  const regions = await api.regions();
  if (!regions.length) {
    el.innerHTML = `<div class="overlay-msg"><div class="panel"><b>No mapped activities yet</b><span class="note">Sync activities with GPS to see them here.</span></div></div>`;
    stage.setContent(null);
    return;
  }
  const regionSel = $("#region");
  regionSel.innerHTML = regions.map((r) => `<option value="${r.id}">${esc(r.name)} (${r.activity_count})</option>`).join("");
  const initial = regions.find((r) => String(r.id) === params.region) || regions[0];
  regionSel.value = initial.id;

  // Walks are off by default: they tend to retrace runs and wash out the heat map.
  const S = { show: Object.fromEntries(cats.all.map((c) => [c.key, c.key !== "walk"])), cut: 0, playing: false, speed: 1, sel: -1, exag: 1 };
  const shownArr = () => cats.all.map((c) => !!S.show[c.key]);
  const catIn = (r) => r.category || "other";
  let R = null; // current region runtime
  let alive = true;

  async function loadRegion(id) {
    stage.setContent(null);
    $("#card").hidden = true;
    S.sel = -1;
    const loading = $("#loading");
    const showProgress = (s) => {
      loading.hidden = false;
      $("#loadMsg").textContent = s.message || "";
      $("#loadBar").style.width = `${Math.round((s.frac || 0) * 100)}%`;
    };
    const [routesBody, world] = await Promise.all([api.routes(id), api.world(id, showProgress)]);
    if (!alive) return;
    loading.hidden = true;
    const W = createWorld(world, stage, { exag: S.exag });
    const [dx, dy] = W.offsetFrom(routesBody.center);
    const list = routesBody.routes.slice().sort((a, b) => a.start_local.localeCompare(b.start_local));
    const lines = createRouteLayer(W, stage, list.map((r) => ({
      xy: Float32Array.from(r.xy, (v, i) => v + (i % 2 ? dy : dx)), type: cats.index(catIn(r)),
    })), { heat: true, palette: cats.all.map((c) => c.glow), icons: cats.all.map((c) => c.icon || "runner") });
    const group = new THREE.Group();
    group.add(W.group, lines.group);
    stage.setContent(group);
    stage.frameWorld(W.size, { instant: true });
    const frame = (now) => W.updateLabels(now);
    frame.resize = () => lines.resize();
    stage.onFrame(frame);
    stage.onFrame(tick);
    R = { id, W, lines, list, world };
    R.present = cats.all.filter((c) => list.some((r) => catIn(r) === c.key));
    // If nothing in this region is shown by default (e.g. only walks), show everything.
    if (!list.some((r) => S.show[catIn(r)])) R.present.forEach((c) => (S.show[c.key] = true));
    renderChips();
    lines.setTypes(shownArr());
    setCut(list.length);
    drawTicks();
    const relief = world.terrain.max - world.terrain.min;
    $("#reliefNote").textContent = `Ground here spans ${fmtElev(relief)} (${fmtElev(world.terrain.min)}–${fmtElev(world.terrain.max)} above sea level).`;
    const st = world.stats || {};
    $("#sBld").textContent = (st.buildings || 0).toLocaleString();
    $("#sBldLbl").textContent = st.buildings ? `Buildings · ${Math.round((100 * (st.measured || 0)) / st.buildings)}% measured height` : "Buildings";
    $("#worldNote").textContent = [`Terrain: ${st.terrain_source === "3dep" ? "USGS 3DEP lidar" : "global elevation tiles"}, ${world.terrain.spacing_m} m grid.`, ...(st.warnings || [])].join(" ");
    $("#tlStart").textContent = list.length ? fmtMonth(list[0].start_local) : "";
    $("#tlEnd").textContent = list.length ? fmtMonth(list[list.length - 1].start_local) : "";
  }

  // ---- stats, list, legend
  const visible = () => (R ? R.list.filter((r, k) => S.show[catIn(r)] && k + 1 <= S.cut + 1e-6) : []);

  function renderChips() {
    $("#catChips").innerHTML = R.present.map((c) => {
      const n = R.list.filter((r) => catIn(r) === c.key).length;
      return `<button class="chip" data-cat="${c.key}" aria-pressed="${!!S.show[c.key]}" style="--c:${c.glow}"><i></i>${esc(c.label)} <span class="val" style="color:var(--mute)">${n}</span></button>`;
    }).join("");
    $("#ramps").innerHTML = R.present.filter((c) => S.show[c.key]).map((c) =>
      `<div class="row" style="gap:8px"><span class="ramp-lbl" style="width:64px">${esc(c.label)}</span><div class="ramp" style="flex:1;background:${rampCss(c.glow)}"></div></div>`).join("");
  }
  function renderSide() {
    if (!R) return;
    const v = visible();
    $("#sCount").textContent = v.length;
    $("#sDist").textContent = units.d(v.reduce((s, r) => s + r.distance_m, 0)).toFixed(0);
    $("#sDistLbl").textContent = `Distance (${units.dist})`;
    $("#sHot").textContent = `${R.lines.maxHeat || 0}×`;
    const full = R.lines.fullMax;
    $("#heatTop").textContent = `${full}×`;
    $("#heatMid").textContent = full > 3 ? `${Math.round(Math.sqrt(1 + full) - 1)}×` : "";
    $("#listCount").textContent = v.length;
    const rows = v.slice().reverse().slice(0, 400);
    $("#list").innerHTML = rows.map((r) => { const c = cats.get(catIn(r)); return `<li tabindex="0" data-k="${R.list.indexOf(r)}" class="${R.list.indexOf(r) === S.sel ? "on" : ""}" style="--c:${c.glow}">
      <i></i><span class="nm">${esc(r.name)}</span><span class="mi">${fmtDist(r.distance_m)}</span>
      <span class="dt">${fmtDate(r.start_local)} · ${fmtRate(c.measure, r.avg_speed)}</span></li>`; }).join("");
  }

  // ---- selection card
  function select(k, fly) {
    S.sel = k;
    R.lines.setHighlight(k);
    const card = $("#card");
    el.querySelectorAll("#list li.on").forEach((li) => li.classList.remove("on"));
    if (k < 0) { card.hidden = true; return; }
    el.querySelector(`#list li[data-k="${k}"]`)?.classList.add("on");
    const r = R.list[k], c = cats.get(catIn(r));
    card.innerHTML = `<div class="row between" style="align-items:flex-start"><div><span class="pill" style="--c:${c.glow}">${esc(r.sport)}</span><h2>${esc(r.name)}</h2></div><button class="x" aria-label="Close">×</button></div>
      <div class="note">${fmtLong(r.start_local)}</div>
      <div class="kv"><div><small>Distance</small><b>${fmtDist(r.distance_m)}</b></div><div><small>${c.measure === "speed" ? "Avg speed" : "Pace"}</small><b>${fmtRate(c.measure, r.avg_speed)}</b></div>
      <div><small>Moving time</small><b>${fmtDur(r.moving_s)}</b></div><div><small>Elev gain</small><b>${fmtElev(r.elev_gain_m)}</b></div></div>
      <div class="row" style="gap:14px;flex-wrap:wrap">${r.has_streams ? `<a class="link" href="#/activity/${r.id}">Open in 3D activity view →</a>` : `<span class="note">Summary route only (no GPS stream yet)</span>`}
      ${r.source === "strava" ? `<a class="link" href="https://www.strava.com/activities/${esc(r.source_id)}" target="_blank" rel="noopener">Strava ↗</a>` : ""}</div>`;
    card.hidden = false;
    card.querySelector(".x").onclick = () => select(-1);
    if (fly) {
      const p = R.lines.paths[k];
      const box = new THREE.Box3();
      p.pts.forEach(([x, y]) => box.expandByPoint(R.W.toVec(x, y)));
      stage.frameBox(box);
    }
  }

  // ---- replay
  function setCut(cut, replaying = false) {
    S.cut = Math.max(0, Math.min(R.list.length, cut));
    R.lines.setCut(S.cut, { replaying: replaying || (S.cut < R.list.length && S.cut > 0) });
    $("#cut").value = Math.round((S.cut / Math.max(1, R.list.length)) * 1000);
    const k = Math.min(R.list.length - 1, Math.floor(S.cut));
    const r = R.list[Math.max(0, S.cut >= R.list.length ? R.list.length - 1 : k)];
    $("#tlLabel").textContent = S.cut >= R.list.length ? `${visible().length} shown, through ${fmtDate(r.start_local)}` : `${fmtDate(r.start_local)} · ${r.name}`;
    renderSideThrottled();
  }
  let lastSide = 0;
  function renderSideThrottled(force) {
    const now = performance.now();
    if (force || !S.playing || now - lastSide > 350) { lastSide = now; renderSide(); }
  }
  let lastT = 0;
  function tick(now) {
    if (!S.playing || !R) return;
    const dt = Math.min(0.1, (now - lastT) / 1000);
    lastT = now;
    const next = S.cut + dt * SPEEDS[S.speed];
    if (next >= R.list.length) { setCut(R.list.length); stop(); } else setCut(next, true);
  }
  const playIcon = $("#playIcon");
  function play() {
    if (S.cut >= R.list.length - 1e-6) setCut(0);
    S.playing = true; lastT = performance.now();
    playIcon.innerHTML = '<path d="M3 2h3.5v12H3zM9.5 2H13v12H9.5z"/>';
    $("#play").setAttribute("aria-label", "Pause replay");
  }
  function stop() {
    S.playing = false;
    playIcon.innerHTML = '<path d="M3 1.5v13l11-6.5z"/>';
    $("#play").setAttribute("aria-label", "Replay routes");
    renderSideThrottled(true);
  }

  function drawTicks() {
    const cv = $("#ticks"), r = cv.getBoundingClientRect(), dpr = Math.min(devicePixelRatio, 2);
    cv.width = Math.max(1, r.width * dpr); cv.height = Math.max(1, r.height * dpr);
    const ctx = cv.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.fillStyle = "rgba(176,206,196,.10)";
    ctx.fillRect(0, r.height / 2 - 1, r.width, 2);
    const n = R.list.length;
    R.list.forEach((a, k) => {
      const on = S.show[catIn(a)];
      ctx.fillStyle = on ? cats.get(catIn(a)).glow : "rgba(176,206,196,.18)";
      const x = 1.5 + ((k + 0.5) / n) * (r.width - 3);
      const h = on ? Math.min(r.height - 4, 5 + units.d(a.distance_m) * 2.4) : 5;
      ctx.fillRect(x - 0.75, (r.height - h) / 2, 1.5, h);
    });
  }

  // ---- wiring
  $("#catChips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-cat]");
    if (!b || !R) return;
    S.show[b.dataset.cat] = !S.show[b.dataset.cat];
    renderChips();
    R.lines.setTypes(shownArr());
    setCut(S.cut);
    drawTicks();
  });
  for (const [id, layer] of [["#cBld", "buildings"], ["#cRoad", "roads"], ["#cLbl", "labels"]]) {
    $(id).onclick = (e) => {
      const on = e.currentTarget.getAttribute("aria-pressed") !== "true";
      e.currentTarget.setAttribute("aria-pressed", on);
      R?.W.setLayer(layer, on);
    };
  }
  $("#exag").oninput = (e) => {
    S.exag = +e.target.value;
    $("#exagVal").textContent = S.exag === 1 ? "1× true" : `${S.exag}×`;
    R?.W.setExag(S.exag); R?.lines.setExag(S.exag); if (R) setCut(S.cut, S.playing);
  };
  $("#cut").oninput = (e) => { stop(); setCut((+e.target.value / 1000) * R.list.length, true); };
  $("#play").onclick = () => (S.playing ? stop() : play());
  el.querySelectorAll("[data-speed]").forEach((b) => b.onclick = () => {
    S.speed = +b.dataset.speed;
    el.querySelectorAll("[data-speed]").forEach((x) => x.setAttribute("aria-pressed", x === b));
  });
  $("#vTop").onclick = () => stage.topDown();
  $("#vReset").onclick = () => stage.frameWorld(R.W.size);
  $("#vNorth").onclick = () => stage.faceNorth();
  regionSel.onchange = () => { stop(); history.replaceState(null, "", `#/map?region=${regionSel.value}`); loadRegion(+regionSel.value).then(() => renderSide()); };
  const list = $("#list");
  list.addEventListener("click", (e) => { const li = e.target.closest("li[data-k]"); if (li) select(+li.dataset.k, true); });
  list.addEventListener("keydown", (e) => { const li = e.target.closest("li[data-k]"); if (li && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(+li.dataset.k, true); } });
  list.addEventListener("pointerover", (e) => { const li = e.target.closest("li[data-k]"); R?.lines.setHighlight(li ? +li.dataset.k : S.sel); });
  list.addEventListener("pointerleave", () => R?.lines.setHighlight(S.sel));

  let down = null;
  const onDown = (e) => { down = [e.clientX, e.clientY]; stage.tween = null; };
  const onUp = (e) => {
    if (!R || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
    down = null;
    const hit = stage.pick(e, R.W.terrain);
    if (!hit) return select(-1);
    const x = hit.point.x, y = -hit.point.z;
    const k = R.lines.nearest(x, y, hit.mPerPx * (e.pointerType === "touch" ? 22 : 12));
    select(k);
  };
  stage.canvas.addEventListener("pointerdown", onDown);
  stage.canvas.addEventListener("pointerup", onUp);
  const onResize = () => R && drawTicks();
  addEventListener("resize", onResize);

  await loadRegion(initial.id);
  renderSide();
  return () => {
    alive = false;
    stop();
    stage.canvas.removeEventListener("pointerdown", onDown);
    stage.canvas.removeEventListener("pointerup", onUp);
    removeEventListener("resize", onResize);
  };
}
