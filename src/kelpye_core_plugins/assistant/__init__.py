"""The ``assistant`` Plugin: talk to launched agents (``agent.servers``) in
assistant Buffers, one per Thread (``assistant/interfaces``).

``SPC a n`` starts a Thread beside the current View, ``SPC a q`` asks the
current Thread with the LLM Context of the View you ask from, ``SPC a e``
asks it to explain the selection or word at point (the answer is placed as
an annotation there), ``SPC a o``
shows its Buffer, ``SPC a s`` picks among Threads (live, kept, and the
agent's own sessions), ``SPC a k`` cancels the running turn (the starter
mounts ``AGENTS`` at ``SPC a``). In an assistant Buffer, ``C-c C-c`` (or
``SPC m c``) sends the input, ``C-c C-k`` (``SPC m k``) cancels the turn,
``RET`` sends it (in the input) or opens the entry at point, ``TAB`` folds or
unfolds it.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import AGENTS, CTL_C, LOCAL
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.annotations import AnnotationsPlugin
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    CANCEL,
    EXPLAIN,
    NEW,
    OPEN,
    OPEN_ENTRY,
    PLUGIN,
    RETURN,
    SUBMIT,
    THREADS,
    TOGGLE_ENTRY,
)
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.findandpick import FindAndPickPlugin
from kelpye_core_plugins.llmcontext import LLMContextPlugin


class AssistantPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (AnnotationsPlugin, LLMContextPlugin, FindAndPickPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(AGENTS, KeyBind("n", NEW), KeyBind("q", ASK), KeyBind("s", THREADS), KeyBind("o", OPEN),
                 KeyBind("k", CANCEL), KeyBind("e", EXPLAIN)),
        KeyOffer(LOCAL, KeyBind("c", SUBMIT), KeyBind("k", CANCEL), at=ASSISTANT),
        KeyOffer(CTL_C, KeyBind("C-c", SUBMIT), KeyBind("C-k", CANCEL), at=ASSISTANT),
        KeyOffer(None, KeyBind("RET", RETURN), KeyBind("TAB", TOGGLE_ENTRY), at=ASSISTANT, state=NORMAL),
    )
    # Listing Threads and opening what an entry points at change nothing. Prompting, cancelling and
    # managing Threads stay with the user: AgentThreads refuses those calls from agents anyway.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys((THREADS, OPEN_ENTRY), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import BufferClosed, ViewFocused
        from kelpye.interfaces.ui.transcript import Transcript
        from kelpye.interfaces.ui.view import Wrap
        from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUps
        from kelpye_core_plugins.assistant.implementations import commands
        from kelpye_core_plugins.assistant.implementations.buffer import Assistant
        from kelpye_core_plugins.assistant.implementations.follow_ups import ThreadFollowUps
        from kelpye_core_plugins.assistant.implementations.modeline import mode_line
        from kelpye_core_plugins.assistant.implementations.picker import ThreadsPicker
        from kelpye_core_plugins.assistant.interfaces import FACES, SETTINGS, AssistantThreads

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(ASSISTANT)
        assistant = Assistant(api)
        at = api.at(ASSISTANT)
        at.values.set(core_settings.MODE_LINE, mode_line(assistant))
        at.values.set(core_settings.INITIAL_KEY_STATE, NORMAL)  # evil's keys: you write prose here
        at.values.set(core_settings.WRAP, Wrap.WORD)  # agents write long paragraphs
        at.view_decorator(assistant.decorate)
        api.provide(AssistantThreads, assistant)
        api.provide(FollowUps, ThreadFollowUps(api, assistant))
        api.add_middleware(Transcript.middleware(assistant.transcript_of))
        api.subscribe(BufferClosed, assistant.on_closed)
        api.subscribe(ViewFocused, assistant.on_focused)
        api.spawn_task(assistant.follow(), name="assistant threads")
        commands.register(api, assistant)
        api.register_extension(ThreadsPicker)


__all__ = ["AssistantPlugin"]
