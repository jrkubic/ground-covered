# Ground Covered

Your activities, mapped in 3D and analysed on your own computer.

Ground Covered pulls your training history (runs, walks, rides, strength sessions, anything else)
into a local SQLite database, from Strava, from your watch's files, from Garmin, Apple Health or
Strava exports, or from a spreadsheet, then serves a dashboard on `localhost`:

- **Map.** Every route on a true-scale 3D model of where you went: USGS lidar terrain, OpenStreetMap
  roads, buildings at real or estimated heights, and named landmarks. Routes are coloured by activity
  type and glow hotter the more times you've covered a stretch. A replay draws each route in order,
  with a runner (or cyclist) marking the tip.
- **Activity.** One run or ride on the same world, coloured by pace or speed, grade, elevation or
  heart rate, with a linked profile. Hover the profile (or press play) and the marker moves along it.
- **Log.** Weekly training time or distance stacked by activity type, a calendar of active days,
  totals and streaks. Strength sessions count by time.
- **Trends.** Pace (runs, walks), speed (rides) or session length (strength) over time, distance and
  heart rate, with a rolling median.
- **Bests.** Fastest efforts computed from the GPS stream: 400 m to marathon for runs, 5K to 100K for
  rides, and how each record progressed.

Nothing leaves your machine except calls to Strava (if you connect it) and to public map,
elevation and place-name services.

![Map view](docs/screenshots/map.png)

*All screenshots use the built-in demo: a year of made-up training around Central Park.*

| Replay with the runner | Close up: buildings, roads, landmarks |
|---|---|
| ![Replay](docs/screenshots/map-replay.png) | ![Close-up](docs/screenshots/map-closeup.png) |

| A run, coloured by pace | A run, coloured by heart rate |
|---|---|
| ![Activity](docs/screenshots/activity.png) | ![Heart rate](docs/screenshots/activity-hr.png) |

| A ride, coloured by speed | Replay mid-ride |
|---|---|
| ![Ride](docs/screenshots/activity-ride.png) | ![Replay ride](docs/screenshots/map-replay-ride.png) |

| Log | Trends | Bests |
|---|---|---|
| ![Log](docs/screenshots/log.png) | ![Trends](docs/screenshots/trends.png) | ![Bests](docs/screenshots/bests.png) |

## Try it in two minutes

You need Python 3.11+.

```sh
git clone https://github.com/jrkubic/ground-covered
cd ground-covered
pip install -e .
groundcovered demo
```

`demo` makes a year of synthetic runs, walks, rides and lifting sessions along Central Park's real
paths, builds the 3D world around them (one-time download, a few minutes), and opens the dashboard.
It's kept in `~/.groundcovered-demo`, separate from your own data.

> On Windows, if `groundcovered` isn't found after `pip install`, your Python Scripts folder isn't on
> `PATH`; `python -m groundcovered …` always works.

## Bring your own data

Strava is optional. Drop files on the **Add data** page, or use the command line:

```sh
groundcovered import ~/Downloads/export_12345.zip      # a whole export, as downloaded
groundcovered import ~/Watch/activities/                 # a folder of files
groundcovered import morning.fit evening.gpx gym.csv --tz Europe/Berlin
```

| From | How to get it | What comes in |
|---|---|---|
| Garmin Connect | Account → Data Management → Export Your Data | every FIT activity (zips inside zips are fine), with Garmin's names, plus strength, pool and other sessions from its activity summaries |
| Strava archive | Settings → My Account → Download or Delete Your Account → Request Your Archive | routes, names, descriptions, gym sessions and manual entries; keeps Strava's ids, so connecting Strava later fills in rather than duplicates |
| Apple Health | Health app → your picture → Export All Health Data | every workout, with its route when there is one |
| Coros, Suunto, Wahoo, Polar, Zwift, Google Fit (Takeout)… | their GPX, TCX or FIT activity files | one activity per file |
| Anything else | a spreadsheet saved as CSV | one activity per row |

![Add data](docs/screenshots/import.png)

**Your own CSV.** One row per activity; only a date is required. Headers are matched loosely
(`Date`, `start_time`, `Activity Type`, `Distance (mi)`…) and units can go in the header or the
value. Columns it doesn't recognise are kept with the activity, so you can still query them.
[Download the template](docs/activities-template.csv) (also on the Add data page):

```csv
date,sport,name,duration,distance_km,elevation_gain_m,avg_hr,notes
2026-11-02 07:10,Run,Easy run,0:42:30,7.4,55,148,
2026-11-03 18:00,WeightTraining,Leg day,1:05:00,,,,Squats 5x5
2026-11-05,Swim,Pool laps,45 min,2.1,,,
```

| Column | Accepts |
|---|---|
| date | `2026-11-02 07:10`, `11/02/2026 7:10 PM`, `Nov 2, 2026`, ISO with a zone… (local time unless a zone is given) |
| sport | Strava names (`Run`, `Ride`, `WeightTraining`…) or plain words (`running`, `cycling`, `strength training`, `yoga`) |
| duration | `0:42:30`, `42:30`, `45 min`, `1h 5m`, or seconds; `duration_min` for minutes |
| distance | `distance_km`, `distance_mi`, `distance_m`, or a unit in the value (`5.2 km`, `3.1 mi`); plain numbers are km |
| elevation, avg_hr, max_hr, name, notes | as you'd expect; `elevation_gain_ft` for feet |

**Duplicates.** Each activity is kept once. Importing the same file again does nothing, and an
activity starting within two minutes of one already stored (same kind) is treated as the same one,
whichever source brought it first: your watch's FIT file and Strava's copy of the same run don't
double up, and neither do a Garmin export and a Strava sync. A copy that's skipped can still name
an activity that only had an automatic one ("Morning Run"). Two genuinely separate sessions that
start that close together? Tick "keep activities…" on the page, or `--keep-duplicates`.

**Undo.** Every import is listed under **Past imports** on the Add data page, with a Remove
button that takes out exactly what it added. From the command line: `groundcovered imports` lists
them and `groundcovered imports --remove ID` removes one. Your files are never touched.

**Indoors.** Treadmill runs, trainer rides and gym sessions with a heart-rate strap keep their
heart rate, cadence, power and pace traces; the Activity view charts them over time instead of on
the map. Best efforts only come from GPS, so a footpod's guess never becomes a record.

| Undo an import | A treadmill run, charted |
|---|---|
| ![Past imports](docs/screenshots/import-history.png) | ![Indoor activity](docs/screenshots/activity-indoor.png) |

**Times.** FIT files and Apple Health record the local time; GPX and TCX only record UTC, so they're
shown in your computer's time zone (or `--tz`). **Places.** Imported files don't name their town, so
each new region's name is looked up once on OpenStreetMap's Nominatim, sending its centre rounded to
about 1 km (`--no-place-names` to skip). **Units.** Without Strava, pick miles or kilometres on the
Add data page.

## Or sync from Strava

```sh
groundcovered setup        # once
groundcovered serve        # http://localhost:8000
```

`setup` walks you through creating **your own Strava API app** (free, about two minutes):

1. Open <https://www.strava.com/settings/api> and create an app. Any name and website work.
   Set **Authorization Callback Domain** to `localhost`.
2. Paste the **Client ID** and **Client Secret** when asked. They're saved to `~/.groundcovered/.env`.
3. Your browser opens Strava's consent page. Approve it and the first sync starts.

Why your own app? Strava limits a new API app to the athlete who created it, and you keep full
control of your data: no shared server, no third party holding your tokens.

Other commands:

```sh
groundcovered sync         # pull new activities (the Sync button does the same)
groundcovered status       # what's stored locally
groundcovered world 1      # (re)build the 3D world for region 1
```

### How sync works

Strava allows about 100 read requests per 15 minutes and 1,000 per day, so the first sync is
designed around that budget:

1. **List** everything: one request per 200 activities. Summaries alone fill the map, log and
   trends, so the dashboard is usable within seconds.
2. **Download routes**, newest first, four at a time: one request per outdoor activity. Indoor
   activities need none. If the 15-minute budget runs out, sync pauses and says when it resumes
   ("Paused for Strava's rate limit until 3:45 PM"); a **Show N new** button lets you look at what
   has arrived so far.
3. **Fetch descriptions** with whatever budget is left, never waiting for it. Anything missed
   comes on a later sync, or immediately when you open that activity.

A few hundred activities takes about half an hour the first time. After that, syncs only fetch
what's new, plus a 14-day re-check for edits. `groundcovered sync --full` also removes activities
you've deleted on Strava.

## Activity types

Every activity lands in one category, defined in one place:
[`groundcovered/sports.py`](groundcovered/sports.py).

| Category | Strava sports | Measured by | Best efforts |
|---|---|---|---|
| Runs | Run, TrailRun, VirtualRun, Wheelchair | pace | 400 m … marathon |
| Walks | Walk, Hike, Snowshoe | pace | 400 m … marathon |
| Rides | Ride, MountainBikeRide, GravelRide, EBikeRide, VirtualRide… | speed | 5K … 100K |
| Strength | WeightTraining, Workout, Crossfit, HIIT, Yoga, Pilates… | time | — |
| Other | anything else (swims, rows, skis…) | time | — |

Each entry also carries its colours, its marker icon, a GPS speed cap (movement faster than the
activity can go is a glitch) and a "can't be real" average speed (a car trip recorded as a run).
Adding a sport means adding it to a list. Giving swims their own category means adding one entry.

## The 3D world

Built per region (an area your activities cluster in) the first time you open it, then cached in
`~/.groundcovered/world/`. It's rebuilt automatically when new activities reach past its edges.

| Layer | Source | Notes |
|---|---|---|
| Terrain | [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) bare-earth elevation | 1 m lidar where available, sampled at ~3 m; global [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) outside the US |
| Roads, paths, water, parks, landmarks | [OpenStreetMap](https://www.openstreetmap.org/copyright) via Overpass | road width from `width` / `lanes` / class |
| Building heights | OSM `height` → `building:levels` × 3.2 m → [Microsoft Global ML Building Footprints](https://github.com/microsoft/GlobalMLBuildingFootprints) → a default by building type | the Map shows how many heights were measured vs estimated |

Everything is at true scale (1 unit = 1 metre, vertical 1×); the vertical slider exaggerates relief
for flat places. Routes are placed with a WGS84 local projection and line up with the OSM streets.

## Your data, your queries

Everything lives in one SQLite file, `~/.groundcovered/groundcovered.db`, in SI units:

| Table | What's in it |
|---|---|
| `activities` | one row per activity: source, name, sport, category, start (UTC and local), distance, times, elevation, speeds, HR, region, and `raw_json` (Strava's JSON, or the imported file's name and any extra CSV columns) |
| `streams` | per-second time, GPS, altitude, heart rate, cadence, speed, grade, distance (zlib-compressed numpy arrays) |
| `best_efforts` | fastest standard distances inside each run, walk or ride, with stream indices |
| `regions` | the areas your activities cluster into |

Where the time went, by activity type (demo data shown):

```sql
SELECT category, COUNT(*) AS sessions, ROUND(SUM(moving_s) / 3600.0, 1) AS hours,
       ROUND(SUM(distance_m) / 1609.344, 1) AS miles
FROM activities WHERE suspect = 0
GROUP BY category ORDER BY hours DESC;
```

```
category  sessions  hours  miles
run            168  129.6  858.4
strength        77   73.5    0.0
walk            72   48.9  157.0
ride            18   15.3  242.6
```

Monthly running volume and pace:

```sql
SELECT strftime('%Y-%m', start_local) AS month, COUNT(*) AS runs,
       ROUND(SUM(distance_m) / 1609.344, 1) AS miles,
       ROUND(SUM(moving_s) / 60.0 / (SUM(distance_m) / 1609.344), 2) AS min_per_mile
FROM activities WHERE category = 'run' AND suspect = 0
GROUP BY month ORDER BY month DESC LIMIT 4;
```

```
month    runs  miles  min_per_mile
2026-11    14   75.3          8.57
2026-10    16   74.9          8.48
2026-09    13   65.5          8.84
2026-08    15   79.7          8.74
```

Extra columns from your own CSV, e.g. which shoes you wore:

```sql
SELECT json_extract(raw_json, '$.extra.Shoes') AS shoes, ROUND(SUM(distance_m) / 1609.344) AS miles
FROM activities WHERE category = 'run' GROUP BY shoes;
```

Streams in Python:

```python
from pathlib import Path
from groundcovered import db

conn = db.open_db(Path.home() / ".groundcovered" / "groundcovered.db")
s = db.get_streams(conn, 1)   # {"time": array, "latlng": (n, 2) array, "altitude": array, ...}
```

The same data is available as JSON while `serve` is running. Interactive docs are at
<http://localhost:8000/api/docs>.

```sh
curl "localhost:8000/api/activities?category=run&limit=1"
curl "localhost:8000/api/activities/1/streams"        # downsampled to <= 4000 points, with local x/y metres
curl "localhost:8000/api/stats/weekly?category=run"
curl "localhost:8000/api/categories"                  # activity types, how each is measured, your counts
curl "localhost:8000/api/bests?category=ride"
```

## How it fits together

```
groundcovered/
  cli.py        setup | sync | import | serve | world | status | demo
  auth.py       Strava OAuth (authorize URL, code exchange, refresh)
  strava.py     API v3 client that tracks the rate-limit headers; safe across threads
  sync.py       incremental sync into the provider-neutral schema
  formats.py    GPX, TCX, FIT, CSV, Strava-archive and Apple Health readers
  importer.py   files, folders and (nested) zips -> the same schema; duplicates kept once
  places.py     town names for regions (OpenStreetMap Nominatim)
  sports.py     activity categories: how each is measured, best-effort distances, colours
  db.py         SQLite schema, migrations and access
  analysis.py   best efforts, suspect-activity flag, regions, weekly volume, streaks
  geo.py        polyline codec, WGS84 local frame, simplification
  world/        terrain, OSM, building heights -> cached world bundle
  demo.py       synthetic year of training on real Central Park paths
  api.py        FastAPI JSON API + the static web app
  web/          plain JS modules + three.js (vendored, MIT)
```

Only `auth.py`, `strava.py` and `sync.py` know about Strava's API, and only `formats.py` knows file
formats. Everything downstream reads neutral tables, so a new source is a new reader, not a rewrite.

Design notes: [`docs/plans/`](docs/plans/).

## Development

```sh
pip install -e ".[dev]"
python -m pytest -q            # no network: Strava and the map services are mocked
groundcovered demo --port 8765 --no-browser
python scripts/screenshots.py --base http://localhost:8765   # needs Edge or Chrome installed
```

Contributions are welcome. Please open an issue first for anything large.

## Credits and licence

MIT licensed (see [LICENSE](LICENSE)). Elevation: USGS 3D Elevation Program; Terrain Tiles on AWS
Open Data. Map data © OpenStreetMap contributors (ODbL). Building heights: Microsoft Global ML
Building Footprints (ODbL). Rendering: three.js (MIT). Activity data: Strava. Not affiliated with
or endorsed by Strava.
