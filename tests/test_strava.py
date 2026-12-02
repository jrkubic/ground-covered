import httpx
import pytest

from groundcovered.strava import RateLimitExhausted, RateLimits, StravaClient


class FakeClock:
    def __init__(self, t=1_700_000_100.0):
        self.t = t
        self.slept = []

    def time(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def client_for(handler, clock=None):
    clock = clock or FakeClock()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return StravaClient(http, lambda: "tok", sleeper=clock.sleep, clock=clock.time), clock


def limited(json, usage="10,100", limit="100,1000", status=200):
    return httpx.Response(status, json=json, headers={
        "X-RateLimit-Limit": "200,2000", "X-RateLimit-Usage": "1,1",
        "X-ReadRateLimit-Limit": limit, "X-ReadRateLimit-Usage": usage})


def test_parse_rate_limit_headers_prefers_read_limits():
    r = limited({}, usage="42,512", limit="100,1000")
    rl = RateLimits.from_headers(r.headers)
    assert (rl.short_used, rl.short_limit, rl.daily_used, rl.daily_limit) == (42, 100, 512, 1000)


def test_list_activities_paginates_and_sends_bearer():
    pages = {"1": [{"id": 1}, {"id": 2}], "2": [{"id": 3}], "3": []}
    seen = []

    def handler(request):
        seen.append(request)
        assert request.headers["Authorization"] == "Bearer tok"
        return limited(pages[request.url.params["page"]])

    c, _ = client_for(handler)
    got = list(c.iter_activities(after=1000, per_page=2))
    assert [a["id"] for a in got] == [1, 2, 3]
    assert seen[0].url.params["after"] == "1000"
    assert seen[0].url.path == "/api/v3/athlete/activities"


def test_streams_keyed_by_type_and_404_is_empty():
    def handler(request):
        if request.url.path.endswith("/9/streams"):
            return limited({}, status=404)
        assert request.url.params["key_by_type"] == "true"
        return limited({"time": {"data": [0, 1]}, "latlng": {"data": [[1, 2], [1, 3]]}})

    c, _ = client_for(handler)
    assert c.get_streams(5) == {"time": [0, 1], "latlng": [[1, 2], [1, 3]]}
    assert c.get_streams(9) == {}


def test_sleeps_to_next_window_when_short_limit_nearly_used():
    calls = []

    def handler(request):
        calls.append(request)
        return limited({"id": 1}, usage="99,100" if len(calls) == 1 else "1,101")

    c, clock = client_for(handler, FakeClock(t=900 * 1000 + 300))  # 300 s into a window
    c.get_activity(1)
    c.get_activity(2)
    assert clock.slept and 590 <= clock.slept[0] <= 610


def test_daily_limit_raises():
    c, _ = client_for(lambda r: limited({"id": 1}, usage="5,999", limit="100,1000"))
    c.get_activity(1)
    with pytest.raises(RateLimitExhausted):
        c.get_activity(2)


def test_429_waits_then_retries_once():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return limited({"message": "Rate Limit Exceeded"}, usage="100,200", status=429)
        return limited({"id": 7})

    c, clock = client_for(handler)
    assert c.get_activity(7) == {"id": 7}
    assert len(calls) == 2 and clock.slept


def test_http_error_surfaces():
    c, _ = client_for(lambda r: limited({"message": "nope"}, status=500))
    with pytest.raises(httpx.HTTPStatusError):
        c.get_activity(1)
