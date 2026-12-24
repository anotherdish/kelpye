"""One Client's keyboard: the dispatch order of ``ui/keymap.py``, Transient
Keymaps (``read_key`` among them), Pending input, Pass-through, ``feed``,
submitted commands (``ClientContext.submit``) and ``describe``.

``handle`` decides what one input does and starts at most one command run
(``ClientState.start_run``); it never waits for the run. The input loop
then waits for runs to settle (``ClientState.settle``).
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from kelpye.implementations.core.keys import bound_to
from kelpye.implementations.core.owners import Owner, actor, check_may_ask, run_as
from kelpye.interfaces import core_settings
from kelpye.interfaces.commands import keys_show
from kelpye.interfaces.runtime.declaration import CommandRef, NoArgs, bare
from kelpye.interfaces.runtime.events import KeyInput, KeyPending
from kelpye.interfaces.ui.embed import EmbedInstance
from kelpye.interfaces.ui.keymap import (
    C_G,
    KEY_FALLBACKS,
    MAX_FEED,
    MAX_KEY_HISTORY,
    MAX_LABEL,
    MAX_PENDING_ARGS,
    MAX_SEQUENCE,
    MAX_TRANSIENT_DEPTH,
    ArgValue,
    Bound,
    EndReason,
    Key,
    KeyBind,
    KeyBindGroup,
    KeyChoice,
    KeyChord,
    KeyDescription,
    KeyExplanation,
    KeyRecord,
    KeySequence,
    Pending,
    Prefix,
    TransientInfo,
    check_args,
    check_text,
    format_keys,
    parse_keys,
)
from kelpye.interfaces.ui.notification import Ack, Level
from kelpye.interfaces.ui.prompt import PromptCancelled
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl
    from kelpye.interfaces.runtime.command import MouseTarget

log = logging.getLogger("kelpye.keyboard")


def check_not_secret(client: ClientState, who: Owner) -> None:
    """Redaction (runtime/agent.py): an Agent Session can't send input to a
    Client while a secret prompt is active on it."""
    if who.agent_session and client.secret_active:
        raise PermissionError("an Agent Session can't send input while a secret prompt is active")


def escape_chords(core: Core) -> tuple[KeyChord, ...]:
    """The chords that end Pass-through: ``input.pass_through_escape`` and C-g."""
    out: list[KeyChord] = []
    for spec in core.settings.get(core_settings.PASS_THROUGH_ESCAPE):
        try:
            chords = parse_keys(spec)
        except (ValueError, TypeError):
            continue
        if len(chords) == 1 and chords[0] not in out:
            out.append(chords[0])
    if C_G not in out:
        out.append(C_G)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class _Kept:
    """One input in the history, and what the core needs to explain it."""

    record: KeyRecord
    who: Owner
    revision: int  # ``KeyRegistry.revision`` when it was handled
    layer: str


def _without_keys(record: KeyRecord) -> KeyRecord:
    """What an Agent Session may know of a key it didn't send (runtime/agent.py)."""
    bound = record.bound and replace(record.bound, args=(), path=())
    return replace(record, keys=None, bound=bound)


class TransientImpl:
    """Implements ``TransientKeymap``. ``take`` makes it ``read_key``'s:
    the next keyboard key or one-code-point text completes the future.
    """

    def __init__(self, keyboard: KeyboardImpl, bindings: dict[KeyChord, KeyBind], default: str | None, once: bool,
                 label: str | None, on_end: Callable[[EndReason], None] | None, owner: Owner,
                 take: asyncio.Future[Key] | None = None) -> None:
        self._keyboard = keyboard
        self.bindings = bindings
        self.default = default
        self.once = once
        self._label = label
        self._on_end = on_end
        self._owner = owner
        self.take = take
        self.ended = False
        self.untrack: Callable[[], None] = lambda: None

    @property
    def label(self) -> str | None:
        return self._label

    @property
    def owner(self) -> str:
        return self._owner.name

    @property
    def owner_label(self) -> str | None:
        return self._owner.label

    def end(self) -> None:
        self.finish("ended")

    def finish(self, reason: EndReason) -> None:
        if self.ended:
            return
        self.ended = True
        self.untrack()
        keyboard = self._keyboard
        if self in keyboard.transients:
            keyboard.transients.remove(self)
        keyboard.core.invalidate()
        if self.take is not None and not self.take.done():
            self.take.set_exception(PromptCancelled())
        on_end, self._on_end = self._on_end, None
        if on_end is None:
            return
        tracer = keyboard.core.tracer
        try:
            with run_as(self._owner), tracer.span("transient.end", owner=self._owner.name, **{"kelpye.key.reason": reason}):
                on_end(reason)
        except Exception:  # noqa: BLE001 - the owner's error, not the keyboard's
            log.exception("on_end of a Transient Keymap of %s failed", self._owner.name)

    def bound(self, command: str, args: tuple[tuple[str, ArgValue], ...] = ()) -> Bound:
        return bound_to(self._keyboard.core.commands.get, command, args, owner=self._owner.name, via="transient")

    def bound_at(self, chord: KeyChord | None) -> Bound | None:
        """What this Transient Keymap's explicit binding for ``chord`` runs."""
        kb = self.bindings.get(chord) if chord is not None else None
        return None if kb is None else self.bound(kb.target.command.name, kb.target.args)

    def info(self) -> TransientInfo:
        return TransientInfo(self._label, self._owner.name, self.once, self.default, tuple(self.bindings.values()))


class KeyboardImpl:
    """Implements ``Keyboard`` for one Client."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self.transients: list[TransientImpl] = []
        self._pending = Pending()
        self._history: deque[_Kept] = deque(maxlen=MAX_KEY_HISTORY)
        self._pending_view: ViewImpl | None = None
        self._reading = False
        self._passing: EmbedInstance | None = None
        self._started: asyncio.Task[bool] | None = None  # the run the input being handled started

    # --- Transient Keymaps ---------------------------------------------------------

    def transient(
        self,
        *binds: KeyBind,
        default: NoArgs[Any] | None = None,
        once: bool = False,
        label: str | None = None,
        on_end: Callable[[EndReason], None] | None = None,
    ) -> TransientImpl:
        check_may_ask()
        chords: dict[KeyChord, KeyBind] = {}
        for kb in binds:
            if not isinstance(kb, KeyBind):
                raise TypeError(f"transient takes KeyBinds, not {type(kb).__name__}")
            if isinstance(kb.target, KeyBindGroup):
                raise TypeError(f"a Transient Keymap can't place a group ({kb.target.name})")
            if len(kb.keys) != 1:
                raise ValueError(f"a Transient Keymap binds single chords, not {format_keys(kb.keys)!r}")
            chords[kb.keys[0]] = kb
        fallback = None if default is None else bare(default).name
        if label is not None:
            check_text(label, MAX_LABEL)
        return self._push(chords, fallback, once, label, on_end)

    def _push(self, bindings: dict[KeyChord, KeyBind], default: str | None, once: bool, label: str | None,
              on_end: Callable[[EndReason], None] | None, take: asyncio.Future[Key] | None = None) -> TransientImpl:
        if len(self.transients) >= MAX_TRANSIENT_DEPTH:
            raise RuntimeError(f"more than {MAX_TRANSIENT_DEPTH} Transient Keymaps on this Client")
        owner = actor() or self.core.user
        t = TransientImpl(self, bindings, default, once, label, on_end, owner, take)
        self.transients.append(t)
        t.untrack = owner.track(lambda: t.finish("owner-gone"))
        self.core.invalidate()
        return t

    def _end_transients(self, reason: EndReason) -> None:
        while self.transients:
            self.transients[-1].finish(reason)

    async def read_key(self) -> Key:
        check_may_ask()
        if self._reading:
            raise RuntimeError("read_key is already waiting on this Client")
        fut: asyncio.Future[Key] = asyncio.get_running_loop().create_future()
        t = self._push({}, None, True, None, None, take=fut)
        self._reading = True
        try:
            with self.core.tracer.span("prompt.wait", owner="core"):
                return await self.client.park(fut)
        finally:
            self._reading = False
            t.finish("ended")

    # --- Pending input -------------------------------------------------------------

    @property
    def pending(self) -> Pending:
        return self._pending

    def pend(self, **args: ArgValue) -> None:
        view = self.client.layout.active
        who = (actor() or self.core.user).name
        base = self._pending
        if base.view != view.id or base.actor not in (None, who):
            base = Pending()
        merged = dict(base.args)
        merged.update(args)
        self._set_pending(view, base.keys, check_args(merged, MAX_PENDING_ARGS), who)

    def clear_pending(self) -> None:
        self._set_pending(None, (), (), None)

    def _set_pending(self, view: ViewImpl | None, keys: KeySequence, args: tuple[tuple[str, ArgValue], ...],
                     who: str | None) -> None:
        empty = not keys and not args
        new = Pending() if empty else Pending(view.id if view is not None else None, keys, args, who)
        if new == self._pending:
            return
        target = view if view is not None and not empty else self._pending_view
        self._pending = new
        self._pending_view = None if empty else view
        if target is not None:
            self.core.publish(KeyPending(scope=target.scope_path, view=target.id, keys=keys, args=args))

    # --- hooks from the Layout and Views ------------------------------------------

    def focus_changed(self, active: ViewImpl) -> None:
        """The active View changed (a prompt opening included)."""
        self.clear_pending()
        self._end_transients("focus")
        if self._passing is not None and self._passing.view != active.id:
            self.end_pass_through()

    def view_closing(self, view: ViewImpl) -> None:
        if self._pending_view is view:
            self.clear_pending()

    def types_changed(self, view: ViewImpl) -> None:
        if self._pending_view is view:
            self.clear_pending()

    # --- Pass-through --------------------------------------------------------------

    def pass_through(self, instance: EmbedInstance) -> None:
        self.core.embeds.check_pass_through(self.client, instance)
        view = self.core.clients.view(instance.view)
        if view is not None and view is not self.client.layout.active:
            self.client.layout.focus(view)
        self.clear_pending()
        self._end_transients("focus")
        self._passing = instance
        self.core.invalidate()

    @property
    def passing_through(self) -> EmbedInstance | None:
        return self._passing

    def end_pass_through(self) -> None:
        if self._passing is not None:
            self._passing = None
            self.core.invalidate()

    # --- feed, describe, where_is -------------------------------------------------

    async def feed(self, keys: str | Sequence[Key]) -> None:
        if isinstance(keys, str):
            items = [Key(c, c.key if c.printable else None) for c in parse_keys(keys)]
        else:
            items = list(keys)
            if not all(isinstance(k, Key) for k in items):
                raise TypeError("feed takes Keys or a key spec")
        if len(items) > MAX_FEED:
            raise ValueError(f"more than {MAX_FEED} keys")
        if any(k.chord.is_mouse for k in items):
            raise ValueError("mouse keys can't be fed")
        session = self.client.session
        if session is None or self.client.closed:
            raise RuntimeError("the Client is detached")
        who = actor() or self.core.user
        check_not_secret(self.client, who)
        with self.core.tracer.span("key.feed", owner=who.name, **{"kelpye.key.count": len(items)}):
            await session.feed(items, who)

    def describe(self, prefix: KeySequence | None = None) -> KeyDescription:
        view = self.client.layout.active
        keys = self.core.keys
        seq = self._pending.keys if prefix is None else tuple(prefix)
        found = keys.describe(seq, view)
        default = None
        if not seq:
            merged: dict[KeyChord, KeyChoice | None] = {}  # None: an unavailable Command's chord
            for t in reversed(self.transients):
                for chord, kb in t.bindings.items():
                    available = self.core.commands.available(kb.target.command.name, view)
                    merged.setdefault(chord, KeyChoice(chord, t.bound_at(chord)) if available else None)
                if default is None and t.default is not None:
                    default = t.bound(t.default)
            for choice in found:
                merged.setdefault(choice.chord, choice)
            found = tuple(c for c in merged.values() if c is not None)
            if default is None:
                default = keys.default(view)
        return KeyDescription(
            view=view.id,
            types=view.types,
            pending=self._pending,
            transients=tuple(t.info() for t in reversed(self.transients)),
            passing_through=self._passing,
            choices=tuple(found),
            default=default,
        )

    def history(self) -> Sequence[KeyRecord]:
        who = actor()
        if who is None or not who.agent_session:
            return [k.record for k in self._history]
        return [k.record if k.who.agent_session and (k.who.within(who) or who.within(k.who)) else _without_keys(k.record)
                for k in self._history]

    def explain(self, record: KeyRecord) -> KeyExplanation:
        kept = next((k for k in self._history if k.record is record), None)
        stale = kept is None or kept.revision != self.core.keys.revision
        if not record.keys or (record.bound is not None and record.bound.via == "transient"):
            return KeyExplanation((), stale)
        keys = record.keys
        if kept is not None and kept.layer == "fallback":
            last = keys[-1]
            keys = (*keys[:-1], KeyChord(KEY_FALLBACKS[last.key], last.mods))
        return KeyExplanation(self.core.keys.explain_path(keys, record.path), stale)

    def where_is(self, command: str | CommandRef[..., Any]) -> Sequence[KeySequence]:
        name = command if isinstance(command, str) else command.name
        view = self.client.layout.active
        out = [(chord,) for t in reversed(self.transients) for chord, kb in t.bindings.items()
               if kb.target.command.name == name]
        out += [s for s in self.core.keys.where_is(command, view) if s not in out]
        return out

    # --- dispatch --------------------------------------------------------------------

    def handle(self, input: Key | str, *, actor: Owner, mouse: MouseTarget | None = None, fed: bool = False,
               quit_only: bool = False) -> tuple[str, asyncio.Task[bool] | None]:
        """Handle one input (a key, a mouse key with its target, or committed
        text) as ``actor``, starting at most one command run. Returns what
        happened (``"run"``, ``"prefix"``, ``"unbound"``, ...) and the run's
        task, whose result is False if the run failed or was cancelled.
        """
        if isinstance(input, str):
            key: Key | None = Key(KeyChord(input), input) if len(input) == 1 else None
            text: str | None = input
        else:
            key, text = input, input.text
        # the core builds MouseTargets from its own Views
        view = cast("ViewImpl", mouse.view) if mouse is not None else self.client.layout.active
        path = view.scope_path
        drag = key is not None and key.chord.key.endswith("-drag")
        if key is not None and not drag:
            self.core.publish(KeyInput(scope=path, chord=key.chord, fed=fed), source=actor.name)
        keep = not drag and not self.client.secret_active
        before = self._pending.keys if mouse is None and self._pending.actor == actor.name else ()
        self._started = None
        with self.core.tracer.span("key.dispatch", owner="core") as span:
            layer, result, bound, length = self._dispatch(key, text, view, mouse, actor, fed, quit_only)
            if keep:
                keys = (*before, key.chord) if key is not None else ()
                record = KeyRecord(keys, actor.name, view.id, path, result, bound)
                self._history.append(_Kept(record, actor, self.core.keys.revision, layer))
            if span.recording:
                attrs: dict[str, Any] = {"kelpye.key.layer": layer, "kelpye.key.result": result,
                                         "kelpye.key.length": length, "kelpye.key.fed": fed}
                if bound is not None:
                    attrs["kelpye.key.owner"] = bound.owner
                    if bound.scope is not None:
                        attrs["kelpye.key.scope"] = " & ".join(m.kind for m in bound.scope.members)
                        types = [m.name for m in bound.scope.members if isinstance(m, ViewType)]
                        if types:
                            attrs["kelpye.key.view_type"] = " & ".join(types)
                for k, v in attrs.items():
                    span.set_core(k, v)
        return result, self._started

    def _dispatch(self, key: Key | None, text: str | None, view: ViewImpl, mouse: MouseTarget | None,
                  who: Owner, fed: bool, quit_only: bool) -> tuple[str, str, Bound | None, int]:
        chord = key.chord if key is not None else None

        # A prompt only the user's typing may answer (answerer=USER) drops fed keys,
        # and an Agent Session's fed keys never reach a secret prompt.
        if fed and (self.client.prompt.drops_sent_input or (who.agent_session and self.client.secret_active)):
            return "prompt", "dropped", None, 1

        # 0. Pass-through: the core never routes keys into an Embed.
        if self._passing is not None:
            if mouse is not None:
                if mouse.view.id == self._passing.view:
                    return "pass-through", "consumed", None, 1
            elif fed or chord not in escape_chords(self.core):
                return "pass-through", "dropped", None, 1
            else:
                self.end_pass_through()
                return "pass-through", "consumed", None, 1

        # 1. C-g can't be bound.
        if chord == C_G:
            self._quit(quit_only)
            return "quit", "consumed", None, 1

        # 2. Mouse keys: never pending, and an unbound one does nothing. They
        # resolve at the View they target (the Pointer has already focused it
        # for a mouse-1 press); the run targets the active View.
        if mouse is not None:
            assert key is not None and chord is not None
            active = self.client.layout.active
            for t in reversed(self.transients):
                b = t.bound_at(chord)
                if b is not None:
                    if t.once:
                        t.finish("used")
                    self._run(b, view=active, key=key, keys=(chord,), text=None, mouse=mouse, who=who)
                    return "transient", "run", b, 1
            r = self.core.keys.resolve((chord,), view)
            if isinstance(r, Bound):
                self._run(r, view=active, key=key, keys=(chord,), text=None, mouse=mouse, who=who)
                return "mouse", "run", r, 1
            return "mouse", "unbound", None, 1

        # 3. Another actor's input never completes or takes this Pending.
        pending = self._pending
        if (pending.keys or pending.args) and pending.actor != who.name:
            self.clear_pending()
            pending = self._pending

        # 4. Transient Keymaps, newest first, at the start of a sequence.
        if not pending.keys:
            while self.transients:
                t = self.transients[-1]
                if t.take is not None:
                    if key is None:
                        t.finish("other-key")
                        continue
                    t.take.set_result(key)
                    t.finish("used")
                    return "transient", "consumed", None, 1
                b = t.bound_at(chord)
                if b is None and t.default is not None and (text or (chord is not None and chord.printable)):
                    b = t.bound(t.default)
                if b is None:
                    t.finish("other-key")
                    continue
                if t.once:
                    t.finish("used")
                self._run(b, view=view, key=key, keys=(chord,) if chord else (), text=text, mouse=None, who=who)
                return "transient", "run", b, 1

        # 5. Committed text of more than one code point goes to defaults.
        if key is None:
            assert text is not None
            if pending.keys:
                self.client.notify(f"{format_keys(pending.keys)} {text[:20]!r} is undefined", Level.WARNING, ack=Ack.TRANSIENT)
                self.clear_pending()
                return "text-default", "unbound", None, len(pending.keys) + 1
            d = self.core.keys.default(view)
            if d is None:
                self.client.notify("typed text has no command here", Level.WARNING, ack=Ack.TRANSIENT)
                return "text-default", "unbound", None, 1
            self._run(d, view=view, key=None, keys=(), text=text, mouse=None, who=who)
            return "text-default", "run", d, 1

        # 6. The Scope chain.
        assert chord is not None
        seq = (*pending.keys, chord)
        layer = "keymap"
        if len(seq) > MAX_SEQUENCE:
            r: Any = None
        else:
            r = self.core.keys.resolve(seq, view)
            fallback = KEY_FALLBACKS.get(chord.key)
            if not isinstance(r, (Bound, Prefix)) and fallback is not None:
                r = self.core.keys.resolve((*pending.keys, KeyChord(fallback, chord.mods)), view)
                layer = "fallback"
        if isinstance(r, Bound):
            if layer != "fallback":
                layer = r.via
            self._run(r, view=view, key=key, keys=seq, text=text, mouse=None, who=who)
            return layer, "run", r, len(seq)
        if isinstance(r, Prefix):
            self._set_pending(view, seq, pending.args, who.name)
            return layer, "prefix", None, len(seq)
        if pending.keys and r is not None and self._prefix_help(chord):
            help = bound_to(self.core.commands.get, keys_show.name, (("prefix", format_keys(pending.keys)),),
                            owner="core", via="keymap")
            self._run(help, view=view, key=key, keys=seq, text=text, mouse=None, who=who)
            return "prefix-help", "run", help, len(seq)
        self.client.notify(f"{format_keys(seq)} is undefined", Level.WARNING, ack=Ack.TRANSIENT)
        self.clear_pending()
        return layer, "unbound", None, len(seq)

    def _prefix_help(self, chord: KeyChord) -> bool:
        """``chord`` is ``core_settings.PREFIX_HELP_KEY`` (C-h)."""
        try:
            return parse_keys(self.core.settings.get(core_settings.PREFIX_HELP_KEY)) == (chord,)
        except ValueError:
            return False

    def submit(self, command: str, args: Mapping[str, ArgValue], *, view: ViewImpl, who: Owner,
               outcome: asyncio.Future[Any]) -> tuple[str, asyncio.Task[bool] | None]:
        """Handle one ``ClientContext.submit`` as ``who``: like a key bound
        to ``command``, except that it isn't dropped by, and doesn't end,
        Pass-through. Returns what happened and the run's task.
        """
        with self.core.tracer.span("key.dispatch", owner="core") as span:
            try:
                result = self._submit(command, args, view, who, outcome)
            except Exception as e:
                if self._started is None and not outcome.done():
                    outcome.set_exception(e)
                raise
            if span.recording:
                span.set_core("kelpye.key.layer", "submit")
                span.set_core("kelpye.key.result", result)
        return result, self._started if result == "run" else None

    def _submit(self, command: str, args: Mapping[str, ArgValue], view: ViewImpl, who: Owner,
                outcome: asyncio.Future[Any]) -> str:
        self._started = None
        if self.client.prompt.drops_sent_input:
            outcome.cancel()
            return "dropped"
        if who.agent_session and self.client.secret_active:
            outcome.set_exception(PermissionError("an Agent Session can't send input during a secret prompt"))
            return "dropped"
        if view.closed or not self.client.layout.contains(view):
            outcome.set_exception(ValueError(f"View {view.id} is closed"))
            return "dropped"
        pending = self._pending
        if (pending.keys or pending.args) and pending.actor != who.name:
            self.clear_pending()
        if not self._pending.keys:
            self._end_transients("other-key")
        self._start(view, command, actor=who, args=args, outcome=outcome)
        return "run"

    def _run(self, bound: Bound, *, view: ViewImpl, key: Key | None, keys: KeySequence, text: str | None,
             mouse: MouseTarget | None, who: Owner) -> None:
        self._start(view, bound.command, key=key, keys=keys, text=text, mouse=mouse, binding=bound, actor=who)

    def _start(self, view: ViewImpl, command: str, **run: Any) -> None:
        """Start a run that takes Pending input in its own first step, so an
        Event drained before the command starts (a Frame's) never sees it
        taken but not yet pended again (a count's next digit)."""

        async def take_and_run() -> bool:
            pending = dict(self._pending.args) if self._pending.view == view.id else {}
            self.clear_pending()
            return await self.core.commands.run_from_input(command, client=self.client, view=view,
                                                           pending=pending, **run)

        self._started = self.client.start_run(take_and_run())

    def _quit(self, quit_only: bool) -> None:
        """C-g: the first of these that applies."""
        if self._pending.keys or self._pending.args or self.transients:
            self.clear_pending()
            if self.transients:
                self.transients[-1].finish("quit")
            self.client.notify("Quit")
        elif quit_only:
            self.client.notify("Quit")  # Session.send already cancelled a running command
        else:
            self.client.quit()

    def close_all(self) -> None:
        """The Client detached: end every Transient Keymap and pending read."""
        self._end_transients("client-gone")
        self._pending, self._pending_view = Pending(), None
        self._passing = None
