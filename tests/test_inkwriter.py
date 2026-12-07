"""write_in_chunks must notice strokes OneNote did not save and draw them again."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from onegrab.inkwriter import write_in_chunks


class FakeOneNote:
    """A page on the server; each browser session uploads at most cap of our strokes."""

    def __init__(self, existing: int = 3, caps: dict[int, int] | None = None) -> None:
        self.server = ["old"] * existing
        self.caps = caps or {}
        self.sessions = 0

    def ours(self) -> list:
        return [s for s in self.server if s != "old"]

    @contextmanager
    def open(self):
        self.sessions += 1
        cap = self.caps.get(self.sessions)
        page = self

        class Editor:
            def saved(self) -> int:
                return len(page.server)

            def draw(self, strokes: list) -> None:
                for s in strokes:  # what does not upload is lost when the browser closes
                    if cap is None or len(page.ours()) < cap:
                        page.server.append(s)

            def wait_saved(self, goal: int) -> int:
                return len(page.server)

        yield Editor()


STROKES = list(range(12))


def test_all_saved_in_one_session() -> None:
    page = FakeOneNote()
    write_in_chunks(STROKES, page.open, chunk=5, on_status=lambda _: None)
    assert page.ours() == STROKES and page.sessions == 1


def test_lost_chunk_is_drawn_again_from_the_count() -> None:
    page = FakeOneNote(caps={1: 7})
    write_in_chunks(STROKES, page.open, chunk=5, on_status=lambda _: None)
    assert page.ours() == STROKES and page.sessions == 2


def test_start_skips_strokes_already_on_the_page() -> None:
    page = FakeOneNote(existing=0)
    page.server = STROKES[:4]
    write_in_chunks(STROKES, page.open, start=4, chunk=5, on_status=lambda _: None)
    assert page.server == STROKES


def test_gives_up_with_resume_hint_when_nothing_more_arrives() -> None:
    page = FakeOneNote(caps={1: 7, 2: 7, 3: 7})
    with pytest.raises(RuntimeError, match="--start 7"):
        write_in_chunks(STROKES, page.open, chunk=5, on_status=lambda _: None)
    assert page.ours() == STROKES[:7]
