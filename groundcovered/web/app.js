// App shell: hash router, sync status, units.
import { api } from "./lib/api.js";
import { units, esc } from "./lib/units.js";
import { getStage } from "./lib/scene.js";
import { cats } from "./lib/sports.js";

const views = {
  map: () => import("./views/map.js"),
  activity: () => import("./views/activity.js"),
  log: () => import("./views/log.js"),
  trends: () => import("./views/trends.js"),
  bests: () => import("./views/bests.js"),
  connect: () => import("./views/connect.js"),
  import: () => import("./views/connect.js"),
};
const STAGE_VIEWS = new Set(["map", "activity"]);

const viewEl = document.getElementById("view");
const syncText = document.getElementById("syncText");
const syncBtn = document.getElementById("syncBtn");
const addBtn = document.getElementById("addBtn");
const newData = document.getElementById("newData");
let shownCounts = null; // what the current view was drawn with, to offer fresh data mid-sync
let cleanup = null;
let status = null;
let navToken = 0;

// Handle for debugging and scripted screenshots (camera moves, etc.).
window.gc = { getStage, api, cats };

export const app = {
  get status() { return status; },
  go(hash) { location.hash = hash; },
  /** Re-read status (units, counts); with ``reload``, drop cached data so views see new activities. */
  async refresh(reload = false) {
    await refreshStatus();
    if (reload) { api.clear(); await cats.load(); shownCounts = { ...status.counts }; renderStatus(); }
  },
};

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "") || "map";
  const [path, query = ""] = raw.split("?");
  const [name, ...rest] = path.split("/");
  return { name: views[name] ? name : "map", args: rest, params: Object.fromEntries(new URLSearchParams(query)) };
}

async function route() {
  const token = ++navToken;
  let { name, args, params } = parseHash();
  if (!status?.connected && !status?.counts?.activities && name !== "connect" && name !== "import") name = "connect";
  addBtn.setAttribute("aria-current", name === "connect" || name === "import" ? "page" : "false");
  document.querySelectorAll(".tabs a").forEach((a) =>
    a.dataset.view === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  if (cleanup) { try { cleanup(); } catch (e) { console.error(e); } cleanup = null; }
  const staged = STAGE_VIEWS.has(name);
  const stage = staged ? getStage() : null;
  if (!staged && document.getElementById("stage")) document.getElementById("stage").hidden = true;
  viewEl.className = staged ? "overlay" : "";
  viewEl.replaceChildren();
  const mod = await views[name]();
  if (token !== navToken) return;
  if (stage) stage.show(true);
  window.scrollTo(0, 0);
  try {
    shownCounts = status ? { ...status.counts } : null;
    renderStatus();
    cleanup = (await mod.mount(viewEl, { args, params, stage, status, app })) || null;
  } catch (err) {
    console.error(err);
    viewEl.innerHTML = `<div class="page"><div class="empty">Something went wrong loading this view: ${esc(err.message)}</div></div>`;
  }
}

function renderStatus() {
  if (!status) return;
  const s = status.sync || {};
  const im = status.import || {};
  if (im.status === "running") syncText.textContent = im.message || "Importing…";
  else if (s.status === "running") syncText.textContent = s.message || "Syncing…";
  else if (s.status === "error") syncText.textContent = `Sync failed: ${s.message}`;
  else if (status.demo) syncText.textContent = `Demo data · ${status.counts.activities} made-up activities`;
  else if (status.last_sync) syncText.textContent = `${status.counts.activities} activities · synced ${new Date(status.last_sync).toLocaleDateString("en-US", { month: "short", day: "numeric" })}`;
  else syncText.textContent = status.counts.activities ? `${status.counts.activities} activities` : "";
  syncBtn.hidden = !status.connected;
  syncBtn.disabled = s.status === "running" || im.status === "running" || !status.has_strava_app;
  syncBtn.title = !status.has_strava_app ? "Run `groundcovered setup` to add your Strava app" : "Download new activities from Strava";
  syncBtn.textContent = s.status === "running" ? "Syncing…" : "Sync";
  // While a first sync runs, routes keep arriving: offer them without waiting for the end.
  const fresh = shownCounts ? (status.counts.with_streams - shownCounts.with_streams) + (status.counts.activities - shownCounts.activities) : 0;
  newData.hidden = !(s.status === "running" && fresh > 0);
  newData.textContent = `Show ${fresh} new`;
}

newData.addEventListener("click", async () => {
  api.clear();
  await cats.load();
  route();
});

async function refreshStatus() {
  const before = status?.sync?.status;
  status = await api.status();
  units.set(status.units);
  renderStatus();
  if (before === "running" && status.sync?.status !== "running") { api.clear(); await cats.load(); route(); }
  return status;
}

syncBtn.addEventListener("click", async () => {
  try { await api.sync(); } catch (e) { syncText.textContent = e.message; }
  refreshStatus();
});

setInterval(() => { if (status?.sync?.status === "running" || document.visibilityState === "visible") refreshStatus().catch(() => {}); }, 4000);
addEventListener("hashchange", route);
refreshStatus().then(() => cats.load()).then(route).catch((e) => {
  viewEl.innerHTML = `<div class="page"><div class="empty">Can't reach the Ground Covered server: ${esc(e.message)}</div></div>`;
});
