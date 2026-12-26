"""``FollowUps``: a question about a note goes to the session that placed it
while that runs, else to the current one, else to a new one if the user agrees."""

from __future__ import annotations

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUp, FollowUps
from kelpye_core_plugins.assistant.implementations import questions
from kelpye_core_plugins.assistant.implementations.sessions import Harnesses


class SessionFollowUps(FollowUps):
    def __init__(self, api: PluginApi, harnesses: Harnesses) -> None:
        self.api = api
        self.harnesses = harnesses

    async def ask(self, ctx: CommandContext, follow_up: FollowUp) -> None:
        with self.api.span("assistant.follow-up"):
            h = self.harnesses
            found = next(((s, t) for s, t in h.live() if s.id == follow_up.origin.session), None) \
                or await h.current(ctx, follow_up.view)
            if found is None:
                name, _ = await h.named(ctx, "")
                if await ctx.prompt.confirm(f"No agent is running here. Start {name} with this question? "):
                    await h.start(ctx, name, view=follow_up.view, compose=lambda d: questions.follow_up(self.api, follow_up, d))
                return
            session, terminal = found
            if ctx.has_client:
                h.show(ctx, terminal)
            await h.paste(terminal, questions.follow_up(self.api, follow_up, session.directory))
