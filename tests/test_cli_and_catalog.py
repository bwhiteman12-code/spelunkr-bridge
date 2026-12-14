"""Command-line options, and the Catalog's lookups of files on archive.org and spelunkr.tv (network stubbed)."""
import argparse
import json
import os
import sys

import pytest

from conftest import ROOT


class Parsed(Exception):
    pass


@pytest.fixture
def parse(app, monkeypatch):
    """parse(argv) -> the Namespace main() would get, without running anything else."""
    real = argparse.ArgumentParser.parse_args

    def capture(self, args=None, namespace=None):
        raise Parsed(real(self, args, namespace))

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", capture)
    monkeypatch.setenv("FFMPEG", "/opt/ffmpeg")
    monkeypatch.setenv("FFPROBE", "/opt/ffprobe")

    def run(argv):
        monkeypatch.setattr(sys, "argv", ["spelunkr2jellyfin.py"] + argv)
        with pytest.raises(Parsed) as e:
            app.main()
        return vars(e.value.args[0])
    return run


def test_defaults(parse):
    a = parse([])
    script_dir = str(ROOT)
    assert a == {
        "host": "0.0.0.0", "port": 8765, "public_url": None, "size": "640x480", "preset": "veryfast",
        "maxrate": 2000, "hours": 72, "tuners": 4, "lead": 0.0, "only": None, "skip": None,
        "include_hidden": False, "font": None, "data_url": None,
        "cache": os.path.join(script_dir, "cache"), "channels": os.path.join(script_dir, "channels.json"),
        "export": None, "now": False, "at": None, "dump": 1, "hwaccel": "auto", "gpu_device": "auto",
        "no_logo_bug": False, "overscan": 0, "no_static": False, "no_vhs_cards": False, "no_subtitles": False,
        "ffmpeg": "/opt/ffmpeg", "ffprobe": "/opt/ffprobe", "relay": "auto", "log_file": None, "verbose": False,
    }


def test_options(parse):
    a = parse(["--port", "9000", "--public-url", "http://192.168.1.20:9000", "--size", "854x480",
               "--hwaccel", "vaapi", "--gpu-device", "/dev/dri/renderD129", "--lead", "8.5", "--overscan", "8",
               "--only", "a,b", "--no-static", "--no-vhs-cards", "--no-subtitles", "--no-logo-bug",
               "--relay", "on", "-v", "--at", "1800000000000", "--now", "--dump", "3"])
    assert (a["port"], a["public_url"], a["size"], a["hwaccel"], a["gpu_device"], a["lead"], a["overscan"]) == \
        (9000, "http://192.168.1.20:9000", "854x480", "vaapi", "/dev/dri/renderD129", 8.5, 8.0)
    assert a["no_static"] and a["no_vhs_cards"] and a["no_subtitles"] and a["no_logo_bug"] and a["verbose"]
    assert (a["relay"], a["at"], a["now"], a["dump"], a["only"]) == ("on", 1800000000000, True, 3, "a,b")


@pytest.mark.parametrize("argv", [["--hwaccel", "cuda"], ["--relay", "maybe"], ["--port", "x"], ["--bogus"]])
def test_bad_options_exit(parse, argv, capsys):
    with pytest.raises(SystemExit) as e:
        parse(argv)
    assert e.value.code == 2


def test_options_txt_lists_real_options():
    """options.txt (for the Windows launcher) only uses options the script knows."""
    text = (ROOT / "options.txt").read_text(encoding="utf-8")
    script = (ROOT / "spelunkr2jellyfin.py").read_text(encoding="utf-8")
    import re
    for opt in set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)):
        assert '"%s"' % opt in script, opt


# -- archive.org lookups ---------------------------------------------------------------

def test_item_url(app, monkeypatch):
    calls = []

    def fetch_json(url, timeout=20):
        calls.append(url)
        return {"files": [{"name": "a.ogv", "format": "Ogg Video"}, {"name": "a_512kb.mp4", "format": "512Kb MPEG4"},
                          {"name": "a.mp4", "format": "h.264"}]}
    monkeypatch.setattr(app, "fetch_json", fetch_json)
    cat = app.Catalog()
    assert cat.item_url({"id": "x", "mp4": "given name.mp4"}) == "https://archive.org/download/x/given%20name.mp4"
    assert cat.item_url({"id": "tape"}) == "https://archive.org/download/tape/a.mp4"      # h.264 beats 512Kb
    assert cat.item_url({"id": "tape"}) == "https://archive.org/download/tape/a.mp4"
    assert calls == ["https://archive.org/metadata/tape"]                                 # looked up once


def test_item_url_without_video(app, monkeypatch):
    monkeypatch.setattr(app, "fetch_json", lambda url, timeout=20: {"files": [{"name": "a.txt"}]})
    with pytest.raises(RuntimeError, match="no video file"):
        app.Catalog().item_url({"id": "tape"})


def test_audio_url(app, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "fetch_json", lambda url, timeout=20: {"files": [
        {"name": "b.ogg", "format": "Ogg Vorbis"}, {"name": "b.mp3", "format": "128Kbps MP3"}]})
    cat = app.Catalog()
    song = tmp_path / "song.mp3"
    song.write_bytes(b"")
    assert cat.audio_url(None) is None and cat.audio_url({}) is None
    assert cat.audio_url({"file": str(song)}) == str(song)
    assert cat.audio_url({"file": str(tmp_path / "missing.mp3")}) is None
    assert cat.audio_url({"filename": "a b.mp3"}) == "https://audio.example.com/bumps/a%20b.mp3"
    assert cat.audio_url({"id": "album"}) == "https://archive.org/download/album/b.mp3"


# -- spelunkr.tv's subtitle files ---------------------------------------------------------

INDEX = "subtitles/index-0123456789abcdef.json"
SUBFILE = "subtitles/fedcba9876543210.json"


def test_subtitle_index_and_cues(app, monkeypatch):
    files = {INDEX: {"format": 1, "tapes": {
        "tape/Ep-1": {"file": SUBFILE, "source": "machine"},
        "tape/Ep-2": {"file": "../../etc/passwd", "source": "machine"},
        "tape/Ep-3": {"file": SUBFILE, "source": "human"},
        " ": {"file": SUBFILE, "source": "machine"}}},
        SUBFILE: {"format": 1, "cues": [{"t0": 0, "t1": 1000, "kind": "line", "en": "Hi"}]}}
    fetched = []

    def fetch(path, immutable=False):
        fetched.append(path)
        return files[path]
    monkeypatch.setattr(app, "fetch_broadcast", fetch)
    cat = app.Catalog()
    cat._load_subtitle_index(INDEX)
    assert list(cat._subs_index) == ["tape/Ep-1"]           # same checks as the website
    assert cat.subtitles("tape", "Ep 1.mp4") == [{"t0": 0, "t1": 1000, "kind": "line", "en": "Hi"}]
    assert cat.subtitles("tape", "Ep 1.mp4") is cat.subtitles("tape", "Ep 1.mp4")
    assert fetched.count(SUBFILE) == 1
    assert cat.subtitles("tape", "Ep 2.mp4") is None


@pytest.mark.parametrize("path, index", [
    ("subtitles/index.json", None),
    (INDEX, {"format": 2, "tapes": {}}),
    (INDEX, []),
])
def test_unknown_subtitle_formats_mean_no_subtitles(app, monkeypatch, caplog, path, index):
    monkeypatch.setattr(app, "fetch_broadcast", lambda p, immutable=False: index)
    cat = app.Catalog()
    cat._subs_index = {"old": {}}
    cat._load_subtitle_index(path)
    assert cat._subs_index == {}
    assert "changed how it publishes them" in caplog.text


def test_subtitle_download_failure_is_retried_later(app, monkeypatch, clock):
    calls = []

    def fetch(path, immutable=False):
        calls.append(path)
        raise OSError("down")
    monkeypatch.setattr(app, "fetch_broadcast", fetch)
    cat = app.Catalog()
    cat._subs_index = {"tape/Ep-1": {"file": SUBFILE, "source": "machine"}}
    assert cat.subtitles("tape", "Ep 1.mp4") is None
    clock.advance(5 * 60_000)
    assert cat.subtitles("tape", "Ep 1.mp4") is None and len(calls) == 1      # not again within 10 minutes
    clock.advance(6 * 60_000)
    cat.subtitles("tape", "Ep 1.mp4")
    assert len(calls) == 2


def test_mark_unplayable_saves_the_list(app, cache_dir):
    cat = app.Catalog()
    cat.mark_unplayable("abcdefghijk", "Video unavailable " * 30, refresh=False)
    cat.mark_unplayable("abcdefghijk", "again", refresh=False)
    saved = json.loads((cache_dir / "custom__unplayable.json").read_text())
    assert list(saved) == ["abcdefghijk"] and len(saved["abcdefghijk"]) == 200
    assert app.Catalog()._load_unplayable() == saved
