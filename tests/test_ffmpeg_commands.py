"""ffmpeg command lines, checked as argument lists (nothing is run here except in the ffmpeg-marked tests)."""
import json
import os
import subprocess
import types

import pytest

from conftest import FROZEN_MS, ROOT, snapshot_json

FONTS = ("/fonts/star4000.ttf", "/fonts/star4000-large.ttf", "/fonts/DejaVuSans-Bold.ttf")
HW = {"cpu": None, "qsv": ("qsv", "/dev/dri/renderD128"), "vaapi": ("vaapi", "/dev/dri/renderD128"),
      "nvenc": ("nvenc", None), "amf": ("amf", None), "qsv-win": ("qsv", None)}


class FakeCatalog:
    def __init__(self, channels=None):
        self._channels = {c["id"]: c for c in channels or []}

    def channel(self, cid):
        return self._channels.get(cid)

    def audio_url(self, track):
        return "https://audio.example.com/%s" % track["filename"] if track and track.get("filename") else None

    def subtitles(self, ident, file):
        return [{"t0": 90_000, "t1": 100_000, "kind": "line", "en": "Hello there"}]

    def upcoming_videos(self, cid, t, n=2):
        return [(FROZEN_MS + 60_000, {"id": "a", "title": "The Next Show With A Rather Long Title Indeed"}),
                (FROZEN_MS + 1_860_000, {"id": "b"})][:n]


def streamer(app, hw=None, catalog=None, **kw):
    return app.Streamer(catalog or FakeCatalog([{"id": "tc", "name": "TEST CAST", "dial": 7, "color": "#3fa34d"}]),
                        "ffmpeg", "ffprobe", 640, 480, "veryfast", 2000, FONTS, hw=hw, **kw)


def norm(cmd, tmp):
    return [a.replace(str(tmp), "<tmp>") for a in cmd]


def arg(cmd, flag, n=1):
    """The value after the n-th occurrence of flag."""
    idx = [i for i, a in enumerate(cmd) if a == flag]
    return cmd[idx[n - 1] + 1]


# -- GPU selection --------------------------------------------------------------------

@pytest.mark.parametrize("hw, args, tail", [
    (None, [], ""),
    (("qsv", "/dev/dri/renderD128"), ["-init_hw_device", "vaapi=va:/dev/dri/renderD128", "-init_hw_device",
                                      "qsv=hw@va", "-filter_hw_device", "hw"], ",format=nv12,hwupload=extra_hw_frames=64"),
    (("vaapi", "/dev/dri/renderD129"), ["-vaapi_device", "/dev/dri/renderD129"], ",format=nv12,hwupload"),
    (("nvenc", None), [], ",format=nv12"),
    (("amf", None), [], ",format=nv12"),
])
def test_hw_args_and_tail(app, hw, args, tail):
    assert app.hw_args(hw) == args
    assert app.hw_tail(hw) == tail


@pytest.mark.parametrize("name, codec", [("cpu", "libx264"), ("qsv", "h264_qsv"), ("vaapi", "h264_vaapi"),
                                         ("nvenc", "h264_nvenc"), ("amf", "h264_amf")])
def test_encoder_per_gpu(app, name, codec):
    out = streamer(app, HW[name])._out(1.5)
    assert arg(out, "-c:v") == codec
    assert arg(out, "-maxrate") == "2000k" and arg(out, "-bufsize") == "4000k"
    assert out[-9:] == ["-max_muxing_queue_size", "1024", "-output_ts_offset", "1.500",
                        "-mpegts_flags", "+resend_headers", "-f", "mpegts", "pipe:1"]
    assert arg(out, "-c:a") == "aac" and arg(out, "-ar") == "48000"
    if name == "cpu":
        assert arg(out, "-preset") == "veryfast" and arg(out, "-crf") == "23"
    else:
        assert arg(out, "-b:v") == "1500k"


def probe(app, monkeypatch, ok_kinds):
    tried = []

    def run(cmd, **kw):
        kind = cmd[cmd.index("-c:v") + 1][5:]
        tried.append((kind, cmd))
        return types.SimpleNamespace(returncode=0 if kind in ok_kinds else 1, stderr="no device")
    monkeypatch.setattr(app.subprocess, "run", run)
    return tried


def test_probe_hw_tries_qsv_then_vaapi(app, monkeypatch, tmp_path):
    dev = tmp_path / "renderD128"
    dev.write_text("")
    tried = probe(app, monkeypatch, {"vaapi"})
    assert app.probe_hw("ffmpeg", "auto", str(dev)) == ("vaapi", str(dev))
    assert [k for k, _ in tried] == ["qsv", "vaapi"]
    cmd = tried[0][1]
    assert cmd[:5] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    assert arg(cmd, "-vf") == "format=nv12,hwupload=extra_hw_frames=64"


def test_probe_hw_none_and_missing_device(app, monkeypatch, tmp_path):
    tried = probe(app, monkeypatch, {"qsv", "vaapi"})
    assert app.probe_hw("ffmpeg", "none", "auto") is None
    assert app.probe_hw("ffmpeg", "qsv", str(tmp_path / "missing")) is None
    assert tried == []


def test_probe_hw_falls_back_to_cpu(app, monkeypatch, tmp_path):
    dev = tmp_path / "renderD128"
    dev.write_text("")
    probe(app, monkeypatch, set())
    assert app.probe_hw("ffmpeg", "auto", str(dev)) is None


def test_probe_hw_on_windows(app, monkeypatch):
    monkeypatch.setattr(app, "WINDOWS", True)
    tried = probe(app, monkeypatch, {"amf"})
    assert app.probe_hw("ffmpeg", "auto", "auto") == ("amf", None)
    assert [k for k, _ in tried] == ["nvenc", "qsv", "amf"]


# -- picture settings per channel -----------------------------------------------------

def test_sized(app):
    s = streamer(app)
    assert s.sized(None) is s and s.sized({"vhs": []}) is s
    w = s.sized({"size": "854X480", "fit": "crop", "vhs": "shows"})
    assert (w.w, w.h, w.crop, w.vhs) == (854, 480, True, frozenset({"cards", "shows"}))
    assert (s.w, s.crop) == (640, False)                      # the original is untouched
    assert s.sized({"vhs": True}).vhs == frozenset({"shows", "cards", "ads"})
    assert streamer(app, vhs_cards=False).sized({"vhs": ["ads"]}).vhs == frozenset({"ads"})
    assert w.startup is s.startup                             # learned startup times are shared


def test_subtitle_font_choice(app):
    assert (streamer(app).sub_font, streamer(app).sub_fontsdir) == ("DejaVu Sans", "/fonts")
    retro = app.Streamer(FakeCatalog(), "ffmpeg", "ffprobe", 640, 480, "veryfast", 2000, ("/f/star4000.ttf", None, None))
    assert (retro.sub_font, retro.sub_fontsdir, retro.sub_retro) == ("STAR 4", "/f", True)
    bare = app.Streamer(FakeCatalog(), "ffmpeg", "ffprobe", 640, 480, "veryfast", 2000, (None, None, None))
    assert (bare.sub_font, bare.sub_fontsdir) == ("Sans", None)


def test_overscan_is_clamped(app):
    assert streamer(app, overscan=8).inset == 0.08
    assert streamer(app, overscan=50).inset == 0.2
    assert streamer(app, overscan=-3).inset == 0.0


# -- the commands ----------------------------------------------------------------------

def test_clip_cmd_plain_tape(app):
    cmd = streamer(app).clip_cmd("https://archive.org/download/x/y.mp4", 12.3456, 600, 3.0, gain_db=-2.5)
    assert cmd[:5] == ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    assert arg(cmd, "-ss") == "12.346" and "-re" in cmd and arg(cmd, "-t") == "600.000"
    assert arg(cmd, "-user_agent") == "spelunkr2jellyfin/2.0 (personal Jellyfin bridge)"
    assert arg(cmd, "-i") == "https://archive.org/download/x/y.mp4"
    assert arg(cmd, "-map") == "0:v:0" and arg(cmd, "-map", 2) == "0:a:0"
    assert arg(cmd, "-vf").startswith("scale=640:480:force_original_aspect_ratio=decrease,pad=640:480")
    assert arg(cmd, "-af") == "aresample=48000:async=1,aformat=channel_layouts=stereo,volume=-2.5dB"
    assert arg(cmd, "-output_ts_offset") == "3.000"


def test_clip_cmd_youtube_has_separate_audio(app):
    s = streamer(app)
    s._url_headers["https://v.example.com/video"] = {"User-Agent": "UA/1", "Referer": "https://www.youtube.com/"}
    cmd = s.clip_cmd("https://v.example.com/video", 0, 30, 0, audio_url="https://v.example.com/audio")
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "-i"] == ["https://v.example.com/video",
                                                                     "https://v.example.com/audio"]
    assert arg(cmd, "-user_agent") == "UA/1" and arg(cmd, "-headers") == "Referer: https://www.youtube.com/\r\n"
    assert arg(cmd, "-map", 2) == "1:a:0"


def test_clip_cmd_silent_tape_gets_a_quiet_track(app):
    s = streamer(app)
    s._silent.add("https://archive.org/download/x/silent.mp4")
    cmd = s.clip_cmd("https://archive.org/download/x/silent.mp4", 0, 30, 0)
    assert arg(cmd, "-i", 2) == "anullsrc=channel_layout=stereo:sample_rate=48000"
    assert "-af" not in cmd and arg(cmd, "-map", 2) == "1:a:0"


def test_clip_cmd_through_the_relay(app, monkeypatch):
    relay = object.__new__(app.Relay)
    relay.prefix = "http://127.0.0.1:5555/k3y/"
    monkeypatch.setattr(app, "RELAY", relay)
    cmd = streamer(app).clip_cmd("https://archive.org/download/x/a b.mp4", 0, 30, 0)
    assert arg(cmd, "-i") == "http://127.0.0.1:5555/k3y/https%3A%2F%2Farchive.org%2Fdownload%2Fx%2Fa%20b.mp4"
    assert relay.unwrap_text("error at %s!" % arg(cmd, "-i")) == "error at https://archive.org/download/x/a b.mp4!"
    assert relay.wrap("/local/file.mp4") == "/local/file.mp4"


def test_clip_cmd_variants_snapshot(app, tmp_path, snapshot):
    """Full command lines for the clip variants, CPU and GPU, so filter graphs can't change unnoticed."""
    out = {}
    url = "https://archive.org/download/x/y.mp4"
    for name, hw in HW.items():
        s = streamer(app, hw, overscan=5)
        out["clip/%s" % name] = s.clip_cmd(url, 1, 30, 0)
        out["clip+bug+vhs+subs/%s" % name] = s.clip_cmd(url, 1, 30, 0, bug=str(tmp_path / "logo.png"), vhs=True,
                                                        subs=str(tmp_path / "subtitles.ass"))
    s = streamer(app)
    s.crop = True
    out["clip+vhs/crop"] = s.clip_cmd(url, 1, 30, 0, vhs=True, subs="C:\\subs\\it's.ass")
    out["clip+bug/crop"] = s.clip_cmd(url, 1, 30, 0, bug="/logo.png")
    out["standby/cpu"] = streamer(app).standby_cmd(20, 4.25)
    out["standby/vaapi"] = streamer(app, HW["vaapi"]).standby_cmd(20, 4.25)
    snapshot("ffmpeg_clip_commands.json", snapshot_json({k: norm(v, tmp_path) for k, v in out.items()}))


def test_cards_snapshot(app, tmp_path, snapshot, local_tz):
    """Bump, Up Next and tune-in static cards (text files go to tmp_path)."""
    local_tz("UTC")                  # Up Next cards show local times
    s = streamer(app)
    chan = {"id": "tc", "name": "TEST CAST", "dial": 7, "color": "#3fa34d"}
    bump = {"type": "bump-break", "half": None, "dur": 17800,
            "channelBump": {"id": "b1", "slides": [{"text": "you are watching [tc]"}, {"text": "stay — tuned"}]},
            "platformBump": {"id": "n1", "slides": [{"text": "the network"}]},
            "channelAudio": {"filename": "song.mp3", "title": "Song", "artist": "Band", "license": "by",
                             "startOffset": 12},
            "platformAudio": {"filename": "net.mp3", "artist": "Net", "license": "cc0", "startOffset": 3}}

    def tmp(name):
        d = tmp_path / name
        d.mkdir()
        return str(d)
    out = {
        "bump/full": s.bump_cmd(tmp("full"), chan, bump, 0.0, 17.8, 10.0),
        "bump/joined-late": s.bump_cmd(tmp("late"), chan, bump, 6.5, 11.3, 10.0),
        "bump/open": s.bump_cmd(tmp("open"), chan, dict(bump, half="open", platformBump=None), 0.0, 9.0, 0),
        "bump/close": s.bump_cmd(tmp("close"), chan, dict(bump, half="close", channelBump=None), 0.0, 5.0, 0),
        "upnext": s.upnext_cmd(tmp("upnext"), chan, {"type": "up-next", "dur": 8000,
                                                     "sting": {"track": "sting 1.mp3", "startMs": 500}},
                               FROZEN_MS, 1.0, 7.0, 0),
        "static": s.static_cmd(chan, 3.5, tmp("static")),
        "static/clean-cards": streamer(app, vhs_cards=False).static_cmd(chan, 3.5, tmp("clean")),
    }
    snapshot("ffmpeg_card_commands.json", snapshot_json({k: norm(v, tmp_path) for k, v in out.items()}))

    def texts(name):
        return {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / name).glob("*.txt")}
    full = texts("full")
    # the [tc] tag became the channel's number and name (lowercased like the site), wrapped to fit;
    # the retro font has no long dash or middle dot, so those are swapped
    assert full["s0_0.txt"] == "you are watching"
    assert full["s0_1.txt"] == "ch 7 test cast"
    assert full["s1_0.txt"] == "stay - tuned"
    assert full["s2_0.txt"] == "the network"
    assert full["intro.txt"] == "CH 7 / TEST CAST"
    assert full["credit_c0.txt"].startswith('MUSIC: "Song" - Band')
    assert texts("static")["osd1.txt"] == "CH 7" and texts("static")["osd3.txt"] == "ADJUSTING THE ANTENNA..."
    # (written with two spaces, but the retro-font cleanup collapses double spaces)
    assert texts("upnext")["u1.txt"] == "NEXT 8:01 AM"
    assert [texts("upnext")["u%d.txt" % i] for i in (2, 3)] == ["The Next Show With A", "Rather Long Title Indeed"]


def test_card_cmd_skips_music_that_has_ended(app, tmp_path):
    s = streamer(app)
    cmd = s.card_cmd(str(tmp_path), 5.0, 4.0, 0, "#000000", [], [],
                     [("https://a.example.com/1.mp3", 0, 0, 4.02, 0.3), ("https://a.example.com/2.mp3", 0, 0, 9, 0.3)])
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "-i"][2:] == ["https://a.example.com/2.mp3"]
    graph = arg(cmd, "-filter_complex")
    assert "amix=inputs=2:duration=first:normalize=0[aout]" in graph
    assert "setpts=PTS+4.000/TB" in graph


def test_segment_cmd_kinds(app, tmp_path, monkeypatch):
    ver = types.SimpleNamespace(items=[{"id": "tape-1", "mp4": "a.mp4", "inS": 30},
                                       {"id": "yt0000000001", "youtube": True}])
    cat = FakeCatalog([{"id": "tc", "name": "TEST CAST", "dial": 7}])
    cat.item_url = lambda it: "https://archive.org/download/%s/%s" % (it["id"], it["mp4"])
    s = streamer(app, catalog=cat)
    s.subs_state["on"] = True
    monkeypatch.setattr(s, "youtube_urls", lambda vid: ["https://v.example.com/v", "https://v.example.com/a"])
    tape = s.segment_cmd("tc", ver, {"type": "video", "videoIndex": 0, "dur": 600000}, 1000, 11000, 590, 0, str(tmp_path))
    assert arg(tape, "-ss") == "40.000"                 # 30 s into the file + 10 s into the entry
    assert "-filter_complex" in tape and (tmp_path / "logo.png").exists()
    assert not app.has_subs(tape)                       # no "file" on the item: no subtitle lookup
    yt = s.segment_cmd("tc", ver, {"type": "video", "videoIndex": 1, "dur": 60000}, 0, 0, 60, 0, str(tmp_path))
    assert [yt[i + 1] for i, a in enumerate(yt) if a == "-i"] == [
        "https://v.example.com/v", "https://v.example.com/a", str(tmp_path / "logo.png")]
    ad = s.segment_cmd("tc", ver, {"type": "ad", "dur": 60000, "slice": {"tape": "reel", "file": "r.mp4",
                                                                         "inMs": 90000, "gainDb": 2}},
                       0, 5000, 55, 0, str(tmp_path))
    assert arg(ad, "-ss") == "95.000" and app.has_subs(ad)
    assert "volume=2.0dB" in arg(ad, "-af")
    assert s.describe(ver, {"type": "ad", "slice": {"year": "1985"}}) == "commercial (1985)"
    assert s.describe(ver, {"type": "bump-break", "half": "open"}) == "bump break (open)"


def test_remux_command(app, monkeypatch):
    """The per-channel remux that every viewer shares."""
    started = []

    class FakeProc:
        def __init__(self, cmd, **kw):
            started.append(cmd)
            self.stdout = types.SimpleNamespace(read=lambda n: b"")
            self.stdin = None

        def kill(self):
            pass
    monkeypatch.setattr(app.subprocess, "Popen", FakeProc)
    fake = types.SimpleNamespace(ffmpeg="ffmpeg", _run_channel=lambda cid, sink, stop: None)
    live = app._LiveChannel(fake, "tc")
    live.stop.wait(5)
    assert started == [["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-probesize", "200000",
                        "-analyzeduration", "500000", "-f", "mpegts", "-i", "pipe:0", "-map", "0", "-c", "copy",
                        "-mpegts_flags", "+resend_headers", "-pat_period", "0.5", "-f", "mpegts", "pipe:1"]]


# -- yt-dlp stream lookup (subprocess stubbed) -----------------------------------------

def test_youtube_urls(app, monkeypatch, clock):
    calls = []
    expire = int(clock.time()) + 6 * 3600

    def run(cmd, **kw):
        calls.append(cmd)
        if "youtube:player_client=tv_simply" in cmd:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="ERROR: nope")
        info = {"requested_formats": [
            {"url": "https://r1.googlevideo.com/v?expire=%d&x=1" % expire, "http_headers": {"User-Agent": "UA"}},
            {"url": "https://r1.googlevideo.com/a?expire=%d" % expire}]}
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(info), stderr="")
    monkeypatch.setattr(app.subprocess, "run", run)
    monkeypatch.setattr(app.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)
    s = streamer(app)
    urls = s.youtube_urls("abcdefghijk")
    assert len(urls) == 2 and len(calls) == 2
    assert calls[0][:4] == ["python3", "-m", "yt_dlp", "--no-warnings"]
    assert arg(calls[0], "-f") == "bv*[height<=480][vcodec^=avc1]+ba[ext=m4a]/b[height<=480]/b"
    assert arg(calls[0], "--js-runtimes") == "node"
    assert calls[1][-1] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert s._yt["abcdefghijk"][0] == expire - 1800          # reused until half an hour before they expire
    assert s._url_headers[urls[0]] == {"User-Agent": "UA"}
    assert s.youtube_urls("abcdefghijk") == urls and len(calls) == 2
    s.forget_youtube_urls([urls[1]])
    assert "abcdefghijk" not in s._yt and not s._url_headers


def test_youtube_urls_error(app, monkeypatch):
    monkeypatch.setattr(app.subprocess, "run",
                        lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="x\nERROR: Sign in"))
    monkeypatch.setattr(app.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="yt-dlp: ERROR: Sign in"):
        streamer(app).youtube_urls("abcdefghijk")


# -- with the real ffmpeg (skipped when it isn't installed) -----------------------------------

@pytest.mark.ffmpeg
def test_ffmpeg_filter_check(app, ffmpeg_bin, monkeypatch):
    monkeypatch.setattr(app, "subprocess", subprocess)
    assert app.ffmpeg_has_filter(ffmpeg_bin, "scale")
    assert not app.ffmpeg_has_filter(ffmpeg_bin, "no_such_filter")
    assert not app.ffmpeg_has_filter("/nonexistent/ffmpeg", "scale")


@pytest.mark.ffmpeg
def test_ffmpeg_runs_the_standby_command(app, ffmpeg_bin, monkeypatch):
    """Colour bars for half a second: the output must be an MPEG-TS stream (0x47 sync byte every 188 bytes)."""
    s = app.Streamer(FakeCatalog(), ffmpeg_bin, "ffprobe", 160, 120, "ultrafast", 300, (None, None, None))
    cmd = s.standby_cmd(0.5, 0.0)
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    data = r.stdout
    assert len(data) > 188 * 10 and len(data) % 188 == 0
    assert all(data[i] == 0x47 for i in range(0, len(data), 188))


@pytest.mark.ffmpeg
def test_ffmpeg_runs_the_static_card(app, ffmpeg_bin, monkeypatch, tmp_path):
    """The tune-in snow with its on-screen text, drawn with the bundled retro font."""
    monkeypatch.setattr(app, "subprocess", subprocess)
    if not app.ffmpeg_has_filter(ffmpeg_bin, "drawtext"):
        pytest.skip("this ffmpeg has no drawtext filter")
    font = str(ROOT / "star4000.ttf")
    s = app.Streamer(FakeCatalog(), ffmpeg_bin, "ffprobe", 160, 120, "ultrafast", 300, (font, font, None),
                     vhs_cards=False)
    cmd = s.static_cmd({"id": "tc", "name": "Test", "dial": 7}, 0.5, str(tmp_path))
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    assert r.stdout[:1] == b"\x47"
