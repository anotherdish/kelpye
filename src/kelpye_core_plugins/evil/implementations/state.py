"""evil's runtime state: Key States, insert sessions, dot repeat, marks,
jumps and visual Selections, per View and per actor.

Nothing here is configuration: it lives for the core's life and is open to
agents, whose runs carry their own actor, so an agent's ``.`` repeats the
agent's change and its edits never join the user's undo step.

Prompt Views keep no insert session and record nothing for ``.``, and a
secret prompt writes no register (see ``secret``).
"""

from __future__ import annotations

import asyncio
import contextvars
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.evil.implementations import motions as m
from kelpye_core_plugins.evil.implementations.registers import Registers, clipboard_text
from kelpye.interfaces.config.scope import ScopeKind
from kelpye.interfaces.config.settings import Setting
from kelpye_core_plugins.editing.interfaces import Editing
from kelpye_core_plugins.evil.interfaces import EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL, RegisterValue
from kelpye.interfaces.runtime.command import CommandContext, Invocation, Next
from kelpye.interfaces.text.buffer import Buffer, BufferId, UndoHold
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.ui.view import View, ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

actor: contextvars.ContextVar[str] = contextvars.ContextVar("evil_actor", default="user")
"""The actor of the evil command running now, set by evil's middleware."""


def _one_of(*allowed: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if value not in allowed:
            raise ValueError(f"must be one of {allowed}")
        return value

    return check


def _escape_keys(value: Any) -> str:
    if not isinstance(value, str) or len(value) not in (0, 2) or not all(c.isprintable() and c != " " for c in value):
        raise ValueError("must be two printable characters, or empty")
    return value


def _between(low: float, high: float) -> Callable[[Any], float]:
    def check(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"must be from {low} to {high}")
        return float(value)

    return check


ESCAPE_KEYS: Setting[str] = Setting(
    "evil.escape_keys", str, "jk", "Two keys typed quickly in insert state that leave it, like ESC; '' for none.",
    read_at="view", validate=_escape_keys)
ESCAPE_DELAY: Setting[float] = Setting(
    "evil.escape_delay", float, 0.2, "Seconds within which the second escape key must follow the first.",
    read_at="view", workspace="always", validate=_between(0.05, 1.0))
CLIPBOARD: Setting[str] = Setting(
    "evil.clipboard", str, "unnamedplus",
    "unnamedplus: the unnamed register is the system clipboard. none: only \"+ and \"* reach it.",
    read_at="view", validate=_one_of("unnamedplus", "none"))
SEARCH_CASE: Setting[str] = Setting(
    "evil.search_case", str, "smart", "smart (sensitive only with an upper-case letter), sensitive or ignore.",
    read_at="view", workspace="always", validate=_one_of("smart", "sensitive", "ignore"))
SEARCH_WRAP: Setting[bool] = Setting(
    "evil.search_wrap", bool, True, "Searches continue from the other end of the Buffer.", read_at="view",
    workspace="always")
SEARCH_HIGHLIGHT: Setting[bool] = Setting(
    "evil.search_highlight", bool, True, "Highlight every match of the last search.", read_at="view",
    workspace="always")
SEARCH_MAX_HIGHLIGHTS: Setting[int] = Setting(
    "evil.search_max_highlights", int, 1000, "The most matches highlighted at once.", read_at="view",
    workspace="never")
SUBSTITUTE_MAX: Setting[int] = Setting(
    "evil.substitute_max", int, 100_000, "The most replacements one :s or :g makes.", read_at="view",
    workspace="never")
CONFIRM_FOREIGN_MACROS: Setting[bool] = Setting(
    "evil.confirm_foreign_macros", bool, False,
    "Ask before replaying a macro whose keys another actor wrote or that came from the clipboard.",
    read_at="view", workspace="never")

SETTINGS = (ESCAPE_KEYS, ESCAPE_DELAY, CLIPBOARD, SEARCH_CASE, SEARCH_WRAP, SEARCH_HIGHLIGHT,
            SEARCH_MAX_HIGHLIGHTS, SUBSTITUTE_MAX, CONFIRM_FOREIGN_MACROS)

CURSOR_SHAPES = {NORMAL.name: "block", VISUAL.name: "block-within", OPERATOR_PENDING.name: "underline",
                 INSERT.name: "bar", EMACS.name: "bar"}
"""``ui.cursor_shape_by_state`` is keyed by Key State name."""

MAX_JUMPS = 100
CLIPBOARD_TIMEOUT = 1.0
"""Seconds a paste waits for the Client's clipboard before using the stored register."""
SESSION_COMMANDS = frozenset({"evil-normal", "evil-normal-once",
                              "evil-register-insert"})
"""Commands that manage an insert session and record what they insert themselves."""


@dataclass
class Record:
    """What ``.`` repeats: a command with its final arguments, and the runs
    typed in the insert session it started."""

    command: str
    args: dict[str, Any]
    runs: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


@dataclass
class Session:
    """One stay in insert state on a View."""

    view: View
    hold: UndoHold
    actor: str
    count: int
    record: Record | None
    runs: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    escape_at: float | None = None  # when the first escape key was inserted
    one_command: int | None = None  # the C-o run's invocation, while one normal command runs
    start: tuple[BufferId, Spot] | None = None  # where typing began; a move without an edit resets it

    def inserted(self) -> list[tuple[str, dict[str, Any]]]:
        """The runs ``.`` and a count repeat: the net text typed since
        ``start`` as one ``text-insert``, whatever commands made it (e.g. a
        completion's accept), else the runs themselves when it can't be
        told (another Buffer, history gone, the cursor before ``start``).
        """
        if self.start is None:
            return []
        buffer = self.view.buffer
        buffer_id, spot = self.start
        batches = buffer.edits_since(spot.version) if buffer.id == buffer_id else None
        if batches is None:
            return list(self.runs)
        pos = spot.pos
        for batch in batches:
            pos = map_position(pos, batch)
        head = self.view.selections.main.head
        if head < pos:
            return list(self.runs)
        text = buffer.text.slice(Range(pos, head))
        return [(text_insert.name, {"text": text})] if text else []


@dataclass
class Visual:
    kind: str  # "char" | "line"
    shown: SelectionSet | None = None
    vim: tuple[m.VimSel, ...] = ()


class EvilState:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.registers = Registers(api.emit)
        self.sessions: dict[ViewId, Session] = {}
        self.visual: dict[ViewId, Visual] = {}
        self.last_visual: dict[BufferId, tuple[SelectionSet, str]] = {}
        self.records: dict[str, Record] = {}  # dot repeat, per actor
        self.replaying = False
        self.marks: dict[BufferId, dict[str, Spot]] = {}
        self.global_marks: dict[str, tuple[BufferId, Spot]] = {}
        self.jumps: dict[ViewId, tuple[list[tuple[BufferId, Spot]], int]] = {}
        self.last_find: tuple[str, str] | None = None
        self.last_search: tuple[str, bool] | None = None  # pattern, backward
        self.last_ex: dict[str, str] = {}  # per actor
        self.last_insert: dict[str, str] = {}  # the "." register, per actor
        self.last_macro: dict[str, str] = {}  # per actor
        self.registers.read_only.update({
            "/": lambda: self.last_search[0] if self.last_search else None,
            ":": lambda: self.last_ex.get(actor.get()),
            ".": lambda: self.last_insert.get(actor.get()),
            "%": self._buffer_name,
        })

    # --- basics ----------------------------------------------------------------------------

    @property
    def ed(self) -> Editing:
        return self.api.service(Editing)

    def setting[T](self, setting: Setting[T], view: View | None = None) -> T:
        return self.api.settings.get(setting, view)

    def _buffer_name(self) -> str | None:
        client = self.api.active_client()
        return client.view.buffer.name if client is not None else None

    def secret(self, view: View) -> bool:
        """``view`` is a prompt View asking for secret input: its Buffer
        holds masks, and nothing typed there may reach a register."""
        if not view.prompt:
            return False
        client = self.api.client_for(view)
        active = client.prompt.active if client is not None else None
        return active is not None and active.secret

    def set_state(self, view: View, state: KeyState | None) -> None:
        old = view.key_state
        if old == VISUAL and state != VISUAL:
            self.leave_visual(view)
        if old == INSERT and state != INSERT:
            self.end_session(view)
        view.set_key_state(state)
        if state == NORMAL:
            self.clamp(view)

    def clamp(self, view: View) -> None:
        text = view.buffer.text
        sels = view.selections
        new = [Selection(m.clamp_normal(text, s.head), m.clamp_normal(text, s.head)) for s in sels.selections]
        out = SelectionSet.of(new, sels.primary)
        if out != sels:
            view.select(out)

    def cursors(self, view: View, positions: list[Position], primary: int | None = None) -> None:
        sels = [Selection(p, p) for p in positions]
        view.select(SelectionSet.of(sels, min(view.selections.primary if primary is None else primary, len(sels) - 1)))

    def tab(self, view: View) -> int:
        from kelpye.interfaces import core_settings

        return self.api.settings.get(core_settings.TAB_WIDTH, view)

    # --- visual ----------------------------------------------------------------------------

    def vim_selections(self, view: View) -> tuple[str, list[m.VimSel]]:
        v = self.visual.get(view.id)
        kind = v.kind if v is not None else "char"
        text = view.buffer.text
        if v is not None and v.shown == view.selections and len(v.vim) == len(view.selections.selections):
            return kind, list(v.vim)
        out = []
        for s in view.selections.selections:
            if kind == "line":
                r = s.range
                last = r.end.line - 1 if r.end.col == 0 and r.end.line > r.start.line else r.end.line
                a, h = (Position(r.start.line, 0), Position(last, 0))
                out.append(m.VimSel(a, h) if s.head >= s.anchor else m.VimSel(h, a))
            else:
                out.append(m.from_selection(text, s))
        return kind, out

    def show_visual(self, view: View, kind: str, vims: list[m.VimSel], primary: int | None = None) -> None:
        text = view.buffer.text
        sels = [m.to_selection(text, v, kind) for v in vims]
        p = min(view.selections.primary if primary is None else primary, len(sels) - 1)
        shown = SelectionSet.of(sels, p)
        view.select(shown)
        # Keep the vim positions only when nothing merged, so they pair up with the Selections.
        self.visual[view.id] = Visual(kind, shown, tuple(vims) if len(shown.selections) == len(vims) else ())

    def leave_visual(self, view: View) -> None:
        kind, vims = self.vim_selections(view)
        self.last_visual[view.buffer.id] = (view.selections, kind)
        r = view.selections.main.range
        self.put_mark(view.buffer, "<", r.start)
        self.put_mark(view.buffer, ">", r.end)
        self.visual.pop(view.id, None)
        text = view.buffer.text
        self.cursors(view, [m.clamp_normal(text, v.head) for v in vims] or [view.selections.main.head])

    # --- insert sessions ------------------------------------------------------------------

    def start_session(self, view: View, count: int = 1, record: Record | None = None) -> Session | None:
        """Enter insert state with a Session that records what is typed for
        ``.``, a count and the ``.`` register. A prompt View only enters
        insert state: its input is never recorded."""
        self.end_session(view)
        session = self._open_session(view, actor.get(), count, record)
        view.set_key_state(INSERT)
        return session

    def _open_session(self, view: View, who: str, count: int = 1, record: Record | None = None) -> Session | None:
        if view.buffer.type.is_a(PROMPT):
            return None
        session = Session(view, view.buffer.hold(view), who, max(count, 1), record)
        self.sessions[view.id] = session
        return session

    def on_key_state(self, view: View) -> None:
        """After a KeyStateChanged on ``view``: a View that left insert state
        loses its Session, unless ``C-o`` is running one normal command.
        Reads the View's state now, not the Event's, so a late Event can't
        undo a newer change. A View put in insert state by anyone else gets
        its Session from ``middleware`` on its first keyed run, since an
        Undo Hold joins the runs of the actor that opens it."""
        session = self.sessions.get(view.id)
        if view.key_state != INSERT and session is not None and session.one_command is None:
            self.end_session(view)

    def end_session(self, view: View) -> Session | None:
        session = self.sessions.pop(view.id, None)
        if session is not None:
            session.hold.close()
        return session

    async def finish_insert(self, view: View) -> None:
        """Leave insert state as ESC does: repeat the typed runs for a
        count, step left, keep the change for ``.``."""
        session = self.sessions.get(view.id)
        if session is not None:
            runs = session.inserted()
            for _ in range(session.count - 1):
                await self.replay_runs(view, runs)
            typed = "".join(str(a.get("text", "")) for c, a in runs if c == text_insert.name)
            if typed:
                self.last_insert[session.actor] = typed
            if session.record is not None and not self.replaying:
                session.record.runs = runs
                self.records[session.actor] = session.record
            self.put_mark(view.buffer, "^", view.selections.main.head)
            self.put_mark(view.buffer, ".", view.selections.main.head)
        self.end_session(view)
        text = view.buffer.text
        moved = [Position(s.head.line, max(s.head.col - 1, 0)) for s in view.selections.selections]
        view.set_key_state(NORMAL)
        self.cursors(view, [m.clamp_normal(text, p) for p in moved])

    async def replay_runs(self, view: View, runs: list[tuple[str, dict[str, Any]]]) -> None:
        for name, args in runs:
            await self.api.commands.run(name, view=view, chosen=True, **args)  # recorded, not hard-coded

    def record(self, view: View, name: str, args: dict[str, Any]) -> Record | None:
        """Remember a change in ``view`` for ``.``; returned so an insert
        session can add its runs. Nothing done in a prompt View is kept."""
        if self.replaying or view.buffer.type.is_a(PROMPT):
            return None
        rec = Record(name, {k: v for k, v in args.items() if v is not None})
        self.records[actor.get()] = rec
        return rec

    async def middleware(self, inv: Invocation, nxt: Next) -> Any:
        """Set the actor for evil's commands, record what is typed in an insert session, and catch
        ``evil.escape_keys`` typed there (read at the View, so a per-View value applies)."""
        token = actor.set(inv.source)
        try:
            ctx = inv.ctx
            if not ctx.has_client:
                return await nxt(inv)
            view = ctx.view
            session = self.sessions.get(view.id)
            if session is None and ctx.keys and view.key_state == INSERT and inv.spec.name not in SESSION_COMMANDS:
                # Insert state that evil's commands didn't start: keys.initial_state, another Plugin, a Reload.
                session = self._open_session(view, inv.source)
            keyed = session is not None and bool(ctx.keys) and session.actor == inv.source \
                and inv.spec.name not in SESSION_COMMANDS
            if session is not None and keyed and view.key_state == INSERT:
                args = dict(inv.args)
                if inv.spec.name == text_insert.name and "text" not in args:
                    args["text"] = ctx.text
                escape = self.setting(ESCAPE_KEYS, view)
                typed = args.get("text") if inv.spec.name == text_insert.name else None
                if (len(escape) == 2 and typed == escape[1] and session.escape_at is not None and session.runs
                        and time.monotonic() - session.escape_at < self.setting(ESCAPE_DELAY, view)
                        and session.hold.retract()):
                    # evil.escape_keys' second key just after its first: take the first back, leave insert state
                    session.runs.pop()
                    session.escape_at = None
                    await self.finish_insert(view)
                    return None
                session.runs.append((inv.spec.name, args))
                session.escape_at = time.monotonic() if escape and typed == escape[0] else None
                if session.start is None:
                    session.start = self._spot(view)
            before = self._spot(view)
            result = await nxt(inv)
            moved = self.api.view(view.id) is view and (before[0], before[1].pos) != (view.buffer.id, view.selections.main.head)
            if session is not None and keyed and moved and view.buffer.version == before[1].version:
                session.start = None  # moving without typing starts a new insert, as in vim
            if inv.spec.jump and moved:
                self.push_jump(view, before)
            return result
        finally:
            actor.reset(token)

    # --- marks and jumps ----------------------------------------------------------------

    def on_change(self, buffer: BufferId, batches: tuple[tuple[Any, ...], ...], version: int) -> None:
        """Map marks and jumps in ``buffer`` through a BufferChanged whose
        last batch made ``version``; each batch made the version after the
        previous one. A Spot taken at or after a batch's version is already
        past it."""
        marks = self.marks.get(buffer)
        first = version - len(batches) + 1
        for v, batch in enumerate(batches, first):
            if marks:
                for name, spot in marks.items():
                    marks[name] = spot.through(batch, v)
            for name, (b, spot) in list(self.global_marks.items()):
                if b == buffer:
                    self.global_marks[name] = (b, spot.through(batch, v))
            for vid, (entries, i) in self.jumps.items():
                self.jumps[vid] = ([(b, s.through(batch, v) if b == buffer else s) for b, s in entries], i)

    def mark(self, view: View, name: str) -> Position | None:
        if name in ("`", "'"):
            entries, i = self.jumps.get(view.id, ([], 0))
            return entries[-1][1].pos if entries and entries[-1][0] == view.buffer.id else None
        if name.isupper():
            found = self.global_marks.get(name)
            return found[1].pos if found is not None and found[0] == view.buffer.id else None
        spot = self.marks.get(view.buffer.id, {}).get(name)
        return spot.pos if spot is not None else None

    def put_mark(self, buffer: Buffer, name: str, pos: Position) -> None:
        """Set a local mark (any name) at ``pos`` in ``buffer``'s current text."""
        self.marks.setdefault(buffer.id, {})[name] = Spot(pos, buffer.version)

    def set_mark(self, view: View, name: str, pos: Position) -> None:
        if name.isupper():
            self.global_marks[name] = (view.buffer.id, Spot(pos, view.buffer.version))
        elif name.islower() or name in "<>[].^":
            self.put_mark(view.buffer, name, pos)
        else:
            raise ValueError(f"not a mark: {name!r}")

    @staticmethod
    def _spot(view: View) -> tuple[BufferId, Spot]:
        return view.buffer.id, Spot(view.selections.main.head, view.buffer.version)

    def push_jump(self, view: View, here: tuple[BufferId, Spot] | None = None) -> None:
        """Add ``here`` (default: where ``view`` is) to its jump list."""
        entries, _ = self.jumps.get(view.id, ([], 0))
        here = here if here is not None else self._spot(view)
        entries = [e for e in entries if (e[0], e[1].pos) != (here[0], here[1].pos)] + [here]
        del entries[:-MAX_JUMPS]
        self.jumps[view.id] = (entries, len(entries))

    def forget_view(self, view: ViewId) -> None:
        self.sessions.pop(view, None)
        self.visual.pop(view, None)
        self.jumps.pop(view, None)

    # --- registers with the clipboard ----------------------------------------------------

    async def read_register(self, ctx: CommandContext | None, view: View, name: str) -> RegisterValue | None:
        clip = name in "+*" or (name == '"' and self.setting(CLIPBOARD, view) == "unnamedplus")
        if clip:
            client = self.api.client_for(view) if ctx is None else ctx
            if client is not None:
                try:
                    text = await asyncio.wait_for(client.read_clipboard(), CLIPBOARD_TIMEOUT)
                except Exception:  # noqa: BLE001 - a Client that can't answer keeps the stored value
                    text = None
                return self.registers.adopt_clipboard(text)
        return self.registers.register(name)

    def write_register(self, view: View, name: str | None, value: RegisterValue) -> None:
        if self.secret(view):
            return  # secret input never reaches registers or the clipboard
        self.registers.store(name, value)
        if name in ("+", "*") or (name in (None, '"') and self.setting(CLIPBOARD, view) == "unnamedplus"):
            client = self.api.client_for(view)
            if client is not None:
                text = clipboard_text(value)
                self.registers.last_clipboard = text
                client.set_clipboard(text)


@dataclass(frozen=True, slots=True)
class Spot:
    """A position in a Buffer's text as of the Buffer's ``version``.
    BufferChanged is delivered after the change, so a position taken from
    the current text may already be past edits whose event is still
    queued; ``through`` maps it only through edits made after it."""

    pos: Position
    version: int

    def through(self, batch: Any, version: int) -> Spot:
        """This Spot after the batch that made ``version``."""
        if version <= self.version:
            return self
        return Spot(map_position(self.pos, batch), version)


def view_of_scope(api: PluginApi, scope: Any) -> View | None:
    for ref in scope:
        if ref.kind is ScopeKind.VIEW:
            return api.view(ViewId(ref.key))
    return None
