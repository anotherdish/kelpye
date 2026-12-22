"""Picker sessions and findandpick's commands.

A session is one open picker on one Client. It is a child owner of the
Plugin (``findandpick:pick-N``), so its floats, preview Buffer, tasks and
subscriptions go away with it. Each ``Prompt.pick`` inside it has its own
child (``...:pick-N:ask-M``) owning what only applies while the prompt is
up: the shared keys and the Picker's Attachment on the prompt View,
``completion.show = False`` there (findandpick draws its own list) and a
ranker that records ``findandpick.rank`` spans. Those are set up by the
candidate source on its first run, the first moment the prompt View is
known; the source runs before the Client's next input is handled.

Actions that keep the picker open (kill a Buffer, delete a mark, refine)
end the pick and the loop asks again with the same query, so the finder
runs again. The last state per Client (picker, query, selection, marks,
refine, Key State) is kept in memory for ``findandpick picker=resume``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
import weakref
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Any

from kelpye.interfaces import core_settings
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.findandpick.interfaces import (
    DEFAULT_LIMIT,
    Pickers,
    NAVIGATION,
    OPEN_ACTIONS,
    RESULTS,
    SOURCE,
    Entry,
    FindContext,
    FindOptions,
    Picker,
    Preview,
    Reroot,
    ResultMove,
    Results,
    SearchStart,
    bind_keys,
    entry_row,
)
from kelpye.interfaces.runtime.command import CommandContext, PendingArg, RootArg, command
from kelpye.interfaces.runtime.events import EventRecord, KeyStateChanged, PromptChanged
from kelpye.interfaces.runtime.extension import Attachment, ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import MAX_LABEL, KeyState
from kelpye.interfaces.ui.prompt import ActivePrompt, Candidate, Pick
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.findandpick.implementations import settings as S
from kelpye_core_plugins.findandpick.implementations.export import RESULTS_COMMAND, Exports
from kelpye_core_plugins.findandpick.implementations.search import check_query, parse_cwd
from kelpye_core_plugins.findandpick.implementations.ui import PickerUI
from kelpye.interfaces.ui.notification import Level

log = logging.getLogger("kelpye.findandpick")

MESSAGES = "*Messages*"
MAX_MESSAGES = 1000
_NOTHING: Any = object()

type AnyPicker = Picker[Any]
type AnyEntry = Entry[Any]


def span_name(what: str, cls: type[AnyPicker]) -> str:
    """E.g. ``findandpick.find.files``. The picker is in the name because span
    attributes are numbers; a find span records the search backend it used
    (``rg``, ``git``, ``walk``, ``regex``) as a boolean attribute."""
    return f"findandpick.{what}.{cls.short}"[:64].rstrip(".-")


def candidate(entry: AnyEntry) -> Candidate[AnyEntry]:
    return Candidate(entry.label, entry, entry.detail, entry.positions, match_detail=entry.match_detail)


@dataclass(frozen=True, slots=True)
class Refine:
    """Frozen results filtered locally, and the query to go back to."""

    entries: tuple[AnyEntry, ...]
    query: str


@dataclass(slots=True)
class State:
    """What a session shows; kept per Client for resume."""

    picker: type[AnyPicker]
    query: str = ""
    cwd: str | Location | None = None
    selected: AnyEntry | None = None
    marked: tuple[AnyEntry, ...] = ()
    refine: Refine | None = None
    key_state: KeyState | None = None


class Session:
    """One open picker (see the module docstring)."""

    def __init__(self, fap: FindAndPick, ctx: CommandContext, fctx: FindContext, state: State,
                 child: ChildRegistrar, *, resumed: bool) -> None:
        self.fap = fap
        self.api = fap.api
        self.ctx = ctx
        self.fctx = replace(fctx, command=ctx)
        self.state = state
        self.cls = state.picker
        # Asked with the run's source as answerer for a dispatcher (Agent Permissions); in the run's body here.
        self.answerer = self.api.agent_permissions.answerer() if self.cls.answerer == SOURCE else self.cls.answerer
        self.child = child
        self.restore_key_state = state.key_state if resumed else None
        self.ask: ChildRegistrar | None = None  # the current pick's child
        self.attached_for: ChildRegistrar | None = None
        self.attachment: Attachment[AnyPicker] | None = None
        self.streamed: list[AnyEntry] = []  # what the finder gave in its current run
        self.export_marked = False
        self.chosen: list[AnyEntry] = []
        self.previewing: Any = _NOTHING
        self.generation = 0
        self._asks = itertools.count(1)
        settings, at = self.api.settings, fctx.view
        self.ui = PickerUI(self.api, child, ctx.layout, mode=settings.get(S.LAYOUT, at),
                           width=settings.get(S.WIDTH, at), height=settings.get(S.HEIGHT, at),
                           max_bytes=settings.get(S.PREVIEW_MAX_BYTES, at),
                           opens_buffers=settings.get(S.PREVIEW_OPENS_BUFFERS, at))
        self.prompt_view: View | None = None
        child.subscribe(PromptChanged, self.on_prompt)
        child.subscribe(KeyStateChanged, self.on_key_state)

    @property
    def picker(self) -> AnyPicker:
        """The attached instance (rebuilt when its Config changes), else one
        built from the Picker's Settings."""
        live = self.attachment.extension if self.attachment is not None else None
        return live if live is not None else self.fap.build(self.cls)

    def label(self) -> str:
        return f"{self.cls.short}{' (refine)' if self.state.refine is not None else ''}: "

    def actions(self) -> frozenset[str]:
        tables = (self.api.settings.get(S.KEYS), self.picker.config.keys)
        bound = {action for table in tables for keys in table.values() for action in keys.values()}
        return frozenset((bound | OPEN_ACTIONS | {"export", "refine"}) - NAVIGATION)

    # --- asking ---------------------------------------------------------------------

    async def pick(self) -> Pick[AnyEntry]:
        self.ask = self.child.child(f"ask-{next(self._asks)}")
        self.attachment = None
        st = self.state
        source: Any
        if st.refine is not None:
            source, filter = self.replay(st.refine.entries), True
        elif self.cls.live:
            source, filter = self.run_finder, False
        else:
            source, filter = self.run_finder(""), True
        try:
            return await self.ctx.prompt.pick(
                self.label(), source, initial=st.query, multi=True, actions=self.actions(), filter=filter,
                marked=st.marked, selected=st.selected, answerer=self.answerer)
        finally:
            ask, self.ask = self.ask, None
            ask.close()
            self.attachment = None

    def attach(self) -> None:
        """Bind the keys and attach the Picker on the prompt View, once per pick."""
        ask = self.ask
        active = self.ctx.prompt.active
        if ask is None or self.attached_for is ask or active is None:
            return
        self.attached_for = ask
        view = self.prompt_view = active.view
        with ask.acting():
            at = ask.at(view)
            show = self.api.settings.find("completion.show")
            if show is not None:
                at.values.set(show, False)
            at.values.set(core_settings.PROMPT_RANK, self.rank)
            bind_keys(at, self.api.settings.get(S.KEYS))
            try:
                self.attachment = ask.attach(self.cls, view)
            except (KeyError, ValueError):
                log.warning("couldn't attach %s", self.cls.name, exc_info=True)
            if self.restore_key_state is not None:
                view.set_key_state(self.restore_key_state)
                self.restore_key_state = None

    def rank(self, text: str, candidates: Sequence[Candidate[Any]], limit: int) -> Sequence[Candidate[Any]]:
        """The global ``prompt.rank``, timed as ``findandpick.rank``."""
        base = self.api.settings.get(core_settings.PROMPT_RANK)
        with self.api.span(span_name("rank", self.cls), candidates=len(candidates)):
            if base is None:
                return [c for c in candidates if c.label.startswith(text)][:limit]
            return base(text, candidates, limit)

    async def run_finder(self, query: str) -> AsyncIterator[Candidate[AnyEntry]]:
        """One run of the Picker's finder, as prompt candidates. A live one
        waits ``findandpick.debounce`` first; the prompt cancels a run when
        the query changes, which closes the finder (and kills its process)."""
        self.attach()
        self.streamed = streamed = []
        if self.cls.live:
            if not query.strip():
                return
            await asyncio.sleep(self.fctx.options.debounce)
        cap = self.fctx.options.max_results
        n = 0
        with self.api.span(span_name("find", self.cls), live=self.cls.live) as span:
            fctx = replace(self.fctx, report=lambda backend: span.set(backend, True))
            found = self.picker.find(query, fctx)
            try:
                async for entry in found:
                    streamed.append(entry)
                    yield candidate(entry)
                    n += 1
                    if n >= cap:
                        break
            except Exception as e:  # noqa: BLE001 - a finder's failure is reported, its results kept
                self.fap.report(self.ctx, f"{self.cls.short}: {e}")
            finally:
                span.set("results", n)
                close = getattr(found, "aclose", None)
                if close is not None:
                    await close()

    async def replay(self, entries: Sequence[AnyEntry]) -> AsyncIterator[Candidate[AnyEntry]]:
        self.attach()
        self.streamed = list(entries)
        for entry in entries:
            yield candidate(entry)

    def results(self, query: str) -> list[AnyEntry]:
        """Every Entry the query matches now, up to ``max_results``, best first."""
        entries = list(self.streamed)
        if (self.cls.live and self.state.refine is None) or not query.strip():
            return entries
        return [c.value for c in self.rank(query, [candidate(e) for e in entries], len(entries))]

    def toggle_refine(self, query: str) -> None:
        st = self.state
        if st.refine is None:
            st.refine, st.query = Refine(tuple(self.results(query)), query), ""
        else:
            st.query, st.refine = st.refine.query, None
        st.selected, st.marked = None, ()

    # --- while asking ---------------------------------------------------------------

    def on_prompt(self, record: EventRecord[PromptChanged]) -> None:
        active = self.ctx.prompt.active
        if self.ask is None or active is None or active.view.id != record.event.view:
            return
        st = self.state
        st.query = input_of(active)
        sel = active.candidates[active.selected].value if active.selected is not None else None
        st.selected = sel if isinstance(sel, Entry) else None
        st.marked = tuple(c.value for i, c in enumerate(active.candidates) if i in active.marked)
        self.ui.show(active, Location(self.fctx.host.id, self.fctx.root) if self.cls.show_root else None,
                     self.fctx.host.home)
        self.request_preview(st.selected)

    def on_key_state(self, record: EventRecord[KeyStateChanged]) -> None:
        """Remember the prompt's Key State (insert or normal) for the next pick and resume."""
        e = record.event
        if self.prompt_view is not None and e.view == self.prompt_view.id and e.state is not None:
            self.state.key_state = e.state

    def again(self) -> None:
        """The next pick of this session starts in the Key State the last one ended in."""
        self.restore_key_state = self.state.key_state

    def reroot(self, to: Reroot, fctx: FindContext) -> None:
        """The next pick searches ``to.root``, for the query a refine was filtering if there is one."""
        st = self.state
        if st.refine is not None:
            st.query = st.refine.query
        self.fctx, st.cwd = fctx, to.root
        st.refine, st.selected, st.marked = None, None, ()
        if to.query is not None:
            st.query = to.query
        self.previewing = _NOTHING

    def navigate(self, action: str) -> None:
        prompt = self.ctx.prompt
        if action in ("next", "previous"):
            prompt.move(1 if action == "next" else -1)
        elif action == "mark":
            prompt.toggle_mark()
            prompt.move(1)
        elif action in ("preview-up", "preview-down"):
            self.ui.scroll(-1 if action == "preview-up" else 1)

    def request_preview(self, entry: AnyEntry | None) -> None:
        if entry == self.previewing:
            return
        self.previewing = entry
        self.generation += 1
        self.child.spawn_task(self._preview(self.generation, entry), name="findandpick preview")

    async def _preview(self, generation: int, entry: AnyEntry | None) -> None:
        await asyncio.sleep(self.fctx.options.debounce)
        if generation != self.generation:
            return
        with self.api.span(span_name("preview", self.cls)):
            try:
                preview = self.picker.preview(entry, self.fctx) if entry is not None else None
            except Exception as e:  # noqa: BLE001 - shown in the preview
                log.warning("%s preview failed", self.cls.name, exc_info=True)
                preview = Preview(text=f"[preview failed: {e}]")
            await self.ui.load(preview, current=lambda: generation == self.generation,
                               context=self.picker.open_context(self.fctx))

    def close(self) -> None:
        opened = self.ui.preview_opened
        self.child.close()
        chosen = {e.location for e in self.chosen if e.location is not None}
        shown = {v.buffer.id for v in self.ctx.layout.views()}
        for buffer_id in opened:
            b = self.api.buffers.get(buffer_id)
            if b is not None and b.location not in chosen and b.id not in shown and not b.modified:
                self.api.buffers.close(b)


def input_of(active: ActivePrompt) -> str:
    return "" if active.secret else str(active.view.buffer.text).replace("\n", " ")


class FindAndPick:
    """findandpick's commands and per-Client state."""

    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.exports = Exports(api)
        self.sessions: weakref.WeakKeyDictionary[Any, list[Session]] = weakref.WeakKeyDictionary()
        self.resume: weakref.WeakKeyDictionary[Any, State] = weakref.WeakKeyDictionary()
        self._seq = itertools.count(1)
        self._messages: Any = None

    # --- pickers ----------------------------------------------------------------------

    def pickers(self) -> list[type[AnyPicker]]:
        """Every registered Picker, from any Plugin."""
        return list(self.api.extension_types(Picker))

    async def available(self, ctx: CommandContext, cwd: str | Location | None) -> list[type[AnyPicker]]:
        """The Pickers that can run from ``ctx.view`` (marks and registers need
        evil; lines, marks and grep-word need a View)."""
        fctx = await self.context(ctx, cwd)
        return [c for c in self.pickers() if self.build(c).available(fctx)]

    def find_picker(self, name: str) -> type[AnyPicker]:
        for cls in self.pickers():
            if name in (cls.name, cls.short):
                return cls
        known = ", ".join(c.short for c in self.pickers())
        raise ValueError(f"no picker {name!r}; pickers: {known}")

    def build(self, cls: type[AnyPicker]) -> AnyPicker:
        """An instance with the Picker's Config (read globally), for unattended runs."""
        values: dict[str, Any] = {}
        for f in dataclasses.fields(cls.Config):
            setting = self.api.settings.find(f"{cls.name}.{f.name}")
            if setting is not None:
                values[f.name] = self.api.settings.get(setting)
        return cls(cls.Config(**values))

    async def context(self, ctx: CommandContext, cwd: str | Location | None,
                      start: SearchStart = SearchStart.CURRENT) -> FindContext:
        """Where pickers opened from ``ctx.view`` (or, from a prompt, the most
        recently active tree View) run; see ``FindContext``. A run without a
        Client (an agent) has no View, and reads Settings globally and the
        search Settings at the root."""
        client = ctx if ctx.has_client else None
        view = None if client is None else ctx.view if not ctx.view.prompt else ctx.layout.recent_view()
        workspace = client.workspace if client is not None else None
        binding = view.buffer.workspace_binding if view is not None else None
        effective = binding.workspace if binding is not None else None
        if isinstance(cwd, Location):
            where = cwd
        elif not cwd and start is SearchStart.EFFECTIVE and effective is not None:
            where = effective.root
        else:
            where = (await self.api.workspaces.working_root(client))[0]
        host = await self.api.host(where.host)
        root = parse_cwd(host.home, cwd) if cwd and isinstance(cwd, str) else where.path
        return FindContext(self.api, view, host, root, self._options(Location(host.id, root)),
                           workspace=workspace, effective=effective)

    async def _rerooted(self, fctx: FindContext, root: Location) -> FindContext:
        return replace(fctx, host=await self.api.host(root.host), root=root.path, options=self._options(root))

    def _options(self, root: Location) -> FindOptions:
        """The search Settings at ``root``, trusted (``git`` may run there)
        only under saved trust covering ``root``."""
        return S.options(self.api.settings, root, trusted=self.api.workspaces.trust_of(root) is not None)

    def report(self, ctx: CommandContext | None, text: str) -> None:
        """Show ``text`` and append it to ``*Messages*``."""
        log.info("%s", text)
        if ctx is not None:
            ctx.notify(text, Level.WARNING)
        b = self._messages
        if b is None or self.api.buffers.get(b.id) is not b:
            b = self._messages = self.api.buffers.create(MESSAGES, read_only=True)
        t = b.text
        end = Position(t.line_count - 1, len(t.line(t.line_count - 1)))
        edits = [TextEdit(Range(end, end), ("" if not str(t) else "\n") + text.replace("\n", " "))]
        if t.line_count > MAX_MESSAGES:
            edits.insert(0, TextEdit(Range(Position(0, 0), Position(t.line_count - MAX_MESSAGES, 0)), ""))
        b.apply(edits)

    # --- running ----------------------------------------------------------------------

    def current(self, ctx: CommandContext) -> Session | None:
        client = self.api.client_for(ctx.view)
        stack = self.sessions.get(client) if client is not None else None
        return stack[-1] if stack else None

    async def interactive(self, ctx: CommandContext, state: State, *, resumed: bool = False) -> None:
        client = self.api.client_for(ctx.view)
        if client is None:
            raise ValueError("no Client for this View")
        fctx = await self.context(ctx, state.cwd, state.picker.starts_at)
        state.cwd = Location(fctx.host.id, fctx.root)  # so resume searches there again, wherever the focus is then
        if not self.build(state.picker).available(fctx):
            raise ValueError(f"{state.picker.short} isn't available here")
        child = self.api.child(f"pick-{next(self._seq)}")
        try:
            session = Session(self, ctx, fctx, state, child, resumed=resumed)
        except BaseException:
            child.close()  # e.g. the floats couldn't be placed
            raise
        stack = self.sessions.setdefault(client, [])
        stack.append(session)
        try:
            while True:
                try:
                    pick = await session.pick()
                finally:
                    self.resume[client] = replace(state)
                action = pick.action or "default"
                state.query = pick.query
                if action == "refine":
                    session.toggle_refine(pick.query)
                    session.again()
                    continue
                if action == "export":
                    entries = list(pick.values) if session.export_marked else session.results(pick.query)
                    self.exports.create(ctx, state.picker.short, pick.query, entries, session.fctx.root)
                    return
                if not pick.values and action in OPEN_ACTIONS:
                    if action == "default" and pick.query and await session.picker.act_on_query(pick.query,
                                                                                               session.fctx):
                        return
                    session.again()
                    continue
                try:
                    keep = await session.picker.act(action, pick.values, session.fctx)
                    if isinstance(keep, Reroot):
                        session.reroot(keep, await self._rerooted(session.fctx, keep.root))
                except (ValueError, HostError) as e:
                    self.report(ctx, str(e))
                    session.again()
                    continue
                if not isinstance(keep, Reroot):
                    session.chosen.extend(pick.values)
                if not keep:
                    return
                state.marked = ()
                session.again()
                self.resume[client] = replace(state)
        finally:
            stack.remove(session)
            session.close()

    async def unattended(self, ctx: CommandContext, cls: type[AnyPicker], query: str,
                         cwd: str | Location | None, limit: int) -> list[dict[str, Any]]:
        """Ranked Entries for an agent, without opening anything."""
        fctx = await self.context(ctx, cwd)
        picker = self.build(cls)
        if not picker.available(fctx):
            raise ValueError(f"{cls.short} isn't available here")
        limit = min(max(limit, 1), fctx.options.max_results)
        entries: list[AnyEntry] = []
        with self.api.span(span_name("find", cls), live=cls.live, unattended=True) as span:
            found = picker.find(query if cls.live else "", replace(fctx, report=lambda b: span.set(b, True)))
            try:
                async for entry in found:
                    entries.append(entry)
                    if len(entries) >= (limit if cls.live else fctx.options.max_results):
                        break
            except Exception as e:
                if not entries:
                    raise
                self.report(None, f"{cls.short}: {e}")
            finally:
                span.set("results", len(entries))
                close = getattr(found, "aclose", None)
                if close is not None:
                    await close()
        if cls.live or not query:
            return [entry_row(e) for e in entries[:limit]]
        rank = self.api.settings.get(core_settings.PROMPT_RANK)
        with self.api.span(span_name("rank", cls), candidates=len(entries)):
            cands = [candidate(e) for e in entries]
            ranked = rank(query, cands, limit) if rank is not None else [c for c in cands if c.label.startswith(query)]
        return [entry_row(c.value, c.positions) for c in list(ranked)[:limit]]

    # --- commands ---------------------------------------------------------------------

    async def run(self, ctx: CommandContext, picker: str, query: str, cwd: str | Location, limit: int,
                  dispatch: bool = False) -> Any:
        """What ``findandpick`` does (see its doc). With ``dispatch`` (the
        ``findandpick`` command), a picker with a command of its own is
        opened by running that command as a chosen run, so its Agent Permission
        is checked as if it had been run by name."""
        api = self.api
        check_query(query)

        async def dispatched(cls: type[AnyPicker]) -> tuple[bool, Any]:
            if not dispatch or api.commands.get(cls.name) is None:
                return False, None
            assert isinstance(cwd, str)  # a Location comes only from a Plugin's own command
            view = ctx.view if ctx.has_client else None
            return True, await api.commands.run(cls.name, view=view, chosen=True, query=query, cwd=cwd, limit=limit)

        if ctx.unattended or not ctx.has_client:
            if not picker:
                return [{"name": c.short, "description": c.description}
                        for c in await self.available(ctx, cwd or None)]
            if picker == "resume":
                raise ValueError("resume reopens a picker for a person; name the picker")
            cls = self.find_picker(picker)
            ran, result = await dispatched(cls)
            return result if ran else await self.unattended(ctx, cls, query, cwd or None, limit)
        if picker == "resume":
            client = api.client_for(ctx.view)
            saved = self.resume.get(client) if client is not None else None
            if saved is None:
                raise ValueError("no picker to resume")
            await self.interactive(ctx, replace(saved), resumed=True)
            return None
        if not picker:
            choices = [Candidate(c.short, c, c.description) for c in await self.available(ctx, cwd or None)]
            cls = await ctx.prompt.choose("Picker: ", choices, answerer=api.agent_permissions.answerer())
            if not isinstance(cls, type):
                return None
        else:
            cls = self.find_picker(picker)
        ran, _ = await dispatched(cls)
        if not ran:
            await self.interactive(ctx, State(cls, query=query, cwd=cwd or None))
        return None

    def register(self, pickers: Sequence[type[AnyPicker]]) -> None:
        """Register findandpick's commands, and one command per Picker in
        ``pickers`` named after it, so each shows by name in which-key and
        M-x. Another Plugin's Picker is reached with
        ``findandpick picker=<name>`` or a command of that Plugin's own."""
        api = self.api

        @command("findandpick", label="find and pick")
        async def findandpick(ctx: CommandContext, picker: str = "", query: str = "",
                              cwd: Annotated[str, RootArg()] = "", limit: int = DEFAULT_LIMIT) -> Any:
            """Find and pick with ``picker`` (files, live-grep, grep-word, buffers, lines, commands,
            keymaps, settings, marks, registers, or any Plugin's), starting with ``query``
            (at most 1024 characters).
            ``resume`` reopens this Client's last picker as it was; no picker asks which.
            ``cwd`` searches there; without it files, live-grep and grep-word start in the
            Workspace of the Buffer they are opened from, and the others in the Current Workspace.

            Unattended (an agent), or with no Client attached, it opens nothing and returns up
            to ``limit`` ranked entries, ``[{label, path, line, col, positions}]`` with 1-based
            line and col; with no picker, ``[{name, description}]``. Without a Client it
            searches ``cwd``, else the most recently active Client's Current Workspace, else home."""
            return await self.run(ctx, picker, query, cwd, limit, dispatch=True)

        def picker_command(cls: type[AnyPicker]) -> Any:
            @command(cls.name, doc=f"{cls.description}\n\nThe {cls.short} picker: see ``findandpick``.",
                     label=f"find {cls.short}"[:MAX_LABEL])
            async def run(ctx: CommandContext, query: str = "", cwd: Annotated[str, RootArg()] = "",
                          limit: int = DEFAULT_LIMIT) -> Any:
                return await self.run(ctx, cls.name, query, cwd, limit)

            return run

        @command("findandpick-resume", label="resume picker")
        async def findandpick_resume(ctx: CommandContext) -> None:
            """Reopen this Client's last picker as it was."""
            await self.run(ctx, "resume", "", "", DEFAULT_LIMIT)

        @command("findandpick-result-next", label="next result", during=RESULTS)
        async def findandpick_next_result(ctx: CommandContext, count: Annotated[int, PendingArg()] = 1) -> None:
            """Jump to the next exported result."""
            await findandpick_results(ctx, ResultMove.NEXT, count)

        @command("findandpick-result-previous", label="previous result", during=RESULTS)
        async def findandpick_previous_result(ctx: CommandContext, count: Annotated[int, PendingArg()] = 1) -> None:
            """Jump to the previous exported result."""
            await findandpick_results(ctx, ResultMove.PREVIOUS, count)
        @command("findandpick--action", label="picker action", internal=True)
        def findandpick_action(ctx: CommandContext, action: str) -> None:
            """Do ``action`` in the open picker: next, previous, mark, preview-up and
            preview-down keep it open; export, refine, default, split, vsplit and the
            picker's own actions (e.g. kill) act on the marked entries, else the selected one."""
            session = self.current(ctx)
            active = ctx.prompt.active
            if session is None or active is None or session.ask is None:
                raise ValueError("no picker is open")
            if action in NAVIGATION:
                session.navigate(action)
                return
            if action == "export":
                session.export_marked = active.marks > 0
            ctx.prompt.accept(action)

        @command(RESULTS_COMMAND, label="go to result", during=RESULTS)
        async def findandpick_results(ctx: CommandContext, action: str = ResultMove.GOTO,
                                      count: Annotated[int, PendingArg()] = 1) -> None:
            """Jump to an exported result: ``goto`` the one at the cursor in a results
            Buffer, or the ``next`` or ``previous`` one (``]q`` / ``[q``) of the export
            shown in this View, else of the newest."""
            move = ResultMove(action)  # ValueError for another action
            results = self.api.service(Results, at=ctx.view if ctx.has_client else RESULTS)
            entry = None
            for _ in range(max(count, 1) if move is not ResultMove.GOTO else 1):
                entry = results.go(ctx, move)
            assert entry is not None
            view = await self.exports.jump(ctx, entry)
            if move is ResultMove.GOTO:
                ctx.layout.focus(view)

        for fn in (findandpick, findandpick_action, findandpick_results, findandpick_resume,
                   findandpick_next_result, findandpick_previous_result, *map(picker_command, pickers)):
            api.register_command(fn)



class PickersService(Pickers):
    """The ``Pickers`` Service: ``FindAndPick.run`` without dispatching to
    the Picker's command, which is the caller."""

    def __init__(self, fap: FindAndPick) -> None:
        self._fap = fap

    async def run(self, ctx: CommandContext, picker: type[AnyPicker], *, query: str = "",
                  cwd: str | Location = "", limit: int = DEFAULT_LIMIT) -> Any:
        if picker not in self._fap.pickers():
            raise ValueError(f"{picker.name} isn't a registered picker")
        return await self._fap.run(ctx, picker.name, query, cwd, limit)
