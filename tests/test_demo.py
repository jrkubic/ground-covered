from datetime import datetime

import numpy as np
import pytest

from groundcovered import db, demo


def grid_osm(step_lat=0.0012, step_lon=0.0016):
    """A street grid over the demo area, standing in for Central Park's real paths."""
    s, w, n, e = demo.BBOX
    lats = np.arange(s, n + 1e-9, step_lat)
    lons = np.arange(w, e + 1e-9, step_lon)
    nid = lambda i, j: 1 + i * len(lons) + j
    els = [{"type": "node", "id": nid(i, j), "lat": float(la), "lon": float(lo)}
           for i, la in enumerate(lats) for j, lo in enumerate(lons)]
    wid = 10_000
    for i in range(len(lats)):
        els.append({"type": "way", "id": wid, "nodes": [nid(i, j) for j in range(len(lons))], "tags": {"highway": "service"}}); wid += 1
    for j in range(len(lons)):
        els.append({"type": "way", "id": wid, "nodes": [nid(i, j) for i in range(len(lats))], "tags": {"highway": "footway"}}); wid += 1
    return {"elements": els}


@pytest.fixture(scope="module")
def graphs():
    osm = grid_osm()
    return demo.Graph(osm, demo.FOOT_WAYS), demo.Graph(osm, demo.BIKE_WAYS)


def test_route_follows_the_network(graphs):
    foot, _ = graphs
    xy = foot.route([demo.P["home"], demo.P["res_n"], demo.P["home"]])
    steps = np.hypot(*np.diff(xy, axis=0).T)
    assert len(xy) > 10 and steps.max() < 140  # never jumps further than one grid block


def test_streams_are_consistent(graphs):
    import random
    foot, _ = graphs
    xy = foot.route([demo.P["home"], demo.P["west86"], demo.P["home"]])
    st = demo.synth_streams(xy, speed=3.2, rng=random.Random(1), kind="run")
    n = len(st["time"])
    assert all(len(v) == n for v in st.values())
    assert np.all(np.diff(st["distance"]) >= 0) and st["time"][-1] == n - 1
    assert 2.6 < st["distance"][-1] / st["time"][-1] < 3.8  # around the asked-for speed
    assert 120 < np.mean(st["heartrate"]) < 185


@pytest.fixture(scope="module")
def demo_db(graphs, tmp_path_factory):
    conn = db.open_db(tmp_path_factory.mktemp("demo") / "d.db")
    foot, bike = graphs
    n = demo.generate(conn, foot, bike, end=datetime(2026, 11, 30), seed=3, days=90)
    return conn, n


def test_generate_makes_every_kind_of_activity(demo_db):
    conn, n = demo_db
    cats = dict(conn.execute("SELECT category, COUNT(*) FROM activities GROUP BY category").fetchall())
    assert sum(cats.values()) == n and n > 50
    assert {"run", "walk", "strength"} <= set(cats)
    assert demo.is_demo(conn)
    no_gps = conn.execute("SELECT COUNT(*) FROM activities WHERE category != 'strength' AND has_streams = 0").fetchone()[0]
    assert no_gps == 0
    assert conn.execute("SELECT COUNT(*) FROM regions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM best_efforts").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM activities WHERE source != 'demo'").fetchone()[0] == 0


def test_the_runner_gets_fitter(demo_db):
    conn, _ = demo_db
    speeds = [r[0] for r in conn.execute(
        "SELECT avg_speed FROM activities WHERE category = 'run' AND name NOT LIKE '%interval%' ORDER BY start_utc")]
    assert np.mean(speeds[-8:]) > np.mean(speeds[:8])


def test_same_seed_same_year(graphs, tmp_path):
    foot, bike = graphs
    totals = []
    for k in range(2):
        conn = db.open_db(tmp_path / f"{k}.db")
        demo.generate(conn, foot, bike, end=datetime(2026, 11, 30), seed=9, days=21)
        totals.append(conn.execute("SELECT ROUND(SUM(distance_m)) FROM activities").fetchone()[0])
    assert totals[0] == totals[1]
