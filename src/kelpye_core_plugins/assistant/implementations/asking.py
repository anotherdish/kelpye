"""Asking a Thread, as the Commands, follow-ups and explain-at-point do:
show its Buffer, then submit a ``Question`` with the LLM Context built for
the Thread's Agent Session."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye.interfaces.runtime.agent_threads import LaunchRefusal, LaunchRefused, Prompt, QueueFull, ThreadId, TurnId
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.content import TextPart
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.transcript import end_of
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.implementations.buffer import Assistant, ThreadView
from kelpye_core_plugins.assistant.implementations.mentions import absolute, mentions, resolve, root_of
from kelpye_core_plugins.assistant.implementations.slash import is_command
from kelpye_core_plugins.assistant.interfaces import ASSISTANT
from kelpye_core_plugins.assistant.interfaces.commands import assistant_resume
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, Inclusion, Question
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder


def refusal(server: str, e: LaunchRefused) -> str:
    """What to tell the user about a refused launch of ``server``."""
    match e.reason:
        case LaunchRefusal.UNKNOWN_SERVER:
            return f"{server!r} isn't in agent.servers: name it in init.py (the starter has examples)"
        case LaunchRefusal.AUTH_REQUIRED:
            return f"{server} needs you to log in first: {e.detail}"
        case LaunchRefusal.NO_SDK:
            return "launching agents needs the acp extra: install kelpye[acp] (uv sync --extra acp)"
        case LaunchRefusal.NOT_FOUND:
            return f"{server}'s program wasn't found: {e.detail}"
        case LaunchRefusal.UNTRUSTED_DECLINED:
            return f"{server} wasn't started: you declined it, as {e.detail}"
        case LaunchRefusal.NO_CLIENT_TO_ASK:
            return f"{server} wasn't started: no Client to ask about it, as {e.detail}"
        case LaunchRefusal.ATTACH_DENIED:
            return f"{server} wasn't started: agent.permissions denies agent-attach"
        case _:
            return f"{server} couldn't be started: {e}"


def show(assistant: Assistant, client: ClientContext, id: ThreadId, *, focus: bool = True) -> View:
    """Show ``id``'s Buffer in ``client``: where it is shown, else in an assistant View, else in a new View
    in its ``ui.region`` (the right dock by default)."""
    b = assistant.view(id).open()
    layout = client.layout
    v = next((v for v in layout.views() if v.buffer.id == b.id), None)
    if v is None and client.view.buffer.type.is_a(ASSISTANT) and not client.view.prompt:
        v = client.view
        v.show(b)
    if v is None:
        v = layout.open(b, focus=focus)
        end = end_of(b.text)
        v.select(SelectionSet.cursor(end))
        v.reveal(end)
    elif focus:
        layout.focus(v)
    return v


def session_of(api: PluginApi, tv: ThreadView) -> AgentSessionInfo | None:
    owner = tv.info.session
    return next((s for s in api.agent_sessions() if s.owner == owner), None) if owner is not None else None


async def _resolved(api: PluginApi, question: Question, tv: ThreadView, paths: Mapping[str, Location]) -> Question:
    """``question`` for ``tv``'s agent, with the files it mentions."""
    root = root_of(question.client or api.client_for(question.view), tv.info.cwd)
    return replace(question, mentions=mentions(await resolve(api, question.text, root, paths)),
                   reader=tv.info.cwd.host)


async def submit(api: PluginApi, assistant: Assistant, id: ThreadId, question: Question,
                 paths: Mapping[str, Location] = {}, *, now: bool = False) -> TurnId | None:
    """Send ``question`` to ``id``, resuming it if it ended, with the LLM Context of ``question.view`` built
    for its Agent Session. Its text is only ever the prompt's words; the files it mentions are looked up now,
    but for ``paths``, those already resolved. While a turn runs it waits (None), or with ``now`` goes as
    ``AgentThreads.send_now`` does. One of the agent's commands goes alone, unless it asks about something."""
    tv = assistant.view(id)
    with api.span("assistant.submit"):
        if tv.info.session is None:
            try:
                await api.agent_threads.resume(id)
            except LaunchRefused as e:
                raise ValueError(refusal(tv.info.server, e)) from None
            tv = assistant.view(id)
        session = session_of(api, tv)
        if session is None:
            raise ValueError(f"{tv.label}'s Agent Session ended; try again")
        question = await _resolved(api, question, tv, paths)
        if question.about is None and is_command(question.text, tv.info):
            text = absolute(question.text, question.mentions, tv.info.cwd.host)
            prompt = Prompt((TextPart(text),), question.text, mentions=question.mentions, command=True)
        else:
            context = await api.service(LLMContextBuilder).build(question, session, tv.info.capabilities)
            titles = tuple(e.title for e in context.entries if e.inclusion is not Inclusion.EXCLUDED)
            prompt = Prompt(context.parts, question.text, context.id, titles, question.mentions)
        try:
            return await api.agent_threads.submit(id, prompt, cause=question.cause, now=now)
        except QueueFull as e:
            raise ValueError(f"{tv.label} is busy: {e}") from None
        except LaunchRefused as e:
            raise ValueError(refusal(tv.info.server, e)) from None


async def preview(api: PluginApi, tv: ThreadView, view: View) -> Sequence[Entry]:
    """What ``tv``'s draft would be sent with now, asked from ``view``."""
    session = session_of(api, tv)
    if session is None:
        raise ValueError(f"{tv.label} isn't open: {assistant_resume.name} opens it")
    draft = tv.transcript.input_text() if tv.transcript is not None else ""
    question = await _resolved(api, Question(draft, view, without=frozenset(tv.without)), tv, tv.paths)
    return await api.service(LLMContextBuilder).preview(question, session, tv.info.capabilities)
