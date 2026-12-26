"""The assistant's Commands (``assistant/interfaces``)."""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.agent_sessions import SessionId
from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import CONSOLE
from kelpye_core_plugins.annotations.interfaces.models import MAX_QUOTE
from kelpye_core_plugins.assistant.implementations import questions
from kelpye_core_plugins.assistant.implementations.picker import SessionsPicker
from kelpye_core_plugins.assistant.implementations.sessions import Harnesses
from kelpye_core_plugins.assistant.interfaces import commands as declared
from kelpye_core_plugins.findandpick.interfaces import Pickers


def register(api: PluginApi, harnesses: Harnesses) -> None:
    @implements(declared.assistant_new)
    async def assistant_new(ctx: CommandContext, harness: str, resume: bool) -> str:
        return (await harnesses.start(ctx, harness, resume=resume)).session.id

    @implements(declared.assistant)
    async def assistant(ctx: CommandContext, session: str) -> None:
        found = harnesses.get(SessionId(session)) if session else await harnesses.current(ctx)
        if found is None:
            await harnesses.start(ctx)
        else:
            harnesses.show(ctx, found[1])

    @implements(declared.assistant_ask)
    async def assistant_ask(ctx: CommandContext, question: Annotated[str, Ask("Ask: ")]) -> None:
        text, view = question.strip(), ctx.view
        if not text:
            return
        if view.buffer.type.is_a(CONSOLE):  # nothing to point at: its text is only a screen
            await harnesses.ask(ctx, lambda directory: text)
        else:
            await harnesses.ask(ctx, lambda directory: questions.asked(api, view, text, directory))

    @implements(declared.assistant_explain_at_point)
    async def assistant_explain_at_point(ctx: CommandContext) -> None:
        view = ctx.view
        if view.buffer.type.is_a(CONSOLE):
            raise ValueError(f"{declared.assistant_explain_at_point.name} explains text in a file, not a terminal")
        r = questions.at_point(view)
        if r is None:
            raise ValueError("nothing to explain here: put the cursor on a word or select some text")
        if len(view.buffer.text.slice(r)) > MAX_QUOTE:
            raise ValueError(f"select at most {MAX_QUOTE} characters to explain")
        await harnesses.ask(ctx, lambda directory: questions.explain(api, view, r, directory))

    @implements(declared.assistant_sessions_pick)
    async def assistant_sessions_pick(ctx: CommandContext, query: str, limit: int) -> Any:
        return await api.service(Pickers).run(ctx, SessionsPicker, query=query, limit=limit)

    for fn in (assistant_new, assistant, assistant_ask, assistant_explain_at_point, assistant_sessions_pick):
        api.register_command(fn)
