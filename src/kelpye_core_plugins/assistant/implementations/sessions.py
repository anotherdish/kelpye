"""The harnesses running now: which is current, starting and showing one, and
putting a question in its input. Nothing is kept: the core's live sessions and
their terminals are all there is, so a Reload loses nothing."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_sessions import (
    AgentSessionInfo,
    HarnessSession,
    LaunchRefusal,
    LaunchRefused,
    SessionId,
)
from kelpye.interfaces.runtime.command import ClientContext, CommandContext
from kelpye.interfaces.runtime.events import EventRecord, TerminalEnded
from kelpye.interfaces.runtime.harness import MAX_PROMPT, Harness
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.terminal import LiveTerminal, TerminalState, display
from kelpye.interfaces.text.buffer_type import HARNESS
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import Region, View
from kelpye_core_plugins.assistant.interfaces import DEFAULT_HARNESS, HARNESSES
from kelpye_core_plugins.console.interfaces import ConsoleStart
from kelpye_core_plugins.terminal.interfaces import SCROLLBACK_LINES
from kelpye_core_plugins.terminal.interfaces.environment import environment

PASTE_SECONDS = 5.0
"""How long a harness that is still starting has to turn bracketed paste on."""

type Compose = Callable[[Location], str]
"""A question for a session working in that directory."""


def refusal(name: str, e: LaunchRefused) -> str:
    """What to tell the user about a refused launch of ``name``."""
    match e.reason:
        case LaunchRefusal.UNTRUSTED_DECLINED:
            return f"{name} wasn't started: you declined it, as {e.detail}"
        case LaunchRefusal.NO_CLIENT_TO_ASK:
            return f"{name} wasn't started: no Client to ask about it, as {e.detail}"
        case LaunchRefusal.STOPPED:
            return e.detail
        case _:
            return f"{name} wasn't started: {e.detail}"


class Harnesses:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        api.subscribe(TerminalEnded, self._ended)
        for t in api.terminals.all():
            self._sweep(t)  # it ended while a Reload had this Plugin unloaded

    def configured(self) -> dict[str, Harness]:
        found = dict(self.api.settings.get(HARNESSES))
        if not found:
            raise ValueError("no assistant.harnesses are configured: name one in init.py (the starter has examples)")
        return found

    async def named(self, ctx: CommandContext, name: str) -> tuple[str, Harness]:
        found = self.configured()
        name = name or self.api.settings.get(DEFAULT_HARNESS) or (next(iter(found)) if len(found) == 1 else "")
        if not name:
            name = await ctx.prompt.choose("Agent: ", [Candidate(n, n) for n in found])
        if name not in found:
            raise ValueError(f"{name!r:.40} isn't in assistant.harnesses: {', '.join(found)}")
        return name, found[name]

    # --- which ---------------------------------------------------------------------------------------

    def live(self) -> list[tuple[AgentSessionInfo, LiveTerminal]]:
        """Newest last."""
        sessions = self.api.agent_sessions
        return [(s, t) for s in sessions.live() if (t := sessions.terminal(s.id)) is not None]

    def get(self, id: SessionId) -> tuple[AgentSessionInfo, LiveTerminal]:
        found = next(((s, t) for s, t in self.live() if s.id == id), None)
        if found is None:
            raise ValueError(f"no agent {id!r:.40} is running here")
        return found

    async def current(self, client: CommandContext, view: View | None = None) -> tuple[AgentSessionInfo, LiveTerminal] | None:
        """The current session of ``view``, else of the Command's View."""
        live, view = self.live(), view or (client.view if client.has_client else None)
        if view is not None and (own := next(((s, t) for s, t in live if t.buffer is view.buffer), None)):
            return own
        root = await self.root(view)
        here = [(s, t) for s, t in live if s.directory == root]
        shown = [v.buffer for v in client.layout.views()] if client.has_client else []
        return next(((s, t) for s, t in reversed(here) if t.buffer in shown), here[-1] if here else None)

    async def root(self, view: View | None) -> Location:
        return await self.api.service(ConsoleStart).root(view)

    # --- doing ---------------------------------------------------------------------------------------

    async def start(self, ctx: CommandContext, name: str = "", *, view: View | None = None, compose: Compose | None = None,
                    resume: bool = False) -> HarnessSession:
        """Start one where one from ``view``, else from the Command's View, works, and show it;
        ``compose`` makes its first question."""
        name, harness = await self.named(ctx, name)
        directory = await self.root(view or (ctx.view if ctx.has_client else None))
        question = compose(directory) if compose is not None else None
        try:
            made = await self.api.agent_sessions.launch(
                name, harness, directory=directory, prompt=question, resume=resume,
                env=environment(self.api, directory), scrollback_lines=self.api.settings.get(SCROLLBACK_LINES, directory))
        except LaunchRefused as e:
            raise ValueError(refusal(name, e)) from None
        if ctx.has_client:
            self.show(ctx, made.terminal)
        if question is not None and not harness.takes_prompt:
            await self.paste(made.terminal, question)
        return made

    async def ask(self, ctx: CommandContext, compose: Compose) -> None:
        """Put a question in the current session's input, or start one with it."""
        found = await self.current(ctx)
        if found is None:
            await self.start(ctx, compose=compose)
            return
        session, terminal = found
        question = compose(session.directory)
        self.show(ctx, terminal)
        await self.paste(terminal, question)

    def show(self, client: ClientContext, terminal: LiveTerminal) -> View:
        """Focus ``terminal`` where it is shown, else in the dock View that shows another agent, else in a
        new View in its ``ui.region``."""
        layout = client.layout
        views = [*layout.views(), *layout.floats()]
        view = next((v for v in views if v.buffer is terminal.buffer), None)
        if view is None:
            view = next((v for v in views if v.buffer.type.is_a(HARNESS)
                         and layout.region_of(v) not in (Region.MAIN, None)), None)
            if view is None:
                return layout.open(terminal.buffer)
            view.show(terminal.buffer)
        layout.focus(view)
        return view

    async def paste(self, terminal: LiveTerminal, text: str) -> None:
        """Type ``text`` into the harness as a paste, never with Enter. One that
        never turns bracketed paste on gets it on one line, as each newline
        would be an Enter to it."""
        with self.api.span("assistant.paste"):
            clean = display(text, MAX_PROMPT, keep="\n\t")
            for _ in range(int(PASTE_SECONDS / 0.05)):
                if (r := terminal.reader) is not None and r.modes.bracketed_paste:
                    break
                await asyncio.sleep(0.05)
            reader = terminal.reader
            if reader is None or terminal.state is not TerminalState.RUNNING:
                raise ValueError(f"{terminal.buffer.name} has ended")
            terminal.send(reader.encode_paste(clean if reader.modes.bracketed_paste else " ".join(clean.split())))

    # --- ending --------------------------------------------------------------------------------------

    def _ended(self, record: EventRecord[TerminalEnded]) -> None:
        terminal = next((t for t in self.api.terminals.all() if t.buffer.id == record.event.buffer), None)
        if terminal is not None:
            self._sweep(terminal)

    def _sweep(self, terminal: LiveTerminal) -> None:
        """Close a harness that ended well, with the dock Views showing it; one that failed stays to be read."""
        if not terminal.buffer.type.is_a(HARNESS) or terminal.state is not TerminalState.ENDED or terminal.exit_code != 0:
            return
        for client in self.api.clients():
            for v in client.layout.views():
                if v.buffer is terminal.buffer and client.layout.region_of(v) is not Region.MAIN:
                    client.layout.close(v)
        self.api.buffers.close(terminal.buffer)
