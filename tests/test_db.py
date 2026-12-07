import numpy as np
import pytest

from groundcovered import db


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.migrate(c)
    yield c
    c.close()


def activity(**over):
    row = {"source": "strava", "source_id": "1", "name": "Morning Run", "sport": "Run",
           "start_utc": "2026-11-22T20:09:21Z", "start_local": "2026-11-22T15:09:21",
           "distance_m": 5000.0, "moving_s": 1620}
    row.update(over)
    return row


def test_migrate_is_idempotent(conn):
    db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"activities", "streams", "best_efforts", "regions", "sync_state", "credentials"} <= tables


def test_upsert_updates_instead_of_duplicating(conn):
    a = db.upsert_activity(conn, activity())
    b = db.upsert_activity(conn, activity(name="Renamed"))
    assert a == b
    rows = conn.execute("SELECT name FROM activities").fetchall()
    assert [r["name"] for r in rows] == ["Renamed"]


def test_upsert_keeps_unspecified_columns(conn):
    a = db.upsert_activity(conn, activity(description="hello"))
    db.upsert_activity(conn, activity())
    assert db.get_activity(conn, a)["description"] == "hello"


@pytest.mark.parametrize("kind,values", [
    ("altitude", [301.3, 298.4, 301.9]),
    ("time", [0, 5, 9]),
    ("moving", [False, True, True]),
    ("latlng", [[45.5185, -122.6797], [45.5278, -122.6868]]),
])
def test_stream_round_trip(conn, kind, values):
    a = db.upsert_activity(conn, activity())
    db.put_stream(conn, a, kind, values)
    got = db.get_streams(conn, a)[kind]
    np.testing.assert_allclose(np.asarray(got, dtype=float), np.asarray(values, dtype=float))


def test_get_streams_filters_kinds(conn):
    a = db.upsert_activity(conn, activity())
    db.put_stream(conn, a, "time", [0, 1])
    db.put_stream(conn, a, "altitude", [1.0, 2.0])
    assert set(db.get_streams(conn, a, ["time"])) == {"time"}


def test_best_efforts_replace(conn):
    a = db.upsert_activity(conn, activity())
    db.put_best_efforts(conn, a, [(1000.0, "1K", 240.0, 0, 10)])
    db.put_best_efforts(conn, a, [(1609.344, "1 mile", 400.0, 0, 20)])
    rows = conn.execute("SELECT label FROM best_efforts").fetchall()
    assert [r["label"] for r in rows] == ["1 mile"]


def test_state_and_credentials(conn):
    assert db.get_state(conn, "missing", "x") == "x"
    db.set_state(conn, "cursor", "42")
    assert db.get_state(conn, "cursor") == "42"
    assert db.load_credentials(conn) is None
    db.save_credentials(conn, {"access_token": "a", "refresh_token": "r", "expires_at": 10,
                               "athlete_id": "7", "scope": "read", "units": "imperial"})
    creds = db.load_credentials(conn)
    assert creds["refresh_token"] == "r" and creds["units"] == "imperial"


def test_delete_activity_cascades(conn):
    a = db.upsert_activity(conn, activity())
    db.put_stream(conn, a, "time", [0, 1])
    db.delete_activity(conn, a)
    assert conn.execute("SELECT COUNT(*) FROM streams").fetchone()[0] == 0


def test_v1_database_upgrades_with_categories(tmp_path):
    c = db.connect(tmp_path / "old.db")
    c.executescript(db._SCHEMA_V1)
    c.execute("PRAGMA user_version = 1")
    for i, sport in enumerate(["Run", "Ride", "WeightTraining", "Kitesurf"]):
        c.execute("INSERT INTO activities (source, source_id, sport, start_utc, start_local) VALUES ('strava', ?, ?, 'x', 'x')",
                  (str(i), sport))
    c.commit()
    db.migrate(c)
    cats = [r[0] for r in c.execute("SELECT category FROM activities ORDER BY source_id")]
    assert cats == ["run", "ride", "strength", "other"]
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION



def test_v3_marks_already_downloaded_routes(tmp_path):
    c = db.connect(tmp_path / "v2.db")
    c.executescript(db._SCHEMA_V1)
    db._v2_category(c)
    c.execute("PRAGMA user_version = 2")
    for i, (streams, detail) in enumerate([(1, 1), (0, 1), (0, 0)]):
        c.execute("INSERT INTO activities (source, source_id, start_utc, start_local, has_streams, has_detail) "
                  "VALUES ('strava', ?, 'x', 'x', ?, ?)", (str(i), streams, detail))
    c.commit()
    db.migrate(c)
    assert [r[0] for r in c.execute("SELECT streams_checked FROM activities ORDER BY source_id")] == [1, 1, 0]


def test_v4_adds_import_records(tmp_path):
    c = db.connect(tmp_path / "v3.db")
    c.executescript(db._SCHEMA_V1)
    db._v2_category(c)
    c.executescript(db._SCHEMA_V3)
    c.execute("PRAGMA user_version = 3")
    c.execute("INSERT INTO activities (source, source_id, start_utc, start_local) VALUES ('strava', '1', 'x', 'x')")
    c.commit()
    db.migrate(c)
    assert c.execute("SELECT import_id FROM activities").fetchone()[0] is None
    assert c.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
