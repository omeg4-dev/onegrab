"""Authentication and persistent browser session."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

from onegrab.transport import PlaywrightTransport


def default_profile_dir() -> Path:
    """Return the default browser profile directory."""
    if env := os.environ.get("ONEGRAB_PROFILE"):
        return Path(env)
    if xdg := os.environ.get("XDG_DATA_HOME"):
        return Path(xdg) / "onegrab" / "profile"
    return Path.home() / ".local" / "share" / "onegrab" / "profile"


class Session:
    """Context manager for a persistent browser session."""

    def __init__(
        self,
        profile_dir: Path | str | None = None,
        headless: bool = True,
        playwright_factory: Any = None,
    ) -> None:
        self.profile_dir = Path(profile_dir) if profile_dir is not None else default_profile_dir()
        self.headless = headless
        self.playwright_factory = playwright_factory
        self._pw_cm: Any = None
        self._pw: Any = None
        self.context: Any = None

    def __enter__(self) -> Self:
        if self.playwright_factory is None:
            from playwright.sync_api import sync_playwright

            self._pw_cm = sync_playwright()
        else:
            self._pw_cm = self.playwright_factory()

        self._pw = self._pw_cm.__enter__()
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self.context = self._pw.chromium.launch_persistent_context(
                str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1400, "height": 900},
            )
            return self
        except Exception:
            if self._pw_cm is not None:
                self._pw_cm.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if self.context is not None:
                self.context.close()
        finally:
            if self._pw_cm is not None:
                self._pw_cm.__exit__(exc_type, exc_val, exc_tb)

    @property
    def playwright(self) -> Any:
        """The running Playwright instance, to launch a second, clean browser."""
        return self._pw

    def transport(self) -> PlaywrightTransport:
        """Return a PlaywrightTransport instance wrapping this session's context."""
        return PlaywrightTransport(self.context)


def login(
    site_url: str,
    profile_dir: Path | str | None = None,
    timeout_s: int = 600,
    on_status: Callable[[str], None] | None = None,
) -> bool:
    """Open a headed browser for manual sign-in and wait for authentication."""
    parts = urlsplit(site_url)
    tenant = f"{parts.scheme}://{parts.netloc}"
    probe_url = f"{tenant}/_api/web/currentuser"

    with Session(profile_dir=profile_dir, headless=False) as session:
        page = session.context.pages[0] if session.context.pages else session.context.new_page()
        if on_status:
            on_status(f"Opening {site_url} for login...")
        try:
            page.goto(site_url, timeout=60000)
        except Exception as exc:
            if on_status:
                on_status(f"Initial navigation note: {exc}")

        start_time = time.monotonic()
        while time.monotonic() - start_time < timeout_s:
            try:
                resp = session.context.request.get(
                    probe_url,
                    headers={"Accept": "application/json;odata=nometadata"},
                    timeout=10000,
                )
                if resp.status == 200:
                    if on_status:
                        on_status("Login successful.")
                    return True
            except Exception:
                pass
            time.sleep(2)

        if on_status:
            on_status("Login timed out.")
        return False


def is_logged_in(site_url: str, profile_dir: Path | str | None = None) -> bool:
    """Check if the persistent session is logged in and refresh tokens silently if needed."""
    with Session(profile_dir=profile_dir, headless=True) as session:
        return session.transport().refresh_login(site_url)
