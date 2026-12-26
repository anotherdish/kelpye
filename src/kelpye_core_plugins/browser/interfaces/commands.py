"""The browser Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command


@abstract_command("browser-start", label="start browser", consequence="opens your browser")
async def browser_start() -> str:
    """Open the ``browser.default`` browser with the user's usual profile. If it is
    already running, it decides what that does, usually a new window.
    Returns which browser it was. Raises FileNotFoundError when it isn't
    installed."""
    ...


@abstract_command("browser-open", label="open in browser", consequence="opens a web page in your browser, signed in as you")
async def browser_open(url: str = ASKED) -> str:
    """Open ``url`` in the ``browser.default`` browser, starting it if needed.
    Only http and https URLs whose host is plain ASCII without user info,
    so the address shown is the site opened; ValueError for others. Returns
    the URL. Raises FileNotFoundError when the browser isn't installed."""
    ...


@abstract_command("browser-show", label="show browser access")
def browser_show() -> str:
    """Show, and return, how agents and the browser are connected: which browser
    ``browser.default`` means here, whether agents get it and if not what is
    missing, which running agents have it, and which need a
    ``session-restart``. Never says what is open in the browser."""
    ...
