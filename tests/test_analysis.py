from datetime import date

import numpy as np
import pytest

from groundcovered import analysis


def constant_pace(seconds_per_km=300.0, km=6.0, step_s=1):
    t = np.arange(0, int(seconds_per_km * km) + 1, step_s, dtype=float)
    d = t / seconds_per_km * 1000.0
    return t, d


def test_best_efforts_constant_pace_exact():
    t, d = constant_pace(300.0, 6.0)
    efforts = {e[1]: e for e in analysis.best_efforts(t, d)}
    assert efforts["1K"][2] == pytest.approx(300.0, abs=0.5)
    assert efforts["1 mile"][2] == pytest.approx(1609.344 * 0.3, abs=0.5)
    assert efforts["5K"][2] == pytest.approx(1500.0, abs=0.5)
    assert "10K" not in efforts


def test_best_efforts_finds_fast_middle_section():
    # 2 km easy (6:00/km), 1 km fast (4:00/km), 2 km easy.
    seg = [(2000, 360), (1000, 240), (2000, 360)]
    t, d = [0.0], [0.0]
    for dist, pace in seg:
        for _ in range(int(dist / 10)):
            t.append(t[-1] + pace / 100)
            d.append(d[-1] + 10)
    efforts = {e[1]: e for e in analysis.best_efforts(np.array(t), np.array(d))}
    k = efforts["1K"]
    assert k[2] == pytest.approx(240.0, abs=1.0)
    assert d[k[3]] == pytest.approx(2000, abs=20)


def test_best_efforts_ignore_gps_jumps():
    t, d = constant_pace(300.0, 3.0)
    d = d.copy()
    d[600:] += 800.0  # a 800 m teleport in one second
    efforts = {e[1]: e for e in analysis.best_efforts(t, d)}
    assert efforts["1K"][2] == pytest.approx(300.0, abs=0.5)


def test_best_efforts_empty_or_short():
    assert analysis.best_efforts(np.array([0.0]), np.array([0.0])) == []
    t, d = constant_pace(300, 0.3)
    assert analysis.best_efforts(t, d) == []


@pytest.mark.parametrize("sport,avg,mx,expected", [
    ("Run", 3.5, 6.0, False),
    ("Run", 8.3, 34.4, True),      # an 18.5 mph "run" recorded in a car
    ("Run", 3.8, 23.6, False),     # a real run with one GPS spike to 52 mph
    ("Walk", 1.5, 3.0, False),
    ("Ride", 8.3, 15.0, False),    # rides are allowed to be fast
    ("Ride", 24.0, 30.0, True),    # ...but not 54 mph on average
    ("WeightTraining", 0, 0, False),
])
def test_is_suspect(sport, avg, mx, expected):
    assert analysis.is_suspect(sport, avg, mx) is expected


def test_cluster_regions_splits_distant_towns():
    acts = [
        {"id": 1, "lat": 45.5190, "lon": -122.6790, "bbox": [45.5130, -122.6823, 45.5230, -122.6713], "location": "Portland, Oregon"},
        {"id": 2, "lat": 45.5230, "lon": -122.6713, "bbox": [45.5180, -122.6768, 45.5280, -122.6659], "location": "Portland, Oregon"},
        {"id": 3, "lat": 47.6090, "lon": -122.3370, "bbox": [47.6040, -122.3482, 47.6140, -122.3258], "location": None},
    ]
    regions = analysis.cluster_regions(acts)
    assert [r["activity_ids"] for r in regions] == [[1, 2], [3]]
    assert regions[0]["name"] == "Portland, Oregon"
    assert regions[0]["bbox"] == [45.5130, -122.6823, 45.5280, -122.6659]
    assert regions[1]["name"].startswith("47.61")


def test_weekly_zero_fills_gaps_and_starts_monday():
    rows = [
        {"start_local": "2026-11-03T08:00:00", "distance_m": 5000, "moving_s": 1500},  # Tue, week of Nov 2
        {"start_local": "2026-11-05T08:00:00", "distance_m": 3000, "moving_s": 900},
        {"start_local": "2026-11-20T08:00:00", "distance_m": 4000, "moving_s": 1200},  # week of Nov 16
    ]
    weeks = analysis.weekly(rows)
    assert [w["week"] for w in weeks] == ["2026-11-02", "2026-11-09", "2026-11-16"]
    assert [w["distance_m"] for w in weeks] == [8000, 0, 4000]
    assert [w["count"] for w in weeks] == [2, 0, 1]


def test_streak_counts_consecutive_days():
    days = [date(2026, 11, d) for d in (1, 2, 3, 5, 6)]
    assert analysis.longest_streak(days) == 3
    assert analysis.current_streak(days, today=date(2026, 11, 6)) == 2
    assert analysis.current_streak(days, today=date(2026, 11, 8)) == 0


def test_ride_efforts_use_ride_distances_and_speed_cap():
    from groundcovered.sports import RIDE_EFFORTS
    t = np.arange(0, 3601, dtype=float)
    d = t * 7.0  # 25 km/h for an hour
    efforts = {e[1]: e for e in analysis.best_efforts(t, d, RIDE_EFFORTS, max_speed=30.0)}
    assert efforts["10K"][2] == pytest.approx(10000 / 7.0, abs=0.5)
    assert "40K" not in efforts
    # The foot cap (12 m/s) would have thrown all of this distance away at 13 m/s.
    fast = analysis.best_efforts(t, t * 13.0, RIDE_EFFORTS, max_speed=30.0)
    assert fast and fast[0][2] == pytest.approx(5000 / 13.0, abs=0.5)
