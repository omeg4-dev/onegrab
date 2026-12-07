"""Type text into a OneNote page through OneNote for the web.

Paste HTML as a new block, replace or delete a block, or list the blocks of a page.
OneNote saves in the background and closing the browser too early loses the change, so
every change is looked up in a second, clean browser (Viewer) before the editor closes.
"""

from __future__ import annotations

import html as html_lib
import re
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from onegrab.auth import Session
from onegrab.inkwriter import Viewer, count_ink, edit_url, open_page, page_title, poll, view_url

BLOCKS_JS = """() => [...document.querySelectorAll('.OutlineContent')].map(e => {
  const r = e.getBoundingClientRect();
  return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width),
          h: Math.round(r.height), text: e.innerText || '',
          selected: (e.parentElement.className || '').split(' ').includes('Selected')};
})"""
# Lowest point of title, text and ink, in the editor frame's coordinates.
BOTTOM_JS = """() => Math.max(0, ...[...document.querySelectorAll(
  '.TitleOutline, .OutlineContent, .InkContainer')].map(e => e.getBoundingClientRect())
  .filter(r => r.height > 0).map(r => r.bottom))"""
MODE_JS = """() => [...document.querySelectorAll('button')]
  .filter(b => /^(Anzeigen|Bearbeiten|Viewing|Editing)$/.test(b.innerText.trim()) && b.offsetParent)
  .map(b => b.innerText.trim())"""
READ_ONLY_HINT = (
    "The page opened read-only. In a class notebook this happens when OneNote starts in "
    "the teacher's 'Willkommen' section: open the page link from your own section "
    "(right-click the page, 'Link zu Seite kopieren') and try again."
)
TABLE_CELL = "border:1px solid #000;padding:4px;vertical-align:top"


def norm(text: str) -> str:
    """Text with all whitespace runs as one space: OneNote shows tables and lists with
    tabs and line breaks of its own."""
    return " ".join(text.split())


def comparable(text: str) -> str:
    """norm() without list numbers and bullets, which OneNote adds to the text it shows."""
    return norm(re.sub(r"(?<!\S)(\d+[.)]|[•◦▪])", " ", text))


def html_for_onenote(source: str) -> tuple[str, str]:
    """(HTML, plain text) to paste. OneNote drops CSS classes, so tables and <mark> get
    inline styles."""
    m = re.search(r"<body[^>]*>(.*)</body>", source, re.S | re.I)
    body = m.group(1) if m else source
    body = re.sub(r"<mark\b[^>]*>", '<span style="background-color:yellow">', body, flags=re.I)
    body = re.sub(r"</mark>", "</span>", body, flags=re.I)
    body = re.sub(r"<table\b", '<table style="border-collapse:collapse"', body, flags=re.I)
    body = re.sub(r"<(td|th)\b", rf'<\1 style="{TABLE_CELL}"', body, flags=re.I)
    rich = f'<div style="font-family:Calibri;font-size:11pt">{body}</div>'
    text = re.sub(r"</(p|tr|li|h\d|div)>|<br\s*/?>", "\n", body, flags=re.I)
    text = re.sub(r"</t[dh]>", " ", text, flags=re.I)  # OneNote shows a tab between cells
    plain = html_lib.unescape(re.sub(r"<[^>]+>", "", text))
    return rich, "\n".join(norm(line) for line in plain.splitlines() if line.strip())


def find_block(blocks: list[dict], start: str) -> int:
    """Index of the one block whose text begins with start."""
    hits = [i for i, b in enumerate(blocks) if comparable(b["text"]).startswith(comparable(start))]
    if len(hits) != 1:
        shown = "; ".join(norm(b["text"])[:40] for b in blocks)
        raise RuntimeError(
            f"{len(hits)} blocks begin with {start!r}, need exactly one. Blocks: {shown}"
        )
    return hits[0]


def check_page(url: str, *, headless: bool = True, screenshot: str | None = None) -> dict:
    """Title and text blocks of a page, read in view mode (which changes nothing)."""
    with Session(headless=headless) as session:
        page = session.context.new_page()
        page.set_viewport_size({"width": 1600, "height": 1600})
        frame = open_page(page, view_url(url))
        time.sleep(5)
        blocks = frame.evaluate(BLOCKS_JS)
        if screenshot:
            page.screenshot(path=screenshot, full_page=True)
        return {"title": page_title(frame), "blocks": blocks}


def edit_page(
    url: str,
    action: str,
    *,
    block: str | None = None,
    html_file: Path | None = None,
    headless: bool = True,
    on_status: Callable[[str], None] = print,
) -> None:
    """action: paste (new block at the end), replace or delete (the block beginning with
    block). Raises unless a fresh browser shows the change."""
    rich = plain = None
    if html_file is not None:
        rich, plain = html_for_onenote(html_file.read_text(encoding="utf-8"))
        if not plain:
            raise RuntimeError(f"{html_file} has no text.")
    with Session(headless=headless) as session:
        viewer = Viewer(session, url)
        try:
            page = session.context.new_page()
            page.set_viewport_size({"width": 1600, "height": 1200})
            frame = open_page(page, edit_url(url))
            time.sleep(3)
            on_status(f"Page: {page_title(frame)}")
            if set(frame.evaluate(MODE_JS)) & {"Anzeigen", "Viewing"}:
                raise RuntimeError(READ_ONLY_HINT)
            # A window as tall as the page keeps everything clickable without scrolling.
            bottom = int(_frame_top(frame) + frame.evaluate(BOTTOM_JS)) + 400
            if bottom > 1200:
                page.set_viewport_size({"width": 1600, "height": bottom})
                time.sleep(2)
            blocks = frame.evaluate(BLOCKS_JS)
            for u in {page.url, frame.url}:
                parts = urlsplit(u)
                session.context.grant_permissions(
                    ["clipboard-read", "clipboard-write"],
                    origin=f"{parts.scheme}://{parts.netloc}",
                )

            old = None
            if action in ("replace", "delete"):
                i = find_block(blocks, block or "")
                old = comparable(blocks[i]["text"])

                def saved_state() -> tuple[list[str], int]:
                    frame = viewer.frame()
                    return _texts(frame.evaluate(BLOCKS_JS)), count_ink(frame)

                # The editor must show all saved ink, or "before" would miss strokes.
                ink = saved_state()[1]
                before = poll(lambda: page_state(frame), lambda st: st[1] >= ink, tries=6)
                if before[1] < ink:
                    raise RuntimeError("The editor did not load all ink; nothing was changed.")
                _delete_block(page, frame, i, before, saved_state)
            elif action == "paste":
                _click_below_content(page, frame)
            if plain is not None:
                _paste(page, rich, plain)

            key = " ".join(comparable(plain).split()[:8]) if plain else None  # its start

            def done(texts: list[str]) -> bool:
                new_ok = key is None or any(key in t for t in texts)
                old_gone = old is None or old == comparable(plain or "") or old not in texts
                return new_ok and old_gone

            def saved_texts() -> list[str]:
                return [comparable(b["text"]) for b in viewer.frame().evaluate(BLOCKS_JS)]

            texts = poll(saved_texts, done)
            if not done(texts):
                raise RuntimeError(
                    "OneNote did not save the change within 3 minutes; the page is unchanged "
                    "or half done. Look with: onegrab text check --url ..."
                )
            on_status("Saved: a fresh browser shows the change.")
            time.sleep(5)
        finally:
            viewer.close()


def _select_block(page, frame, i: int) -> None:
    """Select the whole block i, the way a person does: click into it, then Ctrl+A until
    the block is selected. Each Ctrl+A selects more (line, block, whole page with ink),
    so stop at the first one that selects the block."""
    line = frame.locator(".OutlineContent").nth(i).locator(".OutlineElement").first
    box = line.bounding_box()
    page.mouse.click(box["x"] + min(40, box["width"] / 2), box["y"] + box["height"] / 2)
    time.sleep(1)
    for _ in range(2):
        page.keyboard.press("Control+A")
        time.sleep(1)
        state = frame.evaluate(BLOCKS_JS)
        if state[i]["selected"]:
            break
    if not state[i]["selected"] or any(b["selected"] for j, b in enumerate(state) if j != i):
        page.keyboard.press("Escape")
        raise RuntimeError("Could not select exactly that block; nothing was changed.")


def _texts(blocks: list[dict]) -> list[str]:
    return sorted(t for t in (comparable(b["text"]) for b in blocks) if t)


def page_state(frame) -> tuple[list[str], int]:
    """Non-empty text blocks (sorted) and ink strokes, as the editor shows them."""
    return _texts(frame.evaluate(BLOCKS_JS)), count_ink(frame)


def unexpected_loss(before: tuple[list[str], int], after: tuple[list[str], int], gone: str):
    """What a delete took besides the block gone, or None if it took nothing else."""
    rest = list(before[0])
    if gone in rest:
        rest.remove(gone)
    # more ink elements are fine: after an undo the editor shows some strokes twice
    if after[0] == rest and after[1] >= before[1]:
        return None
    return f"{before[1] - after[1]} ink strokes, text {before[0]} -> {after[0]}"


def _delete_block(page, frame, i: int, before, saved_state) -> None:
    """Delete block i and nothing else: compare the page before and after, and undo
    with Ctrl+Z if anything else went (a selection can reach the whole page). before is
    page_state() now; saved_state() reads the page as saved, to confirm an undo."""
    gone = comparable(frame.evaluate(BLOCKS_JS)[i]["text"])
    _select_block(page, frame, i)
    page.keyboard.press("Delete")
    time.sleep(3)
    loss = unexpected_loss(before, page_state(frame), gone)
    if loss is None:
        return
    page.keyboard.press("Control+Z")
    time.sleep(3)
    # wait until the undo is saved: closing the browser earlier would lose it
    restored = poll(saved_state, lambda st: unexpected_loss(before, st, "") is None)
    if unexpected_loss(before, restored, "") is None:
        raise RuntimeError(
            f"Delete took more than the block ({loss}); undone with Ctrl+Z, saved page as before."
        )
    raise RuntimeError(
        f"Delete took more than the block ({loss}) and Ctrl+Z did not restore it. "
        "Restore the page in OneNote: Ansicht > Seitenversionen."
    )


def _frame_top(frame) -> float:
    return frame.frame_element().bounding_box()["y"]


def _click_below_content(page, frame) -> None:
    """Put the cursor on empty page space under all text and ink; pasting starts a block."""
    title = frame.locator(".TitleOutline").first.bounding_box()
    page.mouse.click(title["x"] + 10, _frame_top(frame) + frame.evaluate(BOTTOM_JS) + 40)
    time.sleep(2)


def _paste(page, rich: str, plain: str) -> None:
    # OneNote ignores synthetic paste events; a real clipboard plus Ctrl+V works.
    page.bring_to_front()
    page.evaluate(
        """async ([html, txt]) => navigator.clipboard.write([new ClipboardItem({
            'text/html': new Blob([html], {type: 'text/html'}),
            'text/plain': new Blob([txt], {type: 'text/plain'})})])""",
        [rich, plain],
    )
    page.keyboard.press("Control+V")
    time.sleep(8)
