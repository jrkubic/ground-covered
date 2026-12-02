# Ground Covered app — design

Date: 2026-12-01
Status: approved in conversation (sections 1–3); sections 4–7 written to the same decisions.

## Goal

Turn the one-off Strava 3D map into a self-hosted, open-source app: anyone clones it,
registers their own Strava API app, syncs their own activities into a local database,
and gets a dashboard of 3D maps and charts.

## Decisions

| Question | Decision |
|---|---|
| How data gets in | Strava OAuth + API sync (not file uploads) |
| Who runs it | Each person runs their own copy locally (`localhost`), with their own Strava API app |
| Analysis shape | Curated built-in views, no plugin system |
| Stack | Python (FastAPI, SQLite, httpx, numpy) + plain JS modules with three.js |
| v1 views | 3D heat map, 3D activity view, training log, trends, personal bests |
| World data | Open data, own renderer: USGS 3DEP elevation, OSM, Microsoft building heights |
| Extras | True-scale world (1× default); runner marker at the head of a drawing path |

## 1. Architecture

```
groundcovered/
  cli.py        groundcovered setup | sync | serve | world
  config.py     home dir (~/.groundcovered or $GROUNDCOVERED_HOME), .env loading
  auth.py       Strava OAuth: authorize URL, code exchange, refresh
  strava.py     thin Strava API v3 client with rate-limit tracking
  sync.py       incremental sync + normalisation into the neutral schema
  db.py         SQLite schema, migrations (PRAGMA user_version), queries
  analysis.py   best efforts from streams, weekly volume, trends, regions, suspect flags
  geo.py        local metric projection, polyline codec, simplification
  world/        per-region world builder, cached on disk
    terrain.py    3DEP exportImage (float32 TIFF) → heightmap; Terrarium fallback
    osm.py        Overpass with mirror retry: roads, paths, water, green, buildings, landmarks
    buildings.py  height resolution: OSM height → levels → Microsoft ML heights → type default
    build.py      orchestrates, writes region bundle (JSON + binary heightmap)
  api.py        FastAPI app: JSON API + static web app
web/            index.html, app.js, views/*.js, lib/*.js, vendor/three (MIT)
tests/          pytest; HTTP mocked with httpx.MockTransport
```

Usage: `pip install -e .` → `groundcovered setup` (guided Strava app registration, writes
`~/.groundcovered/.env`, opens the browser to authorise) → `groundcovered sync` →
`groundcovered serve` (http://localhost:8000).

Only `auth.py`, `strava.py` and `sync.py` know about Strava. Everything downstream reads the
neutral tables, so another provider is a new sync module, not a rewrite.

## 2. Data model and sync

SQLite tables (SI units):

- `activities`: id, source, source_id, name, description, sport, start_utc, start_local,
  timezone, distance_m, moving_s, elapsed_s, elev_gain_m, avg_speed, max_speed, avg_hr,
  max_hr, avg_cadence, gear_id, polyline (summary), region_id, suspect, has_streams, raw_json,
  synced_at. Unique (source, source_id).
- `streams`: activity_id, kind, dtype, data (zlib-compressed numpy bytes). Kinds: time,
  latlng, altitude, heartrate, cadence, velocity, grade, distance, moving.
- `best_efforts`: activity_id, distance_m, label, elapsed_s, start_idx, end_idx — computed
  locally from streams, so it is provider-neutral and works for every synced run.
- `regions`: id, name, bbox, center, activity_count, world_version, world_status.
- `sync_state` (key/value) and `credentials` (tokens, expiry, scope, athlete id/units).

Sync:
1. Refresh the access token if it expires within 5 minutes. Scopes: `read,activity:read_all,profile:read_all`.
2. List `/athlete/activities` after the newest stored start, plus re-list the last 14 days.
3. For each activity missing detail: `/activities/{id}` and `/activities/{id}/streams`.
4. Read `X-RateLimit-Limit/Usage`; near the 15-minute limit sleep to the next window; near
   the daily limit stop cleanly. The next `sync` resumes.
5. Post-process: suspect flags (run avg > 6.7 m/s or max > 12 m/s), best efforts, regions.
6. `sync --full` reconciles deletions.

## 3. World builder

- Local tangent-plane projection per region, 1 unit = 1 m. Vertical 1× by default.
- Terrain: USGS 3DEP `exportImage` (bare earth, 1 m lidar where available, float32 TIFF read
  with Pillow), sampled at 2–4 m. Outside the US, or if 3DEP fails, AWS Terrarium tiles.
  Delivered as a binary Float32 heightmap; the client builds chunked meshes.
- Buildings: OSM ways/multipolygons extruded from min ground under the footprint. Height:
  OSM `height` → `building:levels` × 3.2 m → Microsoft Global ML footprint height (matched by
  centroid) → type default. Each building carries its height source; the region reports the
  measured/estimated split. Flat roofs in v1.
- Roads/paths: draped ribbons, width from class and `lanes`.
- Landmarks: named OSM features with priority; DOM labels with overlap culling.
- Cache: `~/.groundcovered/world/<region>/` with a version number; built on first open with
  progress; 3DEP failure → Terrarium + notice; Overpass busy → mirror retry; buildings missing
  → render without and say so.

## 4. API and views

JSON API (all GET unless noted):

| Endpoint | Purpose |
|---|---|
| `/api/status` | auth state, athlete, units, counts, last sync |
| `/api/activities?region=&sport=` | list with summaries |
| `/api/activities/{id}` | detail + best efforts |
| `/api/activities/{id}/streams` | streams (downsampled to ≤ 4000 points) |
| `/api/regions` / `/api/regions/{id}/routes` | regions; simplified routes for heat map |
| `/api/regions/{id}/world` (+ `/heightmap`) | world bundle; builds on first request |
| `/api/stats/weekly` | weekly distance/time/count |
| `/api/stats/trends` | per-activity pace, distance, HR, elevation series |
| `/api/bests` | best effort per distance + progression |
| `/auth/login`, `/auth/callback` | OAuth flow |
| `POST /api/sync` | trigger a sync from the UI |

Views (hash-routed single page):

1. **Map** — 3D world, heat-coloured routes, replay timeline, runner marker at the head of
   each drawing route, buildings and landmark labels, click a route for details.
2. **Activity** — one run on the world; route coloured by pace / grade / heart rate (when
   present); linked elevation + pace chart; scrubbing or playing moves the runner along the
   3D route.
3. **Log** — weekly distance bars + a year-style calendar of active days, streaks.
4. **Trends** — pace, distance and HR over time with rolling averages.
5. **Bests** — best time per standard distance, the activity it came from, and progression.

Visual language carries over from the current page (night relief, ember heat ramp, Big
Shoulders / IBM Plex). Units follow the athlete's Strava preference.

## 5. Errors

- No credentials → UI shows setup steps; CLI `setup` explains Strava app registration.
- Token refresh failure → prompt to re-authorise.
- Rate limit → sync pauses/stops with a clear message, resumable.
- Activity without GPS → listed, excluded from maps.
- World source failures → fallbacks above, surfaced in the UI.

## 6. Testing

- Unit: polyline codec, projection, best-effort sliding window, building height resolution,
  heightmap parsing, suspect flags, weekly bucketing.
- Sync: `httpx.MockTransport` fixtures in Strava v3 shapes — pagination, token refresh,
  rate-limit pause, idempotent re-sync.
- API: FastAPI TestClient against a temp database.
- UI: Playwright screenshots of each view (also used for the PR).

## 7. Out of scope for v1

Hosted multi-user service, other providers, gear view, lidar-surface building heights,
pitched roofs, Google photorealistic tiles, plugin system.
