"""Demo data: a year of made-up runs, walks, rides and lifting around Central Park, New York.

Lets anyone try Ground Covered without a Strava account, and gives the docs screenshots that
show nobody's real routes. Routes follow real OpenStreetMap paths; everything about the
"athlete" (times, paces, heart rate, names) is synthetic and deterministic for a given seed.
"""
from __future__ import annotations

import heapq
import math
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from . import db, sync
from .geo import LocalFrame, encode_polyline, simplify

SOURCE = "demo"
TZ = ZoneInfo("America/New_York")
BBOX = (40.7635, -73.9835, 40.8015, -73.9465)  # south, west, north, east: Central Park and edges
FRAME = LocalFrame((BBOX[0] + BBOX[2]) / 2, (BBOX[1] + BBOX[3]) / 2)

FOOT_WAYS = "footway|path|pedestrian|cycleway|service|unclassified|residential|track|bridleway|living_street"
BIKE_WAYS = "cycleway|service|unclassified|residential|tertiary|secondary"
ROAD_WAYS = {"unclassified", "residential", "tertiary", "secondary", "living_street"}

# Places along the park drives and paths (lat, lon). Routes are shortest paths between them.
P = {
    "home": (40.7759, -73.9752),            # Strawberry Fields entrance, W 72nd St
    "columbus": (40.7683, -73.9812),        # Merchants' Gate
    "grand_army": (40.7652, -73.9735),      # Grand Army Plaza corner
    "east72": (40.7713, -73.9676),
    "bethesda": (40.7740, -73.9707),
    "engineers": (40.7847, -73.9574),       # Engineers' Gate, E 90th St
    "ne110": (40.7965, -73.9512),
    "nw110": (40.7995, -73.9578),
    "west100": (40.7950, -73.9625),
    "west86": (40.7856, -73.9698),
    "res_w": (40.7853, -73.9660), "res_n": (40.7886, -73.9612),
    "res_e": (40.7840, -73.9577), "res_s": (40.7808, -73.9612),
    "great_lawn": (40.7812, -73.9665),
}

ROUTES = {  # name -> (category, waypoints, title options)
    "full_loop": ("run", ["home", "columbus", "grand_army", "east72", "engineers", "ne110", "nw110",
                          "west100", "west86", "home"], ["Full park loop", "Long run, whole loop", "Sunday loop"]),
    "lower_loop": ("run", ["home", "columbus", "grand_army", "east72", "bethesda", "home"],
                   ["Lower loop", "Easy lower loop", "Quick lower loop"]),
    "reservoir": ("run", ["home", "west86", "res_w", "res_n", "res_e", "res_s", "res_w", "west86", "home"],
                  ["Reservoir loop", "Around the reservoir", "Reservoir and back"]),
    "upper": ("run", ["home", "west86", "west100", "nw110", "ne110", "engineers", "res_e", "res_s",
                      "great_lawn", "home"], ["Upper loop", "Harlem Hill loop", "Hills up north"]),
    "intervals": ("run", ["home", "west86", "res_w", "res_n", "res_e", "res_s", "res_w", "res_n", "res_e",
                          "res_s", "res_w", "west86", "home"], ["Reservoir intervals", "Track-ish intervals"]),
    "walk_lawn": ("walk", ["home", "bethesda", "great_lawn", "home"], ["Evening walk", "Walk to the Great Lawn"]),
    "walk_lower": ("walk", ["home", "bethesda", "east72", "grand_army", "columbus", "home"], ["Park stroll", "Lunch walk"]),
    "ride_loop": ("ride", ["columbus", "grand_army", "east72", "engineers", "ne110", "nw110", "west100",
                           "west86", "home", "columbus"], ["Park loops", "Morning laps", "Spin around the park"]),
}

STRENGTH_TITLES = ["Upper body", "Leg day", "Push day", "Pull day", "Full body", "Core and mobility"]


# ---------------------------------------------------------------- the path graph

class Graph:
    """Walkable/rideable network in local metres, built from Overpass ``out body`` + node skeleton."""

    def __init__(self, osm: dict, kinds: str):
        allowed = set(kinds.split("|"))
        nodes = {e["id"]: (e["lat"], e["lon"]) for e in osm["elements"] if e["type"] == "node"}
        self.xy: dict[int, tuple[float, float]] = {}
        self.adj: dict[int, list[tuple[int, float]]] = {}
        park: set[int] = set()  # nodes on paths and drives, where waypoints snap to
        for w in osm["elements"]:
            if w["type"] != "way" or w.get("tags", {}).get("highway") not in allowed:
                continue
            tags = w.get("tags", {})
            if tags.get("access") in ("private", "no"):
                continue
            # prefer the park's own paths and drives over street sidewalks and roads
            cost = 3.0 if tags.get("footway") == "sidewalk" or tags["highway"] in ROAD_WAYS else 1.0
            ids = [n for n in w["nodes"] if n in nodes]
            if cost == 1.0:
                park.update(ids)
            for a, b in zip(ids, ids[1:]):
                pa, pb = self._xy(a, nodes), self._xy(b, nodes)
                d = cost * math.hypot(pb[0] - pa[0], pb[1] - pa[1])
                self.adj.setdefault(a, []).append((b, d))
                self.adj.setdefault(b, []).append((a, d))
        ids = [i for i in self.adj if i in park] or list(self.adj)
        self._ids = np.array(ids)
        self._pts = np.array([self.xy[i] for i in ids]) if ids else np.zeros((0, 2))

    def _xy(self, nid, nodes):
        if nid not in self.xy:
            x, y = FRAME.to_xy(*nodes[nid])
            self.xy[nid] = (float(x), float(y))
        return self.xy[nid]

    def nearest(self, lat: float, lon: float) -> int:
        x, y = FRAME.to_xy(lat, lon)
        i = int(np.argmin((self._pts[:, 0] - x) ** 2 + (self._pts[:, 1] - y) ** 2))
        return int(self._ids[i])

    def path(self, a: int, b: int) -> list[int]:
        """Dijkstra shortest path between two node ids."""
        dist, prev, todo = {a: 0.0}, {}, [(0.0, a)]
        while todo:
            d, u = heapq.heappop(todo)
            if u == b:
                break
            if d > dist.get(u, math.inf):
                continue
            for v, w in self.adj.get(u, ()):
                nd = d + w
                if nd < dist.get(v, math.inf):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(todo, (nd, v))
        if b not in dist:
            raise ValueError("no path between waypoints")
        out = [b]
        while out[-1] != a:
            out.append(prev[out[-1]])
        return out[::-1]

    def route(self, waypoints: list[tuple[float, float]]) -> np.ndarray:
        """(n, 2) local metres along shortest paths through the waypoints."""
        ids = [self.nearest(*w) for w in waypoints]
        nodes: list[int] = []
        for a, b in zip(ids, ids[1:]):
            seg = self.path(a, b)
            nodes += seg if not nodes else seg[1:]
        return np.array([self.xy[n] for n in nodes])


def overpass_query() -> str:
    s, w, n, e = BBOX
    return (f'[out:json][timeout:120];way["highway"~"^({FOOT_WAYS}|{BIKE_WAYS})$"]({s},{w},{n},{e});'
            "out body;>;out skel qt;")


# ---------------------------------------------------------------- synthetic streams

def _densify(xy: np.ndarray, step: float = 2.0) -> np.ndarray:
    out = [xy[0]]
    for a, b in zip(xy, xy[1:]):
        n = max(1, int(math.ceil(math.hypot(*(b - a)) / step)))
        out.extend(a + (b - a) * (k / n) for k in range(1, n + 1))
    return np.array(out)


def _smooth_profile(alt: np.ndarray) -> np.ndarray:
    """Bare-earth terrain drops under bridges and jumps at walls; a runner's altitude doesn't."""
    if len(alt) < 31:
        return alt
    pad = np.pad(alt, 15, mode="edge")
    med = np.median(np.lib.stride_tricks.sliding_window_view(pad, 31), axis=1)  # ~60 m at 2 m spacing
    return np.convolve(np.pad(med, 10, mode="edge"), np.ones(21) / 21, "valid")


def synth_streams(xy: np.ndarray, *, speed: float, rng: random.Random, kind: str,
                  intervals: bool = False, elev=None) -> dict[str, list]:
    """Second-by-second streams along a route at a base speed (m/s), with realistic wobble."""
    pts = _densify(xy)
    seg = np.hypot(*np.diff(pts, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    alt = _smooth_profile(np.array([elev(x, y) for x, y in pts])) if elev else np.zeros(len(pts))
    # speed: slow swell, AR(1) noise, slower uphill, optional 400 m repeats
    phase, noise, v = rng.uniform(0, 6.28), 0.0, np.empty(len(pts))
    for i, d in enumerate(cum):
        noise = 0.97 * noise + rng.gauss(0, 0.006)
        lo, hi = max(i - 8, 0), min(i + 8, len(alt) - 1)
        grade = max(-0.1, min(0.1, (alt[hi] - alt[lo]) / max(1.0, cum[hi] - cum[lo])))
        f = 1 + 0.035 * math.sin(d / 700 + phase) + noise - 2.5 * grade
        if intervals:
            f *= 1.22 if int(d // 400) % 2 else 0.86
        v[i] = max(0.6, speed * f)
    t = np.concatenate([[0.0], np.cumsum(seg / v[1:])])
    ts = np.arange(0, int(t[-1]) + 1)
    x = np.interp(ts, t, pts[:, 0]); y = np.interp(ts, t, pts[:, 1])
    dist = np.interp(ts, t, cum); alt_s = np.interp(ts, t, alt)
    vel = np.gradient(dist).clip(0, None)
    grade = np.gradient(alt_s) / np.maximum(vel, 0.3) * 100
    lat, lon = FRAME.to_latlon(x, y)
    out = {"time": ts.tolist(), "latlng": np.column_stack([lat, lon]).round(6).tolist(),
           "distance": dist.round(1).tolist(), "altitude": alt_s.round(1).tolist(),
           "velocity_smooth": np.convolve(vel, np.ones(5) / 5, "same").round(2).tolist(),
           "grade_smooth": np.clip(np.convolve(grade, np.ones(9) / 9, "same"), -20, 20).round(1).tolist(),
           "moving": [True] * len(ts)}
    # heart rate lags effort; cadence (per leg) for foot activities
    base, gain = {"run": (118, 13), "walk": (92, 9), "ride": (108, 4.2)}[kind]
    hr, out_hr = base, []
    for vi, gi in zip(out["velocity_smooth"], out["grade_smooth"]):
        target = base + gain * vi + 1.2 * max(gi, 0)
        hr += (target - hr) / 25
        out_hr.append(round(min(196, hr + rng.gauss(0, 0.8))))
    out["heartrate"] = out_hr
    if kind != "ride":
        out["cadence"] = [round(min(96, 72 + 4.5 * vi + rng.gauss(0, 0.8))) for vi in out["velocity_smooth"]]
    return out


# ---------------------------------------------------------------- the year of training

def plan(end: datetime, rng: random.Random, days: int = 365) -> list[dict]:
    """Which activity happens when: ~3-4 runs, 2 walks, 2 lifts a week; rides in the warm months."""
    out = []
    start = end - timedelta(days=days)
    for k in range(days):
        day = start + timedelta(days=k)
        warm = day.month in (5, 6, 7, 8, 9, 10)
        progress = k / days
        wd = day.weekday()
        if wd == 6 and rng.random() < 0.85:
            out.append({"day": day, "route": "full_loop" if rng.random() < 0.7 else "upper", "progress": progress, "hour": 8})
        elif wd in (1, 3) and rng.random() < 0.8:
            out.append({"day": day, "route": rng.choice(["reservoir", "lower_loop", "reservoir"]), "progress": progress, "hour": 7})
        elif wd == 4 and rng.random() < 0.55:
            out.append({"day": day, "route": "intervals", "progress": progress, "hour": 18})
        if wd == 5 and warm and rng.random() < 0.7:
            out.append({"day": day, "route": "ride_loop", "progress": progress, "hour": 9, "laps": rng.choice([1, 2, 2, 3])})
        if wd in (2, 5) and rng.random() < 0.6:
            out.append({"day": day, "route": rng.choice(["walk_lawn", "walk_lower"]), "progress": progress, "hour": 19})
        if wd in (0, 3) and rng.random() < 0.75:
            out.append({"day": day, "strength": True, "progress": progress, "hour": 12})
    return out


def _v3(aid: int, name: str, sport: str, start_local: datetime, streams: dict | None, moving_s: float,
        description: str) -> dict:
    """A Strava-API-v3-shaped activity, so demo data goes through the same import path."""
    start_utc = start_local.replace(tzinfo=TZ).astimezone(timezone.utc)
    a = {"id": aid, "name": name, "sport_type": sport, "description": description,
         "start_date": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
         "start_date_local": start_local.strftime("%Y-%m-%dT%H:%M:%SZ"),
         "timezone": "(GMT-05:00) America/New_York", "moving_time": moving_s, "elapsed_time": moving_s,
         "distance": 0.0, "total_elevation_gain": 0.0, "map": {"summary_polyline": ""},
         "location_city": "New York", "location_state": "New York"}
    if streams:
        d, alt, hr = streams["distance"], np.array(streams["altitude"]), streams["heartrate"]
        xy = np.column_stack(FRAME.to_xy(*np.array(streams["latlng"]).T))
        rough = simplify(xy, 3.0)
        lat, lon = FRAME.to_latlon(rough[:, 0], rough[:, 1])
        a.update(distance=d[-1], average_speed=d[-1] / max(1, moving_s), max_speed=max(streams["velocity_smooth"]),
                 total_elevation_gain=float(np.clip(np.diff(np.convolve(alt, np.ones(15) / 15, "valid")), 0, None).sum()),
                 average_heartrate=round(float(np.mean(hr)), 1), max_heartrate=float(max(hr)),
                 map={"summary_polyline": encode_polyline(list(zip(lat, lon)))})
    return a


def generate(conn: sqlite3.Connection, foot: Graph, bike: Graph, *, end: datetime | None = None,
             seed: int = 7, days: int = 365, elev=None, progress=lambda msg, frac=None: None) -> int:
    """Write a year of demo activities into ``conn``. Returns how many were created."""
    rng = random.Random(seed)
    end = end or datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    sched = plan(end, rng, days)
    routes: dict[tuple[str, int], np.ndarray] = {}
    for i, item in enumerate(sched):
        progress(f"Making demo activity {i + 1}/{len(sched)}", (i + 1) / len(sched))
        when = item["day"].replace(hour=item["hour"], minute=rng.randrange(0, 50))
        aid = 1_000_000 + i
        if item.get("strength"):
            mins = rng.randint(40, 75)
            a = _v3(aid, rng.choice(STRENGTH_TITLES), "WeightTraining", when, None, mins * 60, "Gym session.")
            _store(conn, a, {})
            continue
        cat, wps, titles = ROUTES[item["route"]]
        laps = item.get("laps", 1)
        key = (item["route"], laps)
        if key not in routes:
            pts = [P[w] for w in wps * laps]
            try:
                routes[key] = (bike if cat == "ride" else foot).route(pts)
            except ValueError:  # the drives aren't connected in OSM here: ride the paths instead
                routes[key] = foot.route(pts)
        p = item["progress"]
        if cat == "run":
            pace_mi = (560 - 70 * p) * (1.07 if item["route"] in ("full_loop", "upper") else 1.0)  # s/mile, getting fitter
            speed = 1609.344 / (pace_mi * rng.uniform(0.96, 1.04))
            sport = "Run"
        elif cat == "walk":
            speed, sport = rng.uniform(1.35, 1.55), "Walk"
        else:
            speed, sport = rng.uniform(6.2, 7.4) + 0.6 * p, "Ride"
        st = synth_streams(routes[key], speed=speed, rng=rng, kind=cat, intervals=item["route"] == "intervals", elev=elev)
        desc = rng.choice(["", "Felt good.", "Windy on the west side.", "Legs heavy today.", "Perfect weather.",
                           "Crowded around the reservoir.", "Negative split."])
        a = _v3(aid, rng.choice(titles), sport, when, st, float(st["time"][-1]), desc)
        _store(conn, a, st)
    sync.assign_regions(conn)
    return len(sched)


def _store(conn: sqlite3.Connection, a: dict, streams: dict) -> None:
    row = sync.normalize_activity(a)
    row.update(source=SOURCE, has_detail=1, streams_checked=1)
    aid = db.upsert_activity(conn, row)
    streams_db = {k: v for k, v in streams.items()}
    sync.ingest_streams(conn, db.get_activity(conn, aid), streams_db)


def is_demo(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM activities WHERE source = ? LIMIT 1", (SOURCE,)).fetchone() is not None


def world_elevation(cache_dir):
    """Elevation (m) at demo-frame metres, from a built world's heightmap (same centre as the frame)."""
    from pathlib import Path
    import json
    cache_dir = Path(cache_dir)
    world = json.loads((cache_dir / "world.json").read_text(encoding="utf-8"))
    nx, ny = world["terrain"]["grid"]
    s = world["terrain"]["spacing_m"]
    h = np.fromfile(cache_dir / "heightmap.f32", dtype="<f4").reshape(ny, nx)
    cx, cy = FRAME.to_xy(*world["center"])
    W, H = (nx - 1) * s, (ny - 1) * s

    def elev(x: float, y: float) -> float:
        u = min(max((x - float(cx) + W / 2) / s, 0), nx - 1.001)
        v = min(max((H / 2 - (y - float(cy))) / s, 0), ny - 1.001)
        i, j = int(u), int(v)
        fu, fv = u - i, v - j
        return float(h[j, i] * (1 - fu) * (1 - fv) + h[j, i + 1] * fu * (1 - fv)
                     + h[j + 1, i] * (1 - fu) * fv + h[j + 1, i + 1] * fu * fv)
    return elev
