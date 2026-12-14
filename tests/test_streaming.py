"""Pieces of the live stream that can be checked without ffmpeg: the Relay (on 127.0.0.1), segment
launching and its fallbacks, and the stuck-ffmpeg watchdog."""
import http.client
import io
import queue
import types
import urllib.error

import pytest

from conftest import FROZEN_MS


# -- Relay ---------------------------------------------------------------------------------

class Upstream:
    """Stands in for urllib's urlopen inside the relay."""

    def __init__(self, status=200, body=b"", headers=None, error=None):
        self.status, self.body, self.error = status, io.BytesIO(body), error
        self.headers = headers or {}
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if self.error:
            raise self.error
        return self

    def read(self, n=-1):
        return self.body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def relay(app):
    r = app.Relay()
    yield r
    r.close()


def request(relay, path, method="GET", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
    c.request(method, path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict(r.getheaders()), body


def test_relay_rejects_wrong_key_and_bad_urls(app, relay):
    assert request(relay, "/wrongkey/ping")[0] == 404
    assert request(relay, "/%s/ftp%%3A%%2F%%2Fexample.com" % relay.key)[0] == 400
    status, _, body = request(relay, "/%s/ping" % relay.key)
    assert status == 200 and body == bytes(4000)


def test_relay_passes_requests_through(app, relay, monkeypatch):
    up = Upstream(206, b"partial", {"Content-Type": "video/mp4", "Content-Range": "bytes 0-6/100",
                                    "Set-Cookie": "dropped"})
    monkeypatch.setattr(app.urllib.request, "urlopen", up)
    url = "https://archive.org/download/x/a b.mp4"
    status, headers, body = request(relay, relay.wrap(url)[len("http://127.0.0.1:%d" % relay.port):],
                                    headers={"Range": "bytes=0-6", "User-Agent": "ffmpeg", "Icy-MetaData": "1"})
    assert (status, body) == (206, b"partial")
    assert headers["Content-Range"] == "bytes 0-6/100" and "Set-Cookie" not in headers
    sent = up.requests[0]
    assert sent.full_url == url
    assert sent.get_header("Range") == "bytes=0-6" and sent.get_header("Icy-metadata") is None


def test_relay_passes_refusals_on_and_reports_failures(app, relay, monkeypatch):
    refused = urllib.error.HTTPError("https://x", 403, "Forbidden", {}, io.BytesIO(b""))
    monkeypatch.setattr(app.urllib.request, "urlopen", Upstream(error=refused))
    assert request(relay, "/%s/https%%3A%%2F%%2Fx" % relay.key)[0] == 403
    monkeypatch.setattr(app.urllib.request, "urlopen", Upstream(error=OSError("no route")))
    assert request(relay, "/%s/https%%3A%%2F%%2Fx" % relay.key)[0] == 502


def test_ffmpeg_resolves_names(app, monkeypatch):
    relay = types.SimpleNamespace(port=1234, key="k")
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return types.SimpleNamespace(returncode=-11)
    monkeypatch.setattr(app.subprocess, "run", run)
    assert app.ffmpeg_resolves_names("ffmpeg", relay) is False
    assert seen[0][seen[0].index("-i") + 1] == "http://localhost:1234/k/ping"


# -- launching segments ------------------------------------------------------------------------

class Catalog:
    def __init__(self, entries):
        self.entries = entries          # list of (start, end, entry, ver)
        self.unplayable = []

    def entry_at(self, cid, t):
        for start, end, e, ver in self.entries:
            if start <= t < end:
                return ver, e, start, end
        raise AssertionError(t)

    def channel(self, cid):
        return {"id": cid, "name": "TEST"}

    def mark_unplayable(self, vid, why):
        self.unplayable.append(vid)


@pytest.fixture
def launched(app, monkeypatch):
    out = []

    class FakeSegment:
        def __init__(self, cmd, tmp, sched, dur, ts, kind):
            self.cmd, self.tmp, self.sched, self.dur, self.ts, self.kind = cmd, tmp, sched, dur, ts, kind
            out.append(self)
    monkeypatch.setattr(app, "_Segment", FakeSegment)
    return out


def make_streamer(app, catalog):
    return app.Streamer(catalog, "ffmpeg", "ffprobe", 640, 480, "veryfast", 2000, (None, None, None))


def test_launch_skips_a_sliver(app, launched, monkeypatch):
    ver = types.SimpleNamespace(items=[{"id": "a"}, {"id": "b"}])
    t = FROZEN_MS
    cat = Catalog([(t - 60_000, t + 500, {"type": "video", "videoIndex": 0, "dur": 60_500}, ver),
                   (t + 500, t + 90_500, {"type": "video", "videoIndex": 1, "dur": 90_000}, ver)])
    s = make_streamer(app, cat)
    monkeypatch.setattr(s, "segment_cmd",
                        lambda cid, ver, e, start, t, dur, ts, tmp: ["cmd", str(e["videoIndex"]), str(dur)])
    seg = s._launch("tc", t, 2.0)
    assert seg.cmd == ["cmd", "1", "90.0"] and seg.sched == t + 500 and seg.ts == 2.0 and seg.kind == "tape"


def test_launch_live_starts_ahead_by_the_learned_startup_time(app, launched, monkeypatch):
    ver = types.SimpleNamespace(items=[{"id": "a", "youtube": True}])
    cat = Catalog([(FROZEN_MS - 1000, FROZEN_MS + 600_000, {"type": "video", "videoIndex": 0, "dur": 601_000}, ver)])
    s = make_streamer(app, cat)
    s.lead = 2.0
    monkeypatch.setattr(s, "segment_cmd", lambda *a: ["cmd"])
    seg = s._launch("tc", None, 0.0)
    assert seg.sched == FROZEN_MS + 2000 + 6000 and seg.kind == "youtube"      # lead + YouTube's startup


def test_launch_falls_back_to_colour_bars(app, launched, monkeypatch):
    ver = types.SimpleNamespace(items=[{"id": "abcdefghijk", "youtube": True}])
    cat = Catalog([(FROZEN_MS - 1000, FROZEN_MS + 600_000, {"type": "video", "videoIndex": 0, "dur": 601_000}, ver)])
    s = make_streamer(app, cat)

    def broken(*a):
        raise RuntimeError("yt-dlp: ERROR: Video unavailable")
    monkeypatch.setattr(s, "segment_cmd", broken)
    seg = s._launch("tc", FROZEN_MS, 0.0)
    assert seg.dur == 20.0 and "smptebars=size=640x480:rate=30000/1001" in seg.cmd
    assert cat.unplayable == ["abcdefghijk"]


def test_kind(app):
    ver = types.SimpleNamespace(items=[{"id": "a"}, {"id": "b", "youtube": True}])
    assert app.Streamer._kind(ver, {"type": "video", "videoIndex": 0}) == "tape"
    assert app.Streamer._kind(ver, {"type": "video", "videoIndex": 1}) == "youtube"
    assert app.Streamer._kind(ver, {"type": "ad"}) == "tape"
    assert app.Streamer._kind(ver, {"type": "up-next"}) == "card"


# -- the watchdog and viewer queues ----------------------------------------------------------------

def test_segment_stuck(app, monkeypatch):
    class Proc:
        stdout = io.BytesIO(b"")
        stderr = io.BytesIO(b"")
    monkeypatch.setattr(app.subprocess, "Popen", lambda cmd, **kw: Proc())
    seg = app._Segment(["ffmpeg"], None, 0, 30.0, 0, "tape")
    now = app.time.monotonic()
    seg.first = None
    seg.launched = now - 10
    assert seg.stuck() is None
    seg.launched = now - 61
    assert seg.stuck().startswith("no picture after 6")
    seg.first, seg.last = now - 5, now - 31
    assert seg.stuck().startswith("nothing sent for 3")
    seg.first, seg.last = now - 95, now
    assert seg.stuck().startswith("still going")
    seg.first = now - 10
    assert seg.stuck() is None


def test_hang_up_never_blocks(app):
    q = queue.Queue(maxsize=2)
    q.put(b"a")
    q.put(b"b")
    app._hang_up(q)
    assert [q.get_nowait(), q.get_nowait()] == [b"b", None]
