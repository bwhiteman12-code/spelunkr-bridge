"""Small pure helpers: text wrapping and cleanup, URLs, subtitles, logos, credits, timings."""
import struct
import zlib

import pytest


# -- text --------------------------------------------------------------------------------

@pytest.mark.parametrize("text, width, lines", [
    ("", 10, []),
    ("   ", 10, []),
    ("short", 10, ["short"]),
    ("one two three four five six", 12, ["one two", "three four", "five six"]),
    ("the quick brown fox jumps", 20, ["the quick brown", "fox jumps"]),         # balanced, not greedy
    ("supercalifragilistic word", 8, ["supercalifragilistic", "word"]),          # long words aren't split
])
def test_wrap_text(app, text, width, lines):
    assert app.wrap_text(text, width) == lines


def test_clean_description(app):
    text = ("Mike and Jay watch a movie.\nIt's bad.\nSubscribe: https://example.com\n\nSecond paragraph.")
    assert app.Catalog._clean_description(text) == "Mike and Jay watch a movie. It's bad."
    assert app.Catalog._clean_description("\n\nFollow us on Twitter\nOnly this.") == "Only this."
    assert app.Catalog._clean_description(None) == ""
    long = app.Catalog._clean_description("x" * 700)
    assert len(long) == 600 and long.endswith("...")


@pytest.mark.parametrize("msg, permanent", [
    ("Sign in to confirm your age. This video may be inappropriate for some users.", True),
    ("Video unavailable", True),
    ("Private video. Sign in if you've been granted access", True),
    ("This video is only available to Members-only content", True),
    ("Sign in to confirm you're not a bot", False),
    ("HTTP Error 403: Forbidden", False),
    (None, False),
])
def test_is_permanent_yt_error(app, msg, permanent):
    assert app.is_permanent_yt_error(msg) is permanent


def test_needs_plain_font(app):
    assert not app.needs_plain_font("Hello — café ♫")
    assert app.needs_plain_font("こんにちは")


def test_slide_timing(app):
    assert app.slide_ms("") == 2500                      # minimum
    assert app.slide_ms("x" * 40) == 1500 + 40 * 55
    assert app.slide_dur({"text": "x" * 40, "_ms": 9000}) == 9000
    assert app.slides_ms([{"text": "a"}, {"text": "x" * 40}]) == 2500 + 3700


def test_stretch_bumps(app):
    bumps = [{"id": "a", "slides": [{"text": "short"}, {"text": "x" * 40}]},
             {"id": "long", "slides": [{"text": "x" * 400}]}, {"id": "empty"}]
    out = app.stretch_bumps(bumps, 20_000)
    a = out[0]["slides"]
    assert [s["_ms"] for s in a] == [7258, 10742]
    assert sum(s["_ms"] for s in a) == 20_000 - app.TAIL_MS - app.PAUSE_MS
    assert "_ms" not in out[1]["slides"][0]              # already long enough
    assert out[2]["slides"] == []
    assert "_ms" not in bumps[0]["slides"][0]            # input untouched


def test_bump_timeline(app):
    e = {"half": None, "channelBump": {"slides": [{"text": "a"}, {"text": "b"}]},
         "platformBump": {"slides": [{"text": "c"}]}}
    tl = app.bump_timeline(e)
    assert tl["intro_end"] == 3.5
    assert tl["entries"] == [("channel", "a", 3.5, 7.0), ("channel", "b", 7.0, 9.5),
                             ("platform", "c", 10.8, 14.3)]
    assert (tl["channel_end"], tl["gap_start"], tl["platform_start"], tl["total"]) == (9.5, 10.5, 10.8, 15.3)
    full = app.full_break_ms(e["channelBump"], e["platformBump"])
    assert round(tl["total"] * 1000) == full
    close = app.bump_timeline(dict(e, half="close"))
    assert close["intro_end"] == 0 and close["entries"][0] == ("platform", "c", 0.0, 3.5)
    opened = app.bump_timeline(dict(e, half="open"))
    assert [x[0] for x in opened["entries"]] == ["channel", "channel"] and opened["total"] == 10.5


@pytest.mark.parametrize("track, lines", [
    (None, None),
    ({"title": "Song"}, None),
    ({"title": "Song", "artist": "Band"}, ['♫ MUSIC: "Song" — Band']),
    ({"artist": "Band", "license": "pd"}, ['♫ MUSIC: "Untitled" — Band · Public Domain']),
    ({"title": "S", "artist": "B", "license": "cc0"}, ['♫ MUSIC: "S" — B · CC0']),
    ({"title": "S", "artist": "B", "license": "by-sa"}, ['♫ MUSIC: "S" — B · CC BY-SA 4.0 · Clip used']),
    ({"title": "S", "artist": "B", "license": "by", "license_version": "3.0", "source": "example.com"},
     ['♫ MUSIC: "S" — B', "example.com · CC BY 3.0 · Clip used"]),
])
def test_attribution(app, track, lines):
    assert app.attribution(track) == lines


# -- urls and ffmpeg quoting ------------------------------------------------------------------

def test_archive_url(app):
    assert app.archive_url("my_tape", "Ep 1 (1985) [VHS]!.mp4") == \
        "https://archive.org/download/my_tape/Ep%201%20(1985)%20%5BVHS%5D!.mp4"


def test_ff_helpers(app):
    assert app.ff_path("C:\\Fonts\\it's.ttf") == "'C\\:/Fonts/it\\'s.ttf'"
    assert app.ff_color("#3fa34d") == "0x3fa34d" and app.ff_color(None) == "black" and app.ff_color("red") == "black"
    assert app.has_subs(["-vf", "scale=1:1,ass=filename='x'"]) and not app.has_subs(["-vf", "scale=1:1"])
    assert app.tvg_id("suplex") == "spelunkr.suplex"


def test_find_tool(app, monkeypatch):
    monkeypatch.setenv("FFMPEG", "/opt/ff/ffmpeg")
    assert app.find_tool("ffmpeg") == "/opt/ff/ffmpeg"
    monkeypatch.delenv("FFPROBE", raising=False)
    monkeypatch.setattr(app.shutil, "which", lambda name: None)
    assert app.find_tool("ffprobe") == "ffprobe"


def test_as_list(app):
    assert app._as_list(None) == [] and app._as_list("") == []
    assert app._as_list("A, B ,,C") == ["A", "B", "C"]
    assert app._as_list(["A", 2]) == ["A", "2"]


# -- subtitles ----------------------------------------------------------------------------

def test_subtitle_key(app):
    assert app.subtitle_key(None, "x.mp4") is None
    assert app.subtitle_key("tape", None) == "tape"
    assert app.subtitle_key("tape", "Ep. 1 (Part A).mp4") == "tape/Ep-1-Part-A"


def test_parse_cues(app):
    data = {"format": 1, "cues": [
        {"t0": 5000, "t1": 6000, "kind": "line", "en": "Second"},
        {"t0": 1000, "t1": 2000, "kind": "line", "en": "First", "spans": [{"at": 0, "color": "#ff0000"}]},
        {"t0": 3000, "t1": 4000, "kind": "mark"},
        {"t0": 0, "t1": 0, "kind": "line", "en": "zero length"},
        {"t0": 0, "t1": 1, "kind": "line", "en": "x" * 85},
        {"t0": 0, "t1": 1, "kind": "song", "en": "unknown kind"},
        {"t0": 0, "t1": 1, "kind": "line", "en": "bad spans", "spans": [{"at": 1, "color": "#ff0000"}]},
        "junk",
    ]}
    cues = app.parse_cues(data)
    assert [(c["t0"], c["en"], "spans" in c) for c in cues] == [
        (0, "bad spans", False), (1000, "First", True), (3000, "[…]", False), (5000, "Second", False)]
    assert app.parse_cues({"format": 2, "cues": []}) is None
    assert app.parse_cues([]) is None


def test_build_ass(app):
    cues = [{"t0": 1000, "t1": 9000, "kind": "line", "en": "Hello {world} \\ there"},
            {"t0": 4000, "t1": 6000, "kind": "beat", "en": "[music] — ok…"},
            {"t0": 7000, "t1": 8000, "kind": "line", "en": "Two colours",
             "spans": [{"at": 0, "color": "#000010"}, {"at": 4, "color": "#33ccff"}]},
            {"t0": 60000, "t1": 61000, "kind": "line", "en": "later"}]
    ass = app.build_ass(cues, 2000, 10000, 640, 480, "DejaVu Sans", retro=True, inset=0.05)
    lines = ass.splitlines()
    assert "PlayResX: 640" in lines and "PlayResY: 480" in lines
    assert lines[lines.index("[V4+ Styles]") + 2] == (
        "Style: Default,DejaVu Sans,22,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,3,3,0,2,"
        "64,64,53,1")
    assert [l for l in lines if l.startswith("Dialogue:")] == [
        # one caption at a time: the first is cut where the next starts; times are from the clip's start
        "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Hello (world) / there",
        "Dialogue: 0,0:00:02.00,0:00:04.00,Default,,0,0,0,,{\\c&H40d7ff&\\i1}[music] - ok...",
        "Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,{\\c&Hffffff&}Two {\\c&Hffcc33&}colours",
    ]
    assert app.build_ass(cues, 100000, 5000, 640, 480, "Sans") is None


def test_ass_font_name(app):
    assert app.ass_font_name("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf") == "DejaVu Sans"
    assert app.ass_font_name("C:/Windows/Fonts/arialbd.ttf") == "Arial"
    assert app.ass_font_name(None) == "Sans"


# -- logos ---------------------------------------------------------------------------------

def test_logo_palette(app):
    pal = app.logo_palette("#3FA34D")
    assert pal["c"] == "#3fa34d" and pal["d"] == "#206238" and pal["l"] == "#8cda8a"
    assert app.logo_palette("not a colour")["c"] == "#666666"
    assert app._hsv_to_hex(*app._hex_to_hsv("#123456")) == "#123456"


def _png_info(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    return w, h


def _png_pixels(data):
    """The decompressed IDAT bytes (compressed bytes can differ between zlib builds; the pixels can't)."""
    i = data.index(b"IDAT")
    n = struct.unpack(">I", data[i - 4:i])[0]
    return zlib.decompress(data[i + 4:i + 4 + n])


def test_render_logo(app):
    chan = {"id": "x", "color": "#ff8800",
            "logomark": {"type": "pixel", "rows": ["..cc", ".dZz", "lpgk", "ccc."],
                         "palette": {"Z": "#00ff00", "zz": "#000000", "z": "nope"}}}
    png = app.render_logo(chan, scale=2, pad=1)
    assert _png_info(png) == (12, 12)
    raw = _png_pixels(png)
    assert len(raw) == 12 * (1 + 12 * 4)                  # RGBA rows, each with a filter byte
    assert zlib.crc32(raw) == 1975136773
    row = 1 + 12 * 4
    pixel = lambda x, y: raw[y * row + 1 + x * 4: y * row + 1 + x * 4 + 4]
    assert pixel(0, 0) == b"\x00\x00\x00\x00"            # padding is transparent
    assert pixel(6, 2) == bytes.fromhex("ff8800ff")       # "c" is the channel colour
    assert pixel(4, 4) == bytes.fromhex("992e00ff")       # "d": a darker shade of the channel colour
    assert pixel(6, 4) == bytes.fromhex("00ff00ff")       # "Z" from the channel's own palette
    assert pixel(8, 4) == bytes.fromhex("e8eaf0ff")       # unknown letter "z": the "p" colour
    plain = app.render_logo({"id": "y"})                  # no logomark: a solid square
    assert _png_info(plain) == ((32 + 4) * 8, (32 + 4) * 8)
    assert app.render_logo({"id": "y"}) == plain
