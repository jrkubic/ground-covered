# Ground Covered

Your activities, mapped in 3D and analysed on your own computer.

Ground Covered syncs your Strava history (runs, walks, rides, strength sessions, anything else)
into a local SQLite database over OAuth, then serves a dashboard on `localhost`:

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

Nothing leaves your machine except calls to Strava (for your data) and to public map and elevation
services.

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

## Use it with your own Strava data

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
| `activities` | one row per activity: name, sport, category, start (UTC and local), distance, times, elevation, speeds, HR, region, the raw Strava JSON |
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
  cli.py        setup | sync | serve | world | status | demo
  auth.py       Strava OAuth (authorize URL, code exchange, refresh)
  strava.py     API v3 client that tracks the rate-limit headers; safe across threads
  sync.py       incremental sync into the provider-neutral schema
  sports.py     activity categories: how each is measured, best-effort distances, colours
  db.py         SQLite schema, migrations and access
  analysis.py   best efforts, suspect-activity flag, regions, weekly volume, streaks
  geo.py        polyline codec, WGS84 local frame, simplification
  world/        terrain, OSM, building heights -> cached world bundle
  demo.py       synthetic year of training on real Central Park paths
  api.py        FastAPI JSON API + the static web app
  web/          plain JS modules + three.js (vendored, MIT)
```

Only `auth.py`, `strava.py` and `sync.py` know about Strava. Everything downstream reads neutral
tables, so another provider (Garmin, a file import) is a new sync module, not a rewrite.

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
