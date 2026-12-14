"""Custom channels from channels.json: YouTube playlists -> programs -> airing order -> versions."""
import json
import types

import pytest

from conftest import FROZEN_MS, ROOT, yt

MIN = 60_000
PL = "https://www.youtube.com/playlist?list=PL%s"


def catalog(app, **kw):
    cat = app.Catalog(**kw)
    cat.fetch_descriptions = False
    return cat


def ids(items):
    return [it["id"] for it in items]


def channel(playlist=None, **youtube):
    yt_cfg = dict(youtube)
    if playlist:
        yt_cfg["playlist"] = playlist
    return {"id": "mych", "name": "MY CHANNEL", "dial": 400, "youtube": yt_cfg}


def vid(n):
    return "v%010d" % n          # 11 characters, like a YouTube id


# -- grouping multi-part uploads --------------------------------------------------

def test_programs_groups_consecutive_parts(app):
    items = [yt("a", 10, "Big Movie Part 1 of 3"), yt("b", 10, "Big Movie (Part 2)"),
             yt("c", 10, "big movie - part 3/3"), yt("d", 10, "Something Else"),
             yt("e", 10, "Big Movie: Part 4"), yt("f", 10, "Departure 2"), yt("g", 10, "Departure 3")]
    progs = app.Catalog._programs(items)
    assert [(p["key"], p["title"], ids(p["items"])) for p in progs] == [
        ("big movie", "Big Movie", ["a", "b", "c"]),
        (None, "Something Else", ["d"]),
        ("big movie", "Big Movie", ["e"]),          # not consecutive: a program of its own
        (None, "Departure 2", ["f"]),               # "part" inside a word isn't a part number
        (None, "Departure 3", ["g"]),
    ]


def test_youtube_items_marks_multi_part_programs(app, playlists):
    playlists[PL % 1] = [yt("p1", 30, "Review Part 1"), yt("p2", 30, "Review Part 2"), yt("s", 20, "Single")]
    items = catalog(app)._youtube_items(channel(PL % 1))
    assert ids(items) == ["p1", "p2", "s"]
    p1, p2, s = items
    assert p1["cont"] is True and "cont" not in p2 and "cont" not in s
    assert p1["prog"] == p2["prog"] == "p1" and s["prog"] == "s"
    assert p1["progTitle"] == p2["progTitle"] == "Review" and "progTitle" not in s
    assert {it["show"] for it in items} == {"MY CHANNEL"}


# -- order --------------------------------------------------------------------------

def test_default_order_is_playlist_order(app, playlists):
    playlists[PL % 1] = [yt(x, 20) for x in "abc"]
    assert ids(catalog(app)._youtube_items(channel(PL % 1))) == ["a", "b", "c"]


def test_oldest_first_reverses_programs_but_keeps_parts_in_order(app, playlists):
    playlists[PL % 1] = [yt("new", 20), yt("m1", 20, "Mid Part 1"), yt("m2", 20, "Mid Part 2"), yt("old", 20)]
    got = catalog(app)._youtube_items(channel(PL % 1, order="oldest-first"))
    assert ids(got) == ["old", "m1", "m2", "new"]


def test_order_per_show_and_per_playlist(app, playlists):
    playlists[PL % 1] = [yt("a2", 20), yt("a1", 20)]
    playlists[PL % 2] = [yt("b1", 20), yt("b2", 20)]
    ch = channel(shows=[{"name": "S", "order": "oldest-first",
                         "playlists": [PL % 1, {"url": PL % 2, "order": "playlist"}]}])
    assert ids(catalog(app)._youtube_items(ch)) == ["a1", "a2", "b1", "b2"]


# -- several shows: spread through the rotation ---------------------------------------

def test_shows_are_spread_evenly(app, playlists):
    playlists[PL % 1] = [yt("a%d" % i, 20) for i in range(4)]
    playlists[PL % 2] = [yt("b%d" % i, 20) for i in range(2)]
    ch = channel(shows=[{"name": "A", "playlists": [PL % 1]}, {"name": "B", "playlists": [PL % 2]}])
    got = catalog(app)._youtube_items(ch)
    # program k of n sits at (k + 0.5) / n: A at 1/8, 3/8, 5/8, 7/8 and B at 1/4, 3/4
    assert ids(got) == ["a0", "b0", "a1", "a2", "b1", "a3"]
    assert [it["show"] for it in got] == ["A", "B", "A", "A", "B", "A"]


def test_stagger_gives_each_show_its_own_offset(app, playlists):
    for n in range(1, 5):
        playlists[PL % n] = [yt("s%d" % n, 30)]
    ch = channel(stagger=True, shows=[{"name": "Show %d" % n, "playlists": [PL % n]} for n in range(1, 5)])
    # one program each: without stagger they would all sit at 0.5 and keep config order
    assert ids(catalog(app)._youtube_items(ch)) == ["s3", "s4", "s2", "s1"]


def test_unique_airs_each_video_once_under_its_most_specific_show(app, playlists):
    playlists[PL % 1] = [yt("x", 5), yt("y", 5), yt("z", 30)]     # big catch-all playlist, 40 minutes
    playlists[PL % 2] = [yt("x", 5), yt("y", 5), yt("w", 5)]       # themed, 15 minutes
    playlists[PL % 3] = [yt("z", 30)]                               # 30 minutes, just z
    playlists[PL % 4] = [yt("y", 5)]                                # 5 minutes: below min_show_minutes
    shows = [{"name": n, "playlists": [PL % i]} for i, n in enumerate(["All", "Themed", "Z", "Tiny"], 1)]
    got = catalog(app)._youtube_items(channel(unique=True, shows=shows))
    assert sorted(ids(got)) == ["w", "x", "y", "z"]
    where = {it["id"]: it["show"] for it in got}
    assert where == {"x": "Themed", "y": "Themed", "w": "Themed", "z": "Z"}


def test_unique_min_show_minutes(app, playlists):
    playlists[PL % 1] = [yt("x", 5), yt("z", 30)]
    playlists[PL % 2] = [yt("x", 5)]
    shows = [{"name": "All", "playlists": [PL % 1]}, {"name": "Short", "playlists": [PL % 2]}]
    got = catalog(app)._youtube_items(channel(unique=True, min_show_minutes=4, shows=shows))
    assert {it["id"]: it["show"] for it in got} == {"x": "Short", "z": "All"}


def test_block_minutes_runs_clips_together(app, playlists):
    playlists[PL % 1] = [yt("c%d" % i, 7, "Clip %d" % i) for i in range(10)]      # 70 minutes of clips
    ch = channel(block_minutes=30, shows=[{"name": "Clips", "playlists": [PL % 1]}])
    got = catalog(app)._youtube_items(ch)
    progs = {}
    for it in got:
        progs.setdefault(it["prog"], []).append(it)
    # blocks close at 85% of 30 min (4 clips = 28 min); the 2-clip leftover (14 min) is 40%+, so it stands alone
    assert [ids(p) for p in progs.values()] == [["c0", "c1", "c2", "c3"], ["c4", "c5", "c6", "c7"], ["c8", "c9"]]
    first = progs["c0"]
    assert all(it["progTitle"] == "Clips" for it in first)
    assert first[0]["progDesc"] == "On the tape: Clip 0 / Clip 1 / Clip 2 / Clip 3"
    assert [it.get("cont", False) for it in first] == [True, True, True, False]


def test_blocks_short_leftover_joins_the_previous_block(app):
    progs = [{"title": "C%d" % i, "items": [yt("c%d" % i, 9)]} for i in range(4)]     # 36 minutes
    out = app.Catalog._blocks(progs, 30 * 60, "Show")
    assert [ids(b["items"]) for b in out] == [["c0", "c1", "c2", "c3"]]
    assert out[0]["title"] == "Show" and out[0]["desc"] == "On the tape: C0 / C1 / C2 / C3"


def test_title_strip(app, playlists):
    playlists[PL % 1] = [yt("a", 5, "Funny Clip // EVERYTHING IS TERRIBLE!"), yt("b", 5, "// EVERYTHING IS TERRIBLE!")]
    got = catalog(app)._youtube_items(channel(PL % 1, title_strip=r"\s*/{2,}\s*EVERYTHING IS TERRIBLE!*\s*$"))
    assert [it["title"] for it in got] == ["Funny Clip", "// EVERYTHING IS TERRIBLE!"]   # never strips to empty


def test_skip_list_and_unplayable_videos_are_left_out(app, playlists, cache_dir):
    playlists[PL % 1] = [yt(vid(i), 10) for i in range(6)]
    (cache_dir / "custom__unplayable.json").write_text(json.dumps({vid(5): "age-restricted"}))
    skip = [vid(0), "https://www.youtube.com/watch?v=%s&t=5" % vid(1), "https://youtu.be/%s" % vid(2),
            "https://www.youtube.com/shorts/%s/" % vid(3), "not a video"]
    got = catalog(app)._youtube_items(channel(PL % 1, skip=skip))
    assert ids(got) == [vid(4)]


def test_a_broken_playlist_fails_a_single_show_channel(app, playlists):
    with pytest.raises(RuntimeError):
        catalog(app)._youtube_items(channel(PL % 404))


def test_a_broken_playlist_is_skipped_in_a_multi_show_channel(app, playlists, caplog):
    playlists[PL % 1] = [yt("a", 20)]
    ch = channel(shows=[{"name": "A", "playlists": [PL % 1]}, {"name": "B", "playlists": [PL % 404]}])
    assert ids(catalog(app)._youtube_items(ch)) == ["a"]
    assert "skipping" in caplog.text


@pytest.mark.xfail(strict=True, reason="known bug: _youtube_items writes show/prog/cont onto the dicts the "
                   "playlist cache hands out, so two shows reading the same playlist both get the last show's name")
def test_youtube_items_does_not_mutate_cached_playlists_across_shows(app, playlists):
    playlists.shared = True          # like Catalog._playlist's in-memory cache: the same dicts every call
    playlists[PL % 1] = [yt("a", 20), yt("b", 20)]
    ch = channel(shows=[{"name": "A", "playlists": [PL % 1]}, {"name": "B", "playlists": [PL % 1]}])
    got = catalog(app)._youtube_items(ch)
    assert ids(got) == ["a", "a", "b", "b"]
    assert [it["show"] for it in got] == ["A", "B", "A", "B"]      # today: all "B"


@pytest.mark.xfail(strict=True, reason="known bug, same cause: a part keeps 'cont' from an earlier refresh "
                   "after the part that followed it is dropped, so no break follows it")
def test_youtube_items_stale_cont_flag_after_a_part_is_dropped(app, playlists):
    playlists.shared = True
    playlists[PL % 1] = [yt(vid(1), 20, "Show Part 1"), yt(vid(2), 20, "Show Part 2"), yt(vid(3), 20, "Other")]
    cat = catalog(app)
    assert cat._youtube_items(channel(PL % 1))[0]["cont"] is True
    cat._unplayable = {vid(2): "removed"}
    first = cat._youtube_items(channel(PL % 1))[0]
    assert first["id"] == vid(1)
    assert "cont" not in first


# -- reading a playlist with yt-dlp (subprocess stubbed) --------------------------------

def ytdlp_result(entries, code=0, stderr=""):
    return types.SimpleNamespace(returncode=code, stdout=json.dumps({"entries": entries}), stderr=stderr)


def test_playlist_reads_ytdlp_output(app, monkeypatch, cache_dir, clock):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return ytdlp_result([
            {"id": vid(1), "duration": 61.7, "title": "One", "timestamp": 500000000},
            {"id": vid(2), "duration": None, "title": "Live"},
            {"id": vid(3), "duration": 100, "title": "[Private video]"},
            {"id": vid(4), "duration": 100, "title": "[Deleted video]"},
            {"id": None, "duration": 5, "title": "x"},
            {"id": vid(5), "duration": 120},
        ])
    monkeypatch.setattr(app.subprocess, "run", run)
    cat = catalog(app)
    url = PL % "AbC_d-1&si=x"
    items = cat._playlist("mych", url)
    assert calls == [["python3", "-m", "yt_dlp", "--flat-playlist", "-J", "--no-warnings", url]]
    assert items == [{"id": vid(1), "duration": 61, "title": "One", "youtube": True, "year": "1985"},
                     {"id": vid(5), "duration": 120, "title": "", "youtube": True}]
    saved = cache_dir / "custom__mych__PLAbC_d-1six.json"      # the list id, unsafe characters dropped
    assert json.loads(saved.read_text()) == items
    # read again within 6 hours: no new yt-dlp call
    clock.advance(5 * 3600_000)
    assert cat._playlist("mych", url) is items and len(calls) == 1
    clock.advance(2 * 3600_000)
    cat._playlist("mych", url)
    assert len(calls) == 2


def test_playlist_falls_back_to_the_saved_copy(app, monkeypatch, cache_dir, caplog):
    url = PL % "Saved"
    (cache_dir / "custom__mych__PLSaved.json").write_text(json.dumps([yt("a", 5)]))
    monkeypatch.setattr(app.subprocess, "run", lambda cmd, **kw: ytdlp_result([], code=1, stderr="ERROR: boom"))
    assert ids(catalog(app)._playlist("mych", url)) == ["a"]
    assert "using the saved copy" in caplog.text


def test_playlist_without_a_saved_copy_raises(app, monkeypatch):
    monkeypatch.setattr(app.subprocess, "run", lambda cmd, **kw: ytdlp_result([], code=1, stderr="x\nERROR: boom"))
    with pytest.raises(RuntimeError) as e:
        catalog(app)._playlist("mych", PL % "Nope")
    # (the message is the last stderr line, but wrapped in a list: "['ERROR: boom']")
    assert "ERROR: boom" in str(e.value)


def test_empty_playlist_is_an_error(app, monkeypatch):
    monkeypatch.setattr(app.subprocess, "run", lambda cmd, **kw: ytdlp_result([]))
    with pytest.raises(RuntimeError, match="empty"):
        catalog(app)._playlist("mych", PL % "Empty")


# -- versions: a changed playlist takes over at the next show ----------------------------

CH = {"id": "mych", "name": "MY CHANNEL", "dial": 400, "youtube": {"playlist": PL % 1},
      "bumps": [{"id": "b1", "slides": [{"text": "hi"}]}, {"id": "b2", "slides": [{"text": "there"}]}],
      "network_bumps": [{"id": "n1", "slides": [{"text": "network"}]}]}


def lineup(n, minutes=25, start=0):
    return [yt(vid(i), minutes) for i in range(start, start + n)]


def state(cache_dir):
    return json.loads((cache_dir / "custom__mych__versions.json").read_text())


def test_first_version_starts_now(app, cache_dir, tmp_path, clock):
    clock.ms = FROZEN_MS + 789               # rounded down to the second
    vl = catalog(app)._custom_versions(CH, lineup(4), str(tmp_path))
    assert [(v.v, v.epoch, v.effective, v.start_index) for v in vl] == [(1, FROZEN_MS, FROZEN_MS, 0)]
    assert vl[0].engine == 5 and vl[0].bumps is not None
    assert [v["v"] for v in state(cache_dir)["versions"]] == [1]


def test_unchanged_playlist_reuses_the_version(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    first = cat._custom_versions(CH, lineup(4), str(tmp_path))
    before = (cache_dir / "custom__mych__versions.json").stat().st_mtime_ns
    clock.advance(3 * 3600_000)
    again = cat._custom_versions(CH, lineup(4), str(tmp_path))
    assert again[0] is first[0]
    assert (cache_dir / "custom__mych__versions.json").stat().st_mtime_ns == before
    # a new Catalog (a restart) rebuilds the same schedule from the saved state
    restarted = catalog(app)._custom_versions(CH, lineup(4), str(tmp_path))
    assert (restarted[0].v, restarted[0].epoch) == (1, FROZEN_MS)


def test_changed_playlist_takes_over_at_the_next_show(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    old = cat._custom_versions(CH, lineup(4), str(tmp_path))[0]
    clock.advance(37 * MIN)
    now = clock.ms
    new_items = lineup(5)                           # a new episode at the end
    vl = cat._custom_versions(CH, new_items, str(tmp_path))
    assert [v.v for v in vl] == [1, 2]
    v2 = vl[1]
    assert v2.epoch == v2.effective >= now + 10 * MIN
    # it starts exactly where a show starts in the old lineup, with that same show
    e, start = old.locate(v2.epoch)
    assert e["type"] == "video" and start == v2.epoch
    assert new_items[v2.start_index]["id"] == old.items[e["videoIndex"]]["id"]
    # golden: 25-minute episodes plus a break each; first show start after now + 10 minutes
    assert (v2.epoch - FROZEN_MS, v2.start_index) == (3_025_600, 2)


def test_pending_version_is_replaced_and_numbers_never_reused(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    cat._custom_versions(CH, lineup(4), str(tmp_path))
    clock.advance(30 * MIN)
    cat._custom_versions(CH, lineup(5), str(tmp_path))          # v2, takes over in 10+ minutes
    clock.advance(1 * MIN)
    vl = cat._custom_versions(CH, lineup(6), str(tmp_path))     # changed again before v2 started
    assert [v.v for v in vl] == [1, 3]
    assert state(cache_dir)["last_v"] == 3


def test_reverting_before_takeover_drops_the_pending_version(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    cat._custom_versions(CH, lineup(4), str(tmp_path))
    clock.advance(30 * MIN)
    cat._custom_versions(CH, lineup(5), str(tmp_path))
    clock.advance(1 * MIN)
    vl = cat._custom_versions(CH, lineup(4), str(tmp_path))
    assert [v.v for v in vl] == [1]


def test_only_the_last_three_versions_are_kept(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    for n in range(4, 9):
        cat._custom_versions(CH, lineup(n), str(tmp_path))
        clock.advance(6 * 3600_000)                 # each change has taken over before the next
    assert [v["v"] for v in state(cache_dir)["versions"]] == [3, 4, 5]
    assert state(cache_dir)["last_v"] == 5


def test_dropping_what_is_on_now_switches_in_30_seconds(app, cache_dir, tmp_path, clock):
    cat = catalog(app)
    old = cat._custom_versions(CH, lineup(4), str(tmp_path))[0]
    clock.advance(5 * MIN)                              # vid(0) is on
    e, _ = old.locate(clock.ms)
    assert old.items[e["videoIndex"]]["id"] == vid(0)
    vl = cat._custom_versions(CH, lineup(3, start=1), str(tmp_path))
    v2 = vl[-1]
    assert v2.epoch == clock.ms + 30_000
    assert v2.items[v2.start_index]["id"] == vid(1)     # the next one that's still there


def test_channel_settings_reach_the_version(app, tmp_path):
    (tmp_path / "song.mp3").write_bytes(b"")
    ch = dict(CH, card_seconds=20, music=[{"file": "song.mp3", "artist": "X"}, {"file": "/abs/other.mp3"}])
    ver = catalog(app)._custom_versions(ch, lineup(3), str(tmp_path))[0]
    # cards are stretched to about 20 seconds each, fade and pause included
    for b in ver.bumps["channel"] + ver.bumps["platform"]:
        assert app.slides_ms(b["slides"]) + app.TAIL_MS + app.PAUSE_MS == 20_000
    # music files resolve next to channels.json; absolute paths are kept
    assert [t["file"] for t in ver.bumps["channelAudio"]] == [str(tmp_path / "song.mp3"), "/abs/other.mp3"]


def test_versions_and_entry_at_across_a_takeover(app, tmp_path, clock):
    cat = catalog(app)
    cat._custom_versions(CH, lineup(4), str(tmp_path))
    clock.advance(37 * MIN)
    vl = cat._custom_versions(CH, lineup(5), str(tmp_path))
    cat.channels, cat.versions = [{"id": "mych", "name": "MY CHANNEL"}], {"mych": vl}
    takeover = vl[1].effective
    ver, e, start, end = cat.entry_at("mych", takeover - 1)
    assert ver.v == 1 and end == takeover
    ver, e, start, end = cat.entry_at("mych", takeover)
    assert ver.v == 2 and start == takeover


# -- SponsorBlock segment breaks -----------------------------------------------------

def test_split_at_marks(app, monkeypatch):
    marks = {vid(1): {"t": 0, "at": [60, 400, 500, 900, 1300.5]}, vid(2): {"t": 0, "at": []}}
    monkeypatch.setattr(app.Catalog, "_break_marks", lambda self, cid, items: marks)
    items = [yt(vid(1), 25), yt(vid(2), 10), yt(vid(3), 10)]
    out = catalog(app)._split_at_marks("mych", items)
    # cuts need 2+ minutes in, 3+ minutes before the end (1500 s) and 5+ minutes apart:
    # 60 is too early, 500 too close to 400, 1300.5 is truncated to 1300
    assert [(it["id"], it["duration"], it.get("inS"), it.get("cont")) for it in out] == [
        (vid(1), 400, None, True), (vid(1), 500, 400, True), (vid(1), 400, 900, True), (vid(1), 200, 1300, None),
        (vid(2), 600, None, None), (vid(3), 600, None, None)]


def test_break_marks_reads_sponsorblock_and_caches(app, monkeypatch, cache_dir, clock):
    asked = []

    def http_get(url, timeout=20):
        asked.append(url)
        return json.dumps([{"videoID": vid(1), "segments": [{"segment": [300.5, 310]}, {"segment": [120, 125]}]},
                           {"videoID": "other", "segments": [{"segment": [1, 2]}]}]).encode()
    monkeypatch.setattr(app, "http_get", http_get)
    marks = catalog(app)._break_marks("mych", [yt(vid(1), 20), yt(vid(2), 20)])
    assert marks[vid(1)]["at"] == [120, 300.5] and marks[vid(2)]["at"] == []
    assert asked[0].startswith("https://sponsor.ajay.app/api/skipSegments/")
    assert asked[0].endswith("?categories=%5B%22intro%22%5D")
    assert json.loads((cache_dir / "custom__mych__sponsorblock.json").read_text()) == marks
    # within a week nothing is asked again
    clock.advance(6 * 86_400_000)
    catalog(app)._break_marks("mych", [yt(vid(1), 20)])
    assert len(asked) == 2


def test_break_marks_stops_when_sponsorblock_is_down(app):
    # the blocked network raises a plain error: no marks, nothing saved, no exception
    assert catalog(app)._break_marks("mych", [yt(vid(1), 20)]) == {}


# -- commercials for custom channels -----------------------------------------------------

def test_spelunkr_ads_filtering_and_boost(app, monkeypatch):
    slices = [{"id": "s1", "year": "1979", "tape": "t", "file": "a.mp4", "lengthMs": 1},
              {"id": "s2", "year": "1985", "tape": "trailers", "file": "x.mp4", "lengthMs": 1},
              {"id": "s3", "year": "1990", "tape": "jpcm", "file": "y.mp4", "lengthMs": 1},
              {"id": "s4", "year": "1999", "tape": "plain", "file": "z.mp4", "lengthMs": 1},
              {"id": "s5", "tape": "noyear", "file": "z.mp4", "lengthMs": 1}]
    cat = catalog(app)
    cat._lineup = {"channels": [{"versions": [{"manifest": "m1"}, {"manifest": "missing"}]},
                                {"versions": [{"manifest": "m2"}]}]}

    def fetch(path, immutable=False):
        if path == "missing":
            raise OSError("gone")
        return {"ads": {"slices": slices[:3] if path == "m1" else slices[2:]}}
    monkeypatch.setattr(app, "fetch_broadcast", fetch)
    pool = cat._ad_pool({"years": [1980, 1999], "exclude": "jpcm", "boost": "trailer", "boost_weight": 3})
    assert ids(pool) == ["s2", "s2#2", "s2#3", "s4"]
    assert cat._ad_pool({"spelunkr": False}) == []


def test_archive_ads_from_cut_tapes(app, cache_dir):
    cuts = {"year": "1987", "slices": [{"id": "ia:tape1/a.mp4@0", "tape": "tape1", "file": "a.mp4", "inMs": 0,
                                        "lengthMs": 90000, "gainDb": 1.5}]}
    (cache_dir / "archive_ads__tape_1.json").write_text(json.dumps(cuts))
    cat = catalog(app)
    pool = cat._ad_pool({"spelunkr": False, "archive": ["tape 1", {"id": "tape 1", "year": 1990, "anywhere": False},
                                                         {"id": "  "}, "not-cut-yet"]})
    assert [(s["id"], s["year"], s.get("anywhere")) for s in pool] == [
        ("ia:tape1/a.mp4@0", "1987", True), ("ia:tape1/a.mp4@0", "1990", None)]


def test_cut_tape_splits_at_black_frames(app, monkeypatch, cache_dir):
    meta = {"files": [{"name": "big.mp4", "length": "10:00", "size": "900"},
                      {"name": "small.mp4", "length": "0:10:00.0", "size": "100"},
                      {"name": "notes.txt"}],
            "metadata": {"title": "Commercials from 1986"}}
    monkeypatch.setattr(app, "fetch_json", lambda url, timeout=20: meta)
    stderr = ("[blackdetect] black_start:100 black_end:101\n[blackdetect] black_start:230 black_end:231\n"
              "[blackdetect] black_start:400 black_end:400.5\n  I:         -20.0 LUFS\n")
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="", stderr=stderr)
    monkeypatch.setattr(app.subprocess, "run", run)
    monkeypatch.setattr(app.shutil, "which", lambda name: None)       # no "nice"
    path = str(cache_dir / "archive_ads__x.json")
    assert catalog(app)._cut_tape("tape1", {"id": "tape1"}, path) == 1
    cmd = seen[0]
    assert cmd[cmd.index("-i") + 1] == "https://archive.org/download/tape1/small.mp4"
    cuts = json.loads(open(path).read())
    assert cuts["year"] == "1986"
    # breaks of 1-3 minutes at the black frame nearest 2 minutes in, else 2 minutes; the last up to 3 minutes
    assert [(s["inMs"], s["lengthMs"], s["gainDb"]) for s in cuts["slices"]] == [
        (0, 100500, -5.0), (100500, 130000, -5.0), (230500, 169750, -5.0), (400250, 120000, -5.0),
        (520250, 79750, -5.0)]
    assert cuts["slices"][0]["id"] == "ia:tape1/small.mp4@0"


def test_cut_tape_failure_is_remembered(app, monkeypatch):
    monkeypatch.setattr(app, "fetch_json", lambda url, timeout=20: {"files": []})
    cat = catalog(app)
    assert cat._cut_tape("tape1", {}, None) == 0
    assert cat._tape_cuts["tape1"] == {"year": None, "slices": []}


# -- channels.json -----------------------------------------------------------------------

def write_cfg(tmp_path, cfg, bom=False):
    path = tmp_path / "channels.json"
    text = json.dumps(cfg)
    path.write_bytes(("﻿" + text).encode("utf-8") if bom else text.encode("utf-8"))
    return str(path)


def add_custom(app, path, **kw):
    cat = catalog(app, custom_file=path, **kw)
    chans, vers = [], {}
    cat._add_custom(chans, vers)
    return chans, vers


def test_missing_channels_file_is_fine(app, tmp_path):
    assert add_custom(app, str(tmp_path / "nope.json")) == ([], {})
    assert add_custom(app, None) == ([], {})


def test_broken_json_is_reported_and_ignored(app, tmp_path, caplog):
    path = tmp_path / "channels.json"
    path.write_text('{"channels": [}')
    assert add_custom(app, str(path)) == ([], {})
    assert "channels.json" in caplog.text


def test_channels_file_parsing(app, tmp_path, playlists, caplog):
    playlists[PL % 1] = lineup(3)
    good = dict(CH, color="#123456", description="desc", family="comedy", logomark={"type": "pixel"},
                size="854x480", fit="crop", vhs=["shows"], extra_setting="ignored")
    cfg = {"channels": [good, {"id": "noyt", "name": "No YouTube"}, {"name": "no id"},
                        dict(CH, id="other"), dict(CH, id="broken", youtube={"playlist": PL % 404})]}
    chans, vers = add_custom(app, write_cfg(tmp_path, cfg, bom=True), skip=["other"])
    assert [c["id"] for c in chans] == ["mych"]
    assert chans[0] == {"id": "mych", "name": "MY CHANNEL", "dial": 400, "color": "#123456", "description": "desc",
                        "family": "comedy", "logomark": {"type": "pixel"}, "size": "854x480", "fit": "crop",
                        "vhs": ["shows"], "custom": True}
    assert [v.v for v in vers["mych"]] == [1]
    assert "noyt: skipped (needs a youtube playlist)" in caplog.text
    assert "broken: skipped" in caplog.text


def test_only_filter_applies_to_custom_channels(app, tmp_path, playlists):
    playlists[PL % 1] = lineup(3)
    path = write_cfg(tmp_path, {"channels": [CH, dict(CH, id="b")]})
    chans, _ = add_custom(app, path, only=["b"])
    assert [c["id"] for c in chans] == ["b"]


@pytest.mark.parametrize("name", sorted(p.name for p in (ROOT / "examples").glob("*.json")))
def test_example_channel_files_load(app, monkeypatch, playlists, name):
    """Every file in examples/ loads, builds a schedule and a guide (with made-up playlist contents)."""
    path = ROOT / "examples" / name
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    n = 0
    for ch in cfg["channels"]:
        yt_cfg = ch["youtube"]
        urls = [yt_cfg["playlist"]] if "playlist" in yt_cfg else [
            pl if isinstance(pl, str) else pl["url"] for s in yt_cfg["shows"] for pl in s["playlists"]]
        for url in urls:
            playlists[url] = [yt(vid(n + i), 4 + (n + i) % 40, "Clip %d Part %d" % (n, i % 2 + 1)) for i in range(6)]
            n += 6
    monkeypatch.setattr(app, "http_get", lambda url, timeout=20: b"[]")     # SponsorBlock: nothing marked
    cat = catalog(app, custom_file=str(path))
    chans, vers = [], {}
    cat._add_custom(chans, vers)
    assert [c["id"] for c in chans] == [c["id"] for c in cfg["channels"]]
    cat.channels, cat.versions = chans, vers
    for c in chans:
        progs = cat.programmes(c["id"], FROZEN_MS, FROZEN_MS + 6 * 3600_000)
        assert progs and all(p["stop"] > p["start"] for p in progs)
    xml = app.build_xmltv(cat, "http://192.168.1.20:8765", hours_ahead=6)
    assert xml.count("<channel ") == len(chans)
