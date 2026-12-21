"""Asking a Thread, as the Commands, follow-ups and explain-at-point do:
show its Buffer, then submit a ``Question`` with the LLM Context built for
the Thread's Agent Session."""

from __future__ import annotations

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import LaunchRefusal, LaunchRefused, Prompt, ThreadBusy, ThreadId, TurnId
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.transcript import end_of
from kelpye.interfaces.ui.view import Initial, View
from kelpye_core_plugins.assistant.implementations.buffer import BUSY, Assistant
from kelpye_core_plugins.assistant.interfaces import ASSISTANT, CANCEL, SIDE, WIDTH
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Question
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


def cwd_of(view: View) -> Location:
    """Where a Thread asked for from ``view`` runs: its Buffer's Workspace root, else its directory."""
    b = view.buffer
    return b.containing_workspace.root if b.containing_workspace is not None else b.directory


def show(api: PluginApi, assistant: Assistant, client: ClientContext, id: ThreadId, *, focus: bool = True) -> View:
    """Show ``id``'s Buffer in ``client``: where it is shown, else in an assistant View, else beside its View."""
    b = assistant.view(id).open()
    layout = client.layout
    tiled = layout.views()
    v = next((v for v in tiled if v.buffer.id == b.id), None)
    if v is None and client.view.buffer.type.is_a(ASSISTANT) and not client.view.prompt:
        v = client.view
        v.show(b)
    if v is None:
        beside = client.view if any(t.id == client.view.id for t in tiled) else None
        v = layout.open(b, beside=beside, side=api.settings.get(SIDE), size=Initial(api.settings.get(WIDTH)),
                        focus=focus)
        end = end_of(b.text)
        v.select(SelectionSet.cursor(end))
        v.reveal(end)
    elif focus:
        layout.focus(v)
    return v


async def submit(api: PluginApi, assistant: Assistant, id: ThreadId, question: Question) -> TurnId:
    """Send ``question`` to ``id``, resuming it if it ended, with the LLM Context of ``question.view`` built
    for its Agent Session. Its text is only ever the prompt's words. Raises ValueError while it is busy."""
    tv = assistant.view(id)
    busy = f"{tv.label} is busy: {CANCEL} stops its turn"
    if tv.info.state in BUSY:
        raise ValueError(busy)
    with api.span("assistant.submit"):
        info = tv.info
        if info.session is None:
            try:
                info = await api.agent_threads.resume(id)
            except LaunchRefused as e:
                raise ValueError(refusal(info.server, e)) from None
        session = next((s for s in api.agent_sessions() if s.owner == info.session), None)
        if session is None:
            raise ValueError(f"{tv.label}'s Agent Session ended; try again")
        context = await api.service(LLMContextBuilder).build(question, session, info.capabilities)
        titles = tuple(e.title for e in context.entries if e.inclusion is not Inclusion.EXCLUDED)
        try:
            return await api.agent_threads.submit(id, Prompt(context.parts, question.text, context.id, titles),
                                                   cause=question.cause)
        except ThreadBusy:
            raise ValueError(busy) from None
