// "Add your activities": import files (drop or pick: single files, folders, whole exports) and/or
// connect Strava. Also the first-run screen.
import { api } from "../lib/api.js";
import { esc } from "../lib/units.js";

const ERRORS = {
  access_denied: "Strava access was declined. Ground Covered needs it to read your activities.",
  activity_scope_missing: "Strava was connected without activity access. Tick “View data about your activities” when you approve.",
};

const SOURCES = [
  ["Garmin Connect", "Account → Data Management → Export Your Data. Drop the zip as it comes."],
  ["Strava archive", "Settings → My Account → Download or Delete Your Account → Request Your Archive. Keeps names, descriptions and gym sessions."],
  ["Apple Health", "Health app → your picture → Export All Health Data. Drop export.zip."],
  ["Coros, Suunto, Wahoo, Polar, Zwift, Google Fit…", "Any GPX, TCX or FIT activity files, one at a time or a folder of them."],
  ["Anything else", `A spreadsheet saved as CSV, one row per activity: date, sport, duration, distance… <a class="link" href="/api/import/template.csv">Download a template</a>.`],
];

const UPLOADS_AT_ONCE = 4;

export function mount(el, { status, params, app }) {
  const port = location.port || "8000";
  const err = params.error ? ERRORS[params.error] || params.error : "";
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  const has = status?.counts?.activities > 0;
  el.innerHTML = `
  <section class="connect">
    <header style="display:grid;gap:8px">
      <h1 style="font:800 44px/1 var(--display);text-transform:uppercase;margin:0">${has ? "Add" : "Add your"} <span style="color:var(--run)">activities</span></h1>
      <p style="color:var(--ink-2);margin:0">Bring your history in from files, from Strava, or both. Everything stays on this computer,
        and an activity that turns up from two places is kept once.</p>
    </header>
    ${err ? `<p class="note warn">${esc(err)}</p>` : ""}

    <div class="drop" id="drop" tabindex="-1">
      <b>Drop files, folders or a zip export here</b>
      <span class="note">GPX, TCX, FIT (also .gz) and CSV, or a whole export. Nothing is uploaded anywhere but this computer.</span>
      <span style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center">
        <label class="btn primary">Choose files<input type="file" id="pickFiles" multiple hidden
          accept=".gpx,.tcx,.fit,.csv,.zip,.gz,.xml"></label>
        <label class="btn">Choose a folder<input type="file" id="pickDir" webkitdirectory multiple hidden></label>
      </span>
      <div class="progress" id="prog" hidden><i></i></div>
      <span id="progText" class="note" aria-live="polite"></span>
    </div>
    <div id="result"></div>

    <ul class="sources">${SOURCES.map(([k, v]) => `<li><b>${esc(k)}</b><span>${v}</span></li>`).join("")}</ul>

    <div class="opts">
      <span class="note">Files that don't record a time zone are read as <b>${esc(tz || "this computer's time zone")}</b>.</span>
      <span class="seg" role="group" aria-label="Units"><button type="button" data-u="imperial">Miles</button><button type="button" data-u="metric">Kilometres</button></span>
      <label class="note check"><input type="checkbox" id="keepDup"> Keep activities even when one of the same kind starts within 2 minutes
        (two separate sessions back to back, not one recorded twice)</label>
    </div>

    <section id="history" class="history" hidden></section>

    <div class="or"><span>${status?.connected ? "Strava" : "or keep syncing from Strava"}</span></div>
    ${status?.connected ? `<p class="note">Connected to Strava${status.athlete?.name ? ` as ${esc(status.athlete.name)}` : ""}. New activities arrive with the Sync button.</p>`
      : status?.has_strava_app ? `
      <p>Your Strava app is set up. Approve access and your history starts downloading.</p>
      <p><a class="btn primary" href="/auth/login">Connect with Strava</a></p>` : `
      <ol>
        <li>Open <a class="link" href="https://www.strava.com/settings/api" target="_blank" rel="noopener">strava.com/settings/api</a> and create an app.
          Set <b>Authorization Callback Domain</b> to <code>localhost</code>.</li>
        <li>In a terminal, run <code>groundcovered setup</code> and paste the Client ID and Client Secret.</li>
        <li>Approve access in the browser window it opens. Then come back here.</li>
      </ol>
      <p class="note">Already have them? Put <code>STRAVA_CLIENT_ID</code> and <code>STRAVA_CLIENT_SECRET</code> in
        <code>~/.groundcovered/.env</code> and restart <code>groundcovered serve --port ${esc(port)}</code>.</p>`}
  </section>`;

  const $ = (s) => el.querySelector(s);
  const drop = $("#drop"), prog = $("#prog"), progText = $("#progText"), resultEl = $("#result");
  let busy = false;
  let alive = true;

  // ---- units
  const markUnits = (u) => el.querySelectorAll("[data-u]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.u === u)));
  markUnits(status?.units || "imperial");
  el.querySelectorAll("[data-u]").forEach((b) => b.addEventListener("click", async () => {
    markUnits(b.dataset.u);
    await api.setUnits(b.dataset.u);
    await app.refresh();
  }));

  // ---- choosing files
  const setProgress = (frac, text) => {
    prog.hidden = frac == null;
    if (frac != null) prog.firstElementChild.style.width = `${Math.round(frac * 100)}%`;
    progText.textContent = text || "";
  };
  $("#pickFiles").addEventListener("change", (e) => run([...e.target.files].map((f) => ({ file: f, path: f.name }))));
  $("#pickDir").addEventListener("change", (e) => run([...e.target.files].map((f) => ({ file: f, path: f.webkitRelativePath || f.name }))));
  for (const ev of ["dragenter", "dragover"]) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); });
  for (const ev of ["dragleave", "drop"]) drop.addEventListener(ev, () => drop.classList.remove("over"));
  drop.addEventListener("drop", async (e) => {
    e.preventDefault();
    const entries = [...e.dataTransfer.items].map((it) => it.webkitGetAsEntry?.()).filter(Boolean);
    const files = entries.length ? (await Promise.all(entries.map(readEntry))).flat()
      : [...e.dataTransfer.files].map((f) => ({ file: f, path: f.name }));
    run(files);
  });

  async function run(files) {
    if (busy || !files.length) return;
    busy = true;
    resultEl.innerHTML = "";
    const batch = Array.from(crypto.getRandomValues(new Uint8Array(10)), (b) => b.toString(16).padStart(2, "0")).join("");
    const total = files.reduce((s, f) => s + f.file.size, 0) || 1;
    let sent = 0, done = 0;
    try {
      setProgress(0, `Reading ${files.length} file${files.length === 1 ? "" : "s"}…`);
      const queue = files.slice();
      await Promise.all(Array.from({ length: Math.min(UPLOADS_AT_ONCE, queue.length) }, async () => {
        while (queue.length) {
          const f = queue.shift();
          await api.uploadFile(batch, f.path, f.file);
          sent += f.file.size;
          done += 1;
          setProgress(sent / total * 0.3, `Reading files ${done}/${files.length}`);
        }
      }));
      const tops = [...new Set(files.map((f) => f.path.split("/")[0]))];
      const label = tops.slice(0, 3).join(", ") + (tops.length > 3 ? ` and ${tops.length - 3} more` : "");
      let job = await api.startImport(batch, tz, { label, keepDuplicates: $("#keepDup").checked });
      while (alive && job.status === "running") {
        setProgress(0.3 + 0.7 * (job.frac || 0), job.message);
        await new Promise((r) => setTimeout(r, 600));
        job = (await api.status()).import;
      }
      setProgress(null);
      if (job.status === "error") throw new Error(job.message);
      showResult(job);
      await app.refresh(true);
      renderHistory();
    } catch (e) {
      setProgress(null);
      resultEl.innerHTML = `<p class="note warn">Import failed: ${esc(e.message)}</p>`;
    } finally {
      busy = false;
    }
  }

  function showResult(job) {
    const r = job.result || {};
    const errs = r.errors || [];
    resultEl.innerHTML = `
      <div class="result">
        <b>${esc(job.message || "Done.")}</b>
        ${r.ignored ? `<span class="note">${r.ignored} other file${r.ignored === 1 ? " wasn't an activity" : "s weren't activities"} (planned routes, photos, profile data…) and ${r.ignored === 1 ? "was" : "were"} skipped.</span>` : ""}
        ${errs.length ? `<details><summary class="note warn">${errs.length} couldn't be read</summary><ul class="errs">${errs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>` : ""}
        ${r.imported ? `<span style="display:flex;gap:8px;flex-wrap:wrap"><a class="btn primary" href="#/map">See them on the map</a><a class="btn" href="#/log">Open the log</a></span>` : ""}
      </div>`;
  }

  // ---- past imports, each removable
  async function renderHistory() {
    const host = $("#history");
    let list = [];
    try { list = await api.imports(); } catch { /* older server: no history */ }
    if (!alive) return;
    host.hidden = !list.length;
    host.innerHTML = `<span class="label">Past imports</span>
      <ul>${list.map((r) => `<li>
        <span><b>${esc(r.label || "Files")}</b><span class="note">${fmtWhen(r.created_at)} · ${r.activities} activit${r.activities === 1 ? "y" : "ies"} · ${r.files} file${r.files === 1 ? "" : "s"}</span></span>
        <button class="btn" type="button" data-remove="${esc(r.id)}" data-n="${r.activities}">Remove</button></li>`).join("")}</ul>`;
  }
  $("#history").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-remove]");
    if (!b || busy) return;
    const n = +b.dataset.n;
    if (!confirm(`Remove the ${n} activit${n === 1 ? "y" : "ies"} this import added? Files on your computer aren't touched; you can import them again.`)) return;
    b.disabled = true;
    try {
      const r = await api.removeImport(b.dataset.remove);
      resultEl.innerHTML = `<div class="result"><b>Removed ${r.removed} activit${r.removed === 1 ? "y" : "ies"}.</b></div>`;
      await app.refresh(true);
    } catch (err) {
      resultEl.innerHTML = `<p class="note warn">Couldn't remove it: ${esc(err.message)}</p>`;
    }
    renderHistory();
  });
  renderHistory();

  return () => { alive = false; };
}

function fmtWhen(iso) {
  return new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}

// Folder drops: walk the directory tree, keeping relative paths so exports stay recognisable.
async function readEntry(entry) {
  if (entry.isFile) {
    const file = await new Promise((res, rej) => entry.file(res, rej));
    return [{ file, path: entry.fullPath.replace(/^\//, "") }];
  }
  const reader = entry.createReader();
  const children = [];
  for (;;) {
    const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
    if (!batch.length) break;
    children.push(...batch);
  }
  return (await Promise.all(children.map(readEntry))).flat();
}
