import httpx
import numpy as np
import pytest

from groundcovered import db, sync
from groundcovered.geo import encode_polyline
from groundcovered.strava import StravaClient


def summary(i, start="2026-11-%02dT14:00:00Z", lat=45.5190, lon=-122.6790, sport="Run", speed=3.4):
    pts = [(lat, lon), (lat + 0.004, lon + 0.002), (lat + 0.008, lon)]
    return {
        "id": 1000 + i, "name": f"Run {i}", "sport_type": sport, "type": sport,
        "start_date": start % (i + 1), "start_date_local": (start % (i + 1)).replace("14:00", "09:00"),
        "timezone": "(GMT-05:00) America/New_York", "distance": 3000.0 + i, "moving_time": 900,
        "elapsed_time": 950, "total_elevation_gain": 12.0, "average_speed": speed, "max_speed": 5.0,
        "average_heartrate": 150.0, "map": {"summary_polyline": encode_polyline(pts)},
        "location_city": "Portland", "location_state": "Oregon",
    }


def streams_for(n=200, pace=300.0):
    t = list(range(n))
    d = [i * 1000.0 / pace for i in t]
    latlng = [[45.5190 + i * 1e-5, -122.6790] for i in t]
    return {"time": {"data": t}, "distance": {"data": d}, "latlng": {"data": latlng},
            "altitude": {"data": [300.0 + i * 0.01 for i in t]},
            "velocity_smooth": {"data": [1000.0 / pace] * n}, "moving": {"data": [True] * n}}


class FakeStrava:
    def __init__(self, activities):
        self.activities = {a["id"]: a for a in activities}
        self.calls = []
        self.daily_budget = None
        self.short_limit = 100
        self.count_short = False  # report real 15-minute usage instead of a constant

    def handler(self, request: httpx.Request):
        path = request.url.path.removeprefix("/api/v3")
        self.calls.append(path)
        used = len(self.calls)
        headers = {"X-ReadRateLimit-Limit": f"{self.short_limit},{self.daily_budget or 1000}",
                   "X-ReadRateLimit-Usage": f"{used if self.count_short else 1},{used}"}
        if path == "/athlete":
            return httpx.Response(200, json={"id": 7, "measurement_preference": "feet"}, headers=headers)
        if path == "/athlete/activities":
            after = int(request.url.params.get("after", 0))
            page = int(request.url.params["page"])
            items = sorted(self.activities.values(), key=lambda a: a["start_date"], reverse=True)
            items = [a for a in items if sync.parse_utc(a["start_date"]) > after]
            per = int(request.url.params["per_page"])
            return httpx.Response(200, json=items[(page - 1) * per: page * per], headers=headers)
        parts = path.strip("/").split("/")
        aid = int(parts[1])
        if len(parts) == 2:
            return httpx.Response(200, json={**self.activities[aid], "description": f"desc {aid}"}, headers=headers)
        return httpx.Response(200, json=streams_for(), headers=headers)

    def client(self):
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        self.slept = []
        return StravaClient(http, lambda: "tok", sleeper=self.slept.append)


@pytest.fixture
def conn(tmp_path):
    c = db.open_db(tmp_path / "t.db")
    db.save_credentials(c, {"access_token": "a", "refresh_token": "r", "expires_at": 1})
    yield c
    c.close()


def test_normalize_activity_maps_fields():
    row = sync.normalize_activity(summary(0))
    assert row["source"] == "strava" and row["source_id"] == "1000"
    assert row["start_utc"] == "2026-11-01T14:00:00Z"
    assert row["start_local"] == "2026-11-01T09:00:00"
    assert row["timezone"] == "America/New_York"
    assert row["location"] == "Portland, Oregon"
    assert row["distance_m"] == 3000.0 and row["avg_hr"] == 150.0
    assert row["suspect"] == 0


def test_first_sync_stores_everything(conn):
    fake = FakeStrava([summary(i) for i in range(3)])
    result = sync.run_sync(conn, fake.client())
    assert result["listed"] == 3 and result["detailed"] == 3 and result["stopped"] is None
    rows = conn.execute("SELECT * FROM activities ORDER BY start_utc").fetchall()
    assert [r["description"] for r in rows] == ["desc 1000", "desc 1001", "desc 1002"]
    assert all(r["has_streams"] == 1 and r["region_id"] for r in rows)
    streams = db.get_streams(conn, rows[0]["id"])
    assert set(streams) >= {"time", "distance", "latlng", "altitude", "velocity", "moving"}
    efforts = conn.execute("SELECT label FROM best_efforts WHERE activity_id=?", (rows[0]["id"],)).fetchall()
    assert "400m" in [e["label"] for e in efforts]
    assert db.load_credentials(conn)["units"] == "imperial"
    assert conn.execute("SELECT name, activity_count FROM regions").fetchall()[0]["activity_count"] == 3


def test_second_sync_fetches_only_new(conn):
    fake = FakeStrava([summary(i) for i in range(3)])
    sync.run_sync(conn, fake.client())
    fake.activities[2000] = summary(9) | {"id": 2000}
    fake.calls.clear()
    result = sync.run_sync(conn, fake.client())
    detail_calls = [c for c in fake.calls if c.startswith("/activities/")]
    assert detail_calls == ["/activities/2000/streams", "/activities/2000"]  # route first, description last
    assert result["detailed"] == 1


def test_full_sync_removes_deleted(conn):
    fake = FakeStrava([summary(i) for i in range(3)])
    sync.run_sync(conn, fake.client())
    del fake.activities[1001]
    sync.run_sync(conn, fake.client(), full=True)
    ids = [r[0] for r in conn.execute("SELECT source_id FROM activities ORDER BY source_id")]
    assert ids == ["1000", "1002"]


def test_rate_limit_stops_cleanly_and_resumes(conn):
    fake = FakeStrava([summary(i) for i in range(5)])
    fake.daily_budget = 8  # athlete + list pages + a few details, then exhausted
    result = sync.run_sync(conn, fake.client())
    assert result["stopped"] and result["remaining"] > 0
    fake.daily_budget = 1000
    fake.calls.clear()
    result = sync.run_sync(conn, fake.client())
    assert result["remaining"] == 0
    assert conn.execute("SELECT COUNT(*) FROM activities WHERE has_detail=1").fetchone()[0] == 5


def test_suspect_activity_gets_no_best_efforts(conn):
    fake = FakeStrava([summary(0, speed=8.3)])
    sync.run_sync(conn, fake.client())
    row = conn.execute("SELECT * FROM activities").fetchone()
    assert row["suspect"] == 1 and row["region_id"] is None
    assert conn.execute("SELECT COUNT(*) FROM best_efforts").fetchone()[0] == 0


def test_activity_without_gps_is_kept_without_region(conn):
    s = summary(0) | {"map": {"summary_polyline": ""}}
    fake = FakeStrava([s])
    sync.run_sync(conn, fake.client())
    row = conn.execute("SELECT * FROM activities").fetchone()
    assert row["has_detail"] == 1 and row["has_streams"] == 0 and row["region_id"] is None
    assert not any(c.endswith("/streams") for c in fake.calls)



def test_routes_cost_one_request_each(conn):
    fake = FakeStrava([summary(i) for i in range(4)])
    result = sync.run_sync(conn, fake.client(), details=False)
    activity_calls = [c for c in fake.calls if c.startswith("/activities/")]
    assert len(activity_calls) == 4 and all(c.endswith("/streams") for c in activity_calls)
    assert result["streams"] == 4 and result["details_pending"] == 4
    assert conn.execute("SELECT COUNT(*) FROM best_efforts").fetchone()[0] > 0  # efforts need no detail


def test_descriptions_never_wait_for_the_rate_limit(conn):
    fake = FakeStrava([summary(i) for i in range(3)])
    fake.count_short, fake.short_limit = True, 12  # budget (minus reserve) runs out right after the routes
    result = sync.run_sync(conn, fake.client())
    assert result["streams"] == 3 and result["detailed"] == 0 and result["details_pending"] == 3
    assert fake.slept == [] and result["stopped"] is None


def test_map_regions_exist_before_any_route_downloads(conn):
    fake = FakeStrava([summary(i) for i in range(3)])
    fake.daily_budget = 9  # athlete + two list pages, then the daily reserve is hit
    result = sync.run_sync(conn, fake.client())
    assert result["stopped"] and result["remaining"] == 3
    assert conn.execute("SELECT COUNT(*) FROM activities WHERE region_id IS NOT NULL").fetchone()[0] == 3


def test_activities_without_routes_are_not_fetched_again(conn):
    lift = summary(0, sport="WeightTraining") | {"map": {"summary_polyline": ""}, "distance": 0}
    fake = FakeStrava([lift])
    sync.run_sync(conn, fake.client(), details=False)
    sync.run_sync(conn, fake.client(), details=False)
    assert not any(c.endswith("/streams") for c in fake.calls)


def test_sync_skips_activities_already_imported_from_files(conn):
    from groundcovered.formats import Parsed
    from groundcovered.importer import store
    from datetime import datetime, timezone
    store(conn, Parsed(start=datetime(2026, 11, 1, 14, 0, 30, tzinfo=timezone.utc), sport="Run",
                       moving_s=900, distance_m=3000, source_id="watch-file"))
    fake = FakeStrava([summary(0), summary(1)])  # summary(0) starts 2026-11-01T14:00:00Z
    result = sync.run_sync(conn, fake.client(), details=False)
    assert result["duplicates"] == 1
    assert [r[0] for r in conn.execute("SELECT source FROM activities ORDER BY start_utc")] == ["file", "strava"]
    assert sync.run_sync(conn, fake.client(), details=False)["duplicates"] == 1  # still one copy
