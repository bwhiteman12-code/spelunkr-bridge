"""The port of spelunkr.tv's JavaScript hash and seeded random generator.

Every bump, song, sting and commercial pick in the guide comes out of these, so the values are pinned
exactly. The js_hash / js_rng goldens were cross-checked against the same functions run in Node.js
(`(t << 5) - t + c | 0` and the standard mulberry32).
"""
import pytest


@pytest.mark.parametrize("text, expected", [
    ("", 0),
    ("hello", 99162322),
    ("spelunkr", -2124198012),
    ("suplex-break-3-1.0", 388885519),
    ("naïve ☕ 😀", 1113354499),          # non-ASCII hashes UTF-16 code units, like JS
])
def test_js_hash_matches_javascript(app, text, expected):
    assert app.js_hash(text) == expected


@pytest.mark.parametrize("seed, expected", [
    (0, [0.26642920868471265, 0.0003297457005828619, 0.2232720274478197]),
    (1, [0.6270739405881613, 0.002735721180215478, 0.5274470399599522]),
    (42, [0.6011037519201636, 0.44829055899754167, 0.8524657934904099]),
    (-7, [0.43306733411736786, 0.32539576734416187, 0.5442695003002882]),
    (2147483647, [0.4290980885270983, 0.12713524978607893, 0.3852774982806295]),
])
def test_mulberry32_matches_javascript(app, seed, expected):
    r = app.js_rng(seed)
    assert [r(), r(), r()] == expected


def test_rng_seed_wraps_to_32_bits(app):
    a, b = app.js_rng(5), app.js_rng(5 + 2 ** 32)
    assert [a() for _ in range(5)] == [b() for _ in range(5)]


def test_rng_long_sequence_is_stable(app):
    r = app.js_rng(app.js_hash("deck-golden"))
    seq = [r() for _ in range(1000)]
    assert all(0 <= x < 1 for x in seq)
    assert round(sum(seq), 9) == 505.877803883
    assert seq[999] == 0.8070031492970884


def test_int_helpers(app):
    assert app.i32(0x80000000) == -2 ** 31
    assert app.i32(0xFFFFFFFF) == -1
    assert app.i32(2 ** 32 + 5) == 5
    assert app.u32(-1) == 0xFFFFFFFF
    assert app.imul(0x7FFFFFFF, 2) == -2           # Math.imul overflow
    assert app.js_len("a😀") == 3                    # UTF-16 length
    assert app.utf16("é") == (0xE9,)


@pytest.mark.parametrize("value, expected", [
    (None, None), (1985, 1985), ("1985", 1985), (" 1985-06-01", 1985), ("+12", 12), ("-3x", -3),
    ("c. 1985", None), ("", None), ("1e3", 1),
])
def test_js_year_is_parseint(app, value, expected):
    assert app.js_year(value) == expected


def test_js_lt_compares_utf16_not_code_points(app):
    # an emoji is a surrogate pair (0xD83D...), which sorts before U+FFFF in JS but after it in Python
    assert app.js_lt("\U0001F600", "￿")
    assert not ("\U0001F600" < "￿")
    assert app.js_lt("a", "b") and not app.js_lt("b", "a")


def test_is_int_excludes_bool(app):
    assert app.is_int(3) and not app.is_int(True) and not app.is_int(3.0)


# -- shuffle_deck ---------------------------------------------------------------

def _cards(n):
    return [{"id": "c%02d" % i} for i in range(n)]


def test_shuffle_deck_golden(app):
    pool = _cards(10)
    out = app.shuffle_deck(pool, [], 12345)
    assert [c["id"] for c in out] == ["c06", "c04", "c08", "c00", "c01", "c07", "c05", "c03", "c02", "c09"]
    assert [c["id"] for c in pool] == ["c%02d" % i for i in range(10)]     # the input isn't touched


def test_shuffle_deck_keeps_recent_cards_out_of_the_front(app):
    pool = _cards(10)
    # c04 then c06 just aired; without them, seed 12345 would deal c06, c04 first
    recent = [pool[4], pool[6]]
    out = app.shuffle_deck(pool, recent, 12345)
    assert [c["id"] for c in out] == ["c09", "c05", "c08", "c00", "c01", "c07", "c04", "c03", "c02", "c06"]
    # half = 5: the last card aired stays out of the first 5 slots, the one before it out of the first 4
    pos = {c["id"]: i for i, c in enumerate(out)}
    assert pos["c06"] >= 5 and pos["c04"] >= 4


@pytest.mark.parametrize("seed", range(20))
def test_shuffle_deck_is_a_permutation(app, seed):
    pool = _cards(7)
    out = app.shuffle_deck(pool, pool[:3], seed)
    assert sorted(c["id"] for c in out) == [c["id"] for c in pool]


def test_shuffle_deck_small_pools(app):
    assert app.shuffle_deck([], [], 1) == []
    one = _cards(1)
    assert app.shuffle_deck(one, one, 1) == one


# -- the picks built on top -------------------------------------------------------

BUMPS = [{"id": "b%d" % i, "slides": [{"text": "card %d" % i}]} for i in range(6)]


def test_pick_bump_golden(app):
    picks = [app.pick_bump(BUMPS, i, "suplex", "3.0", 0)["id"] for i in range(8)]
    assert picks == ["b3", "b2", "b5", "b3", "b4", "b2", "b2", "b5"]
    assert app.pick_bump([], 0, "x", "1", 0) is None


def test_deck_pick_deals_whole_deck_before_repeating(app):
    state = {"order": [], "pos": 0, "key": None, "recent": [], "rounds": 0}
    dealt = [app.deck_pick(state, BUMPS, "suplex", "3.0", 0)["id"] for _ in range(12)]
    assert dealt == ["b4", "b3", "b1", "b0", "b2", "b5", "b3", "b0", "b1", "b5", "b4", "b2"]
    assert sorted(dealt[:6]) == sorted(b["id"] for b in BUMPS)
    assert sorted(dealt[6:]) == sorted(b["id"] for b in BUMPS)
    assert state["rounds"] == 2


def test_pick_audio_golden(app):
    tracks = [{"id": "t%d" % i} for i in range(5)]
    got = app.pick_audio(tracks, "b1", 7, "2.0")
    assert got == {"id": "t0", "startOffset": 56, "fallbacks": [{"id": "t1"}, {"id": "t2"}, {"id": "t3"}]}
    assert app.pick_audio([], "b1", 7, "2.0") is None


def test_pick_sting_golden(app):
    stings = [{"id": "s%d" % i, "lengthMs": 5000} for i in range(4)]
    assert [app.pick_sting(stings, i, "toonertia", "5.1")["id"] for i in range(6)] == \
        ["s0", "s1", "s3", "s3", "s2", "s1"]
    assert app.pick_sting(None, 0, "x", "1") is None


def test_ad_phases_golden(app):
    slices = [{"id": "ad-%s" % c} for c in "abcde"]
    assert app.ad_phases(slices) == [0, 400000, 200000, 600000, 800000]


# -- seasonal bumps ---------------------------------------------------------------

def ms(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso).timestamp() * 1000


@pytest.mark.parametrize("rng, when, expected", [
    (["12-01", "12-31"], "2026-12-13T12:00:00+00:00", True),
    (["12-01", "12-31"], "2026-11-30T23:59:59+00:00", False),
    (["12-20", "01-05"], "2027-01-03T00:00:00+00:00", True),        # wraps the new year
    (["12-20", "01-05"], "2026-06-01T00:00:00+00:00", False),
    (["2026-10-01", "2026-10-31"], "2026-10-31T23:59:59+00:00", True),
    (["2026-10-01", "2026-10-31"], "2027-10-15T00:00:00+00:00", False),   # a dated range doesn't repeat
])
def test_in_season(app, rng, when, expected):
    assert app.in_season(rng, ms(when)) is expected


def test_eligible_uses_seasonal_cards_only_in_season(app):
    bumps = [{"id": "a", "slides": []}, {"id": "off", "active": False, "slides": []},
             {"id": "xmas", "date_range": ["12-01", "12-31"], "slides": []}]
    assert [b["id"] for b in app.eligible(bumps, ms("2026-12-13T00:00:00+00:00"))] == ["a", "xmas"]
    assert [b["id"] for b in app.eligible(bumps, ms("2026-06-13T00:00:00+00:00"))] == ["a"]
