"""Provider-neutral analysis: best efforts, sanity flags, regions, weekly volume, streaks."""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timedelta

import numpy as np

from .sports import CATEGORIES, FOOT_EFFORTS, MILE, category_of

STANDARD_EFFORTS = FOOT_EFFORTS
MAX_FOOT_SPEED = CATEGORIES["run"]["max_speed"]


def best_efforts(time_s, dist_m, distances=STANDARD_EFFORTS, max_speed: float = MAX_FOOT_SPEED):
    """Fastest elapsed time for each standard distance inside one activity.

    Returns ``(distance_m, label, elapsed_s, start_idx, end_idx)`` tuples. The window start is
    interpolated between samples so efforts aren't penalised by sample spacing.
    """
    t = np.asarray(time_s, dtype=float)
    d = np.asarray(dist_m, dtype=float)
    if len(t) < 2 or len(t) != len(d):
        return []
    # Distance gained faster than this kind of activity can move is a GPS jump: drop it.
    dd = np.clip(np.diff(d), 0, None)
    dt = np.diff(t)
    dd = np.where(dd > max_speed * np.maximum(dt, 1e-9), 0.0, dd)
    d = np.concatenate([[0.0], np.cumsum(dd)])
    out = []
    for target, label in distances:
        if d[-1] - d[0] < target:
            continue
        # For each end sample j, the latest start position where d[j] - d(start) >= target.
        start_d = d - target
        valid = start_d >= d[0]
        idx = np.searchsorted(d, start_d, side="right") - 1
        idx = np.clip(idx, 0, len(d) - 2)
        d0, d1 = d[idx], d[idx + 1]
        frac = np.where(d1 > d0, (start_d - d0) / np.where(d1 > d0, d1 - d0, 1), 0.0)
        frac = np.clip(frac, 0.0, 1.0)
        start_t = t[idx] + frac * (t[idx + 1] - t[idx])
        elapsed = np.where(valid, t - start_t, np.inf)
        j = int(np.argmin(elapsed))
        if not math.isfinite(elapsed[j]):
            continue
        out.append((float(target), label, round(float(elapsed[j]), 1), int(idx[j]), j))
    return out


def is_suspect(sport: str, avg_speed: float | None, max_speed: float | None) -> bool:
    """Flag activities too fast for their kind, e.g. a car trip recorded as a run.

    Only the average counts: a single GPS spike inflates ``max_speed`` on many genuine runs.
    """
    limit = CATEGORIES[category_of(sport)].get("suspect_avg")
    return bool(limit and (avg_speed or 0) > limit)


def _km(lat1, lon1, lat2, lon2):
    return math.hypot((lat2 - lat1) * 111.0, (lon2 - lon1) * 111.0 * math.cos(math.radians(lat1)))


def cluster_regions(acts: list[dict], radius_km: float = 20.0) -> list[dict]:
    """Group activities by centroid. ``acts`` need id, lat, lon, bbox [s,w,n,e], location."""
    clusters: list[dict] = []
    for a in acts:
        for c in clusters:
            if _km(c["lat"], c["lon"], a["lat"], a["lon"]) < radius_km:
                c["members"].append(a)
                break
        else:
            clusters.append({"lat": a["lat"], "lon": a["lon"], "members": [a]})
    regions = []
    for c in clusters:
        m = c["members"]
        s = min(a["bbox"][0] for a in m); w = min(a["bbox"][1] for a in m)
        n = max(a["bbox"][2] for a in m); e = max(a["bbox"][3] for a in m)
        names = Counter(a["location"] for a in m if a.get("location"))
        cy, cx = (s + n) / 2, (w + e) / 2
        name = names.most_common(1)[0][0] if names else f"{cy:.2f}°{'N' if cy >= 0 else 'S'}, {abs(cx):.2f}°{'E' if cx >= 0 else 'W'}"
        regions.append({"name": name, "bbox": [s, w, n, e], "center": [cy, cx],
                        "activity_ids": [a["id"] for a in m]})
    regions.sort(key=lambda r: -len(r["activity_ids"]))
    return regions


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def weekly(rows: list[dict]) -> list[dict]:
    """ISO weeks (Monday start) from the first to the last activity, zero-filled."""
    if not rows:
        return []
    buckets: dict[date, dict] = {}
    for r in rows:
        wk = _monday(datetime.fromisoformat(r["start_local"]).date())
        b = buckets.setdefault(wk, {"distance_m": 0.0, "moving_s": 0.0, "count": 0})
        b["distance_m"] += r["distance_m"] or 0
        b["moving_s"] += r["moving_s"] or 0
        b["count"] += 1
    out = []
    wk, last = min(buckets), max(buckets)
    while wk <= last:
        b = buckets.get(wk, {"distance_m": 0.0, "moving_s": 0.0, "count": 0})
        out.append({"week": wk.isoformat(), **b})
        wk += timedelta(days=7)
    return out


def longest_streak(days) -> int:
    days = sorted(set(days))
    best = run = 0
    prev = None
    for d in days:
        run = run + 1 if prev and d - prev == timedelta(days=1) else 1
        best = max(best, run)
        prev = d
    return best


def current_streak(days, today: date) -> int:
    """Consecutive active days ending today or yesterday."""
    have = set(days)
    d = today if today in have else today - timedelta(days=1)
    n = 0
    while d in have:
        n += 1
        d -= timedelta(days=1)
    return n
