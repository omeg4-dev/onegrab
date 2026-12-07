"""HTML for pasting into OneNote, and finding the block to change."""

from __future__ import annotations

import pytest

from onegrab.textwriter import (
    comparable,
    find_block,
    html_for_onenote,
    norm,
    unexpected_loss,
)


def test_html_gets_inline_styles_and_matching_plain_text() -> None:
    src = (
        "<html><head><style>mark{}</style></head><body><h2>1) Overview</h2>"
        "<p>The <b>first</b> step, <mark>marked</mark> &amp; more</p>"
        "<table><tr><td>Left</td><td colspan=2>Right</td></tr></table></body></html>"
    )
    rich, plain = html_for_onenote(src)
    assert "<style>" not in rich and "<head>" not in rich
    assert '<span style="background-color:yellow">marked</span>' in rich
    assert '<td style="border:1px solid #000;padding:4px;vertical-align:top" colspan=2>' in rich
    assert plain == "1) Overview\nThe first step, marked & more\nLeft Right"
    # what OneNote shows for the same block, tab between cells
    assert norm("1) Overview\nThe first step, marked & more\nLeft\tRight") == norm(plain)


def test_find_block_needs_exactly_one_match() -> None:
    blocks = [{"text": "Task 1:\n Overview"}, {"text": "Task 2"}, {"text": "Summary"}]
    assert find_block(blocks, "Task 1: Overview") == 0
    with pytest.raises(RuntimeError, match="2 blocks"):
        find_block(blocks, "Task")
    with pytest.raises(RuntimeError, match="0 blocks"):
        find_block(blocks, "Appendix")


def test_list_numbers_onenote_adds_do_not_matter() -> None:
    _, plain = html_for_onenote("<p>New</p><ol><li>first point</li><li>second</li></ol>")
    shown = "New \n\n1.first point \n\n2.second \n\n "
    assert comparable(shown) == comparable(plain) == "New first point second"
    assert comparable("1) Overview: 12 points") == "Overview: 12 points"


def test_delete_must_take_only_the_block() -> None:
    before = (["Task 1", "Summary", "Test block"], 940)
    assert unexpected_loss(before, (["Task 1", "Summary"], 940), "Test block") is None
    # Ctrl+A reached the whole page: ink and the other blocks went too
    assert "940 ink strokes" in unexpected_loss(before, ([], 0), "Test block")
    assert unexpected_loss(before, (["Task 1"], 940), "Test block")
