"""Completion in a Buffer (``completion/interfaces``): one ``Menu`` per
View, idle until typing or ``AT_POINT`` arms it.

Hot path: every ``text-insert`` the user types runs ``Menus.typed``. While
nothing is open that is a few string checks and at most a timer restart
(``completion.delay``); the ask itself runs once the keys stop, and a newer
key cancels the older ask (``Asking.aclose``). While the popup is open,
typing re-ranks the items already held (``Menus.rank``) and asks again only
when an answer was incomplete or a non-word character was typed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

from kelpye.interfaces.config.scope import ScopePath, ViewScope
from kelpye.interfaces.core_settings import FOCUSABLE, WRAP
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.declaration import Runnable, implements
from kelpye.interfaces.runtime.events import (
    CommandCompleted,
    CommandInvoked,
    EventRecord,
    KeyInput,
    ViewClosed,
    ViewFocused,
    ViewSwitched,
    ViewTypesChanged,
)
from kelpye.interfaces.runtime.extension import Attachment, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Answer, Asking, ProviderGone, ProviderRef
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import C_G, Bound, KeyBind
from kelpye.interfaces.ui.prompt import USER
from kelpye.interfaces.ui.view import AtPosition, Beside, Side, View, ViewId, Wrap
from kelpye_core_plugins.completion.implementations.fuzzy import Query, match, parse
from kelpye_core_plugins.completion.implementations.rows import paint, render
from kelpye_core_plugins.completion.interfaces import (
    AUTO,
    DELAY,
    DOCS,
    DOCUMENTATION,
    MAX_ROWS,
    MENU,
    MIN_PREFIX,
    POPUP,
    MenuAction,
    MenuConfig,
)
from kelpye_core_plugins.completion.interfaces import commands as declared
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.lang.interfaces.requests import (
    CompletionItem,
    CompletionList,
    Completions,
    ResolveCompletion,
    Trigger,
    TriggerKind,
)

MAX_ITEMS = 200
"""Ranked items kept for selection; the popup shows ``MAX_ROWS`` of them."""
RESOLVE_SECONDS = 0.3
"""How long accepting waits for an item to be resolved."""


def is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def word_start(line: str, col: int) -> int:
    while col and is_word(line[col - 1]):
        col -= 1
    return col


def _before(view: View) -> str:
    head = view.selections.main.head
    return view.buffer.text.line(head.line)[:head.col]


def after(start: Position, text: str) -> Position:
    *above, last = text.split("\n")
    return Position(start.line + len(above), len(last) if above else start.col + len(last))


def view_id(scope: ScopePath) -> ViewId | None:
    ref = scope[0]
    return ref.id if isinstance(ref, ViewScope) else None


class Mapper:
    """Positions taken at older versions of ``buffer``, mapped to its
    current text; one lookup per (version, position)."""

    def __init__(self, buffer: Buffer) -> None:
        self.buffer = buffer
        self.batches: dict[int, Sequence[Sequence[TextEdit]] | None] = {}
        self.done: dict[tuple[int, Position], Position | None] = {}

    def __call__(self, version: int, pos: Position) -> Position | None:
        key = (version, pos)
        if key in self.done:
            return self.done[key]
        if version not in self.batches:
            self.batches[version] = self.buffer.edits_since(version)
        batches = self.batches[version]
        out: Position | None = None
        if batches is not None:
            out = pos
            for batch in batches:
                out = map_position(out, batch)
        self.done[key] = out
        return out


@dataclass(eq=False, slots=True)
class Item:
    """One answer's item: its edit is against the Buffer at ``version``."""

    item: CompletionItem
    provider: ProviderRef
    rank: int
    version: int
    order: int


@dataclass(eq=False)
class Menu:
    view: View
    gen: int = 0  # bumped by every new ask and by close; an older ask's answers are dropped
    timer: asyncio.TimerHandle | None = None
    asking: Asking[CompletionList] | None = None
    items: list[Item] = field(default_factory=list)
    incomplete: bool = False
    shown: list[Item] = field(default_factory=list)  # ranked
    selected: int = 0
    ranked_for: str = ""  # the line up to the cursor, when last ranked
    popup: Buffer | None = None
    popup_view: View | None = None
    attachment: Attachment[Any] | None = None
    docs: Buffer | None = None
    docs_timer: asyncio.TimerHandle | None = None
    resolved: dict[int, CompletionItem] = field(default_factory=dict)  # id(Item) -> resolved item

    @property
    def open(self) -> bool:
        return self.popup is not None


class Menus:
    def __init__(self, api: PluginApi, keys: type[Extension]) -> None:
        self.api = api
        self.keys = keys  # attached to a View while its popup is open
        self.menus: dict[ViewId, Menu] = {}

    # --- arming ---------------------------------------------------------------------------

    def typed(self, view: View) -> None:
        """The user typed text in ``view``."""
        head = view.selections.main.head
        if view.buffer.type.is_a(PROMPT) or not view.buffer.editable_at(head):
            return
        menu = self.menus.get(view.id)
        line = view.buffer.text.line(head.line)
        ch = line[head.col - 1] if head.col else ""
        if not ch or ch.isspace():
            if menu is not None:
                self.close(menu)
            return
        if not self.api.settings.get(AUTO, view.buffer):
            if menu is not None and menu.open:
                self.rank(menu)
            return
        if not is_word(ch):
            self.schedule(self.menu(view), Trigger(TriggerKind.TYPED, ch))
            return
        if menu is not None and menu.open:
            self.follow(menu)
            return
        if head.col - word_start(line, head.col) >= self.api.settings.get(MIN_PREFIX, view.buffer):
            self.schedule(self.menu(view), Trigger(TriggerKind.INVOKED))
        elif menu is not None:
            self.close(menu)

    def follow(self, menu: Menu) -> None:
        """The text before the cursor changed under the open popup."""
        self.rank(menu)
        if menu.incomplete and menu.open:
            self.schedule(menu, Trigger(TriggerKind.INCOMPLETE))

    def menu(self, view: View) -> Menu:
        menu = self.menus.get(view.id)
        if menu is None:
            menu = self.menus[view.id] = Menu(view)
        return menu

    def schedule(self, menu: Menu, trigger: Trigger, delay: float | None = None) -> None:
        """Ask after ``delay`` (default ``completion.delay``), dropping any
        wait or ask in flight."""
        self._stop_asking(menu)
        gen = menu.gen
        if delay is None:
            delay = self.api.settings.get(DELAY, menu.view.buffer)
        menu.timer = asyncio.get_running_loop().call_later(
            delay, lambda: self.api.spawn_task(self.ask(menu, trigger, gen), name="completion-ask"))

    def _stop_asking(self, menu: Menu) -> None:
        menu.gen += 1
        if menu.timer is not None:
            menu.timer.cancel()
            menu.timer = None
        if menu.asking is not None:
            self.api.spawn_task(menu.asking.aclose(), name="completion-cancel")
            menu.asking = None

    async def ask(self, menu: Menu, trigger: Trigger, gen: int) -> None:
        view = menu.view
        menu.timer = None
        if menu.gen != gen or self.api.view(view.id) is not view:
            return
        request = Completions(buffer=view.buffer, position=view.selections.main.head, trigger=trigger)
        with self.api.span("completion.ask", trigger=Label(trigger.kind.value)):
            asking = menu.asking = self.api.ask(request, at=view)
            fresh = True
            async with asking:
                async for answer in asking:
                    if menu.gen != gen:
                        return
                    if fresh:
                        menu.items, menu.incomplete, fresh = [], False, False
                    self._take(menu, answer, request.version)
                    self.rank(menu)
            if menu.gen != gen:
                return
            menu.asking = None
            if fresh:  # nobody answered
                self.close(menu)

    def _take(self, menu: Menu, answer: Answer[CompletionList], version: int) -> None:
        menu.items = [i for i in menu.items if i.provider != answer.provider]
        menu.items.extend(Item(it, answer.provider, answer.rank, version, n)
                          for n, it in enumerate(answer.value.items))
        menu.incomplete = menu.incomplete or answer.value.incomplete

    # --- ranking --------------------------------------------------------------------------

    def rank(self, menu: Menu) -> None:
        """Rank the held items against the typed text, then show them, or
        close when the cursor left them or none matches."""
        view, buffer = menu.view, menu.view.buffer
        head = view.selections.main.head
        line = buffer.text.line(head.line)
        with self.api.span("completion.rank", items=len(menu.items)):
            mapped = Mapper(buffer)
            queries: dict[int, Query] = {}
            scored: list[tuple[int, str, int, int, Item]] = []
            for item in menu.items:
                start = mapped(item.version, item.item.edit.range.start)
                if start is None or start.line != head.line or start.col > head.col:
                    continue
                q = queries.get(start.col)
                if q is None:
                    q = queries[start.col] = parse(line[start.col:head.col], literal=True)
                it = item.item
                found = match(q, it.filter_text or it.label, positions=False) if q.terms else (0, ())
                if found is not None:
                    scored.append((-found[0], it.sort_text or it.label, item.rank, item.order, item))
            scored.sort(key=lambda s: s[:4])
        menu.ranked_for = _before(view)
        menu.shown = [s[4] for s in scored[:MAX_ITEMS]]
        menu.selected = 0
        if not menu.shown:
            if menu.open or menu.asking is None:
                self.close(menu)
            return
        self.show(menu, head)

    # --- showing --------------------------------------------------------------------------

    def show(self, menu: Menu, head: Position | None = None) -> None:
        view = menu.view
        client = self.api.client_for(view)
        if client is None:
            self.close(menu)
            return
        buffer = view.buffer
        line = buffer.text.line(view.selections.main.head.line)
        rows = menu.shown
        labels = [i.item.label for i in rows]
        details = [" ".join(x for x in (i.item.kind.value if i.item.kind else "", f"[{i.provider.name}]") if x)
                   for i in rows]
        body, row, top = render(labels, details, menu.selected, MAX_ROWS)
        if menu.popup is None or self.api.buffers.get(menu.popup.id) is not menu.popup:
            menu.popup = self.api.buffers.create(POPUP, text="", listed=False, read_only=True)
            self.api.in_scope(menu.popup).values.set(FOCUSABLE, False)
            self.api.in_scope(menu.popup).values.set(WRAP, Wrap.OFF)  # rows line up with the cursor
        matches = []
        mapped = Mapper(buffer)
        head = head or view.selections.main.head
        for r, item in enumerate(rows[top:top + MAX_ROWS]):
            it = item.item
            if it.filter_text is None or it.filter_text == it.label:
                start = mapped(item.version, it.edit.range.start)
                if start is not None and start.line == head.line:
                    found = match(parse(line[start.col:head.col], literal=True), it.label)
                    if found is not None:
                        matches.append((r, found[1]))
        paint(self.api, menu.popup, body, row, matches)
        anchor = mapped(rows[0].version, rows[0].item.edit.range.start) or head
        menu.popup_view = client.layout.float(menu.popup, AtPosition(view.id, anchor, Side.BELOW),
                                              max_width=80, max_height=MAX_ROWS, face="completion")
        if menu.attachment is None or menu.attachment.extension is None:
            try:
                menu.attachment = self.api.attach(self.keys, view)
            except ValueError:
                menu.attachment = None
        self.document(menu, row or 0)

    def document(self, menu: Menu, row: int) -> None:
        """Show the selected item's documentation beside the popup, resolving
        it from its Provider after ``completion.delay``."""
        if menu.docs_timer is not None:
            menu.docs_timer.cancel()
            menu.docs_timer = None
        if not menu.shown or not self.api.settings.get(DOCUMENTATION, menu.view):
            self._close_docs(menu)
            return
        item = menu.shown[menu.selected]
        resolved = menu.resolved.get(id(item))
        if resolved is None and ResolveCompletion in item.provider.requests:
            delay = self.api.settings.get(DELAY, menu.view.buffer)
            gen = menu.gen
            menu.docs_timer = asyncio.get_running_loop().call_later(
                delay, lambda: self.api.spawn_task(self._resolve_docs(menu, item, row, gen), name="completion-doc"))
        self._draw_docs(menu, resolved or item.item, row)

    async def _resolve_docs(self, menu: Menu, item: Item, row: int, gen: int) -> None:
        resolved = await self.resolve(menu, item)
        if menu.gen == gen and menu.open and menu.shown and menu.shown[menu.selected] is item:
            self._draw_docs(menu, resolved, row)

    def _draw_docs(self, menu: Menu, item: CompletionItem, row: int) -> None:
        text = "\n\n".join(x for x in (item.detail, item.doc.text if item.doc else None) if x)
        client = self.api.client_for(menu.view)
        if not text or menu.popup_view is None or client is None:
            self._close_docs(menu)
            return
        if menu.docs is None or self.api.buffers.get(menu.docs.id) is not menu.docs:
            menu.docs = self.api.buffers.create(DOCS, text="", listed=False, read_only=True)
            self.api.in_scope(menu.docs).values.set(FOCUSABLE, False)
        paint(self.api, menu.docs, text, None, ())
        client.layout.float(menu.docs, Beside(menu.popup_view.id, row), max_width=60, max_height=20,
                            face="completion")

    def _close_docs(self, menu: Menu) -> None:
        if menu.docs is not None:
            self.api.buffers.close(menu.docs)
            menu.docs = None

    async def resolve(self, menu: Menu, item: Item) -> CompletionItem:
        """``item`` filled in by its Provider (cached), or as it is."""
        done = menu.resolved.get(id(item))
        if done is not None:
            return done
        if ResolveCompletion not in item.provider.requests:
            return item.item
        try:
            got = await self.api.ask_one(item.provider, ResolveCompletion(item=item.item), timeout=RESOLVE_SECONDS)
        except ProviderGone:
            got = None
        # A Provider may not move the edit it made against the asked version.
        result = replace(got, edit=item.item.edit) if got is not None else item.item
        menu.resolved[id(item)] = result
        return result

    # --- commands -------------------------------------------------------------------------

    def select(self, view: View, delta: int) -> None:
        menu = self.menus.get(view.id)
        if menu is None or not menu.open or not menu.shown:
            raise ValueError("no completion popup")
        menu.selected = (menu.selected + delta) % len(menu.shown)
        self.show(menu)

    def current(self, view: View) -> Menu | None:
        """``view``'s open popup, brought up to date with keys typed faster than it follows."""
        menu = self.menus.get(view.id)
        if menu is not None and menu.open and menu.ranked_for != _before(view):
            self.rank(menu)
        return menu if menu is not None and menu.open and menu.shown else None

    async def accept(self, view: View) -> bool:
        """Insert the selected item; False when it was typed in full already."""
        menu = self.current(view)
        if menu is None:
            raise ValueError("no completion popup")
        item = menu.shown[menu.selected]
        self._stop_asking(menu)
        it = menu.resolved.get(id(item)) or item.item
        if not it.extra_edits and id(item) not in menu.resolved:
            it = await self.resolve(menu, item)
        self.close(menu)
        buffer = view.buffer
        batches = buffer.edits_since(item.version)
        if batches is None:
            raise ValueError("the completion is out of date")

        def mapped(p: Position) -> Position:
            for batch in batches:
                p = map_position(p, batch)
            return p

        head = view.selections.main.head
        start = mapped(it.edit.range.start)
        if start > head:
            raise ValueError("the completion is out of date")
        main = TextEdit(Range(start, head), it.edit.text)
        if not it.extra_edits and buffer.text.slice(main.range) == main.text:
            return False
        extra = [TextEdit(Range(mapped(e.range.start), mapped(e.range.end)), e.text) for e in it.extra_edits]
        batch = [main, *extra]
        with buffer.group():
            buffer.apply(batch)
        cursor = after(map_position(start, batch), it.edit.text)
        view.select(SelectionSet.of([Selection(cursor, cursor)], 0))
        return True

    def close(self, menu: Menu) -> None:
        self._stop_asking(menu)
        if menu.docs_timer is not None:
            menu.docs_timer.cancel()
            menu.docs_timer = None
        if menu.attachment is not None:
            menu.attachment.close()
            menu.attachment = None
        self._close_docs(menu)
        if menu.popup is not None:
            self.api.buffers.close(menu.popup)
            menu.popup = None
        menu.popup_view = None
        menu.items, menu.shown, menu.resolved, menu.incomplete = [], [], {}, False
        if self.menus.get(menu.view.id) is menu:
            del self.menus[menu.view.id]

    def close_view(self, view: ViewId) -> None:
        menu = self.menus.get(view)
        if menu is not None:
            self.close(menu)


_ACTIONS: Mapping[MenuAction, Runnable[Any]] = {
    MenuAction.NEXT: declared.completion_select.with_args(delta=1),
    MenuAction.PREVIOUS: declared.completion_select.with_args(delta=-1),
    MenuAction.ACCEPT: declared.completion_accept,
    MenuAction.ENTER: declared.completion_enter,
    MenuAction.DISMISS: declared.completion_close,
}


def register(api: PluginApi) -> Menus:
    class CompletionMenu(Extension):
        """The popup's keys, on its View while it is open."""

        name: ClassVar[str] = MENU
        Config: ClassVar[type] = MenuConfig

        def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
            registrar.keymap.bind(*(KeyBind(key, _ACTIONS[action]) for key, action in self.config.keys.items()))

            (scope,) = registrar.scopes
            assert isinstance(scope, ViewScope)
            view = scope.id

            def on_key(r: EventRecord[KeyInput]) -> None:
                if r.event.chord == C_G:
                    menus.close_view(view)

            registrar.subscribe(KeyInput, on_key)

    menus = Menus(api, CompletionMenu)
    api.register_extension(CompletionMenu)

    def usable(view: View) -> None:
        if view.buffer.type.is_a(PROMPT):
            raise ValueError("completion works in a Buffer, not a prompt")
        if not view.buffer.editable_at(view.selections.main.head):
            raise ValueError("the buffer is read-only here")

    @implements(declared.completion)
    def at_point(view: View) -> None:
        usable(view)
        menus.schedule(menus.menu(view), Trigger(TriggerKind.INVOKED), delay=0)

    @implements(declared.completion_select)
    def select(view: View, delta: int) -> None:
        menus.select(view, delta)

    @implements(declared.completion_accept)
    async def accept(view: View) -> None:
        await menus.accept(view)

    @implements(declared.completion_enter)
    async def enter(ctx: CommandContext) -> None:
        view = ctx.view
        if menus.current(view) is not None and await menus.accept(view):
            return
        invoked = api.events.get(ctx.invocation)
        keys = invoked.event.keys if invoked is not None and isinstance(invoked.event, CommandInvoked) else ()
        bound = api.keys.resolve(keys, view) if keys else None
        if isinstance(bound, Bound) and bound.command != declared.completion_enter.name:
            args: dict[str, Any] = dict(bound.args)
            await api.commands.run(bound.command, view=view, chosen=True, **args)

    @implements(declared.completion_close)
    def dismiss(view: View) -> None:
        menus.close_view(view.id)

    for fn in (at_point, select, accept, enter, dismiss):
        api.register_command(fn)

    own = frozenset({declared.completion.name, declared.completion_select.name, declared.completion_accept.name, declared.completion_enter.name, declared.completion_close.name})

    def on_completed(r: EventRecord[CommandCompleted]) -> None:
        name = r.event.command
        if name in own or (name != text_insert.name and not menus.menus):
            return
        vid = view_id(r.event.scope)
        view = api.view(vid) if vid is not None else None
        if view is None:
            return
        if name != text_insert.name:
            menu = menus.menus.get(view.id)
            if menu is not None and menu.open:  # e.g. a deletion or a move
                menus.follow(menu)
            elif menu is not None:  # drop an ask not yet answered
                menus.close(menu)
            return
        invoked = api.events.get(r.event.invocation)
        typed = r.source == USER and invoked is not None and isinstance(invoked.event, CommandInvoked) \
            and bool(invoked.event.keys)
        if typed:
            menus.typed(view)
        elif (menu := menus.menus.get(view.id)) is not None and menu.open:
            menus.rank(menu)

    def on_focus(r: EventRecord[ViewFocused]) -> None:
        for vid in [v for v in menus.menus if v != r.event.view]:
            menus.close_view(vid)

    def closer(r: EventRecord[Any]) -> None:
        menus.close_view(r.event.view)

    api.subscribe(CommandCompleted, on_completed)
    api.subscribe(ViewFocused, on_focus)
    for event in (ViewTypesChanged, ViewSwitched, ViewClosed):
        api.subscribe(event, closer)
    return menus


__all__ = ["Menus", "register"]
