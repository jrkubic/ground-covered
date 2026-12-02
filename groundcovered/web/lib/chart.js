// Small SVG charting helpers: scales, clean ticks, element builder, tooltips.
// Follows the chart specs: hairline recessive grid, 2px lines, <=24px bars with 4px rounded
// data-ends, text in text colours (never series colours), a hover layer on every chart.

const NS = "http://www.w3.org/2000/svg";

export function svg(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}

export function linear([d0, d1], [r0, r1]) {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  const f = (v) => r0 + (v - d0) * k;
  f.invert = (r) => (k ? d0 + (r - r0) / k : d0);
  f.domain = [d0, d1];
  return f;
}

/** Round tick values covering [lo, hi] with about `count` steps. */
export function niceTicks(lo, hi, count = 5) {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || 10 * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(+v.toFixed(10));
  return out;
}

/** Nice tick values for durations in seconds (e.g. pace): steps of 15 s, 30 s, 1, 2, 5 min. */
export function timeTicks(lo, hi, count = 4) {
  const raw = (hi - lo) / count;
  const step = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600].find((s) => s >= raw) || 3600;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(v);
  return out;
}

/** Column path with a 4px rounded top and a square base, growing up from `y0`. */
export function columnPath(x, w, yTop, y0, r = 4) {
  const h = y0 - yTop;
  if (h <= 0) return "";
  r = Math.min(r, w / 2, h);
  return `M${x},${y0}V${yTop + r}Q${x},${yTop} ${x + r},${yTop}H${x + w - r}Q${x + w},${yTop} ${x + w},${yTop + r}V${y0}Z`;
}

export function createTooltip(host) {
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  host.style.position = host.style.position || "relative";
  host.appendChild(tip);
  return {
    show(html, x, y) {
      tip.innerHTML = html;
      tip.hidden = false;
      const hw = host.clientWidth, tw = tip.offsetWidth, th = tip.offsetHeight;
      let left = x + 14, top = y - th - 10;
      if (left + tw > hw - 4) left = x - tw - 14;
      if (top < 0) top = y + 14;
      tip.style.left = `${Math.max(4, left)}px`;
      tip.style.top = `${top}px`;
    },
    hide() { tip.hidden = true; },
  };
}

/** Width available for an SVG inside `el` (CSS px). */
export const widthOf = (el, min = 280) => Math.max(min, Math.floor(el.clientWidth || el.getBoundingClientRect().width || 600));

/** Moving average over a numeric array (ignores nulls). */
export function rolling(values, n) {
  return values.map((_, i) => {
    const w = values.slice(Math.max(0, i - n + 1), i + 1).filter((v) => v != null);
    return w.length ? w.reduce((a, b) => a + b, 0) / w.length : null;
  });
}

/** Rolling median: robust to the odd stop-and-start "run" or mislabelled walk. */
export function rollingMedian(values, n) {
  return values.map((_, i) => {
    const w = values.slice(Math.max(0, i - n + 1), i + 1).filter((v) => v != null).sort((a, b) => a - b);
    if (!w.length) return null;
    const m = w.length >> 1;
    return w.length % 2 ? w[m] : (w[m - 1] + w[m]) / 2;
  });
}

/** Interpolate a colour ramp of [t, [r,g,b]] stops (0..1, components 0..1). */
export function rampColor(stops, t) {
  t = Math.min(1, Math.max(0, t));
  for (let i = 1; i < stops.length; i++) {
    if (t <= stops[i][0]) {
      const [t0, a] = stops[i - 1], [t1, b] = stops[i];
      const f = (t - t0) / (t1 - t0 || 1);
      return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
    }
  }
  return stops[stops.length - 1][1];
}
export const hex = (h) => [parseInt(h.slice(1, 3), 16) / 255, parseInt(h.slice(3, 5), 16) / 255, parseInt(h.slice(5, 7), 16) / 255];
export const css = ([r, g, b]) => `rgb(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)})`;
