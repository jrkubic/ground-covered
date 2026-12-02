"""Build and cache a region's world: heightmap.f32 plus world.json."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

import httpx
import numpy as np

from groundcovered.geo import LocalFrame
from groundcovered.world.buildings import MsDataError, assemble_buildings, fetch_ms_buildings
from groundcovered.world.osm import build_query, fetch_overpass, parse_osm
from groundcovered.world.terrain import fetch_terrain, plan_grid

WORLD_VERSION = 1
PAD_FRACTION = 0.15
MIN_SIDE_M = 1600.0

Progress = Callable[[str, float], None]


def pad_bbox(bbox, *, frac: float = PAD_FRACTION, min_side_m: float = MIN_SIDE_M) -> list[float]:
    """Grow ``bbox`` = (s, w, n, e) by ``frac`` per side and to at least ``min_side_m`` per side."""
    s, w, n, e = (float(v) for v in bbox)
    frame = LocalFrame((s + n) / 2, (w + e) / 2)
    width = max((e - w) * frame.kx * (1 + 2 * frac), min_side_m)
    height = max((n - s) * frame.ky * (1 + 2 * frac), min_side_m)
    lat0, lon0 = frame.lat0, frame.lon0
    dlat, dlon = height / 2 / frame.ky, width / 2 / frame.kx
    return [lat0 - dlat, lon0 - dlon, lat0 + dlat, lon0 + dlon]


def _flat(pts: np.ndarray) -> list[float]:
    return [round(float(v), 1) for v in np.asarray(pts).reshape(-1)]


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def build_region_world(
    region: dict,
    cache_dir: Path,
    *,
    http: httpx.Client,
    progress: Progress = lambda msg, frac: None,
) -> dict:
    """Build the 3D world for ``region`` and cache it in ``cache_dir``.

    Writes ``heightmap.f32`` (little-endian float32, ny rows x nx cols, north row first,
    west column first, absolute metres) and then ``world.json`` (which marks the cache as
    complete), and returns the world.json content. Terrain falls back from 3DEP to
    Terrarium and missing Microsoft heights only add warnings; an unreachable Overpass
    raises ``OverpassError`` and leaves no world.json behind.
    """
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    grid = plan_grid(pad_bbox(region["bbox"]))
    frame = grid.frame
    bbox = grid.bbox()
    size_m = (grid.width, grid.height)

    progress("Downloading elevation", 0.05)
    heights, source, terrain_warnings = fetch_terrain(grid, http)
    warnings.extend(terrain_warnings)

    progress("Downloading OpenStreetMap", 0.25)
    data = fetch_overpass(
        build_query(bbox),
        http,
        on_retry=lambda n, url, err: progress(f"OpenStreetMap busy, retrying ({n})", 0.25),
    )
    progress("Processing OpenStreetMap", 0.45)
    osm = parse_osm(data, frame, size_m)

    progress("Downloading building heights", 0.5)
    try:
        ms = fetch_ms_buildings(
            bbox, frame, size_m, http, cache_dir.parent / "_ms", progress=lambda msg: progress(msg, 0.6)
        )
    except MsDataError as exc:
        ms = []
        warnings.append(f"Microsoft building heights unavailable ({exc}); using OSM and type defaults")

    progress("Placing buildings", 0.8)
    buildings = assemble_buildings(osm.buildings, ms, heights, grid.spacing)
    counts = {src: 0 for src in ("osm", "levels", "ms", "default")}
    for b in buildings:
        counts[b["src"]] += 1
    if not buildings:
        warnings.append("No buildings found for this region")

    world = {
        "version": WORLD_VERSION,
        "center": [round(frame.lat0, 7), round(frame.lon0, 7)],
        "bbox": [round(v, 7) for v in bbox],
        "size_m": [round(grid.width, 1), round(grid.height, 1)],
        "terrain": {
            "grid": [grid.nx, grid.ny],
            "spacing_m": grid.spacing,
            "min": round(float(heights.min()), 2),
            "max": round(float(heights.max()), 2),
            "source": source,
        },
        "roads": [{"cls": r["cls"], "w": r["w"], "pts": _flat(r["pts"])} for r in osm.roads],
        "water": [_flat(p) for p in osm.water],
        "waterways": [{"w": r["w"], "pts": _flat(r["pts"])} for r in osm.waterways],
        "green": [_flat(p) for p in osm.green],
        "buildings": buildings,
        "landmarks": [{**lm, "x": round(lm["x"], 1), "y": round(lm["y"], 1)} for lm in osm.landmarks],
        "stats": {
            "buildings": len(buildings),
            "measured": counts["osm"] + counts["levels"],
            "estimated": counts["ms"] + counts["default"],
            "by_source": counts,
            "terrain_source": source,
            "warnings": warnings,
        },
    }

    progress("Writing world", 0.95)
    _write_atomic(cache_dir / "heightmap.f32", np.ascontiguousarray(heights, dtype="<f4").tobytes())
    _write_atomic(
        cache_dir / "world.json",
        json.dumps(world, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8"),
    )
    progress("Done", 1.0)
    return world


def load_cached_world(cache_dir: Path) -> dict | None:
    """The cached world.json if present, current-version and backed by a full heightmap."""
    cache_dir = Path(cache_dir)
    try:
        world = json.loads((cache_dir / "world.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(world, dict) or world.get("version") != WORLD_VERSION:
        return None
    try:
        nx, ny = world["terrain"]["grid"]
        if (cache_dir / "heightmap.f32").stat().st_size != nx * ny * 4:
            return None
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return world


__all__ = ["WORLD_VERSION", "build_region_world", "load_cached_world", "pad_bbox"]
