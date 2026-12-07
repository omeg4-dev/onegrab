"""Command-line interface for onegrab."""

from __future__ import annotations

import argparse
import json
import random
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import date
from pathlib import Path

import uvicorn

from onegrab.auth import login
from onegrab.convert import run_doctor
from onegrab.dates import exam_window, load_exams, save_exams
from onegrab.demo import FakeTransport
from onegrab.export import export_sections, select_sections
from onegrab.models import Event
from onegrab.server import create_app
from onegrab.service import OneGrab
from onegrab.sync import safe_join


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for onegrab CLI."""
    if argv is None:
        argv = sys.argv[1:]

    parser = argparse.ArgumentParser(
        prog="onegrab",
        description="Scrape and archive OneNote notebooks from SharePoint/OneDrive.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. login
    login_parser = subparsers.add_parser("login", help="Interactive sign-in via browser.")
    login_parser.add_argument("url", help="SharePoint or OneDrive site URL.")

    # 2. discover
    discover_parser = subparsers.add_parser("discover", help="Discover notebooks at site.")
    discover_parser.add_argument("url", help="SharePoint or OneDrive site URL.")
    discover_parser.add_argument(
        "--recycle-bin", action="store_true", help="Include OneNote recycle bin."
    )
    discover_parser.add_argument(
        "--json", dest="as_json", action="store_true", help="Output as JSON."
    )

    # 3. sync
    sync_parser = subparsers.add_parser("sync", help="Incrementally synchronize notebooks.")
    sync_parser.add_argument("url", help="SharePoint or OneDrive site URL.")
    sync_parser.add_argument(
        "--notebook",
        dest="notebooks",
        action="append",
        default=None,
        help="Notebook name to sync (repeatable).",
    )
    sync_parser.add_argument("--out", default=None, help="Output directory.")
    sync_parser.add_argument(
        "--no-convert", action="store_true", help="Skip HTML/Markdown conversion."
    )
    sync_parser.add_argument(
        "--force-convert", action="store_true", help="Force re-conversion of all sections."
    )
    sync_parser.add_argument(
        "--recycle-bin", action="store_true", help="Include OneNote recycle bin."
    )
    sync_parser.add_argument(
        "--check", action="store_true", help="Plan only, do not download."
    )

    # 4. list
    list_parser = subparsers.add_parser("list", help="List local notebooks.")
    list_parser.add_argument("--out", default=None, help="Output directory.")
    list_parser.add_argument(
        "--json", dest="as_json", action="store_true", help="Output as JSON."
    )

    # 5. search
    search_parser = subparsers.add_parser("search", help="Search archived notes.")
    search_parser.add_argument("query", help="Search terms.")
    search_parser.add_argument("--out", default=None, help="Output directory.")
    search_parser.add_argument("--notebook", dest="slug", default=None, help="Limit to slug.")
    search_parser.add_argument(
        "--json", dest="as_json", action="store_true", help="Output as JSON."
    )

    # 6. doctor
    subparsers.add_parser("doctor", help="Check system dependencies and tools.")

    # 7. install-browser
    subparsers.add_parser(
        "install-browser", help="Download the Chromium build used for the sign-in window."
    )

    subparsers.add_parser(
        "install-converter",
        help="Build the one2html converter onegrab needs (requires Rust, about a minute).",
    )

    # 8. serve
    serve_parser = subparsers.add_parser("serve", help="Start local web server and UI.")
    serve_parser.add_argument("--out", default=None, help="Output directory.")
    serve_parser.add_argument(
        "--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)."
    )
    serve_parser.add_argument(
        "--port", type=int, default=8765, help="Port to bind (default: 8765, 0 for free port)."
    )
    serve_parser.add_argument(
        "--demo", default=None, help="Sample directory for demo mode."
    )
    serve_parser.add_argument(
        "--no-open", dest="no_open", action="store_true", help="Do not open browser."
    )

    # 9. dates
    dates_parser = subparsers.add_parser("dates", help="Manage per-notebook exam dates.")
    dates_parser.add_argument("slug", help="Notebook slug.")
    dates_parser.add_argument("--out", default=None, help="Output directory.")
    dates_group = dates_parser.add_mutually_exclusive_group()
    dates_group.add_argument("--add", metavar="YYYY-MM-DD", help="Add or update an exam date.")
    dates_group.add_argument("--remove", metavar="YYYY-MM-DD", help="Remove an exam date.")
    dates_parser.add_argument("--label", default="", help="Optional label for --add.")

    # 10. export
    export_parser = subparsers.add_parser("export", help="Export selected sections to a folder.")
    export_parser.add_argument("slug", help="Notebook slug.")
    export_parser.add_argument("--to", default=None, help="Target export directory.")
    export_parser.add_argument(
        "--section",
        dest="sections",
        action="append",
        default=[],
        help="Section or group prefix to include (repeatable).",
    )
    export_parser.add_argument(
        "--from", dest="date_from", default=None, help="Start date (YYYY-MM-DD)."
    )
    export_parser.add_argument(
        "--until", dest="date_until", default=None, help="End date, exclusive (YYYY-MM-DD)."
    )
    export_parser.add_argument(
        "--since-last-exam",
        action="store_true",
        help="Use exam window (from last exam <= today until next exam).",
    )
    export_parser.add_argument(
        "--format",
        choices=("html", "md", "both"),
        default="both",
        help="Output formats to copy (default: both).",
    )
    export_parser.add_argument(
        "--list",
        dest="list_only",
        action="store_true",
        help="List matching sections and date spans without exporting.",
    )
    export_parser.add_argument("--out", default=None, help="Output directory.")

    # 11. app
    app_parser = subparsers.add_parser("app", help="Open onegrab in its own app window.")
    app_parser.add_argument("--out", default=None, help="Output directory.")

    # 12. install-desktop
    desktop_parser = subparsers.add_parser(
        "install-desktop", help="Install or remove a desktop app-launcher entry."
    )
    desktop_parser.add_argument(
        "--uninstall", action="store_true", help="Remove the desktop entry and icon."
    )

    # 13. handwriting
    hw_parser = subparsers.add_parser(
        "handwriting", help="Learn your handwriting and write text into OneNote as pen ink."
    )
    hw_sub = hw_parser.add_subparsers(dest="hw_command", required=True)
    hw_sub.add_parser("template", help="Show what to write with the pen on the template page.")
    learn_parser = hw_sub.add_parser(
        "learn", help="Learn from the synced template page, or from notes with a transcript."
    )
    learn_parser.add_argument(
        "page", nargs="?", help="Title of the synced template page, or its HTML file."
    )
    learn_parser.add_argument(
        "--notes", metavar="TRANSCRIPT", default=None,
        help="Learn from ordinary notes instead: a transcript file (see handwriting lines).",
    )
    learn_parser.add_argument("--out", default=None, help="Output directory.")
    lines_parser = hw_sub.add_parser(
        "lines", help="Number the handwritten lines of a page, to write a transcript."
    )
    lines_parser.add_argument("page", help="Title of a synced page, or its HTML file.")
    lines_parser.add_argument("--sheet", required=True, help="HTML file to save the sheet to.")
    lines_parser.add_argument(
        "--color", default=None, help="Only ink of this colour, e.g. '0, 140, 58'."
    )
    lines_parser.add_argument("--out", default=None, help="Output directory.")
    write_parser = hw_sub.add_parser("write", help="Write text into a OneNote page as ink.")
    write_parser.add_argument("text", nargs="?", default="-", help="Text, or - for stdin.")
    write_parser.add_argument("--file", default=None, help="Read the text from a file.")
    write_parser.add_argument("--url", default=None, help="Link to the OneNote page.")
    write_parser.add_argument(
        "--preview", metavar="SVG", default=None, help="Only save an SVG preview."
    )
    write_parser.add_argument(
        "--size", type=float, default=None, help="x-height in px (default: as learned)."
    )
    write_parser.add_argument("--width", type=float, default=620, help="Line width in px.")
    write_parser.add_argument(
        "--line-height", type=float, default=3.6, help="Line pitch in x-heights."
    )
    write_parser.add_argument("--color", choices=("black", "blue", "green", "red"))
    write_parser.add_argument("--x", type=float, default=0, help="px right of the title.")
    write_parser.add_argument("--y", type=float, default=60, help="px below the title.")
    write_parser.add_argument("--seed", type=int, default=None, help="Fix the jitter.")
    write_parser.add_argument(
        "--start", type=int, default=0, help="Skip strokes already written (resume)."
    )
    write_parser.add_argument(
        "--chunk", type=int, default=500, help="Strokes per chunk, counted after each."
    )
    write_parser.add_argument("--show", action="store_true", help="Show the browser.")
    write_parser.add_argument("--out", default=None, help="Output directory.")

    # 14. text
    text_parser = subparsers.add_parser(
        "text", help="Type text into a OneNote page; each change is checked before closing."
    )
    text_sub = text_parser.add_subparsers(dest="text_command", required=True)
    check_parser = text_sub.add_parser("check", help="List the text blocks of a page (read only).")
    check_parser.add_argument("--block", default=None, help="Print the block beginning so.")
    check_parser.add_argument("--screenshot", metavar="PNG", default=None)
    check_parser.add_argument("--json", dest="as_json", action="store_true")
    paste_parser = text_sub.add_parser("paste", help="Add an HTML file as a new block at the end.")
    replace_parser = text_sub.add_parser("replace", help="Replace a block by an HTML file.")
    delete_parser = text_sub.add_parser("delete", help="Delete a block.")
    for sub in (check_parser, paste_parser, replace_parser, delete_parser):
        sub.add_argument("--url", required=True, help="Link to the OneNote page.")
        sub.add_argument("--show", action="store_true", help="Show the browser.")
    for sub in (replace_parser, delete_parser):
        sub.add_argument("--block", required=True, help="Text the block begins with.")
    for sub in (paste_parser, replace_parser):
        sub.add_argument("--html", required=True, help="HTML file; <mark> becomes yellow.")

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)

    if args.command == "login":
        ok = login(args.url, on_status=print)
        if ok:
            print("Logged in.")
            return 0
        print("Login timed out.")
        return 1

    if args.command == "handwriting":
        return _handwriting(args)

    if args.command == "text":
        return _text(args)

    if args.command == "install-browser":
        return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])

    if args.command == "install-converter":
        from onegrab.converter_build import install_converter

        try:
            install_converter(print)
        except RuntimeError as exc:
            print(f"Error: {exc}")
            return 1
        return 0

    if args.command == "doctor":
        doc = run_doctor()
        print(f"one2html: {doc['one2html'] or 'not found'}")
        if not doc["one2html"]:
            print("  install it with: onegrab install-converter")
        elif not doc["one2html_patched"]:
            print("  this converter fails on some notebooks; for the fixed build run:")
            print("  onegrab install-converter")
        print(
            f"onegrab-toc: {doc['onegrab_toc'] or 'not found (run onegrab install-converter)'}"
        )
        print(f"Playwright browser: {'installed' if doc['playwright_browser'] else 'missing'}")
        if not doc["playwright_browser"]:
            print("  install it with: onegrab install-browser")
        print(f"Profile directory: {doc['profile_dir']}")
        return 0

    if args.command == "serve":
        is_demo = bool(args.demo)
        if is_demo:
            sample_dir = Path(args.demo).resolve()
            out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="onegrab-demo-"))

            def transport_factory():
                return nullcontext(
                    FakeTransport.from_directory(
                        sample_dir, site_url="https://demo.sharepoint.example/sites/Demo"
                    )
                )

            og = OneGrab(out_dir=out_dir, transport_factory=transport_factory)
        else:
            out_dir = Path(args.out) if args.out else None
            og = OneGrab(out_dir=out_dir)

        is_loopback = args.host in ("127.0.0.1", "localhost", "::1")
        if not is_loopback:
            print("Warning: Binding to a non-loopback interface without authentication.")

        app = create_app(og, demo=is_demo, skip_host_check=not is_loopback)

        sock = socket.socket(
            socket.AF_INET if ":" not in args.host else socket.AF_INET6, socket.SOCK_STREAM
        )
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((args.host, args.port))
        sock.listen(128)
        bound_port = sock.getsockname()[1]
        url = f"http://{args.host}:{bound_port}/"
        print(f"Serving at {url}")
        sys.stdout.flush()

        if not args.no_open:
            threading.Timer(0.2, lambda: webbrowser.open(url)).start()

        cfg = uvicorn.Config(app, log_level="info")
        srv = uvicorn.Server(cfg)
        try:
            srv.run(sockets=[sock])
        finally:
            sock.close()
        return 0

    if args.command == "discover":
        og = OneGrab()
        discovered = og.discover(args.url, include_recycle_bin=args.recycle_bin)
        if args.as_json:
            print(json.dumps([nb.to_dict() for nb in discovered], indent=2))
        else:
            if not discovered:
                print("No notebooks found.")
            for nb in discovered:
                print(f"{nb.name}: {nb.sections} sections ({nb.size} bytes) in {nb.folder}")
        return 0

    if args.command == "list":
        out_dir = Path(args.out) if args.out else None
        og = OneGrab(out_dir=out_dir)
        nbs = og.library()
        if args.as_json:
            print(json.dumps([nb.to_dict() for nb in nbs], indent=2))
        else:
            if not nbs:
                print("No notebooks found.")
            else:
                for nb in nbs:
                    print(
                        f"{nb.slug} ({nb.name}): {nb.sections} sections, {nb.pages} pages, "
                        f"{nb.size} bytes, last synced: {nb.last_sync or 'never'}"
                    )
        return 0

    if args.command == "search":
        out_dir = Path(args.out) if args.out else None
        og = OneGrab(out_dir=out_dir)
        hits = og.search(args.query, slug=args.slug)
        if args.as_json:
            print(json.dumps([h.to_dict() for h in hits], indent=2))
        else:
            if not hits:
                print("No results found.")
            else:
                for h in hits:
                    print(f"[{h.notebook}] {h.section} > {h.title}")
                    print(f"  {h.snippet}")
                    print(f"  {h.md_path}")
        return 0

    if args.command == "sync":
        out_dir = Path(args.out) if args.out else None
        og = OneGrab(out_dir=out_dir)
        cancel_event = threading.Event()

        def sigint_handler(signum: int, frame: object) -> None:
            cancel_event.set()

        prev_handler = signal.signal(signal.SIGINT, sigint_handler)
        try:

            def on_event(ev: Event) -> None:
                if ev.kind == "download":
                    print(f"[{ev.done}/{ev.total}] {ev.section}")
                elif ev.kind == "convert":
                    print(f"[convert {ev.done}/{ev.total}] {ev.section}")
                elif ev.kind == "plan":
                    print(f"Plan for {ev.notebook}: {ev.message}")
                elif ev.kind == "warning":
                    print(f"Warning: {ev.message}")
                elif ev.kind == "error":
                    print(f"Error: {ev.message}")

            results = og.sync(
                args.url,
                names=args.notebooks,
                include_recycle_bin=args.recycle_bin,
                only_check=args.check,
                convert=not args.no_convert and not args.check,
                force_convert=args.force_convert,
                progress=on_event,
                cancel=cancel_event,
            )

            for res in results:
                if args.check:
                    print(
                        f"{res.slug}: would download {res.to_download} "
                        f"({res.new} new, {res.changed} changed), unchanged {res.unchanged}"
                    )
                else:
                    print(
                        f"{res.slug}: downloaded {res.downloaded}, unchanged {res.unchanged}, "
                        f"vanished {res.vanished}, converted {res.converted}"
                    )
                for err in res.errors:
                    print(f"  Error: {err}")

            if cancel_event.is_set():
                return 130
            if any(r.login_expired or r.errors for r in results):
                return 1
            return 0
        finally:
            signal.signal(signal.SIGINT, prev_handler)

    if args.command == "dates":
        out_dir = Path(args.out) if args.out else None
        og = OneGrab(out_dir=out_dir)
        try:
            nb_dir = safe_join(og.out_dir, args.slug)
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1
        if not (nb_dir / "notebook.json").is_file() and not (nb_dir / "manifest.json").is_file():
            print(f"Notebook not found: {args.slug}")
            return 1

        exams = load_exams(nb_dir)
        if args.add:
            filtered = [e for e in exams if e["date"] != args.add]
            filtered.append({"date": args.add, "label": args.label})
            try:
                exams = save_exams(nb_dir, filtered)
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
            print(f"Added exam {args.add}" + (f" ({args.label})" if args.label else ""))
        elif args.remove:
            filtered = [e for e in exams if e["date"] != args.remove]
            if len(filtered) == len(exams):
                print(f"No exam found on {args.remove}")
                return 1
            exams = save_exams(nb_dir, filtered)
            print(f"Removed exam {args.remove}")
        else:
            if not exams:
                print("No exams recorded.")
            else:
                for ex in exams:
                    suffix = f"  {ex['label']}" if ex["label"] else ""
                    print(f"{ex['date']}{suffix}")

        w_from, w_until = exam_window(exams, date.today())
        print(
            f"Window: {w_from.isoformat() if w_from else 'none'} .. "
            f"{w_until.isoformat() if w_until else 'none'}"
        )
        return 0

    if args.command == "export":
        out_dir = Path(args.out) if args.out else None
        og = OneGrab(out_dir=out_dir)
        try:
            nb_dir = safe_join(og.out_dir, args.slug)
            manifest = og.manifest(args.slug)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}")
            return 1

        date_from: date | str | None = args.date_from
        date_until: date | str | None = args.date_until
        if args.since_last_exam:
            w_from, w_until = exam_window(load_exams(nb_dir), date.today())
            if w_from is None:
                print(
                    f"Error: no exam on or before today recorded for {args.slug}. "
                    "Add one with: onegrab dates"
                )
                return 1
            date_from = w_from
            if date_until is None:
                date_until = w_until

        try:
            rels = select_sections(
                manifest,
                prefixes=args.sections,
                date_from=date_from,
                date_until=date_until,
            )
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1

        if not rels:
            print("No matching sections selected.")
            return 1

        sec_by_rel = {
            s.get("rel"): s
            for s in manifest.get("sections", [])
            if isinstance(s, dict)
        }
        if args.list_only:
            for rel in rels:
                sec = sec_by_rel[rel]
                pages = sec.get("pages", [])
                created_dates = [p["created"] for p in pages if p.get("created")]
                updated_dates = [p["updated"] for p in pages if p.get("updated")]
                span_start = min(created_dates) if created_dates else "-"
                span_end = max(updated_dates) if updated_dates else "-"
                print(f"{rel} ({len(pages)} pages, {span_start} .. {span_end})")
            return 0

        if not args.to:
            print("Error: --to DIR is required unless --list is used.")
            return 1

        formats = ("html", "md") if args.format == "both" else (args.format,)
        target_dir = Path(args.to).expanduser()
        try:
            res = export_sections(
                og.out_dir,
                args.slug,
                rels,
                target_dir,
                formats=formats,
            )
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}")
            return 1

        mb = res["bytes"] / (1024 * 1024)
        print(
            f"Exported {res['sections']} sections ({res['pages']} pages, {mb:.1f} MB) "
            f"to {res['target']}"
        )
        return 0

    if args.command == "app":
        from onegrab.app import run_app

        out_dir = Path(args.out) if args.out else None
        return run_app(out_dir=out_dir)

    if args.command == "install-desktop":
        from onegrab.app import install_desktop, uninstall_desktop

        if args.uninstall:
            desktop_path, icon_path = uninstall_desktop()
            print(f"Removed {desktop_path}")
            print(f"Removed {icon_path}")
        else:
            desktop_path, icon_path = install_desktop()
            print(f"Installed {desktop_path}")
            print(f"Installed {icon_path}")
        return 0

    return 0


def _text(args: argparse.Namespace) -> int:
    from onegrab import textwriter as tw

    try:
        if args.text_command == "check":
            info = tw.check_page(args.url, headless=not args.show, screenshot=args.screenshot)
            if args.as_json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            elif args.block:
                print(info["blocks"][tw.find_block(info["blocks"], args.block)]["text"])
            else:
                print(f"Page: {info['title']}")
                for b in info["blocks"]:
                    print(f"  at {b['x']},{b['y']}  {tw.norm(b['text'])[:70]}")
            return 0
        html = Path(args.html).expanduser() if getattr(args, "html", None) else None
        tw.edit_page(
            args.url,
            args.text_command,
            block=getattr(args, "block", None),
            html_file=html,
            headless=not args.show,
        )
    except Exception as exc:  # noqa: BLE001 - report browser failures as one line
        print(f"Error: {exc}")
        return 1
    return 0


def _handwriting(args: argparse.Namespace) -> int:
    from onegrab import handwriting as hw

    out_dir = OneGrab(out_dir=Path(args.out) if getattr(args, "out", None) else None).out_dir
    lib_path = hw.default_library_path(out_dir)

    if args.hw_command == "template":
        print("Make a OneNote page called Handschrift-Vorlage and write these lines with the")
        print("pen in your normal handwriting, joined-up is fine. One sentence per line,")
        print("a little space between lines. Write the block two or three times for variety.")
        print()
        for line in hw.TEMPLATE_LINES:
            print("   " + line)
        print()
        print("Then: onegrab sync <notebook link>")
        print("      onegrab handwriting learn Handschrift-Vorlage")
        print("Notes you already wrote can join in: see onegrab handwriting lines.")
        return 0

    def page_file(page: str) -> Path | None:
        path = Path(page).expanduser()
        if path.is_file():
            return path
        hits = hw.find_page(out_dir, page)
        if not hits:
            print(f"Error: no synced page titled {page!r}. Run onegrab sync first.")
            return None
        if len(hits) > 1:
            print("Error: several pages have that title, pass the HTML file instead:")
            for h in hits:
                print(f"  {h}")
            return None
        return hits[0]

    if args.hw_command == "lines":
        path = page_file(args.page)
        if path is None:
            return 1
        lines = hw.notes_lines(path.read_text(encoding="utf-8"), args.color)
        Path(args.sheet).expanduser().write_text(hw.lines_sheet(lines), encoding="utf-8")
        print(f"{len(lines)} lines. Open {args.sheet} and write a transcript file like this:")
        print(f"  # page: {args.page}")
        if args.color:
            print(f"  # color: {args.color}")
        print("  L3: what line 3 says, letter for letter (# for a drawn arrow)")
        print("Leave out lines you cannot read. Then: onegrab handwriting learn --notes FILE")
        return 0

    if args.hw_command == "learn":
        if not args.page and not args.notes:
            print("Error: give the template page, --notes TRANSCRIPT, or both.")
            return 1
        pages = []
        if args.page:  # the template: its transcript is known
            path = page_file(args.page)
            if path is None:
                return 1
            lines = hw.notes_lines(path.read_text(encoding="utf-8"))
            texts = hw.template_texts(len(lines))
            if texts is None:
                print(
                    f"Error: found {len(lines)} written lines, expected "
                    f"{len(hw.TEMPLATE_LINES)} per block. Check them with: onegrab "
                    f"handwriting lines {args.page} --sheet lines.html"
                )
                return 1
            pages.append((lines, texts))
        try:
            if args.notes:
                for page, texts, color in hw.parse_transcript(
                    Path(args.notes).expanduser().read_text(encoding="utf-8")
                ):
                    path = page_file(page)
                    if path is None:
                        return 1
                    pages.append((hw.notes_lines(path.read_text(encoding="utf-8"), color), texts))
            lib, problems = hw.learn_notes(pages)
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1
        for p in problems:
            print(f"Warning: {p}")
        hw.save_library(lib, lib_path)
        chars = [k for k in lib["glyphs"] if len(k) == 1]
        print(
            f"Learned {len(chars)} characters and {len(lib['glyphs']) - len(chars)} "
            f"syllables or words, x-height {lib['x_height']} px. Saved to {lib_path}"
        )
        missing = hw.missing_chars("abcdefghijklmnopqrstuvwxyzäöüß" + hw.CAPITALS, lib)
        if missing:
            print("Not seen yet, text with these cannot be written: " + " ".join(missing))
        small = hw.written_small(lib)
        if small:
            print("Capitals not seen, written as small letters: " + " ".join(small))
        return 0

    if not lib_path.is_file():
        print("Error: no handwriting learned yet. Start with: onegrab handwriting template")
        return 1
    if not args.url and not args.preview:
        print("Error: give --url <page link> to write, or --preview FILE.svg to look first.")
        return 1
    if args.file:
        text = Path(args.file).expanduser().read_text(encoding="utf-8")
    elif args.text == "-":
        text = sys.stdin.read()
    else:
        text = args.text
    lib = hw.load_library(lib_path)
    # A fixed seed draws the same strokes again, which --start needs to resume a page.
    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    try:
        strokes = hw.layout(
            text.strip("\n"),
            lib,
            x_height=args.size,
            max_width=args.width,
            line_height=args.line_height,
            seed=seed,
        )
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    if not strokes:
        print("Error: nothing to write.")
        return 1

    if args.preview:
        svg = hw.to_svg(strokes, lib["color"], lib["width"])
        Path(args.preview).expanduser().write_text(svg, encoding="utf-8")
        print(f"Preview saved to {args.preview}")
    if args.url:
        from onegrab.inkwriter import write_ink

        print(f"{len(strokes)} strokes, seed {seed}. To resume: same text, --seed {seed} --start N")
        try:
            write_ink(
                args.url,
                strokes,
                color=args.color,
                offset=(args.x, args.y),
                start=args.start,
                chunk=args.chunk,
                headless=not args.show,
            )
        except Exception as exc:  # noqa: BLE001 - report browser failures as one line
            print(f"Error: {exc}")
            return 1
    return 0
