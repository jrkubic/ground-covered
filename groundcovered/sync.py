"""Incremental Strava sync into the neutral schema.

This module and ``strava.py``/``auth.py`` are the only places that know Strava's shapes.
"""
from __future__ import annotations

import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from . import analysis, db
from .sports import CATEGORIES, category_of
from .geo import decode_polyline
from .strava import RateLimitExhausted, RateLimitWindow, StravaClient

SOURCE = "strava"
RECHECK_DAYS = 14
STREAM_WORKERS = 4   # parallel stream downloads; the client shares one rate-limit budget
REGION_EVERY = 25    # recluster regions this often while routes arrive

STREAM_KINDS = {
    "time": "time", "latlng": "latlng", "altitude": "altitude", "heartrate": "heartrate",
    "cadence": "cadence", "velocity_smooth": "velocity", "grade_smooth": "grade",
    "distance": "distance", "moving": "moving", "watts": "watts", "temp": "temp",
}


def parse_utc(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def _tz_name(raw: str | None) -> str | None:
    if not raw:
        return None
    m = re.match(r"\(GMT[^)]*\)\s*(.+)", raw)
    return m.group(1) if m else raw


def normalize_activity(a: dict) -> dict:
    """Map a Strava summary or detailed activity to an ``activities`` row."""
    sport = a.get("sport_type") or a.get("type") or ""
    place = ", ".join(p for p in (a.get("location_city"), a.get("location_state")) if p) or None
    m = a.get("map") or {}
    row = {
        "source": SOURCE,
        "source_id": str(a["id"]),
        "name": (a.get("name") or "").strip(),
        "sport": sport,
        "category": category_of(sport),
        "start_utc": a["start_date"],
        "start_local": a.get("start_date_local", a["start_date"]).rstrip("Z"),
        "timezone": _tz_name(a.get("timezone")),
        "location": place,
        "distance_m": float(a.get("distance") or 0),
        "moving_s": float(a.get("moving_time") or 0),
        "elapsed_s": float(a.get("elapsed_time") or 0),
        "elev_gain_m": float(a.get("total_elevation_gain") or 0),
        "avg_speed": a.get("average_speed"),
        "max_speed": a.get("max_speed"),
        "avg_hr": a.get("average_heartrate"),
        "max_hr": a.get("max_heartrate"),
        "avg_cadence": a.get("average_cadence"),
        "gear_id": a.get("gear_id"),
        "polyline": m.get("polyline") or m.get("summary_polyline") or None,
        "suspect": int(analysis.is_suspect(sport, a.get("average_speed"), a.get("max_speed"))),
    }
    if "description" in a:
        row["description"] = (a.get("description") or "").strip()
    return row


def apply_detail(conn: sqlite3.Connection, detail: dict) -> int:
    """Store a detailed activity (description, gear, full polyline) over its summary."""
    row = normalize_activity(detail)
    row.update(has_detail=1, raw_json=json.dumps(detail, separators=(",", ":")),
               synced_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return db.upsert_activity(conn, row)


def ingest_streams(conn: sqlite3.Connection, row, streams: dict[str, list]) -> None:
    """Store an activity's streams and compute its best efforts. Needs only the summary row."""
    aid = row["id"]
    for key, values in streams.items():
        kind = STREAM_KINDS.get(key)
        if kind and values:
            db.put_stream(conn, aid, kind, values)
    has = int(bool(streams.get("latlng") or streams.get("time")))
    with conn:
        conn.execute("UPDATE activities SET has_streams = ?, streams_checked = 1 WHERE id = ?", (has, aid))
    efforts = []
    cat = CATEGORIES[row["category"]]
    # Efforts come from GPS only: a treadmill footpod's distance is a guess, not a record.
    if not row["suspect"] and cat["efforts"] and streams.get("time") and streams.get("distance") and streams.get("latlng"):
        efforts = analysis.best_efforts(streams["time"], streams["distance"], cat["efforts"], cat["max_speed"])
    db.put_best_efforts(conn, aid, efforts)


def ingest(conn: sqlite3.Connection, detail: dict, streams: dict[str, list]) -> int:
    """Store a detailed activity and its streams; compute best efforts."""
    aid = apply_detail(conn, detail)
    ingest_streams(conn, db.get_activity(conn, aid), streams)
    return aid


def activity_points(conn: sqlite3.Connection, row) -> np.ndarray | None:
    """(n, 2) lat/lon for an activity: full GPS stream if synced, else the summary polyline."""
    if row["has_streams"]:
        s = db.get_streams(conn, row["id"], ["latlng"]).get("latlng")
        if s is not None and len(s):
            return np.asarray(s, dtype=float).reshape(-1, 2)
    if row["polyline"]:
        pts = decode_polyline(row["polyline"])
        if pts:
            return np.asarray(pts, dtype=float)
    return None


def assign_regions(conn: sqlite3.Connection) -> list[dict]:
    """Recluster activities into regions, keeping ids stable for nearby clusters."""
    acts = []
    for row in conn.execute("SELECT * FROM activities WHERE suspect = 0 ORDER BY start_utc"):
        pts = activity_points(conn, row)
        if pts is None:
            continue
        s, w = pts.min(axis=0)
        n, e = pts.max(axis=0)
        acts.append({"id": row["id"], "lat": float(pts[:, 0].mean()), "lon": float(pts[:, 1].mean()),
                     "bbox": [float(s), float(w), float(n), float(e)], "location": row["location"]})
    clusters = analysis.cluster_regions(acts)
    existing = [dict(r) for r in conn.execute("SELECT * FROM regions")]
    used: set[int] = set()
    with conn:
        conn.execute("UPDATE activities SET region_id = NULL")
        for c in clusters:
            match = next((r for r in existing if r["id"] not in used and
                          analysis._km(r["center_lat"], r["center_lon"], *c["center"]) < 5), None)
            values = (c["name"], *c["bbox"], *c["center"], len(c["activity_ids"]))
            if match:
                rid = match["id"]
                conn.execute("UPDATE regions SET name=?, south=?, west=?, north=?, east=?, center_lat=?, "
                             "center_lon=?, activity_count=? WHERE id=?", (*values, rid))
            else:
                rid = conn.execute("INSERT INTO regions (name, south, west, north, east, center_lat, "
                                   "center_lon, activity_count) VALUES (?,?,?,?,?,?,?,?)", values).lastrowid
            used.add(rid)
            c["id"] = rid
            conn.executemany("UPDATE activities SET region_id = ? WHERE id = ?",
                             [(rid, aid) for aid in c["activity_ids"]])
        for r in existing:
            if r["id"] not in used:
                conn.execute("DELETE FROM regions WHERE id = ?", (r["id"],))
    return clusters


def resume_message(wait_s: float, now: datetime | None = None) -> str:
    """Human text for a rate-limit pause, e.g. 'Paused for Strava's rate limit until 3:45 PM'."""
    from datetime import timedelta
    at = (now or datetime.now()) + timedelta(seconds=wait_s)
    return f"Paused for Strava's rate limit until {at.strftime('%I:%M %p').lstrip('0')}"


def summary_message(result: dict) -> str:
    parts = [f"{result['streams']} new route{'s' * (result['streams'] != 1)}"]
    if result["detailed"]:
        parts.append(f"{result['detailed']} description{'s' * (result['detailed'] != 1)}")
    msg = "Synced " + " and ".join(parts) + "."
    if result["stopped"]:
        msg = f"{result['stopped']} {result['remaining']} routes left."
    elif result["details_pending"]:
        msg += f" {result['details_pending']} descriptions come on later syncs, or when you open the activity."
    return msg


def run_sync(conn: sqlite3.Connection, client: StravaClient, *, full: bool = False, details: bool = True,
             progress: Callable[..., None] = lambda msg, frac=None: None) -> dict:
    """Bring the local copy up to date with as few Strava requests as possible.

    1. List activities: one request per 200. Summaries alone fill the map, log and trends,
       so regions are assigned straight away.
    2. Download GPS streams, newest first, a few at a time: one request per outdoor activity.
    3. Fetch details (descriptions) with whatever is left of the current 15-minute budget,
       never waiting for the rate limit. Anything missed comes on a later sync, or on demand
       when the activity is opened.

    Safe to interrupt at any point; the next run picks up where this one stopped.
    """
    result = {"listed": 0, "streams": 0, "detailed": 0, "deleted": 0, "remaining": 0,
              "details_pending": 0, "duplicates": 0, "stopped": None}
    try:
        creds = db.load_credentials(conn) or {}
        if not creds.get("units"):
            athlete = client.get_athlete()
            units = "imperial" if athlete.get("measurement_preference") == "feet" else "metric"
            name = " ".join(p for p in (athlete.get("firstname"), athlete.get("lastname")) if p) or None
            db.save_credentials(conn, {"units": units, "athlete_name": name or creds.get("athlete_name")})

        after = None
        if not full:
            newest = conn.execute("SELECT MAX(start_utc) FROM activities WHERE source = ?", (SOURCE,)).fetchone()[0]
            if newest:
                after = parse_utc(newest) - RECHECK_DAYS * 86400
        progress("Listing activities…", 0.0)
        seen = set()
        for summary in client.iter_activities(after=after):
            row = normalize_activity(summary)
            seen.add(row["source_id"])
            if (not db.find_activity(conn, SOURCE, row["source_id"])
                    and db.find_overlap(conn, row["start_utc"], row["category"], exclude_source=SOURCE)):
                result["duplicates"] += 1  # already imported from a file: keep one copy
                continue
            db.upsert_activity(conn, row)
        result["listed"] = len(seen)

        if full:
            local = {r[0]: r[1] for r in conn.execute(
                "SELECT source_id, id FROM activities WHERE source = ?", (SOURCE,))}
            for source_id, aid in local.items():
                if source_id not in seen:
                    db.delete_activity(conn, aid)
                    result["deleted"] += 1

        # Activities without a route (strength, treadmill, manual entries) have no streams to fetch.
        with conn:
            conn.execute("UPDATE activities SET streams_checked = 1 WHERE source = ? AND streams_checked = 0 "
                         "AND (polyline IS NULL OR polyline = '')", (SOURCE,))
        assign_regions(conn)

        pending = conn.execute("SELECT * FROM activities WHERE source = ? AND streams_checked = 0 "
                               "ORDER BY start_utc DESC", (SOURCE,)).fetchall()
        if pending:
            n = len(pending)
            progress(f"Downloading routes 0/{n}", 0.0)
            pool = ThreadPoolExecutor(STREAM_WORKERS)
            try:
                futures = {pool.submit(client.get_streams, r["source_id"]): r for r in pending}
                for i, fut in enumerate(as_completed(futures), 1):
                    ingest_streams(conn, futures[fut], fut.result())
                    result["streams"] += 1
                    progress(f"Downloading routes {i}/{n}", i / n)
                    if i % REGION_EVERY == 0:
                        assign_regions(conn)
            finally:
                pool.shutdown(wait=True, cancel_futures=True)

        if details:
            todo = [r[0] for r in conn.execute("SELECT source_id FROM activities WHERE source = ? AND has_detail = 0 "
                                               "ORDER BY start_utc DESC", (SOURCE,))]
            client.wait = False  # descriptions never hold a sync up
            try:
                for i, source_id in enumerate(todo, 1):
                    progress(f"Fetching descriptions {i}/{len(todo)}", i / len(todo))
                    apply_detail(conn, client.get_activity(source_id))
                    result["detailed"] += 1
            except RateLimitWindow:
                pass
            finally:
                client.wait = True
    except RateLimitExhausted as exc:
        result["stopped"] = str(exc)
    finally:
        result["remaining"] = conn.execute(
            "SELECT COUNT(*) FROM activities WHERE source = ? AND streams_checked = 0", (SOURCE,)).fetchone()[0]
        result["details_pending"] = conn.execute(
            "SELECT COUNT(*) FROM activities WHERE source = ? AND has_detail = 0", (SOURCE,)).fetchone()[0]
        assign_regions(conn)
        db.set_state(conn, "last_sync", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return result
