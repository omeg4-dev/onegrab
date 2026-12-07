"""Tests for learning a handwriting from template ink and laying out text."""

from __future__ import annotations

import pytest

from onegrab import handwriting as hw

DOTTED = set("ijäöüÄÖÜ!?;:")


def _path(points: list[tuple[float, float]]) -> str:
    (x0, y0), rel = points[0], []
    for (ax, ay), (bx, by) in zip(points, points[1:], strict=False):
        rel.append(f"{bx - ax:.2f} {by - ay:.2f}")
    return (
        f'<path d="M {x0} {y0} l {" ".join(rel)}" fill="none" opacity="1.00" '
        f'stroke="rgb(0, 140, 58)" stroke-linecap="round" stroke-width="3" />'
    )


def _lib(chars: str) -> dict:
    """A tiny library: one hump per character, an extra dot on dotted ones."""
    glyphs = {}
    for ch in set(chars):
        strokes = [[(0.0, 0.0), (0.4, -1.0), (0.8, 0.0)]]
        if ch in DOTTED:
            strokes.append([(0.3, -1.4), (0.35, -1.45)])
        glyphs[ch] = [{"w": 0.8, "strokes": strokes, "nmain": 1, "jl": False, "jr": False}]
    return {"x_height": 10, "color": "rgb(0, 140, 58)", "width": 3, "glyphs": glyphs}


def test_parse_ink_resolves_relative_moves_and_skips_shapes() -> None:
    html = (
        '<path d="M 1 2 l 1 1 2 2" stroke="rgb(1, 2, 3)" stroke-width="3" />'
        '<path d="M 0 0 h 5 v 5 z" stroke="rgb(1, 2, 3)" stroke-width="1" />'
    )
    strokes = hw.parse_ink(html)
    assert len(strokes) == 1
    assert strokes[0]["points"] == [(1, 2), (2, 3), (4, 5)]
    assert strokes[0]["color"] == "rgb(1, 2, 3)"


def test_template_lines_cover_every_character_and_number_blocks() -> None:
    text = "".join(hw.TEMPLATE_LINES)
    wanted = "abcdefghijklmnopqrstuvwxyzäöüß" + hw.CAPITALS + "0123456789.,:;!?()-"
    assert [c for c in wanted if c not in text] == []
    n = len(hw.TEMPLATE_LINES)
    texts = hw.template_texts(2 * n)
    assert texts[1] == texts[n + 1] == hw.TEMPLATE_LINES[0]
    assert hw.template_texts(n + 1) is None


def test_layout_wraps_within_width_and_writes_quotes() -> None:
    lib = _lib("abcdefghijklmnopqrstuvwxyzGZ,.!")
    text = "„Geist“ und ein langer Satz, der umbrechen muss.\nZweite Zeile!"
    strokes = hw.layout(text, lib, max_width=200, seed=1)
    xs = [x for s in strokes for x, _ in s]
    ys = [y for s in strokes for _, y in s]
    assert min(xs) >= 0 and max(xs) <= 210
    assert max(ys) - min(ys) > 3 * 3.0 * lib["x_height"]  # several lines
    assert hw.layout(text, lib, seed=1) == hw.layout(text, lib, seed=1)


def test_layout_refuses_unknown_characters() -> None:
    lib = _lib("01ok-")
    assert hw.missing_chars("10 € – ok", lib) == ["€"]
    with pytest.raises(ValueError, match="€"):
        hw.layout("10 €", lib)


def test_resample_spaces_points_evenly_and_keeps_the_ends() -> None:
    import math

    from onegrab.inkwriter import edit_url, resample

    dense = [(i * 0.1, 0.0) for i in range(101)]  # 10 px in 0.1 px steps
    sparse = [(0, 0), (10, 0), (10, 3)]
    for stroke in (dense, sparse):
        pts = resample(stroke, step=2.0)
        assert pts[0] == stroke[0] and pts[-1] == stroke[-1]
        gaps = [math.dist(a, b) for a, b in zip(pts, pts[1:], strict=False)]
        assert max(gaps) <= 2.0 + 1e-9
    assert len(resample(dense, step=2.0)) == 6
    assert resample([(5, 5)]) == [(5, 5)]
    assert edit_url("https://x/_layouts/15/Doc.aspx?sourcedoc=%7Ba%7D").endswith("action=edit")


def _notes_html(words: list[str]) -> str:
    """Fake notes: one line of u-shaped letters written close, so each word is one cluster."""
    from onegrab.inkwriter import resample

    paths, x = [], 20.0
    for word in words:
        for _ in word:
            pts = [(x, 95), (x + 1, 90), (x + 4, 100), (x + 7, 90), (x + 8, 92)]
            paths.append(_path(resample(pts, step=0.5)))
            x += 9
        x += 25
    return "<svg>" + "".join(paths) + "</svg>"


def test_parse_transcript_reads_pages_colours_and_lines() -> None:
    text = "# page: Notes A\n# color: 0, 140, 58\nL3: · erste Zeile\nL4:\n\n# page: B\nL1: ab"
    assert hw.parse_transcript(text) == [
        ("Notes A", {3: "· erste Zeile"}, "0, 140, 58"),
        ("B", {1: "ab"}, None),
    ]


def test_learn_notes_keeps_letters_and_whole_words() -> None:
    lines = hw.notes_lines(_notes_html(["ace", "ca"]))
    assert len(lines) == 1 and len(lines[0]) == 2
    lib, problems = hw.learn_notes([(lines, {1: "ace ca"})])
    assert problems == []
    assert {"a", "c", "e", "ace", "ca"} <= set(lib["glyphs"])
    assert lib["x_height"] == pytest.approx(10, abs=1.5)
    # a learned word is laid out as one piece instead of letter by letter
    assert hw._cover("aceca", lib["glyphs"]) == ["ace", "ca"]
    assert hw.layout("ace ca", lib, seed=2)


def test_cover_uses_fewest_pieces_and_refuses_gaps() -> None:
    g = {"a": [{}], "b": [{}], "ab": [{}], "bab": [{}]}
    assert hw._cover("abab", g) == ["a", "bab"]
    with pytest.raises(ValueError, match="abz"):
        hw._cover("abz", g)


def test_unseen_capitals_are_written_small_and_umlauts_borrow_dots() -> None:
    o = {"w": 1.0, "strokes": [[(0, 0), (1, -1)]], "nmain": 1}
    a_dots = {"w": 1.0, "strokes": [[(0, 0), (1, -1)], [(0.2, -1.4), (0.8, -1.4)]], "nmain": 1}
    lib = {"glyphs": {"o": [o], "ä": [a_dots]}}
    assert hw.missing_chars("Oö Ö", lib) == []
    assert hw.written_small(lib) == ["O", "Ä"]
    built = hw._extra_glyphs(lib["glyphs"])["ö"][0]
    assert built["nmain"] == 1 and len(built["strokes"]) == 2


def test_letters_from_other_notes_take_the_main_hands_height() -> None:
    def tall(top: float) -> dict:
        return {"w": 0.5, "strokes": [[(0.0, 0.0), (0.5, -top)]], "nmain": 1}

    main = {"B": [tall(2.0)], "D": [tall(2.0)], "E": [tall(2.0)]}
    scaled = hw._match_height(tall(4.0), "Q", main)  # zoomed-out notes: twice as tall
    assert hw._top(scaled) == pytest.approx(2.0)
    assert scaled["w"] == pytest.approx(0.25)
    assert hw._match_height(tall(4.0), "a", main)["strokes"] == tall(4.0)["strokes"]


def test_missing_j_y_and_brackets_are_built_from_learned_letters() -> None:
    i = {"w": 0.3, "strokes": [[(0.0, 0.0), (0.3, -0.6)], [(0.3, -1.3), (0.32, -1.32)]],
         "nmain": 1, "jl": True, "jr": True}
    u = {"w": 0.8, "strokes": [[(0.0, -0.9), (0.4, 0.0), (0.8, -0.9)]], "nmain": 1}
    # a g whose tail runs down to 1.2 and loops back up to -0.2
    g = {"w": 1.0, "strokes": [[(0.5, -0.5), (0.0, -0.2), (0.9, -1.0), (0.9, 1.2), (0.3, -0.2)]],
         "nmain": 1}
    paren = {"w": 0.4, "strokes": [[(0.4, -1.8), (0.0, -0.5), (0.4, 0.4)]]}
    built = hw._extra_glyphs({"i": [i], "u": [u], "g": [g], "(": [paren]})
    j = built["j"][0]
    assert max(y for _, y in j["strokes"][0]) > 1.5  # the g's tail hangs below the line
    assert len(j["strokes"]) == 2 and j["jr"] is False  # the i's dot is kept
    assert max(y for _, y in built["y"][0]["strokes"][0]) > 1.0
    ys = [y for _, y in built["["][0]["strokes"][0]]
    assert (min(ys), max(ys)) == (-1.8, 0.4)
