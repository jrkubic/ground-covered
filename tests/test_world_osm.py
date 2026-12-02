from __future__ import annotations

import json
from pathlib import Path

import httpx
import numpy as np
import pytest

from groundcovered.geo import LocalFrame
from groundcovered.world.osm import (
    OverpassError,
    USER_AGENT,
    assemble_rings,
    build_query,
    clip_polyline,
    fetch_overpass,
    parse_length,
    parse_osm,
    point_in_polygon,
    rank_landmarks,
    road_class,
    road_width,
)

FIXTURES = Path(__file__).parent / "fixtures" / "world"
FRAME = LocalFrame(45.5190, -122.6790)
SIZE = (1600.0, 1600.0)


@pytest.fixture(scope="module")
def features():
    data = json.loads((FIXTURES / "overpass.json").read_text())
    return parse_osm(data, FRAME, SIZE)


def test_parse_length():
    assert parse_length("12") == 12.0
    assert parse_length("12 m") == 12.0
    assert parse_length("12,5") == 12.5
    assert parse_length("40'") == pytest.approx(12.192)
    assert parse_length("40'6\"") == pytest.approx(12.3444)
    assert parse_length("40 ft") == pytest.approx(12.192)
    for junk in (None, "", "tall", "-3", "0", "5000", "approx 10"):
        assert parse_length(junk) is None


def test_road_class_and_width():
    assert road_class({"highway": "secondary_link"}) == "major"
    assert road_class({"highway": "living_street"}) == "minor"
    assert road_class({"highway": "steps"}) == "path"
    assert road_class({"highway": "proposed"}) is None
    assert road_class({"leisure": "track"}) == "track"
    assert road_width({"highway": "primary", "lanes": "4"}, "major") == pytest.approx(13.2)
    assert road_width({"highway": "service", "width": "5"}, "service") == 5.0
    assert road_width({"highway": "service"}, "service") == 4.0
    assert road_width({"leisure": "track"}, "track") == 7.0


def test_point_in_polygon():
    square = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], dtype=float)
    assert point_in_polygon(5, 5, square)
    assert not point_in_polygon(15, 5, square)
    assert not point_in_polygon(5, -1, square)
    concave = np.array([[0, 0], [10, 0], [10, 10], [5, 3], [0, 10]], dtype=float)
    assert not point_in_polygon(5, 8, concave)
    assert point_in_polygon(2, 2, concave)


def test_assemble_rings_joins_reversed_segments():
    a, b, c, d = (0, 0), (0, 1), (1, 1), (1, 0)
    rings = assemble_rings([[a, b, c], [a, d, c], [(5, 5), (6, 6)]])
    assert len(rings) == 1 and sorted(rings[0]) == sorted([a, b, c, d])


def test_clip_polyline():
    parts = clip_polyline(np.array([[-20.0, 0.0], [0.0, 0.0], [20.0, 0.0]]), 10, 10)
    assert len(parts) == 1
    np.testing.assert_allclose(parts[0], [[-10, 0], [0, 0], [10, 0]])
    parts = clip_polyline(np.array([[0.0, 0.0], [0.0, 20.0], [5.0, 20.0], [5.0, 0.0]]), 10, 10)
    assert len(parts) == 2


def test_roads(features):
    by_cls = {}
    for r in features.roads:
        by_cls.setdefault(r["cls"], []).append(r)
    assert set(by_cls) == {"major", "minor", "path", "track"}  # highway=proposed dropped
    major = by_cls["major"][0]
    assert major["w"] == pytest.approx(13.2)
    assert np.abs(major["pts"][:, 0]).max() <= 800.0 + 1e-6  # clipped to the region
    assert by_cls["path"][0]["w"] == 2.5
    assert len(by_cls["minor"][0]["pts"]) == 2  # 0.2 m wiggle simplified away
    assert by_cls["track"][0]["w"] == 7.0


def test_buildings_and_multipolygon(features):
    assert len(features.buildings) == 5
    rel = next(b for b in features.buildings if b.tags.get("building") == "commercial")
    assert len(rel.outer) == 4 and len(rel.holes) == 1
    cx, cy = rel.outer.mean(axis=0)
    assert cx == pytest.approx(300, abs=0.5) and cy == pytest.approx(100, abs=0.5)


def test_water_green_waterways(features):
    assert len(features.water) == 1 and len(features.water[0]) == 4
    assert len(features.green) == 1
    assert len(features.waterways) == 1 and features.waterways[0]["w"] == 3.0
    assert np.abs(features.waterways[0]["pts"]).max() <= 800.0 + 1e-6


def test_landmarks(features):
    names = {lm["name"]: lm for lm in features.landmarks}
    assert set(names) == {
        "Portland", "Lincoln High School", "Mill Pond", "Central Park",
        "Bobcat Track", "Public Library", "Corner Bakery", "Mill Creek",
    }
    assert names["Portland"]["kind"] == "place" and names["Portland"]["rank"] == 0
    assert names["Lincoln High School"]["kind"] == "school" and names["Lincoln High School"]["rank"] == 0
    assert names["Mill Pond"]["kind"] == "water" and names["Mill Pond"]["rank"] == 0
    assert names["Central Park"]["rank"] == 0
    assert names["Central Park"]["x"] == pytest.approx(300, abs=1)
    assert names["Bobcat Track"]["kind"] == "track" and names["Bobcat Track"]["rank"] == 1
    assert names["Public Library"]["rank"] == 1
    assert names["Corner Bakery"]["kind"] == "shop" and names["Corner Bakery"]["rank"] == 2
    ranks = [lm["rank"] for lm in features.landmarks]
    assert ranks == sorted(ranks)
    assert all(not k.startswith("_") for lm in features.landmarks for k in lm)


def test_rank_landmarks_dedupe_and_cap():
    cands = [{"name": "A", "kind": "shop", "x": 0, "y": 0, "rank": 2}, {"name": "a", "kind": "shop", "x": 100, "y": 0, "rank": 2},
             {"name": "A", "kind": "shop", "x": 400, "y": 0, "rank": 2}]
    assert len(rank_landmarks(cands)) == 2
    many = [{"name": f"n{i}", "kind": "shop", "x": i, "y": 0, "rank": 3} for i in range(500)]
    assert len(rank_landmarks(many)) == 300


def test_build_query_mentions_everything():
    q = build_query((45.5, -122.7, 45.6, -122.6))
    for part in ('way["highway"]', 'relation["type"="multipolygon"]["building"]', 'node["name"]["amenity"]', "out geom;"):
        assert part in q
    assert "45.500000,-122.700000,45.600000,-122.600000" in q


def test_fetch_overpass_rotates_mirrors_with_backoff():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert request.headers["User-Agent"] == USER_AGENT
        assert b"data=" in request.content
        if len(calls) == 1:
            return httpx.Response(429)
        if len(calls) == 2:
            return httpx.Response(200, json={"elements": [], "remark": "runtime error: Query timed out"})
        return httpx.Response(200, json={"elements": [{"type": "node", "id": 1}]})

    sleeps = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        data = fetch_overpass("q", http, sleep=sleeps.append)
    assert len(data["elements"]) == 1
    assert len({c.split("/")[2] for c in calls}) == 3
    assert sleeps == [4.0, 8.0]


def test_fetch_overpass_gives_up():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(504))) as http:
        with pytest.raises(OverpassError):
            fetch_overpass("q", http, attempts=3, sleep=lambda s: None)
