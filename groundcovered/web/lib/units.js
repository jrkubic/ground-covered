// Formatting in the athlete's preferred units. Data arrives in SI.

const MI = 1609.344, FT = 0.3048;
let system = "imperial";

export const units = {
  set(s) { system = s === "metric" ? "metric" : "imperial"; },
  get imperial() { return system === "imperial"; },
  get dist() { return system === "imperial" ? "mi" : "km"; },
  get elev() { return system === "imperial" ? "ft" : "m"; },
  get pace() { return system === "imperial" ? "/mi" : "/km"; },
  get speed() { return system === "imperial" ? "mph" : "km/h"; },
  /** m/s -> mph or km/h */
  spd(mps) { return mps * (system === "imperial" ? 2.236936 : 3.6); },
  distPerUnit() { return system === "imperial" ? MI : 1000; },
  /** metres -> number in mi or km */
  d(m) { return m / this.distPerUnit(); },
  /** metres -> ft or m */
  e(m) { return system === "imperial" ? m / FT : m; },
  /** m/s -> seconds per mile or km */
  paceSec(speed) { return speed > 0.2 ? this.distPerUnit() / speed : null; },
};

export function fmtDist(m, digits = 2) {
  return `${units.d(m).toFixed(digits)} ${units.dist}`;
}
export function fmtElev(m) {
  return `${Math.round(units.e(m)).toLocaleString()} ${units.elev}`;
}
export function fmtDur(s) {
  if (s == null || !isFinite(s)) return "—";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`;
}
export function fmtPace(secPerUnit, withUnit = true) {
  if (secPerUnit == null || !isFinite(secPerUnit) || secPerUnit > 3600) return "—";
  return fmtDur(secPerUnit) + (withUnit ? ` ${units.pace}` : "");
}
export function fmtPaceFromSpeed(speed) { return fmtPace(units.paceSec(speed)); }
export function fmtSpeed(mps) { return mps > 0 ? `${units.spd(mps).toFixed(1)} ${units.speed}` : "—"; }
/** The natural "how fast" figure for a category: pace for foot, speed for rides, nothing for time-only. */
export function fmtRate(measure, mps) { return measure === "speed" ? fmtSpeed(mps) : measure === "pace" ? fmtPaceFromSpeed(mps) : "—"; }
export function fmtHours(s) { const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h}h ${m}m` : `${m}m`; }

export function parseLocal(s) {
  const [d, t = "00:00:00"] = s.split("T");
  const [y, mo, da] = d.split("-").map(Number);
  const [h, mi, se] = t.split(":").map(Number);
  return new Date(y, mo - 1, da, h, mi, se || 0);
}
export const fmtDate = (s) => parseLocal(s).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
export const fmtMonth = (s) => parseLocal(s).toLocaleDateString("en-US", { month: "short", year: "numeric" });
export const fmtLong = (s) => parseLocal(s).toLocaleString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const SPORT_COLOR = { Run: "var(--run)", TrailRun: "var(--run)", VirtualRun: "var(--run)", Walk: "var(--walk)", Hike: "var(--walk)" };
export const isRun = (sport) => sport === "Run" || sport === "TrailRun" || sport === "VirtualRun";
