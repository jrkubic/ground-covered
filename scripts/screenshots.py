"""Capture screenshots of every view from a running Ground Covered server.

    pip install playwright        # uses an installed Edge or Chrome; no browser download needed
    groundcovered demo --port 8765 --no-browser      # or: groundcovered serve, for your own data
    python scripts/screenshots.py --base http://localhost:8765 --out docs/screenshots

WebGL needs a GPU-backed browser; on Windows the defaults use Edge with Direct3D.
"""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

GPU_ARGS = ["--use-angle=d3d11", "--enable-gpu", "--ignore-gpu-blocklist"]
DEMO_TZ = "America/New_York"  # the demo's own zone, so shots never show the machine's

# Camera moves run inside the page through the window.gc debug handle.
CLOSE_UP = """(() => { const s = gc.getStage(), V = s.controls.target.constructor;
  s.flyTo(new V(-150, 20, -250), new V(250, 260, 250), 0); })()"""
# Scrub the replay part-way into a route, then centre the camera on the visible marker (runner or bike).
REPLAY = """(() => { const s = gc.getStage();
  document.querySelector('[data-speed="0"]').click();
  const cut = document.querySelector('#cut'); cut.value = %d; cut.dispatchEvent(new Event('input'));
  setTimeout(() => { let m = null; s.content.traverse((o) => { if (o.isSprite && o.visible) m = o; });
    if (m) { const t = m.position.clone(); s.flyTo(t, t.clone().add(new t.constructor(350, 1100, 1100)), 0); } }, 100); })()"""
HOVER_PROFILE = """(() => { const r = document.querySelector('#profile svg rect[style*="crosshair"]').getBoundingClientRect();
  const e = new PointerEvent('pointermove', { clientX: r.left + r.width * 0.62, clientY: r.top + r.height * 0.3, bubbles: true });
  document.querySelector('#profile svg rect[style*="crosshair"]').dispatchEvent(e); })()"""


def get_json(base: str, path: str):
    with urllib.request.urlopen(f"{base}{path}") as r:
        return json.load(r)


def replay_position(base: str, category: str, frac: float = 0.6) -> int:
    """Slider value (0-1000) that puts the replay part-way through the latest shown route of a category."""
    region = get_json(base, "/api/regions")[0]["id"]
    routes = sorted(get_json(base, f"/api/regions/{region}/routes")["routes"], key=lambda r: r["start_local"])
    ks = [k for k, r in enumerate(routes) if r.get("category") == category]
    if not ks:
        return 640
    return round((ks[-1] + frac) / len(routes) * 1000)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://localhost:8765")
    p.add_argument("--connect-base", help="a second server with an empty data folder, for the first-run screen")
    p.add_argument("--import-files", nargs="*", default=[],
                   help="files to import through the page on --connect-base (after the first-run shot)")
    p.add_argument("--out", default="docs/screenshots")
    p.add_argument("--channel", default="msedge", help="installed browser to drive: msedge or chrome")
    a = p.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=a.channel, headless=True, args=GPU_ARGS)

        def shot(view: str, name: str, *, wait: int = 4000, js: str | None = None, after: int = 2500,
                 size=(1600, 960), click: str | None = None, base: str | None = None) -> None:
            page = browser.new_page(viewport={"width": size[0], "height": size[1]}, timezone_id=DEMO_TZ)
            page.set_default_timeout(120_000)
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base or a.base}/#/{view}")
            page.wait_for_timeout(wait)
            if click:
                page.click(click)
                page.wait_for_timeout(1200)
            if js:
                page.evaluate(js)
                page.wait_for_timeout(after)
            page.screenshot(path=str(out / name))
            page.close()
            print(f"{name}{'  ERRORS: ' + '; '.join(errors) if errors else ''}")

        shot("map", "map.png", wait=12000)
        shot("map", "map-closeup.png", wait=9000, js=CLOSE_UP)
        shot("map", "map-replay.png", wait=9000, js=REPLAY % replay_position(a.base, "run"), after=1500)
        shot("map", "map-replay-ride.png", wait=9000, js=REPLAY % replay_position(a.base, "ride"), after=1500)
        shot("activity", "activity.png", wait=9000, js=HOVER_PROFILE, after=800)
        rides = [r for r in get_json(a.base, "/api/activities?category=ride") if r["has_streams"] and r["region_id"]]
        if rides:
            ride = max(rides, key=lambda r: (r["region_id"] == 1, r["distance_m"]))
            shot(f"activity/{ride['id']}", "activity-ride.png", wait=9000, js=HOVER_PROFILE, after=800)
        shot("activity", "activity-grade.png", wait=9000, click='[data-mode="grade"]')
        shot("activity", "activity-hr.png", wait=9000, click='[data-mode="heartrate"]', js=HOVER_PROFILE, after=800)
        shot("log", "log.png", size=(1440, 1000))
        shot("log", "log-distance.png", size=(1440, 1000), click='[data-measure="distance"]')
        shot("trends", "trends.png", size=(1440, 1100))
        shot("trends", "trends-rides.png", size=(1440, 1100), click='[data-sport="ride"]')
        shot("bests", "bests.png", size=(1440, 1000))
        shot("bests", "bests-rides.png", size=(1440, 1000), click='[data-cat="ride"]')
        shot("map", "map-phone.png", wait=12000, size=(390, 844))
        if a.connect_base:
            shot("import", "add-data.png", size=(1440, 1000), base=a.connect_base)
        if a.connect_base and a.import_files:
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, timezone_id=DEMO_TZ)
            page.goto(f"{a.connect_base}/#/import")
            page.wait_for_timeout(1500)
            page.set_input_files("#pickFiles", a.import_files)
            page.wait_for_selector("#result .result, #result .warn", timeout=600_000)
            page.wait_for_timeout(500)
            page.screenshot(path=str(out / "import.png"))
            print("import.png:", page.inner_text("#result .result b, #result .warn"))
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
