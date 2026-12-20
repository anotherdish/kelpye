"""The ``annotations`` Plugin: agents anchor Markdown notes on code and run
guided Walkthroughs through them (``annotations/interfaces``).

``SPC a a`` shows the annotation at point, ``SPC a f`` asks a follow-up
about it, ``] a`` / ``[ a`` move between annotations, ``SPC a t`` hides or shows one agent's, ``SPC a c`` clears them.
While a Walkthrough runs, ``] w`` / ``[ w`` step it from any View; its
outline takes ``RET`` (or a click), ``n``, ``p``, ``a`` and ``q``, and a
popup ``q`` and ``RET`` (on a follow-up line).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye_core_plugins.annotations.interfaces import (
    ASK,
    CLEAR,
    NEXT,
    PLUGIN,
    PREVIOUS,
    SHOW,
    TOGGLE,
    WALKTHROUGH,
    WALKTHROUGH_ASK,
    WALKTHROUGH_GOTO,
    WALKTHROUGH_LOAD,
    WALKTHROUGH_NEXT,
    WALKTHROUGH_OUTLINE,
    WALKTHROUGH_PREVIOUS,
    WALKTHROUGH_SAVE,
    WALKTHROUGH_STOP,
)


class AnnotationsPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyBind("a a", SHOW),  # SPC a is the assistant Plugin's prefix
        KeyBind("a f", ASK),
        KeyBind("a t", TOGGLE),
        KeyBind("a c", CLEAR),
        KeyPrefix("a w", "walkthrough"),
        KeyBind("a w o", WALKTHROUGH_OUTLINE),
        KeyBind("a w g", WALKTHROUGH_GOTO),
        KeyBind("a w s", WALKTHROUGH_SAVE),
        KeyBind("a w l", WALKTHROUGH_LOAD),
        KeyBind("a w q", WALKTHROUGH_STOP),
    )
    keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("]", "next"),
        KeyPrefix("[", "previous"),
        KeyBind("] a", NEXT),
        KeyBind("[ a", PREVIOUS),
    )
    activity_keybinds: ClassVar[Mapping[Activity, tuple[KeyEntry, ...]]] = MappingProxyType({
        WALKTHROUGH: (
            KeyPrefix("]", "next"),
            KeyPrefix("[", "previous"),
            KeyBind("] w", WALKTHROUGH_NEXT),
            KeyBind("[ w", WALKTHROUGH_PREVIOUS),
        ),
    })
    # Placing and stepping through notes changes no file; saving writes into the Workspace and loading
    # replays a file's notes, so those ask.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        "agent-annotations-*": "allow",
        "annotations-*": "allow",
        "walkthrough-*": "allow",
        WALKTHROUGH_SAVE: "prompt",
        WALKTHROUGH_LOAD: "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import INITIAL_KEY_STATE
        from kelpye_core_plugins.annotations.implementations import commands, llm_context
        from kelpye_core_plugins.annotations.implementations.resolve import Resolver
        from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore
        from kelpye_core_plugins.annotations.implementations.tools import TOOLS
        from kelpye_core_plugins.annotations.implementations.walkthrough import WalkthroughsService
        from kelpye_core_plugins.annotations.interfaces import FACES, OUTLINE, SETTINGS
        from kelpye_core_plugins.annotations.interfaces.service import Annotations, Walkthroughs
        from kelpye_core_plugins.evil.interfaces import NORMAL

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(OUTLINE)
        api.register_activity(WALKTHROUGH)
        outline = api.at(OUTLINE)
        outline.values.set(INITIAL_KEY_STATE, NORMAL)  # j / k move as in any read-only Buffer
        outline.keymap.bind(
            KeyBind("RET", WALKTHROUGH_GOTO),
            KeyBind("<mouse-1>", WALKTHROUGH_GOTO),
            KeyBind("n", WALKTHROUGH_NEXT),
            KeyBind("p", WALKTHROUGH_PREVIOUS),
            KeyBind("a", WALKTHROUGH_ASK),
            KeyBind("q", WALKTHROUGH_STOP),
        )
        store = AnnotationsStore(api, Resolver(api))
        walks = WalkthroughsService(api, store)
        api.provide(Annotations, store)
        api.provide(Walkthroughs, walks)
        commands.register(api, store, walks)
        llm_context.register(api, store)
        for tool in TOOLS:
            api.register_extension(tool)


__all__ = ["AnnotationsPlugin"]
