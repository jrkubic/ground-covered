"""Coordinates: polyline codec, a local metric frame, distance and simplification."""
from __future__ import annotations

import math

import numpy as np

EARTH_RADIUS_M = 6371008.8


def decode_polyline(s: str, precision: int = 5) -> list[tuple[float, float]]:
    """Decode a Google encoded polyline into (lat, lon) pairs."""
    pts: list[tuple[float, float]] = []
    i = lat = lon = 0
    factor = 10 ** precision
    while i < len(s):
        deltas = []
        for _ in range(2):
            result = shift = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        pts.append((lat / factor, lon / factor))
    return pts


def encode_polyline(points, precision: int = 5) -> str:
    factor = 10 ** precision
    out = []
    prev = (0, 0)
    for lat, lon in points:
        cur = (round(lat * factor), round(lon * factor))
        for value in (cur[0] - prev[0], cur[1] - prev[1]):
            v = ~(value << 1) if value < 0 else value << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev = cur
    return "".join(out)


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp = p2 - p1
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


def metres_per_degree(lat: float) -> tuple[float, float]:
    """(metres per degree of longitude, of latitude) on the WGS84 ellipsoid at ``lat``."""
    p = math.radians(lat)
    lon = 111412.84 * math.cos(p) - 93.5 * math.cos(3 * p) + 0.118 * math.cos(5 * p)
    lat_m = 111132.92 - 559.82 * math.cos(2 * p) + 1.175 * math.cos(4 * p)
    return lon, lat_m


class LocalFrame:
    """Flat east/north metres around (lat0, lon0) using WGS84 scale at lat0.

    Scale error grows with north-south distance from lat0: about 0.1% at 10 km, which is
    well under GPS noise for a single town-sized region.
    """

    def __init__(self, lat0: float, lon0: float):
        self.lat0 = float(lat0)
        self.lon0 = float(lon0)
        self.kx, self.ky = metres_per_degree(self.lat0)

    def to_xy(self, lat, lon):
        lat = np.asarray(lat, dtype=float)
        lon = np.asarray(lon, dtype=float)
        return (lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky

    def to_latlon(self, x, y):
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        return self.lat0 + y / self.ky, self.lon0 + x / self.kx

    def as_dict(self) -> dict:
        return {"lat0": self.lat0, "lon0": self.lon0}


def simplify(points: np.ndarray, tol: float) -> np.ndarray:
    """Iterative Douglas-Peucker on an (n, 2) array. Always keeps both endpoints."""
    pts = np.asarray(points, dtype=float)
    n = len(pts)
    if n < 3:
        return pts.copy()
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = pts[b] - pts[a]
        rel = pts[a + 1 : b] - pts[a]
        length = math.hypot(*seg)
        if length < 1e-12:
            d = np.hypot(rel[:, 0], rel[:, 1])
        else:
            d = np.abs(seg[0] * rel[:, 1] - seg[1] * rel[:, 0]) / length
        i = int(np.argmax(d))
        if d[i] > tol:
            k = a + 1 + i
            keep[k] = True
            stack.append((a, k))
            stack.append((k, b))
    return pts[keep]
