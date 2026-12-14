"""The scheduling engine: Version (one looping playlist with bumps, ads and Up Next cards) and
Catalog.entry_at across versions. Same input + same time must always give the same answer."""
import json
import random

import pytest

import factories as f
from conftest import FROZEN_MS, snapshot_json

PLATFORM = f.PLATFORM
MIN = 60_000


def version(app, manifest=None, v=1, epoch=f.EPOCH, start_index=0, effective=None, platform=PLATFORM, details=None):
    meta = {"v": v, "epochMs": epoch, "startIndex": start_index}
    if effective is not None:
        meta["effectiveAtMs"] = effective
    return app.Version("testcast", meta, manifest or f.manifest(), details, platform)


def describe(e):
    """A compact, JSON-able view of one schedule entry."""
    out = {"type": e["type"], "dur": e["dur"]}
    for k in ("videoIndex", "breakIndex", "cardIndex", "half", "sliceIndex"):
        if e.get(k) is not None:
            out[k] = e[k]
    for k in ("channelBump", "platformBump", "sting", "slice"):
        if e.get(k):
            out[k] = e[k]["id"]
    for k in ("channelAudio", "platformAudio"):
        if e.get(k):
            out[k] = [e[k].get("filename"), e[k]["startOffset"]]
    return out


def trace(ver, t0, hours):
    """Every entry from t0 on for `hours`, walking entry to entry: [start - t0, entry]."""
    out, t = [], t0
    while t < t0 + hours * 3600_000:
        e, start = ver.locate(t)
        out.append([start - t0, describe(e)])
        t = start + e["dur"]
    return out


# -- building a version -----------------------------------------------------------

def test_items_need_whole_positive_durations(app):
    for bad in ([], [{"id": "a", "duration": 0}], [{"id": "a", "duration": 1.5}], [{"id": "a"}]):
        with pytest.raises(ValueError):
            version(app, {"items": bad})


def test_start_index_out_of_range_falls_back_to_zero(app):
    assert version(app, start_index=99).start_index == 0
    assert version(app, start_index=2).start_index == 2


def test_unknown_engine_only_warns(app, caplog):
    version(app, f.manifest(engine=9))
    assert "scheduler engine 9" in caplog.text


def test_no_bumps_means_back_to_back_videos(app):
    ver = version(app, f.manifest(with_bumps=False, ads=False))
    total = sum(it["duration"] for it in ver.items) * 1000
    e, start = ver.locate(f.EPOCH)
    assert (e["type"], e["videoIndex"], start) == ("video", 0, f.EPOCH)
    # the loop repeats exactly
    e2, start2 = ver.locate(f.EPOCH + total + 5)
    assert (e2["videoIndex"], start2) == (0, f.EPOCH + total)
    # and runs backwards before the epoch
    e3, start3 = ver.locate(f.EPOCH - 1)
    assert (e3["videoIndex"], start3) == (5, f.EPOCH - ver.items[5]["duration"] * 1000)


def test_start_index_only_applies_to_the_first_loop(app):
    ver = version(app, f.manifest(with_bumps=False, ads=False), start_index=4)
    first_loop = sum(it["duration"] for it in ver.items[4:]) * 1000
    assert ver.locate(f.EPOCH)[0]["videoIndex"] == 4
    assert ver.locate(f.EPOCH + first_loop)[0]["videoIndex"] == 0


def test_first_loop_layout_with_bumps_and_ads(app, snapshot):
    ver = version(app)
    loop_start, length = ver._span(0)
    segs, offs = ver._entries(0)
    assert loop_start == f.EPOCH
    assert length == sum(s["dur"] for s in segs)
    assert offs == sorted(offs) and offs[0] == 0
    # every video is followed by a break; commercials only once 20+ minutes have passed since the last one
    assert [s["type"] for s in segs if s["type"] == "video"] == ["video"] * 6
    snapshot("schedule_first_loop.json", snapshot_json([describe(s) for s in segs]))


def test_break_after_each_show_has_the_sites_length(app):
    ver = version(app, f.manifest(ads=False))
    segs, _ = ver._entries(0)
    for s in segs:
        if s["type"] == "bump-break":
            assert s["half"] is None
            assert s["dur"] == app.full_break_ms(s["channelBump"], s["platformBump"])


def test_block_channels_get_up_next_cards_inside_the_block(app):
    files = f.lineup_files()
    m = files["manifests/sm-4.json"]
    ver = app.Version("saturday-morning", {"v": 4, "epochMs": f.EPOCH}, m, None, PLATFORM)
    segs, _ = ver._entries(0)
    kinds = [s["type"] for s in segs]
    assert "up-next" in kinds and "ad" not in kinds
    for s in segs:
        if s["type"] == "up-next":
            assert s["sting"]["id"] in ("st1", "st2") and s["dur"] == s["sting"]["lengthMs"]
    # 30-minute blocks of 8-18 minute tapes: a card between tapes inside a block, a full break once it's over
    assert kinds == ["video", "up-next", "video", "up-next", "video", "bump-break",
                     "video", "up-next", "video", "bump-break"]


def test_schedule_trace_snapshot(app, snapshot):
    """What's on every 7 minutes for two days, starting a day before the epoch (so backwards loops count too)."""
    ver = version(app)
    rows = trace(ver, f.EPOCH - f.DAY, 48)
    snapshot("schedule_trace.jsonl", "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def test_locate_is_the_same_whatever_order_times_are_asked_in(app):
    rnd = random.Random(42)
    times = sorted(f.EPOCH + rnd.randrange(-3 * f.DAY, 10 * f.DAY) for _ in range(150))
    forward = version(app)
    a = [(describe(e), s) for e, s in map(forward.locate, times)]
    backward = version(app)
    b = [(describe(e), s) for e, s in map(backward.locate, reversed(times))][::-1]
    shuffled = version(app)
    order = list(range(len(times)))
    rnd.shuffle(order)
    c = [None] * len(times)
    for i in order:
        e, s = shuffled.locate(times[i])
        c[i] = (describe(e), s)
    assert a == b == c


def test_locate_returns_the_entry_covering_t(app):
    ver = version(app)
    for k in range(0, 6 * 60, 3):
        t = FROZEN_MS + k * MIN + 17
        e, start = ver.locate(t)
        assert start <= t < start + e["dur"]


def test_loops_carry_state_into_the_next_one(app):
    ver = version(app)
    s0, l0 = ver._span(0)
    s1, l1 = ver._span(1)
    assert s1 == s0 + l0
    sb, lb = ver._span(-1)
    assert sb + lb == f.EPOCH
    # engine 5 deals bump cards from a deck that continues across loops
    assert 1 in ver.deck_carry and 1 in ver.ad_carry


def test_show_tagged_bumps_follow_their_show(app):
    items = [dict(it, show="A" if i % 2 == 0 else "B") for i, it in enumerate(f.tapes(6))]
    m = f.manifest(items=items, ads=False)
    m["bumps"] = f.bumps("a", 3, show="A") + f.bumps("b", 3, show="B") + f.bumps("any", 1)
    ver = version(app, m)
    segs, _ = ver._entries(0)
    for i, s in enumerate(segs):
        if s["type"] == "bump-break":
            show = items[s["breakIndex"]]["show"]
            assert s["channelBump"].get("show") in (show, None)


def test_cont_parts_only_break_for_a_due_commercial(app):
    items = f.tapes(6)
    for it in items[:3]:
        it["cont"] = True        # parts 1-3 of one long episode run into each other
    m = f.manifest(items=items)
    m["ads"]["midBreakMs"] = 40 * MIN
    ver = version(app, m)
    segs, _ = ver._entries(0)
    after = {}
    for prev, s in zip(segs, segs[1:]):
        if prev["type"] == "video":
            after[prev["videoIndex"]] = s["type"]
    # 22+ minute parts: part 1 is under the 40-minute mid-break gap so no break; part 2 crosses it
    assert after[0] == "video"
    assert after[1] == "bump-break"


# -- versions in the catalog ------------------------------------------------------

def catalog_with(app, versions):
    cat = app.Catalog()
    cat.channels = [{"id": "testcast", "name": "TEST CAST", "dial": 7}]
    cat.versions = {"testcast": versions}
    return cat


def test_entry_at_switches_to_a_newer_version_at_its_effective_time(app):
    v1 = version(app, v=1)
    takeover = FROZEN_MS + 60 * MIN
    v2 = version(app, f.manifest(items=f.tapes(4, base_minutes=40)), v=2, epoch=takeover, effective=takeover)
    cat = catalog_with(app, [v1, v2])
    ver, e, start, end = cat.entry_at("testcast", takeover - 1)
    assert ver is v1 and end <= takeover
    ver, e, start, end = cat.entry_at("testcast", takeover)
    assert ver is v2 and (e["type"], e["videoIndex"], start) == ("video", 0, takeover)


def test_entry_at_before_every_version_uses_the_earliest(app):
    v1 = version(app, v=1, epoch=FROZEN_MS, effective=FROZEN_MS)
    v2 = version(app, v=2, epoch=FROZEN_MS + f.DAY, effective=FROZEN_MS + f.DAY)
    cat = catalog_with(app, [v1, v2])
    assert cat.entry_at("testcast", FROZEN_MS - 5 * MIN)[0] is v1


def test_programmes_cover_the_window_without_gaps(app):
    cat = catalog_with(app, [version(app)])
    progs = cat.programmes("testcast", FROZEN_MS, FROZEN_MS + 12 * 3600_000)
    assert progs[0]["start"] <= FROZEN_MS < progs[0]["stop"]
    for a, b in zip(progs, progs[1:]):
        assert a["stop"] == b["start"]
    assert progs[-1]["stop"] >= FROZEN_MS + 12 * 3600_000
    # breaks fold into the show before them, so every slot after the first is a show
    assert all(p["item"] is not None for p in progs[1:])


def test_upcoming_videos(app):
    cat = catalog_with(app, [version(app)])
    nxt = cat.upcoming_videos("testcast", FROZEN_MS, 2)
    assert len(nxt) == 2 and FROZEN_MS <= nxt[0][0] < nxt[1][0]
    assert all(it["id"].startswith("tape-") for _, it in nxt)


def test_now_playing(app):
    cat = catalog_with(app, [version(app)])
    np = app.now_playing(cat, "testcast", FROZEN_MS)
    assert set(np) == {"type", "title", "start", "end", "version", "videoIndex", "slice", "channelBump",
                       "platformBump"}
    assert np["start"] <= FROZEN_MS < np["end"] and np["version"] == 1
    assert np == app.now_playing(catalog_with(app, [version(app)]), "testcast", FROZEN_MS)
