"""The assistant's Commands (``assistant/interfaces``). Every Command that
takes ``session`` acts on the current one (``AssistantSessions.current``)
without it."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from kelpye.interfaces.hosts.host import FileKind
from kelpye.interfaces.hosts.location import Location, where
from kelpye.interfaces.runtime.agent_sessions import (
    AgentMessage,
    CantGoBack,
    LaunchRefused,
    SessionId,
    SessionState,
    TurnId,
    UserMessage,
    path_to,
)
from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.content import Mention
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.console import end_of
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.interfaces.models import MAX_QUOTE
from kelpye_core_plugins.assistant.implementations import asking, going
from kelpye_core_plugins.assistant.implementations.asking import refusal
from kelpye_core_plugins.assistant.implementations.branches import said
from kelpye_core_plugins.assistant.implementations.buffer import Assistant, SessionView
from kelpye_core_plugins.assistant.implementations.context import ContextPicker
from kelpye_core_plugins.assistant.implementations.explain import Pending, selector_at
from kelpye_core_plugins.assistant.implementations.going import Restore
from kelpye_core_plugins.assistant.implementations.picker import SessionsPicker
from kelpye_core_plugins.assistant.implementations.render import Link
from kelpye_core_plugins.assistant.implementations.rewind import RewindPicker
from kelpye_core_plugins.assistant.implementations.slash import clears
from kelpye_core_plugins.assistant.interfaces import ASSISTANT, DEFAULT_AGENT
from kelpye_core_plugins.assistant.interfaces import commands as declared
from kelpye_core_plugins.console.interfaces import ConsoleStart
from kelpye_core_plugins.editing.interfaces import Unit
from kelpye_core_plugins.editing.interfaces.commands import move
from kelpye_core_plugins.file_sync.interfaces import REVIEW_BUFFER
from kelpye_core_plugins.findandpick import FilesPicker
from kelpye_core_plugins.findandpick.interfaces import Pickers, go_to
from kelpye_core_plugins.llmcontext.interfaces.models import ItemRef, Question

MAX_LISTED = 500
"""How much of each message ``assistant-turns-list`` gives."""

_WORD = re.compile(r"\w+")


def at_point(view: View) -> Range | None:
    """The main selection without the blanks around it, else the word at or just before the cursor."""
    sel = view.selections.main
    text = view.buffer.text
    if sel.anchor != sel.head:
        r = sel.range
        chosen = text.slice(r)
        if not chosen.strip():
            return None
        start, end = text.offset_of(r.start), text.offset_of(r.end)
        lead, trail = len(chosen) - len(chosen.lstrip()), len(chosen) - len(chosen.rstrip())
        return Range(text.position_at(start + lead), text.position_at(end - trail))
    head = sel.head
    found = next((m for m in _WORD.finditer(text.line(head.line)) if m.start() <= head.col <= m.end()), None)
    return Range(Position(head.line, found.start()), Position(head.line, found.end())) if found else None


def clip(text: str) -> str:
    return text if len(text) <= MAX_LISTED else text[:MAX_LISTED] + " …"


def register(api: PluginApi, assistant: Assistant) -> None:
    sessions = api.agent_sessions

    async def session_id_of(ctx: CommandContext, session: str) -> SessionId:
        if session:
            if sessions.read(SessionId(session)) is None:
                raise ValueError(f"no session {session!r:.40} with a conversation here")
            return SessionId(session)
        found = await assistant.current(ctx.view) if ctx.has_client else None
        if found is None:
            raise ValueError(f"no Agent Session here; {declared.assistant_new.name} starts one")
        return found

    async def server_of(ctx: CommandContext, agent: str) -> str:
        if agent:
            return agent
        if default := api.settings.get(DEFAULT_AGENT):
            return default
        servers = list(sessions.servers())
        if not servers:
            raise ValueError("no agent.servers are configured: name one in init.py (the starter has examples)")
        if len(servers) == 1:
            return servers[0]
        picked = await ctx.prompt.choose("Agent: ", [Candidate(s, s) for s in servers])
        return picked

    async def start_root(ctx: CommandContext) -> Location:
        return await api.service(ConsoleStart).root(ctx.view if ctx.has_client else None)

    async def start(server: str, directory: Location) -> SessionId:
        try:
            return (await sessions.start(server, directory=directory)).id
        except LaunchRefused as e:
            raise ValueError(refusal(server, e)) from None

    async def resume(id: SessionId) -> None:
        try:
            await sessions.resume(id)
        except LaunchRefused as e:
            raise ValueError(refusal(assistant.view(id).info.name, e)) from None

    async def current_or_start(ctx: CommandContext, session: str) -> SessionId | None:
        """``session``, the current one, or a new one the user agrees to start."""
        if session or await assistant.current(ctx.view) is not None:
            return await session_id_of(ctx, session)
        directory = await start_root(ctx)
        server = await server_of(ctx, "")
        if not await ctx.prompt.confirm(f"No Agent Session here. Start one with {server} in {where(directory)}? "):
            return None
        return await start(server, directory)

    def show(ctx: CommandContext, id: SessionId, *, focus: bool = True) -> View:
        return asking.show(assistant, ctx, id, focus=focus)

    async def submit(ctx: CommandContext, id: SessionId, text: str, view: View, paths: Mapping[str, Location] = {},
                     without: frozenset[ItemRef] = frozenset(), *, now: bool = False) -> None:
        """Send ``text`` with the LLM Context of ``view``, or start the new session it asks for."""
        info = assistant.view(id).info
        if clears(text, info):
            show(ctx, await start(info.name, info.directory), focus=ctx.view.buffer.type.is_a(ASSISTANT))
            return
        question = Question(text, view, ctx if ctx.has_client else None, cause=ctx.invocation, without=without)
        await asking.submit(api, assistant, id, question, paths, now=now)

    def here(ctx: CommandContext) -> SessionView:
        tv = assistant.of(ctx.view.buffer)
        if tv is None or tv.transcript is None:
            raise ValueError("not an assistant Buffer")
        return tv

    async def jump(ctx: CommandContext, tv: SessionView, link: Link) -> None:
        path = PurePosixPath(link.path)
        if not path.is_absolute():
            path = PurePosixPath(tv.info.directory.path) / path
        location = Location(tv.info.directory.host, PurePosixPath(posixpath.normpath(str(path))))
        b = await api.buffers.open(location, create=False)
        v = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
        go_to(v, link.line - 1 if link.line is not None else None, 0)

    async def open_mention(ctx: CommandContext, m: Mention) -> None:
        """Open the file, or pick among the directory's files."""
        host = await api.host(m.location.host)
        if (await host.stat(m.location.path)).kind is FileKind.DIRECTORY:
            await api.service(Pickers).run(ctx, FilesPicker, cwd=m.location)
            return
        b = await api.buffers.open(m.location, create=False)
        v = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
        go_to(v, m.lines.first - 1 if m.lines is not None else None, 0)

    async def open_at_point(ctx: CommandContext, tv: SessionView, *, links: bool = True) -> None:
        head = ctx.view.selections.main.head
        found = tv.at_line(head.line)
        if found is None:
            return
        id, block, line = found
        if id is None:
            if tv.info.state in (SessionState.ENDED, SessionState.FAILED):
                await resume(tv.id)
            return
        mention = next((m for n, a, b, m in block.mentions if n == line and a <= head.col < b), None)
        if links and mention is not None:
            await open_mention(ctx, mention)
            return
        link = dict(block.links).get(line)
        if links and link is not None:
            await jump(ctx, tv, link)
        elif block.foldable:
            tv.toggle(id)

    # --- Commands ---------------------------------------------------------------------------

    @implements(declared.assistant_new)
    async def assistant_new(ctx: CommandContext, agent: str) -> str:
        directory = await start_root(ctx)
        id = await start(await server_of(ctx, agent), directory)
        show(ctx, id)
        return id

    @implements(declared.assistant_ask)
    async def assistant_ask(ctx: CommandContext, question: Annotated[str, Ask("Ask: ")], session: str) -> None:
        if not question.strip():
            return
        id = await current_or_start(ctx, session)
        if id is None:
            return
        show(ctx, id, focus=False)
        await submit(ctx, id, question.strip(), assistant.asking_view(ctx.view))

    @implements(declared.assistant_explain_at_point)
    async def assistant_explain_at_point(ctx: CommandContext) -> None:
        view = ctx.view
        if view.buffer.type.is_a(ASSISTANT):
            raise ValueError(f"{declared.assistant_explain_at_point.name} explains code, not an assistant Buffer")
        r = at_point(view)
        if r is None:
            raise ValueError("nothing to explain here: put the cursor on a word or select some text")
        symbol = view.buffer.text.slice(r)
        if len(symbol) > MAX_QUOTE:
            raise ValueError(f"select at most {MAX_QUOTE} characters to explain")
        selector = selector_at(view.buffer, r)
        id = await current_or_start(ctx, "")
        if id is None:
            return
        show(ctx, id, focus=False)
        explains = assistant.explains
        explains.expect(Pending(ctx.invocation, view.id, selector))
        try:
            await submit(ctx, id, f"Explain {symbol}", view)
        except BaseException:
            explains.forget(ctx.invocation)
            raise

    async def send(ctx: CommandContext, tv: SessionView, *, now: bool) -> None:
        """Send the input; with none, the next message queued if it is held or ``now``, or resume a stopped session."""
        t = tv.transcript
        assert t is not None
        text = t.input_text()
        if not text.strip():
            if tv.info.state in (SessionState.ENDED, SessionState.FAILED):
                await resume(tv.id)
            elif (queue := tv.conversation.queue) and (now or tv.info.state is SessionState.IDLE):
                await sessions.send_now(tv.id, queue[0].id)
            return
        t.set_input("")
        paths, without = dict(tv.paths), frozenset(tv.without)
        tv.sent()
        try:
            await submit(ctx, tv.id, text.strip(), assistant.asking_view(ctx.view), paths, without, now=now)
        except BaseException:
            if t.open and not t.input_text():
                t.set_input(text)
                tv.paths.update(paths)
                tv.without.update(without)
            raise

    @implements(declared.assistant_submit)
    async def assistant_submit(ctx: CommandContext) -> None:
        await send(ctx, here(ctx), now=False)

    @implements(declared.assistant_submit_now)
    async def assistant_submit_now(ctx: CommandContext) -> None:
        await send(ctx, here(ctx), now=True)

    @implements(declared.assistant_input_recall)
    async def assistant_recall(ctx: CommandContext, delta: int) -> None:
        tv = here(ctx)
        t = tv.transcript
        assert t is not None
        edge = t.input_start() if delta < 0 else end_of(t.buffer.text)
        if ctx.view.selections.main.head.line == edge.line:
            tv.recall(ctx.view, delta)
        else:
            await api.commands.run(move.with_args(unit=Unit.LINE, count=delta), view=ctx.view)

    @implements(declared.assistant_entry_open)
    async def assistant_open_entry(ctx: CommandContext) -> None:
        await open_at_point(ctx, here(ctx))

    @implements(declared.assistant_entry_toggle)
    async def assistant_toggle_entry(ctx: CommandContext) -> None:
        await open_at_point(ctx, here(ctx), links=False)

    @implements(declared.assistant)
    async def assistant_open(ctx: CommandContext, session: str) -> None:
        id = await current_or_start(ctx, session)
        if id is not None:
            show(ctx, id)

    @implements(declared.assistant_cancel)
    async def assistant_cancel(ctx: CommandContext, session: str) -> None:
        if not sessions.cancel(await session_id_of(ctx, session)) and ctx.has_client:
            ctx.notify("No turn is running")

    # --- branches ---

    def turn_at_point(ctx: CommandContext) -> tuple[SessionView, TurnId | None]:
        found = assistant.branches_at(ctx.view.buffer)
        if found is None:
            raise ValueError(f"name a turn: only {declared.assistant_branches_show.name}'s Buffer has one at point")
        tv, tree = found
        return tv, tree.at(ctx.view.selections.main.head.line)

    @implements(declared.assistant_turn_goto)
    async def assistant_turn_goto(ctx: CommandContext, turn: str, before: bool,
                                  restore: Literal["ask", "both", "conversation", "files"],
                                  session: str) -> None:
        to: TurnId | None
        if turn:
            id, to = await session_id_of(ctx, session), TurnId(turn)
        else:
            tv, to = turn_at_point(ctx)
            id = tv.id
        tv = assistant.view(id)
        message: UserMessage | None = None
        if to is not None and before:
            if to not in tv.turns:
                raise ValueError(f"no turn {turn!r:.40}")
            message, to = said(tv.entries.values()).get(to), tv.turns[to].parent
        went = await going.go(api, assistant, ctx, id, to, Restore(restore))
        if went is Restore.FILES:
            return
        tv = assistant.view(id)
        if message is not None:
            tv.edit(message)
        if ctx.has_client and not ctx.view.buffer.type.is_a(REVIEW_BUFFER):
            show(ctx, id)

    @implements(declared.assistant_files_undo)
    async def assistant_files_undo(ctx: CommandContext, session: str) -> None:
        await going.undo(api, assistant, ctx, await session_id_of(ctx, session))

    @implements(declared.assistant_turn_diff)
    async def assistant_turn_diff(ctx: CommandContext, turn: str, session: str) -> str:
        if turn:
            id, at = await session_id_of(ctx, session), TurnId(turn)
        else:
            tv, point = turn_at_point(ctx)
            if point is None:
                raise ValueError("nothing ran before the start")
            id, at = tv.id, point
        try:
            text = await sessions.diff(id, at)
        except CantGoBack as e:
            raise ValueError(str(e)) from None
        except KeyError:
            raise ValueError(f"no turn {turn!r:.40}") from None
        if ctx.has_client:
            going.show_text(api, ctx, "*turn changes*", text or "This turn changed no files.")
        return text

    @implements(declared.assistant_branches_show)
    async def assistant_branches(ctx: CommandContext, session: str) -> None:
        tv = assistant.view(await session_id_of(ctx, session))
        tree = tv.open_branches()
        v = next((v for v in ctx.layout.views() if v.buffer.id == tree.buffer.id), None)
        if v is not None:
            ctx.layout.focus(v)
        else:
            v = ctx.layout.open(tree.buffer)
        here = Position(tree.row_of(tv.conversation.head), 0)
        v.select(SelectionSet.cursor(here))
        v.reveal(here)

    @implements(declared.assistant_turn_toggle)
    def assistant_turn_toggle(ctx: CommandContext) -> None:
        tv, turn = turn_at_point(ctx)
        tv.open_branches().toggle(turn)

    @implements(declared.assistant_turns_list)
    async def assistant_turns(ctx: CommandContext, session: str) -> list[dict[str, Any]]:
        tv = assistant.view(await session_id_of(ctx, session))
        asked, path = said(tv.entries.values()), path_to(tv.turns, tv.conversation.head)
        answers: dict[TurnId, str] = {}
        for e in tv.entries.values():
            if e.turn is not None and isinstance(e.body, AgentMessage):
                answers[e.turn] = e.body.text
        return [{"id": t.id, "parent": t.parent, "started": t.started, "stop": t.stop.value if t.stop else None,
                 "asked": clip(asked[t.id].text) if t.id in asked else "", "answered": clip(answers.get(t.id, "")),
                 "files": list(t.files.changed) if t.files is not None else None,
                 "current": t.id in path, "head": t.id == tv.conversation.head, "can_continue": sessions.can_go(tv.id, t.id)}
                for t in tv.turns.values()]

    @implements(declared.assistant_rewind_pick)
    async def assistant_rewind(ctx: CommandContext, query: str, limit: int) -> Any:
        return await api.service(Pickers).run(ctx, RewindPicker, query=query, limit=limit)

    @implements(declared.assistant_delete)
    async def assistant_delete(ctx: CommandContext, session: str) -> None:
        id = await session_id_of(ctx, session)
        tv = assistant.view(id)
        name = tv.info.title or tv.label
        if not await ctx.prompt.confirm(f"Delete the session {name}? "):
            return
        await sessions.delete(id)

    @implements(declared.assistant_option_set)
    async def assistant_set_option(ctx: CommandContext, option: str, value: str, session: str) -> None:
        id = await session_id_of(ctx, session)
        options = assistant.view(id).conversation.options
        if not options:
            raise ValueError("the agent offers no options for this session")
        if not option:
            option = await ctx.prompt.choose(
                "Option: ", [Candidate(o.name, o.id, f"now {o.value}") for o in options])
        chosen = next((o for o in options if o.id == option), None)
        if chosen is None:
            raise ValueError(f"no option {option!r:.40}")
        new: str | bool
        if chosen.choices:
            new = value or await ctx.prompt.choose(
                f"{chosen.name}: ", [Candidate(c.name, c.value, c.value) for c in chosen.choices])
        elif value:
            new = value.lower() in ("true", "on", "yes", "1")
        else:
            new = not chosen.value
        await sessions.set_option(id, chosen.id, new)

    @implements(declared.assistant_sessions_pick)
    async def assistant_sessions(ctx: CommandContext, query: str, cwd: str, limit: int) -> Any:
        return await api.service(Pickers).run(ctx, SessionsPicker, query=query, cwd=cwd or await start_root(ctx),
                                              limit=limit)

    @implements(declared.assistant_context_pick)
    async def assistant_context(ctx: CommandContext, query: str, limit: int) -> Any:
        return await api.service(Pickers).run(ctx, ContextPicker, query=query, limit=limit)

    for fn in (assistant_new, assistant_ask, assistant_explain_at_point, assistant_submit, assistant_submit_now,
               assistant_recall, assistant_context, assistant_rewind, assistant_branches, assistant_turn_goto,
               assistant_turn_toggle, assistant_turns, assistant_files_undo, assistant_turn_diff,
               assistant_open_entry, assistant_toggle_entry, assistant_open, assistant_cancel,
               assistant_delete, assistant_set_option, assistant_sessions):
        api.register_command(fn)
