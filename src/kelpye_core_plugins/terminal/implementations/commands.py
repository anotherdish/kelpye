"""The terminal Commands (``plugins/terminal.py``)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from kelpye.interfaces.hosts.location import LOCAL, HostId, host_id
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.terminal.interfaces import (
    OPEN_FILE_IN,
    TERMINAL,
    TERMINAL_COPY_MODE,
    TERMINAL_INPUT,
    TERMINAL_MODE,
    TERMINAL_MOUSE,
    TERMINAL_NEW,
    TERMINAL_OPEN_LINK,
    TERMINAL_PASTE,
    TERMINAL_READ_ONLY,
    TERMINAL_RESTART,
    TERMINAL_SEND_KEY,
)
from kelpye.interfaces.runtime.command import CommandContext, Invocation, Region, command
from kelpye.interfaces.runtime.events import EventRecord, ViewClosed
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import MouseKind
from kelpye.interfaces.ui.embed import Browser, Embed
from kelpye.interfaces.ui.keymap import Key, Mod, parse_keys
from kelpye.interfaces.ui.prompt import USER, PromptCancelled
from kelpye.interfaces.ui.view import Direction, View, ViewId
from kelpye_core_plugins.terminal.implementations import policy
from kelpye_core_plugins.terminal.implementations.session import AGENT, Session
from kelpye_core_plugins.terminal.implementations.links import resolve_link
from kelpye_core_plugins.terminal.implementations.terminals import Terminals
from kelpye_core_plugins.terminal.interfaces.links import FileLink, UrlLink

WHEEL_LINES = 3
_MOUSE = re.compile(r"(double-|triple-)?mouse-([0-9]+)(-release|-drag)?|wheel-(up|down|left|right)")
_WORD = re.compile(r"\S+")
_SIDES = {"right": Direction.RIGHT, "left": Direction.LEFT, "below": Direction.DOWN, "above": Direction.UP}

# Commands that start a terminal or send its program input: run for an Agent Session, they set
# ``session.AGENT`` to its label.
_DRIVING = frozenset({TERMINAL_NEW, TERMINAL_INPUT, TERMINAL_SEND_KEY, TERMINAL_PASTE, TERMINAL_MOUSE})


def register(api: PluginApi, terms: Terminals) -> None:
    browsers: dict[ViewId, tuple[Any, Embed[Browser]]] = {}

    def session(ctx: CommandContext, terminal: str | None = None) -> Session:
        if terminal is not None:
            return terms.named(terminal)
        s = terms.of(ctx.view.buffer)
        if s is None:
            raise ValueError(f"{ctx.view.buffer.name} isn't a terminal")
        return s

    def of_view(view: View) -> Session:
        s = terms.of(view.buffer)
        if s is None:
            raise ValueError(f"{view.buffer.name} isn't a terminal")
        return s

    async def which_agent(inv: Invocation, next: Callable[[Invocation], Awaitable[Any]]) -> Any:
        if inv.spec.name not in _DRIVING:
            return await next(inv)
        token = AGENT.set(terms.agent(inv.source))
        try:
            return await next(inv)
        finally:
            AGENT.reset(token)

    @command(TERMINAL_NEW, label="terminal")
    async def terminal_new(ctx: CommandContext, host: str | None = None, cwd: str | None = None,
                           name: str | None = None) -> str:
        """Start a terminal running ``terminal.shell`` on ``host`` (default:
        this Buffer's Host) in ``cwd`` (default: the Workspace root, else the
        Buffer's directory, else home), go to it and return its name.

        With ``name``, the terminal's Buffer is named exactly that, and if
        that terminal exists it is gone to instead (``host`` and ``cwd``
        ignored), its shell restarted first if it ended."""
        view = ctx.view if ctx.has_client else None
        existing = api.buffers.named(name) if name is not None else None
        if existing is not None:
            s = terms.of(existing)
            if s is None:
                raise ValueError(f"{name!r:.80} is open and isn't a terminal")
            if s.state == "ended":
                await restart(s)
        else:
            where: HostId = host_id(host) if host is not None else terms.default_host(view)
            start = await _cwd(api, where, cwd) if cwd is not None else await terms.default_cwd(where, view)
            size = (view.width, view.height) if view is not None and view.width > 0 and view.height > 0 else None
            s = await terms.start(where, start, AGENT.get(), size, name)
        if view is not None:
            terms.sync(ctx.layout.show_buffer(s.buffer, view=view))
        return s.buffer.name

    @command(TERMINAL_INPUT, label="to the program")
    def terminal_input(ctx: CommandContext, text: str | None = None, terminal: str | None = None) -> None:
        """Send the key pressed, the text typed, or ``text``, to the terminal's program."""
        s = session(ctx, terminal)
        if s.engine is None:
            return
        if text is not None:
            data = s.engine.encode_text(text)
        elif ctx.key is not None:
            data = s.engine.encode_key(ctx.key)
        elif ctx.text is not None:
            data = s.engine.encode_text(ctx.text)
        else:
            data = None
        if data:
            s.send(data)

    @command(TERMINAL_SEND_KEY, label="send key")
    def terminal_send_key(ctx: CommandContext, keys: str, terminal: str | None = None) -> None:
        """Send ``keys`` (Emacs notation, e.g. ``C-c``) to the terminal's
        program, C-g included."""
        s = session(ctx, terminal)
        if s.engine is None:
            return
        out = b""
        for chord in parse_keys(keys):
            data = s.engine.encode_key(Key(chord, chord.key if chord.printable else None))
            if data is None:
                raise ValueError(f"a terminal can't send {keys!r}")
            out += data
        s.send(out)

    @command(TERMINAL_PASTE, label="paste to the program")
    async def terminal_paste(ctx: CommandContext, terminal: str | None = None) -> None:
        """Send the clipboard to the program, bracketed if it asked; a
        multi-line paste into a program that didn't ask is confirmed first."""
        s = session(ctx, terminal)
        text = await ctx.read_clipboard()
        if not text or s.engine is None:
            return
        lines = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").count("\n") + 1
        if lines > 1 and not s.engine.modes.bracketed_paste:
            if not await ctx.prompt.confirm(f"Paste {lines} lines into {s.buffer.name}, each run as typed? ",
                                            answerer=USER):
                return
        s.send(s.engine.encode_paste(text))

    @command(TERMINAL_COPY_MODE, label="copy mode")
    def terminal_copy_mode(view: View) -> None:
        """Copy mode: the scrollback and screen as read-only text, in evil's normal state."""
        of_view(view).enter_copy(view)

    @command(TERMINAL_MODE, label="back to the terminal")
    def terminal_mode(view: View) -> None:
        """Leave copy mode: keys go to the program again."""
        of_view(view).leave_copy(view)

    @command(TERMINAL_RESTART, label="restart shell")
    async def terminal_restart(view: View) -> None:
        """Start a new shell in the last directory the old one reported. Refused while one runs."""
        s = of_view(view)
        if s.state != "ended":
            raise ValueError(f"{s.buffer.name}: the shell is still running")
        await restart(s)

    async def restart(s: Session) -> None:
        await terms.as_plugin(s.start(None))
        for v in list(s.views()):
            if v.key_state == NORMAL:
                s.leave_copy(v)

    @command(TERMINAL_READ_ONLY, label="read-only")
    def terminal_read_only(ctx: CommandContext) -> None:
        """Say that copy mode is read-only."""
        ctx.message("Copy mode is read-only: i goes back to the terminal")

    @command(TERMINAL_OPEN_LINK, label="open link")
    async def terminal_open_link(ctx: CommandContext, row: int | None = None, col: int | None = None,
                                 terminal: str | None = None) -> str:
        """Open the link at a terminal cell and return its target ("" if
        declined): ``row``/``col`` on the live screen as
        ``agent-terminal-read-screen`` counts them, else the cell clicked,
        else point in copy mode. http(s) opens in a Browser after a
        confirmation; a file opens as a Buffer on the terminal's Host, placed
        by ``terminal.open_file_in``."""
        if (row is None) != (col is None):
            raise ValueError("give both row and col, or neither")
        m = ctx.mouse if terminal is None else None
        view = m.view if m is not None else ctx.view
        s = terms.named(terminal) if terminal is not None else of_view(view)
        at: tuple[int, int] | Position
        if row is not None and col is not None:
            at = (row, col)
        elif m is not None and view.key_state == TERMINAL:
            if m.region not in (Region.EMBED, Region.TEXT):
                raise ValueError("no link here")
            at = (m.row, m.col)
        elif m is not None:
            if m.pos is None:
                raise ValueError("no link here")
            at = m.pos
        elif view.buffer is s.buffer and view.key_state != TERMINAL:
            at = view.selections.main.head
        else:
            raise ValueError("give row and col: there is no point outside copy mode")
        with api.span("terminal.open-link", live=not isinstance(at, Position), local=s.host_id == LOCAL) as span:
            link = resolve_link(*s.link_input(at), s.link_base())
            if link is None:
                raise ValueError("no link here")
            span.set("url", isinstance(link, UrlLink))
            span.set("osc8", isinstance(link, FileLink) and link.source == "osc8")
            if isinstance(link, UrlLink):
                return await _open_url(ctx, view, link.url)
            return await _open_file(ctx, view, s, link)

    async def _open_url(ctx: CommandContext, view: View, target: str) -> str:
        url = urlsplit(target)
        if not _plain_host(url.netloc):
            # Userinfo (https://good.example<padding>@evil.example) or a host with characters the
            # prompt can't show would let the shown target name a different site than the one opened.
            raise ValueError("can't open a link whose host isn't plain ASCII without user info")
        shown = _shown(target)
        if not await _confirm(ctx, f"Open {shown} ? "):
            return ""
        embed = api.embed(Browser(target, alt=shown))
        buf = api.buffers.create(f"*browser: {policy.display(url.netloc, 64)}*", type=SPECIAL, text=shown,
                                 listed=False, read_only=True)
        opened = ctx.layout.open(buf, beside=view, side=Direction.RIGHT, focus=True)
        opened.set_embed(embed)
        browsers[opened.id] = (buf, embed)
        return target

    async def _open_file(ctx: CommandContext, view: View, s: Session, link: FileLink) -> str:
        if s.cwd_elsewhere:
            raise ValueError(f"the shell's directory is on {policy.display(s.cwd_host, 64)}, not {s.host_id}: "
                             "its files can't be opened from here yet")
        loc = link.location
        shown = _shown(f"{loc.host}:{loc.path}")
        if not link.text_matches and not await _confirm(ctx, f"Open {shown} ? "):
            return ""
        name, where = policy.display(loc.path.name or "/", 255), policy.display(str(loc.path.parent), 255)
        try:
            b = await api.buffers.open(loc, create=False)
        except FileNotFoundError:
            raise FileNotFoundError(f"{name} doesn't exist (in {where})") from None
        except IsADirectoryError:
            raise IsADirectoryError(f"{name} is a directory (in {where})") from None
        layout = ctx.layout
        opened = next((v for v in layout.views() if v.buffer is b), None)
        if opened is not None:
            layout.focus(opened)
        else:
            placement = api.settings.get(OPEN_FILE_IN, view)
            if placement == "replace":
                view.show(b)
                opened = view
                if layout.active is not view:
                    layout.focus(view)
            elif placement == "tab":
                opened = layout.open_tab(b, beside=view)
            else:
                opened = layout.open(b, beside=view, side=_SIDES[placement])
        if link.line is not None:
            text = b.text
            pos = text.clamp(Position(min(link.line, text.line_count) - 1, (link.col or 1) - 1))
            opened.select(SelectionSet.cursor(pos))
            opened.reveal(pos)
        ctx.message(f"Opened {shown}")
        return loc.uri()

    @command(TERMINAL_MOUSE, label="mouse")
    def terminal_mouse(ctx: CommandContext) -> None:
        """A mouse key: to the program if it asked for the mouse, else select or scroll in copy mode."""
        m, key = ctx.mouse, ctx.key
        if m is None or key is None:
            return
        found = _MOUSE.fullmatch(key.chord.key)
        s = terms.of(m.view.buffer)
        if found is None or s is None:
            return
        click, button, suffix, wheel = found.groups()
        view = m.view
        if view.key_state == TERMINAL:
            if s.alive and s.engine is not None and m.region in (Region.EMBED, Region.TEXT):
                kind = (MouseKind(f"wheel-{wheel}") if wheel else MouseKind.RELEASE if suffix == "-release"
                        else MouseKind.DRAG if suffix == "-drag" else MouseKind.PRESS)
                data = s.engine.encode_mouse(kind, int(button or 0), m.row, m.col, key.chord.mods & ~Mod.SHIFT)
                if data:
                    s.send(data)
                    return
            if wheel == "up":
                s.enter_copy(view)
                _scroll(view, -WHEEL_LINES)
            elif not wheel and not suffix and ctx.layout.active is not view:
                ctx.layout.focus(view)
            return
        if wheel in ("up", "down"):
            text = view.buffer.text
            if wheel == "down" and view.top_line + view.height >= text.line_count and s.alive:
                s.leave_copy(view)
                return
            _scroll(view, WHEEL_LINES if wheel == "down" else -WHEEL_LINES)
            return
        if button != "1" or m.pos is None:
            return
        if ctx.layout.active is not view:
            ctx.layout.focus(view)
        pos, text = m.pos, view.buffer.text
        if suffix == "-drag":
            view.select(SelectionSet((Selection(view.selections.main.anchor, pos),)))
        elif click == "double-":
            line = text.line(pos.line)
            word = next((w for w in _WORD.finditer(line) if w.start() <= pos.col < w.end()), None)
            if word is not None:
                view.select(SelectionSet((Selection(Position(pos.line, word.start()),
                                                    Position(pos.line, word.end())),)))
        elif click == "triple-":
            view.select(SelectionSet((Selection(Position(pos.line, 0), Position(pos.line, len(text.line(pos.line)))),)))
        elif not suffix:
            view.select(SelectionSet.cursor(pos))

    def on_closed(r: EventRecord[ViewClosed]) -> None:
        entry = browsers.pop(r.event.view, None)
        if entry is None:
            return
        buf, embed = entry
        embed.close()
        if api.buffers.get(buf.id) is buf:
            api.buffers.close(buf)

    api.add_middleware(which_agent)
    api.subscribe(ViewClosed, on_closed)
    for fn in (terminal_new, terminal_input, terminal_send_key, terminal_paste, terminal_copy_mode, terminal_mode,
               terminal_restart, terminal_read_only, terminal_open_link, terminal_mouse):
        api.register_command(fn)


MAX_SHOWN_LINK = 512


async def _confirm(ctx: CommandContext, label: str) -> bool:
    """Ask the user; cancelling declines."""
    try:
        return await ctx.prompt.confirm(label, answerer=USER)
    except PromptCancelled:
        return False


def _shown(target: str) -> str:
    shown = policy.display(target, MAX_SHOWN_LINK)
    return shown if shown == target else shown + " [...]"


def _plain_host(netloc: str) -> bool:
    return bool(netloc) and "@" not in netloc and netloc.isascii() and netloc.isprintable() and " " not in netloc


def _scroll(view: View, lines: int) -> None:
    top = min(max(view.top_line + lines, 0), max(view.buffer.text.line_count - 1, 0))
    view.scroll_to(top)
    head = view.selections.main.head
    bottom = top + max(view.height, 1) - 1
    if not top <= head.line <= bottom:
        line = top if head.line < top else min(bottom, view.buffer.text.line_count - 1)
        view.select(SelectionSet.cursor(view.buffer.text.clamp(Position(line, head.col))))


async def _cwd(api: PluginApi, host: HostId, cwd: str) -> PurePosixPath:
    """``cwd`` with ``~`` expanded; a relative one is under home."""
    if not cwd or "\0" in cwd or any(ord(c) < 0x20 for c in cwd):
        raise ValueError("cwd must be a path without control characters")
    home = (await api.host(host)).home
    if cwd == "~" or cwd.startswith("~/"):
        return home / cwd[2:] if len(cwd) > 2 else home
    path = PurePosixPath(cwd)
    return path if path.is_absolute() else home / path
