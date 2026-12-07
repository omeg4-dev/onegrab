"""Write strokes into a OneNote page as real ink, through OneNote for the web.

OneNote's REST API cannot create ink, so this drives the web editor like a person with
a pen: open the page, pick the pen on the Draw tab, and send pen pointer events through
the Chrome DevTools protocol. OneNote stores the result as ordinary ink strokes.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from onegrab.auth import Session

# Draw-tab colour buttons; their ids are stable across UI languages.
PEN_COLORS = {"black": 0, "blue": 1, "green": 2, "red": 3}
T = TypeVar("T")


def _with_action(url: str, action: str) -> str:
    parts = urlsplit(url.strip())
    if not parts.path.lower().endswith("doc.aspx"):
        return url.strip()
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "action"] + [("action", action)]
    return urlunsplit(parts._replace(query=urlencode(query)))


def edit_url(url: str) -> str:
    """Force edit mode on a Doc.aspx page link; other links are returned unchanged."""
    return _with_action(url, "edit")


def view_url(url: str) -> str:
    """Force view mode on a Doc.aspx page link: looking at a page there changes nothing."""
    return _with_action(url, "view")


def resample(stroke: list[tuple[float, float]], step: float = 2.0) -> list[tuple[float, float]]:
    """Points every step px along the stroke, ends kept.

    OneNote drops long jumps between pen events, and every event costs a round trip,
    so both sparse and very dense strokes get an even spacing.
    """
    out = [stroke[0]]
    left = step  # distance still to walk before the next point
    for (ax, ay), (bx, by) in zip(stroke, stroke[1:], strict=False):
        seg = math.hypot(bx - ax, by - ay)
        pos = left
        while pos <= seg:
            out.append((ax + (bx - ax) * pos / seg, ay + (by - ay) * pos / seg))
            pos += step
        left = pos - seg
    if len(stroke) > 1 and out[-1] != stroke[-1]:
        out.append(stroke[-1])
    return out


def _editor_frame(page, timeout_s: int = 90):
    for _ in range(timeout_s):
        frame = next((f for f in page.frames if "onenoteframe" in f.url), None)
        if frame is not None:
            return frame
        time.sleep(1)
    raise RuntimeError("OneNote editor did not load. Is the link a OneNote page?")


def open_page(page, url: str):
    """Load a OneNote page link in page; return the editor frame once the title shows."""
    page.goto(url, timeout=90000)
    frame = _editor_frame(page)
    frame.locator(".TitleOutline").first.wait_for(timeout=120000)
    time.sleep(2)  # the page body renders a moment after the title
    return frame


def page_title(frame) -> str:
    return frame.locator(".TitleOutline").first.inner_text().strip()


def count_ink(frame) -> int:
    """Ink strokes the editor frame shows; read until the number stops changing, because
    ink keeps loading after the page shows (a low count would skip strokes)."""
    count, last = None, -1
    for _ in range(15):
        last, count = (
            count,
            frame.evaluate("() => document.querySelectorAll('.InkContainer').length"),
        )
        if count == last:
            break
        time.sleep(2)
    return count


class Viewer:
    """A second browser without the editor's memory: it loads the page fresh from
    SharePoint, so it shows what OneNote really saved."""

    def __init__(self, session: Session, page_url: str) -> None:
        self._browser = session.playwright.chromium.launch(headless=True)
        context = self._browser.new_context(storage_state=session.context.storage_state())
        self._page = context.new_page()
        self._url = view_url(page_url)

    def frame(self):
        for attempt in range(3):  # OneNote for the web sometimes hangs on a load
            try:
                frame = open_page(self._page, self._url)
                break
            except Exception:
                if attempt == 2:
                    raise
        time.sleep(5)  # ink and text blocks keep rendering after the title
        return frame

    def ink_count(self) -> int:
        return count_ink(self.frame())

    def close(self) -> None:
        self._browser.close()


def poll(read: Callable[[], T], ok: Callable[[T], bool], *, tries: int = 8, pause: float = 10):
    """read() until ok(value), at most tries times; return the last value."""
    value = read()
    for _ in range(tries - 1):
        if ok(value):
            break
        time.sleep(pause)
        value = read()
    return value


def write_in_chunks(
    strokes: list,
    open_editor: Callable[[], AbstractContextManager[Any]],
    *,
    start: int = 0,
    chunk: int = 500,
    on_status: Callable[[str], None] = print,
) -> None:
    """Draw strokes chunk by chunk and count after each chunk what OneNote saved.

    open_editor() gives an editor with saved() (ink strokes the page has on the server),
    draw(strokes) and wait_saved(goal) (the saved count once it reaches goal or gives up).
    A chunk that does not arrive is drawn again in a new browser, starting at the count,
    so a lost upload never ends as "Done". start skips strokes already on the page.
    """
    # shortcut: assumes OneNote saves strokes in drawing order, so a count of n means the
    # first n arrived; compare stroke positions if a resumed page ever shows gaps.
    total = len(strokes)
    base = last = None  # base: ink on the page that is not ours
    while True:
        with open_editor() as editor:
            now = editor.saved()
            if base is None:
                base = now - start
            done = now - base
            if done >= total:
                return
            if done == last:
                raise RuntimeError(
                    f"OneNote saved {done} of {total} strokes and no more. "
                    f"Continue later with --start {done}."
                )
            if last is not None:
                on_status(f"Continuing at stroke {done}.")
            last = done
            while done < total:
                goal = min(done + chunk, total)
                editor.draw(strokes[done:goal])
                saved = editor.wait_saved(base + goal) - base
                if saved < goal:
                    on_status(f"Only {saved} of {goal} strokes saved, opening the page again.")
                    break
                done = goal
                on_status(f"{done}/{total} strokes saved.")
            else:
                return


def write_ink(
    page_url: str,
    strokes: list[list[tuple[float, float]]],
    *,
    color: str | None = None,
    offset: tuple[float, float] = (0, 60),
    start: int = 0,
    chunk: int = 500,
    profile_dir: Path | None = None,
    headless: bool = True,
    on_status: Callable[[str], None] = print,
) -> None:
    """Draw strokes onto the page behind page_url and check that OneNote saved them all.

    offset is in px from the bottom-left of the page title, so the default starts the
    text under the date line. Strokes are counted in a fresh browser after every chunk.
    """
    extent = (max(x for s in strokes for x, _ in s), max(y for s in strokes for _, y in s))

    @contextmanager
    def open_editor():
        with Session(profile_dir=profile_dir, headless=headless) as session:
            viewer = Viewer(session, page_url)
            try:
                yield _InkEditor(session, page_url, viewer, color, offset, extent, on_status)
            finally:
                viewer.close()

    write_in_chunks(strokes, open_editor, start=start, chunk=chunk, on_status=on_status)
    on_status(f"Done: all {len(strokes) - start} strokes saved.")


class _InkEditor:
    def __init__(self, session, page_url, viewer, color, offset, extent, on_status) -> None:
        self.viewer = viewer
        self.page = page = session.context.new_page()
        self.frame = frame = open_page(page, edit_url(page_url))
        title_el = frame.locator(".TitleOutline").first
        on_status(f"Writing into page: {page_title(frame) or '(untitled)'}")

        box = title_el.bounding_box()
        size = page.viewport_size
        width = max(size["width"], int(box["x"] + offset[0] + extent[0] + 100))
        height = max(size["height"], int(box["y"] + box["height"] + offset[1] + extent[1] + 200))
        if (width, height) != (size["width"], size["height"]):
            # The browser drops pen events outside the window, so every stroke must fit.
            page.set_viewport_size({"width": width, "height": height})
            time.sleep(2)
            box = title_el.bounding_box()
        self.ox, self.oy = box["x"] + offset[0], box["y"] + box["height"] + offset[1]

        frame.get_by_role("tab", name="Zeichnen").or_(
            frame.get_by_role("tab", name="Draw")
        ).first.click()
        if color:
            frame.locator(
                f'[data-unique-id="Ribbon-ChangeToInkShorthandColor_{PEN_COLORS[color]}"]'
            ).click()
        # The editor swallows the first click on the pen, so click until it is pressed.
        pen_button = frame.locator('[data-unique-id="Ribbon-EnterInkingPenMode"]')
        for _ in range(5):
            if pen_button.get_attribute("aria-pressed") == "true":
                break
            pen_button.click()
            time.sleep(1)
        else:
            raise RuntimeError("Could not switch to the pen on the Draw tab.")
        self.cdp = session.context.new_cdp_session(page)

    def saved(self) -> int:
        return self.viewer.ink_count()

    def wait_saved(self, goal: int) -> int:
        return poll(self.saved, lambda n: n >= goal)

    def _pen(self, kind: str, x: float, y: float, down: bool) -> None:
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": kind,
                "x": self.ox + x,
                "y": self.oy + y,
                "button": "left",
                "buttons": 1 if down else 0,
                "clickCount": 1,
                "pointerType": "pen",
                "force": 0.5 if down else 0,
            },
        )

    def draw(self, strokes: list[list[tuple[float, float]]]) -> None:
        for stroke in strokes:
            stroke = resample(stroke)
            self._pen("mouseMoved", *stroke[0], down=False)
            self._pen("mousePressed", *stroke[0], down=True)
            # a dot needs one move, or OneNote drops the tap
            for x, y in stroke[1:] or [(stroke[0][0] + 0.6, stroke[0][1])]:
                self._pen("mouseMoved", x, y, down=True)
            self._pen("mouseReleased", *stroke[-1], down=False)
