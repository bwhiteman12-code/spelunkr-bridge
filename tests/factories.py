"""Small synthetic spelunkr.tv data: lineup, manifests, platform bumps and details, all made up."""
import copy

from conftest import FROZEN_MS

DAY = 86_400_000
EPOCH = FROZEN_MS - 3 * DAY            # the test channel's schedule started three days before "now"


def bumps(prefix, n, show=None):
    out = []
    for i in range(n):
        b = {"id": "%s-%02d" % (prefix, i),
             "slides": [{"text": "%s card %d" % (prefix, i)}, {"text": "stay tuned"}]}
        if show:
            b["show"] = show
        out.append(b)
    return out


def tapes(n, base_minutes=22):
    return [{"id": "tape-%02d" % i, "duration": (base_minutes + (i * 7) % 11) * 60 + i,
             "title": "Episode %d" % (i + 1), "year": str(1980 + i), "mp4": "episode%d.mp4" % (i + 1)}
            for i in range(n)]


def ad_slices(n):
    return [{"id": "reel-%02d@%d" % (i, i * 90000), "tape": "reel-%02d" % (i % 3), "file": "reel.mp4",
             "inMs": i * 90000, "lengthMs": 60000 + (i % 4) * 15000, "year": str(1982 + (i * 3) % 18)}
            for i in range(n)]


PLATFORM = {
    "bumps": bumps("net", 3),
    "audio": [{"filename": "net-%d.mp3" % i, "title": "Network %d" % i, "artist": "Test Band",
               "license": "cc0"} for i in range(2)],
}


def manifest(items=None, engine=5, ads=True, block=None, with_bumps=True):
    m = {"engine": engine, "items": items or tapes(6), "platform": "platform/main.json"}
    if with_bumps:
        m["bumps"] = bumps("tc", 5)
        m["audio"] = [{"filename": "chan-%d.mp3" % i, "title": "Song %d" % i, "artist": "Test Band",
                       "license": "by", "license_version": "4.0"} for i in range(3)]
    if ads:
        m["ads"] = {"slices": ad_slices(8)}
    if block:
        m["block"] = block
    return m


def details(n):
    return {"items": [{"description": "Plot of episode %d & more" % (i + 1), "director": "A. Director",
                       "stars": "Star One, Star Two", "season": 1, "episode": i + 1,
                       "imdbId": "tt%07d" % (i + 1)} for i in range(n)]}


def lineup_files():
    """path -> JSON for fetch_broadcast: three channels (one hidden) and their files."""
    kids_items = tapes(5, base_minutes=8)
    files = {
        "lineup.json": {"channels": [
            {"id": "testcast", "name": "TEST CAST", "dial": 7, "color": "#3fa34d", "family": "film",
             "description": "A made-up channel <for tests>",
             "versions": [{"v": 1, "epochMs": EPOCH, "manifest": "manifests/testcast-1.json",
                           "details": "details/testcast-1.json"}]},
            {"id": "saturday-morning", "name": "SATURDAY MORNING", "dial": 3, "color": "#ff8800",
             "family": "kids-tv",
             "versions": [{"v": 4, "epochMs": EPOCH + 123_000, "manifest": "manifests/sm-4.json"}]},
            {"id": "secret", "name": "SECRET", "comingSoon": True, "dial": 99,
             "versions": [{"v": 1, "epochMs": EPOCH, "manifest": "manifests/testcast-1.json"}]},
        ]},
        "manifests/testcast-1.json": manifest(),
        "details/testcast-1.json": details(6),
        "manifests/sm-4.json": manifest(items=kids_items, engine=2, ads=False,
                                        block={"lengthMs": 30 * 60_000, "cardMs": 10_000,
                                               "stings": [{"id": "st1", "lengthMs": 6000, "track": "sting1.mp3"},
                                                          {"id": "st2", "lengthMs": 8000, "track": "sting2.mp3",
                                                           "startMs": 500}]}),
        "platform/main.json": PLATFORM,
    }
    return copy.deepcopy(files)


def serve_broadcast(monkeypatch, app, files):
    """Stub the network under fetch_broadcast with `files` (so its disk caching still runs)."""
    import json

    def http_get(url, timeout=20):
        assert url.startswith(app.BROADCAST), url
        path = url[len(app.BROADCAST):]
        if path not in files:
            raise OSError("404 %s" % path)
        return json.dumps(files[path]).encode()

    monkeypatch.setattr(app, "http_get", http_get)
