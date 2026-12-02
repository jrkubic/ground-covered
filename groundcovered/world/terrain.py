"""Terrain heightmaps: USGS 3DEP exportImage with an AWS Terrarium fallback.

A terrain grid is a float32 array of shape (ny, nx), row 0 = north edge, col 0 = west edge,
absolute metres. Samples sit exactly on the grid lines, so sample (r, c) is at local
x = -width/2 + c*spacing, y = height/2 - r*spacing.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from io import BytesIO

import httpx
import numpy as np
from PIL import Image

from groundcovered.geo import LocalFrame

DEP_URL = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage"
TERRARIUM_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"

NODATA_BELOW = -1000.0
MAX_NODATA_FRACTION = 0.05
TILE = 256
# Pauses between 3DEP attempts; its gateway sometimes 502s on a cold render that then succeeds.
DEP_RETRY_DELAYS: tuple[float, ...] = (3.0, 10.0)


class TerrainError(RuntimeError):
    """Raised when no terrain source could produce a usable grid."""


@dataclass(frozen=True)
class GridSpec:
    """A square-pixel metric grid centred on ``frame``'s origin."""

    frame: LocalFrame
    nx: int
    ny: int
    spacing: float

    @property
    def width(self) -> float:
        return (self.nx - 1) * self.spacing

    @property
    def height(self) -> float:
        return (self.ny - 1) * self.spacing

    def bbox(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) of the outermost sample points."""
        s, w = self.frame.to_latlon(-self.width / 2, -self.height / 2)
        n, e = self.frame.to_latlon(self.width / 2, self.height / 2)
        return float(s), float(w), float(n), float(e)

    def sample_latlon(self) -> tuple[np.ndarray, np.ndarray]:
        """(lat, lon) arrays of shape (ny, nx) for every grid sample."""
        xs = -self.width / 2 + np.arange(self.nx) * self.spacing
        ys = self.height / 2 - np.arange(self.ny) * self.spacing
        lat, _ = self.frame.to_latlon(0.0, ys)
        _, lon = self.frame.to_latlon(xs, 0.0)
        return np.broadcast_to(lat[:, None], (self.ny, self.nx)), np.broadcast_to(lon[None, :], (self.ny, self.nx))


def plan_grid(bbox, *, target_spacing: float = 3.0, max_side: int = 2048) -> GridSpec:
    """Choose a square-pixel grid covering ``bbox`` = (s, w, n, e), centred on its middle.

    Spacing is ``target_spacing`` unless that would exceed ``max_side`` samples per side.
    The grid may extend slightly past the bbox so that it holds a whole number of cells.
    """
    s, w, n, e = bbox
    frame = LocalFrame((s + n) / 2, (w + e) / 2)
    width = (e - w) * frame.kx
    height = (n - s) * frame.ky
    spacing = max(target_spacing, max(width, height) / (max_side - 1))
    spacing = math.ceil(spacing * 100) / 100
    nx = min(max_side, max(2, math.ceil(width / spacing) + 1))
    ny = min(max_side, max(2, math.ceil(height / spacing) + 1))
    return GridSpec(frame, nx, ny, spacing)


# --- 3DEP -------------------------------------------------------------------------------


def dep_request_params(grid: GridSpec) -> dict:
    """exportImage parameters whose pixel centres land exactly on the grid samples."""
    s, w, n, e = grid.bbox()
    half_lon = grid.spacing / 2 / grid.frame.kx
    half_lat = grid.spacing / 2 / grid.frame.ky
    return {
        "bbox": f"{w - half_lon:.8f},{s - half_lat:.8f},{e + half_lon:.8f},{n + half_lat:.8f}",
        "bboxSR": "4326",
        "imageSR": "4326",
        "size": f"{grid.nx},{grid.ny}",
        "format": "tiff",
        "pixelType": "F32",
        "interpolation": "RSP_BilinearInterpolation",
        "f": "image",
    }


def decode_dep_tiff(content: bytes, nx: int, ny: int) -> np.ndarray:
    """Decode a 3DEP float32 TIFF into an (ny, nx) array with nodata as NaN."""
    arr = np.array(Image.open(BytesIO(content)), dtype=np.float32)
    if arr.ndim != 2 or arr.shape != (ny, nx):
        raise TerrainError(f"3DEP returned shape {arr.shape}, expected {(ny, nx)}")
    arr[~np.isfinite(arr) | (arr < NODATA_BELOW)] = np.nan
    return arr


def fill_nodata(arr: np.ndarray, iterations: int = 64) -> np.ndarray:
    """Fill NaN holes by repeatedly averaging valid 4-neighbours; leftovers get the median."""
    out = arr.astype(np.float32, copy=True)
    for _ in range(iterations):
        holes = np.isnan(out)
        if not holes.any():
            return out
        padded = np.pad(out, 1, constant_values=np.nan)
        neigh = np.stack([padded[:-2, 1:-1], padded[2:, 1:-1], padded[1:-1, :-2], padded[1:-1, 2:]])
        valid = ~np.isnan(neigh)
        count = valid.sum(axis=0)
        total = np.where(valid, neigh, 0).sum(axis=0)
        fill = holes & (count > 0)
        out[fill] = total[fill] / count[fill]
    if np.isnan(out).any():
        out[np.isnan(out)] = np.nanmedian(out) if (~np.isnan(out)).any() else 0.0
    return out


def fetch_dep(grid: GridSpec, http: httpx.Client) -> np.ndarray:
    """Download the grid from USGS 3DEP. Raises TerrainError if it fails or is mostly nodata.

    Server errors and network failures are retried after each of ``DEP_RETRY_DELAYS``.
    """
    params = dep_request_params(grid)
    delays = list(DEP_RETRY_DELAYS)
    while True:
        try:
            resp = http.get(DEP_URL, params=params, timeout=httpx.Timeout(180.0, connect=20.0))
            if resp.status_code >= 500 and delays:
                time.sleep(delays.pop(0))
                continue
            resp.raise_for_status()
            break
        except httpx.TransportError as exc:
            if delays:
                time.sleep(delays.pop(0))
                continue
            raise TerrainError(f"3DEP request failed: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise TerrainError(f"3DEP returned HTTP {exc.response.status_code}") from exc
    try:
        arr = decode_dep_tiff(resp.content, grid.nx, grid.ny)
    except TerrainError:
        raise
    except Exception as exc:  # ArcGIS reports errors as a JSON body with HTTP 200
        raise TerrainError(f"3DEP response is not a TIFF: {resp.content[:120]!r}") from exc
    bad = float(np.isnan(arr).mean())
    if bad > MAX_NODATA_FRACTION:
        raise TerrainError(f"3DEP has {bad:.0%} nodata here")
    return fill_nodata(arr)


# --- Terrarium --------------------------------------------------------------------------


def decode_terrarium(rgb: np.ndarray) -> np.ndarray:
    """Terrarium PNG pixels (h, w, 3+) to metres: R*256 + G + B/256 - 32768."""
    a = np.asarray(rgb, dtype=np.float64)
    return (a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0).astype(np.float32)


def mercator_pixel(lat, lon, z: int) -> tuple[np.ndarray, np.ndarray]:
    """Global Web Mercator pixel coordinates (edge-based) at zoom ``z``."""
    n = TILE * 2**z
    lat_r = np.radians(np.clip(np.asarray(lat, dtype=float), -85.05112878, 85.05112878))
    px = (np.asarray(lon, dtype=float) + 180.0) / 360.0 * n
    py = (1.0 - np.log(np.tan(lat_r) + 1.0 / np.cos(lat_r)) / math.pi) / 2.0 * n
    return px, py


def terrarium_zoom(bbox, max_tiles: int = 64, max_zoom: int = 15) -> int:
    """Highest zoom <= max_zoom whose tile cover of ``bbox`` has at most ``max_tiles`` tiles."""
    s, w, n, e = bbox
    for z in range(max_zoom, 0, -1):
        x0, y0 = mercator_pixel(n, w, z)
        x1, y1 = mercator_pixel(s, e, z)
        count = (int(x1 // TILE) - int(x0 // TILE) + 1) * (int(y1 // TILE) - int(y0 // TILE) + 1)
        if count <= max_tiles:
            return z
    return 0


def bilinear(img: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
    """Bilinearly sample ``img`` at fractional (row, col) indices, clamped to its edges."""
    h, w = img.shape
    r = np.clip(rows, 0, h - 1)
    c = np.clip(cols, 0, w - 1)
    r0 = np.minimum(np.floor(r).astype(int), h - 2) if h > 1 else np.zeros_like(r, dtype=int)
    c0 = np.minimum(np.floor(c).astype(int), w - 2) if w > 1 else np.zeros_like(c, dtype=int)
    fr = r - r0
    fc = c - c0
    r1 = np.minimum(r0 + 1, h - 1)
    c1 = np.minimum(c0 + 1, w - 1)
    top = img[r0, c0] * (1 - fc) + img[r0, c1] * fc
    bot = img[r1, c0] * (1 - fc) + img[r1, c1] * fc
    return top * (1 - fr) + bot * fr


def fetch_terrarium(grid: GridSpec, http: httpx.Client) -> np.ndarray:
    """Mosaic Terrarium tiles over the grid and bilinearly resample onto it."""
    bbox = grid.bbox()
    z = terrarium_zoom(bbox)
    s, w, n, e = bbox
    px0, py0 = mercator_pixel(n, w, z)
    px1, py1 = mercator_pixel(s, e, z)
    tx0, ty0, tx1, ty1 = int(px0 // TILE), int(py0 // TILE), int(px1 // TILE), int(py1 // TILE)
    mosaic = np.zeros(((ty1 - ty0 + 1) * TILE, (tx1 - tx0 + 1) * TILE), dtype=np.float32)
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            url = TERRARIUM_URL.format(z=z, x=tx, y=ty)
            try:
                resp = http.get(url, timeout=httpx.Timeout(60.0, connect=20.0))
                resp.raise_for_status()
                rgb = np.array(Image.open(BytesIO(resp.content)).convert("RGB"))
            except Exception as exc:
                raise TerrainError(f"Terrarium tile {z}/{tx}/{ty} failed: {exc}") from exc
            if rgb.shape[:2] != (TILE, TILE):
                raise TerrainError(f"Terrarium tile {z}/{tx}/{ty} has shape {rgb.shape}")
            r, c = (ty - ty0) * TILE, (tx - tx0) * TILE
            mosaic[r : r + TILE, c : c + TILE] = decode_terrarium(rgb)
    lat, lon = grid.sample_latlon()
    px, py = mercator_pixel(lat, lon, z)
    # Pixel centres sit at +0.5 in edge-based pixel coordinates.
    return bilinear(mosaic, py - ty0 * TILE - 0.5, px - tx0 * TILE - 0.5).astype(np.float32)


def fetch_terrain(grid: GridSpec, http: httpx.Client) -> tuple[np.ndarray, str, list[str]]:
    """Return (heights, source, warnings): 3DEP when usable, else Terrarium."""
    warnings: list[str] = []
    try:
        return fetch_dep(grid, http), "3dep", warnings
    except TerrainError as exc:
        warnings.append(f"USGS 3DEP elevation unavailable ({exc}); using coarser Terrarium terrain")
    return fetch_terrarium(grid, http), "terrarium", warnings


def sample_grid(heights: np.ndarray, spacing: float, x, y) -> np.ndarray:
    """Bilinearly sample a north-up heightmap at local metres (x east, y north)."""
    ny, nx = heights.shape
    cols = (np.asarray(x, dtype=float) + (nx - 1) * spacing / 2) / spacing
    rows = ((ny - 1) * spacing / 2 - np.asarray(y, dtype=float)) / spacing
    return bilinear(heights, rows, cols)
