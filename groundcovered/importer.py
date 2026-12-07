"""Import activities from files: single GPX/TCX/FIT/CSV files, folders, and whole exports
(Garmin, Strava, Apple Health, Google Takeout…) as zips, nested zips or unpacked folders.

Imported activities go through the same storage as synced ones (``sync.ingest_streams``), so
every view, best effort and 3D world works the same whatever the source. Each activity is kept
once: re-importing a file is a no-op, and an activity that starts within two minutes of one
already stored (same kind) is treated as the same activity, whichever source brought it first.
"""
from __future__ import annotations

import gzip
import json
import re
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Callable, Iterable, Iterator
from zoneinfo import ZoneInfo

import numpy as np

from . import analysis, db, sync
from .formats import (CSV_TEMPLATE, NotActivity, Parsed, digest, is_strava_export_table, parse_apple_workouts,
                      parse_csv, parse_fit, parse_garmin_summaries, parse_gpx, parse_strava_table, parse_tcx,
                      read_table)
from .geo import LocalFrame, encode_polyline, simplify
from .sports import category_of

SOURCE = "file"
EXTENSIONS = {".gpx", ".tcx", ".fit", ".csv"}
MOVING_MIN_SPEED = 0.5  # m/s; slower than this between two points counts as stopped
UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"

__all__ = ["import_paths", "import_items", "list_imports", "remove_import", "walk", "CSV_TEMPLATE"]


# ---------------------------------------------------------------- finding files

@dataclass
class Item:
    name: str                       # path as the user would recognise it, e.g. export.zip/activities/1.fit.gz
    read: Callable[[], bytes]
    open: Callable[[], IO[bytes]]   # the same bytes as a stream, for files too big to hold in memory

    @property
    def base(self) -> str:
        """File name without folders or a trailing .gz: what a Strava archive's Filename column means."""
        n = PurePosixPath(self.name.replace("\\", "/")).name
        return n[:-3] if n.lower().endswith(".gz") else n

    @property
    def ext(self) -> str:
        return PurePosixPath(self.base.lower()).suffix

    def data(self) -> bytes:
        raw = self.read()
        return gzip.decompress(raw) if self.name.lower().endswith(".gz") else raw

    def stream(self) -> IO[bytes]:
        return gzip.open(self.open()) if self.name.lower().endswith(".gz") else self.open()


def _zip_items(zf: zipfile.ZipFile, prefix: str) -> Iterator[Item]:
    for info in zf.infolist():
        if info.is_dir() or "__MACOSX/" in info.filename:
            continue
        name = f"{prefix}/{info.filename}"
        if info.filename.lower().endswith(".zip"):
            # Exports nest zips that can run to gigabytes: spill them to a temp file, not memory.
            spill = tempfile.SpooledTemporaryFile(max_size=64 * 2 ** 20)
            with zf.open(info) as src:
                shutil.copyfileobj(src, spill, 2 ** 20)
            spill.seek(0)
            try:
                yield from _zip_items(zipfile.ZipFile(spill), name)
            except zipfile.BadZipFile:
                continue
        else:
            yield Item(name, lambda zf=zf, info=info: zf.read(info), lambda zf=zf, info=info: zf.open(info))


def walk(paths: Iterable[Path | str]) -> Iterator[Item]:
    """Every file under ``paths``, looking inside zips (and zips in zips)."""
    for path in map(Path, paths):
        files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        root = path if path.is_dir() else path.parent
        for f in files:
            label = f.relative_to(root).as_posix() if path.is_dir() else f.name
            if f.suffix.lower() == ".zip":
                try:
                    yield from _zip_items(zipfile.ZipFile(f), label)
                    continue
                except zipfile.BadZipFile:
                    pass
            yield Item(label, f.read_bytes, lambda f=f: open(f, "rb"))


# ---------------------------------------------------------------- times and places

def _zone(tz: str | None):
    return ZoneInfo(tz) if tz else None


def valid_zone(tz: str | None) -> str | None:
    """``tz`` if it names a time zone this machine knows, else None (use the computer's own)."""
    try:
        return tz if tz and ZoneInfo(tz) else None
    except (ValueError, KeyError, OSError):  # ZoneInfoNotFoundError is a KeyError
        return None


def place_in_time(p: Parsed, tz: str | None) -> tuple[datetime, datetime]:
    """(start in UTC, start in local wall-clock time, naive).

    Local time comes from the file when it says (FIT, Apple Health), else from ``tz``,
    else from this computer's time zone, which is right for most people most of the time."""
    zone = _zone(tz)
    if p.start.tzinfo is None:  # a CSV date with no zone: it's already local
        local = p.start
        utc = (local.replace(tzinfo=zone) if zone else local.astimezone()).astimezone(timezone.utc)
        return utc, local
    utc = p.start.astimezone(timezone.utc)
    if p.local_offset_s is not None:
        local = (utc + timedelta(seconds=p.local_offset_s)).replace(tzinfo=None)
    else:
        local = utc.astimezone(zone).replace(tzinfo=None) if zone else utc.astimezone().replace(tzinfo=None)
    return utc, local


def _part_of_day(hour: int) -> str:
    return ("Night" if hour < 5 else "Morning" if hour < 11 else "Lunch" if hour < 14
            else "Afternoon" if hour < 18 else "Evening" if hour < 22 else "Night")


def default_name(sport: str, local: datetime) -> str:
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sport or "Activity")
    label = {"Weight Training": "Weight Training", "Virtual Ride": "Indoor Ride", "Virtual Run": "Indoor Run"}.get(label, label)
    return f"{_part_of_day(local.hour)} {label}"


# ---------------------------------------------------------------- tracks -> streams and totals

def _fill(a: np.ndarray | None) -> np.ndarray | None:
    """Interpolate over missing samples; None if there are none at all."""
    if a is None:
        return None
    ok = np.isfinite(a)
    if not ok.any():
        return None
    if ok.all():
        return a
    idx = np.arange(len(a))
    return np.interp(idx, idx[ok], a[ok])


def _haversine_steps(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    la, lo = np.radians(lat), np.radians(lon)
    dla, dlo = np.diff(la), np.diff(lo)
    h = np.sin(dla / 2) ** 2 + np.cos(la[:-1]) * np.cos(la[1:]) * np.sin(dlo / 2) ** 2
    return 2 * 6_371_008.8 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def _smooth(a: np.ndarray, n: int) -> np.ndarray:
    if len(a) < n:
        return a
    pad = np.pad(a, (n // 2, n - 1 - n // 2), mode="edge")
    return np.convolve(pad, np.ones(n) / n, "valid")


def elevation_gain(alt: np.ndarray, threshold: float = 2.0) -> float:
    """Total climb, ignoring wobbles smaller than ``threshold`` metres (barometer and GPS noise)."""
    alt = _smooth(alt, 5)
    gain, low = 0.0, alt[0]
    for a in alt:
        if a < low:
            low = a
        elif a - low >= threshold:
            gain += a - low
            low = a
    return float(gain)


def _ordered(p: Parsed, ok: np.ndarray) -> np.ndarray:
    """Indices of the samples where ``ok``, in time order, one per instant."""
    ok = ok & np.isfinite(p.t)
    order = np.argsort(p.t[ok], kind="stable")
    t = p.t[ok][order]
    keep = np.concatenate([[True], np.diff(t) > 0])
    return np.flatnonzero(ok)[order][keep]


def _motion(t: np.ndarray, dist: np.ndarray) -> dict:
    """Speed, moving flags and moving time from cumulative distance over time."""
    dt = np.diff(t)
    seg_speed = np.diff(dist) / np.maximum(dt, 1e-3)
    moving_seg = seg_speed >= MOVING_MIN_SPEED
    speed = np.concatenate([[seg_speed[0] if len(seg_speed) else 0.0], seg_speed])
    velocity = _smooth(speed, 5)
    return {"velocity": velocity, "moving": np.concatenate([[False], moving_seg]),
            "moving_s": float(dt[moving_seg].sum()), "max_speed": float(velocity.max()) if len(velocity) else None}


def _sensor_streams(p: Parsed, sel: np.ndarray, streams: dict, totals: dict) -> None:
    """Heart rate, cadence, power and temperature samples, plus their averages."""
    for key, arr in (("heartrate", p.hr), ("cadence", p.cad), ("watts", p.watts), ("temp", p.temp)):
        v = _fill(arr[sel]) if arr is not None else None
        if v is not None:
            streams[key] = v.round(1).tolist()
    hr = np.asarray(streams["heartrate"]) if "heartrate" in streams else None
    totals.update(avg_hr=float(np.mean(hr)) if hr is not None else None,
                  max_hr=float(np.max(hr)) if hr is not None else None,
                  avg_cadence=float(np.mean(streams["cadence"])) if "cadence" in streams else None)


def track_streams(p: Parsed) -> tuple[dict[str, list], dict]:
    """Strava-shaped streams plus computed totals for a recorded track."""
    sel = _ordered(p, np.isfinite(p.lat) & np.isfinite(p.lon))
    t = p.t[sel]
    lat, lon = p.lat[sel], p.lon[sel]
    pick = lambda a: _fill(a[sel]) if a is not None else None  # noqa: E731
    steps = _haversine_steps(lat, lon)
    gps_dist = np.concatenate([[0.0], np.cumsum(steps)])
    dev = pick(p.dist)
    if dev is not None and np.all(np.diff(dev) >= -0.5) and dev[-1] > 0.5 * gps_dist[-1]:
        dist = np.maximum.accumulate(dev - dev[0])  # the device's own distance (wheel sensor, footpod, smoothing)
    else:
        dist = gps_dist
    m = _motion(t, dist)
    alt = pick(p.alt)
    streams: dict[str, list] = {
        "time": np.round(t - t[0]).astype(int).tolist(),
        "latlng": np.column_stack([lat, lon]).round(7).tolist(),
        "distance": dist.round(1).tolist(),
        "velocity_smooth": m["velocity"].round(2).tolist(),
        "moving": m["moving"].tolist(),
    }
    if alt is not None:
        grade = np.gradient(_smooth(alt, 5)) / np.maximum(np.gradient(dist), 0.5) * 100
        streams["altitude"] = alt.round(1).tolist()
        streams["grade_smooth"] = np.clip(_smooth(grade, 9), -40, 40).round(1).tolist()
    totals = {
        "distance_m": float(dist[-1]),
        "moving_s": m["moving_s"],
        "elapsed_s": float(t[-1] - t[0]),
        "elev_gain_m": elevation_gain(alt) if alt is not None else 0.0,
        "max_speed": m["max_speed"],
    }
    _sensor_streams(p, sel, streams, totals)
    frame = LocalFrame(float(lat.mean()), float(lon.mean()))
    xy = np.column_stack(frame.to_xy(lat, lon))
    rough = simplify(xy, 3.0)
    rlat, rlon = frame.to_latlon(rough[:, 0], rough[:, 1])
    totals["polyline"] = encode_polyline(list(zip(np.asarray(rlat).tolist(), np.asarray(rlon).tolist())))
    return streams, totals


def indoor_streams(p: Parsed) -> tuple[dict[str, list], dict]:
    """Streams for a recording without GPS (treadmill, trainer, a gym session with a strap):
    time plus whatever the sensors saw. Empty if there's nothing worth charting."""
    if p.t is None or len(p.t) < 2:
        return {}, {}
    sel = _ordered(p, np.ones(len(p.t), dtype=bool))
    if len(sel) < 2 or not any(a is not None and np.isfinite(a[sel]).any() for a in (p.hr, p.cad, p.watts, p.dist)):
        return {}, {}
    t = p.t[sel]
    streams: dict[str, list] = {"time": np.round(t - t[0]).astype(int).tolist()}
    totals: dict = {"elapsed_s": float(t[-1] - t[0])}
    dev = _fill(p.dist[sel]) if p.dist is not None else None
    if dev is not None and dev[-1] - dev[0] > 0:  # footpod or trainer distance
        dist = np.maximum.accumulate(dev - dev[0])
        m = _motion(t, dist)
        streams.update(distance=dist.round(1).tolist(), velocity_smooth=m["velocity"].round(2).tolist(),
                       moving=m["moving"].tolist())
        totals.update(distance_m=float(dist[-1]), moving_s=m["moving_s"], max_speed=m["max_speed"])
    alt = _fill(p.alt[sel]) if p.alt is not None else None
    if alt is not None:
        streams["altitude"] = alt.round(1).tolist()
    _sensor_streams(p, sel, streams, totals)
    return streams, totals


def guess_sport(avg_speed: float | None) -> str:
    """For files that don't say (Apple's GPX routes, some exports): judge by speed."""
    if not avg_speed:
        return "Workout"
    return "Walk" if avg_speed < 2.0 else "Run" if avg_speed < 5.6 else "Ride"


def build(p: Parsed, tz: str | None = None, import_id: str | None = None) -> tuple[dict, dict[str, list]]:
    """An ``activities`` row and its streams for a parsed activity."""
    utc, local = place_in_time(p, tz)
    streams: dict[str, list] = {}
    totals: dict = {}
    if p.has_track:
        streams, totals = track_streams(p)
    else:
        streams, totals = indoor_streams(p)
    pick = lambda k: getattr(p, k) if getattr(p, k) is not None else totals.get(k)  # noqa: E731
    distance = pick("distance_m") or 0.0
    moving = pick("moving_s") or pick("elapsed_s") or 0.0
    avg_speed = distance / moving if distance and moving else None
    sport = p.sport or guess_sport(avg_speed if "latlng" in streams else None)
    max_speed = totals.get("max_speed")
    row = {
        "source": p.source, "source_id": p.source_id,
        "name": p.name or default_name(sport, local), "description": p.description,
        "sport": sport, "category": category_of(sport),
        "start_utc": utc.strftime(UTC_FMT), "start_local": local.strftime("%Y-%m-%dT%H:%M:%S"),
        "timezone": tz, "location": None,
        "distance_m": float(distance), "moving_s": float(moving),
        "elapsed_s": float(pick("elapsed_s") or moving), "elev_gain_m": float(pick("elev_gain_m") or 0.0),
        "avg_speed": avg_speed, "max_speed": max_speed,
        "avg_hr": pick("avg_hr"), "max_hr": pick("max_hr"), "avg_cadence": totals.get("avg_cadence"),
        "import_id": import_id,
        "polyline": totals.get("polyline"),
        "suspect": int(analysis.is_suspect(sport, avg_speed, max_speed)),
        "has_streams": 0, "streams_checked": 1, "has_detail": 1,
        "raw_json": json.dumps({"origin": p.origin, "format": p.fmt, **({"extra": p.extra} if p.extra else {})},
                               separators=(",", ":")),
        "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return row, streams


def store(conn, p: Parsed, tz: str | None = None, *, import_id: str | None = None,
          keep_duplicates: bool = False) -> str:
    """Save one activity. Returns 'imported', 'already' (this exact one was imported before),
    'merged' (the same activity came in earlier in this import, e.g. a Garmin export's FIT file
    and its summary) or 'duplicate' (the same activity is already here from somewhere else)."""
    if db.find_activity(conn, p.source, p.source_id):
        return "already"
    row, streams = build(p, tz, import_id)
    dup = None if keep_duplicates else db.find_overlap(
        conn, row["start_utc"], row["category"], exclude_source="strava" if p.source == "strava" else None)
    if dup:
        _lend_name(conn, dup, p)
        return "merged" if import_id and dup["import_id"] == import_id else "duplicate"
    aid = db.upsert_activity(conn, row)
    if streams:
        sync.ingest_streams(conn, db.get_activity(conn, aid), streams)
    return "imported"


def _lend_name(conn, existing: dict, p: Parsed) -> None:
    """A duplicate can still name an activity that only had an automatic name ("Morning Run")."""
    auto = default_name(existing["sport"], datetime.fromisoformat(existing["start_local"]))
    if p.name and existing["name"] == auto:
        with conn:
            conn.execute("UPDATE activities SET name = ?, description = CASE WHEN description = '' THEN ? "
                         "ELSE description END WHERE id = ?", (p.name, p.description or "", existing["id"]))


# ---------------------------------------------------------------- the whole job

def _parse_item(item: Item, data: bytes) -> list[Parsed]:
    ext = item.ext
    if ext == ".gpx":
        return parse_gpx(data, item.name)
    if ext == ".tcx":
        return parse_tcx(data.lstrip(), item.name)  # some exporters put whitespace before <?xml
    if ext == ".fit":
        return parse_fit(data, item.name)
    raise NotActivity("not an activity file")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _is_index(it: Item) -> bool:
    """Files that describe the rest of an export rather than being one activity."""
    return it.base.lower() == "export.xml" or it.ext == ".csv" or GARMIN_SUMMARIES.search(it.base) is not None


GARMIN_SUMMARIES = re.compile(r"summarizedActivities.*\.json$", re.IGNORECASE)


def import_items(conn, items: list[Item], *, tz: str | None = None, label: str = "",
                 keep_duplicates: bool = False,
                 progress: Callable[..., None] = lambda msg, frac=None: None) -> dict:
    """Import everything recognisable in ``items`` as one import, which can be removed again
    with ``remove_import``. Safe to run again on the same files."""
    import_id = uuid.uuid4().hex[:12]
    with conn:
        conn.execute("INSERT INTO imports (id, created_at, label, files) VALUES (?, ?, ?, ?)",
                     (import_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), label[:300], len(items)))
    result = {"imported": 0, "already": 0, "duplicates": 0, "merged": 0, "ignored": 0, "files": len(items),
              "errors": [], "import_id": import_id}
    strava: dict[str, dict] = {}          # archive file name -> activities.csv row
    strava_rows: list[dict] = []
    apple: dict[str, dict] = {}           # route file name -> workout
    apple_rows: list[dict] = []
    garmin_rows: list[Parsed] = []
    tables: list[Item] = []
    consumed: set[int] = set()

    # Pass 1: the index files that describe the rest of an export.
    for i, it in enumerate(items):
        if not _is_index(it):
            continue
        consumed.add(i)
        problems: list[str] = []
        try:
            if GARMIN_SUMMARIES.search(it.base):
                rows, problems = parse_garmin_summaries(it.data(), "Garmin Connect export")
                garmin_rows += rows
            elif it.base.lower() == "export.xml":
                with it.stream() as f:
                    is_apple = b"<HealthData" in f.read(4096)
                if not is_apple:
                    result["ignored"] += 1
                    continue
                with it.stream() as f:
                    apple_rows, problems = parse_apple_workouts(f)
                apple = {PurePosixPath(w["route"]).name: w for w in apple_rows if w["route"]}
            else:
                text = _decode(it.data())
                headers, _ = read_table(text)
                if not is_strava_export_table(headers):
                    tables.append(it)  # your own table: read after the files it might duplicate
                    continue
                strava_rows, problems = parse_strava_table(text)
                strava = {PurePosixPath(r["file"]).name.removesuffix(".gz"): r for r in strava_rows if r["file"]}
            result["errors"] += [f"{it.name} {p}" for p in problems]
        except NotActivity:
            result["ignored"] += 1
        except Exception as exc:  # a broken index file shouldn't stop the files around it
            result["errors"].append(f"{it.name}: {exc}")

    def save(p: Parsed) -> None:
        status = store(conn, p, tz, import_id=import_id, keep_duplicates=keep_duplicates)
        result[{"imported": "imported", "already": "already", "duplicate": "duplicates", "merged": "merged"}[status]] += 1

    used_strava: set[str] = set()
    used_apple: set[int] = set()
    total = max(1, len(items))
    for i, it in enumerate(items):
        if i % 5 == 0 or i == len(items) - 1:
            progress(f"Importing {i + 1}/{len(items)} files", (i + 1) / total)
        if i in consumed:
            continue
        if it.ext not in EXTENSIONS:
            result["ignored"] += 1
            continue
        try:
            data = it.data()
            parsed = _parse_item(it, data)
        except NotActivity:
            result["ignored"] += 1
            continue
        except Exception as exc:  # one bad file never stops an import
            result["errors"].append(f"{it.name}: {exc}")
            continue
        file_id = digest(data)
        for p in parsed:
            p.source_id = f"{file_id}:{p.source_id}" if p.source_id else file_id
            meta = strava.get(it.base)
            if meta:
                used_strava.add(meta["id"])
                p.source, p.source_id = "strava", meta["id"]
                p.name, p.description = meta["name"] or p.name, meta["description"] or p.description
                p.sport = meta["sport"] or p.sport
            workout = apple.get(it.base)
            if workout:
                used_apple.add(id(workout))
                p.source, p.source_id = "apple", workout["start"].strftime(UTC_FMT)
                p.sport, p.local_offset_s = workout["sport"], workout["offset"]
                p.avg_hr, p.max_hr = workout["avg_hr"], workout["max_hr"]
            save(p)

    # Activities an export lists without a file of their own: gym sessions, manual entries…
    for r in strava_rows:
        if r["id"] in used_strava or not r["id"]:
            continue
        save(Parsed(start=r["start"], sport=r["sport"], name=r["name"], description=r["description"],
                    fmt="strava", origin="Strava archive (activities.csv)", source="strava", source_id=r["id"],
                    distance_m=r["distance_m"], moving_s=r["moving_s"], elapsed_s=r["elapsed_s"],
                    elev_gain_m=r["elev_gain_m"], avg_hr=r["avg_hr"], max_hr=r["max_hr"]))
    for w in apple_rows:
        if id(w) in used_apple:
            continue
        save(Parsed(start=w["start"], sport=w["sport"], fmt="apple", origin=f"Apple Health ({w['device'] or 'export.xml'})",
                    local_offset_s=w["offset"], source="apple", source_id=w["start"].strftime(UTC_FMT),
                    distance_m=w["distance_m"], moving_s=w["moving_s"], avg_hr=w["avg_hr"], max_hr=w["max_hr"]))
    for it in tables:
        try:
            rows, problems = parse_csv(_decode(it.data()), it.name)
        except NotActivity:
            result["ignored"] += 1
            continue
        result["errors"] += problems
        for p in rows:
            p.source_id = f"csv:{p.source_id}"
            save(p)
    # Garmin's summaries last: they add the activities without a FIT file (strength, pool swims…)
    # and lend their names to the FIT activities already imported above.
    for p in garmin_rows:
        save(p)
    with conn:
        if result["imported"]:
            conn.execute("UPDATE imports SET imported = ? WHERE id = ?", (result["imported"], import_id))
        else:
            conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))  # nothing to undo
            result["import_id"] = None
    sync.assign_regions(conn)
    return result


def import_paths(conn, paths: Iterable[Path | str], **kw) -> dict:
    paths = list(paths)
    kw.setdefault("label", ", ".join(Path(p).name for p in paths))
    return import_items(conn, list(walk(paths)), **kw)


def list_imports(conn) -> list[dict]:
    """Past imports, newest first, with how many of their activities are still here."""
    return [dict(r) for r in conn.execute(
        "SELECT i.id, i.created_at, i.label, i.files, COUNT(a.id) AS activities FROM imports i "
        "LEFT JOIN activities a ON a.import_id = i.id GROUP BY i.id ORDER BY i.created_at DESC, i.rowid DESC")]


def remove_import(conn, import_id: str) -> int | None:
    """Delete an import's activities (and their streams and efforts). None if there's no such import."""
    if not conn.execute("SELECT 1 FROM imports WHERE id = ?", (import_id,)).fetchone():
        return None
    with conn:
        n = conn.execute("DELETE FROM activities WHERE import_id = ?", (import_id,)).rowcount
        conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    sync.assign_regions(conn)
    return n


def summary_message(result: dict) -> str:
    n = result["imported"]
    msg = f"Imported {n} activit{'y' if n == 1 else 'ies'}"
    skipped = result["already"] + result["duplicates"]
    if skipped:
        msg += f"; {skipped} already here"
    if result["errors"]:
        msg += f"; {len(result['errors'])} couldn't be read"
    return msg + "."
