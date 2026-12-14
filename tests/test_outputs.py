"""What Jellyfin/Plex read: the M3U playlist, the XMLTV guide, the HDHomeRun look-alike and the HTTP server,
built from a small made-up lineup (two spelunkr.tv-style channels plus one custom YouTube channel)."""
import json
import os
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

import pytest

import factories as f
from conftest import FROZEN_MS, yt

BASE = "http://192.168.1.20:8765"
PL = "https://www.youtube.com/playlist?list=PLexample"


def custom_cfg():
    return {"channels": [{
        "id": "my-channel", "name": "MY CHANNEL", "dial": 400, "color": "#3fa34d",
        "description": "Home videos & more", "family": "comedy",
        "youtube": {"shows": [{"name": "Shorts", "playlists": [PL]}]},
        "bumps": [{"id": "my-1", "slides": [{"text": "you are watching"}, {"text": "my channel"}]}],
        "network_bumps": [{"id": "myn-1", "slides": [{"text": "always on"}]}],
    }]}


@pytest.fixture
def lineup(app, monkeypatch, tmp_path, playlists, cache_dir):
    """A refreshed Catalog over the fake lineup."""
    files = f.lineup_files()
    f.serve_broadcast(monkeypatch, app, files)
    playlists[PL] = [yt("aaaaaaaaaaa", 12, "First <Clip>", year=1994), yt("bbbbbbbbbbb", 9, "Second Part 1"),
                     yt("ccccccccccc", 9, "Second Part 2"), yt("ddddddddddd", 15, "Third & Last")]
    (cache_dir / "custom__descriptions.json").write_text(json.dumps({"aaaaaaaaaaa": "A clip about clips."}))
    cfg = tmp_path / "channels.json"
    cfg.write_text(json.dumps(custom_cfg()))
    cat = app.Catalog(custom_file=str(cfg))
    cat.fetch_descriptions = False
    cat.refresh()
    return cat


def test_refresh_builds_the_lineup(app, lineup, caplog):
    assert [c["id"] for c in lineup.channels] == ["saturday-morning", "testcast", "my-channel"]   # by dial
    assert "secret" not in lineup.versions                       # coming soon: hidden
    assert [v.v for v in lineup.versions["testcast"]] == [1]
    assert lineup.versions["testcast"][0].details[0]["imdbId"] == "tt0000001"


def test_include_hidden_and_only_skip(app, monkeypatch, playlists):
    f.serve_broadcast(monkeypatch, app, f.lineup_files())
    cat = app.Catalog(include_hidden=True)
    cat.refresh()
    assert [c["id"] for c in cat.channels] == ["saturday-morning", "testcast", "secret"]
    cat = app.Catalog(only=["testcast", "secret"], skip=["secret"])
    cat.refresh()
    assert [c["id"] for c in cat.channels] == ["testcast"]


def test_a_broken_version_is_skipped(app, monkeypatch, caplog):
    files = f.lineup_files()
    files["manifests/testcast-1.json"]["items"][0]["duration"] = 0
    f.serve_broadcast(monkeypatch, app, files)
    cat = app.Catalog()
    cat.refresh()
    assert [c["id"] for c in cat.channels] == ["saturday-morning"]
    assert "testcast v1: skipped" in caplog.text


def test_m3u_snapshot(app, lineup, snapshot):
    m3u = app.build_m3u(lineup, BASE)
    snapshot("playlist.m3u", m3u)
    lines = m3u.splitlines()
    assert lines[0] == '#EXTM3U url-tvg="%s/epg.xml" x-tvg-url="%s/epg.xml"' % (BASE, BASE)
    assert len(lines) == 1 + 2 * len(lineup.channels)


def test_xmltv_snapshot(app, lineup, snapshot):
    xml = app.build_xmltv(lineup, BASE, hours_ahead=8)
    snapshot("epg.xml", xml)


def test_xmltv_structure(app, lineup):
    root = ET.fromstring(app.build_xmltv(lineup, BASE, hours_ahead=8))
    chans = root.findall("channel")
    assert [c.get("id") for c in chans] == ["spelunkr.saturday-morning", "spelunkr.testcast", "spelunkr.my-channel"]
    assert [[d.text for d in c.findall("display-name")] for c in chans][1] == ["TEST CAST", "7"]
    progs = root.findall("programme")
    by_chan = {}
    for p in progs:
        by_chan.setdefault(p.get("channel"), []).append(p)
    for cid, ps in by_chan.items():
        # contiguous: each programme starts where the last one stopped
        assert all(a.get("stop") == b.get("start") for a, b in zip(ps, ps[1:])), cid
        assert all(p.get("start").endswith(" +0000") for p in ps)
    first = by_chan["spelunkr.testcast"][1]
    assert first.find("desc").text.startswith("Plot of episode")
    assert [c.text for c in first.findall("category")] == ["Movie", "Film", "Test Cast"]
    assert first.find("credits/director").text == "A. Director"
    assert [a.text for a in first.findall("credits/actor")] == ["Star One", "Star Two"]
    assert first.find("episode-num[@system='imdb.com']").text.startswith("title/tt")
    kids = by_chan["spelunkr.saturday-morning"][1]
    assert [c.text for c in kids.findall("category")] == ["Kids", "Kids Tv", "Saturday Morning"]


def test_xmltv_custom_channel_entries(app, lineup):
    root = ET.fromstring(app.build_xmltv(lineup, BASE, hours_ahead=8))
    progs = [p for p in root.findall("programme") if p.get("channel") == "spelunkr.my-channel"]
    titles = [p.find("title").text for p in progs]
    assert "First <Clip>" in titles and "Second" in titles     # multi-part upload: one listing, base title
    assert "Second Part 2" not in titles
    clip = progs[titles.index("First <Clip>")]
    assert clip.find("sub-title").text == "Shorts"
    assert clip.find("desc").text == "A clip about clips."        # fetched YouTube description
    assert clip.find("date").text == "1994"
    assert clip.find("url").text == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    assert [c.text for c in clip.findall("category")] == ["Comedy", "Shorts", "My Channel"]
    other = progs[titles.index("Third & Last")]
    assert other.find("desc").text == "Home videos & more"        # falls back to the channel description


def test_xmltv_window_and_station_breaks(app, lineup):
    root = ET.fromstring(app.build_xmltv(lineup, BASE, hours_back=0, hours_ahead=1))
    starts = [p.get("start") for p in root.findall("programme")]
    assert min(starts) <= app._xmltv_time(FROZEN_MS)
    # a programme that starts with a break (no show yet) is listed as a Station Break
    for p in root.findall("programme"):
        if p.find("title").text == "Station Break":
            assert len(list(p)) == 1


def test_xmltv_times_are_utc_whatever_the_local_timezone(app, lineup, local_tz):
    local_tz("UTC")
    utc = app.build_xmltv(lineup, BASE, hours_ahead=2)
    for tz in ("America/New_York", "Asia/Kolkata", "Pacific/Chatham"):
        local_tz(tz)
        assert app.build_xmltv(lineup, BASE, hours_ahead=2) == utc
    assert app._xmltv_time(FROZEN_MS) == "20270115080000 +0000"


def test_hdhomerun(app, lineup):
    assert app.hdhr_lineup(lineup, BASE) == [
        {"GuideNumber": "3", "GuideName": "SATURDAY MORNING", "URL": BASE + "/stream/saturday-morning.ts"},
        {"GuideNumber": "7", "GuideName": "TEST CAST", "URL": BASE + "/stream/testcast.ts"},
        {"GuideNumber": "400", "GuideName": "MY CHANNEL", "URL": BASE + "/stream/my-channel.ts"}]
    d = app.hdhr_discover(BASE, 4, "5EE1B0B0")
    assert d["DeviceID"] == "5EE1B0B0" and d["TunerCount"] == 4 and d["LineupURL"] == BASE + "/lineup.json"
    xml = app.hdhr_device_xml("http://a&b", "ID")
    assert "<URLBase>http://a&amp;b</URLBase>" in xml and "<UDN>uuid:ID</UDN>" in xml
    ET.fromstring(xml)


def test_status_page(app, lineup):
    page = app.status_page(lineup, BASE)
    assert page.count("<tr>") == 3 and "MY CHANNEL" in page and BASE + "/playlist.m3u" in page


# -- the HTTP server (on 127.0.0.1, streams not started) ---------------------------------

@pytest.fixture
def server(app, lineup, monkeypatch):
    monkeypatch.setattr(app.Handler, "catalog", lineup)
    monkeypatch.setattr(app.Handler, "public_url", None)
    monkeypatch.setattr(app.Handler, "hours_ahead", 2)
    monkeypatch.setattr(app.Handler, "_logo_cache", {})
    srv = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def get(url, method="GET"):
    import urllib.error
    # the app fixture blocks urlopen inside the script's module only; this is the real one
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


@pytest.fixture
def real_urlopen(app, monkeypatch):
    # undo the network block for urllib (shared module) so the test can talk to its own local server
    monkeypatch.setattr(urllib.request, "urlopen", _REAL_URLOPEN)


_REAL_URLOPEN = urllib.request.urlopen


def test_http_endpoints(app, server, real_urlopen):
    code, ctype, body = get(server + "/playlist.m3u")
    assert code == 200 and ctype == "audio/x-mpegurl; charset=utf-8"
    assert body.decode().startswith('#EXTM3U url-tvg="%s/epg.xml"' % server)     # base from the Host header
    for path in ("/playlist.m3u8", "/channels.m3u"):
        assert get(server + path)[0] == 200
    for path in ("/epg.xml", "/xmltv.xml", "/guide.xml"):
        code, ctype, body = get(server + path)
        assert code == 200 and ctype == "application/xml; charset=utf-8"
        ET.fromstring(body)
    code, _, body = get(server + "/now.json")
    assert set(json.loads(body)) == {"saturday-morning", "testcast", "my-channel"}
    assert json.loads(get(server + "/discover.json")[2])["BaseURL"] == server
    assert len(json.loads(get(server + "/lineup.json")[2])) == 3
    assert json.loads(get(server + "/lineup_status.json")[2])["ScanPossible"] == 1
    assert get(server + "/device.xml")[0] == 200
    code, ctype, body = get(server + "/logo/testcast.png")
    assert code == 200 and ctype == "image/png" and body.startswith(b"\x89PNG")
    assert get(server + "/logo/nope.png")[0] == 404
    assert get(server + "/stream/nope.ts")[0] == 404
    assert get(server + "/stream/testcast.ts", method="HEAD")[:2] == (200, "video/mp2t")
    assert get(server + "/missing")[0] == 404
    assert get(server + "/lineup.post", method="POST")[0] == 200
    assert get(server + "/", method="HEAD")[0] == 200


def test_http_public_url_wins(app, server, real_urlopen, monkeypatch):
    monkeypatch.setattr(app.Handler, "public_url", "http://tv.example.com")
    body = get(server + "/playlist.m3u")[2].decode()
    assert "http://tv.example.com/stream/testcast.ts" in body


# -- main(): --now and --export (network stubbed) ------------------------------------------

def run_main(app, monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["spelunkr2jellyfin.py"] + argv)
    for name in ("CACHE_DIR", "FFMPEG", "RELAY", "BROADCAST"):
        monkeypatch.setattr(app, name, getattr(app, name))      # restored after the test
    app.main()


def test_main_now(app, monkeypatch, capsys, tmp_path):
    f.serve_broadcast(monkeypatch, app, f.lineup_files())
    run_main(app, monkeypatch, ["--now", "--at", str(FROZEN_MS), "--dump", "3", "--cache", str(tmp_path / "c"),
                                "--channels", str(tmp_path / "none.json"), "--only", "testcast, saturday-morning,"])
    out = json.loads(capsys.readouterr().out)
    assert out["t"] == FROZEN_MS and set(out["channels"]) == {"testcast", "saturday-morning"}
    rows = out["channels"]["testcast"]
    assert len(rows) == 3 and rows[0][1] <= FROZEN_MS < rows[0][2] and rows[1][1] == rows[0][2]
    assert rows == [r for r in rows if r[0] in ("video", "bump-break", "ad", "up-next")]
    # the schedule files were saved to the cache folder
    assert (tmp_path / "c" / "lineup.json").exists()
    assert (tmp_path / "c" / "manifests__testcast-1.json").exists()


def test_main_export(app, monkeypatch, capsys, tmp_path, playlists):
    f.serve_broadcast(monkeypatch, app, f.lineup_files())
    out = tmp_path / "out"
    run_main(app, monkeypatch, ["--export", str(out), "--public-url", BASE + "/", "--hours", "3",
                                "--cache", str(tmp_path / "c"), "--channels", str(tmp_path / "none.json"),
                                "--data-url", "https://data.example.com"])
    assert "wrote playlist.m3u and epg.xml" in capsys.readouterr().out
    m3u = (out / "playlist.m3u").read_text()
    assert BASE + "/stream/testcast.ts" in m3u and BASE + "//" not in m3u      # trailing slash trimmed
    ET.fromstring((out / "epg.xml").read_bytes())


def test_main_export_needs_public_url(app, monkeypatch, tmp_path):
    f.serve_broadcast(monkeypatch, app, f.lineup_files())
    with pytest.raises(SystemExit, match="needs --public-url"):
        run_main(app, monkeypatch, ["--export", str(tmp_path / "out"), "--cache", str(tmp_path / "c"),
                                    "--channels", str(tmp_path / "none.json")])


def test_main_data_url(app, monkeypatch, tmp_path, capsys):
    seen = []

    def http_get(url, timeout=20):
        seen.append(url)
        raise OSError("offline")
    monkeypatch.setattr(app, "http_get", http_get)
    with pytest.raises(OSError):
        run_main(app, monkeypatch, ["--now", "--data-url", "https://mirror.example.com/files/",
                                    "--cache", str(tmp_path / "c"), "--channels", str(tmp_path / "none.json")])
    assert seen == ["https://mirror.example.com/files/lineup.json"]


# -- fetch_broadcast: caching and offline fallback ------------------------------------------

def test_fetch_broadcast_caching(app, monkeypatch, cache_dir, caplog):
    calls = []
    payload = {"x": 1}

    def http_get(url, timeout=20):
        calls.append(url)
        if payload is None:
            raise OSError("offline")
        return json.dumps(payload).encode()
    monkeypatch.setattr(app, "http_get", http_get)
    assert app.fetch_broadcast("manifests/a.json", immutable=True) == {"x": 1}
    assert (cache_dir / "manifests__a.json").exists()
    assert app.fetch_broadcast("manifests/a.json", immutable=True) == {"x": 1}
    assert len(calls) == 1                           # versioned files come from disk once saved
    assert app.fetch_broadcast("lineup.json") == {"x": 1}
    payload = None
    assert app.fetch_broadcast("lineup.json") == {"x": 1}          # offline: the saved copy
    assert "using saved copy" in caplog.text
    with pytest.raises(OSError):
        app.fetch_broadcast("never-seen.json")
