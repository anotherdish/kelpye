"""The Plugin's Commands (names in ``interfaces``). The Walkthrough ones are
``during=WALKTHROUGH`` and find the live run's control through the View's
Scope path (``WALKTHROUGH``'s Scope without a View). An Agent Session running
``annotations-toggle`` or ``annotations-clear`` reaches only its own
annotations; ``agent.permissions`` decides whether it may run them at all.
"""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.command import Ask, CommandContext, PendingArg
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.prompt import USER, Candidate
from kelpye_core_plugins.annotations.implementations import files
from kelpye_core_plugins.annotations.implementations.render import follow_ups_for
from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore, Entry
from kelpye_core_plugins.annotations.implementations.walkthrough import WalkthroughsService
from kelpye_core_plugins.annotations.interfaces import OUTLINE, WALKTHROUGH
from kelpye_core_plugins.annotations.interfaces import commands as declared
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp
from kelpye_core_plugins.annotations.interfaces.models import MAX_SUMMARY, Walkthrough
from kelpye_core_plugins.annotations.interfaces.service import Origin, OriginState, WalkthroughControl

_LAST = 2**62


def agent_of(api: PluginApi, ctx: CommandContext) -> str | None:
    """The ``Origin.key`` of the Agent Session running this command, if one is."""
    record = api.events.get(ctx.invocation)
    source = record.source if record is not None else ""
    info = api.agent_sessions.of_source(source)
    return info.id if info is not None else None


def question_text(question: str) -> str:
    question = " ".join(question.split())
    if not question or len(question) > MAX_SUMMARY:
        raise ValueError(f"a question is 1-{MAX_SUMMARY} characters")
    return question


def register(api: PluginApi, store: AnnotationsStore, walks: WalkthroughsService) -> None:
    render = store.render

    def asked_by(ctx: CommandContext) -> dict[str, Any]:
        """``FollowUp``'s view (the code a popup or outline is about), client and cause."""
        client = ctx if ctx.has_client else None
        return {"view": render.work_view(ctx) if client is not None else ctx.view, "client": client,
                "cause": ctx.invocation}

    def control(ctx: CommandContext) -> WalkthroughControl:
        return api.service(WalkthroughControl, at=ctx.view if ctx.has_client else WALKTHROUGH)

    # --- annotations --------------------------------------------------------------------

    @implements(declared.annotations_show)
    def show(ctx: CommandContext) -> None:
        view = ctx.view
        under = store.under(view.buffer, view.selections.main.head)
        if not under:
            raise ValueError("no annotation here")
        p = render.popups.get(ctx.client_id)
        if p is not None and p.view == view.id and any(e.id == p.entry for e in under) \
                and api.view(p.float.id) is not None:
            ctx.layout.focus(p.float)
            return
        render.show(ctx, view, under[0], more=len(under) - 1)

    def step(ctx: CommandContext, count: int, forward: bool) -> None:
        view = ctx.view
        ranked = sorted(((r.start, e.seq, e) for e in store.in_buffer(view.buffer)
                         if store.shown(e) and (r := store.current_range(e)) is not None),
                        key=lambda x: (x[0], x[1]))
        if not ranked:
            raise ValueError("no annotations in this Buffer")
        head = view.selections.main.head
        p = render.popups.get(ctx.client_id)
        shown = next((seq for start, seq, e in ranked if p is not None and p.view == view.id and e.id == p.entry
                      and start == head), None)
        here = (head, shown if shown is not None else _LAST if forward else -1)
        keys = [(start, seq) for start, seq, _ in ranked]
        if forward:
            i = next((i for i, k in enumerate(keys) if k > here), len(keys)) + max(count, 1) - 1
        else:
            i = next((i for i in range(len(keys) - 1, -1, -1) if keys[i] < here), -1) - max(count, 1) + 1
        start, _, e = ranked[i % len(ranked)]
        view.select(SelectionSet.cursor(start))
        view.reveal(start)
        under = store.under(view.buffer, start)
        render.show(ctx, view, e, more=len(under) - 1)

    @implements(declared.annotations_next)
    def next_annotation(ctx: CommandContext, count: Annotated[int, PendingArg()]) -> None:
        step(ctx, count, True)

    @implements(declared.annotations_previous)
    def previous_annotation(ctx: CommandContext, count: Annotated[int, PendingArg()]) -> None:
        step(ctx, count, False)

    @implements(declared.annotations_ask)
    async def ask(ctx: CommandContext, question: str | None) -> None:
        view = ctx.view
        p = render.popup_of(view)
        entry: Entry | None
        if p is not None:
            entry = store.entries.get(p.entry)
            if question is None:
                question = p.asks.get(view.selections.main.head.line)
        else:
            under = store.under(view.buffer, view.selections.main.head)
            entry = under[0] if under else None
        if entry is None:
            raise ValueError("no annotation here")
        follow_ups = follow_ups_for(api)
        if follow_ups is None:
            raise ValueError(NO_ASSISTANT)
        if question is None:
            question = await ctx.prompt.read_text("Ask about this: ")
        state = walks.runs[entry.walkthrough].state if entry.walkthrough in walks.runs else None
        await follow_ups.ask(ctx, FollowUp(store.records[entry.key].origin, question_text(question), store.placed_of(entry), state,
                                      **asked_by(ctx)))

    async def pick(ctx: CommandContext, origin: str | None, label: str) -> tuple[OriginState, ...]:
        """The Origins a Command is about: the one named, the only one, or what the user picks: one, the note at
        point's first, or all. An agent's are only its own."""
        agent = agent_of(api, ctx)
        states = [s for s in store.origins() if agent is None or s.origin.key == agent]
        if origin is not None:
            found = next((s for s in states if origin in (s.origin.key, s.origin.owner, s.origin.label)), None)
            if found is None:
                raise ValueError(f"no annotations from {origin!r:.80}" + (" of yours" if agent else ""))
            return (found,)
        if not states:
            raise ValueError("there are no annotations")
        if len(states) == 1:
            return (states[0],)
        here = next(iter(store.under(ctx.view.buffer, ctx.view.selections.main.head)), None) if ctx.has_client else None
        states.sort(key=lambda s: here is None or s.origin.key != here.key)
        candidates: list[Candidate[tuple[OriginState, ...]]] = [
            Candidate(s.origin.label, (s,), f"{s.count} {'shown' if s.visible else 'hidden'}{', ended' if s.ended else ''}")
            for s in states]
        candidates.append(Candidate("all", tuple(states), f"{sum(s.count for s in states)} from {len(states)}"))
        picked = await ctx.prompt.choose(label, candidates, answerer=USER)
        assert not isinstance(picked, str)  # a match is required
        store.check_current()
        return picked

    @implements(declared.annotations_toggle)
    async def toggle(ctx: CommandContext, origin: str | None) -> None:
        picked = await pick(ctx, origin, "Toggle the annotations of: ")
        visible = not any(s.visible for s in picked)
        for s in picked:
            if s.origin.key in store.records:
                store.set_visible(s.origin.key, visible)

    @implements(declared.annotations_clear)
    async def clear(ctx: CommandContext, origin: str | None) -> None:
        for s in await pick(ctx, origin, "Clear the annotations of: "):
            store.remove(s.origin.key)

    @implements(declared.annotations_popup_close)
    def popup_close(ctx: CommandContext) -> None:
        render.close(ctx.client_id)

    # --- walkthroughs -------------------------------------------------------------------

    @implements(declared.annotations_walkthrough_next)
    async def walkthrough_next(ctx: CommandContext, count: Annotated[int, PendingArg()]) -> None:
        c = control(ctx)
        for _ in range(max(count, 1)):
            await c.next(ctx)

    @implements(declared.annotations_walkthrough_previous)
    async def walkthrough_previous(ctx: CommandContext, count: Annotated[int, PendingArg()]) -> None:
        c = control(ctx)
        for _ in range(max(count, 1)):
            await c.previous(ctx)

    @implements(declared.annotations_walkthrough_goto)
    async def walkthrough_goto(ctx: CommandContext, step: int | None) -> None:
        mouse = ctx.mouse
        view = mouse.view if mouse is not None else ctx.view
        c = api.service(WalkthroughControl, at=view)
        if step is None:
            line = mouse.pos.line if mouse is not None and mouse.pos is not None else view.selections.main.head.line
            if not view.buffer.type.is_a(OUTLINE):
                raise ValueError(f"{declared.annotations_walkthrough_goto.name} without a step works in a Walkthrough's outline")
            step = c.step_at(line)
        await c.go(ctx, step)

    @implements(declared.annotations_walkthrough_outline_show)
    def walkthrough_outline(ctx: CommandContext) -> None:
        control(ctx).show_outline(ctx)

    @implements(declared.annotations_walkthrough_ask)
    async def walkthrough_ask(ctx: CommandContext, question: str | None) -> None:
        c = control(ctx)
        if follow_ups_for(api) is None:
            raise ValueError(NO_ASSISTANT)
        if question is None:
            question = await ctx.prompt.read_text("Ask about this step: ")
        await c.ask(ctx, question_text(question))

    @implements(declared.annotations_walkthrough_stop)
    def walkthrough_stop(ctx: CommandContext) -> None:
        w = control(ctx)
        agent = agent_of(api, ctx)
        if agent is not None and w.state.origin.key != agent:
            raise ValueError("another session's Walkthrough is running, and only the user can stop it")
        w.quit()

    @implements(declared.annotations_walkthrough_save)
    async def walkthrough_save(ctx: CommandContext, name: Annotated[str, Ask("Save the Walkthrough as: ")]) -> str:
        state = control(ctx).state
        file = state.file.model_copy(update={"schema_ref": Walkthrough.model_fields["schema_ref"].default}) \
            if state.file is not None else Walkthrough.of(state.walkthrough, state.origin.label)
        view = render.work_view(ctx) if ctx.has_client else ctx.view
        saved = await files.save(api, files.root_of(api, view), name, file)
        if ctx.has_client:
            ctx.notify(f"Saved {saved.path}")
        return str(saved.path)

    @implements(declared.annotations_walkthrough_load)
    async def walkthrough_load(ctx: CommandContext, path: Annotated[str, Ask("Load the Walkthrough: ")]) -> str:
        view = render.work_view(ctx) if ctx.has_client else ctx.view
        location = files.location_of(api, view, path)
        file = await files.load(api, location)
        state = await walks.start(Origin.of_file(files.origin_name(location)), file.draft(),
                                  client=ctx if ctx.has_client else None, view=view, file=file)
        return state.id

    for fn in (show, next_annotation, previous_annotation, ask, toggle, clear, popup_close, walkthrough_next,
               walkthrough_previous, walkthrough_goto, walkthrough_outline, walkthrough_ask, walkthrough_stop,
               walkthrough_save, walkthrough_load):
        api.register_command(fn)
