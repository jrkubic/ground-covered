// Trends: how fast (pace for foot, speed for rides) or how long (strength), distance and heart
// rate per activity over time, with a rolling median. One measure per chart (never two y-axes).
import { api } from "../lib/api.js";
import { svg, linear, niceTicks, timeTicks, createTooltip, widthOf, rollingMedian } from "../lib/chart.js";
import { units, fmtDist, fmtPace, fmtHours, fmtDate, parseLocal, esc } from "../lib/units.js";
import { cats } from "../lib/sports.js";
const WINDOW = 5;
const GAP_DAYS = 60; // the average line breaks across longer gaps

export async function mount(el, { app }) {
  const SERIES = cats.present();
  const S = { cat: SERIES.some((c) => c.key === "run") ? "run" : SERIES[0]?.key, since: "all" };
  el.innerHTML = `
  <div class="page">
    <header><h1>Trends</h1>
      <p class="sub">Each dot is one activity; the line is the median of the last ${WINDOW}, so one stop-start outing doesn't drag it around. Pace and speed use moving time from Strava's summary.</p></header>
    <div class="filters" role="toolbar" aria-label="Filters">
      <span class="seg" id="sport" role="group" aria-label="Activity type">${SERIES.map((c) => `<button data-sport="${c.key}" aria-pressed="${c.key === S.cat}">${esc(c.label)}</button>`).join("")}</span>
      <span class="seg" id="since" role="group" aria-label="Period" style="margin-left:8px"></span>
    </div>
    <div class="tiles" id="tiles"></div>
    <section class="chart-card"><header><h2 id="paceTitle">Pace</h2><span class="note" id="paceNote"></span></header><div class="chart" id="pace"></div></section>
    <div class="two">
      <section class="chart-card" id="distCard"><header><h2>Distance per activity</h2><span class="note" id="distNote"></span></header><div class="chart" id="dist"></div></section>
      <section class="chart-card"><header><h2>Heart rate</h2><span class="note" id="hrNote"></span></header><div class="chart" id="hr"></div></section>
    </div>
  </div>`;
  const $ = (s) => el.querySelector(s);
  if (!SERIES.length) { $(".page").insertAdjacentHTML("beforeend", `<div class="empty">No activities yet.</div>`); return; }
  const all = await api.trends({ category: SERIES.map((c) => c.key) });
  const years = [...new Set(all.map((r) => r.date.slice(0, 4)))].sort().reverse();
  $("#since").innerHTML = [["all", "All time"], ...years.slice(0, 4).map((y) => [y, y])]
    .map(([k, l]) => `<button data-since="${k}" aria-pressed="${k === S.since}">${l}</button>`).join("");

  function rows() {
    const timeOnly = cats.get(S.cat).measure === "time";
    return all.filter((r) => r.category === S.cat && (S.since === "all" || r.date.startsWith(S.since)) &&
      (timeOnly ? r.moving_s > 60 : r.distance_m > 200));
  }

  function render() {
    const R = rows();
    const cat = cats.get(S.cat);
    const color = cat.chart;
    $("#distCard").hidden = cat.measure === "time";
    $("#paceTitle").textContent = "Pace";
    if (!R.length) {
      for (const id of ["#pace", "#dist", "#hr"]) $(id).innerHTML = `<div class="empty">No ${esc(cat.label.toLowerCase())} in this period.</div>`;
      $("#tiles").innerHTML = "";
      return;
    }
    if (cat.measure !== "pace") return renderOther(R, cat);
    const paces = R.map((r) => r.moving_s / units.d(r.distance_m));
    const recent = paces.slice(-WINDOW), earlier = paces.slice(-2 * WINDOW, -WINDOW);
    const avg = (a) => a.reduce((x, y) => x + y, 0) / a.length;
    const median = (a) => rollingMedian(a, a.length)[a.length - 1];
    const change = earlier.length ? median(recent) - median(earlier) : null;
    const best = R.reduce((b, r, i) => (paces[i] < paces[b] ? i : b), 0);
    const longest = R.reduce((b, r, i) => (r.distance_m > R[b].distance_m ? i : b), 0);
    $("#tiles").innerHTML = `
      <div class="tile"><small>Recent pace (median of last ${recent.length})</small><b>${fmtPace(median(recent))}</b>
        <span>${change == null ? "not enough history yet" : `${Math.abs(change) < 1 ? "same as" : change < 0 ? `${fmtPace(-change, false)} faster than` : `${fmtPace(change, false)} slower than`} the ${WINDOW} before`}</span></div>
      <div class="tile"><small>Fastest average pace</small><b>${fmtPace(paces[best])}</b><span>${esc(R[best].name)} · ${fmtDate(R[best].date)}</span></div>
      <div class="tile"><small>Longest</small><b>${fmtDist(R[longest].distance_m)}</b><span>${esc(R[longest].name)} · ${fmtDate(R[longest].date)}</span></div>
      <div class="tile"><small>Activities</small><b>${R.length}</b><span>${fmtDate(R[0].date)} – ${fmtDate(R[R.length - 1].date)}</span></div>`;
    $("#paceNote").textContent = `minutes ${units.pace} · faster is higher`;
    $("#distNote").textContent = units.imperial ? "miles" : "kilometres";
    dotChart($("#pace"), R, paces, { color, invert: true, fmt: (v) => fmtPace(v), tick: (v) => fmtPace(v, false), unit: units.pace, ticks: timeTicks, height: 260 });
    dotChart($("#dist"), R, R.map((r) => units.d(r.distance_m)), { color, fmt: (v) => `${v.toFixed(2)} ${units.dist}`, tick: (v) => v.toLocaleString(), unit: units.dist, zero: true });
    const hrRows = R.filter((r) => r.avg_hr);
    if (hrRows.length >= 2) {
      $("#hrNote").textContent = "";
      dotChart($("#hr"), hrRows, hrRows.map((r) => r.avg_hr), { color: "var(--danger)", fmt: (v) => `${Math.round(v)} bpm`, tick: (v) => v, unit: "bpm" });
    } else {
      $("#hrNote").textContent = "";
      $("#hr").innerHTML = `<div class="empty">No heart-rate data for these activities.<br><span class="note">It appears here once you record with a heart-rate monitor.</span></div>`;
    }
  }

  /** Rides (speed) and strength (session length): same layout, different measure. */
  function renderOther(R, cat) {
    const speed = cat.measure === "speed";
    const color = cat.chart;
    const vals = speed ? R.map((r) => units.spd(r.avg_speed || 0)) : R.map((r) => r.moving_s / 60);
    const median = (a) => rollingMedian(a, a.length)[a.length - 1];
    const recent = vals.slice(-WINDOW), earlier = vals.slice(-2 * WINDOW, -WINDOW);
    const change = earlier.length ? median(recent) - median(earlier) : null;
    const top = R.reduce((b, r, i) => (vals[i] > vals[b] ? i : b), 0);
    const size = (r) => (speed ? r.distance_m : r.moving_s);
    const longest = R.reduce((b, r, i) => (size(r) > size(R[b]) ? i : b), 0);
    const fmtV = (v) => (speed ? `${v.toFixed(1)} ${units.speed}` : fmtHours(v * 60));
    const bigger = speed ? "faster" : "longer", smaller = speed ? "slower" : "shorter";
    const delta = change == null ? "not enough history yet"
      : Math.abs(change) < (speed ? 0.1 : 1) ? `about the same as the ${WINDOW} before`
      : `${speed ? Math.abs(change).toFixed(1) + " " + units.speed : fmtHours(Math.abs(change) * 60)} ${change > 0 ? bigger : smaller} than the ${WINDOW} before`;
    $("#tiles").innerHTML = `
      <div class="tile"><small>${speed ? "Recent speed" : "Recent session"} (median of last ${recent.length})</small><b>${fmtV(median(recent))}</b><span>${delta}</span></div>
      <div class="tile"><small>${speed ? "Fastest average speed" : "Longest session"}</small><b>${fmtV(vals[top])}</b><span>${esc(R[top].name)} · ${fmtDate(R[top].date)}</span></div>
      <div class="tile"><small>${speed ? "Longest" : "Total time"}</small><b>${speed ? fmtDist(R[longest].distance_m) : fmtHours(R.reduce((a, r) => a + r.moving_s, 0))}</b><span>${speed ? `${esc(R[longest].name)} · ${fmtDate(R[longest].date)}` : `${R.length} sessions`}</span></div>
      <div class="tile"><small>${esc(cat.label)}</small><b>${R.length}</b><span>${fmtDate(R[0].date)} – ${fmtDate(R[R.length - 1].date)}</span></div>`;
    $("#paceTitle").textContent = speed ? "Speed" : "Session length";
    $("#paceNote").textContent = speed ? `${units.speed} · faster is higher` : "minutes";
    dotChart($("#pace"), R, vals, { color, fmt: fmtV, tick: (v) => v.toLocaleString(), height: 260, zero: !speed });
    if (speed) {
      $("#distNote").textContent = units.imperial ? "miles" : "kilometres";
      dotChart($("#dist"), R, R.map((r) => units.d(r.distance_m)), { color, fmt: (v) => `${v.toFixed(2)} ${units.dist}`, tick: (v) => v.toLocaleString(), zero: true });
    }
    const hrRows = R.filter((r) => r.avg_hr);
    if (hrRows.length >= 2) dotChart($("#hr"), hrRows, hrRows.map((r) => r.avg_hr), { color: "var(--danger)", fmt: (v) => `${Math.round(v)} bpm`, tick: (v) => v, unit: "bpm" });
    else $("#hr").innerHTML = `<div class="empty">No heart-rate data for these activities.<br><span class="note">It appears here once you record with a heart-rate monitor.</span></div>`;
  }

  /** Dots per activity + rolling average line on a date axis. Click a dot to open the activity. */
  function dotChart(host, R, vals, o) {
    host.replaceChildren();
    const tip = createTooltip(host);
    const w = widthOf(host), h = o.height || 220, padL = 58, padR = 12, padT = 14, padB = 24;
    const t = R.map((r) => parseLocal(r.date).getTime());
    const t0 = Math.min(...t), t1 = Math.max(...t), span = Math.max(t1 - t0, 86400000);
    const x = linear([t0 - span * 0.02, t1 + span * 0.02], [padL, w - padR]);
    const sorted = vals.slice().sort((a, b) => a - b);
    // Outliers (a stop-start outing, a mislabelled walk) clamp to the edge; the tooltip keeps the real value.
    const hiQ = o.invert ? 0.9 : 0.98;
    let lo = o.zero ? 0 : sorted[Math.floor(sorted.length * 0.02)], hi = sorted[Math.max(0, Math.ceil(sorted.length * hiQ) - 1)];
    if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
    const pad = (hi - lo) * 0.1; lo = o.zero ? 0 : lo - pad; hi += pad;
    const y = o.invert ? linear([lo, hi], [padT, h - padB]) : linear([lo, hi], [h - padB, padT]);
    const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, role: "img" }, host);
    const g = svg("g", { class: "grid" }, s);
    const ticks = (o.ticks || niceTicks)(lo, hi, 4);
    ticks.forEach((v, i) => {
      svg("line", { x1: padL, x2: w - padR, y1: y(v), y2: y(v) }, g);
      svg("text", { x: padL - 6, y: y(v) + 3.5, "text-anchor": "end" }, s).textContent = o.tick(v);
    });
    // Year ticks on the date axis.
    const y0 = new Date(t0).getFullYear(), y1 = new Date(t1).getFullYear();
    const yearStep = Math.max(1, Math.ceil((y1 - y0 + 1) / 8));
    if (y1 > y0) {
      for (let yr = y0 + 1; yr <= y1; yr += yearStep) {
        const xx = x(new Date(yr, 0, 1).getTime());
        svg("line", { x1: xx, x2: xx, y1: padT, y2: h - padB, stroke: "rgba(176,206,196,.09)" }, s);
        svg("text", { x: xx + 4, y: h - 6 }, s).textContent = yr;
      }
    } else {
      for (let m = 0; m < 12; m += 2) {
        const tm = new Date(y0, m, 1).getTime();
        if (tm < x.domain[0] || tm > x.domain[1]) continue;
        svg("text", { x: x(tm), y: h - 6 }, s).textContent = new Date(tm).toLocaleDateString("en-US", { month: "short" });
      }
    }
    const clamp = (v) => Math.min(h - padB, Math.max(padT, y(v)));
    const avg = rollingMedian(vals, WINDOW);
    let d = "";
    avg.forEach((v, i) => {
      if (v == null) return;
      const gap = i > 0 && t[i] - t[i - 1] > GAP_DAYS * 86400000;
      d += `${!d || gap ? "M" : "L"}${x(t[i]).toFixed(1)},${clamp(v).toFixed(1)}`;
    });
    const dots = svg("g", {}, s);
    vals.forEach((v, i) => svg("circle", { cx: x(t[i]), cy: clamp(v), r: 4, fill: o.color, "fill-opacity": 0.55, stroke: "#0f1718", "stroke-width": 2 }, dots));
    svg("path", { d, fill: "none", stroke: "#e4ece7", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, s);
    const last = avg.length - 1;
    if (avg[last] != null) {
      svg("circle", { cx: x(t[last]), cy: clamp(avg[last]), r: 4.5, fill: "#e4ece7", stroke: "#0f1718", "stroke-width": 2 }, s);
      const lbl = svg("text", { x: x(t[last]) - 8, y: clamp(avg[last]) - 10, "text-anchor": "end", style: "fill:var(--ink)" }, s);
      lbl.textContent = `last ${WINDOW} median ${o.fmt(avg[last])}`;
    }
    // Hover: nearest activity by x.
    const ring = svg("circle", { r: 7, fill: "none", stroke: "#e4ece7", "stroke-width": 2, visibility: "hidden" }, s);
    const hit = svg("rect", { x: padL, y: 0, width: w - padL - padR, height: h, fill: "transparent", style: "cursor:pointer" }, s);
    let cur = -1;
    hit.addEventListener("pointermove", (e) => {
      const r = s.getBoundingClientRect(), px = ((e.clientX - r.left) / r.width) * w, py = ((e.clientY - r.top) / r.height) * h;
      let bi = 0, bd = Infinity;
      vals.forEach((v, i) => { const dd = Math.hypot(x(t[i]) - px, (clamp(v) - py) * 0.6); if (dd < bd) { bd = dd; bi = i; } });
      cur = bi;
      ring.setAttribute("cx", x(t[bi])); ring.setAttribute("cy", clamp(vals[bi])); ring.setAttribute("visibility", "visible");
      const rr = R[bi];
      tip.show(`<b>${esc(rr.name)}</b><br><span class="k">${fmtDate(rr.date)}</span><br>${o.fmt(vals[bi])} · ${fmtDist(rr.distance_m)}<br><span class="k">${WINDOW}-run median</span> ${avg[bi] != null ? o.fmt(avg[bi]) : "—"}`,
        (x(t[bi]) / w) * host.clientWidth, (clamp(vals[bi]) / h) * host.clientHeight);
    });
    hit.addEventListener("pointerleave", () => { tip.hide(); ring.setAttribute("visibility", "hidden"); cur = -1; });
    hit.addEventListener("click", () => { if (cur >= 0) app.go(`#/activity/${R[cur].id}`); });
  }

  $("#sport").addEventListener("click", (e) => {
    const b = e.target.closest("[data-sport]"); if (!b) return;
    S.cat = b.dataset.sport;
    $("#sport").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    render();
  });
  $("#since").addEventListener("click", (e) => {
    const b = e.target.closest("[data-since]"); if (!b) return;
    S.since = b.dataset.since;
    $("#since").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    render();
  });
  const onResize = () => render();
  addEventListener("resize", onResize);
  render();
  return () => removeEventListener("resize", onResize);
}
