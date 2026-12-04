// Personal bests: fastest time per standard distance, computed from GPS streams, and how
// each record progressed. Runs and rides have their own distances.
import { api } from "../lib/api.js";
import { svg, linear, timeTicks, createTooltip, widthOf } from "../lib/chart.js";
import { units, fmtDur, fmtRate, fmtDate, parseLocal, esc } from "../lib/units.js";
import { cats } from "../lib/sports.js";

export async function mount(el, { app }) {
  el.innerHTML = `
  <div class="page">
    <header><h1>Personal bests</h1>
      <p class="sub">Fastest stretch of each distance inside any activity, found from the second-by-second GPS stream.
        GPS jumps faster than the activity could move are ignored. Your watch or Strava may report slightly different times.</p></header>
    <div class="filters"><span class="seg" id="cat" role="group" aria-label="Activity type"></span></div>
    <section class="chart-card"><div style="overflow-x:auto"><table class="data" id="table"></table></div></section>
    <section class="chart-card"><header><h2 id="progTitle">Progression</h2><span class="note">every effort; records connected · faster is higher</span></header>
      <div class="chart" id="prog"></div></section>
  </div>`;
  const $ = (s) => el.querySelector(s);
  const options = cats.present().filter((c) => c.has_efforts && c.with_streams > 0 && c.key !== "walk");
  let cat = options[0] ? options[0].key : "run";
  let bests = [], sel = 0;
  $("#cat").innerHTML = options.map((c) => `<button data-cat="${c.key}" aria-pressed="${c.key === cat}">${esc(c.label)}</button>`).join("");

  async function load() {
    bests = (await api.bests(cat)).filter((b) => b.best);
    if (!bests.length) {
      $("#table").innerHTML = `<tbody><tr><td class="empty">No best efforts yet. They are computed from activities synced with GPS streams.</td></tr></tbody>`;
      $("#prog").replaceChildren();
      return;
    }
    sel = bests.findIndex((b) => b.label === (cat === "ride" ? "10 mile" : "1 mile"));
    if (sel < 0) sel = 0;
    renderTable();
    renderProgression();
  }
  const rate = (b, elapsed) => fmtRate(cats.get(cat).measure, b.distance_m / elapsed);

  function renderTable() {
    const c = cats.get(cat);
    $("#table").innerHTML = `<thead><tr><th>Distance</th><th>Best</th><th>${c.measure === "speed" ? "Speed" : "Pace"}</th><th>When</th><th>Activity</th><th>${esc(c.label)} this long</th></tr></thead>
      <tbody>${bests.map((b, i) => `<tr data-i="${i}" tabindex="0" class="${i === sel ? "sel" : ""}">
        <td><b>${esc(b.label)}</b></td><td>${fmtDur(b.best.elapsed_s)}</td><td>${rate(b, b.best.elapsed_s)}</td>
        <td>${fmtDate(b.best.date)}</td><td><a class="link" href="#/activity/${b.best.activity_id}">${esc(b.best.name)}</a></td><td>${b.efforts.length}</td></tr>`).join("")}</tbody>`;
  }

  function renderProgression() {
    const b = bests[sel];
    $("#progTitle").textContent = `${b.label} progression`;
    const host = $("#prog");
    host.replaceChildren();
    const tip = createTooltip(host);
    const E = b.efforts;
    const w = widthOf(host), h = 260, padL = 58, padR = 16, padT = 16, padB = 24;
    const t = E.map((e) => parseLocal(e.date).getTime());
    const t0 = Math.min(...t), t1 = Math.max(...t), span = Math.max(t1 - t0, 86400000 * 30);
    const x = linear([t0 - span * 0.03, t1 + span * 0.03], [padL, w - padR]);
    const vals = E.map((e) => e.elapsed_s);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi - lo < 5) { lo -= 5; hi += 5; }
    const pad = (hi - lo) * 0.12; lo -= pad; hi += pad;
    const y = linear([lo, hi], [padT, h - padB]); // faster (smaller) at the top
    const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": `${b.label} times over time` }, host);
    const g = svg("g", { class: "grid" }, s);
    timeTicks(lo, hi, 4).forEach((v) => {
      svg("line", { x1: padL, x2: w - padR, y1: y(v), y2: y(v) }, g);
      svg("text", { x: padL - 6, y: y(v) + 3.5, "text-anchor": "end" }, s).textContent = fmtDur(v);
    });
    const ya = new Date(t0).getFullYear(), yb = new Date(t1).getFullYear();
    for (let yr = ya + 1; yr <= yb; yr++) {
      const xx = x(new Date(yr, 0, 1).getTime());
      svg("line", { x1: xx, x2: xx, y1: padT, y2: h - padB, stroke: "rgba(176,206,196,.09)" }, s);
      svg("text", { x: xx + 4, y: h - 6 }, s).textContent = yr;
    }
    if (ya === yb) svg("text", { x: padL, y: h - 6 }, s).textContent = ya;
    // Record line: a step down each time a new best is set, held flat to the latest effort.
    let d = "", prevY = null;
    E.forEach((e, i) => {
      if (!e.pr) return;
      const xx = x(t[i]), yy = y(e.elapsed_s);
      d += prevY == null ? `M${xx},${yy}` : `H${xx}V${yy}`;
      prevY = yy;
    });
    if (d) d += `H${x(t1)}`;
    svg("path", { d, fill: "none", stroke: "#e4ece7", "stroke-width": 2, "stroke-linejoin": "round" }, s);
    E.forEach((e, i) => svg("circle", { cx: x(t[i]), cy: y(e.elapsed_s), r: e.pr ? 5 : 4, fill: e.pr ? cats.get(cat).chart : "#5d6c67", stroke: "#0f1718", "stroke-width": 2 }, s));
    const bi = E.indexOf(E.find((e) => e === b.best) || E.find((e) => e.activity_id === b.best.activity_id));
    if (bi >= 0) {
      const lbl = svg("text", { x: x(t[bi]) + 9, y: y(E[bi].elapsed_s) - 8, style: "fill:var(--ink)" }, s);
      lbl.textContent = `Best ${fmtDur(E[bi].elapsed_s)}`;
    }
    const ring = svg("circle", { r: 8, fill: "none", stroke: "#e4ece7", "stroke-width": 2, visibility: "hidden" }, s);
    const hit = svg("rect", { x: padL, y: 0, width: w - padL - padR, height: h, fill: "transparent", style: "cursor:pointer" }, s);
    let cur = -1;
    hit.addEventListener("pointermove", (ev) => {
      const r = s.getBoundingClientRect(), px = ((ev.clientX - r.left) / r.width) * w, py = ((ev.clientY - r.top) / r.height) * h;
      let k = 0, bd = Infinity;
      E.forEach((e, i) => { const dd = Math.hypot(x(t[i]) - px, (y(e.elapsed_s) - py) * 0.6); if (dd < bd) { bd = dd; k = i; } });
      cur = k;
      ring.setAttribute("cx", x(t[k])); ring.setAttribute("cy", y(E[k].elapsed_s)); ring.setAttribute("visibility", "visible");
      tip.show(`<b>${fmtDur(E[k].elapsed_s)}</b> ${E[k].pr ? "· new record" : ""}<br>${esc(E[k].name)}<br><span class="k">${fmtDate(E[k].date)} · ${rate(b, E[k].elapsed_s)}</span>`,
        (x(t[k]) / w) * host.clientWidth, (y(E[k].elapsed_s) / h) * host.clientHeight);
    });
    hit.addEventListener("pointerleave", () => { tip.hide(); ring.setAttribute("visibility", "hidden"); cur = -1; });
    hit.addEventListener("click", () => { if (cur >= 0) app.go(`#/activity/${E[cur].activity_id}`); });
  }

  $("#table").addEventListener("click", (e) => {
    if (e.target.closest("a")) return;
    const tr = e.target.closest("tr[data-i]");
    if (!tr) return;
    sel = +tr.dataset.i;
    renderTable();
    renderProgression();
  });
  $("#table").addEventListener("keydown", (e) => {
    const tr = e.target.closest("tr[data-i]");
    if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); sel = +tr.dataset.i; renderTable(); renderProgression(); }
  });
  $("#cat").addEventListener("click", (e) => {
    const b = e.target.closest("[data-cat]");
    if (!b) return;
    cat = b.dataset.cat;
    $("#cat").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    load();
  });
  const onResize = () => bests.length && renderProgression();
  addEventListener("resize", onResize);
  await load();
  return () => removeEventListener("resize", onResize);
}
