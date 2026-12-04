"""Names for regions whose activities don't say where they were (imported files, some Strava
activities): one OpenStreetMap Nominatim lookup per unnamed region, e.g. "Boulder, Colorado"."""
from __future__ import annotations

import re
import sqlite3
import time

import httpx

from . import sync
from .world.osm import USER_AGENT

NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
UNNAMED = re.compile(r"^\d+\.\d+°[NS], \d+\.\d+°[EW]$")  # analysis.cluster_regions' fallback


def place_name(address: dict) -> str:
    town = next((address[k] for k in ("city", "town", "village", "hamlet", "suburb", "municipality", "county")
                 if address.get(k)), None)
    area = address.get("state") or address.get("region") or address.get("country")
    return ", ".join(p for p in (town, area) if p)


def name_regions(conn: sqlite3.Connection, http: httpx.Client, *, pause: float = 1.0) -> int:
    """Look up names for unnamed regions. Returns how many were named; failures are skipped."""
    named = 0
    for r in conn.execute("SELECT * FROM regions").fetchall():
        if not UNNAMED.match(r["name"]):
            continue
        if named:
            time.sleep(pause)  # Nominatim's usage policy: at most one request a second
        try:
            # ~1 km precision is plenty for a town name and says little about exactly where you go
            resp = http.get(NOMINATIM, params={"format": "jsonv2", "lat": f"{r['center_lat']:.2f}",
                                               "lon": f"{r['center_lon']:.2f}", "zoom": 10},
                            headers={"User-Agent": USER_AGENT}, timeout=15)
            resp.raise_for_status()
            name = place_name(resp.json().get("address") or {})
        except (httpx.HTTPError, ValueError):
            continue
        if not name:
            continue
        with conn:
            conn.execute("UPDATE activities SET location = ? WHERE region_id = ? AND (location IS NULL OR location = '')",
                         (name, r["id"]))
        named += 1
    if named:
        sync.assign_regions(conn)
    return named
