from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from groundcovered.geo import LocalFrame
from groundcovered.world.buildings import (
    GridIndex,
    assemble_buildings,
    default_height,
    merge_ms,
    quadkey,
    quadkeys_for_bbox,
    read_ms_buildings,
    resolve_height,
)
from groundcovered.world.osm import parse_osm

FIXTURES = Path(__file__).parent / "fixtures" / "world"
FRAME = LocalFrame(45.5190, -122.6790)
SIZE = (1600.0, 1600.0)
BBOX = (45.5118, -122.6894, 45.5262, -122.6686)


def ms_lines() -> list[bytes]:
    return (FIXTURES / "ms_buildings.geojsonl").read_bytes().splitlines()


def test_quadkey():
    assert quadkey(45.5190, -122.6790, 9) == "021230223"
    assert quadkey(0.1, 0.1, 1) == "1"
    assert quadkeys_for_bbox(BBOX) == ["021230223"]
    assert len(quadkeys_for_bbox((45.0, -124.0, 45.5, -122.5))) >= 2


def test_height_priority():
    assert resolve_height({"building": "house", "height": "9 m", "building:levels": "5"}, 20.0) == (9.0, "osm")
    h, src = resolve_height({"building": "yes", "building:levels": "3", "roof:levels": "1"}, 20.0)
    assert src == "levels" and h == pytest.approx(11.1)
    assert resolve_height({"building": "yes", "height": "junk"}, 4.2) == (4.2, "ms")
    assert resolve_height({"building": "apartments"}, None) == (12.0, "default")
    assert resolve_height({"building": "garage"}, -1.0) == (3.0, "default")
    assert resolve_height({"building": "shed"}, 0.9) == (2.5, "ms")  # floored
    assert default_height("detached") == 6.5
    assert default_height("church") == 12.0
    assert default_height("weird") == 6.0
    assert default_height(None) == 6.0


def test_read_ms_buildings_filters_to_region():
    ms = read_ms_buildings(ms_lines(), BBOX, FRAME, SIZE)
    assert len(ms) == 5  # the far-away feature is dropped
    heights = sorted(m.height for m in ms if m.height)
    assert heights == [4.2, 7.5, 15.0, 20.0]
    assert sum(1 for m in ms if m.height is None) == 1


def test_grid_index():
    idx = GridIndex(cell=10)
    idx.add(1, 0, 0, 25, 5)
    idx.add(2, 100, 100, 101, 101)
    assert idx.query(22, 3) == {1}
    assert idx.query(-50, -50, 200, 200) == {1, 2}
    assert idx.query(500, 500) == set()


def test_merge_matches_and_adds_unmatched():
    osm = parse_osm(json.loads((FIXTURES / "overpass.json").read_text()), FRAME, SIZE).buildings
    ms = read_ms_buildings(ms_lines(), BBOX, FRAME, SIZE)
    heights_by_osm, extra = merge_ms(osm, ms)
    garage = next(i for i, b in enumerate(osm) if b.tags.get("building") == "garage")
    house = next(i for i, b in enumerate(osm) if b.tags.get("building") == "house")
    assert heights_by_osm[garage] == pytest.approx(4.2)
    assert heights_by_osm[house] == pytest.approx(20.0)  # matched, but OSM height wins later
    centres = sorted((round(m.cx), round(m.cy)) for m in extra)
    assert centres == [(-230, -200), (-200, -200)]  # the apartments overlap is not added


def test_assemble_buildings_sources_and_base():
    osm = parse_osm(json.loads((FIXTURES / "overpass.json").read_text()), FRAME, SIZE).buildings
    ms = read_ms_buildings(ms_lines(), BBOX, FRAME, SIZE)
    # 3 m grid over 1602 m, sloping down to the east by 0.01 m per metre.
    n = 535
    xs = -801 + np.arange(n) * 3.0
    heights = np.tile(300.0 - 0.01 * xs, (n, 1)).astype(np.float32)
    out = assemble_buildings(osm, ms, heights, 3.0)
    srcs = sorted(b["src"] for b in out)
    assert srcs == ["default", "default", "levels", "ms", "ms", "osm", "osm"]
    house = next(b for b in out if b["src"] == "osm" and b["h"] == 9.0)
    xs_house = house["pts"][0::2]
    assert house["base"] == pytest.approx(300.0 - 0.01 * max(xs_house), abs=0.06)
    commercial = next(b for b in out if b["h"] == pytest.approx(12.2, abs=0.05))
    assert len(commercial["holes"]) == 1
    assert all(isinstance(v, float) for b in out for v in b["pts"])
