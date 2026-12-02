"""A small Strava API v3 client that stays inside the rate limits.

Strava reports usage on every response as ``"<15-minute>,<daily>"`` headers. Read
endpoints have their own (lower) ``X-ReadRateLimit-*`` budget, which we prefer when present.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator

import httpx

API = "https://www.strava.com/api/v3"
WINDOW_S = 900
SAFETY = 6  # requests kept in reserve; a few may be in flight at once
STREAM_KEYS = "time,latlng,altitude,heartrate,cadence,velocity_smooth,grade_smooth,distance,moving,watts,temp"


class RateLimitExhausted(RuntimeError):
    """The daily request budget is spent; sync again tomorrow."""


class RateLimitWindow(RuntimeError):
    """The 15-minute budget is spent and this client was told not to wait (``wait=False``)."""


@dataclass
class RateLimits:
    short_used: int = 0
    short_limit: int = 100
    daily_used: int = 0
    daily_limit: int = 1000

    @classmethod
    def from_headers(cls, headers: httpx.Headers) -> "RateLimits | None":
        for prefix in ("X-ReadRateLimit", "X-RateLimit"):
            limit, usage = headers.get(f"{prefix}-Limit"), headers.get(f"{prefix}-Usage")
            if limit and usage:
                sl, dl = (int(v) for v in limit.split(",")[:2])
                su, du = (int(v) for v in usage.split(",")[:2])
                return cls(su, sl, du, dl)
        return None


class StravaClient:
    def __init__(self, http: httpx.Client, token: Callable[[], str], *,
                 sleeper: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time,
                 on_wait: Callable[[float], None] = lambda s: None):
        self.http = http
        self.token = token
        self.sleep = sleeper
        self.clock = clock
        self.on_wait = on_wait
        self.limits: RateLimits | None = None
        self.requests = 0
        self.wait = True  # False: raise RateLimitWindow instead of sleeping out the window
        self.lock = threading.Lock()  # safe to share between a few download threads

    # -- plumbing -------------------------------------------------------------------

    def _wait_for_window(self) -> None:
        now = self.clock()
        wait = WINDOW_S - (now % WINDOW_S) + 2
        self.on_wait(wait)
        self.sleep(wait)
        if self.limits:
            self.limits.short_used = 0

    def _before_request(self) -> None:
        lim = self.limits
        if not lim:
            return
        if lim.daily_used >= lim.daily_limit - SAFETY:
            raise RateLimitExhausted(
                f"Used {lim.daily_used}/{lim.daily_limit} Strava requests today. Sync resumes tomorrow.")
        if lim.short_used >= lim.short_limit - SAFETY:
            if not self.wait:
                raise RateLimitWindow("Strava's 15-minute request budget is used up.")
            self._wait_for_window()

    def get(self, path: str, params: dict | None = None, *, allow_404: bool = False):
        for attempt in range(2):
            with self.lock:  # one thread waits out the window; the others queue behind it
                self._before_request()
            resp = self.http.get(f"{API}{path}", params=params,
                                 headers={"Authorization": f"Bearer {self.token()}"}, timeout=60)
            with self.lock:
                self.requests += 1
                self.limits = RateLimits.from_headers(resp.headers) or self.limits
            if resp.status_code == 429 and attempt == 0:
                with self.lock:
                    if self.limits and self.limits.daily_used >= self.limits.daily_limit - SAFETY:
                        raise RateLimitExhausted("Strava daily request limit reached.")
                    if not self.wait:
                        raise RateLimitWindow("Strava's 15-minute request budget is used up.")
                    self._wait_for_window()
                continue
            if resp.status_code == 404 and allow_404:
                return None
            resp.raise_for_status()
            return resp.json()
        resp.raise_for_status()

    # -- endpoints ------------------------------------------------------------------

    def get_athlete(self) -> dict:
        return self.get("/athlete")

    def iter_activities(self, after: int | None = None, per_page: int = 200) -> Iterator[dict]:
        page = 1
        while True:
            params = {"page": page, "per_page": per_page}
            if after:
                params["after"] = int(after)
            batch = self.get("/athlete/activities", params)
            if not batch:
                return
            yield from batch
            page += 1

    def get_activity(self, activity_id) -> dict:
        return self.get(f"/activities/{activity_id}", {"include_all_efforts": "false"})

    def get_streams(self, activity_id) -> dict[str, list]:
        body = self.get(f"/activities/{activity_id}/streams",
                        {"keys": STREAM_KEYS, "key_by_type": "true"}, allow_404=True)
        if not body:
            return {}
        if isinstance(body, list):  # older shape: list of {"type", "data"}
            return {s["type"]: s["data"] for s in body}
        return {k: v["data"] for k, v in body.items() if isinstance(v, dict) and "data" in v}
