// Activity view: one run on the 3D world, coloured by pace / grade / elevation / heart
// rate, with a linked profile chart. Hover or play moves the runner along the route.
// Recordings without GPS (treadmill, trainer, a gym session with a strap) get the charts alone.
import * as THREE from "three";
import { api } from "../lib/api.js";
import { createWorld } from "../lib/world.js";
import { createRouteLayer } from "../lib/routes.js";
import { svg, linear, niceTicks, timeTicks, createTooltip, widthOf, rampColor, hex, css } from "../lib/chart.js";
import { units, fmtDist, fmtDur, fmtDate, fmtLong, fmtPace, fmtRate, fmtElev, esc } from "../lib/units.js";
import { cats } from "../lib/sports.js";

const RAMPS = {
  pace: [[0, hex("#7a2c16")], [0.35, hex("#c4441f")], [0.7, hex("#ff7448")], [1, hex("#ffe3a8")]],
  speed: [[0, hex("#3b2a78")], [0.35, hex("#6a52c8")], [0.7, hex("#a58cff")], [1, hex("#efe8ff")]],
  elevation: [[0, hex("#1f5866")], [0.5, hex("#3aa0b3")], [1, hex("#d2f6f8")]],
  heartrate: [[0, hex("#6e2233")], [0.5, hex("#d23d5a")], [1, hex("#ffc9cf")]],
  grade: [[0, hex("#229fbb")], [0.5, hex("#6f7d78")], [1, hex("#e8653b")]],
};
const GRADE_CLAMP = 8; // percent
const PLAY_SECONDS = 24;

export async function mount(el, { stage, args }) {
  el.innerHTML = `
  <aside class="panel side" aria-label="Activity">
    <div class="side-head">
      <label class="label" for="pick">Activity</label>
      <select class="field" id="pick"></select>
      <div class="row between"><button class="btn" id="prev">← Older</button><button class="btn" id="next">Newer →</button></div>
    </div>
    <div class="side-scroll" id="info"></div>
  </aside>
  <div class="views">
    <button class="btn" id="vNorth">N ↑</button>
    <button class="btn" id="vTop">Top-down</button>
    <button class="btn" id="vFit">Fit route</button>
  </div>
  <section class="panel dock" aria-label="Profile">
    <div class="dock-head">
      <span class="label indoor-only">Recorded indoors · no route to map</span>
      <div class="row route-only" style="gap:10px">
        <button class="play" id="play" style="width:34px;height:34px" aria-label="Play the run"><svg viewBox="0 0 16 16" id="playIcon"><path d="M3 1.5v13l11-6.5z"/></svg></button>
        <span class="label">Colour by</span>
        <span class="seg" id="modes" role="group" aria-label="Colour route by">
          <button data-mode="pace" aria-pressed="true">Pace</button><button data-mode="grade">Grade</button>
          <button data-mode="elevation">Elevation</button><button data-mode="heartrate">Heart rate</button></span>
      </div>
      <div class="row route-only" style="gap:8px"><span class="ramp-lbl" id="rampLo"></span><span id="rampBar" style="width:140px;height:8px;border-radius:4px"></span><span class="ramp-lbl" id="rampHi"></span></div>
    </div>
    <div class="chart" id="profile" style="height:170px"></div>
  </section>
  <div class="overlay-msg" id="loading" hidden><div class="panel"><b>Building the 3D world…</b><div class="bar"><i id="loadBar"></i></div><span class="note" id="loadMsg"></span></div></div>`;
  const $ = (s) => el.querySelector(s);

  const all = (await api.activities()).filter((a) => a.has_streams && (a.region_id || !a.has_route));
  if (!all.length) {
    el.innerHTML = `<div class="page"><div class="empty">No recorded activities yet. <a class="link" href="#/import">Add some</a>.</div></div>`;
    stage.setContent(null);
    stage.show(false);
    return;
  }
  $("#pick").innerHTML = all.map((a) => `<option value="${a.id}">${fmtDate(a.start_local)} · ${esc(a.name)} · ${fmtDist(a.distance_m, 1)}</option>`).join("");

  let alive = true, A = null, worldCache = new Map();
  const S = { mode: "pace", playing: false, t: 1, hover: null };

  async function load(id) {
    stopPlay();
    history.replaceState(null, "", `#/activity/${id}`);
    $("#pick").value = id;
    const [detail, st] = await Promise.all([api.activity(id), api.streams(id)]);
    if (!alive) return;
    if (!st.latlng) return loadIndoor(id, detail, st);
    el.classList.remove("indoor");
    stage.show(true);
    let world = worldCache.get(detail.region_id);
    if (!world) {
      const loading = $("#loading");
      world = await api.world(detail.region_id, (s) => { loading.hidden = false; $("#loadMsg").textContent = s.message || ""; $("#loadBar").style.width = `${Math.round((s.frac || 0) * 100)}%`; });
      loading.hidden = true;
      worldCache = new Map([[detail.region_id, world]]);
    }
    if (!alive) return;
    const region = (await api.regions()).find((r) => r.id === detail.region_id);
    stage.setContent(null); // drops the previous world's landmark labels
    markers.forEach((m) => stage.labelsEl.appendChild(m));
    const W = createWorld(world, stage, {});
    const [dx, dy] = W.offsetFrom(region.center);
    const n = st.n;
    const xy = Float32Array.from(st.xy, (v, i) => v + (i % 2 ? dy : dx));
    const dist = st.distance || cumulative(xy);
    const series = derive(st, dist);
    const cat = cats.get(detail.category);
    A = { id, detail, st, W, xy, dist, series, n, cat, lines: null, seg: null };
    // Runs and walks are coloured by pace; rides by speed.
    const first = $("#modes").querySelector("[data-mode]");
    const fast = cat.measure === "speed" ? "speed" : "pace";
    first.dataset.mode = fast;
    first.textContent = fast === "speed" ? "Speed" : "Pace";
    if (S.mode === "pace" || S.mode === "speed") S.mode = fast;
    $("#modes").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.mode === S.mode));
    $("#modes").querySelector('[data-mode="heartrate"]').disabled = !series.heartrate;
    if (S.mode === "heartrate" && !series.heartrate) S.mode = "pace";
    const group = new THREE.Group();
    group.add(W.group);
    stage.setContent(group);
    A.group = group;
    stage.frameWorld(W.size, { instant: true });
    buildLines();
    fitRoute(true);
    const frame = (now) => { W.updateLabels(now); tick(now); placeMarkers(); };
    frame.resize = () => { A.lines?.resize(); A.seg?.resize(); drawProfile(); };
    stage.onFrame(frame);
    renderInfo();
    drawProfile();
    $("#prev").disabled = !detail.prev_id;
    $("#next").disabled = !detail.next_id;
  }

  function loadIndoor(id, detail, st) {
    el.classList.add("indoor");
    stage.setContent(null);
    stage.show(false);
    const time = Float64Array.from(st.time || [], (t) => t - (st.time?.[0] || 0));
    const dist = st.distance ? Float64Array.from(st.distance) : new Float64Array(st.n);
    A = { id, detail, st, n: st.n, cat: cats.get(detail.category), indoor: true, time, dist,
      series: deriveIndoor(st), lines: null };
    renderInfo();
    drawProfile();
    $("#prev").disabled = !detail.prev_id;
    $("#next").disabled = !detail.next_id;
  }

  // ---- route colouring
  function buildLines() {
    if (A.lines) { A.group.remove(A.lines.group); disposeGroup(A.lines.group); }
    const { colors, lo, hi } = colorize(A.series, S.mode);
    A.lines = createRouteLayer(A.W, stage, [{ xy: A.xy, type: 0, colors }],
      { heat: false, width: 5.5, glow: false, palette: [A.cat.glow], icons: [A.cat.icon || "runner"] });
    A.group.add(A.lines.group);
    A.lines.setCut(S.playing ? S.t : 1);
    const stops = RAMPS[S.mode];
    $("#rampBar").style.background = `linear-gradient(90deg, ${stops.map(([t, c]) => `${css(c)} ${t * 100}%`).join(", ")})`;
    const fmt = S.mode === "pace" ? (v) => fmtPace(v) : S.mode === "speed" ? (v) => `${v.toFixed(1)} ${units.speed}` :
      S.mode === "grade" ? (v) => `${v > 0 ? "+" : ""}${v.toFixed(0)}%` :
      S.mode === "elevation" ? (v) => fmtElev(v) : (v) => `${Math.round(v)} bpm`;
    // Pace ramps from slow (dim) to fast (hot): show the slow end on the left.
    $("#rampLo").textContent = fmt(lo);
    $("#rampHi").textContent = fmt(hi);
    setMarkersVisible(true);
  }

  // ---- start / finish markers and hover runner
  const markers = ["Start", "Finish"].map((t) => {
    const m = document.createElement("div");
    m.className = "lbl r0";
    m.innerHTML = `<span style="display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:${t === "Start" ? "#e4ece7" : "#ff7448"};box-shadow:0 0 0 2px #0b1112"></span>${t}`;
    stage.labelsEl.appendChild(m);
    return m;
  });
  const _v = new THREE.Vector3();
  function setMarkersVisible(on) { markers.forEach((m) => (m.hidden = !on)); }
  function placeMarkers() {
    if (!A) return;
    [[A.xy[0], A.xy[1]], [A.xy[A.xy.length - 2], A.xy[A.xy.length - 1]]].forEach(([x, y], i) => {
      const p = stage.project(A.W.toVec(x, y, 2, _v));
      markers[i].hidden = !p;
      if (p) markers[i].style.transform = `translate(${p.x.toFixed(1)}px, ${p.y.toFixed(1)}px) translate(-50%, -100%)`;
    });
  }

  function runnerAtIndex(i) {
    if (!A || A.indoor) return;
    const frac = A.dist[i] / A.dist[A.n - 1];
    A.lines.placeRunner(0, frac);
  }

  // ---- play
  let lastT = 0;
  function tick(now) {
    if (!S.playing || !A || A.indoor) return;
    const dt = Math.min(0.1, (now - lastT) / 1000);
    lastT = now;
    S.t = Math.min(1, S.t + dt / PLAY_SECONDS);
    A.lines.setCut(S.t, { replaying: true });
    const i = indexAtFrac(S.t);
    drawCursor(i);
    if (S.t >= 1) stopPlay();
  }
  function startPlay() {
    if (S.t >= 1) S.t = 0;
    S.playing = true; lastT = performance.now();
    $("#playIcon").innerHTML = '<path d="M3 2h3.5v12H3zM9.5 2H13v12H9.5z"/>';
  }
  function stopPlay() {
    S.playing = false;
    $("#playIcon").innerHTML = '<path d="M3 1.5v13l11-6.5z"/>';
    if (A?.lines && S.t >= 1) { A.lines.setCut(1); A.lines.hideRunner(); }
  }
  const indexAtFrac = (f) => {
    const d = f * A.dist[A.n - 1];
    let lo = 0, hi = A.n - 1;
    while (lo < hi) { const m = (lo + hi) >> 1; if (A.dist[m] < d) lo = m + 1; else hi = m; }
    return lo;
  };

  // ---- info panel
  function renderInfo() {
    const d = A.detail, s = A.series;
    const efforts = d.best_efforts || [];
    $("#info").innerHTML = `
      <div class="sect">
        <div><span class="pill" style="--c:${A.cat.glow}">${esc(d.sport)}</span></div>
        <h2 style="margin:0;font:700 28px/1.02 var(--display);text-wrap:balance;overflow-wrap:anywhere">${esc(d.name)}</h2>
        <div class="note">${fmtLong(d.start_local)}${d.location ? ` · ${esc(d.location)}` : ""}</div>
        <div class="kv">
          <div><small>Distance</small><b>${fmtDist(d.distance_m)}</b></div>
          <div><small>${A.cat.measure === "speed" ? "Avg speed" : "Avg pace"}</small><b>${fmtRate(A.cat.measure, d.avg_speed)}</b></div>
          <div><small>Moving time</small><b>${fmtDur(d.moving_s)}</b></div>
          <div><small>Elev gain</small><b>${fmtElev(d.elev_gain_m)}</b></div>
          ${d.avg_hr ? `<div><small>Avg heart rate</small><b>${Math.round(d.avg_hr)} bpm</b></div>` : ""}
          ${s.heartrate ? "" : `<div><small>Heart rate</small><b style="font-size:13px;color:var(--mute)">not recorded</b></div>`}
        </div>
        ${d.description ? `<p style="margin:0;font-size:13px;color:var(--ink-2);overflow-wrap:anywhere">${esc(d.description)}</p>` : ""}
        ${d.url ? `<a class="link" href="${esc(d.url)}" target="_blank" rel="noopener">Open on Strava ↗</a>` : ""}
        ${d.origin ? `<p class="note" style="overflow-wrap:anywhere" title="${esc(d.origin)}">Imported from ${esc(shortPath(d.origin))}</p>` : ""}
      </div>
      <div class="sect" style="border-bottom:0">
        <span class="label">Best efforts in this ${esc(A.cat.noun)}</span>
        ${efforts.length ? `<table class="data" id="efforts"><thead><tr><th>Distance</th><th>Time</th><th>${A.cat.measure === "speed" ? "Speed" : "Pace"}</th></tr></thead><tbody>
          ${efforts.map((e, i) => `<tr data-i="${i}" tabindex="0"><td>${esc(e.label)}</td><td>${fmtDur(e.elapsed_s)}</td><td>${fmtRate(A.cat.measure, e.distance_m / e.elapsed_s)}</td></tr>`).join("")}
        </tbody></table><p class="note">Hover an effort to see where it happened.</p>` : `<p class="note">${A.indoor && A.cat.has_efforts ? "Best efforts come from GPS, so indoor recordings don't set any."
          : A.cat.has_efforts ? "Too short for a standard distance." : "No standard distances for this kind of activity."}</p>`}
      </div>`;
    const tb = $("#efforts");
    if (tb) {
      const on = (tr) => showEffort(tr ? efforts[+tr.dataset.i] : null);
      tb.addEventListener("pointerover", (e) => on(e.target.closest("tr[data-i]")));
      tb.addEventListener("pointerleave", () => on(null));
      tb.addEventListener("focusin", (e) => on(e.target.closest("tr[data-i]")));
    }
  }

  function showEffort(e) {
    if (A.seg) { A.group.remove(A.seg.group); disposeGroup(A.seg.group); A.seg = null; }
    S.effort = null;
    if (e) {
      // Effort indices refer to the full stream; map them into the downsampled one.
      const map = (orig) => { const idx = A.st.index; let lo = 0, hi = idx.length - 1; while (lo < hi) { const m = (lo + hi) >> 1; if (idx[m] < orig) lo = m + 1; else hi = m; } return lo; };
      const a = map(e.start_idx), b = Math.max(a + 1, map(e.end_idx));
      const xy = A.xy.slice(a * 2, (b + 1) * 2);
      const colors = new Float32Array((xy.length / 2) * 3).fill(1);
      A.seg = createRouteLayer(A.W, stage, [{ xy, type: 0, colors }], { heat: false, width: 9, glow: false });
      A.seg.uniforms.uLift.value = 1.4;
      A.group.add(A.seg.group);
      S.effort = [a, b];
    }
    drawProfile();
  }

  // ---- profile chart (elevation and pace stacked, shared distance axis)
  let tip = null, cursorEls = [];
  function drawProfile() {
    if (!A) return;
    const host = $("#profile");
    host.replaceChildren();
    tip = createTooltip(host);
    const rows = profileRows();
    const padL = 74, padR = 12, rowH = 62, gap = 18, top = 6;
    const w = widthOf(host, 320), h = top + rows.length * rowH + (rows.length - 1) * gap + 22;
    host.style.height = `${h}px`;
    const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": A.indoor ? "Sensor traces over time" : "Elevation and pace along the route" }, host);
    const amax = axisAt(A.n - 1);
    const x = linear([0, amax || 1], [padL, w - padR]);
    const xs = (i) => x(axisAt(i));
    rows.forEach((row, r) => {
      const y0 = top + r * (rowH + gap), y1 = y0 + rowH;
      const v = row.vals.filter((q) => q != null && isFinite(q));
      let lo = Math.min(...v), hi = Math.max(...v);
      if (row.key !== "elevation") { lo = quantile(v, 0.03); hi = quantile(v, 0.97); }
      if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
      const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
      const y = row.invert ? linear([lo, hi], [y0, y1]) : linear([lo, hi], [y1, y0]);
      const ticks = row.key === "pace" ? timeTicks(lo, hi, 3) : niceTicks(lo, hi, 3);
      const g = svg("g", { class: "grid" }, s);
      // Units ride on the top tick of each row instead of a separate caption.
      const topTick = row.invert ? ticks[0] : ticks[ticks.length - 1];
      ticks.forEach((t) => {
        svg("line", { x1: padL, x2: w - padR, y1: y(t), y2: y(t) }, g);
        const tx = svg("text", { x: padL - 6, y: y(t) + 3.5, "text-anchor": "end" }, s);
        const label = row.key === "pace" ? fmtPace(t, false) : Math.round(t).toLocaleString();
        tx.textContent = t === topTick ? `${label} ${row.label}` : label;
      });
      let d = "";
      row.vals.forEach((val, i) => { if (val == null || !isFinite(val)) return; const yy = Math.min(y1, Math.max(y0, y(val))); d += `${d ? "L" : "M"}${xs(i).toFixed(1)},${yy.toFixed(1)}`; });
      if (row.area) svg("path", { d: `${d}L${xs(A.n - 1)},${y1}L${xs(0)},${y1}Z`, fill: row.color, "fill-opacity": 0.1 }, s);
      svg("path", { d, fill: "none", stroke: row.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, s);
      if (S.effort) {
        const [a, b] = S.effort;
        svg("rect", { x: xs(a), y: y0, width: Math.max(2, xs(b) - xs(a)), height: rowH, fill: "#e4ece7", "fill-opacity": 0.08 }, s);
      }
    });
    const ticks = niceTicks(0, amax, Math.max(3, Math.floor(w / 110)));
    ticks.forEach((t) => {
      const tx = svg("text", { x: x(t), y: h - 2, "text-anchor": "middle" }, s);
      tx.textContent = `${t} ${A.indoor ? "min" : units.dist}`;
    });
    const cur = svg("line", { y1: top, y2: top + rows.length * rowH + (rows.length - 1) * gap, stroke: "#e4ece7", "stroke-opacity": 0.6, "stroke-width": 1, visibility: "hidden" }, s);
    const dots = rows.map((row) => svg("circle", { r: 4, fill: row.color, stroke: "#0f1718", "stroke-width": 2, visibility: "hidden" }, s));
    cursorEls = { cur, dots, rows, xs, top, rowH, gap, padL, padR, w, x };
    const hit = svg("rect", { x: padL, y: 0, width: w - padL - padR, height: h, fill: "transparent", style: "cursor:crosshair" }, s);
    hit.addEventListener("pointermove", (e) => {
      const r = s.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * w;
      const target = x.invert(px);
      let i = 0, hi2 = A.n - 1;
      while (i < hi2) { const m = (i + hi2) >> 1; if (axisAt(m) < target) i = m + 1; else hi2 = m; }
      stopPlay();
      drawCursor(i, e.clientX - host.getBoundingClientRect().left, e.clientY - host.getBoundingClientRect().top);
      runnerAtIndex(i);
    });
    hit.addEventListener("pointerleave", () => { cur.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); tip.hide(); A.lines?.hideRunner(); });
  }

  // Outdoors: distance along the route. Indoors: minutes since the start.
  const axisAt = (i) => (A.indoor ? A.time[i] / 60 : units.d(A.dist[i]));

  function profileRows() {
    const fast = A.cat.measure === "speed"
      ? { key: "speed", label: units.speed, vals: A.series.speed, color: A.cat.glow, fmt: (v) => `${v.toFixed(1)} ${units.speed}`, name: "Speed" }
      : { key: "pace", label: units.pace, vals: A.series.pace, invert: true, color: "#ff7448", fmt: (v) => fmtPace(v), name: "Pace" };
    if (!A.indoor) {
      return [{ key: "elevation", label: units.elev, vals: A.series.elevation.map((v) => units.e(v)), area: true, color: "#63c7d8", fmt: (v) => `${Math.round(v)} ${units.elev}`, name: "Elev" }, fast];
    }
    const s = A.series;
    const has = (v) => v && v.some((q) => q != null && isFinite(q) && q > 0);
    const rows = [];
    if (has(fast.vals)) rows.push(fast);
    if (has(s.heartrate)) rows.push({ key: "heartrate", label: "bpm", vals: s.heartrate, color: "#d23d5a", fmt: (v) => `${Math.round(v)} bpm`, name: "Heart rate" });
    if (has(s.watts)) rows.push({ key: "watts", label: "W", vals: s.watts, color: "#d9b44a", fmt: (v) => `${Math.round(v)} W`, name: "Power" });
    else if (has(s.cadence)) {
      // Watches count running cadence per leg; steps per minute is both legs.
      const foot = A.cat.measure === "pace", per = foot ? "spm" : "rpm";
      rows.push({ key: "cadence", label: per, vals: foot ? s.cadence.map((v) => v * 2) : s.cadence, color: "#63c7d8",
        fmt: (v) => `${Math.round(v)} ${per}`, name: "Cadence" });
    }
    return rows.length ? rows : [{ key: "none", label: "", vals: new Array(A.n).fill(0), color: "#6f7d78", fmt: () => "—", name: "" }];
  }

  function drawCursor(i, tx, ty) {
    const c = cursorEls;
    if (!c.cur) return;
    const xx = c.xs(i);
    c.cur.setAttribute("x1", xx); c.cur.setAttribute("x2", xx); c.cur.setAttribute("visibility", "visible");
    c.rows.forEach((row, r) => {
      const val = row.vals[i];
      const y0 = c.top + r * (c.rowH + c.gap);
      const v = row.vals.filter((q) => q != null && isFinite(q));
      const robust = row.key !== "elevation";
      let lo = robust ? quantile(v, 0.03) : Math.min(...v), hi = robust ? quantile(v, 0.97) : Math.max(...v);
      if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
      const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
      const y = row.invert ? linear([lo, hi], [y0, y0 + c.rowH]) : linear([lo, hi], [y0 + c.rowH, y0]);
      if (val == null || !isFinite(val)) { c.dots[r].setAttribute("visibility", "hidden"); return; }
      c.dots[r].setAttribute("cx", xx); c.dots[r].setAttribute("cy", Math.min(y0 + c.rowH, Math.max(y0, y(val)))); c.dots[r].setAttribute("visibility", "visible");
    });
    const s = A.series;
    if (A.indoor) {
      const html = `<b>${fmtDur(A.time[i])}</b>${A.st.distance ? ` · ${fmtDist(A.dist[i])}` : ""}<br>` +
        c.rows.map((row) => `<span class="k">${row.name}</span> ${row.vals[i] != null && isFinite(row.vals[i]) ? row.fmt(row.vals[i]) : "—"}`).join(" &nbsp; ");
      if (tx != null) tip.show(html, tx, ty); else tip.show(html, xx, 10);
      return;
    }
    const html = `<b>${fmtDist(A.dist[i])}</b> · ${fmtDur(A.st.time ? A.st.time[i] - A.st.time[0] : 0)}<br>
      ${A.cat.measure === "speed" ? `<span class="k">Speed</span> ${s.speed[i] != null ? s.speed[i].toFixed(1) + " " + units.speed : "—"}` : `<span class="k">Pace</span> ${fmtPace(s.pace[i])}`} &nbsp; <span class="k">Elev</span> ${fmtElev(s.elevation[i])}
      ${s.grade ? `&nbsp; <span class="k">Grade</span> ${s.grade[i].toFixed(1)}%` : ""}${s.heartrate ? `<br><span class="k">Heart rate</span> ${Math.round(s.heartrate[i])} bpm` : ""}`;
    if (tx != null) tip.show(html, tx, ty);
    else tip.show(html, xx, 10);
    if (!S.playing) runnerAtIndex(i);
  }

  function fitRoute(instant) {
    const box = new THREE.Box3();
    for (let i = 0; i < A.xy.length; i += 2) box.expandByPoint(A.W.toVec(A.xy[i], A.xy[i + 1]));
    const c = box.getCenter(new THREE.Vector3()), sz = box.getSize(new THREE.Vector3());
    // Frame generously and aim a little south of centre: the profile dock covers the bottom of the view.
    const d = Math.max(sz.x, sz.z, 300) * 1.75;
    c.z += d * 0.12;
    const pos = c.clone().add(new THREE.Vector3(d * 0.2, d * 0.85, d * 0.7));
    stage.flyTo(c, pos, instant ? 0 : 900);
  }

  // ---- wiring
  $("#pick").onchange = (e) => load(+e.target.value);
  $("#prev").onclick = () => A?.detail.prev_id && load(A.detail.prev_id);
  $("#next").onclick = () => A?.detail.next_id && load(A.detail.next_id);
  $("#play").onclick = () => (S.playing ? stopPlay() : startPlay());
  $("#vNorth").onclick = () => stage.faceNorth();
  $("#vTop").onclick = () => stage.topDown();
  $("#vFit").onclick = () => fitRoute(false);
  $("#modes").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-mode]");
    if (!b || b.disabled) return;
    S.mode = b.dataset.mode;
    $("#modes").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    buildLines();
  });

  const onResize = () => A?.indoor && drawProfile();
  addEventListener("resize", onResize);
  const first = all.find((a) => String(a.id) === args[0]) || all[0];
  await load(first.id);
  return () => { alive = false; stopPlay(); markers.forEach((m) => m.remove()); removeEventListener("resize", onResize); };
}

// ---------------------------------------------------------------------------------

function cumulative(xy) {
  const d = new Float64Array(xy.length / 2);
  for (let i = 1; i < d.length; i++) d[i] = d[i - 1] + Math.hypot(xy[i * 2] - xy[i * 2 - 2], xy[i * 2 + 1] - xy[i * 2 - 1]);
  return d;
}

function smooth(vals, win) {
  const out = new Array(vals.length);
  let sum = 0, cnt = 0;
  const q = [];
  for (let i = 0; i < vals.length; i++) {
    const v = vals[i];
    q.push(v); if (v != null) { sum += v; cnt++; }
    if (q.length > win) { const o = q.shift(); if (o != null) { sum -= o; cnt--; } }
    out[i] = cnt ? sum / cnt : null;
  }
  // centre the window
  const shift = Math.floor(win / 2);
  return out.map((_, i) => out[Math.min(out.length - 1, i + shift)]);
}

function derive(st, dist) {
  const n = st.n;
  const v = st.velocity || dist.map((d, i) => (i && st.time ? (d - dist[i - 1]) / Math.max(1, st.time[i] - st.time[i - 1]) : 0));
  const sv = smooth(Array.from(v), 15);
  const pace = sv.map((s) => (s > 0.7 ? units.paceSec(s) : null));
  const speed = sv.map((s) => (s > 0.3 ? units.spd(s) : null));
  const elevation = Array.from(st.altitude || new Array(n).fill(0));
  return {
    pace,
    speed,
    elevation,
    grade: st.grade ? smooth(Array.from(st.grade), 7) : null,
    heartrate: st.heartrate && st.heartrate.some((h) => h > 0) ? Array.from(st.heartrate) : null,
  };
}

function deriveIndoor(st) {
  const sv = st.velocity ? smooth(Array.from(st.velocity), 15) : null;
  const some = (a) => (a && a.some((v) => v > 0) ? Array.from(a) : null);
  return {
    pace: sv ? sv.map((s) => (s > 0.7 ? units.paceSec(s) : null)) : null,
    speed: sv ? sv.map((s) => (s > 0.3 ? units.spd(s) : null)) : null,
    heartrate: some(st.heartrate),
    watts: some(st.watts),
    cadence: some(st.cadence),
    elevation: null,
    grade: null,
  };
}

function quantile(arr, q) {
  const a = arr.filter((x) => x != null && isFinite(x)).sort((x, y) => x - y);
  return a.length ? a[Math.min(a.length - 1, Math.max(0, Math.round(q * (a.length - 1))))] : 0;
}

/** Per-point colours for a mode plus the value range they span (lo = left end of the legend). */
function colorize(series, mode) {
  const vals = series[mode] || series.pace;
  let lo, hi, t;
  if (mode === "grade") {
    lo = -GRADE_CLAMP; hi = GRADE_CLAMP;
    t = (v) => (v == null ? 0.5 : (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo));
  } else if (mode === "speed") {
    // slow on the left -> fast on the right
    lo = quantile(vals, 0.05); hi = quantile(vals, 0.95);
    t = (v) => (v == null ? 0 : (v - lo) / (hi - lo || 1));
  } else if (mode === "pace") {
    // slow (high seconds) on the left -> fast on the right
    lo = quantile(vals, 0.95); hi = quantile(vals, 0.05);
    t = (v) => (v == null ? 0 : (lo - v) / (lo - hi || 1));
  } else {
    lo = quantile(vals, 0.02); hi = quantile(vals, 0.98);
    t = (v) => (v == null ? 0 : (v - lo) / (hi - lo || 1));
  }
  const ramp = RAMPS[mode];
  const colors = new Float32Array(vals.length * 3);
  vals.forEach((v, i) => colors.set(rampColor(ramp, t(v)), i * 3));
  return { colors, lo, hi };
}

function disposeGroup(g) {
  g.traverse((o) => { o.geometry?.dispose(); o.material?.map?.dispose?.(); o.material?.dispose?.(); });
}

// "export.zip/DI_CONNECT/…/123_ACTIVITY.fit" -> "export.zip › 123_ACTIVITY.fit"
function shortPath(p) {
  const parts = p.split("/");
  return parts.length > 2 ? `${parts[0]} › ${parts[parts.length - 1]}` : parts.join(" › ");
}
