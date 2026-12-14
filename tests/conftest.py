"""Shared fixtures.

The bridge is a single script, not a package, so it's loaded from its file path. Every test gets:
  - a fresh cache folder (CACHE_DIR) in tmp_path,
  - a frozen clock (now_ms / time.time inside the script),
  - no network and no subprocesses unless the test stubs them in on purpose.

Snapshot files live in tests/snapshots. To regenerate them after an intended change:
    UPDATE_SNAPSHOTS=1 uv run pytest
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "spelunkr2jellyfin.py"
SNAPSHOTS = Path(__file__).resolve().parent / "snapshots"

# 2027-01-15 08:00:00 UTC: an arbitrary fixed "now" for every test
FROZEN_MS = 1_800_000_000_000


def _load():
    spec = importlib.util.spec_from_file_location("spelunkr2jellyfin", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["spelunkr2jellyfin"] = mod
    spec.loader.exec_module(mod)
    return mod


_MODULE = _load()


class Clock:
    def __init__(self, ms):
        self.ms = ms

    def now_ms(self):
        return self.ms

    def time(self):
        return self.ms / 1000

    def advance(self, ms):
        self.ms += ms


class NetworkBlocked(RuntimeError):
    pass


@pytest.fixture
def clock():
    return Clock(FROZEN_MS)


@pytest.fixture
def app(monkeypatch, tmp_path, clock):
    """The script's module with a fresh cache folder, a frozen clock and no network/subprocesses."""
    m = _MODULE
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(m, "CACHE_DIR", str(cache))
    monkeypatch.setattr(m, "RELAY", None)
    monkeypatch.setattr(m, "FFMPEG", "ffmpeg")
    monkeypatch.setattr(m, "BROADCAST", "https://data.example.com/")
    monkeypatch.setattr(m, "AUDIO_BASE", "https://audio.example.com/bumps/")
    monkeypatch.setattr(m, "PYTHON", "python3")
    monkeypatch.setattr(m, "WINDOWS", False)
    monkeypatch.setattr(m, "NO_WINDOW", {})
    m._pools.clear()
    monkeypatch.setattr(m, "now_ms", clock.now_ms)
    # the script reads time.time() for cache ages; give it the frozen clock without touching the real module
    fake_time = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("__")})
    fake_time.time = clock.time
    fake_time.sleep = lambda s: None
    monkeypatch.setattr(m, "time", fake_time)

    def no_net(*a, **k):
        raise NetworkBlocked("network access in a test: %r" % (a,))

    def no_proc(*a, **k):
        raise NetworkBlocked("subprocess in a test: %r" % (a[0] if a else k.get("args"),))

    monkeypatch.setattr(m, "http_get", no_net)
    monkeypatch.setattr(m.urllib.request, "urlopen", no_net)
    # the script calls subprocess.run / Popen through the module, so block them there
    fake_sub = types.SimpleNamespace(run=no_proc, Popen=no_proc, PIPE=subprocess.PIPE,
                                     DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired,
                                     CompletedProcess=subprocess.CompletedProcess)
    monkeypatch.setattr(m, "subprocess", fake_sub)
    # background threads (description fetches, tape cutting) are never wanted in tests
    yield m


@pytest.fixture
def cache_dir(app):
    return Path(app.CACHE_DIR)


@pytest.fixture
def snapshot(request):
    """snapshot(name, text): compare with tests/snapshots/<name>, or write it with UPDATE_SNAPSHOTS=1."""

    def check(name, text):
        path = SNAPSHOTS / name
        if os.environ.get("UPDATE_SNAPSHOTS"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            return
        if not path.exists():
            pytest.fail("snapshot %s is missing; create it with UPDATE_SNAPSHOTS=1 uv run pytest" % name)
        expected = path.read_text(encoding="utf-8")
        assert text == expected, "output differs from tests/snapshots/%s (UPDATE_SNAPSHOTS=1 to accept)" % name

    return check


def snapshot_json(obj):
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# Synthetic YouTube playlists for custom channels
# ---------------------------------------------------------------------------

def yt(vid, minutes, title=None, year=None):
    """A playlist entry the way Catalog._playlist returns it."""
    it = {"id": vid, "duration": int(minutes * 60), "title": title or vid, "youtube": True}
    if year:
        it["year"] = str(year)
    return it


@pytest.fixture
def playlists(monkeypatch, app):
    """Stub Catalog._playlist: `playlists[url] = [items]`. Unknown URLs fail like yt-dlp would.
    By default each call returns fresh copies, like a re-read from disk; set `.shared = True` to hand out
    the same dicts every time, like the script's own 6-hour in-memory cache does."""

    class Playlists(dict):
        shared = False
        calls = []

    pl = Playlists()
    pl.calls = []

    def fake(self, cid, url):
        pl.calls.append((cid, url))
        if url not in pl:
            raise RuntimeError("no such playlist: %s" % url)
        return pl[url] if pl.shared else [dict(it) for it in pl[url]]

    monkeypatch.setattr(app.Catalog, "_playlist", fake)
    return pl


@pytest.fixture
def local_tz(monkeypatch):
    """set_tz("UTC") switches the process's local timezone for this test (restored afterwards)."""
    if not hasattr(time, "tzset"):
        pytest.skip("no time.tzset on this platform")

    def set_tz(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield set_tz
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def ffmpeg_bin():
    path = shutil.which("ffmpeg")
    if not path:
        pytest.skip("ffmpeg isn't installed")
    return path
