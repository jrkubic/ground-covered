// Training log: headline totals, a weekly chart stacked by category, and a daily calendar.
// Measure by time (counts strength sessions) or by distance (only categories that have one).
import { api } from "../lib/api.js";
import { svg, linear, niceTicks, columnPath, createTooltip, widthOf, rampColor, hex, css } from "../lib/chart.js";
import { units, fmtElev, fmtHours, parseLocal, esc } from "../lib/units.js";
import { cats } from "../lib/sports.js";

const CAL_RAMP = [[0, hex("#3a2117")], [0.35, hex("#8a3a1f")], [0.7, hex("#e8653b")], [1, hex("#ffc9a3")]];
const DAY = 86400000;

export async function mount(el) {
  const SERIES = cats.present();
  // Walks are off by default; they mostly sit on top of runs.
  const S = { on: Object.fromEntries(SERIES.map((c) => [c.key, c.key !== "walk"])), measure: "time", range: "12m" };
  if (!SERIES.some((c) => S.on[c.key])) SERIES.forEach((c) => (S.on[c.key] = true));
  el.innerHTML = `
  <div class="page">
    <header>
      <h1>Training log</h1>
      <p class="sub">Volume and consistency across everything you record. Time counts every session; distance only counts activities that cover ground.</p>
    </header>
    <div class="filters" role="toolbar" aria-label="Filters">
      <span id="chips" class="chips"></span>
      <span class="seg" id="measure" role="group" aria-label="Measure" style="margin-left:8px">
        <button data-measure="time" aria-pressed="true">Time</button><button data-measure="distance" aria-pressed="false">Distance</button></span>
      <span class="seg" id="range" role="group" aria-label="Time range"></span>
    </div>
    <div class="tiles" id="tiles"></div>
    <section class="chart-card"><header><h2 id="weekTitle">Weekly training</h2><span class="note" id="weekNote"></span></header>
      <div class="chart" id="weeks"></div><div id="weekLegend" class="row" style="gap:14px;font-size:12px;color:var(--ink-2);flex-wrap:wrap"></div></section>
    <section class="chart-card"><header><h2>Every day</h2><span class="note" id="calNote"></span></header><div class="chart" id="cal"></div></section>
  </div>`;
  const $ = (s) => el.querySelector(s);
  if (!SERIES.length) { $(".page").insertAdjacentHTML("beforeend", `<div class="empty">No activities yet.</div>`); return; }

  // One request per category, so weeks can be stacked and toggled without refetching.
  const data = Object.fromEntries(await Promise.all(SERIES.map(async (c) => [c.key, await api.weekly({ category: c.key })])));
  const trends = await api.trends({ category: SERIES.map((c) => c.key) });
  const allDays = SERIES.flatMap((c) => data[c.key].days.map((d) => d.date)).sort();
  const lastDay = parseLocal(allDays[allDays.length - 1]);
  const years = [...new Set(allDays.map((d) => d.slice(0, 4)))].reverse();
  const ranges = [["12m", "Last 12 months"], ...years.slice(0, 4).map((y) => [y, y]), ["all", "All"]];
  $("#range").innerHTML = ranges.map(([k, l]) => `<button data-range="${k}" aria-pressed="${k === S.range}">${l}</button>`).join("");

  const active = () => SERIES.filter((c) => S.on[c.key]);
  /** Selected series that can be plotted in the current measure. */
  const plotted = () => active().filter((c) => S.measure === "time" || c.measure !== "time");
  const value = (row) => (S.measure === "time" ? (row?.moving_s || 0) / 3600 : units.d(row?.distance_m || 0));
  const unitLbl = () => (S.measure === "time" ? "h" : units.dist);

  function window_() {
    if (S.range === "all") return [parseLocal(allDays[0]), lastDay];
    if (S.range === "12m") return [new Date(lastDay.getTime() - 364 * DAY), lastDay];
    return [new Date(+S.range, 0, 1), new Date(+S.range, 11, 31)];
  }
  const rangeLabel = () => (S.range === "12m" ? "last 12 months" : S.range === "all" ? "all time" : S.range);

  function renderChips() {
    $("#chips").innerHTML = SERIES.map((c) => {
      const off = S.measure === "distance" && c.measure === "time";
      return `<button class="chip" data-cat="${c.key}" aria-pressed="${S.on[c.key] && !off}" ${off ? "disabled title=\"No distance: switch to Time to include\"" : ""} style="--c:${c.chart}"><i></i>${esc(c.label)}</button>`;
    }).join("");
  }

  function render() {
    renderChips();
    const [from, to] = window_();
    const end = to.getTime() + DAY - 1;
    const inRange = (d) => { const t = parseLocal(d).getTime(); return t >= from.getTime() && t <= end; };
    const rows = trends.filter((r) => S.on[r.category] && inRange(r.date.slice(0, 10)));
    const days = new Set(rows.map((r) => r.date.slice(0, 10)));
    const time = rows.reduce((a, r) => a + r.moving_s, 0);
    const distRows = rows.filter((r) => cats.hasDistance(r.category));
    const dist = distRows.reduce((a, r) => a + r.distance_m, 0);
    const elev = rows.reduce((a, r) => a + (r.elev_gain_m || 0), 0);
    const streak = longestStreak([...days]);
    const byCat = active().map((c) => [c, rows.filter((r) => r.category === c.key).length]).filter(([, n]) => n);
    $("#tiles").innerHTML = `
      <div class="tile hero"><small>Training time</small><b>${fmtHours(time)}</b><span>${rangeLabel()}</span></div>
      <div class="tile"><small>Activities</small><b>${rows.length}</b><span>${byCat.map(([c, n]) => `${n} ${esc(c.label.toLowerCase())}`).join(" · ") || "none"}</span></div>
      <div class="tile"><small>Distance</small><b>${units.d(dist).toFixed(1)} ${units.dist}</b><span>${active().filter((c) => c.measure !== "time").map((c) => esc(c.label.toLowerCase())).join(", ") || "nothing with distance selected"}</span></div>
      <div class="tile"><small>Climbing</small><b>${fmtElev(elev)}</b><span>total elevation gain</span></div>
      <div class="tile"><small>Longest streak</small><b>${streak} ${streak === 1 ? "day" : "days"}</b><span>${days.size} active days</span></div>`;
    drawWeeks(from, to);
    drawCalendar(from, to);
  }

  function drawWeeks(from, to) {
    const host = $("#weeks");
    host.replaceChildren();
    const tip = createTooltip(host);
    const series = plotted();
    $("#weekTitle").textContent = S.measure === "time" ? "Weekly training time" : "Weekly distance";
    const start = monday(from), weeks = [];
    for (let t = start.getTime(); t <= to.getTime(); t += 7 * DAY) weeks.push(isoDate(new Date(t)));
    const byKey = Object.fromEntries(series.map((c) => [c.key, Object.fromEntries(data[c.key].weeks.map((w) => [w.week, w]))]));
    const vals = weeks.map((wk) => series.map((c) => value(byKey[c.key][wk])));
    const totals = vals.map((v) => v.reduce((a, b) => a + b, 0));
    const w = widthOf(host), h = 240, padL = 44, padR = 8, padT = 12, padB = 26;
    const max = Math.max(1, ...totals);
    const y = linear([0, max * 1.08], [h - padB, padT]);
    const band = (w - padL - padR) / weeks.length;
    const barW = Math.max(1, Math.min(24, band - 2));
    const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": $("#weekTitle").textContent }, host);
    const g = svg("g", { class: "grid" }, s);
    niceTicks(0, max * 1.08, 4).forEach((t) => {
      svg("line", { x1: padL, x2: w - padR, y1: y(t), y2: y(t) }, g);
      svg("text", { x: padL - 6, y: y(t) + 3.5, "text-anchor": "end" }, s).textContent = t.toLocaleString();
    });
    svg("text", { x: padL - 6, y: padT - 2, "text-anchor": "end" }, s).textContent = unitLbl();
    let lastMonth = "", lastLabelX = -1e9;
    weeks.forEach((wk, i) => {
      const x0 = padL + i * band + (band - barW) / 2;
      let base = h - padB;
      series.forEach((c, si) => {
        const v = vals[i][si];
        if (v <= 0) return;
        const top = y(y.invert(base) + v);
        const isTop = vals[i].slice(si + 1).every((q) => q <= 0);
        const yBase = base - (base < h - padB ? 2 : 0); // 2px surface gap between stacked segments
        const d = isTop ? columnPath(x0, barW, top, yBase) : `M${x0},${yBase}V${top}H${x0 + barW}V${yBase}Z`;
        if (yBase - top > 0.5) svg("path", { d, fill: c.chart }, s);
        base = top;
      });
      const m = wk.slice(0, 7);
      if (m !== lastMonth) {
        lastMonth = m;
        const d = parseLocal(wk);
        if ((d.getDate() <= 7 || i === 0) && x0 - lastLabelX > 34 && (weeks.length < 60 || d.getMonth() % 3 === 0)) {
          lastLabelX = x0;
          svg("text", { x: x0, y: h - 8 }, s).textContent =
            d.toLocaleDateString("en-US", weeks.length > 60 ? { month: "short", year: "2-digit" } : { month: "short" });
        }
      }
    });
    const hit = svg("rect", { x: padL, y: padT, width: w - padL - padR, height: h - padT - padB, fill: "transparent" }, s);
    const hl = svg("rect", { y: padT, height: h - padT - padB, width: band, fill: "#e4ece7", "fill-opacity": 0.05, visibility: "hidden", "pointer-events": "none" }, s);
    const fmt = (v) => (S.measure === "time" ? fmtHours(v * 3600) : `${v.toFixed(1)} ${units.dist}`);
    hit.addEventListener("pointermove", (e) => {
      const r = s.getBoundingClientRect(), px = ((e.clientX - r.left) / r.width) * w;
      const i = Math.max(0, Math.min(weeks.length - 1, Math.floor((px - padL) / band)));
      hl.setAttribute("x", padL + i * band); hl.setAttribute("visibility", "visible");
      const rowsHtml = series.map((c, si) => `<div><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${c.chart};margin-right:6px"></span>${esc(c.label)} <b>${fmt(vals[i][si])}</b></div>`).join("");
      tip.show(`<div class="k">Week of ${parseLocal(weeks[i]).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}</div>${rowsHtml}${series.length > 1 ? `<div class="k">Total <b style="color:var(--ink)">${fmt(totals[i])}</b></div>` : ""}`,
        e.clientX - host.getBoundingClientRect().left, e.clientY - host.getBoundingClientRect().top);
    });
    hit.addEventListener("pointerleave", () => { tip.hide(); hl.setAttribute("visibility", "hidden"); });
    const best = Math.max(...totals);
    $("#weekNote").textContent = best ? `Biggest week: ${fmt(best)}` : "";
    const hidden = active().filter((c) => !series.includes(c));
    $("#weekLegend").innerHTML = (series.length > 1
      ? series.map((c) => `<span class="row" style="gap:6px"><i style="width:10px;height:10px;border-radius:2px;background:${c.chart}"></i>${esc(c.label)}</span>`).join("") : "")
      + (hidden.length ? `<span class="note">${hidden.map((c) => esc(c.label)).join(", ")} ${hidden.length > 1 ? "have" : "has"} no distance; switch to Time to include ${hidden.length > 1 ? "them" : "it"}.</span>` : "");
  }

  function drawCalendar(from, to) {
    const host = $("#cal");
    host.replaceChildren();
    const tip = createTooltip(host);
    const byDay = new Map();
    for (const c of plotted()) for (const d of data[c.key].days) {
      const e = byDay.get(d.date) || { v: 0, parts: [] };
      const v = S.measure === "time" ? d.moving_s / 3600 : units.d(d.distance_m);
      e.v += v; e.parts.push([c, v, d.count]);
      byDay.set(d.date, e);
    }
    const calFrom = S.range === "all" ? new Date(to.getTime() - 364 * DAY) : from;
    const start = monday(calFrom);
    const nWeeks = Math.ceil((to - start) / (7 * DAY)) + 1;
    const w = widthOf(host), padL = 30, padT = 16;
    const cell = Math.max(8, Math.min(16, Math.floor((w - padL - 4) / nWeeks) - 2));
    const h = padT + 7 * (cell + 2) + 4;
    const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": "Training per day" }, host);
    const inCal = [...byDay.entries()].filter(([d]) => parseLocal(d) >= calFrom && parseLocal(d) <= to);
    const max = Math.max(1e-6, ...inCal.map(([, e]) => e.v));
    ["Mon", "Wed", "Fri"].forEach((d, i) => { svg("text", { x: 0, y: padT + i * 2 * (cell + 2) + cell - 2 }, s).textContent = d; });
    const fmt = (v) => (S.measure === "time" ? fmtHours(v * 3600) : `${v.toFixed(2)} ${units.dist}`);
    let lastM = -1, lastMX = -1e9;
    for (let wk = 0; wk < nWeeks; wk++) {
      for (let dow = 0; dow < 7; dow++) {
        const t = new Date(start.getTime() + (wk * 7 + dow) * DAY);
        if (t > to || t < calFrom) continue;
        const key = isoDate(t), e = byDay.get(key);
        const x = padL + wk * (cell + 2), yy = padT + dow * (cell + 2);
        const fill = e?.v ? css(rampColor(CAL_RAMP, Math.sqrt(e.v / max))) : "rgba(176,206,196,.07)";
        const r = svg("rect", { x, y: yy, width: cell, height: cell, rx: 2, fill }, s);
        r.addEventListener("pointerenter", () => {
          const parts = e?.parts.filter(([, v]) => v > 0) || [];
          tip.show(`<b>${t.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" })}</b>` +
            (parts.length ? parts.map(([c, v, n]) => `<div><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${c.chart};margin-right:6px"></span>${esc(c.label)} ${fmt(v)}${n > 1 ? ` (${n})` : ""}</div>`).join("") : "<div>Rest day</div>"),
            x + cell, yy);
        });
        r.addEventListener("pointerleave", () => tip.hide());
        if (dow === 0 && t.getMonth() !== lastM && x - lastMX > 30) {
          lastM = t.getMonth(); lastMX = x;
          svg("text", { x, y: padT - 5 }, s).textContent = t.toLocaleDateString("en-US", { month: "short" });
        }
      }
    }
    $("#calNote").textContent = `${inCal.length} active ${inCal.length === 1 ? "day" : "days"} · brighter = more ${S.measure === "time" ? "time" : "distance"}`;
  }

  $("#chips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-cat]");
    if (!b || b.disabled) return;
    const k = b.dataset.cat;
    if (S.on[k] && active().length === 1) return; // keep at least one
    S.on[k] = !S.on[k];
    render();
  });
  $("#measure").addEventListener("click", (e) => {
    const b = e.target.closest("[data-measure]");
    if (!b) return;
    S.measure = b.dataset.measure;
    $("#measure").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    render();
  });
  $("#range").addEventListener("click", (e) => {
    const b = e.target.closest("[data-range]");
    if (!b) return;
    S.range = b.dataset.range;
    $("#range").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    render();
  });
  const onResize = () => render();
  addEventListener("resize", onResize);
  render();
  return () => removeEventListener("resize", onResize);
}

function monday(d) { const x = new Date(d.getFullYear(), d.getMonth(), d.getDate()); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x; }
function isoDate(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
function longestStreak(days) {
  const set = [...new Set(days)].sort();
  let best = 0, run = 0, prev = null;
  for (const d of set) {
    const t = parseLocal(d).getTime();
    run = prev != null && Math.round((t - prev) / DAY) === 1 ? run + 1 : 1;
    best = Math.max(best, run);
    prev = t;
  }
  return best;
}
