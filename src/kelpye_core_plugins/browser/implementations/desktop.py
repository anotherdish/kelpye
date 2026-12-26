"""The desktop's browsers: which is the default, and starting one.

The default is read from the ``mimeapps.list`` files, as the XDG MIME
Applications specification orders them, rather than by running
``xdg-settings``: it is asked for on every Setting change.
"""

from __future__ import annotations

import asyncio
import configparser
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from kelpye_core_plugins.browser.interfaces import BrowserChoice

PROGRAMS = {
    BrowserChoice.CHROME: ("google-chrome-stable", "google-chrome"),
    BrowserChoice.FIREFOX: ("firefox", "firefox-esr"),
}
NAMES = {BrowserChoice.CHROME: "Chrome", BrowserChoice.FIREFOX: "Firefox"}
_ENTRIES = {
    "google-chrome.desktop": BrowserChoice.CHROME,
    "com.google.Chrome.desktop": BrowserChoice.CHROME,
    "firefox.desktop": BrowserChoice.FIREFOX,
    "firefox-esr.desktop": BrowserChoice.FIREFOX,
    "firefox_firefox.desktop": BrowserChoice.FIREFOX,
    "org.mozilla.firefox.desktop": BrowserChoice.FIREFOX,
}
FAILS_WITHIN = 1.0
"""Seconds in which a browser that can't start is taken to say so."""


@dataclass(frozen=True, slots=True)
class Browser:
    """``kind`` is CHROME or FIREFOX, or None for another one, known only by
    its desktop ``entry`` (None: the desktop names no default)."""

    kind: BrowserChoice | None
    entry: str | None = None

    @property
    def name(self) -> str:
        if self.kind is not None:
            return NAMES[self.kind]
        return "unknown" if self.entry is None else self.entry.removesuffix(".desktop")


def browser(choice: BrowserChoice) -> Browser:
    if choice is not BrowserChoice.SYSTEM:
        return Browser(choice)
    entry = _default_entry()
    return Browser(_ENTRIES.get(entry or ""), entry)


def _lists() -> Iterator[Path]:
    home = Path.home()
    desktops = [d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d and "/" not in d]

    def dirs(name: str, default: str) -> list[Path]:
        return [Path(p) for p in (os.environ.get(name) or default).split(":") if os.path.isabs(p)]

    config = [*dirs("XDG_CONFIG_HOME", str(home / ".config")), *dirs("XDG_CONFIG_DIRS", "/etc/xdg")]
    data = [*dirs("XDG_DATA_HOME", str(home / ".local/share")), *dirs("XDG_DATA_DIRS", "/usr/local/share:/usr/share")]
    for d in [*config, *(d / "applications" for d in data)]:
        yield from (d / f"{desktop}-mimeapps.list" for desktop in desktops)
        yield d / "mimeapps.list"


def _default_entry() -> str | None:
    for path in _lists():
        parser = configparser.RawConfigParser(strict=False, delimiters=("=",))
        try:
            parser.read_string(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, configparser.Error):
            continue
        value = parser.get("Default Applications", "x-scheme-handler/https", fallback="")
        if entry := next((e.strip() for e in value.split(";") if e.strip()), None):
            return entry
    return None


def program(*names: str) -> str | None:
    """The first of ``names`` on PATH, never through a relative entry, which
    would depend on the directory kelpye was started in."""
    path = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p))
    return next((found for n in names if (found := shutil.which(n, path=path)) is not None), None)


async def start(b: Browser, url: str | None = None) -> None:
    """Open ``b``, at ``url`` if given. Raises FileNotFoundError when it isn't
    installed, and RuntimeError when it fails at once."""
    await _launch(_argv(b, url))


def _argv(b: Browser, url: str | None) -> Sequence[str]:
    if b.kind is not None:
        found = program(*PROGRAMS[b.kind])
        if found is None:
            raise FileNotFoundError(f"{b.name} isn't installed (looked for {', '.join(PROGRAMS[b.kind])} on PATH)")
        return [found] if url is None else [found, url]
    opener = program("xdg-open") if url is not None else program("gtk-launch") if b.entry is not None else None
    if opener is None:
        raise FileNotFoundError("can't tell how to start your desktop's default browser: set browser.default")
    return [opener, url if url is not None else str(b.entry)]


async def _launch(argv: Sequence[str]) -> None:
    # Popen, not asyncio's: closing the loop would kill a browser that is still running.
    process = await asyncio.to_thread(
        subprocess.Popen, argv, cwd=Path.home(), start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    loop, ended = asyncio.get_running_loop(), asyncio.Event()

    def reap() -> None:
        process.wait()
        try:
            loop.call_soon_threadsafe(ended.set)
        except RuntimeError:
            pass  # kelpye exited first

    threading.Thread(target=reap, name="browser", daemon=True).start()
    try:
        await asyncio.wait_for(ended.wait(), FAILS_WITHIN)
    except TimeoutError:
        return
    if process.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited with status {process.returncode}")
