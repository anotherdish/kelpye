"""The bundled ``browser`` Plugin's contract: the user's own browser, opened
from kelpye and, when they turn it on, controlled by the agents kelpye
launches.

``browser.default`` names the browser. Links and ``browser-start`` open it
whichever it is; agents can control only Chrome so far.

Agent access, off by default (``browser.mcp``):

- It is an offered MCP server (``MCP_SERVER``): Playwright's, connected to
  the Chrome already running. An agent sees and controls every tab and
  window there, signed in as the user. kelpye neither asks about nor logs
  what it does with them (``runtime/agent_sessions.py``).
- Chrome has its own consent: the user turns on remote debugging at
  ``REMOTE_DEBUGGING_PAGE``, and Chrome asks them when an agent connects.
- ``PLAYWRIGHT`` is a Requirement only while ``browser.mcp`` is on and the
  browser is Chrome, so nothing is installed, or asked about, before that.
- It is unavailable, with the reason, while the package isn't installed or
  the browser isn't Chrome. With ``system``, that is what the desktop says
  when the agent starts.

kelpye never closes the browser, nor any tab or window of it. The browser
kelpye starts isn't its child: it goes on when kelpye exits.
"""

from __future__ import annotations

from enum import StrEnum

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.requirement import NpmPackage

PLUGIN = "browser"
MCP_SERVER = "browser"
"""The offered MCP server's name, as agents see it."""
CONSEQUENCE = "lets agents see and control every tab and window of your Chrome, signed in as you"
REMOTE_DEBUGGING_PAGE = "chrome://inspect/#remote-debugging"
PLAYWRIGHT = NpmPackage("@playwright/mcp", "playwright-mcp", "lets agents control your Chrome (browser.mcp)")


class BrowserChoice(StrEnum):
    """``browser.default``."""

    SYSTEM = "system"  # the desktop's default browser, whichever that is
    CHROME = "chrome"
    FIREFOX = "firefox"


DEFAULT: Setting[BrowserChoice] = Setting(
    f"{PLUGIN}.default", BrowserChoice, BrowserChoice.CHROME,
    "The browser kelpye opens links in and agents control: chrome, firefox or system (your desktop's default). "
    "Agents can control only Chrome so far.",
    read_at="global", user_only=True, validate=BrowserChoice)
MCP: Setting[bool] = Setting(
    f"{PLUGIN}.mcp", bool, False,
    f"Whether agents kelpye launches get your browser. On, it {CONSEQUENCE}, without kelpye asking or logging. "
    "Running agents change only when restarted (session-restart).",
    read_at="global", user_only=True)
SETTINGS: tuple[Setting[BrowserChoice] | Setting[bool], ...] = (DEFAULT, MCP)
