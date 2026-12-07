// Thin JSON client for the local Ground Covered API.

const cache = new Map();

async function request(path, { method = "GET", cacheable = false } = {}) {
  if (cacheable && cache.has(path)) return cache.get(path);
  const p = fetch(path, { method, headers: { Accept: "application/json" } }).then(async (r) => {
    const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.arrayBuffer();
    if (!r.ok && r.status !== 202) {
      cache.delete(path);
      const msg = body?.detail || `Request failed (${r.status})`;
      throw Object.assign(new Error(msg), { status: r.status });
    }
    return { status: r.status, body };
  });
  if (cacheable) cache.set(path, p);
  return p;
}

const qs = (params = {}) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v == null) continue;
    (Array.isArray(v) ? v : [v]).forEach((x) => u.append(k, x));
  }
  const s = u.toString();
  return s ? `?${s}` : "";
};

export const api = {
  clear: () => cache.clear(),
  status: async () => (await request("/api/status")).body,
  categories: async () => (await request("/api/categories")).body,
  sync: async () => (await request("/api/sync", { method: "POST" })).body,
  setUnits: async (value) => (await request(`/api/settings/units${qs({ value })}`, { method: "PUT" })).body,
  startImport: async (batch, tz, { label = "", keepDuplicates = false } = {}) =>
    (await request(`/api/import${qs({ batch, tz: tz || null, label, keep_duplicates: keepDuplicates || null })}`, { method: "POST" })).body,
  imports: async () => (await request("/api/imports")).body,
  removeImport: async (id) => (await request(`/api/imports/${encodeURIComponent(id)}`, { method: "DELETE" })).body,
  async uploadFile(batch, path, file) {
    const r = await fetch(`/api/import/files${qs({ batch, path })}`, { method: "PUT", body: file });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `Upload failed (${r.status})`);
    return r.json();
  },
  regions: async () => (await request("/api/regions")).body,
  routes: async (id) => (await request(`/api/regions/${id}/routes`, { cacheable: true })).body,
  activities: async (params) => (await request(`/api/activities${qs(params)}`)).body,
  activity: async (id) => (await request(`/api/activities/${id}`, { cacheable: true })).body,
  streams: async (id) => (await request(`/api/activities/${id}/streams`, { cacheable: true })).body,
  weekly: async (params) => (await request(`/api/stats/weekly${qs(params)}`)).body,
  trends: async (params) => (await request(`/api/stats/trends${qs(params)}`)).body,
  bests: async (category = "run") => (await request(`/api/bests${qs({ category })}`)).body,

  /** Resolve the region's world, triggering a build and polling progress until ready. */
  async world(id, onProgress = () => {}) {
    let r = await request(`/api/regions/${id}/world`);
    while (r.status === 202) {
      await new Promise((res) => setTimeout(res, 900));
      const s = (await request(`/api/regions/${id}/world/status`)).body;
      onProgress(s);
      if (s.status === "error") throw new Error(s.message || "World build failed");
      if (s.status === "ready" || s.status === "done") r = await request(`/api/regions/${id}/world`);
    }
    const hm = await fetch(`/api/regions/${id}/world/heightmap`).then((x) => x.arrayBuffer());
    return { ...r.body, heights: new Float32Array(hm) };
  },
};
