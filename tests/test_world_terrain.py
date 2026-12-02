from __future__ import annotations

from io import BytesIO
from urllib.parse import parse_qs

import httpx
import numpy as np
import pytest
from PIL import Image

from groundcovered.world import terrain
from groundcovered.world.terrain import (
    TerrainError,
    decode_dep_tiff,
    decode_terrarium,
    fetch_terrain,
    fill_nodata,
    plan_grid,
    sample_grid,
    terrarium_zoom,
)

BBOX = (45.511807, -122.689347, 45.526193, -122.668653)  # ~1.6 km square in downtown Portland


def tiff_bytes(arr: np.ndarray) -> bytes:
    buf = BytesIO()
    Image.fromarray(arr.astype("float32"), mode="F").save(buf, format="TIFF")
    return buf.getvalue()


def terrarium_png(elev: float) -> bytes:
    v = elev + 32768.0
    r, g = int(v // 256), int(v % 256)
    b = int(round((v - int(v)) * 256))
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    arr[...] = (r, g, b)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def requested_size(request: httpx.Request) -> tuple[int, int]:
    nx, ny = parse_qs(request.url.query.decode())["size"][0].split(",")
    return int(nx), int(ny)


def test_decode_terrarium_formula():
    rgb = np.array([[[128, 0, 0], [128, 250, 128], [0, 0, 0]]], dtype=np.uint8)
    np.testing.assert_allclose(decode_terrarium(rgb), [[0.0, 250.5, -32768.0]])


def test_plan_grid_square_pixels_and_cap():
    grid = plan_grid(BBOX)
    assert grid.spacing == pytest.approx(3.0)
    assert grid.width == pytest.approx(1615, abs=10)
    s, w, n, e = grid.bbox()
    assert (s + n) / 2 == pytest.approx(grid.frame.lat0)
    big = plan_grid((45.4, -123.2, 45.7, -122.75))  # ~34 km wide
    assert max(big.nx, big.ny) <= 2048
    assert big.spacing > 3.0


def test_decode_dep_tiff_marks_nodata():
    arr = np.full((4, 5), 250.0, dtype=np.float32)
    arr[0, 0] = -3.4e38
    arr[1, 1] = np.nan
    out = decode_dep_tiff(tiff_bytes(arr), 5, 4)
    assert out.shape == (4, 5)
    assert np.isnan(out[0, 0]) and np.isnan(out[1, 1])
    assert out[2, 2] == 250.0
    filled = fill_nodata(out)
    assert not np.isnan(filled).any()
    assert filled[0, 0] == pytest.approx(250.0)
    with pytest.raises(TerrainError):
        decode_dep_tiff(tiff_bytes(arr), 4, 4)


def test_3dep_used_when_valid():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "elevation.nationalmap.gov"
        nx, ny = requested_size(request)
        arr = np.tile((300.0 - np.arange(ny))[:, None], (1, nx))
        return httpx.Response(200, content=tiff_bytes(arr))

    grid = plan_grid(BBOX)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        heights, source, warnings = fetch_terrain(grid, http)
    assert source == "3dep" and warnings == []
    assert heights.shape == (grid.ny, grid.nx)
    assert heights[0, 0] == 300.0 and heights[-1, 0] < heights[0, 0]


def test_3dep_nodata_falls_back_to_terrarium():
    hits = {"dep": 0, "tiles": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "elevation.nationalmap.gov":
            hits["dep"] += 1
            nx, ny = requested_size(request)
            arr = np.full((ny, nx), 280.0)
            arr[: ny // 5] = -3.4e38  # 20% nodata
            return httpx.Response(200, content=tiff_bytes(arr))
        assert "/terrarium/15/" in request.url.path
        hits["tiles"] += 1
        return httpx.Response(200, content=terrarium_png(123.5))

    grid = plan_grid(BBOX)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        heights, source, warnings = fetch_terrain(grid, http)
    assert source == "terrarium"
    assert hits["dep"] == 1 and hits["tiles"] >= 1
    assert len(warnings) == 1 and "3DEP" in warnings[0]
    np.testing.assert_allclose(heights, 123.5, atol=0.01)


def test_3dep_http_error_falls_back():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "elevation.nationalmap.gov":
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, content=terrarium_png(10.0))

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        _, source, warnings = fetch_terrain(plan_grid(BBOX), http)
    assert source == "terrarium" and warnings


def test_terrarium_zoom_limits_tiles():
    assert terrarium_zoom(BBOX) == 15
    assert terrarium_zoom((45.0, -123.5, 46.5, -121.5)) < 15


def test_terrarium_resample_orientation(monkeypatch):
    """A tile whose rows get lower southward must give a north-high grid."""
    def png_gradient() -> bytes:
        v = (1000.0 - np.arange(256) * 0.25)[:, None].repeat(256, axis=1) + 32768.0
        arr = np.stack([v // 256, v % 256, np.zeros_like(v)], axis=-1).astype(np.uint8)
        buf = BytesIO()
        Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
        return buf.getvalue()

    content = png_gradient()
    monkeypatch.setattr(terrain, "terrarium_zoom", lambda bbox, **kw: 10)  # whole grid in one tile
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=content))) as http:
        heights = terrain.fetch_terrarium(plan_grid(BBOX), http)
    col = heights[:, 0]
    assert np.all(np.diff(col) <= 0) and col[0] > col[-1]


def test_sample_grid_bilinear_and_orientation():
    heights = np.array([[10.0, 20.0], [30.0, 40.0]], dtype=np.float32)  # row 0 = north
    # 2x2 grid with spacing 2: x in [-1, 1], y in [-1, 1]
    assert sample_grid(heights, 2.0, -1.0, 1.0) == pytest.approx(10.0)  # NW
    assert sample_grid(heights, 2.0, 1.0, -1.0) == pytest.approx(40.0)  # SE
    assert sample_grid(heights, 2.0, 0.0, 0.0) == pytest.approx(25.0)
    assert sample_grid(heights, 2.0, 50.0, 50.0) == pytest.approx(20.0)  # clamped to NE


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(terrain, "DEP_RETRY_DELAYS", (0.0, 0.0))


def test_3dep_retries_transient_502():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(502)
        nx, ny = requested_size(request)
        return httpx.Response(200, content=tiff_bytes(np.full((ny, nx), 42.0)))

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        heights, source, warnings = fetch_terrain(plan_grid(BBOX), http)
    assert source == "3dep" and calls == ["elevation.nationalmap.gov"] * 2
    assert heights.max() == 42.0
