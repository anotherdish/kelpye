"""The terminal Commands (``plugins/terminal.py``)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from kelpye.interfaces.hosts.location import LOCAL, HostId, host_id
from kelpye_core_plugins.editing.interfaces import Editing
from kelpye_core_plugins.terminal.interfaces import (
    OPEN_FILE_IN,
    TERMINAL,
    TERMINAL_COPY,
    TERMINAL_COPY_MODE,
    TERMINAL_DEFAULT,
    TERMINAL_INPUT,
    TERMINAL_MODE,
    TERMINAL_MOUSE,
    TERMINAL_NEW,
    TERMINAL_OPEN_LINK,
    TERMINAL_PASTE,
    TERMINAL_READ_ONLY,
    TERMINAL_RESTART,
    TERMINAL_QUOTE,
    TERMINAL_SEND_KEY,
)
from kelpye.interfaces.runtime.command import CommandContext, Invocation, MouseRegion, command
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
from kelpye_core_plugins.terminal.implementations.default_terminal import DefaultTerminal
from kelpye_core_plugins.terminal.implementations.session import AGENT, Session
from kelpye_core_plugins.terminal.implementations.links import resolve_link
from kelpye_core_plugins.terminal.implementations.terminals import Terminals
from kelpye_core_plugins.terminal.interfaces.links import FileLink, UrlLink
from kelpye.interfaces.ui.notification import Ack, Level

WHEEL_ROWS = 3
_MOUSE = re.compile(r"(double-|triple-)?mouse-([0-9]+)(-release|-drag)?|wheel-(up|down|left|right)")
_WORD = re.compile(r"\S+")

# Commands that start a terminal or send its program input: run for an Agent Session, they set
# ``session.AGENT`` to its label.
_DRIVING = frozenset({TERMINAL_NEW, TERMINAL_DEFAULT, TERMINAL_INPUT, TERMINAL_SEND_KEY, TERMINAL_QUOTE, TERMINAL_PASTE,
                      TERMINAL_MOUSE})


def register(api: PluginApi, terms: Terminals, default: DefaultTerminal) -> None:
    browsers: dict[ViewId, tuple[Any, Embed[Browser]]] = {}
    pressed: dict[ViewId, tuple[int, int]] = {}  # the live screen's cell mouse-1 went down on

    def session(ctx: CommandContext, terminal: str | None = None) -> Session:
        if terminal is not None:
            return terms.named(terminal)
        s = terms.of(ctx.view.buffer)
        if s is None:
            raise ValueError(f"{ctx.view.buffer.name} isn't a terminal")
        return s

    def scroll(view: View, rows: int) -> None:
        view.scroll_rows(rows)
        api.service(Editing).keep_visible(view)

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
    async def terminal_new(ctx: CommandContext, host: str | None = None, cwd: str | None = None) -> str:
        """Start a terminal running ``terminal.shell`` on ``host`` in ``cwd``
        (default: ``Workspaces.working_root``, the Current Workspace's root,
        else home), go to it and return its name."""
        view = ctx.view if ctx.has_client else None
        root, _ = await api.workspaces.working_root(ctx if ctx.has_client else None,
                                                    host_id(host) if host is not None else None)
        start = await _cwd(api, root.host, cwd) if cwd is not None else root.path
        size = (view.width, view.height) if view is not None and view.width > 0 and view.height > 0 else None
        s = await terms.start(root.host, start, AGENT.get(), size)
        if view is not None:
            terms.sync(ctx.layout.show_buffer(s.buffer, view=view))
        return s.buffer.name

    @command(TERMINAL_DEFAULT, label="default terminal")
    async def terminal_default(ctx: CommandContext) -> str:
        """Go to the default terminal, starting it (or its ended shell) if
        needed, and return its name. It opens in the main area, or in the
        bottom dock while the main area shows a file or other text."""
        return await default.go(ctx)

    @command(TERMINAL_INPUT, label="to the program", internal=True)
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

    @command(TERMINAL_QUOTE, label="send next key")
    async def terminal_quote(ctx: CommandContext, terminal: str | None = None) -> None:
        """Send the next key typed to the terminal's program as it is, even one kelpye binds
        (C-h, M-SPC); C-g still quits."""
        s = session(ctx, terminal)
        key = await ctx.keyboard.read_key()
        data = s.engine.encode_key(key) if s.engine is not None else None
        if data:
            s.send(data)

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

    @command(TERMINAL_COPY, label="copy")
    def terminal_copy(ctx: CommandContext) -> None:
        """Copy the selected text to the clipboard and go back to the terminal;
        with nothing selected, only go back."""
        view, s = ctx.view, session(ctx)
        text = "\n".join(view.buffer.text.slice(sel.range) for sel in view.selections.selections
                         if not sel.range.empty)
        if text:
            ctx.set_clipboard(text)
        if s.state == "ended":  # no program to go back to
            view.select(SelectionSet.cursor(view.selections.main.head))
        elif view.key_state != TERMINAL:
            s.leave_copy(view)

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
        await terms.restart(s)

    @command(TERMINAL_READ_ONLY, label="read-only", internal=True)
    def terminal_read_only(ctx: CommandContext) -> None:
        """Say that copy mode is read-only."""
        ctx.notify("Copy mode is read-only: i goes back to the terminal", Level.WARNING, ack=Ack.TRANSIENT)

    @command(TERMINAL_OPEN_LINK, label="open link")
    async def terminal_open_link(ctx: CommandContext, row: int | None = None, col: int | None = None,
                                 terminal: str | None = None) -> str:
        """Open the link at a terminal cell and return its target ("" if
        declined): ``row``/``col`` on the live screen as
        ``agent-terminal-screen-read`` counts them, else the cell clicked,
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
            if m.region is not MouseRegion.TEXT:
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
        opened = ctx.layout.place(b, api.settings.get(OPEN_FILE_IN, view), beside=view)
        if link.line is not None:
            text = b.text
            pos = text.clamp(Position(min(link.line, text.line_count) - 1, (link.col or 1) - 1))
            opened.select(SelectionSet.cursor(pos))
            opened.reveal(pos)
        ctx.notify(f"Opened {shown}")
        return loc.uri()

    @command(TERMINAL_MOUSE, label="mouse", internal=True)
    def terminal_mouse(ctx: CommandContext) -> None:
        """A mouse key: to the program if it asked for the mouse, else select or scroll in copy mode,
        which a drag, a double or triple click, or the wheel starts."""
        m, key = ctx.mouse, ctx.key
        if m is None or key is None:
            return
        found = _MOUSE.fullmatch(key.chord.key)
        s = terms.of(m.view.buffer)
        if found is None or s is None:
            return
        click, button, suffix, wheel = found.groups()
        view, pos = m.view, m.pos
        if view.key_state == TERMINAL:
            if button == "1" and suffix != "-drag":
                pressed.pop(view.id, None)
            if s.alive and s.engine is not None and m.region is MouseRegion.TEXT:
                kind = (MouseKind(f"wheel-{wheel}") if wheel else MouseKind.RELEASE if suffix == "-release"
                        else MouseKind.DRAG if suffix == "-drag" else MouseKind.PRESS)
                data = s.engine.encode_mouse(kind, int(button or 0), m.row, m.col, key.chord.mods & ~Mod.SHIFT)
                if data:
                    s.send(data)
                    return
            if wheel == "up":
                s.enter_copy(view)
                scroll(view, -WHEEL_ROWS)
            if button != "1" or suffix == "-release":
                return
            cell = (m.row, m.col)
            if not suffix and m.region is MouseRegion.TEXT:
                pressed[view.id] = cell
            start = pressed.get(view.id)
            if start is None or (not click and start == cell):
                return
            del pressed[view.id]
            s.enter_copy(view, start)
            pos = s.copy_position(cell)  # m.pos is from before copy mode's text
        if wheel in ("up", "down"):
            text = view.buffer.text
            shown = view.visible_rows()
            if wheel == "down" and s.alive and (not shown or shown[-1].end == text.clamp(Position(text.line_count, 0))):
                s.leave_copy(view)
                return
            scroll(view, WHEEL_ROWS if wheel == "down" else -WHEEL_ROWS)
            return
        if button != "1" or pos is None:
            return
        text = view.buffer.text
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
        pressed.pop(r.event.view, None)
        entry = browsers.pop(r.event.view, None)
        if entry is None:
            return
        buf, embed = entry
        embed.close()
        if api.buffers.get(buf.id) is buf:
            api.buffers.close(buf)

    api.add_middleware(which_agent)
    api.subscribe(ViewClosed, on_closed)
    for fn in (terminal_new, terminal_default, terminal_input, terminal_send_key, terminal_quote, terminal_paste,
               terminal_copy, terminal_copy_mode, terminal_mode,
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


async def _cwd(api: PluginApi, host: HostId, cwd: str) -> PurePosixPath:
    """``cwd`` with ``~`` expanded; a relative one is under home."""
    if not cwd or "\0" in cwd or any(ord(c) < 0x20 for c in cwd):
        raise ValueError("cwd must be a path without control characters")
    home = (await api.host(host)).home
    if cwd == "~" or cwd.startswith("~/"):
        return home / cwd[2:] if len(cwd) > 2 else home
    path = PurePosixPath(cwd)
    return path if path.is_absolute() else home / path
