"""FastAPI app: the JSON API, the OAuth callback, and the static web app."""
from __future__ import annotations

import json
import re
import secrets
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Callable

import httpx
import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from . import analysis, auth, db, importer, places, sports, sync
from .config import Settings
from .geo import LocalFrame, simplify
from .strava import StravaClient

WEB_DIR = Path(__file__).parent / "web"
MAX_STREAM_POINTS = 4000
ROUTE_TOLERANCE_M = 2.0


def _downsample_index(n: int, limit: int) -> np.ndarray:
    if n <= limit:
        return np.arange(n)
    return np.unique(np.linspace(0, n - 1, limit).round().astype(int))


def _region_frame(region) -> LocalFrame:
    return LocalFrame((region["south"] + region["north"]) / 2, (region["west"] + region["east"]) / 2)


def _round(arr, nd=1):
    return np.round(np.asarray(arr, dtype=float), nd).tolist()


class Jobs:
    """Background work (sync, world builds) with progress the UI can poll."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state: dict[str, dict] = {}

    def get(self, key: str) -> dict:
        with self.lock:
            return dict(self.state.get(key, {"status": "idle"}))

    def set(self, key: str, **values) -> None:
        with self.lock:
            self.state.setdefault(key, {}).update(values)

    def start(self, key: str, fn: Callable[[Callable[..., None]], None]) -> bool:
        with self.lock:
            if self.state.get(key, {}).get("status") == "running":
                return False
            self.state[key] = {"status": "running", "message": "Starting…", "frac": 0.0}

        def report(message: str, frac: float | None = None) -> None:
            self.set(key, message=message, **({"frac": frac} if frac is not None else {}))

        def run():
            try:
                fn(report)
                self.set(key, status="done", frac=1.0)
            except Exception as exc:  # surfaced to the UI, not swallowed
                self.set(key, status="error", message=str(exc))

        threading.Thread(target=run, daemon=True).start()
        return True


def create_app(settings: Settings, *, http_factory: Callable[[], httpx.Client] = lambda: httpx.Client(),
               world_builder: Callable | None = None) -> FastAPI:
    app = FastAPI(title="Ground Covered", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    jobs = Jobs()
    oauth_states: set[str] = set()
    settings.home.mkdir(parents=True, exist_ok=True)
    db.open_db(settings.db_path).close()

    @contextmanager
    def conn():
        c = db.open_db(settings.db_path)
        try:
            yield c
        finally:
            c.close()

    def region_or_404(c, region_id: int):
        r = c.execute("SELECT * FROM regions WHERE id = ?", (region_id,)).fetchone()
        if not r:
            raise HTTPException(404, "No such region")
        return r

    # ---- status -----------------------------------------------------------------

    @app.get("/api/status")
    def status():
        with conn() as c:
            creds = db.load_credentials(c)
            counts = c.execute("SELECT COUNT(*), COALESCE(SUM(has_streams),0), COALESCE(SUM(suspect),0), "
                               "MIN(start_local), MAX(start_local) FROM activities").fetchone()
            return {
                "has_strava_app": settings.has_strava_app,
                "connected": bool(creds),
                "athlete": {"id": creds["athlete_id"], "name": creds["athlete_name"]} if creds else None,
                "units": db.get_state(c, "units") or (creds or {}).get("units") or "imperial",
                "counts": {"activities": counts[0], "with_streams": counts[1], "suspect": counts[2],
                           "regions": c.execute("SELECT COUNT(*) FROM regions").fetchone()[0]},
                "range": [counts[3], counts[4]],
                "last_sync": db.get_state(c, "last_sync"),
                "demo": c.execute("SELECT 1 FROM activities WHERE source = 'demo' LIMIT 1").fetchone() is not None,
                "sources": {r[0]: r[1] for r in c.execute("SELECT source, COUNT(*) FROM activities GROUP BY source")},
                "sync": jobs.get("sync"),
                "import": jobs.get("import"),
            }

    @app.put("/api/settings/units")
    def set_units(value: str):
        if value not in ("metric", "imperial"):
            raise HTTPException(400, "Units are metric or imperial.")
        with conn() as c:
            db.set_state(c, "units", value)
        return {"units": value}

    # ---- auth -------------------------------------------------------------------

    @app.get("/auth/login")
    def login():
        if not settings.has_strava_app:
            raise HTTPException(400, "Add your Strava app id and secret first: run `groundcovered setup`.")
        state = secrets.token_urlsafe(16)
        oauth_states.add(state)
        return RedirectResponse(auth.authorize_url(settings, state))

    @app.get("/auth/callback")
    def callback(code: str = "", state: str = "", scope: str = "", error: str = ""):
        if error:
            return RedirectResponse(f"/#/connect?error={error}")
        if state not in oauth_states:
            raise HTTPException(400, "Unknown OAuth state. Start again from /auth/login.")
        oauth_states.discard(state)
        if "activity:read" not in scope:
            return RedirectResponse("/#/connect?error=activity_scope_missing")
        with http_factory() as http, conn() as c:
            db.save_credentials(c, auth.exchange_code(http, settings, code, scope=scope))
        start_sync()
        return RedirectResponse("/#/map")

    # ---- sync -------------------------------------------------------------------

    def start_sync(full: bool = False) -> bool:
        def work(report):
            with http_factory() as http:
                c = db.open_db(settings.db_path)
                try:
                    last = {"msg": ""}

                    def progress(msg, frac=None):
                        last["msg"] = msg
                        report(msg, frac)

                    client = StravaClient(http, auth.TokenProvider(c, http, settings),
                                          on_wait=lambda s: report(f"{sync.resume_message(s)} · {last['msg']}"))
                    result = sync.run_sync(c, client, full=full, progress=progress)
                finally:
                    c.close()
            report(sync.summary_message(result))
        return jobs.start("sync", work)

    @app.post("/api/sync")
    def post_sync(full: bool = False):
        with conn() as c:
            if not db.load_credentials(c):
                raise HTTPException(400, "Connect Strava first.")
        if jobs.get("import").get("status") == "running":
            raise HTTPException(409, "An import is running; sync when it finishes.")
        started = start_sync(full)
        return JSONResponse(jobs.get("sync"), status_code=202 if started else 409)

    # ---- import files -----------------------------------------------------------
    # The browser uploads each file (or zip) into an inbox folder, then starts one import job
    # over the whole batch, so an export's index file and its activity files are read together.

    inbox = settings.home / "inbox"
    shutil.rmtree(inbox, ignore_errors=True)  # uploads left by an import that never started

    def batch_dir(batch: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", batch):
            raise HTTPException(400, "Bad batch id.")
        return inbox / batch

    @app.put("/api/import/files")
    async def upload_file(request: Request, batch: str, path: str):
        parts = [re.sub(r"[^\w.\- ()]", "_", p)[:150] for p in PurePosixPath(path.replace("\\", "/")).parts
                 if p not in ("", ".", "..", "/")]
        if not parts:
            raise HTTPException(400, "Missing file name.")
        dest = batch_dir(batch).joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        return {"path": "/".join(parts), "bytes": size}

    @app.post("/api/import")
    def start_import(batch: str, tz: str | None = None, label: str = "", keep_duplicates: bool = False):
        folder = batch_dir(batch)
        if not folder.exists():
            raise HTTPException(400, "Nothing was uploaded for this import.")
        if jobs.get("sync").get("status") == "running":
            raise HTTPException(409, "A Strava sync is running; import when it finishes.")

        def work(report):
            c = db.open_db(settings.db_path)
            try:
                result = importer.import_paths(c, [folder], tz=importer.valid_zone(tz), progress=report,
                                               label=label or "Files added in the browser",
                                               keep_duplicates=keep_duplicates)
                if result["imported"]:
                    report("Naming places…")
                    with http_factory() as http:
                        places.name_regions(c, http)
            finally:
                c.close()
                shutil.rmtree(folder, ignore_errors=True)
            jobs.set("import", result={**result, "errors": result["errors"][:50]})
            report(importer.summary_message(result))

        started = jobs.start("import", work)
        return JSONResponse(jobs.get("import"), status_code=202 if started else 409)

    @app.get("/api/imports")
    def imports():
        with conn() as c:
            return importer.list_imports(c)

    @app.delete("/api/imports/{import_id}")
    def remove_import(import_id: str):
        if jobs.get("import").get("status") == "running" or jobs.get("sync").get("status") == "running":
            raise HTTPException(409, "Wait for the running import or sync to finish.")
        with conn() as c:
            removed = importer.remove_import(c, import_id)
        if removed is None:
            raise HTTPException(404, "No such import.")
        return {"removed": removed}

    @app.get("/api/import/template.csv")
    def import_template():
        return Response(importer.CSV_TEMPLATE, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="groundcovered-activities.csv"'})

    # ---- activities -------------------------------------------------------------

    def activity_summary(r) -> dict:
        out = {k: r[k] for k in ("id", "source", "source_id", "name", "sport", "category", "start_local", "location",
                                 "distance_m", "moving_s", "elapsed_s", "elev_gain_m", "avg_speed",
                                 "max_speed", "avg_hr", "region_id", "suspect", "has_streams")}
        out["has_route"] = bool(r["polyline"])
        return out

    @app.get("/api/activities")
    def activities(region: int | None = None, sport: list[str] | None = Query(None),
                   category: list[str] | None = Query(None), limit: int = 5000):
        sql, params = "SELECT * FROM activities WHERE 1=1", []
        if region is not None:
            sql += " AND region_id = ?"; params.append(region)
        if sport:
            sql += f" AND sport IN ({','.join('?' * len(sport))})"; params += sport
        if category:
            sql += f" AND category IN ({','.join('?' * len(category))})"; params += category
        sql += " ORDER BY start_utc DESC LIMIT ?"; params.append(limit)
        with conn() as c:
            return [activity_summary(r) for r in c.execute(sql, params)]

    def fetch_detail(c, r) -> None:
        """Fetch one activity's description on demand; skipped quietly if Strava can't answer now."""
        if r["has_detail"] or r["source"] != "strava" or not settings.has_strava_app or not db.load_credentials(c):
            return
        try:
            with http_factory() as http:
                client = StravaClient(http, auth.TokenProvider(c, http, settings))
                client.wait = False
                sync.apply_detail(c, client.get_activity(r["source_id"]))
        except Exception:
            pass  # offline, rate-limited or revoked: the summary is still shown

    @app.get("/api/activities/{activity_id}")
    def activity(activity_id: int):
        with conn() as c:
            r = c.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()
            if not r:
                raise HTTPException(404, "No such activity")
            if not r["has_detail"]:
                fetch_detail(c, r)
                r = c.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()
            out = activity_summary(r) | {"description": r["description"], "max_hr": r["max_hr"],
                                         "avg_cadence": r["avg_cadence"], "timezone": r["timezone"]}
            out["best_efforts"] = [dict(e) for e in c.execute(
                "SELECT distance_m, label, elapsed_s, start_idx, end_idx FROM best_efforts "
                "WHERE activity_id = ? ORDER BY distance_m", (activity_id,))]
            nav = lambda op, order: c.execute(
                f"SELECT id FROM activities WHERE has_streams = 1 AND (region_id IS NOT NULL OR polyline IS NULL) "
                f"AND start_utc {op} ? ORDER BY start_utc {order} LIMIT 1",
                (r["start_utc"],)).fetchone()
            prev, nxt = nav("<", "DESC"), nav(">", "ASC")
            out["prev_id"], out["next_id"] = (prev[0] if prev else None), (nxt[0] if nxt else None)
            if r["source"] == "strava" and r["source_id"].isdigit():
                out["url"] = f"https://www.strava.com/activities/{r['source_id']}"
            try:
                raw = json.loads(r["raw_json"] or "{}")
            except ValueError:
                raw = {}
            if "format" in raw:  # imported: say which file it came from
                out["origin"] = raw.get("origin")
                out["extra"] = raw.get("extra") or {}
            return out

    @app.get("/api/activities/{activity_id}/streams")
    def streams(activity_id: int, max_points: int = MAX_STREAM_POINTS):
        with conn() as c:
            r = c.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()
            if not r:
                raise HTTPException(404, "No such activity")
            s = db.get_streams(c, activity_id)
            region = c.execute("SELECT * FROM regions WHERE id = ?", (r["region_id"],)).fetchone() if r["region_id"] else None
        if not s:
            return {"n": 0, "index": []}
        n = len(next(iter(s.values())))
        idx = _downsample_index(n, max(2, min(max_points, MAX_STREAM_POINTS)))
        out: dict = {"n": int(len(idx)), "original_n": int(n), "index": idx.tolist()}
        for kind, arr in s.items():
            if len(arr) != n:
                continue
            arr = arr[idx]
            if kind == "latlng":
                out["latlng"] = np.round(arr.astype(float), 6).tolist()
                if region:
                    x, y = _region_frame(region).to_xy(arr[:, 0], arr[:, 1])
                    out["xy"] = np.round(np.column_stack([x, y]), 1).ravel().tolist()
            elif kind == "moving":
                out[kind] = arr.astype(bool).tolist()
            else:
                out[kind] = _round(arr, 2)
        return out

    # ---- regions and heat-map routes --------------------------------------------

    def region_dict(r) -> dict:
        world = jobs.get(f"world:{r['id']}")
        cached = _world_cache(r["id"], r)
        return {"id": r["id"], "name": r["name"], "bbox": [r["south"], r["west"], r["north"], r["east"]],
                "center": [r["center_lat"], r["center_lon"]], "activity_count": r["activity_count"],
                "world": {"status": "ready" if cached else world.get("status", "idle"),
                          "message": world.get("message"), "frac": world.get("frac")}}

    @app.get("/api/regions")
    def regions():
        with conn() as c:
            return [region_dict(r) for r in c.execute("SELECT * FROM regions ORDER BY activity_count DESC")]

    @app.get("/api/regions/{region_id}/routes")
    def routes(region_id: int):
        with conn() as c:
            region = region_or_404(c, region_id)
            frame = _region_frame(region)
            rows = c.execute("SELECT * FROM activities WHERE region_id = ? ORDER BY start_utc", (region_id,)).fetchall()
            out = []
            for r in rows:
                pts = sync.activity_points(c, r)
                if pts is None or len(pts) < 2:
                    continue
                x, y = frame.to_xy(pts[:, 0], pts[:, 1])
                xy = simplify(np.column_stack([x, y]), ROUTE_TOLERANCE_M)
                out.append(activity_summary(r) | {"xy": np.round(xy, 1).ravel().tolist()})
        return {"region": region_dict(region), "center": [frame.lat0, frame.lon0], "routes": out}

    # ---- world ------------------------------------------------------------------

    def _world_dir(region_id: int) -> Path:
        return settings.world_dir / str(region_id)

    def _world_cache(region_id: int, region=None) -> dict | None:
        """The cached world, or None if missing or if the region's activities now reach past it."""
        from .world import load_cached_world
        cached = load_cached_world(_world_dir(region_id))
        if not cached:
            return None
        if region is None:
            with conn() as c:
                region = c.execute("SELECT * FROM regions WHERE id = ?", (region_id,)).fetchone()
        if region is not None and cached.get("bbox"):
            s, w, n, e = cached["bbox"]
            eps = 1e-7
            if (region["south"] < s - eps or region["west"] < w - eps or
                    region["north"] > n + eps or region["east"] > e + eps):
                return None  # new activities extend the region: rebuild
        return cached

    @app.get("/api/regions/{region_id}/world")
    def world(region_id: int):
        with conn() as c:
            region = region_or_404(c, region_id)
        cached = _world_cache(region_id, region)
        if cached:
            return cached
        spec = {"id": region["id"], "name": region["name"],
                "bbox": [region["south"], region["west"], region["north"], region["east"]]}

        def work(report):
            from .world import build_region_world
            builder = world_builder or build_region_world
            with httpx.Client(timeout=180, follow_redirects=True) as http:
                builder(spec, _world_dir(region_id), http=http, progress=lambda m, f: report(m, f))

        jobs.start(f"world:{region_id}", work)
        return JSONResponse(jobs.get(f"world:{region_id}"), status_code=202)

    @app.get("/api/regions/{region_id}/world/status")
    def world_status(region_id: int):
        if _world_cache(region_id):
            return {"status": "ready", "frac": 1.0}
        return jobs.get(f"world:{region_id}")

    @app.get("/api/regions/{region_id}/world/heightmap")
    def heightmap(region_id: int):
        path = _world_dir(region_id) / "heightmap.f32"
        if not path.exists():
            raise HTTPException(404, "World not built yet")
        return FileResponse(path, media_type="application/octet-stream")

    # ---- stats ------------------------------------------------------------------

    def stat_rows(c, sport=None, category=None):
        """Non-suspect activities, optionally narrowed to sports and/or categories."""
        sql, params = "SELECT * FROM activities WHERE suspect = 0", []
        if sport:
            sql += f" AND sport IN ({','.join('?' * len(sport))})"; params += sport
        if category:
            sql += f" AND category IN ({','.join('?' * len(category))})"; params += category
        return c.execute(sql + " ORDER BY start_utc", params).fetchall()

    @app.get("/api/categories")
    def categories():
        """Activity categories (how each is measured and drawn) with this athlete's counts."""
        with conn() as c:
            counts = {r["category"]: dict(r) for r in c.execute(
                "SELECT category, COUNT(*) AS count, COALESCE(SUM(has_streams), 0) AS with_streams, "
                "COALESCE(SUM(distance_m), 0) AS distance_m, COALESCE(SUM(moving_s), 0) AS moving_s "
                "FROM activities WHERE suspect = 0 GROUP BY category")}
        empty = {"count": 0, "with_streams": 0, "distance_m": 0, "moving_s": 0}
        return [cat | {k: v for k, v in counts.get(cat["key"], empty).items() if k != "category"}
                for cat in sports.public()]

    @app.get("/api/stats/weekly")
    def weekly(sport: list[str] | None = Query(None), category: list[str] | None = Query(None),
               today: str | None = None):
        with conn() as c:
            rows = [dict(r) for r in stat_rows(c, sport, category)]
        days: dict[str, dict] = {}
        for r in rows:
            d = days.setdefault(r["start_local"][:10], {"distance_m": 0.0, "moving_s": 0.0, "count": 0})
            d["distance_m"] += r["distance_m"]
            d["moving_s"] += r["moving_s"]
            d["count"] += 1
        day_list = [date.fromisoformat(d) for d in days]
        ref = date.fromisoformat(today) if today else date.today()
        return {
            "weeks": analysis.weekly(rows),
            "days": [{"date": d, "distance_m": round(v["distance_m"], 1), "moving_s": v["moving_s"],
                      "count": v["count"]} for d, v in sorted(days.items())],
            "streaks": {"longest": analysis.longest_streak(day_list),
                        "current": analysis.current_streak(day_list, ref)},
            "totals": {"count": len(rows), "distance_m": sum(r["distance_m"] for r in rows),
                       "moving_s": sum(r["moving_s"] for r in rows),
                       "elev_gain_m": sum(r["elev_gain_m"] for r in rows)},
        }

    @app.get("/api/stats/trends")
    def trends(sport: list[str] | None = Query(None), category: list[str] | None = Query(None)):
        with conn() as c:
            rows = stat_rows(c, sport, category)
        return [{"id": r["id"], "name": r["name"], "sport": r["sport"], "category": r["category"],
                 "date": r["start_local"], "distance_m": r["distance_m"], "moving_s": r["moving_s"],
                 "avg_speed": r["avg_speed"],
                 "pace_s_per_km": round(r["moving_s"] / (r["distance_m"] / 1000), 1) if r["distance_m"] > 100 else None,
                 "avg_hr": r["avg_hr"], "elev_gain_m": r["elev_gain_m"]} for r in rows]

    @app.get("/api/bests")
    def bests(category: str = "run"):
        """Fastest effort per distance within one category (runs and rides use different distances)."""
        with conn() as c:
            rows = c.execute(
                "SELECT e.distance_m, e.label, e.elapsed_s, e.start_idx, e.end_idx, a.id AS activity_id, "
                "a.name, a.start_local FROM best_efforts e JOIN activities a ON a.id = e.activity_id "
                "WHERE a.suspect = 0 AND a.category = ? ORDER BY e.distance_m, a.start_utc", (category,)).fetchall()
        out: dict[float, dict] = {}
        for r in rows:
            b = out.setdefault(r["distance_m"], {"distance_m": r["distance_m"], "label": r["label"],
                                                 "efforts": [], "best": None})
            effort = {"activity_id": r["activity_id"], "name": r["name"], "date": r["start_local"],
                      "elapsed_s": r["elapsed_s"], "start_idx": r["start_idx"], "end_idx": r["end_idx"]}
            current = b["best"]["elapsed_s"] if b["best"] else float("inf")
            effort["pr"] = r["elapsed_s"] < current
            if effort["pr"]:
                b["best"] = effort
            b["efforts"].append(effort)
        for b in out.values():
            b["top"] = sorted(b["efforts"], key=lambda e: e["elapsed_s"])[:5]
        return list(out.values())

    # ---- web app ----------------------------------------------------------------

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
