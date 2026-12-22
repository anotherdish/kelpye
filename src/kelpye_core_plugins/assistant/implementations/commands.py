"""The assistant's Commands (``assistant/interfaces``). Every Command that
takes ``thread`` acts on the current Thread (``AssistantThreads.current``)
without it."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from kelpye.interfaces.hosts.host import FileKind
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    AgentMessage,
    CantGoBack,
    LaunchRefused,
    ThreadId,
    ThreadState,
    TurnId,
    UserMessage,
    path_to,
)
from kelpye.interfaces.runtime.command import Ask, CommandContext, MouseRegion, command
from kelpye.interfaces.runtime.content import Mention
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.transcript import end_of
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.interfaces.models import MAX_QUOTE
from kelpye_core_plugins.assistant.implementations import asking, going
from kelpye_core_plugins.assistant.implementations.asking import refusal
from kelpye_core_plugins.assistant.implementations.branches import said
from kelpye_core_plugins.assistant.implementations.buffer import Assistant, ThreadView
from kelpye_core_plugins.assistant.implementations.context import ContextPicker
from kelpye_core_plugins.assistant.implementations.explain import Pending, selector_at
from kelpye_core_plugins.assistant.implementations.going import Restore
from kelpye_core_plugins.assistant.implementations.picker import ThreadsPicker
from kelpye_core_plugins.assistant.implementations.render import Link
from kelpye_core_plugins.assistant.implementations.rewind import RewindPicker
from kelpye_core_plugins.assistant.implementations.slash import clears
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    BRANCHES,
    BRANCHES_SHOW,
    BROWSE,
    CANCEL,
    CLOSE,
    CONTEXT,
    DEFAULT_AGENT,
    DELETE,
    EXPLAIN,
    FILES_UNDO,
    MOUSE,
    NEW,
    OPEN,
    OPEN_ENTRY,
    RECALL,
    RESUME,
    REWIND,
    SET_OPTION,
    SUBMIT,
    SUBMIT_NOW,
    THREADS,
    TOGGLE_ENTRY,
    TURN_DIFF,
    TURN_GOTO,
    TURN_TOGGLE,
    TURNS,
    TYPE,
    TYPING,
)
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.file_sync.interfaces import REVIEW_BUFFER
from kelpye_core_plugins.findandpick import FilesPicker
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, Pickers, go_to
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
    threads = api.agent_threads

    async def thread_of(ctx: CommandContext, thread: str) -> ThreadId:
        if thread:
            if threads.get(ThreadId(thread)) is None:
                raise ValueError(f"no thread {thread!r:.40}")
            return ThreadId(thread)
        found = await assistant.current(ctx.view) if ctx.has_client else None
        if found is None:
            raise ValueError(f"no assistant Thread here; {NEW} starts one")
        return found

    async def server_of(ctx: CommandContext, agent: str) -> str:
        if agent:
            return agent
        if default := api.settings.get(DEFAULT_AGENT):
            return default
        servers = list(threads.servers())
        if not servers:
            raise ValueError("no agent.servers are configured: name one in init.py (the starter has examples)")
        if len(servers) == 1:
            return servers[0]
        picked = await ctx.prompt.choose("Agent: ", [Candidate(s, s) for s in servers])
        return picked

    async def start(ctx: CommandContext, server: str) -> ThreadId:
        try:
            cwd, _ = await api.workspaces.working_root(ctx if ctx.has_client else None)
            info = await threads.start(server, cwd=cwd)
        except LaunchRefused as e:
            raise ValueError(refusal(server, e)) from None
        return info.id

    async def current_or_start(ctx: CommandContext, thread: str) -> ThreadId | None:
        """``thread``, the current Thread, or a new one the user agrees to start."""
        if thread or await assistant.current(ctx.view) is not None:
            return await thread_of(ctx, thread)
        server = await server_of(ctx, "")
        if not await ctx.prompt.confirm(f"No assistant Thread here. Start one with {server}? "):
            return None
        return await start(ctx, server)

    def show(ctx: CommandContext, id: ThreadId, *, focus: bool = True) -> View:
        return asking.show(assistant, ctx, id, focus=focus)

    async def submit(ctx: CommandContext, id: ThreadId, text: str, view: View, paths: Mapping[str, Location] = {},
                     without: frozenset[ItemRef] = frozenset(), *, now: bool = False) -> None:
        """Send ``text`` with the LLM Context of ``view``, or start the new Thread it asks for."""
        info = assistant.view(id).info
        if clears(text, info):
            try:
                new = await threads.start(info.server, cwd=info.cwd)
            except LaunchRefused as e:
                raise ValueError(refusal(info.server, e)) from None
            show(ctx, new.id, focus=ctx.view.buffer.type.is_a(ASSISTANT))
            return
        question = Question(text, view, ctx if ctx.has_client else None, cause=ctx.invocation, without=without)
        await asking.submit(api, assistant, id, question, paths, now=now)

    def here(ctx: CommandContext) -> ThreadView:
        tv = assistant.of(ctx.view.buffer)
        if tv is None or tv.transcript is None:
            raise ValueError("not an assistant Buffer")
        return tv

    async def jump(ctx: CommandContext, tv: ThreadView, link: Link) -> None:
        path = PurePosixPath(link.path)
        if not path.is_absolute():
            path = PurePosixPath(tv.info.cwd.path) / path
        location = Location(tv.info.cwd.host, PurePosixPath(posixpath.normpath(str(path))))
        b = await api.buffers.open(location, create=False)
        v = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
        go_to(v, link.line - 1 if link.line is not None else None, 0)

    async def open_mention(ctx: CommandContext, m: Mention) -> None:
        """Open the file, or pick among the directory's files."""
        host = await api.host(m.location.host)
        if (await host.stat(m.location.path)).kind is FileKind.DIRECTORY:
            await api.service(Pickers).run(ctx, FilesPicker, cwd=str(m.location.path))
            return
        b = await api.buffers.open(m.location, create=False)
        v = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
        go_to(v, m.lines.first - 1 if m.lines is not None else None, 0)

    async def open_at_point(ctx: CommandContext, tv: ThreadView, *, links: bool = True) -> None:
        head = ctx.view.selections.main.head
        found = tv.at_line(head.line)
        if found is None:
            return
        id, block, line = found
        if id is None:
            if tv.info.state in (ThreadState.ENDED, ThreadState.FAILED):
                await assistant_resume(ctx, tv.id)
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

    @command(NEW, label="new assistant thread")
    async def assistant_new(ctx: CommandContext, agent: str = "") -> str:
        """Start a Thread with ``agent`` (an agent.servers name; default: assistant.default_agent, the only
        one, else asks) in this View's Workspace, and show it (ui.region: the right dock by default). Returns its id."""
        id = await start(ctx, await server_of(ctx, agent))
        show(ctx, id)
        return id

    @command(ASK, label="ask assistant")
    async def assistant_ask(ctx: CommandContext, question: Annotated[str, Ask("Ask: ")], thread: str = "") -> None:
        """Ask the current Thread ``question``, sent with the LLM Context of this View; with no Thread here,
        offers to start one."""
        if not question.strip():
            return
        id = await current_or_start(ctx, thread)
        if id is None:
            return
        show(ctx, id, focus=False)
        await submit(ctx, id, question.strip(), assistant.asking_view(ctx.view))

    @command(EXPLAIN, label="explain at point")
    async def assistant_explain_at_point(ctx: CommandContext) -> None:
        """Ask the current Thread to explain the selection, else the word at point; its answer is placed as an
        annotation there once the turn ends. With no Thread here, offers to start one."""
        view = ctx.view
        if view.buffer.type.is_a(ASSISTANT):
            raise ValueError(f"{EXPLAIN} explains code, not an assistant Buffer")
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

    async def send(ctx: CommandContext, tv: ThreadView, *, now: bool) -> None:
        """Send the input; with none, the next message queued if it is held or ``now``, or resume an ended Thread."""
        t = tv.transcript
        assert t is not None
        text = t.input_text()
        if not text.strip():
            if tv.info.state in (ThreadState.ENDED, ThreadState.FAILED):
                await assistant_resume(ctx, tv.id)
            elif tv.info.queue and (now or tv.info.state is ThreadState.IDLE):
                await threads.send_now(tv.id, tv.info.queue[0].id)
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

    @command(SUBMIT, applies_to=ASSISTANT, label="send")
    async def assistant_submit(ctx: CommandContext) -> None:
        """Send the input to this Buffer's Thread with the LLM Context of the View you came from. While a turn
        runs it is queued, and sent once the turn ends. With nothing typed, send the next message of a queue
        held by a stopped turn, or resume the Thread if it ended."""
        await send(ctx, here(ctx), now=False)

    @command(SUBMIT_NOW, applies_to=ASSISTANT, label="send now")
    async def assistant_submit_now(ctx: CommandContext) -> None:
        """Send the input, or with nothing typed the next message queued, without waiting for the running turn:
        the agent takes it into that turn if it can, else the turn is cancelled first."""
        await send(ctx, here(ctx), now=True)

    @command(RECALL, applies_to=ASSISTANT, label="recall message")
    async def assistant_recall(ctx: CommandContext, delta: int) -> None:
        """In the input, move a line up (``delta`` -1) or down (+1); past its first or last line, replace it
        with an earlier or later message you sent in this Thread, your draft being the latest. With nothing
        typed, up first takes back the last message still queued."""
        tv = here(ctx)
        t = tv.transcript
        assert t is not None
        edge = t.input_start() if delta < 0 else end_of(t.buffer.text)
        if ctx.view.selections.main.head.line == edge.line:
            tv.recall(ctx.view, delta)
        else:
            await api.commands.run("move", view=ctx.view, unit="line", count=delta)

    async def browse(view: View) -> None:
        await api.commands.run("evil-state-set", view=view, state=NORMAL.name)
        tv = assistant.of(view.buffer)
        if tv is not None:
            tv.relock()

    @command(BROWSE, applies_to=ASSISTANT, label="browse transcript")
    async def assistant_browse(view: View) -> None:
        """Stop typing: move through, search and copy the transcript with vim's keys. The input is kept as it is."""
        await browse(view)

    @command(TYPE, applies_to=ASSISTANT, label="type")
    def assistant_type(ctx: CommandContext, at: Literal["here", "after", "end"] = "end") -> None:
        """Type in the input again: at or after the cursor if it is there, else at its end."""
        view, tv = ctx.view, here(ctx)
        t = tv.transcript
        assert t is not None
        text, head = view.buffer.text, view.selections.main.head
        if at == "end" or not t.in_input(view):
            head = end_of(text)
        elif at == "after":
            head = Position(head.line, min(head.col + 1, len(text.line(head.line))))
        view.set_key_state(TYPING)
        view.select(SelectionSet.cursor(head))
        view.reveal(head)
        tv.relock()

    @command(MOUSE, applies_to=ASSISTANT, label="mouse", internal=True)
    async def assistant_mouse(ctx: CommandContext, action: Literal["click", "drag", "wheel-up", "wheel-down"]) -> None:
        """The mouse while typing: the wheel scrolls, a click or drag in the input places the cursor or
        selects, and a click in the transcript browses from there."""
        hit = ctx.mouse
        tv = assistant.of(hit.view.buffer) if hit is not None else None
        if hit is None or tv is None or tv.transcript is None:
            return
        view = hit.view
        if action in ("wheel-up", "wheel-down"):
            view.scroll_rows(3 if action == "wheel-down" else -3)
        elif hit.region is MouseRegion.TEXT and hit.pos is not None:
            typing = hit.pos >= tv.transcript.input_start()
            if action == "drag":
                if typing:
                    view.select(SelectionSet((Selection(view.selections.main.anchor, hit.pos),)))
                return
            if not typing:
                await browse(view)
            view.select(SelectionSet.cursor(hit.pos))

    @command(OPEN_ENTRY, applies_to=ASSISTANT, label="open entry", jump=True)
    async def assistant_open_entry(ctx: CommandContext) -> None:
        """Open the file mentioned at point, or the one the entry points at, or fold or unfold it."""
        await open_at_point(ctx, here(ctx))

    @command(TOGGLE_ENTRY, applies_to=ASSISTANT, label="fold entry")
    async def assistant_toggle_entry(ctx: CommandContext) -> None:
        """Fold or unfold the thought, tool call or context list at point."""
        await open_at_point(ctx, here(ctx), links=False)

    @command(OPEN, label="open assistant")
    async def assistant_open(ctx: CommandContext, thread: str = "") -> None:
        """Show the current Thread's Buffer (``thread``: that one's); with no Thread here, offers to start one."""
        id = await current_or_start(ctx, thread)
        if id is not None:
            show(ctx, id)

    @command(CANCEL, label="cancel turn")
    async def assistant_cancel(ctx: CommandContext, thread: str = "") -> None:
        """Stop the current Thread's running turn."""
        if not threads.cancel(await thread_of(ctx, thread)) and ctx.has_client:
            ctx.notify("No turn is running")

    @command(CLOSE, label="close thread")
    async def assistant_close(ctx: CommandContext, thread: str = "") -> None:
        """End the current Thread's Agent Session; its Buffer stays, and resuming continues it."""
        await threads.close(await thread_of(ctx, thread))

    @command(RESUME, label="resume thread")
    async def assistant_resume(ctx: CommandContext, thread: str = "") -> None:
        """Open an ended Thread again with a new Agent Session, and show it."""
        id = await thread_of(ctx, thread)
        info = assistant.view(id).info
        if info.state in (ThreadState.ENDED, ThreadState.FAILED):
            try:
                await threads.resume(id)
            except LaunchRefused as e:
                raise ValueError(refusal(info.server, e)) from None
        if ctx.has_client:
            show(ctx, id)

    # --- branches ---

    def turn_at_point(ctx: CommandContext) -> tuple[ThreadView, TurnId | None]:
        found = assistant.branches_at(ctx.view.buffer)
        if found is None:
            raise ValueError(f"name a turn: only {BRANCHES_SHOW}'s Buffer has one at point")
        tv, tree = found
        return tv, tree.at(ctx.view.selections.main.head.line)

    @command(TURN_GOTO, label="continue from turn",
             consequence="Move the conversation to another point, and put files back as they were there")
    async def assistant_turn_goto(ctx: CommandContext, turn: str = "", before: bool = False,
                                  restore: Literal["ask", "both", "conversation", "files"] = "ask",
                                  thread: str = "") -> None:
        """Continue the conversation after ``turn`` (default: the one at point among the branches), or with
        ``before`` from before it, with its message back in the input. The next message follows there; what
        followed until now stays as a branch. ``restore`` says what goes: the ``conversation``, the ``files`` its
        turns changed, or ``both``; by default it asks if any files would change. A running turn must end first."""
        to: TurnId | None
        if turn:
            id, to = await thread_of(ctx, thread), TurnId(turn)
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

    @command(FILES_UNDO, label="undo restored files",
             consequence="Put the files back as they were before the last restore")
    async def assistant_files_undo(ctx: CommandContext, thread: str = "") -> None:
        """Put the files back as they were before the current Thread's last restore; again, to redo it."""
        await going.undo(api, assistant, ctx, await thread_of(ctx, thread))

    @command(TURN_DIFF, label="show turn's changes")
    async def assistant_turn_diff(ctx: CommandContext, turn: str = "", thread: str = "") -> str:
        """Show what changed in the files during ``turn`` (default: the one at point among the branches), by
        whoever changed them, and return it as a unified diff."""
        if turn:
            id, at = await thread_of(ctx, thread), TurnId(turn)
        else:
            tv, point = turn_at_point(ctx)
            if point is None:
                raise ValueError("nothing ran before the start")
            id, at = tv.id, point
        try:
            text = await threads.diff(id, at)
        except CantGoBack as e:
            raise ValueError(str(e)) from None
        except KeyError:
            raise ValueError(f"no turn {turn!r:.40}") from None
        if ctx.has_client:
            going.show_text(api, ctx, "*turn changes*", text or "This turn changed no files.")
        return text

    @command(BRANCHES_SHOW, label="assistant branches")
    async def assistant_branches(ctx: CommandContext, thread: str = "") -> None:
        """Show every branch of the current Thread as a tree of its Turns: RET continues from the one at
        point, TAB shows its conversation."""
        tv = assistant.view(await thread_of(ctx, thread))
        tree = tv.open_branches()
        v = next((v for v in ctx.layout.views() if v.buffer.id == tree.buffer.id), None)
        if v is not None:
            ctx.layout.focus(v)
        else:
            v = ctx.layout.open(tree.buffer)
        here = Position(tree.row_of(tv.info.head), 0)
        v.select(SelectionSet.cursor(here))
        v.reveal(here)

    @command(TURN_TOGGLE, applies_to=BRANCHES, label="fold turn")
    def assistant_turn_toggle(ctx: CommandContext) -> None:
        """Show or hide the conversation of the Turn at point."""
        tv, turn = turn_at_point(ctx)
        tv.open_branches().toggle(turn)

    @command(TURNS, label="list turns")
    async def assistant_turns(ctx: CommandContext, thread: str = "") -> list[dict[str, Any]]:
        """Every Turn of the current Thread, on every branch, oldest first: its id, the ``parent`` it followed,
        what was asked and answered, the ``files`` that changed (null: no checkpoint), whether it is on the ``current`` branch and is its ``head``, and whether the
        conversation can continue after it."""
        tv = assistant.view(await thread_of(ctx, thread))
        asked, path = said(tv.entries.values()), path_to(tv.turns, tv.info.head)
        answers: dict[TurnId, str] = {}
        for e in tv.entries.values():
            if e.turn is not None and isinstance(e.body, AgentMessage):
                answers[e.turn] = e.body.text
        return [{"id": t.id, "parent": t.parent, "started": t.started, "stop": t.stop.value if t.stop else None,
                 "asked": clip(asked[t.id].text) if t.id in asked else "", "answered": clip(answers.get(t.id, "")),
                 "files": list(t.files.changed) if t.files is not None else None,
                 "current": t.id in path, "head": t.id == tv.info.head, "can_continue": threads.can_go(tv.id, t.id)}
                for t in tv.turns.values()]

    @command(REWIND, label="rewind assistant",
             doc=f"{RewindPicker.description}.\n\nThe {REWIND} picker: see ``findandpick``.")
    async def assistant_rewind(ctx: CommandContext, query: str = "", limit: int = DEFAULT_LIMIT) -> Any:
        return await api.service(Pickers).run(ctx, RewindPicker, query=query, limit=limit)

    @command(DELETE, label="delete thread")
    async def assistant_delete(ctx: CommandContext, thread: str = "") -> None:
        """After asking, close the current Thread and forget it: kelpye's record, its Buffer, and the agent's
        own session where the agent can delete it."""
        id = await thread_of(ctx, thread)
        tv = assistant.view(id)
        name = tv.info.title or tv.label
        if not await ctx.prompt.confirm(f"Delete the thread {name}? "):
            return
        await threads.delete(id)

    @command(SET_OPTION, label="set thread option")
    async def assistant_set_option(ctx: CommandContext, option: str = "", value: str = "", thread: str = "") -> None:
        """Set one of the options the agent offers for the current Thread, such as its mode; asks which and
        to what unless given (on/off options: ``true`` or ``false``)."""
        id = await thread_of(ctx, thread)
        options = assistant.view(id).info.options
        if not options:
            raise ValueError("the agent offers no options for this thread")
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
        await threads.set_option(id, chosen.id, new)

    @command(THREADS, label="assistant threads",
             doc=f"{ThreadsPicker.description}.\n\nThe {THREADS} picker: see ``findandpick``.")
    async def assistant_threads(ctx: CommandContext, query: str = "", cwd: str = "",
                                limit: int = DEFAULT_LIMIT) -> Any:
        return await api.service(Pickers).run(ctx, ThreadsPicker, query=query, cwd=cwd, limit=limit)

    @command(CONTEXT, label="assistant context",
             doc=f"{ContextPicker.description}.\n\nThe {CONTEXT} picker: see ``findandpick``.")
    async def assistant_context(ctx: CommandContext, query: str = "", limit: int = DEFAULT_LIMIT) -> Any:
        return await api.service(Pickers).run(ctx, ContextPicker, query=query, limit=limit)

    for fn in (assistant_new, assistant_ask, assistant_explain_at_point, assistant_submit, assistant_submit_now,
               assistant_recall, assistant_context, assistant_rewind, assistant_branches, assistant_turn_goto,
               assistant_turn_toggle, assistant_turns, assistant_files_undo, assistant_turn_diff,
               assistant_browse, assistant_type, assistant_mouse, assistant_open_entry,
               assistant_toggle_entry, assistant_open, assistant_cancel, assistant_close, assistant_resume,
               assistant_delete, assistant_set_option, assistant_threads):
        api.register_command(fn)
