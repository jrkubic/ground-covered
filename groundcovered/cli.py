"""Command line: ``groundcovered setup | sync | import | imports | serve | world | demo | status``."""
from __future__ import annotations

import argparse
import getpass
from datetime import datetime
import sys
import threading
import time
import webbrowser

import httpx

from pathlib import Path

from . import __version__, auth, db, sync
from .config import Settings, load_settings, save_env
from .strava import StravaClient

SETUP_HELP = """\
Ground Covered talks to Strava through your own (free) Strava API app.

  1. Open https://www.strava.com/settings/api
  2. Create an app. Any name and website work; set
       Authorization Callback Domain:  localhost
  3. Copy the Client ID and Client Secret below.

They are saved to {env} and never leave this computer.
"""


def _print_progress(msg: str, frac: float | None = None) -> None:
    pct = f" {frac * 100:3.0f}%" if frac is not None else ""
    sys.stdout.write(f"\r\033[K{msg}{pct}")
    sys.stdout.flush()


def cmd_setup(settings: Settings, args) -> int:
    print(SETUP_HELP.format(env=settings.home / ".env"))
    client_id = args.client_id or input("Client ID: ").strip()
    client_secret = args.client_secret or getpass.getpass("Client Secret (hidden): ").strip()
    if not client_id or not client_secret:
        print("Both the Client ID and Client Secret are needed.")
        return 1
    save_env(settings.home, client_id=client_id, client_secret=client_secret)
    settings = load_settings(settings.home)
    print(f"Saved to {settings.home / '.env'}.")
    if args.no_browser:
        print(f"Next: run `groundcovered serve` and open http://localhost:{settings.port}/auth/login")
        return 0
    print("Opening Strava so you can authorise access. Your activities start syncing once you approve.")
    return cmd_serve(settings, argparse.Namespace(port=settings.port, open="/auth/login"))


def cmd_serve(settings: Settings, args) -> int:
    import uvicorn

    from .api import create_app

    port = args.port or settings.port
    if port != settings.port:
        settings.port = port
    url = f"http://localhost:{port}{getattr(args, 'open', None) or '/'}"
    if getattr(args, "open", None) is not None or not getattr(args, "no_browser", True):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"Ground Covered {__version__} on http://localhost:{port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    return 0


def cmd_sync(settings: Settings, args) -> int:
    conn = db.open_db(settings.db_path)
    if not db.load_credentials(conn):
        print("Not connected to Strava yet. Run `groundcovered setup` first.")
        return 1
    with httpx.Client() as http:
        client = StravaClient(http, auth.TokenProvider(conn, http, settings),
                              on_wait=lambda s: _print_progress(sync.resume_message(s) + "…"))
        result = sync.run_sync(conn, client, full=args.full, progress=_print_progress)
    print()
    print(f"Listed {result['listed']} activities, removed {result['deleted']}.")
    print(sync.summary_message(result))
    return 0


def cmd_import(settings: Settings, args) -> int:
    from . import importer, places

    missing = [p for p in args.paths if not Path(p).exists()]
    if missing:
        print(f"Not found: {', '.join(missing)}")
        return 1
    if args.tz and not importer.valid_zone(args.tz):
        print(f"Unknown time zone {args.tz!r}; use a name like America/Denver or Europe/Berlin.")
        return 1
    conn = db.open_db(settings.db_path)
    result = importer.import_paths(conn, args.paths, tz=args.tz, progress=_print_progress,
                                   keep_duplicates=args.keep_duplicates)
    print()
    if result["imported"] and not args.no_place_names:
        _print_progress("Naming places…")
        with httpx.Client() as http:
            places.name_regions(conn, http)
        print()
    print(importer.summary_message(result))
    for err in result["errors"][:20]:
        print(f"  couldn't read {err}")
    if len(result["errors"]) > 20:
        print(f"  …and {len(result['errors']) - 20} more")
    if result["imported"]:
        print(f"Run `groundcovered serve` to see them. To take this import back out: "
              f"groundcovered imports --remove {result['import_id']}")
    return 0


def cmd_imports(settings: Settings, args) -> int:
    from . import importer

    conn = db.open_db(settings.db_path)
    if args.remove:
        n = importer.remove_import(conn, args.remove)
        if n is None:
            print(f"No import {args.remove}. Run `groundcovered imports` to list them.")
            return 1
        print(f"Removed {n} activit{'y' if n == 1 else 'ies'}.")
        return 0
    rows = importer.list_imports(conn)
    if not rows:
        print("No imports yet. Add files with `groundcovered import PATH`.")
    for r in rows:
        when = datetime.fromisoformat(r["created_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
        print(f"{r['id']}  {when}  {r['activities']:>5} activities  {r['label']}")
    return 0


def cmd_world(settings: Settings, args) -> int:
    from .world import build_region_world

    conn = db.open_db(settings.db_path)
    r = conn.execute("SELECT * FROM regions WHERE id = ?", (args.region,)).fetchone()
    if not r:
        print(f"No region {args.region}. Run `groundcovered status` to list regions.")
        return 1
    region = {"id": r["id"], "name": r["name"], "bbox": [r["south"], r["west"], r["north"], r["east"]]}
    start = time.time()
    with httpx.Client(timeout=180, follow_redirects=True) as http:
        world = build_region_world(region, settings.world_dir / str(r["id"]), http=http, progress=_print_progress)
    print()
    st = world.get("stats", {})
    print(f"Built {r['name']} in {time.time() - start:.0f} s: {st.get('buildings', 0)} buildings "
          f"({st.get('measured', 0)} measured heights), terrain from {st.get('terrain_source', '?')}.")
    for w in st.get("warnings", []):
        print(f"  note: {w}")
    return 0


def cmd_demo(settings: Settings, args) -> int:
    """Generate (once) and serve a year of made-up activities around Central Park."""
    from . import demo
    from .world import build_region_world, load_cached_world
    from .world.osm import fetch_overpass

    home = Path(args.home) if args.home else Path.home() / ".groundcovered-demo"
    s = Settings(home=home, port=args.port or 8000)
    if args.rebuild and s.db_path.exists():
        s.db_path.unlink()
    conn = db.open_db(s.db_path)
    if not demo.is_demo(conn):
        print(f"Making demo data in {home} (one time; needs the internet for map data)")
        world_dir = s.world_dir / "1"
        region = {"id": 1, "name": "Central Park, New York", "bbox": list(demo.BBOX)}
        with httpx.Client(timeout=240, follow_redirects=True) as http:
            if not load_cached_world(world_dir):
                build_region_world(region, world_dir, http=http, progress=_print_progress)
                print()
            _print_progress("Downloading Central Park's paths from OpenStreetMap…")
            osm = fetch_overpass(demo.overpass_query(), http)
        foot, bike = demo.Graph(osm, demo.FOOT_WAYS), demo.Graph(osm, demo.BIKE_WAYS)
        n = demo.generate(conn, foot, bike, elev=demo.world_elevation(world_dir), progress=_print_progress)
        print(); print(f"Made {n} demo activities.")
    conn.close()
    if args.no_serve:
        print(f"Serve it with: GROUNDCOVERED_HOME={home} groundcovered serve")
        return 0
    return cmd_serve(s, argparse.Namespace(port=s.port, open=None if args.no_browser else "/"))


def cmd_status(settings: Settings, args) -> int:
    conn = db.open_db(settings.db_path)
    creds = db.load_credentials(conn)
    print(f"Data folder:  {settings.home}")
    print(f"Strava app:   {'configured' if settings.has_strava_app else 'not set up (run `groundcovered setup`)'}")
    print(f"Connected as: {creds['athlete_name'] or creds['athlete_id'] if creds else 'not connected'}")
    n, gps = conn.execute("SELECT COUNT(*), COALESCE(SUM(has_streams),0) FROM activities").fetchone()
    print(f"Activities:   {n} ({gps} with GPS streams)")
    print(f"Last sync:    {db.get_state(conn, 'last_sync') or 'never'}")
    regions = conn.execute("SELECT id, name, activity_count FROM regions ORDER BY activity_count DESC").fetchall()
    if regions:
        print("Regions:")
        for r in regions:
            print(f"  {r['id']:>3}  {r['name']}  ({r['activity_count']})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="groundcovered", description="Your activities, mapped in 3D.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("setup", help="connect your Strava API app")
    s.add_argument("--client-id")
    s.add_argument("--client-secret")
    s.add_argument("--no-browser", action="store_true", help="save credentials only")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("sync", help="download new activities from Strava")
    s.add_argument("--full", action="store_true", help="re-list everything and drop deleted activities")
    s.set_defaults(fn=cmd_sync)

    s = sub.add_parser("import", help="add activities from files: GPX, TCX, FIT, CSV, or a whole export (zip or folder)")
    s.add_argument("paths", nargs="+", help="files, folders or zips (Garmin, Strava, Apple Health exports…)")
    s.add_argument("--tz", help="time zone for files that don't record one, e.g. America/Denver "
                                "(default: this computer's)")
    s.add_argument("--no-place-names", action="store_true",
                   help="don't look up town names for new regions on OpenStreetMap")
    s.add_argument("--keep-duplicates", action="store_true",
                   help="keep activities even if one of the same kind starts within 2 minutes of them")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("imports", help="list past imports, or remove one")
    s.add_argument("--remove", metavar="ID", help="delete the activities that import added")
    s.set_defaults(fn=cmd_imports)

    s = sub.add_parser("serve", help="run the dashboard on localhost")
    s.add_argument("--port", type=int)
    s.add_argument("--no-browser", action="store_true", default=True, help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("world", help="build (or rebuild) the 3D world for a region")
    s.add_argument("region", type=int)
    s.set_defaults(fn=cmd_world)

    s = sub.add_parser("demo", help="try it with a year of made-up activities in Central Park")
    s.add_argument("--port", type=int)
    s.add_argument("--home", help="where to keep demo data (default ~/.groundcovered-demo)")
    s.add_argument("--rebuild", action="store_true", help="make the demo activities again")
    s.add_argument("--no-serve", action="store_true", help="only generate the data")
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("status", help="show what's stored locally")
    s.set_defaults(fn=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to a legacy code page; never crash on an arrow or ellipsis.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.fn(load_settings(), args) or 0


if __name__ == "__main__":
    sys.exit(main())
