import gzip
import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from fitwriter import make_activity
from groundcovered import db, formats, importer, places
from groundcovered.api import create_app
from groundcovered.config import Settings

START = datetime(2026, 11, 2, 13, 0, tzinfo=timezone.utc)  # 08:00 in New York


def line(n=400, lat=45.5200, lon=-122.6800, step=2.6e-5):
    """A straight-ish track north, ~2.9 m per point."""
    return [(lat + i * step, lon + 0.3 * step * np.sin(i / 40)) for i in range(n)]


def gpx(points, start=START, *, name="Morning loop", type_="running", hr=True, step_s=1):
    pts = []
    for i, (la, lo) in enumerate(points):
        t = (start + timedelta(seconds=i * step_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ext = (f"<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{140 + i % 10}</gpxtpx:hr>"
               "<gpxtpx:cad>84</gpxtpx:cad></gpxtpx:TrackPointExtension></extensions>") if hr else ""
        pts.append(f'<trkpt lat="{la:.7f}" lon="{lo:.7f}"><ele>{30 + i * 0.02:.2f}</ele><time>{t}</time>{ext}</trkpt>')
    return (f'<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="test" '
            f'xmlns="http://www.topografix.com/GPX/1/1" '
            f'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
            f'<trk><name>{name}</name><type>{type_}</type><trkseg>{"".join(pts)}</trkseg></trk></gpx>').encode()


def tcx(points, start=START, sport="Biking", step_s=1):
    tps = []
    for i, (la, lo) in enumerate(points):
        t = (start + timedelta(seconds=i * step_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        tps.append(f"<Trackpoint><Time>{t}</Time><Position><LatitudeDegrees>{la}</LatitudeDegrees>"
                   f"<LongitudeDegrees>{lo}</LongitudeDegrees></Position><AltitudeMeters>50</AltitudeMeters>"
                   f"<HeartRateBpm><Value>130</Value></HeartRateBpm><Extensions><ns3:TPX><ns3:Watts>210</ns3:Watts>"
                   f"</ns3:TPX></Extensions></Trackpoint>")
    return ('<?xml version="1.0"?><TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" '
            'xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2"><Activities>'
            f'<Activity Sport="{sport}"><Id>{start.strftime("%Y-%m-%dT%H:%M:%SZ")}</Id>'
            f'<Lap StartTime="x"><TotalTimeSeconds>{(len(points) - 1) * step_s}</TotalTimeSeconds>'
            f'<DistanceMeters>9999</DistanceMeters><Track>{"".join(tps)}</Track></Lap>'
            '<Notes>Commute home</Notes></Activity></Activities></TrainingCenterDatabase>').encode()


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def conn(tmp_path_factory):
    c = db.open_db(tmp_path_factory.mktemp("db") / "t.db")  # away from the folders being imported
    yield c
    c.close()


def rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM activities ORDER BY start_utc")]


# ---------------------------------------------------------------- single files

def test_gpx_run_with_heart_rate(conn, tmp_path):
    (tmp_path / "run.gpx").write_bytes(gpx(line(1300)))
    result = importer.import_paths(conn, [tmp_path / "run.gpx"], tz="America/New_York")
    assert result["imported"] == 1 and not result["errors"]
    r = rows(conn)[0]
    assert (r["source"], r["sport"], r["category"], r["name"]) == ("file", "Run", "run", "Morning loop")
    assert r["start_utc"] == "2026-11-02T13:00:00Z" and r["start_local"] == "2026-11-02T08:00:00"
    assert r["distance_m"] == pytest.approx(3760, rel=0.02)
    assert r["moving_s"] == pytest.approx(1299) and r["avg_hr"] == pytest.approx(144.5, abs=0.5)
    assert r["has_streams"] == 1 and r["region_id"] is not None and r["polyline"]
    s = db.get_streams(conn, r["id"])
    assert {"time", "latlng", "distance", "altitude", "heartrate", "cadence", "velocity"} <= set(s)
    assert len(s["time"]) == 1300 and s["time"][-1] == 1299
    labels = [e[0] for e in conn.execute("SELECT label FROM best_efforts WHERE activity_id = ?", (r["id"],))]
    assert "1 mile" in labels and "5K" not in labels
    assert json.loads(r["raw_json"]) == {"origin": "run.gpx", "format": "gpx"}


def test_tcx_ride_uses_lap_totals_and_power(conn, tmp_path):
    (tmp_path / "ride.tcx").write_bytes(tcx(line(600, step=8e-5)))
    importer.import_paths(conn, [tmp_path], tz="UTC")
    r = rows(conn)[0]
    assert (r["sport"], r["category"], r["description"]) == ("Ride", "ride", "Commute home")
    assert r["distance_m"] == 9999 and r["moving_s"] == 599
    assert r["name"] == "Lunch Ride"  # 13:00 UTC
    assert set(db.get_streams(conn, r["id"])) >= {"watts", "heartrate"}


def test_fit_keeps_its_own_local_time_and_totals(conn, tmp_path):
    (tmp_path / "a.fit").write_bytes(make_activity(START, line(500), utc_offset_s=-7 * 3600))
    importer.import_paths(conn, [tmp_path], tz="America/New_York")  # the file's own offset wins
    r = rows(conn)[0]
    assert r["start_local"] == "2026-11-02T06:00:00" and r["sport"] == "Run"
    assert r["elev_gain_m"] == 12 and r["max_hr"] == 160


def test_non_activity_fit_and_planned_routes_are_ignored(conn, tmp_path):
    (tmp_path / "sleep.fit").write_bytes(make_activity(START, line(5), file_type="monitoring"))
    (tmp_path / "route.gpx").write_bytes(b'<gpx><rte><rtept lat="1" lon="2"/></rte></gpx>')
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8")
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 0 and result["ignored"] == 3 and not result["errors"]


def test_a_broken_file_does_not_stop_the_rest(conn, tmp_path):
    (tmp_path / "bad.gpx").write_bytes(b"<gpx><trk>")
    (tmp_path / "good.gpx").write_bytes(gpx(line(50)))
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 1 and len(result["errors"]) == 1 and "bad.gpx" in result["errors"][0]


def test_reimport_and_same_activity_from_two_files(conn, tmp_path):
    (tmp_path / "a.gpx").write_bytes(gpx(line(200)))
    (tmp_path / "a.fit").write_bytes(make_activity(START + timedelta(seconds=20), line(200)))
    first = importer.import_paths(conn, [tmp_path])
    assert first["imported"] == 1 and first["merged"] == 1  # two copies in one import: not "already here"
    again = importer.import_paths(conn, [tmp_path])
    assert again["imported"] == 0 and again["already"] + again["duplicates"] == 2
    assert len(rows(conn)) == 1


def test_different_kinds_at_the_same_time_are_both_kept(conn, tmp_path):
    (tmp_path / "walk.gpx").write_bytes(gpx(line(200, step=1e-5), type_="walking"))
    (tmp_path / "log.csv").write_text("date,sport,duration\n2026-11-02T13:00:30Z,WeightTraining,40 min\n")
    assert importer.import_paths(conn, [tmp_path])["imported"] == 2


# ---------------------------------------------------------------- your own CSV

def test_csv_with_units_in_headers_and_values(conn, tmp_path):
    (tmp_path / "log.csv").write_text(
        "Date,Type,Title,Time,Distance (mi),Elevation Gain (ft),Avg HR,Shoes\n"
        "2026-11-03 07:00,Running,Tempo,0:40:00,5,100,155,Pegasus\n"
        "11/04/2026 18:30,Strength Training,,1h 5m,,,,\n"
        "2026-11-05,Swim,Pool,2400,1.2 km,,,\n"
        "not a date,Run,,,,,,\n")
    result = importer.import_paths(conn, [tmp_path], tz="America/Denver")
    assert result["imported"] == 3 and len(result["errors"]) == 1 and "row 5" in result["errors"][0]
    run, lift, swim = rows(conn)
    assert (run["sport"], run["name"], run["start_local"]) == ("Run", "Tempo", "2026-11-03T07:00:00")
    assert run["start_utc"] == "2026-11-03T14:00:00Z"
    assert run["distance_m"] == pytest.approx(5 * 1609.344) and run["elev_gain_m"] == pytest.approx(30.48)
    assert run["avg_speed"] == pytest.approx(5 * 1609.344 / 2400) and run["avg_hr"] == 155
    assert json.loads(run["raw_json"])["extra"] == {"Shoes": "Pegasus"}  # extra columns kept for SQL
    assert (lift["sport"], lift["category"], lift["moving_s"], lift["name"]) == ("WeightTraining", "strength", 3900, "Evening Weight Training")
    assert (swim["sport"], swim["distance_m"], swim["moving_s"]) == ("Swim", 1200, 2400)


def test_template_imports_cleanly(conn, tmp_path):
    (tmp_path / "t.csv").write_text(formats.CSV_TEMPLATE)
    result = importer.import_paths(conn, [tmp_path], tz="UTC")
    assert result["imported"] == 4 and not result["errors"]
    assert sorted(r["category"] for r in rows(conn)) == ["other", "ride", "run", "strength"]


def test_csv_without_dates_is_not_an_activity_table(conn, tmp_path):
    (tmp_path / "shoes.csv").write_text("brand,miles\nPegasus,300\n")
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 0 and result["ignored"] == 1 and not result["errors"]


@pytest.mark.parametrize("text, seconds", [("1:02:03", 3723), ("45:10", 2710), ("3600", 3600),
                                           ("45 min", 2700), ("1h 5m", 3900), ("1.5 h", 5400)])
def test_durations(text, seconds):
    assert formats.parse_duration(text) == seconds


# ---------------------------------------------------------------- whole exports

STRAVA_CSV = (
    "Activity ID,Activity Date,Activity Name,Activity Type,Activity Description,Elapsed Time,Distance,"
    "Max Heart Rate,Filename,Elapsed Time,Moving Time,Distance,Elevation Gain,Average Heart Rate\n"
    '111,"Nov 2, 2026, 1:00:00 PM",Lunch shakeout,Run,Easy,1300,3.76,170,activities/111.gpx.gz,1300,1290,3760.5,9,150\n'
    '222,"Nov 3, 2026, 5:00:00 PM",Gym,Weight Training,,3600,0.00,,,3600,3500,0.0,0,\n'
)


def test_strava_archive_keeps_strava_ids(conn, tmp_path):
    archive = zip_bytes({"activities.csv": STRAVA_CSV.encode(),
                         "activities/111.gpx.gz": gzip.compress(gpx(line(1300), name="from file")),
                         "routes/1.gpx": b'<gpx><rte><rtept lat="1" lon="2"/></rte></gpx>',
                         "profile.csv": b"Athlete ID,Email\n1,x@example.com\n"})
    (tmp_path / "export_1234.zip").write_bytes(archive)
    result = importer.import_paths(conn, [tmp_path / "export_1234.zip"])
    assert result["imported"] == 2 and not result["errors"]
    run, gym = rows(conn)
    assert (run["source"], run["source_id"], run["name"], run["description"]) == ("strava", "111", "Lunch shakeout", "Easy")
    assert run["has_streams"] == 1
    assert (gym["source_id"], gym["sport"], gym["moving_s"], gym["has_streams"]) == ("222", "WeightTraining", 3500, 0)
    assert importer.import_paths(conn, [tmp_path / "export_1234.zip"])["already"] == 2


APPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
 <Record type="HKQuantityTypeIdentifierStepCount" value="10"/>
 <Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="21.65" durationUnit="min"
   sourceName="Watch" startDate="2026-11-02 08:00:00 -0500" endDate="2026-11-02 08:21:39 -0500">
  <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="2.34" unit="mi"/>
  <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="151" maximum="171" unit="count/min"/>
  <WorkoutRoute><FileReference path="/workout-routes/route_2026-11-02_8.00am.gpx"/></WorkoutRoute>
 </Workout>
 <Workout workoutActivityType="HKWorkoutActivityTypeTraditionalStrengthTraining" duration="50"
   durationUnit="min" sourceName="Watch" startDate="2026-11-04 12:00:00 -0500" endDate="2026-11-04 12:50:00 -0500"/>
</HealthData>"""


def test_apple_health_export(conn, tmp_path):
    (tmp_path / "export.zip").write_bytes(zip_bytes({
        "apple_health_export/export.xml": APPLE_XML.encode(),
        "apple_health_export/workout-routes/route_2026-11-02_8.00am.gpx": gpx(line(1300), name="", type_="", hr=False),
    }))
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 2 and not result["errors"]
    run, lift = rows(conn)
    assert (run["source"], run["sport"], run["start_local"], run["avg_hr"]) == ("apple", "Run", "2026-11-02T08:00:00", 151)
    assert run["has_streams"] == 1 and run["name"] == "Morning Run"
    assert (lift["sport"], lift["moving_s"], lift["start_local"]) == ("WeightTraining", 3000, "2026-11-04T12:00:00")


def test_nested_zips_like_a_garmin_export(conn, tmp_path):
    inner = zip_bytes({"UploadedFiles_0/a.fit": make_activity(START, line(300)),
                       "UploadedFiles_0/b.fit": make_activity(START + timedelta(days=1), line(300), sport="cycling")})
    (tmp_path / "garmin.zip").write_bytes(zip_bytes({"DI_CONNECT/DI-Connect-Uploaded-Files/part1.zip": inner,
                                                     "DI_CONNECT/DI-Connect-User/user.json": b"{}"}))
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 2
    assert [r["sport"] for r in rows(conn)] == ["Run", "Ride"]


def test_unknown_sport_is_judged_by_speed(conn, tmp_path):
    (tmp_path / "x.gpx").write_bytes(gpx(line(400, step=1e-5), type_="", name=""))  # ~1.1 m/s
    importer.import_paths(conn, [tmp_path])
    assert rows(conn)[0]["sport"] == "Walk"


# ---------------------------------------------------------------- place names

def test_regions_get_town_names(conn, tmp_path):
    (tmp_path / "a.gpx").write_bytes(gpx(line(100)))
    importer.import_paths(conn, [tmp_path])
    assert conn.execute("SELECT name FROM regions").fetchone()[0].endswith("°W")
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url.params)
        return httpx.Response(200, json={"address": {"city": "Portland", "state": "Oregon", "country": "United States"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert places.name_regions(conn, http, pause=0) == 1
    assert conn.execute("SELECT name FROM regions").fetchone()[0] == "Portland, Oregon"
    assert seen[0]["lat"] == "45.52"  # coarse: a town, not a doorstep


# ---------------------------------------------------------------- through the web app

def test_upload_and_import_through_the_api(tmp_path):
    settings = Settings(home=tmp_path / "home")
    nominatim = httpx.MockTransport(lambda r: httpx.Response(200, json={"address": {"town": "Testville"}}))
    client = TestClient(create_app(settings, http_factory=lambda: httpx.Client(transport=nominatim)))
    assert client.get("/api/status").json()["import"] == {"status": "idle"}
    assert client.put("/api/import/files", params={"batch": "abc123", "path": "../../etc/x.gpx"},
                      content=gpx(line(300))).json()["path"] == "etc/x.gpx"
    client.put("/api/import/files", params={"batch": "abc123", "path": "log.csv"},
               content=formats.CSV_TEMPLATE.encode())
    assert client.post("/api/import", params={"batch": "abc123"}).status_code == 202
    for _ in range(100):
        job = client.get("/api/status").json()["import"]
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done", job
    assert job["result"]["imported"] == 5 and job["message"].startswith("Imported 5 activities")
    assert not (settings.home / "inbox" / "abc123").exists()
    acts = client.get("/api/activities").json()
    gpx_act = next(a for a in acts if a["source"] == "file" and a["has_streams"])
    detail = client.get(f"/api/activities/{gpx_act['id']}").json()
    assert detail["origin"] == "etc/x.gpx" and "url" not in detail
    assert client.get("/api/regions").json()[0]["name"] == "Testville"
    assert client.post("/api/import", params={"batch": "../../x"}).status_code == 400
    assert "date,sport" in client.get("/api/import/template.csv").text


def test_units_can_be_chosen_without_strava(tmp_path):
    client = TestClient(create_app(Settings(home=tmp_path / "home")))
    assert client.get("/api/status").json()["units"] == "imperial"
    assert client.put("/api/settings/units", params={"value": "metric"}).status_code == 200
    assert client.get("/api/status").json()["units"] == "metric"
    assert client.put("/api/settings/units", params={"value": "furlongs"}).status_code == 400


def test_docs_template_matches_the_served_one():
    from pathlib import Path
    doc = Path(__file__).parents[1] / "docs" / "activities-template.csv"
    assert doc.read_text(encoding="utf-8") == formats.CSV_TEMPLATE


def test_broken_index_files_are_reported_not_fatal(conn, tmp_path):
    bad_strava = STRAVA_CSV.replace('"Nov 3, 2026, 5:00:00 PM"', "someday")
    (tmp_path / "export.zip").write_bytes(zip_bytes({
        "activities.csv": bad_strava.encode(),
        "activities/111.gpx.gz": gzip.compress(gpx(line(300))),
        "apple_health_export/export.xml": b"<HealthData><Workout startDate='nope'/></HealthData>",
    }))
    result = importer.import_paths(conn, [tmp_path])
    assert result["imported"] == 1 and len(result["errors"]) == 2
    assert any("row 3" in e for e in result["errors"])


def test_unknown_time_zones_fall_back_to_the_computers():
    assert importer.valid_zone("Europe/Berlin") == "Europe/Berlin"
    assert importer.valid_zone("Mars/Olympus_Mons") is None and importer.valid_zone("") is None


# ---------------------------------------------------------------- follow-ups: undo, indoor, Garmin, duplicates

def test_an_import_can_be_removed_again(conn, tmp_path):
    (tmp_path / "a.gpx").write_bytes(gpx(line(300)))
    (tmp_path / "log.csv").write_text("date,sport,duration\n2026-11-05 18:00,Yoga,1h\n")
    result = importer.import_paths(conn, [tmp_path], label="my files")
    (listed,) = importer.list_imports(conn)
    assert (listed["id"], listed["label"], listed["activities"], listed["files"]) == (result["import_id"], "my files", 2, 2)
    assert conn.execute("SELECT COUNT(*) FROM regions").fetchone()[0] == 1
    assert importer.remove_import(conn, result["import_id"]) == 2
    assert rows(conn) == [] and importer.list_imports(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM regions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM streams").fetchone()[0] == 0
    assert importer.remove_import(conn, result["import_id"]) is None
    assert importer.import_paths(conn, [tmp_path])["imported"] == 2  # and back again


def test_an_import_that_adds_nothing_leaves_no_record(conn, tmp_path):
    (tmp_path / "a.gpx").write_bytes(gpx(line(50)))
    importer.import_paths(conn, [tmp_path])
    again = importer.import_paths(conn, [tmp_path])
    assert again["import_id"] is None and len(importer.list_imports(conn)) == 1


def test_keep_duplicates(conn, tmp_path):
    (tmp_path / "a.gpx").write_bytes(gpx(line(200)))
    (tmp_path / "b.fit").write_bytes(make_activity(START + timedelta(seconds=60), line(200, lon=-122.7)))
    result = importer.import_paths(conn, [tmp_path], keep_duplicates=True)
    assert result["imported"] == 2


def test_indoor_recordings_keep_their_sensor_traces(conn, tmp_path):
    (tmp_path / "treadmill.fit").write_bytes(make_activity(START, line(600), gps=False, hr=155))
    importer.import_paths(conn, [tmp_path])
    r = rows(conn)[0]
    assert (r["sport"], r["has_streams"], r["region_id"], r["polyline"]) == ("Run", 1, None, None)
    assert r["distance_m"] == pytest.approx(1740, rel=0.02)  # the session's footpod distance
    s = db.get_streams(conn, r["id"])
    assert "latlng" not in s and {"time", "heartrate", "cadence", "distance", "velocity"} <= set(s)
    assert len(s["time"]) == 600 and float(s["heartrate"][0]) == 155
    assert conn.execute("SELECT COUNT(*) FROM best_efforts").fetchone()[0] == 0  # no records from a footpod


def garmin_summary(**over):
    a = {"activityId": 9001, "name": "Leg day", "activityType": {"typeKey": "strength_training"},
         "sportType": "TRAINING", "startTimeGmt": 1762354800000.0, "startTimeLocal": 1762336800000.0,
         "duration": 3_000_000.0, "elapsedDuration": 3_100_000.0, "movingDuration": 2_900_000.0,
         "distance": 0.0, "avgHr": 112.0, "maxHr": 141.0}
    return {**a, **over}


def test_garmin_export_summaries_add_and_name_activities(conn, tmp_path):
    run_start = START
    summaries = [garmin_summary(),
                 garmin_summary(activityId=9002, name="Bridge repeats", activityType="running", sportType="RUNNING",
                                startTimeGmt=run_start.timestamp() * 1000, startTimeLocal=(run_start.timestamp() - 5 * 3600) * 1000,
                                distance=174_000.0, elevationGain=1200.0)]
    (tmp_path / "garmin.zip").write_bytes(zip_bytes({
        "DI_CONNECT/DI-Connect-Fitness/someone_0_summarizedActivities.json":
            json.dumps([{"summarizedActivitiesExport": summaries}]).encode(),
        "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0.zip": zip_bytes({"a.fit": make_activity(run_start, line(600))}),
    }))
    result = importer.import_paths(conn, [tmp_path])
    assert (result["imported"], result["merged"], result["duplicates"]) == (2, 1, 0) and not result["errors"]
    lift, run = rows(conn)  # the gym session is a year older
    assert (run["source"], run["name"], run["has_streams"]) == ("file", "Bridge repeats", 1)  # FIT data, Garmin's name
    assert (lift["source"], lift["source_id"], lift["sport"], lift["name"]) == ("garmin", "9001", "WeightTraining", "Leg day")
    assert lift["moving_s"] == 2900 and lift["elapsed_s"] == 3100 and lift["avg_hr"] == 112
    assert lift["start_utc"] == "2025-11-05T15:00:00Z" and lift["start_local"] == "2025-11-05T10:00:00"


def test_garmin_lengths_in_metres_and_seconds_are_understood():
    data = json.dumps([{"summarizedActivitiesExport": [garmin_summary(
        activityType="cycling", duration=3600.0, elapsedDuration=3700.0, movingDuration=3600.0, distance=30000.0)]}])
    (p,), problems = formats.parse_garmin_summaries(data.encode())
    assert (p.sport, p.distance_m, p.moving_s, p.elapsed_s) == ("Ride", 30000.0, 3600.0, 3700.0) and not problems


def test_import_history_through_the_api(tmp_path):
    client = TestClient(create_app(Settings(home=tmp_path / "home"),
                                   http_factory=lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))))
    client.put("/api/import/files", params={"batch": "batch01", "path": "a.gpx"}, content=gpx(line(300)))
    client.post("/api/import", params={"batch": "batch01", "label": "a.gpx", "keep_duplicates": "true"})
    for _ in range(100):
        if client.get("/api/status").json()["import"]["status"] != "running":
            break
        time.sleep(0.05)
    (imp,) = client.get("/api/imports").json()
    assert (imp["label"], imp["activities"]) == ("a.gpx", 1)
    assert client.delete(f"/api/imports/{imp['id']}").json() == {"removed": 1}
    assert client.get("/api/activities").json() == [] and client.get("/api/imports").json() == []
    assert client.delete(f"/api/imports/{imp['id']}").status_code == 404
