"""The browser Commands."""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import urlsplit

from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, McpUnavailable
from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.browser.implementations import access, desktop
from kelpye_core_plugins.browser.interfaces import DEFAULT, MCP, MCP_SERVER, REMOTE_DEBUGGING_PAGE
from kelpye_core_plugins.browser.interfaces import commands as declared

LISTING = "*browser*"
_HOST = re.compile(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")


def check_url(url: str) -> str:
    """``url``, or ValueError unless every reader of it agrees which site it names."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("only http and https addresses open in the browser")
    if not _HOST.fullmatch(parts.netloc):
        raise ValueError("can't open an address whose host isn't plain ASCII without user info")
    if not url.isprintable() or " " in url:
        raise ValueError("can't open an address with spaces or control characters")
    return url


def register(api: PluginApi) -> None:
    def chosen() -> desktop.Browser:
        return desktop.browser(api.settings.get(DEFAULT))

    @implements(declared.browser_start)
    async def start_browser() -> str:
        b = chosen()
        await desktop.start(b)
        return b.name

    @implements(declared.browser_open)
    async def open_url(url: Annotated[str, Ask("Open in browser: ")]) -> str:
        await desktop.start(chosen(), check_url(url.strip()))
        return url.strip()

    def report() -> str:
        b, choice = chosen(), api.settings.get(DEFAULT)
        lines = [f"Browser: {b.name} (browser.default is {choice.value})"]
        if not api.settings.get(MCP):
            lines.append("Agents: no access (browser.mcp is off)")
        else:
            try:
                access.server(api)
                lines += ["Agents: those kelpye starts on this machine can control it",
                          f"  Chrome must allow it: turn it on at {REMOTE_DEBUGGING_PAGE}; it asks when an agent connects"]
            except McpUnavailable as e:
                lines.append(f"Agents: no access: {e}")

        def names(sessions: list[AgentSessionInfo]) -> str:
            return ", ".join(s.label for s in sessions) or "none"

        have = [s for s in api.agent_sessions.live()
                if s.conversation is not None and MCP_SERVER in s.conversation.mcp_servers]
        lines += [f"Running with access: {names(have)}",
                  f"Out of date until session-restart: {names(list(api.agent_sessions.outdated()))}"]
        return "\n".join(lines) + "\n"

    @implements(declared.browser_show)
    def show_browser(ctx: CommandContext) -> str:
        text = report()
        b = api.buffers.named(LISTING)
        if b is None:
            b = api.buffers.create(LISTING, text=text, read_only=True)
        else:
            last = b.text.line_count - 1
            b.apply([TextEdit(Range(Position(0, 0), Position(last, len(b.text.line(last)))), text)])
        if ctx.has_client and ctx.view.buffer is not b:
            ctx.view.show(b)
        return text

    for fn in (start_browser, open_url, show_browser):
        api.register_command(fn)


__all__ = ["check_url", "register"]
