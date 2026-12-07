"""Readers for activity files: GPX, TCX, FIT, CSV tables, Strava, Garmin and Apple Health exports.

Every reader returns ``Parsed`` activities: a start time, a sport, and either per-point
samples (a recorded track) or just totals (a manual entry, a gym session, a CSV row).
Turning those into database rows is ``importer.py``'s job; nothing here touches the database.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

SEMICIRCLE = 180.0 / 2 ** 31
MILE = 1609.344
FOOT = 0.3048


@dataclass
class Parsed:
    start: datetime                        # aware UTC, or naive local time (CSV rows without a zone)
    sport: str = ""                        # Strava-style sport name ("Run", "Ride", "WeightTraining"…)
    name: str = ""
    description: str = ""
    origin: str = ""                       # file (and row) it came from, shown in the app
    fmt: str = ""                          # gpx, tcx, fit, csv, strava, apple
    local_offset_s: int | None = None      # when the file says what local time it was
    # per-point samples, all the same length; NaN where a sample is missing
    t: np.ndarray | None = None            # seconds since start
    lat: np.ndarray | None = None
    lon: np.ndarray | None = None
    alt: np.ndarray | None = None
    hr: np.ndarray | None = None
    cad: np.ndarray | None = None
    dist: np.ndarray | None = None         # cumulative metres, if the device recorded it
    watts: np.ndarray | None = None
    temp: np.ndarray | None = None
    # totals; any left as None are computed from the samples
    distance_m: float | None = None
    moving_s: float | None = None
    elapsed_s: float | None = None
    elev_gain_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    # identity: a stable id makes re-importing the same thing a no-op
    source: str = "file"
    source_id: str = ""
    extra: dict = field(default_factory=dict)  # unrecognised CSV columns, kept for SQL

    @property
    def has_track(self) -> bool:
        if self.lat is None or self.t is None:
            return False
        ok = np.isfinite(self.lat) & np.isfinite(self.lon)
        return int(ok.sum()) >= 2


class NotActivity(Exception):
    """The file is readable but holds no activity (a planned route, a profile table, sleep data…)."""


# ---------------------------------------------------------------- sports

_SPORT_WORDS = {
    # FIT sport / sub_sport names, GPX <type>, TCX Sport, Apple workout types, common CSV words
    "running": "Run", "run": "Run", "street": "Run", "road": "Run", "track": "Run", "treadmill": "Run",
    "trail": "TrailRun", "trail_running": "TrailRun", "trailrun": "TrailRun", "virtual_run": "VirtualRun",
    "walking": "Walk", "walk": "Walk", "casual_walking": "Walk", "speed_walking": "Walk",
    "hiking": "Hike", "hike": "Hike", "snowshoeing": "Snowshoe",
    "cycling": "Ride", "biking": "Ride", "bike": "Ride", "ride": "Ride", "road_biking": "Ride",
    "mountain": "MountainBikeRide", "mountain_biking": "MountainBikeRide", "mtb": "MountainBikeRide",
    "gravel_cycling": "GravelRide", "gravel": "GravelRide", "e_biking": "EBikeRide", "e_bike_fitness": "EBikeRide",
    "indoor_cycling": "VirtualRide", "virtual_activity": "VirtualRide", "spin": "VirtualRide",
    "training": "Workout", "workout": "Workout", "fitness_equipment": "Workout", "cardio_training": "Workout",
    "indoor_cardio": "Workout", "cardio": "Workout", "treadmill_running": "Run", "indoor_running": "Run",
    "strength_training": "WeightTraining", "strength": "WeightTraining", "weights": "WeightTraining",
    "weight_training": "WeightTraining", "traditional_strength_training": "WeightTraining",
    "functional_strength_training": "WeightTraining", "gym": "WeightTraining", "lifting": "WeightTraining",
    "hiit": "HighIntensityIntervalTraining", "high_intensity_interval_training": "HighIntensityIntervalTraining",
    "crossfit": "Crossfit", "cross_training": "Crossfit", "yoga": "Yoga", "pilates": "Pilates",
    "elliptical": "Elliptical", "stair_climbing": "StairStepper", "stair_stepper": "StairStepper",
    "swimming": "Swim", "swim": "Swim", "lap_swimming": "Swim", "open_water": "Swim",
    "rowing": "Rowing", "indoor_rowing": "Rowing", "paddling": "Canoeing", "kayaking": "Kayaking",
    "alpine_skiing": "AlpineSki", "cross_country_skiing": "NordicSki", "snowboarding": "Snowboard",
    "rock_climbing": "RockClimbing", "golf": "Golf", "tennis": "Tennis", "soccer": "Soccer",
}
_STRAVA_TYPE_NUMBERS = {"1": "Ride", "9": "Run", "10": "Walk", "4": "Hike"}  # Strava's old GPX <type> codes


def sport_name(*words: str | None) -> str:
    """Strava-style sport name for the most specific word given (sub-sport before sport)."""
    from .sports import _BY_SPORT
    for w in words:
        if not w:
            continue
        w = str(w).strip()
        if w in _BY_SPORT:
            return w
        if w in _STRAVA_TYPE_NUMBERS:
            return _STRAVA_TYPE_NUMBERS[w]
        key = re.sub(r"^HKWorkoutActivityType", "", w)
        key = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key).lower().replace(" ", "_").replace("-", "_")
        if key in _SPORT_WORDS:
            return _SPORT_WORDS[key]
        if key in ("generic", "all", "other", "invalid", "none", ""):
            continue
        for part in key.split("_"):  # "outdoor_run", "indoor_walking"…
            if part in _SPORT_WORDS and part not in ("track", "road", "street"):
                return _SPORT_WORDS[part]
    for w in words:  # nothing recognised: keep the most specific label as its own sport
        if w and str(w).lower() not in ("generic", "all", "other", "invalid", "none"):
            return re.sub(r"^HKWorkoutActivityType", "", str(w)).replace("_", " ").title().replace(" ", "")
    return ""


# ---------------------------------------------------------------- small helpers

def parse_time(s: str) -> datetime:
    """ISO 8601 with Z, an offset, or fractional seconds -> aware UTC datetime."""
    s = s.strip().replace("Z", "+00:00")
    d = datetime.fromisoformat(s)
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _f(x) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else math.nan
    except (TypeError, ValueError):
        return math.nan


def _arr(values) -> np.ndarray | None:
    a = np.array(values, dtype=float)
    return a if np.isfinite(a).any() else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(el, name: str) -> str | None:
    for c in el:
        if _local(c.tag) == name:
            return c.text
    return None


def _find(el, *path: str):
    """First descendant following ``path`` of local names, ignoring namespaces."""
    cur = [el]
    for name in path:
        cur = [c for p in cur for c in p if _local(c.tag) == name]
        if not cur:
            return None
    return cur[0]


def _samples(start: datetime, times: list[datetime], cols: dict[str, list]) -> dict:
    t = np.array([(x - start).total_seconds() for x in times], dtype=float)
    out = {"t": t}
    for k, v in cols.items():
        out[k] = _arr(v)
    return out


def digest(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


# ---------------------------------------------------------------- GPX

def parse_gpx(data: bytes, origin: str = "") -> list[Parsed]:
    root = ET.fromstring(data)
    out = []
    for n, trk in enumerate(e for e in root if _local(e.tag) == "trk"):
        times, cols = [], {k: [] for k in ("lat", "lon", "alt", "hr", "cad", "watts", "temp")}
        for pt in trk.iter():
            if _local(pt.tag) != "trkpt":
                continue
            ts = _child_text(pt, "time")
            if not ts:
                continue
            times.append(parse_time(ts))
            cols["lat"].append(_f(pt.get("lat")))
            cols["lon"].append(_f(pt.get("lon")))
            cols["alt"].append(_f(_child_text(pt, "ele")))
            ext = {_local(e.tag): e.text for e in pt.iter() if e is not pt}
            cols["hr"].append(_f(ext.get("hr") or ext.get("heartrate")))
            cols["cad"].append(_f(ext.get("cad") or ext.get("cadence")))
            cols["watts"].append(_f(ext.get("power") or ext.get("PowerInWatts")))
            cols["temp"].append(_f(ext.get("atemp") or ext.get("temp")))
        if len(times) < 2:
            continue
        start = min(times)
        p = Parsed(start=start, sport=sport_name(_child_text(trk, "type")), fmt="gpx",
                   name=(_child_text(trk, "name") or "").strip(),
                   description=(_child_text(trk, "desc") or "").strip(),
                   origin=origin, **_samples(start, times, cols))
        p.source_id = f"{n}" if n else ""
        out.append(p)
    if not out:
        raise NotActivity("no timed track points (a planned route?)")
    return out


# ---------------------------------------------------------------- TCX

def parse_tcx(data: bytes, origin: str = "") -> list[Parsed]:
    root = ET.fromstring(data)
    out = []
    for n, act in enumerate(e for e in root.iter() if _local(e.tag) == "Activity"):
        times, cols = [], {k: [] for k in ("lat", "lon", "alt", "hr", "cad", "dist", "watts")}
        laps_time = laps_dist = 0.0
        for lap in (e for e in act if _local(e.tag) == "Lap"):
            laps_time += _f(_child_text(lap, "TotalTimeSeconds")) or 0
            laps_dist += _f(_child_text(lap, "DistanceMeters")) or 0
        for tp in act.iter():
            if _local(tp.tag) != "Trackpoint":
                continue
            ts = _child_text(tp, "Time")
            if not ts:
                continue
            times.append(parse_time(ts))
            pos = _find(tp, "Position")
            cols["lat"].append(_f(_child_text(pos, "LatitudeDegrees")) if pos is not None else math.nan)
            cols["lon"].append(_f(_child_text(pos, "LongitudeDegrees")) if pos is not None else math.nan)
            cols["alt"].append(_f(_child_text(tp, "AltitudeMeters")))
            cols["dist"].append(_f(_child_text(tp, "DistanceMeters")))
            hr = _find(tp, "HeartRateBpm", "Value")
            cols["hr"].append(_f(hr.text) if hr is not None else math.nan)
            cad = _child_text(tp, "Cadence")
            ext = {_local(e.tag): e.text for e in tp.iter() if _local(e.tag) in ("Watts", "RunCadence")}
            cols["cad"].append(_f(cad if cad is not None else ext.get("RunCadence")))
            cols["watts"].append(_f(ext.get("Watts")))
        ident = _child_text(act, "Id")
        start = min(times) if times else (parse_time(ident) if ident else None)
        if start is None:
            continue
        p = Parsed(start=start, sport=sport_name(act.get("Sport")), fmt="tcx", origin=origin,
                   description=(_child_text(act, "Notes") or "").strip(),
                   moving_s=laps_time or None, distance_m=laps_dist or None)
        if times:
            for k, v in _samples(start, times, cols).items():
                setattr(p, k, v)
        p.source_id = f"{n}" if n else ""
        out.append(p)
    if not out:
        raise NotActivity("no activities in this TCX file")
    return out


# ---------------------------------------------------------------- FIT

def parse_fit(data: bytes, origin: str = "") -> list[Parsed]:
    import fitdecode

    rec: dict[str, list] = {k: [] for k in ("ts", "lat", "lon", "alt", "hr", "cad", "dist", "watts", "temp")}
    session: dict = {}
    sport: dict = {}
    file_type = None
    local_offset = None
    with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED,
                             error_handling=fitdecode.ErrorHandling.IGNORE) as fr:
        for frame in fr:
            if frame.frame_type != fitdecode.FIT_FRAME_DATA:
                continue
            g = lambda name, default=None: frame.get_value(name, fallback=default)  # noqa: E731
            if frame.name == "file_id":
                file_type = g("type")
            elif frame.name == "record":
                ts = g("timestamp")
                if not isinstance(ts, datetime):
                    continue
                lat, lon = g("position_lat"), g("position_long")
                rec["ts"].append(ts)
                rec["lat"].append(lat * SEMICIRCLE if lat is not None else math.nan)
                rec["lon"].append(lon * SEMICIRCLE if lon is not None else math.nan)
                rec["alt"].append(_f(g("enhanced_altitude", g("altitude"))))
                rec["hr"].append(_f(g("heart_rate")))
                rec["cad"].append(_f(g("cadence")))
                rec["dist"].append(_f(g("distance")))
                rec["watts"].append(_f(g("power")))
                rec["temp"].append(_f(g("temperature")))
            elif frame.name == "session" and not session:
                session = {f.name: f.value for f in frame.fields}
            elif frame.name == "sport" and not sport:
                sport = {f.name: f.value for f in frame.fields}
            elif frame.name == "activity":
                ts, lts = g("timestamp"), g("local_timestamp")
                if isinstance(ts, datetime) and lts is not None:
                    lts_dt = lts if isinstance(lts, datetime) else datetime(1989, 12, 31, tzinfo=timezone.utc) + timedelta(seconds=int(lts))
                    local_offset = int(round((lts_dt.replace(tzinfo=None) - ts.replace(tzinfo=None)).total_seconds() / 900) * 900)
    if file_type not in (None, "activity", 4):
        raise NotActivity(f"FIT {file_type} file, not an activity")
    times = [t.astimezone(timezone.utc) for t in rec.pop("ts")]
    start = session.get("start_time")
    start = start.astimezone(timezone.utc) if isinstance(start, datetime) else (min(times) if times else None)
    if start is None:
        raise NotActivity("no records or session in this FIT file")
    p = Parsed(start=start, fmt="fit", origin=origin, local_offset_s=local_offset,
               sport=sport_name(sport.get("name") if sport.get("name") not in (None, "") else None,
                                session.get("sub_sport"), session.get("sport")),
               distance_m=_none_if_nan(session.get("total_distance")),
               moving_s=_none_if_nan(session.get("total_timer_time")),
               elapsed_s=_none_if_nan(session.get("total_elapsed_time")),
               elev_gain_m=_none_if_nan(session.get("total_ascent")),
               avg_hr=_none_if_nan(session.get("avg_heart_rate")),
               max_hr=_none_if_nan(session.get("max_heart_rate")))
    if times:
        for k, v in _samples(start, times, rec).items():
            setattr(p, k, v)
    return [p]


def _none_if_nan(x) -> float | None:
    v = _f(x)
    return None if math.isnan(v) else v


# ---------------------------------------------------------------- CSV: your own table

def _norm_header(h: str) -> str:
    h = h.strip().lower().replace("(", "_").replace(")", "")
    return re.sub(r"[^a-z0-9]+", "_", h).strip("_")


COLUMNS = {  # canonical -> accepted header spellings (after _norm_header)
    "start": ["start", "start_time", "start_date", "date", "datetime", "date_time", "activity_date", "when",
              "start_local", "started", "start_date_local", "timestamp"],
    "clock": ["time_of_day", "start_clock", "clock"],
    "sport": ["sport", "type", "activity_type", "activity", "sport_type", "kind", "workout_type", "category"],
    "name": ["name", "title", "activity_name", "workout", "workout_name"],
    "description": ["description", "notes", "note", "comment", "comments", "activity_description", "details"],
    "duration": ["duration", "moving_time", "moving", "time", "elapsed_time", "elapsed", "total_time",
                 "duration_s", "duration_sec", "duration_seconds", "seconds", "duration_min", "duration_mins",
                 "duration_minutes", "minutes", "mins", "duration_h", "duration_hours", "hours"],
    "distance": ["distance", "dist", "distance_km", "distance_kilometers", "distance_kilometres", "km",
                 "distance_mi", "distance_miles", "miles", "mi", "distance_m", "distance_meters",
                 "distance_metres", "meters", "metres"],
    "elevation": ["elevation_gain", "elev_gain", "ascent", "climb", "total_ascent", "elevation",
                  "elevation_gain_m", "elev_gain_m", "elevation_gain_ft", "elev_gain_ft", "ascent_ft", "ascent_m"],
    "avg_hr": ["avg_hr", "average_heart_rate", "avg_heart_rate", "heart_rate", "hr", "average_hr", "mean_hr"],
    "max_hr": ["max_hr", "max_heart_rate", "maximum_heart_rate", "peak_hr"],
}
_ALIASES = {alias: canon for canon, names in COLUMNS.items() for alias in names}

CSV_TEMPLATE = """\
date,sport,name,duration,distance_km,elevation_gain_m,avg_hr,notes
2026-11-02 07:10,Run,Easy run,0:42:30,7.4,55,148,
2026-11-03 18:00,WeightTraining,Leg day,1:05:00,,,,Squats 5x5
2026-11-05,Swim,Pool laps,45 min,2.1,,,
2026-11-08 09:30,Ride,Saturday ride,2:10:00,58.2,420,132,
"""

_DATE_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
                 "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y %I:%M %p", "%m/%d/%Y", "%d.%m.%Y %H:%M",
                 "%d.%m.%Y", "%b %d, %Y, %I:%M:%S %p", "%b %d, %Y %I:%M:%S %p", "%b %d, %Y", "%d %b %Y",
                 "%Y/%m/%d %H:%M", "%Y/%m/%d"]


def parse_when(s: str) -> datetime:
    """A date or date-time as people write it. Naive results mean local time."""
    s = s.strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            continue
    raise ValueError(f"can't read the date {s!r}")


def parse_duration(s: str, unit: str = "s") -> float | None:
    """'1:02:03', '45:10', '3600', '45 min', '1h 5m', '1.5 h' -> seconds."""
    s = (s or "").strip().lower()
    if not s:
        return None
    if ":" in s:
        parts = [float(p) for p in s.split(":")]
        return sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
    m = re.findall(r"([\d.]+)\s*(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)\b", s)
    if m:
        mult = {"h": 3600, "m": 60, "s": 1}
        return sum(float(v) * mult[u[0]] for v, u in m)
    v = float(s.replace(",", "."))
    return v * {"s": 1, "min": 60, "h": 3600}[unit]


def parse_length(s: str, unit: str) -> float | None:
    """'5.2', '5,2', '5.2 km', '3.1 mi', '820 ft' -> metres; ``unit`` applies when none is written."""
    s = (s or "").strip().lower()
    if not s:
        return None
    m = re.match(r"^([\d.,]+)\s*([a-z]*)$", s)
    if not m:
        raise ValueError(f"can't read the distance {s!r}")
    num = m.group(1)
    num = num.replace(",", ".") if num.count(",") == 1 and "." not in num else num.replace(",", "")
    u = m.group(2) or unit
    return float(num) * {"km": 1000, "k": 1000, "mi": MILE, "mile": MILE, "miles": MILE, "m": 1, "ft": FOOT,
                         "feet": FOOT, "yd": 0.9144}[u]


def _header_unit(header: str, kind: str) -> str:
    h = header
    if kind == "distance":
        if h.endswith(("_mi", "_miles")) or h in ("miles", "mi"):
            return "mi"
        if h.endswith(("_m", "_meters", "_metres")) or h in ("meters", "metres"):
            return "m"
        return "km"
    if kind == "elevation":
        return "ft" if h.endswith("_ft") else "m"
    if kind == "duration":
        if "min" in h:
            return "min"
        if h.endswith(("_h", "_hours")) or h == "hours":
            return "h"
    return "s"


def read_table(text: str) -> tuple[list[str], list[list[str]]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        raise NotActivity("empty table")
    return [h.strip().lstrip("﻿") for h in rows[0]], rows[1:]


def is_strava_export_table(headers: list[str]) -> bool:
    return "Activity ID" in headers and "Activity Type" in headers


def parse_csv(text: str, origin: str = "") -> tuple[list[Parsed], list[str]]:
    """Your own table of activities, one per row. Returns (activities, problems)."""
    headers, rows = read_table(text)
    norm = [_norm_header(h) for h in headers]
    cols: dict[str, int] = {}
    for i, h in enumerate(norm):
        canon = _ALIASES.get(h)
        if canon and canon not in cols:
            cols[canon] = i
    if "start" not in cols:
        raise NotActivity("no date column")
    units = {k: _header_unit(norm[cols[k]], k) for k in ("distance", "elevation", "duration") if k in cols}
    known = set(cols.values())
    out, problems = [], []
    for n, row in enumerate(rows, 2):
        row = row + [""] * (len(headers) - len(row))
        get = lambda k: row[cols[k]].strip() if k in cols else ""  # noqa: E731
        try:
            when = parse_when(get("start"))
            if get("clock") and when.hour == when.minute == 0:
                hh, mm = (int(x) for x in get("clock").split(":")[:2])
                when = when.replace(hour=hh, minute=mm)
            p = Parsed(start=when, fmt="csv", origin=f"{origin} row {n}",
                       sport=sport_name(get("sport")) or "Workout", name=get("name"),
                       description=get("description"))
            p.moving_s = parse_duration(get("duration"), units.get("duration", "s"))
            p.elapsed_s = p.moving_s
            p.distance_m = parse_length(get("distance"), units.get("distance", "km"))
            p.elev_gain_m = parse_length(get("elevation"), units.get("elevation", "m"))
            p.avg_hr = _none_if_nan(get("avg_hr")) if get("avg_hr") else None
            p.max_hr = _none_if_nan(get("max_hr")) if get("max_hr") else None
            p.extra = {headers[i]: v for i, v in enumerate(row[:len(headers)]) if i not in known and v.strip()}
            p.source_id = digest(("|".join(row)).encode())
            out.append(p)  # a date without a zone is local time; the importer places it
        except (ValueError, KeyError) as exc:
            problems.append(f"{origin} row {n}: {exc}")
    return out, problems


# ---------------------------------------------------------------- Strava "download your data" archive

def parse_strava_table(text: str) -> tuple[list[dict], list[str]]:
    """activities.csv from a Strava archive -> (one dict per activity, problems)."""
    headers, rows = read_table(text)
    out, problems = [], []
    for n, row in enumerate(rows, 2):
        try:
            out.append(_strava_row(headers, row))
        except ValueError as exc:
            problems.append(f"row {n}: {exc}")
    return out, problems


def _strava_row(headers: list[str], row: list[str]) -> dict:
    # Later duplicate headers win: the archive repeats Distance, Elapsed Time… and the later
    # copies are in SI units.
    d: dict[str, str] = {}
    first: dict[str, str] = {}
    for h, v in zip(headers, row):
        first.setdefault(h, v)
        if v != "" or h not in d:
            d[h] = v
    single_distance = headers.count("Distance") == 1
    dist = _none_if_nan(d.get("Distance"))
    if dist is not None and single_distance and dist < 1000 and "." in (first.get("Distance") or ""):
        dist *= 1000  # old archives: one Distance column, in km
    when = parse_when(d.get("Activity Date", ""))
    return {
        "id": d.get("Activity ID", "").strip(),
        "start": when if when.tzinfo else when.replace(tzinfo=timezone.utc),
        "name": d.get("Activity Name", "").strip(),
        "sport": sport_name(d.get("Activity Type", "").replace(" ", "")) or "Workout",
        "description": d.get("Activity Description", "").strip(),
        "file": d.get("Filename", "").strip(),
        "distance_m": dist,
        "moving_s": _none_if_nan(d.get("Moving Time")),
        "elapsed_s": _none_if_nan(d.get("Elapsed Time")),
        "elev_gain_m": _none_if_nan(d.get("Elevation Gain")),
        "avg_hr": _none_if_nan(d.get("Average Heart Rate")),
        "max_hr": _none_if_nan(first.get("Max Heart Rate")),
    }


# ---------------------------------------------------------------- Garmin Connect export summaries

def parse_garmin_summaries(data: bytes, origin: str = "") -> tuple[list[Parsed], list[str]]:
    """``*_summarizedActivities.json`` from a Garmin Connect export: every activity, including
    the ones with no FIT file in the export (strength, pool swims, manual entries)."""
    doc = json.loads(data)
    acts: list[dict] = []
    for block in doc if isinstance(doc, list) else [doc]:
        if isinstance(block, dict):
            acts += block.get("summarizedActivitiesExport") or []
    if not acts:
        raise NotActivity("no activities in this Garmin summary file")
    out, problems = [], []
    for a in acts:
        try:
            out.append(_garmin_activity(a, origin))
        except (KeyError, TypeError, ValueError) as exc:
            problems.append(f"activity {a.get('activityId', '?')}: {exc}")
    return out, problems


def _garmin_activity(a: dict, origin: str) -> Parsed:
    gmt = float(a["startTimeGmt"])  # epoch milliseconds
    start = datetime.fromtimestamp(gmt / 1000, timezone.utc)
    local = a.get("startTimeLocal")  # the local wall clock, written as if it were UTC
    offset = int(round((float(local) - gmt) / 1000 / 900) * 900) if local is not None else None
    # Garmin writes durations in milliseconds and lengths in centimetres; tolerate seconds and
    # metres too, since nothing in the file says which.
    elapsed_raw = _f(a.get("elapsedDuration") or a.get("duration"))
    t_scale = 1000 if elapsed_raw > 20_000 else 1  # "20,000 seconds" of anything is unlikely; ms it is
    elapsed = elapsed_raw / t_scale if math.isfinite(elapsed_raw) else None
    moving_raw = _f(a.get("movingDuration") or a.get("duration"))
    moving = moving_raw / t_scale if math.isfinite(moving_raw) else elapsed
    dist_raw = _f(a.get("distance"))
    dist_raw = dist_raw if math.isfinite(dist_raw) else 0.0
    cm = not dist_raw or (moving and dist_raw / moving > 30)  # faster than 30 m/s: those were centimetres
    length = 100.0 if cm else 1.0
    kind = a.get("activityType")
    kind = kind.get("typeKey") if isinstance(kind, dict) else kind
    elev = _f(a.get("elevationGain"))
    return Parsed(start=start, local_offset_s=offset, fmt="garmin", origin=origin,
                  sport=sport_name(kind, a.get("sportType")) or "Workout",
                  name=(a.get("name") or "").strip(), description=(a.get("description") or "").strip(),
                  distance_m=dist_raw / length or None, moving_s=moving, elapsed_s=elapsed,
                  elev_gain_m=elev / length if math.isfinite(elev) else None,
                  avg_hr=_none_if_nan(a.get("avgHr")), max_hr=_none_if_nan(a.get("maxHr")),
                  source="garmin", source_id=str(a["activityId"]))


# ---------------------------------------------------------------- Apple Health export.xml

def parse_apple_workouts(stream) -> tuple[list[dict], list[str]]:
    """Workouts from Apple Health's export.xml -> (workouts, problems). Streamed: the file is
    often gigabytes of heart-rate samples."""
    out, problems = [], []
    for _, el in ET.iterparse(stream, events=("end",)):
        if el.tag != "Workout":
            if el.tag in ("Record", "ActivitySummary", "Correlation"):
                el.clear()
            continue
        try:
            out.append(_apple_workout(el))
        except (KeyError, ValueError) as exc:
            problems.append(f"workout at {el.get('startDate', '?')}: {exc}")
        el.clear()
    return out, problems


def _apple_workout(el) -> dict:
    a = el.attrib
    start = datetime.strptime(a["startDate"], "%Y-%m-%d %H:%M:%S %z")
    dur = _f(a.get("duration"))
    dur *= {"min": 60, "s": 1, "h": 3600, "hr": 3600}.get(a.get("durationUnit", "min"), 60)
    dist = _apple_length(a.get("totalDistance"), a.get("totalDistanceUnit"))
    avg_hr = max_hr = None
    route = None
    for c in el:
        if c.tag == "WorkoutStatistics":
            t = c.get("type", "")
            if dist is None and "Distance" in t:
                dist = _apple_length(c.get("sum"), c.get("unit"))
            elif t.endswith("HeartRate"):
                avg_hr, max_hr = _none_if_nan(c.get("average")), _none_if_nan(c.get("maximum"))
        elif c.tag == "WorkoutRoute":
            ref = next((f for f in c if f.tag == "FileReference"), None)
            if ref is not None:
                route = ref.get("path", "").lstrip("/")
    return {"start": start.astimezone(timezone.utc), "offset": int(start.utcoffset().total_seconds()),
            "sport": sport_name(a.get("workoutActivityType")) or "Workout",
            "moving_s": dur if math.isfinite(dur) else None, "distance_m": dist,
            "avg_hr": avg_hr, "max_hr": max_hr, "route": route, "device": a.get("sourceName", "")}


def _apple_length(value, unit) -> float | None:
    v = _none_if_nan(value)
    if v is None:
        return None
    return v * {"km": 1000, "mi": MILE, "m": 1, "yd": 0.9144, "ft": FOOT}.get(unit or "km", 1000)
