from __future__ import annotations

import gzip
import json
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import numpy as np
import pytest
from PIL import Image

from groundcovered.world import WORLD_VERSION, build_region_world, load_cached_world, terrain
from groundcovered.world.build import pad_bbox

FIXTURES = Path(__file__).parent / "fixtures" / "world"
REGION = {"id": 7, "name": "Test Town", "bbox": [45.5175, -122.6812, 45.5205, -122.6768]}
MS_URL = "https://minedbuildings.z5.web.core.windows.net/global-buildings/x/quadkey=021230223/part-1.csv.gz"


def tiff_bytes(arr: np.ndarray) -> bytes:
    buf = BytesIO()
    Image.fromarray(arr.astype("float32"), mode="F").save(buf, format="TIFF")
    return buf.getvalue()


def terrarium_png(elev: float) -> bytes:
    v = elev + 32768.0
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    arr[...] = (int(v // 256), int(v % 256), 0)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(terrain, "DEP_RETRY_DELAYS", (0.0, 0.0))


def make_handler(*, dep_ok: bool = True, ms_ok: bool = True, log: list | None = None):
    overpass = (FIXTURES / "overpass.json").read_bytes()
    ms_gz = gzip.compress((FIXTURES / "ms_buildings.geojsonl").read_bytes())
    index = f"Location,QuadKey,Url,Size,UploadDate\nUnitedStates,021230223,{MS_URL},1KB,2026-02-23\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request.url.host)
        host = request.url.host
        if host == "elevation.nationalmap.gov":
            if not dep_ok:
                return httpx.Response(503)
            nx, ny = (int(v) for v in parse_qs(request.url.query.decode())["size"][0].split(","))
            # Elevation increases southward: row 0 (north) is lowest.
            arr = np.tile((200.0 + 0.1 * np.arange(ny))[:, None], (1, nx))
            return httpx.Response(200, content=tiff_bytes(arr))
        if host == "s3.amazonaws.com":
            return httpx.Response(200, content=terrarium_png(250.0))
        if "overpass" in request.url.path or "interpreter" in request.url.path:
            return httpx.Response(200, content=overpass, headers={"content-type": "application/json"})
        if host == "minedbuildings.z5.web.core.windows.net":
            if not ms_ok:
                return httpx.Response(404)
            if request.url.path.endswith("dataset-links.csv"):
                return httpx.Response(200, text=index)
            return httpx.Response(200, content=ms_gz)
        return httpx.Response(404)

    return handler


def test_pad_bbox_minimum_side():
    s, w, n, e = pad_bbox(REGION["bbox"])
    assert (n - s) * 111_000 == pytest.approx(1600, rel=0.01)
    assert (s + n) / 2 == pytest.approx(45.5190)
    big = pad_bbox([45.4, -122.9, 45.5, -122.7])
    assert big[2] - big[0] == pytest.approx(0.1 * 1.3)


def test_build_region_world_end_to_end(tmp_path):
    cache = tmp_path / "world" / "7"
    steps: list[tuple[str, float]] = []
    with httpx.Client(transport=httpx.MockTransport(make_handler())) as http:
        world = build_region_world(REGION, cache, http=http, progress=lambda m, f: steps.append((m, f)))

    assert steps[0][0] == "Downloading elevation" and steps[-1] == ("Done", 1.0)
    fracs = [f for _, f in steps]
    assert fracs == sorted(fracs)

    on_disk = json.loads((cache / "world.json").read_text())
    assert on_disk == world
    assert b", " not in (cache / "world.json").read_bytes()[:200]  # compact separators
    assert world["version"] == WORLD_VERSION
    assert world["center"] == pytest.approx([45.5190, -122.6790], abs=1e-6)
    s, w, n, e = world["bbox"]
    assert s < REGION["bbox"][0] and n > REGION["bbox"][2]
    t = world["terrain"]
    nx, ny = t["grid"]
    assert t["source"] == "3dep" and t["spacing_m"] == pytest.approx(3.0)
    assert world["size_m"] == pytest.approx([(nx - 1) * 3.0, (ny - 1) * 3.0], abs=0.1)
    assert t["min"] == pytest.approx(200.0) and t["max"] == pytest.approx(200.0 + 0.1 * (ny - 1), abs=0.01)

    raw = (cache / "heightmap.f32").read_bytes()
    assert len(raw) == nx * ny * 4
    hm = np.frombuffer(raw, dtype="<f4").reshape(ny, nx)
    assert hm[0, 0] == pytest.approx(200.0)  # north row first
    assert hm[-1, 0] > hm[0, 0]

    for key in ("roads", "water", "waterways", "green", "buildings", "landmarks"):
        assert world[key], key
    road = world["roads"][0]
    assert set(road) == {"cls", "w", "pts"} and len(road["pts"]) % 2 == 0
    b = world["buildings"][0]
    assert set(b) == {"pts", "holes", "h", "src", "base"}
    assert all(round(v, 1) == v for v in b["pts"])
    # A building at y=+100 m sits where the synthetic DEM is (ny-1)/2*3 - 100 m south of row 0.
    house = next(x for x in world["buildings"] if x["src"] == "osm" and x["h"] == 9.0)
    expected = 200.0 + 0.1 * ((t["grid"][1] - 1) * 3.0 / 2 - max(house["pts"][1::2])) / 3.0
    assert house["base"] == pytest.approx(expected, abs=0.1)
    lm = world["landmarks"][0]
    assert set(lm) == {"name", "kind", "x", "y", "rank"}

    stats = world["stats"]
    assert stats["buildings"] == len(world["buildings"]) == 7
    assert stats["measured"] == 3 and stats["estimated"] == 4
    assert stats["terrain_source"] == "3dep" and stats["warnings"] == []
    assert (tmp_path / "world" / "_ms" / "dataset-links.csv").exists()

    assert load_cached_world(cache) == world


def test_build_falls_back_and_warns(tmp_path):
    cache = tmp_path / "world" / "7"
    with httpx.Client(transport=httpx.MockTransport(make_handler(dep_ok=False, ms_ok=False))) as http:
        world = build_region_world(REGION, cache, http=http)
    assert world["terrain"]["source"] == "terrarium"
    assert world["terrain"]["min"] == pytest.approx(250.0)
    assert len(world["stats"]["warnings"]) == 2
    assert {b["src"] for b in world["buildings"]} <= {"osm", "levels", "default"}
    assert world["stats"]["buildings"] == 5


def test_ms_files_are_cached_across_builds(tmp_path):
    log: list[str] = []
    with httpx.Client(transport=httpx.MockTransport(make_handler(log=log))) as http:
        build_region_world(REGION, tmp_path / "w" / "1", http=http)
        first = log.count("minedbuildings.z5.web.core.windows.net")
        build_region_world({**REGION, "id": 2}, tmp_path / "w" / "2", http=http)
    assert first == 2
    assert log.count("minedbuildings.z5.web.core.windows.net") == first


def test_load_cached_world_rejects_stale(tmp_path):
    assert load_cached_world(tmp_path) is None
    (tmp_path / "world.json").write_text(json.dumps({"version": WORLD_VERSION - 1 if WORLD_VERSION > 0 else 99}))
    assert load_cached_world(tmp_path) is None
    (tmp_path / "world.json").write_text(json.dumps({"version": WORLD_VERSION, "terrain": {"grid": [2, 2]}}))
    (tmp_path / "heightmap.f32").write_bytes(b"\0" * 12)
    assert load_cached_world(tmp_path) is None
    (tmp_path / "heightmap.f32").write_bytes(b"\0" * 16)
    assert load_cached_world(tmp_path) == {"version": WORLD_VERSION, "terrain": {"grid": [2, 2]}}
