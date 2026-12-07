"""SQLite storage. Provider-neutral schema, SI units.

Streams are stored one row per kind as zlib-compressed numpy bytes, so a long run is a
handful of rows rather than thousands.
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from pathlib import Path

import numpy as np

SCHEMA_VERSION = 4

ACTIVITY_COLUMNS = (
    "source", "source_id", "name", "description", "sport", "category", "start_utc", "start_local",
    "timezone", "location", "distance_m", "moving_s", "elapsed_s", "elev_gain_m", "avg_speed",
    "max_speed", "avg_hr", "max_hr", "avg_cadence", "gear_id", "polyline", "region_id",
    "suspect", "has_streams", "streams_checked", "has_detail", "raw_json", "synced_at", "import_id",
)

STREAM_DTYPES = {
    "time": "<i4", "latlng": "<f8", "altitude": "<f4", "heartrate": "<f4", "cadence": "<f4",
    "velocity": "<f4", "grade": "<f4", "distance": "<f4", "moving": "|u1", "watts": "<f4",
    "temp": "<f4",
}

_SCHEMA_V1 = """
CREATE TABLE activities (
  id           INTEGER PRIMARY KEY,
  source       TEXT NOT NULL,
  source_id    TEXT NOT NULL,
  name         TEXT NOT NULL DEFAULT '',
  description  TEXT NOT NULL DEFAULT '',
  sport        TEXT NOT NULL DEFAULT '',
  start_utc    TEXT NOT NULL,
  start_local  TEXT NOT NULL,
  timezone     TEXT,
  location     TEXT,
  distance_m   REAL NOT NULL DEFAULT 0,
  moving_s     REAL NOT NULL DEFAULT 0,
  elapsed_s    REAL NOT NULL DEFAULT 0,
  elev_gain_m  REAL NOT NULL DEFAULT 0,
  avg_speed    REAL,
  max_speed    REAL,
  avg_hr       REAL,
  max_hr       REAL,
  avg_cadence  REAL,
  gear_id      TEXT,
  polyline     TEXT,
  region_id    INTEGER REFERENCES regions(id) ON DELETE SET NULL,
  suspect      INTEGER NOT NULL DEFAULT 0,
  has_streams  INTEGER NOT NULL DEFAULT 0,
  has_detail   INTEGER NOT NULL DEFAULT 0,
  raw_json     TEXT,
  synced_at    TEXT,
  UNIQUE (source, source_id)
);
CREATE INDEX activities_start ON activities(start_utc);
CREATE INDEX activities_region ON activities(region_id);

CREATE TABLE streams (
  activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL,
  dtype       TEXT NOT NULL,
  shape       TEXT NOT NULL,
  data        BLOB NOT NULL,
  PRIMARY KEY (activity_id, kind)
);

CREATE TABLE best_efforts (
  activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
  distance_m  REAL NOT NULL,
  label       TEXT NOT NULL,
  elapsed_s   REAL NOT NULL,
  start_idx   INTEGER NOT NULL,
  end_idx     INTEGER NOT NULL,
  PRIMARY KEY (activity_id, distance_m)
);
CREATE INDEX best_efforts_distance ON best_efforts(distance_m, elapsed_s);

CREATE TABLE regions (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  south REAL NOT NULL, west REAL NOT NULL, north REAL NOT NULL, east REAL NOT NULL,
  center_lat     REAL NOT NULL,
  center_lon     REAL NOT NULL,
  activity_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE sync_state (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE credentials (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  access_token  TEXT NOT NULL,
  refresh_token TEXT NOT NULL,
  expires_at    INTEGER NOT NULL,
  athlete_id    TEXT,
  athlete_name  TEXT,
  scope         TEXT,
  units         TEXT
);
"""


def _v2_category(conn: sqlite3.Connection) -> None:
    """v2: a category column (run, walk, ride, strength, other) for simple filtering."""
    from .sports import category_of

    conn.execute("ALTER TABLE activities ADD COLUMN category TEXT NOT NULL DEFAULT 'other'")
    conn.execute("CREATE INDEX activities_category ON activities(category)")
    rows = conn.execute("SELECT id, sport FROM activities").fetchall()
    conn.executemany("UPDATE activities SET category = ? WHERE id = ?",
                     [(category_of(r[1]), r[0]) for r in rows])


_SCHEMA_V3 = """
-- v3: whether GPS streams have been looked for, separate from whether the full detail was
-- fetched, so sync can download routes first (one request each) and descriptions later.
ALTER TABLE activities ADD COLUMN streams_checked INTEGER NOT NULL DEFAULT 0;
UPDATE activities SET streams_checked = 1 WHERE has_streams = 1 OR has_detail = 1;
"""

_SCHEMA_V4 = """
-- v4: each file import is a record, so a whole import can be removed again.
CREATE TABLE imports (
  id          TEXT PRIMARY KEY,
  created_at  TEXT NOT NULL,
  label       TEXT NOT NULL DEFAULT '',
  files       INTEGER NOT NULL DEFAULT 0,
  imported    INTEGER NOT NULL DEFAULT 0
);
ALTER TABLE activities ADD COLUMN import_id TEXT REFERENCES imports(id) ON DELETE SET NULL;
CREATE INDEX activities_import ON activities(import_id);
"""

MIGRATIONS = {1: _SCHEMA_V1, 2: _v2_category, 3: _SCHEMA_V3, 4: _SCHEMA_V4}


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version in range(current + 1, SCHEMA_VERSION + 1):
        step = MIGRATIONS[version]
        if isinstance(step, str):
            conn.executescript(step)  # executescript commits on its own
        with conn:
            if callable(step):
                step(conn)
            conn.execute(f"PRAGMA user_version = {version}")


def open_db(path: Path | str) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn)
    return conn


# ---- activities ---------------------------------------------------------------------

def upsert_activity(conn: sqlite3.Connection, row: dict) -> int:
    """Insert or update by (source, source_id); columns absent from ``row`` are left alone."""
    unknown = set(row) - set(ACTIVITY_COLUMNS)
    if unknown:
        raise ValueError(f"unknown activity columns: {sorted(unknown)}")
    cols = [c for c in ACTIVITY_COLUMNS if c in row]
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("source", "source_id"))
    sql = (f"INSERT INTO activities ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
           f"ON CONFLICT (source, source_id) DO UPDATE SET {updates} RETURNING id")
    with conn:
        return conn.execute(sql, [row[c] for c in cols]).fetchone()[0]


def get_activity(conn: sqlite3.Connection, activity_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM activities WHERE id = ?", (activity_id,)).fetchone()
    return dict(r) if r else None


def find_activity(conn: sqlite3.Connection, source: str, source_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM activities WHERE source = ? AND source_id = ?",
                     (source, str(source_id))).fetchone()
    return dict(r) if r else None


SAME_ACTIVITY_S = 120  # two recordings starting this close together are one activity


def find_overlap(conn: sqlite3.Connection, start_utc: str, category: str,
                 exclude_source: str | None = None) -> dict | None:
    """An already-stored activity that is probably the same one: same kind, starting within
    two minutes. ``start_utc`` is ``YYYY-MM-DDTHH:MM:SSZ``, as stored."""
    from datetime import datetime, timedelta

    t = datetime.strptime(start_utc, "%Y-%m-%dT%H:%M:%SZ")
    lo, hi = ((t + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ") for s in (-SAME_ACTIVITY_S, SAME_ACTIVITY_S))
    sql = ("SELECT * FROM activities WHERE start_utc BETWEEN ? AND ? "
           "AND (category = ? OR category = 'other' OR ? = 'other')")
    params: list = [lo, hi, category, category]
    if exclude_source:
        sql += " AND source != ?"
        params.append(exclude_source)
    r = conn.execute(sql + " LIMIT 1", params).fetchone()
    return dict(r) if r else None


def delete_activity(conn: sqlite3.Connection, activity_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM activities WHERE id = ?", (activity_id,))


# ---- streams ------------------------------------------------------------------------

def put_stream(conn: sqlite3.Connection, activity_id: int, kind: str, values) -> None:
    dtype = STREAM_DTYPES.get(kind, "<f4")
    arr = np.asarray(values, dtype=dtype)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO streams (activity_id, kind, dtype, shape, data) VALUES (?,?,?,?,?)",
            (activity_id, kind, dtype, json.dumps(list(arr.shape)), zlib.compress(arr.tobytes(), 6)),
        )


def get_streams(conn: sqlite3.Connection, activity_id: int, kinds=None) -> dict[str, np.ndarray]:
    sql = "SELECT kind, dtype, shape, data FROM streams WHERE activity_id = ?"
    params: list = [activity_id]
    if kinds:
        sql += f" AND kind IN ({', '.join('?' * len(kinds))})"
        params += list(kinds)
    out = {}
    for r in conn.execute(sql, params):
        arr = np.frombuffer(zlib.decompress(r["data"]), dtype=r["dtype"])
        out[r["kind"]] = arr.reshape(json.loads(r["shape"]))
    return out


# ---- best efforts -------------------------------------------------------------------

def put_best_efforts(conn: sqlite3.Connection, activity_id: int, efforts) -> None:
    """Replace an activity's efforts with ``(distance_m, label, elapsed_s, start_idx, end_idx)`` rows."""
    with conn:
        conn.execute("DELETE FROM best_efforts WHERE activity_id = ?", (activity_id,))
        conn.executemany(
            "INSERT INTO best_efforts (activity_id, distance_m, label, elapsed_s, start_idx, end_idx) "
            "VALUES (?,?,?,?,?,?)",
            [(activity_id, *e) for e in efforts],
        )


# ---- key/value state and credentials ------------------------------------------------

def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    r = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return r[0] if r else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, value))


CREDENTIAL_FIELDS = ("access_token", "refresh_token", "expires_at", "athlete_id", "athlete_name",
                     "scope", "units")


def save_credentials(conn: sqlite3.Connection, creds: dict) -> None:
    current = load_credentials(conn) or {}
    merged = {f: creds.get(f, current.get(f)) for f in CREDENTIAL_FIELDS}
    with conn:
        conn.execute(
            f"INSERT OR REPLACE INTO credentials (id, {', '.join(CREDENTIAL_FIELDS)}) "
            f"VALUES (1, {', '.join('?' * len(CREDENTIAL_FIELDS))})",
            [merged[f] for f in CREDENTIAL_FIELDS],
        )


def load_credentials(conn: sqlite3.Connection) -> dict | None:
    r = conn.execute("SELECT * FROM credentials WHERE id = 1").fetchone()
    return {k: r[k] for k in CREDENTIAL_FIELDS} if r else None


def clear_credentials(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM credentials")
