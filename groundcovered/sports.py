"""Activity categories: the one place that says how each kind of activity is measured,
compared and drawn. Adding a sport means adding it to a ``sports`` list here.

measure:  "pace"  (time per distance, lower is better: runs, walks)
          "speed" (distance per hour, higher is better: rides)
          "time"  (no meaningful distance: strength, workouts)
efforts:  which best-effort distances apply, or None.
"""
from __future__ import annotations

MILE = 1609.344

FOOT_EFFORTS = [
    (400.0, "400m"), (MILE / 2, "1/2 mile"), (1000.0, "1K"), (MILE, "1 mile"),
    (2 * MILE, "2 mile"), (5000.0, "5K"), (10000.0, "10K"), (15000.0, "15K"),
    (10 * MILE, "10 mile"), (20000.0, "20K"), (21097.5, "Half marathon"), (42195.0, "Marathon"),
]
RIDE_EFFORTS = [
    (5000.0, "5K"), (5 * MILE, "5 mile"), (10000.0, "10K"), (10 * MILE, "10 mile"), (20000.0, "20K"),
    (20 * MILE, "20 mile"), (40000.0, "40K"), (50000.0, "50K"), (100000.0, "100K"),
]

CATEGORIES: dict[str, dict] = {
    "run": {
        "label": "Runs", "noun": "run", "measure": "pace", "efforts": FOOT_EFFORTS,
        "max_speed": 12.0,      # m/s; faster GPS movement is a jump, not running
        "suspect_avg": 6.7,     # m/s average: a car trip recorded as a run
        "glow": "#ff7448", "chart": "#e8653b", "icon": "runner",
        "sports": ["Run", "TrailRun", "VirtualRun", "Wheelchair"],
    },
    "walk": {
        "label": "Walks", "noun": "walk", "measure": "pace", "efforts": FOOT_EFFORTS,
        "max_speed": 12.0, "suspect_avg": 6.7,
        "glow": "#63c7d8", "chart": "#229fbb", "icon": "runner",
        "sports": ["Walk", "Hike", "Snowshoe"],
    },
    "ride": {
        "label": "Rides", "noun": "ride", "measure": "speed", "efforts": RIDE_EFFORTS,
        "max_speed": 30.0, "suspect_avg": 20.0,
        "glow": "#a58cff", "chart": "#8f78e8", "icon": "bike",
        "sports": ["Ride", "MountainBikeRide", "GravelRide", "EBikeRide", "EMountainBikeRide",
                   "VirtualRide", "Velomobile", "Handcycle"],
    },
    "strength": {
        "label": "Strength", "noun": "session", "measure": "time", "efforts": None,
        "glow": "#d9b44a", "chart": "#a8871c", "icon": None,
        "sports": ["WeightTraining", "Workout", "Crossfit", "HighIntensityIntervalTraining",
                   "Yoga", "Pilates", "Elliptical", "StairStepper"],
    },
    "other": {
        # Everything else, including water and snow sports until they earn their own entry.
        "label": "Other", "noun": "activity", "measure": "time", "efforts": None,
        "glow": "#b8c8c2", "chart": "#6f7d78", "icon": None, "sports": [],
    },
}

_BY_SPORT = {s: key for key, c in CATEGORIES.items() for s in c["sports"]}


def category_of(sport: str | None) -> str:
    """Category key for a Strava ``sport_type``; unknown sports are guessed, then ``other``."""
    if not sport:
        return "other"
    if sport in _BY_SPORT:
        return _BY_SPORT[sport]
    if "Ride" in sport:
        return "ride"
    if "Run" in sport:
        return "run"
    return "other"


def sports_for(categories) -> list[str]:
    return [s for c in categories for s in CATEGORIES[c]["sports"]]


def public() -> list[dict]:
    """Category settings the web app needs (no effort tables)."""
    return [{"key": k, **{f: c[f] for f in ("label", "noun", "measure", "glow", "chart", "icon")},
             "has_efforts": bool(c["efforts"])} for k, c in CATEGORIES.items()]
