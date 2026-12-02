"""Building heights: OSM tags, Microsoft Global ML Building Footprints, and type defaults."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import httpx
import numpy as np

from groundcovered.geo import LocalFrame
from groundcovered.world.osm import (
    BUILDING_TOLERANCE_M,
    OsmBuilding,
    parse_length,
    parse_number,
    point_in_polygon,
    polygon_area,
    polygon_centroid,
    simplify_ring,
)
from groundcovered.world.terrain import sample_grid

MS_INDEX_URL = "https://minedbuildings.z5.web.core.windows.net/global-buildings/dataset-links.csv"
MS_ZOOM = 9
LEVEL_HEIGHT_M = 3.2
ROOF_LEVEL_HEIGHT_M = 1.5
MIN_MS_AREA_M2 = 6.0
MIN_MS_HEIGHT_M = 2.5  # ML heights below this are noise for extrusion

DEFAULT_HEIGHTS = {
    **dict.fromkeys(("house", "detached", "residential", "semidetached_house"), 6.5),
    **dict.fromkeys(("garage", "garages", "shed", "carport"), 3.0),
    "apartments": 12.0,
    **dict.fromkeys(("commercial", "retail", "office"), 8.0),
    **dict.fromkeys(("industrial", "warehouse"), 9.0),
    "church": 12.0,
    "school": 9.0,
}
FALLBACK_HEIGHT_M = 6.0

# First coordinate of a GeoJSON Polygon line, for a cheap bbox prefilter before json.loads.
_FIRST_COORD = re.compile(rb'"coordinates"\s*:\s*\[\s*\[\s*\[\s*(-?[\d.eE+-]+)\s*,\s*(-?[\d.eE+-]+)')


class MsDataError(RuntimeError):
    """Raised when the Microsoft building data cannot be obtained."""


# --- heights ----------------------------------------------------------------------------


def parse_height(value) -> float | None:
    """Parse an OSM ``height`` value ("12", "12 m", "40'", "40 ft") to metres; None for junk."""
    return parse_length(value)


def osm_height(tags: dict) -> tuple[float, str] | None:
    """Height from OSM tags: ``height`` -> "osm", ``building:levels`` -> "levels", else None."""
    h = parse_height(tags.get("height")) or parse_height(tags.get("building:height"))
    if h:
        return h, "osm"
    levels = parse_number(tags.get("building:levels"))
    if levels and 0 < levels <= 200:
        roof = parse_number(tags.get("roof:levels")) or 0.0
        return levels * LEVEL_HEIGHT_M + min(roof, 10) * ROOF_LEVEL_HEIGHT_M, "levels"
    return None


def default_height(building: str | None) -> float:
    """Typical height for an OSM ``building=*`` value."""
    return DEFAULT_HEIGHTS.get(building or "", FALLBACK_HEIGHT_M)


def resolve_height(tags: dict, ms_height: float | None = None) -> tuple[float, str]:
    """(height_m, src) by priority: OSM height, OSM levels, Microsoft ML height, type default."""
    if found := osm_height(tags):
        return found
    if ms_height is not None and ms_height > 0:
        return max(ms_height, MIN_MS_HEIGHT_M), "ms"
    return default_height(tags.get("building")), "default"


# --- Microsoft footprints ---------------------------------------------------------------


def tile_xy(lat: float, lon: float, z: int) -> tuple[int, int]:
    """Web Mercator (Bing/XYZ) tile containing the point."""
    n = 2**z
    lat_r = math.radians(max(-85.05112878, min(85.05112878, lat)))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tile_quadkey(x: int, y: int, z: int) -> str:
    digits = []
    for i in range(z, 0, -1):
        mask = 1 << (i - 1)
        digits.append(str((1 if x & mask else 0) + (2 if y & mask else 0)))
    return "".join(digits)


def quadkey(lat: float, lon: float, z: int = MS_ZOOM) -> str:
    """Bing Maps quadkey of the zoom-``z`` tile containing (lat, lon)."""
    return tile_quadkey(*tile_xy(lat, lon, z), z)


def quadkeys_for_bbox(bbox, z: int = MS_ZOOM) -> list[str]:
    """All zoom-``z`` quadkeys whose tiles intersect ``bbox`` = (s, w, n, e)."""
    s, w, n, e = bbox
    x0, y0 = tile_xy(n, w, z)
    x1, y1 = tile_xy(s, e, z)
    return [tile_quadkey(x, y, z) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]


def load_ms_index(http: httpx.Client, ms_dir: Path) -> dict[str, list[str]]:
    """Map quadkey -> file URLs from Microsoft's dataset-links.csv (cached in ``ms_dir``)."""
    path = ms_dir / "dataset-links.csv"
    if not path.exists():
        resp = http.get(MS_INDEX_URL, timeout=httpx.Timeout(120.0, connect=20.0))
        resp.raise_for_status()
        ms_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(resp.content)
        os.replace(tmp, path)
    index: dict[str, list[str]] = defaultdict(list)
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) >= 3 and parts[2].startswith("http"):
            index[parts[1].strip().zfill(MS_ZOOM)].append(parts[2].strip())
    return dict(index)


def ensure_ms_file(url: str, http: httpx.Client, ms_dir: Path) -> Path:
    """Download one footprint file into ``ms_dir`` unless already cached; returns its path."""
    m = re.search(r"quadkey=(\d+)", url)
    name = f"{m.group(1) if m else 'qk'}-{hashlib.sha1(url.encode()).hexdigest()[:10]}.csv.gz"
    path = ms_dir / name
    if path.exists():
        return path
    ms_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with http.stream("GET", url, timeout=httpx.Timeout(300.0, connect=20.0)) as resp:
        resp.raise_for_status()
        expected = int(resp.headers.get("content-length") or 0)
        written = 0
        with open(tmp, "wb") as f:
            for chunk in resp.iter_bytes(1 << 20):
                f.write(chunk)
                written += len(chunk)
    if expected and written != expected:
        tmp.unlink(missing_ok=True)
        raise MsDataError(f"truncated download of {url} ({written}/{expected} bytes)")
    os.replace(tmp, path)
    return path


@dataclass
class MsBuilding:
    """A Microsoft footprint in local metres; ``height`` is None when unknown."""

    ring: np.ndarray
    height: float | None
    cx: float
    cy: float


def read_ms_buildings(
    lines: Iterable[bytes], bbox, frame: LocalFrame, size_m: tuple[float, float]
) -> list[MsBuilding]:
    """Stream-parse GeoJSON lines, keeping polygons whose centroid lies in the region rectangle."""
    s, w, n, e = bbox
    margin = 0.003  # degrees; no footprint is hundreds of metres across
    half_w, half_h = size_m[0] / 2, size_m[1] / 2
    out: list[MsBuilding] = []
    for line in lines:
        m = _FIRST_COORD.search(line)
        if not m:
            continue
        lon, lat = float(m.group(1)), float(m.group(2))
        if not (s - margin <= lat <= n + margin and w - margin <= lon <= e + margin):
            continue
        try:
            feat = json.loads(line)
            geom = feat["geometry"]
            if geom.get("type") != "Polygon":
                continue
            coords = np.asarray(geom["coordinates"][0], dtype=float)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if len(coords) < 4:
            continue
        x, y = frame.to_xy(coords[:-1, 1], coords[:-1, 0])
        ring = np.column_stack([x, y])
        if abs(polygon_area(ring)) < MIN_MS_AREA_M2:
            continue
        cx, cy = polygon_centroid(ring)
        if abs(cx) > half_w or abs(cy) > half_h:
            continue
        h = (feat.get("properties") or {}).get("height")
        height = float(h) if isinstance(h, (int, float)) and h > 0 else None
        out.append(MsBuilding(simplify_ring(ring, BUILDING_TOLERANCE_M), height, cx, cy))
    return out


def fetch_ms_buildings(
    bbox,
    frame: LocalFrame,
    size_m: tuple[float, float],
    http: httpx.Client,
    ms_dir: Path,
    progress: Callable[[str], None] = lambda msg: None,
) -> list[MsBuilding]:
    """Microsoft footprints inside the region. Raises MsDataError if unavailable here."""
    try:
        index = load_ms_index(http, ms_dir)
    except Exception as exc:
        raise MsDataError(f"index download failed: {exc}") from exc
    urls = [u for qk in quadkeys_for_bbox(bbox) for u in index.get(qk, [])]
    if not urls:
        raise MsDataError("no Microsoft building data covers this region")
    out: list[MsBuilding] = []
    for i, url in enumerate(urls, 1):
        progress(f"Downloading building heights ({i}/{len(urls)})")
        try:
            path = ensure_ms_file(url, http, ms_dir)
        except Exception as exc:
            raise MsDataError(f"download failed: {exc}") from exc
        progress(f"Reading building heights ({i}/{len(urls)})")
        try:
            with gzip.open(path, "rb") as f:
                out.extend(read_ms_buildings(f, bbox, frame, size_m))
        except (OSError, EOFError) as exc:
            path.unlink(missing_ok=True)  # corrupt cache; refetch next time
            raise MsDataError(f"corrupt file {path.name}: {exc}") from exc
    return out


# --- merge ------------------------------------------------------------------------------


class GridIndex:
    """Uniform-grid spatial index of axis-aligned boxes."""

    def __init__(self, cell: float = 50.0):
        self.cell = cell
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)

    def _range(self, lo: float, hi: float) -> range:
        return range(math.floor(lo / self.cell), math.floor(hi / self.cell) + 1)

    def add(self, item: int, xmin: float, ymin: float, xmax: float, ymax: float) -> None:
        for i in self._range(xmin, xmax):
            for j in self._range(ymin, ymax):
                self.cells[(i, j)].append(item)

    def query(self, xmin: float, ymin: float, xmax: float | None = None, ymax: float | None = None) -> set[int]:
        xmax = xmin if xmax is None else xmax
        ymax = ymin if ymax is None else ymax
        found: set[int] = set()
        for i in self._range(xmin, xmax):
            for j in self._range(ymin, ymax):
                found.update(self.cells.get((i, j), ()))
        return found


def merge_ms(osm: list[OsmBuilding], ms: list[MsBuilding]) -> tuple[dict[int, float], list[MsBuilding]]:
    """Match Microsoft footprints to OSM buildings.

    Returns (ms_height_by_osm_index, unmatched_ms). An MS footprint matches the OSM building
    containing its centroid; when several match one OSM building, the largest one's height
    wins. An MS footprint is unmatched when its centroid is in no OSM footprint and no OSM
    centroid lies inside it.
    """
    footprints = GridIndex()
    centroids = GridIndex()
    osm_centroids = []
    for i, b in enumerate(osm):
        lo, hi = b.outer.min(axis=0), b.outer.max(axis=0)
        footprints.add(i, lo[0], lo[1], hi[0], hi[1])
        cx, cy = polygon_centroid(b.outer)
        osm_centroids.append((cx, cy))
        centroids.add(i, cx, cy, cx, cy)

    best: dict[int, tuple[float, float]] = {}  # osm index -> (ms area, ms height)
    unmatched: list[MsBuilding] = []
    for m in ms:
        hit = next(
            (i for i in sorted(footprints.query(m.cx, m.cy)) if point_in_polygon(m.cx, m.cy, osm[i].outer)),
            None,
        )
        if hit is not None:
            if m.height:
                area = abs(polygon_area(m.ring))
                if hit not in best or area > best[hit][0]:
                    best[hit] = (area, m.height)
            continue
        lo, hi = m.ring.min(axis=0), m.ring.max(axis=0)
        if any(
            point_in_polygon(*osm_centroids[i], m.ring) for i in centroids.query(lo[0], lo[1], hi[0], hi[1])
        ):
            continue
        unmatched.append(m)
    return {i: h for i, (_, h) in best.items()}, unmatched


def _flat(ring: np.ndarray) -> list[float]:
    return [round(float(v), 1) for v in ring.reshape(-1)]


def _base(ring: np.ndarray, heights: np.ndarray, spacing: float) -> float:
    cx, cy = polygon_centroid(ring)
    xs = np.append(ring[:, 0], cx)
    ys = np.append(ring[:, 1], cy)
    return round(float(sample_grid(heights, spacing, xs, ys).min()), 1)


def assemble_buildings(
    osm: list[OsmBuilding],
    ms: list[MsBuilding],
    heights: np.ndarray,
    spacing: float,
) -> list[dict]:
    """World-JSON building records: OSM footprints (heights resolved) plus unmatched MS ones."""
    ms_heights, extra = merge_ms(osm, ms) if ms else ({}, [])
    out: list[dict] = []
    for i, b in enumerate(osm):
        h, src = resolve_height(b.tags, ms_heights.get(i))
        out.append(
            {
                "pts": _flat(b.outer),
                "holes": [_flat(hole) for hole in b.holes],
                "h": round(h, 1),
                "src": src,
                "base": _base(b.outer, heights, spacing),
            }
        )
    for m in extra:
        h, src = (max(m.height, MIN_MS_HEIGHT_M), "ms") if m.height else (FALLBACK_HEIGHT_M, "default")
        out.append({"pts": _flat(m.ring), "holes": [], "h": round(h, 1), "src": src, "base": _base(m.ring, heights, spacing)})
    return out
