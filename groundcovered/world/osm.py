"""OpenStreetMap via Overpass: query, mirror retry, and conversion to local-metre features."""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx
import numpy as np

from groundcovered.geo import LocalFrame, simplify

OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
USER_AGENT = "groundcovered/0.1 (+https://github.com/jrkubic/ground-covered)"

ROAD_CLASSES = {
    **dict.fromkeys(
        ("motorway", "trunk", "primary", "secondary", "motorway_link", "trunk_link", "primary_link", "secondary_link"),
        "major",
    ),
    **dict.fromkeys(("tertiary", "tertiary_link", "residential", "unclassified", "living_street", "road"), "minor"),
    "service": "service",
    **dict.fromkeys(("footway", "path", "cycleway", "pedestrian", "steps", "bridleway"), "path"),
    "track": "track",
}
ROAD_WIDTHS = {"major": 10.0, "minor": 7.0, "service": 4.0, "path": 2.0, "track": 3.0}
RUNNING_TRACK_WIDTH = 7.0
WATERWAY_WIDTHS = {"river": 12.0, "canal": 8.0, "stream": 3.0, "ditch": 1.5, "drain": 1.5}
GREEN_LANDUSE = {"grass", "meadow", "forest", "recreation_ground", "village_green"}
GREEN_LEISURE = {"park", "golf_course", "pitch"}

LINE_TOLERANCE_M = 0.5
AREA_TOLERANCE_M = 1.0
BUILDING_TOLERANCE_M = 0.2

MINOR_AMENITIES = {
    "parking", "parking_space", "parking_entrance", "bicycle_parking", "fuel", "atm", "bench", "toilets",
    "vending_machine", "waste_basket", "car_wash", "charging_station", "post_box", "recycling", "shelter",
    "drinking_water", "telephone", "fast_food", "dentist", "doctors", "bar", "pub",
}
NOTABLE_AMENITIES = {"library", "townhall", "hospital", "courthouse"}


class OverpassError(RuntimeError):
    """Raised when every Overpass attempt failed."""


@dataclass
class OsmBuilding:
    """A building footprint in local metres (open rings) with its OSM tags."""

    outer: np.ndarray
    holes: list[np.ndarray]
    tags: dict


@dataclass
class OsmFeatures:
    roads: list[dict] = field(default_factory=list)
    water: list[np.ndarray] = field(default_factory=list)
    waterways: list[dict] = field(default_factory=list)
    green: list[np.ndarray] = field(default_factory=list)
    buildings: list[OsmBuilding] = field(default_factory=list)
    landmarks: list[dict] = field(default_factory=list)


# --- query and fetch --------------------------------------------------------------------


def build_query(bbox, timeout_s: int = 180) -> str:
    """Overpass QL for everything the world needs inside ``bbox`` = (s, w, n, e)."""
    s, w, n, e = bbox
    bb = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
    mp = '["type"="multipolygon"]'
    named = '["name"]'
    return (
        f"[out:json][timeout:{timeout_s}];("
        f'way["highway"]({bb});'
        f'way["waterway"]({bb});'
        f'way["natural"="water"]({bb});relation{mp}["natural"="water"]({bb});'
        f'way["landuse"="reservoir"]({bb});'
        f'way["landuse"~"^(grass|meadow|forest|recreation_ground|village_green)$"]({bb});'
        f'relation{mp}["landuse"~"^(grass|meadow|forest|recreation_ground)$"]({bb});'
        f'way["natural"="wood"]({bb});relation{mp}["natural"="wood"]({bb});'
        f'way["leisure"~"^(park|golf_course|pitch|track|stadium|nature_reserve)$"]({bb});'
        f'relation{mp}["leisure"~"^(park|golf_course|nature_reserve)$"]({bb});'
        f'way["building"]({bb});relation{mp}["building"]({bb});'
        f'node{named}["amenity"]({bb});node{named}["leisure"]({bb});node{named}["tourism"]({bb});'
        f'node{named}["historic"]({bb});node{named}["place"]({bb});node{named}["shop"]({bb});'
        f'way{named}["amenity"]({bb});way{named}["tourism"]({bb});way{named}["historic"]({bb});'
        f'way{named}["shop"]({bb});'
        ");out geom;"
    )


def fetch_overpass(
    query: str,
    http: httpx.Client,
    *,
    attempts: int = 6,
    mirrors: tuple[str, ...] = OVERPASS_MIRRORS,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, str, str], None] = lambda attempt, url, err: None,
) -> dict:
    """POST ``query`` to Overpass, rotating mirrors with exponential backoff.

    A 200 response whose ``remark`` reports a runtime error (timeout, out of memory) is
    partial data and counts as a failure. Raises OverpassError after ``attempts`` tries.
    """
    errors: list[str] = []
    for attempt in range(attempts):
        url = mirrors[attempt % len(mirrors)]
        try:
            resp = http.post(
                url,
                data={"data": query},
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=httpx.Timeout(240.0, connect=20.0),
            )
            resp.raise_for_status()
            data = resp.json()
            remark = str(data.get("remark", ""))
            if "error" in remark.lower():
                raise OverpassError(remark[:200])
            if "elements" not in data:
                raise OverpassError("response has no elements")
            return data
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:160]}"
            errors.append(f"{url}: {err}")
            on_retry(attempt + 1, url, err)
            if attempt + 1 < attempts:
                sleep(min(60.0, 4.0 * 2**attempt))
    raise OverpassError("all Overpass attempts failed: " + " | ".join(errors))


# --- small parsers ----------------------------------------------------------------------

_FEET_INCHES = re.compile(r"^(\d+(?:\.\d+)?)\s*'\s*(?:(\d+(?:\.\d+)?)\s*(?:\"|'')?)?$")
_METRES = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:m|meters?|metres?)?$")
_FEET = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)$")


def parse_length(value) -> float | None:
    """Parse an OSM length tag ("12", "12 m", "40'", "40'6\"", "40 ft", "12,5") to metres.

    Returns None for junk, non-positive values or anything above 1000 m.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
    else:
        text = str(value).split(";")[0].strip().lower().replace(",", ".")
        if m := _FEET_INCHES.match(text):
            v = float(m.group(1)) * 0.3048 + float(m.group(2) or 0) * 0.0254
        elif m := _FEET.match(text):
            v = float(m.group(1)) * 0.3048
        elif m := _METRES.match(text):
            v = float(m.group(1))
        else:
            return None
    if not math.isfinite(v) or v <= 0 or v > 1000:
        return None
    return v


def parse_number(value) -> float | None:
    """First number in a tag value ("3", "2;3", "2.5"), or None."""
    if value is None:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(value).split(";")[0])
    return float(m.group(1)) if m else None


def road_class(tags: dict) -> str | None:
    """Map OSM tags to a road class, or None if the way is not a drawable road/path."""
    if tags.get("leisure") == "track":
        return "track"
    hw = tags.get("highway")
    if hw is None or tags.get("area") == "yes":
        return None
    return ROAD_CLASSES.get(hw)


def road_width(tags: dict, cls: str) -> float:
    """Road width in metres: ``width`` tag, else lanes * 3.3, else a per-class default."""
    if tags.get("leisure") == "track" and "highway" not in tags:
        return parse_length(tags.get("width")) or RUNNING_TRACK_WIDTH
    if (w := parse_length(tags.get("width"))) and w < 60:
        return w
    lanes = parse_number(tags.get("lanes"))
    if lanes and 0 < lanes <= 12:
        return lanes * 3.3
    return ROAD_WIDTHS[cls]


# --- geometry helpers -------------------------------------------------------------------


def polygon_area(ring: np.ndarray) -> float:
    """Signed shoelace area of an open ring (positive = counter-clockwise)."""
    x, y = ring[:, 0], ring[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def polygon_centroid(ring: np.ndarray) -> tuple[float, float]:
    """Area centroid of an open ring; falls back to the vertex mean for degenerate rings."""
    x, y = ring[:, 0], ring[:, 1]
    xr, yr = np.roll(x, -1), np.roll(y, -1)
    cross = x * yr - xr * y
    a = cross.sum() / 2
    if abs(a) < 1e-9:
        return float(x.mean()), float(y.mean())
    return float(((x + xr) * cross).sum() / (6 * a)), float(((y + yr) * cross).sum() / (6 * a))


def point_in_polygon(px: float, py: float, ring: np.ndarray) -> bool:
    """Even-odd ray-casting test for an open ring of shape (n, 2)."""
    x, y = ring[:, 0], ring[:, 1]
    xj, yj = np.roll(x, 1), np.roll(y, 1)
    crosses = (y > py) != (yj > py)
    with np.errstate(divide="ignore", invalid="ignore"):
        xint = (xj - x) * (py - y) / (yj - y) + x
    return bool(np.count_nonzero(crosses & (px < xint)) % 2)


def line_midpoint(pts: np.ndarray) -> tuple[float, float]:
    """Point halfway along a polyline."""
    seg = np.hypot(*np.diff(pts, axis=0).T)
    total = seg.sum()
    if total <= 0:
        return float(pts[0, 0]), float(pts[0, 1])
    k = int(np.searchsorted(np.cumsum(seg), total / 2))
    k = min(k, len(seg) - 1)
    before = seg[:k].sum()
    t = (total / 2 - before) / seg[k] if seg[k] > 0 else 0.0
    p = pts[k] + (pts[k + 1] - pts[k]) * t
    return float(p[0]), float(p[1])


def clip_polyline(pts: np.ndarray, half_w: float, half_h: float) -> list[np.ndarray]:
    """Clip a polyline to the rectangle |x|<=half_w, |y|<=half_h (Liang-Barsky per segment)."""
    out: list[np.ndarray] = []
    cur: list[np.ndarray] = []
    for a, b in zip(pts[:-1], pts[1:]):
        d = b - a
        t0, t1 = 0.0, 1.0
        ok = True
        for p, q in ((-d[0], a[0] + half_w), (d[0], half_w - a[0]), (-d[1], a[1] + half_h), (d[1], half_h - a[1])):
            if p == 0:
                if q < 0:
                    ok = False
                    break
                continue
            r = q / p
            if p < 0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
            if t0 > t1:
                ok = False
                break
        if not ok:
            if len(cur) >= 2:
                out.append(np.array(cur))
            cur = []
            continue
        start, end = a + d * t0, a + d * t1
        if not cur or t0 > 0:
            if len(cur) >= 2:
                out.append(np.array(cur))
            cur = [start]
        cur.append(end)
        if t1 < 1:
            out.append(np.array(cur))
            cur = []
    if len(cur) >= 2:
        out.append(np.array(cur))
    return out


def clip_polygon(ring: np.ndarray, half_w: float, half_h: float) -> np.ndarray:
    """Sutherland-Hodgman clip of an open ring to the centred rectangle."""
    pts = [tuple(p) for p in ring]
    for axis, sign, limit in ((0, -1, half_w), (0, 1, half_w), (1, -1, half_h), (1, 1, half_h)):
        if not pts:
            break

        def inside(p, axis=axis, sign=sign, limit=limit):
            return sign * p[axis] <= limit

        def cut(p, q, axis=axis, sign=sign, limit=limit):
            t = (sign * limit - p[axis]) / (q[axis] - p[axis])
            return (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)

        src, pts = pts, []
        for i, cur in enumerate(src):
            prev = src[i - 1]
            if inside(cur):
                if not inside(prev):
                    pts.append(cut(prev, cur))
                pts.append(cur)
            elif inside(prev):
                pts.append(cut(prev, cur))
    return np.array(pts, dtype=float).reshape(-1, 2)


def simplify_ring(ring: np.ndarray, tol: float) -> np.ndarray:
    """Douglas-Peucker an open ring (keeping at least a triangle)."""
    if len(ring) <= 4:
        return ring
    closed = simplify(np.vstack([ring, ring[:1]]), tol)[:-1]
    return closed if len(closed) >= 3 else ring


def assemble_rings(segments: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Join multipolygon member ways end-to-end into closed rings (returned open).

    Unclosable leftovers (members outside the downloaded extent) are dropped.
    """
    rings: list[list[tuple[float, float]]] = []
    pending: list[list[tuple[float, float]]] = []
    for seg in segments:
        if len(seg) < 2:
            continue
        if seg[0] == seg[-1]:
            if len(seg) >= 4:
                rings.append(seg[:-1])
        else:
            pending.append(list(seg))
    while pending:
        cur = pending.pop()
        grown = True
        while cur[0] != cur[-1] and grown:
            grown = False
            for i, seg in enumerate(pending):
                if seg[0] == cur[-1]:
                    cur = cur + seg[1:]
                elif seg[-1] == cur[-1]:
                    cur = cur + seg[::-1][1:]
                elif seg[-1] == cur[0]:
                    cur = seg[:-1] + cur
                elif seg[0] == cur[0]:
                    cur = seg[::-1][:-1] + cur
                else:
                    continue
                pending.pop(i)
                grown = True
                break
        if cur[0] == cur[-1] and len(cur) >= 4:
            rings.append(cur[:-1])
    return rings


# --- landmarks --------------------------------------------------------------------------


def classify_landmark(tags: dict, area_m2: float = 0.0) -> tuple[str, int] | None:
    """(kind, rank) for a named feature, rank 0 = most important; None if not a landmark."""
    place = tags.get("place")
    amenity = tags.get("amenity")
    leisure = tags.get("leisure")
    tourism = tags.get("tourism")
    if place:
        if place in ("city", "town"):
            return "place", 0
        if place in ("village", "suburb"):
            return "place", 1
        if place in ("neighbourhood", "quarter", "hamlet"):
            return "place", 2
        return "place", 3
    if leisure == "stadium" or tags.get("building") == "stadium":
        return "stadium", 0
    if amenity in ("school", "college", "university"):
        return "school", 0
    if amenity == "kindergarten":
        return "school", 2
    if leisure == "track" or (leisure == "pitch" and tags.get("sport") in ("running", "athletics")):
        return "track", 1
    if tags.get("natural") == "water" or tags.get("landuse") == "reservoir":
        return "water", 0 if area_m2 >= 10_000 else 1
    if tags.get("waterway") in ("river", "canal"):
        return "water", 1
    if tags.get("waterway") == "stream":
        return "water", 3
    if leisure in ("park", "nature_reserve", "golf_course") or tags.get("landuse") == "recreation_ground":
        return "park", 0 if area_m2 >= 40_000 else 1
    if amenity == "place_of_worship":
        return "worship", 1
    if amenity in NOTABLE_AMENITIES:
        return "amenity", 1
    if tags.get("historic"):
        return "historic", 2
    if amenity in MINOR_AMENITIES:
        return "amenity", 3
    if amenity:
        return "amenity", 2
    if tags.get("shop"):
        return "shop", 2
    if tourism in ("museum", "attraction", "zoo", "theme_park", "gallery"):
        return "amenity", 2
    if tourism:
        return "amenity", 3
    if leisure in ("sports_centre", "garden", "recreation_ground"):
        return "park", 2
    if leisure:
        return "park", 3
    return None


def rank_landmarks(candidates: list[dict], *, dedupe_m: float = 150.0, cap: int = 300) -> list[dict]:
    """Sort by rank (then size), drop same-name duplicates within ``dedupe_m``, cap the list."""
    ordered = sorted(candidates, key=lambda c: (c["rank"], -c.get("_area", 0.0)))
    kept: list[dict] = []
    seen: dict[str, list[tuple[float, float]]] = {}
    for c in ordered:
        key = c["name"].casefold()
        prev = seen.setdefault(key, [])
        if any(math.hypot(c["x"] - x, c["y"] - y) < dedupe_m for x, y in prev):
            continue
        prev.append((c["x"], c["y"]))
        kept.append({k: v for k, v in c.items() if not k.startswith("_")})
        if len(kept) >= cap:
            break
    return kept


# --- conversion -------------------------------------------------------------------------


def _xy(frame: LocalFrame, geometry: list[dict]) -> np.ndarray:
    lat = [g["lat"] for g in geometry]
    lon = [g["lon"] for g in geometry]
    x, y = frame.to_xy(lat, lon)
    return np.column_stack([x, y])


def _latlon_list(geometry: list[dict] | None) -> list[tuple[float, float]]:
    return [(g["lat"], g["lon"]) for g in (geometry or []) if g]


def _is_closed(el: dict) -> bool:
    nodes = el.get("nodes")
    if nodes and len(nodes) >= 4:
        return nodes[0] == nodes[-1]
    geom = el.get("geometry") or []
    return len(geom) >= 4 and geom[0]["lat"] == geom[-1]["lat"] and geom[0]["lon"] == geom[-1]["lon"]


def _relation_rings(frame: LocalFrame, el: dict) -> list[tuple[np.ndarray, list[np.ndarray]]]:
    """(outer, holes) pairs in local metres for a multipolygon relation."""
    outers_ll = assemble_rings(
        [_latlon_list(m.get("geometry")) for m in el.get("members", []) if m.get("type") == "way" and m.get("role") in ("outer", "")]
    )
    inners_ll = assemble_rings(
        [_latlon_list(m.get("geometry")) for m in el.get("members", []) if m.get("type") == "way" and m.get("role") == "inner"]
    )

    def to_xy(ring):
        x, y = frame.to_xy([p[0] for p in ring], [p[1] for p in ring])
        return np.column_stack([x, y])

    outers = [(to_xy(r), []) for r in outers_ll]
    for ring in inners_ll:
        inner = to_xy(ring)
        for outer, holes in outers:
            if point_in_polygon(inner[0, 0], inner[0, 1], outer):
                holes.append(inner)
                break
    return outers


def _is_green(tags: dict) -> bool:
    return (
        tags.get("landuse") in GREEN_LANDUSE
        or tags.get("natural") == "wood"
        or tags.get("leisure") in GREEN_LEISURE
    )


def _is_water(tags: dict) -> bool:
    return tags.get("natural") == "water" or tags.get("landuse") == "reservoir" or tags.get("waterway") == "riverbank"


def parse_osm(data: dict, frame: LocalFrame, size_m: tuple[float, float]) -> OsmFeatures:
    """Convert Overpass ``out geom`` JSON into local-metre features clipped to the region.

    ``size_m`` is (width, height) of the region rectangle centred on ``frame``'s origin.
    Buildings are kept when their centroid lies inside; lines and areas are clipped.
    """
    half_w, half_h = size_m[0] / 2, size_m[1] / 2
    out = OsmFeatures()
    candidates: list[dict] = []
    longest_line_label: dict[str, dict] = {}

    def inside(x: float, y: float) -> bool:
        return abs(x) <= half_w and abs(y) <= half_h

    def add_area(target: list[np.ndarray], ring: np.ndarray) -> None:
        clipped = clip_polygon(ring, half_w, half_h)
        if len(clipped) >= 3 and abs(polygon_area(clipped)) > 1.0:
            target.append(simplify_ring(clipped, AREA_TOLERANCE_M))

    def add_building(outer: np.ndarray, holes: list[np.ndarray], tags: dict) -> None:
        if len(outer) < 3 or abs(polygon_area(outer)) < 2.0:
            return
        cx, cy = polygon_centroid(outer)
        if not inside(cx, cy):
            return
        out.buildings.append(
            OsmBuilding(
                simplify_ring(outer, BUILDING_TOLERANCE_M),
                [simplify_ring(h, BUILDING_TOLERANCE_M) for h in holes if len(h) >= 3],
                tags,
            )
        )

    def add_landmark(tags: dict, x: float, y: float, area: float, line_len: float = 0.0) -> None:
        name = (tags.get("name") or "").strip()
        if not name or not inside(x, y):
            return
        kind_rank = classify_landmark(tags, area)
        if kind_rank is None:
            return
        cand = {"name": name, "kind": kind_rank[0], "x": x, "y": y, "rank": kind_rank[1], "_area": area}
        if line_len > 0:
            # One label per named river/stream: the longest segment's midpoint.
            prev = longest_line_label.get(name)
            if prev is None or line_len > prev["_len"]:
                longest_line_label[name] = {**cand, "_len": line_len}
            return
        candidates.append(cand)

    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        kind = el.get("type")
        if kind == "node":
            if "lat" in el:
                x, y = frame.to_xy(el["lat"], el["lon"])
                add_landmark(tags, float(x), float(y), 0.0)
            continue

        if kind == "relation":
            if tags.get("type") != "multipolygon":
                continue
            rings = _relation_rings(frame, el)
            if not rings:
                continue
            if "building" in tags:
                for outer, holes in rings:
                    add_building(outer, holes, tags)
            elif _is_water(tags):
                for outer, _ in rings:
                    add_area(out.water, outer)
            elif _is_green(tags):
                for outer, _ in rings:
                    add_area(out.green, outer)
            biggest = max(rings, key=lambda r: abs(polygon_area(r[0])))[0]
            add_landmark(tags, *polygon_centroid(biggest), sum(abs(polygon_area(r[0])) for r in rings))
            continue

        if kind != "way" or len(el.get("geometry") or []) < 2:
            continue
        pts = _xy(frame, el["geometry"])
        closed = _is_closed(el)
        ring = pts[:-1] if closed else None
        area = abs(polygon_area(ring)) if ring is not None and len(ring) >= 3 else 0.0

        if cls := road_class(tags):
            width = round(road_width(tags, cls), 1)
            for part in clip_polyline(pts, half_w, half_h):
                part = simplify(part, LINE_TOLERANCE_M)
                if len(part) >= 2:
                    out.roads.append({"cls": cls, "w": width, "pts": part})
        elif "building" in tags and ring is not None and tags.get("building") != "no":
            add_building(ring, [], tags)
            if tags.get("building") == "stadium" or any(
                k in tags for k in ("amenity", "leisure", "shop", "tourism", "historic")
            ):
                add_landmark(tags, *polygon_centroid(ring), area)
            continue
        elif _is_water(tags) and ring is not None:
            add_area(out.water, ring)
        elif (ww := tags.get("waterway")) and not closed and ww in WATERWAY_WIDTHS:
            width = round(parse_length(tags.get("width")) or WATERWAY_WIDTHS[ww], 1)
            for part in clip_polyline(pts, half_w, half_h):
                part = simplify(part, LINE_TOLERANCE_M)
                if len(part) >= 2:
                    out.waterways.append({"w": width, "pts": part})
            if tags.get("name"):
                seg = float(np.hypot(*np.diff(pts, axis=0).T).sum())
                add_landmark(tags, *line_midpoint(pts), 0.0, line_len=seg)
            continue
        elif _is_green(tags) and ring is not None:
            add_area(out.green, ring)

        if "highway" in tags:
            continue  # street names are not landmarks
        if ring is not None and len(ring) >= 3:
            add_landmark(tags, *polygon_centroid(ring), area)
        else:
            add_landmark(tags, *line_midpoint(pts), 0.0)

    for cand in longest_line_label.values():
        cand.pop("_len", None)
        candidates.append(cand)
    out.landmarks = rank_landmarks(candidates)
    return out
