# Ground Covered App Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Ship a self-hosted app that syncs a person's Strava activities over OAuth into SQLite and serves five views (3D heat map, 3D activity, log, trends, bests) on an accurate open-data 3D world.

**Architecture:** Python package `groundcovered` (FastAPI + SQLite + httpx + numpy) with a provider-neutral schema; Strava lives only in `auth.py`/`strava.py`/`sync.py`. A `world/` subpackage builds and caches per-region terrain, roads, buildings and landmarks. A plain-JS single page (three.js vendored) renders the views from the JSON API.

**Tech Stack:** Python 3.11+, FastAPI, uvicorn, httpx, numpy, Pillow, SQLite; three.js r160 (ES modules, vendored); pytest; Playwright (screenshots only).

Design: `docs/plans/2026-12-01-groundcovered-app-design.md`.

---

## Shared conventions (read first)

- All internal units SI. Times: `start_utc` ISO-8601 `Z`, `start_local` naive ISO.
- Home dir: `$GROUNDCOVERED_HOME` or `~/.groundcovered`. Layout: `.env`, `groundcovered.db`, `world/<region_id>/`.
- Local projection (`geo.LocalFrame(lat0, lon0)`): `x = (lon-lon0)*111320*cos(lat0)`, `y = (lat-lat0)*110574`; metres, x east, y north. Three.js world: `X = x`, `Z = -y`, `Y = elevation - region.base_elev`.
- Streams stored as `zlib(np.asarray(values, dtype).tobytes())`; latlng stored as float64 shape (n,2).
- Tests never touch the network: HTTP via `httpx.MockTransport`; world tests use tiny synthetic rasters/JSON.
- Run all tests: `python -m pytest -q`.

## Task 1: Package skeleton

**Files:** Create `pyproject.toml`, `groundcovered/__init__.py`, `groundcovered/config.py`, `tests/conftest.py`, `tests/test_config.py`.

- `pyproject.toml`: name `groundcovered`, deps fastapi, uvicorn, httpx, numpy, pillow; extras `dev = [pytest, playwright]`; script `groundcovered = groundcovered.cli:main`; package data `groundcovered/web/**`.
- `config.Settings` dataclass: `home: Path`, `client_id`, `client_secret`, `port=8000`; `load_settings()` reads env then `home/.env`; `save_env(home, **kv)`.
- Test: `load_settings` honours `GROUNDCOVERED_HOME` and `.env` values; env vars override file.
- Commit: `chore: package skeleton and settings`.

## Task 2: Geo utilities

**Files:** `groundcovered/geo.py`, `tests/test_geo.py`.

- `decode_polyline(s) -> list[(lat,lon)]`, `encode_polyline(pts)`, `LocalFrame(lat0,lon0).to_xy(lat,lon) / to_latlon(x,y)` (numpy-vectorised), `simplify(xy, tol)` (Douglas–Peucker, iterative), `haversine_m`.
- Tests: Google's reference polyline `_p~iF~ps|U_ulLnnqC_mqNvxq`@` ↔ `[(38.5,-120.2),(40.7,-120.95),(43.252,-126.453)]`; LocalFrame round-trip < 1 mm at 10 km; 1° lat ≈ 110.57 km; simplify keeps endpoints, drops collinear points.
- Commit: `feat: geo utilities`.

## Task 3: Database

**Files:** `groundcovered/db.py`, `tests/test_db.py`.

- `connect(path) -> sqlite3.Connection` (row factory, WAL, foreign keys), `migrate(conn)` using `PRAGMA user_version` (v1 creates the tables in the design doc).
- `upsert_activity(conn, row: dict) -> int` keyed on (source, source_id); `put_stream(conn, activity_id, kind, values)`; `get_streams(conn, activity_id, kinds=None) -> dict[str, np.ndarray]`; `put_best_efforts`, `set_state/get_state`, `save_credentials/load_credentials`.
- Tests: migrate idempotent; upsert updates not duplicates; stream round-trip for float, int, bool and latlng; credentials round-trip.
- Commit: `feat: sqlite schema and data access`.

## Task 4: Strava client + OAuth

**Files:** `groundcovered/strava.py`, `groundcovered/auth.py`, `tests/test_strava.py`, `tests/test_auth.py`.

- `auth.authorize_url(client_id, redirect_uri, state)` → `https://www.strava.com/oauth/authorize?...&response_type=code&approval_prompt=auto&scope=read,activity:read_all,profile:read_all`.
- `auth.exchange_code(http, settings, code)` / `auth.refresh(http, settings, creds)` → POST `https://www.strava.com/oauth/token`; returns `Credentials(access_token, refresh_token, expires_at, athlete_id, scope)`.
- `auth.ensure_fresh(conn, http, settings)` refreshes when `expires_at - now < 300`, persists.
- `strava.StravaClient(http, token_getter, sleeper=time.sleep, clock=time.time)`: `list_activities(after, page, per_page=200)`, `get_activity(id)`, `get_streams(id)` (keys `time,latlng,altitude,heartrate,cadence,velocity_smooth,grade_smooth,distance,moving`, `key_by_type=true`), `get_athlete()`. Parses `X-RateLimit-Limit`/`X-RateLimit-Usage` ("15min,daily"; newer `X-ReadRateLimit-*` preferred when present). Before each call: if 15-min usage ≥ limit-2 sleep to next quarter hour; if daily ≥ limit-2 raise `RateLimitExhausted`. On 429 → same handling, retry once.
- Tests: authorize URL params; exchange/refresh posts the right form and parses; ensure_fresh only refreshes near expiry; client paginates, sends bearer token, sleeps when near 15-min limit (fake sleeper records seconds), raises on daily exhaustion, retries after 429.
- Commit: `feat: strava oauth and api client`.

## Task 5: Analysis

**Files:** `groundcovered/analysis.py`, `tests/test_analysis.py`.

- `best_efforts(time_s, dist_m, distances=STANDARD)` → list of `(distance_m, label, elapsed_s, start_idx, end_idx)` using a two-pointer window with linear interpolation at the start edge. STANDARD: 400 m, 1/2 mile, 1 km, 1 mile, 2 mile, 5 km, 10 km, 15 km, 10 mile, 20 km, half marathon, marathon.
- `is_suspect(sport, avg_speed, max_speed)`: run-like sports with avg > 6.7 or max > 12 m/s.
- `cluster_regions(activities, radius_km=20)` → regions with bbox/center/name (most common `location` or rounded coords).
- `weekly(rows, tz-naive start_local)` → ISO-week buckets (Monday start) with distance, moving time, count; zero-filled.
- Tests: constant-pace synthetic stream gives exact efforts; efforts longer than the activity omitted; suspect thresholds; two distant clusters; weekly zero-fill across a gap.
- Commit: `feat: analysis (best efforts, regions, weekly)`.

## Task 6: Sync

**Files:** `groundcovered/sync.py`, `tests/test_sync.py`, `tests/fixtures/strava/*.json`.

- `normalize_activity(summary_or_detail) -> dict` maps v3 fields (`id,name,description,sport_type,start_date,start_date_local,timezone,distance,moving_time,elapsed_time,total_elevation_gain,average_speed,max_speed,average_heartrate,max_heartrate,average_cadence,gear_id,map.summary_polyline|map.polyline,location_city/state`).
- `ingest(conn, detail, streams)` stores activity, streams, computes best efforts + suspect, marks `has_streams`.
- `run_sync(conn, client, full=False, progress=print)`: list after newest `start_utc` minus 14 days; upsert summaries; fetch detail+streams for rows with `has_streams=0` (or detail missing); then `assign_regions(conn)`. `full=True` lists everything and deletes local Strava rows not returned. Stops cleanly on `RateLimitExhausted`, returning a summary dict.
- Tests: fresh sync stores N activities + streams + efforts; second sync makes no detail calls; full sync deletes vanished; rate-limit exhaustion mid-run leaves resumable state.
- Commit: `feat: incremental strava sync`.

## Task 7: World builder (parallel, background agent)

**Files:** `groundcovered/world/{__init__,terrain,osm,buildings,build}.py`, `tests/test_world_*.py`.

Interface used by the API:

```python
build_region_world(region: dict, cache_dir: Path, *, http: httpx.Client, progress=lambda msg, frac: None) -> dict
# region = {"id", "name", "bbox": [south, west, north, east]}
# writes cache_dir/heightmap.f32 (row-major, north row first) and cache_dir/world.json; returns world.json content
```

`world.json`:

```json
{"version": 1, "center": [lat, lon], "size_m": [w, h],
 "terrain": {"grid": [nx, ny], "spacing_m": s, "min": m, "max": M, "source": "3dep|terrarium"},
 "roads": [{"cls": "major|minor|service|path|track", "w": metres, "pts": [x0,y0,x1,y1,...]}],
 "water": [[x,y,...]], "waterways": [{"w":m,"pts":[...]}], "green": [[x,y,...]],
 "buildings": [{"pts": [x,y,...], "holes": [[...]], "h": metres, "src": "osm|levels|ms|default", "base": elev}],
 "landmarks": [{"name": "...", "kind": "park|school|track|water|place|amenity|...", "x": x, "y": y, "rank": 0-3}],
 "stats": {"buildings": n, "measured": n, "estimated": n}}
```

Coordinates are LocalFrame metres around `center`. Elevations absolute metres. 3DEP via `https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage` (float32 TIFF, `bboxSR=4326`, `imageSR=4326`); Terrarium fallback `https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png`. Overpass mirrors with backoff and a User-Agent. Microsoft heights from `dataset-links.csv` quadkey-9 files (cache gz on disk under `cache_dir/../_ms/`), matched by centroid-in-footprint within the region. Tests use mocked transports and tiny fixtures.

Commit: `feat: world builder (3DEP terrain, OSM, building heights)`.

## Task 8: API

**Files:** `groundcovered/api.py`, `tests/test_api.py`.

- `create_app(settings, conn_factory, http_factory) -> FastAPI` with endpoints from the design doc. Routes for heat map return per-activity simplified local-metre polylines from streams (fallback summary polyline), plus `tn` time, sport, distance, name. Units from credentials (`imperial|metric`, default imperial).
- World endpoint builds synchronously on first call with a lock, caches; `/world/status` reports progress.
- Static files: `groundcovered/web` mounted at `/`.
- Tests with TestClient + seeded temp DB: status shape; activity list filters; streams downsampling ≤ 4000; weekly; bests; auth/login redirect contains client id; callback stores credentials (mocked exchange).
- Commit: `feat: json api`.

## Task 9: CLI

**Files:** `groundcovered/cli.py`, `tests/test_cli.py`.

- `setup`: explains https://www.strava.com/settings/api registration (callback domain `localhost`), prompts for id/secret (or flags), writes `.env`, starts server and opens `/auth/login`.
- `sync [--full]`, `serve [--port]`, `world <region-id>`, `status`.
- Test: `setup --client-id X --client-secret Y --no-browser` writes `.env`; `status` prints counts.
- Commit: `feat: cli`.

## Task 10: Web app

**Files:** `groundcovered/web/index.html`, `app.css`, `app.js`, `lib/{api,units,scene,world,routes,runner,chart,labels}.js`, `views/{map,activity,log,trends,bests}.js`, `vendor/three/*`.

- Shell: top nav (Map · Activity · Log · Trends · Bests), sync button + status, hash router.
- `lib/world.js`: chunked terrain mesh from heightmap; draped road ribbons; extruded buildings (merged geometry, lit, base at `base`); water/green fills; vertical exaggeration uniform.
- `lib/routes.js`: screen-space line shader from the current page (DoubleSide!), heat texture, replay cut; `lib/runner.js`: runner sprite + head position per route.
- `lib/labels.js`: DOM landmark labels, rank-ordered, overlap culling each frame (throttled).
- `views/activity.js`: colour by pace/grade/HR; SVG elevation+pace chart; hover ↔ runner position; play button.
- `views/log.js`, `trends.js`, `bests.js`: SVG charts following the dataviz skill.
- Manual check: `groundcovered serve`, open each view.
- Commit per view.

## Task 11: Real-data check, screenshots, docs, PR

- Load the author's data (via the Strava connector, converted to v3 shapes and fed through `sync.ingest`) into a local DB outside the repo; build that region's world.
- `scripts/screenshots.py` (Playwright, system Edge, GPU) → `docs/screenshots/*.png`.
- README rewrite: quick start, Strava app registration, CLI, API examples, SQL examples, architecture, credits.
- `python -m pytest -q` green; push branch; `gh pr create` with screenshots and follow-ups.
