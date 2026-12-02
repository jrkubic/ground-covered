import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from groundcovered import db, sync
from groundcovered.api import create_app
from groundcovered.config import Settings
from groundcovered.geo import encode_polyline


def detail(i, day, km=5.0, pace=300.0, sport="Run", lat=45.5190):
    pts = [(lat, -122.6790), (lat + 0.01, -122.6790)]
    return {"id": 500 + i, "name": f"Run {i}", "sport_type": sport, "description": f"note {i}",
            "start_date": f"2026-11-{day:02d}T14:00:00Z", "start_date_local": f"2026-11-{day:02d}T09:00:00Z",
            "distance": km * 1000, "moving_time": km * pace, "elapsed_time": km * pace + 30,
            "total_elevation_gain": 20.0, "average_speed": 1000 / pace, "max_speed": 5.0,
            "map": {"summary_polyline": encode_polyline(pts)}, "location_city": "Portland",
            "location_state": "Oregon"}


def streams(n=6000, pace=300.0, lat=45.5190):
    t = np.arange(n, dtype=float)
    return {"time": t.tolist(), "distance": (t * 1000 / pace).tolist(),
            "latlng": [[lat + i * 1e-6, -122.6790] for i in range(n)],
            "altitude": (300 + np.sin(t / 300)).tolist(), "velocity_smooth": [1000 / pace] * n,
            "moving": [True] * n}


@pytest.fixture
def settings(tmp_path):
    return Settings(home=tmp_path / "home", client_id="123", client_secret="sec")


@pytest.fixture
def seeded(settings):
    settings.home.mkdir(parents=True)
    c = db.open_db(settings.db_path)
    sync.ingest(c, detail(0, 2, pace=330), streams(pace=330))
    sync.ingest(c, detail(1, 5, pace=300), streams(pace=300))
    sync.ingest(c, detail(2, 20, pace=280), streams(pace=280))
    sync.ingest(c, detail(3, 21, sport="Walk", pace=700), {})
    sync.ingest(c, detail(4, 22, pace=100), {})  # suspect: 10 m/s average
    sync.assign_regions(c)
    db.save_credentials(c, {"access_token": "a", "refresh_token": "r", "expires_at": 4_000_000_000,
                            "athlete_id": "7", "athlete_name": "Test Runner", "units": "imperial"})
    c.close()
    return settings


def fake_world_builder(region, cache_dir, *, http, progress):
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "heightmap.f32").write_bytes(np.zeros(4, dtype="<f4").tobytes())
    world = {"version": 1, "center": [45.5230, -122.6823], "bbox": region["bbox"], "terrain": {"grid": [2, 2]}, "roads": []}
    (cache_dir / "world.json").write_text(json.dumps(world))
    progress("Done", 1.0)
    return world


@pytest.fixture
def client(seeded):
    return TestClient(create_app(seeded, world_builder=fake_world_builder))


def test_status(client):
    s = client.get("/api/status").json()
    assert s["connected"] and s["athlete"]["name"] == "Test Runner"
    assert s["units"] == "imperial"
    assert s["counts"] == {"activities": 5, "with_streams": 3, "suspect": 1, "regions": 1}


def test_activity_list_filters_by_sport(client):
    runs = client.get("/api/activities", params={"sport": "Run"}).json()
    assert len(runs) == 4 and all(a["sport"] == "Run" for a in runs)
    assert runs[0]["start_local"] > runs[-1]["start_local"]


def test_activity_detail_has_efforts_nav_and_link(client):
    acts = client.get("/api/activities", params={"sport": "Run"}).json()
    mid = [a for a in acts if a["name"] == "Run 1"][0]
    d = client.get(f"/api/activities/{mid['id']}").json()
    assert d["description"] == "note 1"
    assert {"1K", "1 mile", "5K"} <= {e["label"] for e in d["best_efforts"]}
    assert d["prev_id"] and d["next_id"]
    assert d["url"] == "https://www.strava.com/activities/501"


def test_streams_are_downsampled_with_local_xy(client):
    a = [x for x in client.get("/api/activities").json() if x["has_streams"]][0]
    s = client.get(f"/api/activities/{a['id']}/streams").json()
    assert s["original_n"] == 6000 and s["n"] <= 4000
    assert len(s["xy"]) == 2 * s["n"] and len(s["altitude"]) == s["n"]
    assert s["index"][0] == 0 and s["index"][-1] == 5999


def test_missing_activity_404(client):
    assert client.get("/api/activities/999").status_code == 404


def test_routes_are_simplified_local_metres(client):
    region = client.get("/api/regions").json()[0]
    body = client.get(f"/api/regions/{region['id']}/routes").json()
    assert len(body["routes"]) == 4  # the suspect run has no region
    straight = body["routes"][0]["xy"]
    assert len(straight) == 4  # a straight line simplifies to its two ends
    assert abs(straight[3] - straight[1]) == pytest.approx(5999 * 1e-6 * 111035, rel=0.01)


def test_weekly_and_streaks(client):
    w = client.get("/api/stats/weekly", params={"today": "2026-11-21"}).json()
    assert w["weeks"][0]["week"] == "2026-11-02"  # Nov 2, 2026 is a Monday
    assert w["totals"]["count"] == 4  # three runs and a walk; the suspect run is excluded
    assert w["streaks"] == {"longest": 2, "current": 2}


def test_trends_pace(client):
    t = client.get("/api/stats/trends", params={"sport": "Run"}).json()
    assert [round(x["pace_s_per_km"]) for x in t] == [330, 300, 280]


def test_bests_progression(client):
    b = {x["label"]: x for x in client.get("/api/bests").json()}
    k = b["1K"]
    assert [e["pr"] for e in k["efforts"]] == [True, True, True]
    assert k["best"]["elapsed_s"] == pytest.approx(280, abs=1)
    assert k["top"][0]["elapsed_s"] <= k["top"][-1]["elapsed_s"]


def test_world_builds_in_background_then_serves(client):
    rid = client.get("/api/regions").json()[0]["id"]
    first = client.get(f"/api/regions/{rid}/world")
    assert first.status_code in (200, 202)
    for _ in range(50):
        if client.get(f"/api/regions/{rid}/world/status").json()["status"] == "ready":
            break
        time.sleep(0.02)
    world = client.get(f"/api/regions/{rid}/world").json()
    assert world["version"] == 1
    assert len(client.get(f"/api/regions/{rid}/world/heightmap").content) == 16


def test_login_redirects_to_strava(client):
    r = client.get("/auth/login", follow_redirects=False)
    assert r.status_code == 307
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["client_id"] == ["123"] and q["state"]


def test_callback_rejects_unknown_state(client):
    assert client.get("/auth/callback", params={"code": "x", "state": "nope",
                                                "scope": "read,activity:read_all"}).status_code == 400


def test_callback_stores_tokens(seeded):
    def handler(request):
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "new", "refresh_token": "r2",
                                             "expires_at": 4_100_000_000, "athlete": {"id": 9}})
        return httpx.Response(200, json=[], headers={"X-ReadRateLimit-Limit": "100,1000",
                                                    "X-ReadRateLimit-Usage": "1,1"})

    app = create_app(seeded, http_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    c = TestClient(app)
    state = parse_qs(urlparse(c.get("/auth/login", follow_redirects=False).headers["location"]).query)["state"][0]
    r = c.get("/auth/callback", params={"code": "abc", "state": state, "scope": "read,activity:read_all"},
              follow_redirects=False)
    assert r.headers["location"] == "/#/map"
    conn = db.open_db(seeded.db_path)
    assert db.load_credentials(conn)["access_token"] == "new"
    conn.close()


def test_sync_requires_connection(settings):
    c = TestClient(create_app(settings))
    assert c.post("/api/sync").status_code == 400


@pytest.fixture
def mixed(settings):
    """Two runs, one ride with GPS, and one strength session without."""
    settings.home.mkdir(parents=True)
    c = db.open_db(settings.db_path)
    sync.ingest(c, detail(0, 2, pace=300), streams(pace=300))
    sync.ingest(c, detail(1, 3, pace=290), streams(pace=290))
    ride = detail(2, 4, km=20, pace=144, sport="Ride")  # 25 km/h
    sync.ingest(c, ride, streams(n=3000, pace=144))
    lift = detail(3, 4, km=0, sport="WeightTraining") | {"distance": 0, "moving_time": 3600, "map": {}}
    sync.ingest(c, lift, {})
    sync.assign_regions(c)
    c.close()
    return TestClient(create_app(settings))


def test_categories_report_counts_and_measures(mixed):
    cats = {c["key"]: c for c in mixed.get("/api/categories").json()}
    assert cats["run"]["count"] == 2 and cats["run"]["measure"] == "pace"
    assert cats["ride"]["count"] == 1 and cats["ride"]["measure"] == "speed" and cats["ride"]["with_streams"] == 1
    assert cats["strength"]["count"] == 1 and cats["strength"]["moving_s"] == 3600
    assert cats["walk"]["count"] == 0


def test_activities_filter_by_category(mixed):
    rides = mixed.get("/api/activities", params={"category": "ride"}).json()
    assert [a["sport"] for a in rides] == ["Ride"] and rides[0]["category"] == "ride"


def test_bests_are_per_category(mixed):
    runs = {b["label"] for b in mixed.get("/api/bests").json()}
    rides = {b["label"]: b for b in mixed.get("/api/bests", params={"category": "ride"}).json()}
    assert "1 mile" in runs and "5 mile" not in runs
    assert "5 mile" in rides and "1 mile" not in rides
    assert rides["10K"]["best"]["elapsed_s"] == pytest.approx(10000 / (1000 / 144), abs=2)


def test_weekly_counts_strength_time(mixed):
    w = mixed.get("/api/stats/weekly", params={"category": "strength"}).json()
    assert w["totals"]["count"] == 1 and w["totals"]["moving_s"] == 3600 and w["totals"]["distance_m"] == 0
    assert w["days"] == [{"date": "2026-11-04", "distance_m": 0.0, "moving_s": 3600.0, "count": 1}]


def test_trends_include_speed_for_rides(mixed):
    t = mixed.get("/api/stats/trends", params={"category": "ride"}).json()
    assert t[0]["avg_speed"] == pytest.approx(1000 / 144, rel=1e-3)


def test_world_rebuilds_when_region_outgrows_it(client, seeded):
    rid = client.get("/api/regions").json()[0]["id"]
    client.get(f"/api/regions/{rid}/world")
    for _ in range(50):
        if client.get(f"/api/regions/{rid}/world/status").json()["status"] == "ready":
            break
        time.sleep(0.02)
    assert client.get(f"/api/regions/{rid}/world").status_code == 200
    c = db.open_db(seeded.db_path)
    with c:
        c.execute("UPDATE regions SET north = north + 0.05 WHERE id = ?", (rid,))  # a new ride further north
    c.close()
    assert client.get(f"/api/regions/{rid}/world").status_code == 202


def test_activity_description_fetched_on_demand(settings):
    settings.home.mkdir(parents=True)
    c = db.open_db(settings.db_path)
    aid = db.upsert_activity(c, sync.normalize_activity(detail(0, 2) | {"description": None}) | {"description": ""})
    db.save_credentials(c, {"access_token": "a", "refresh_token": "r", "expires_at": 4_000_000_000})
    c.close()

    def handler(request):
        assert request.url.path == "/api/v3/activities/500"
        return httpx.Response(200, json=detail(0, 2) | {"description": "fetched now"},
                              headers={"X-ReadRateLimit-Limit": "100,1000", "X-ReadRateLimit-Usage": "1,1"})

    app = create_app(settings, http_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    body = TestClient(app).get(f"/api/activities/{aid}").json()
    assert body["description"] == "fetched now"


def test_activity_detail_failure_still_returns_summary(settings):
    settings.home.mkdir(parents=True)
    c = db.open_db(settings.db_path)
    aid = db.upsert_activity(c, sync.normalize_activity(detail(0, 2)) | {"description": ""})
    db.save_credentials(c, {"access_token": "a", "refresh_token": "r", "expires_at": 4_000_000_000})
    c.close()
    offline = lambda: httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("offline"))))
    body = TestClient(create_app(settings, http_factory=offline)).get(f"/api/activities/{aid}").json()
    assert body["name"] == "Run 0" and body["description"] == ""
