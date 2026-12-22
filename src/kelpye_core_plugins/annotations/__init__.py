"""The ``annotations`` Plugin: agents anchor Markdown notes on code and run
guided Walkthroughs through them (``annotations/interfaces``).

It offers its keys in its ``ANNOTATIONS`` Keyspace (the starter: ``SPC a
m``): ``m`` shows the annotation at point, ``f`` asks a follow-up about it,
``t`` hides or shows one agent's, ``c`` clears them; and in
``WALKTHROUGH_KEYS`` (``SPC a w``). ``] a`` / ``[ a`` move between
annotations; while a Walkthrough runs, ``] w`` / ``[ w`` step it from any
View. Its outline takes ``RET`` (or a click), ``n``, ``p``, ``a`` and
``q``, and a popup ``q`` and ``RET`` (on a follow-up line).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import NEXT as NEXT_KEYS
from kelpye.interfaces.core_defaults import PREVIOUS as PREVIOUS_KEYS
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.annotations.interfaces import (
    ANNOTATIONS,
    ASK,
    CLEAR,
    NEXT,
    OUTLINE,
    PLUGIN,
    POPUP,
    POPUP_CLOSE,
    PREVIOUS,
    SHOW,
    TOGGLE,
    WALKTHROUGH,
    WALKTHROUGH_ASK,
    WALKTHROUGH_GOTO,
    WALKTHROUGH_KEYS,
    WALKTHROUGH_LOAD,
    WALKTHROUGH_NEXT,
    WALKTHROUGH_OUTLINE,
    WALKTHROUGH_PREVIOUS,
    WALKTHROUGH_SAVE,
    WALKTHROUGH_STOP,
)


class AnnotationsPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(ANNOTATIONS, KeyBind("m", SHOW), KeyBind("f", ASK), KeyBind("t", TOGGLE), KeyBind("c", CLEAR)),
        KeyOffer(WALKTHROUGH_KEYS, KeyBind("o", WALKTHROUGH_OUTLINE), KeyBind("g", WALKTHROUGH_GOTO),
                 KeyBind("s", WALKTHROUGH_SAVE), KeyBind("l", WALKTHROUGH_LOAD), KeyBind("q", WALKTHROUGH_STOP)),
        KeyOffer(NEXT_KEYS, KeyBind("a", NEXT)),
        KeyOffer(PREVIOUS_KEYS, KeyBind("a", PREVIOUS)),
        KeyOffer(NEXT_KEYS, KeyBind("w", WALKTHROUGH_NEXT), at=WALKTHROUGH),
        KeyOffer(PREVIOUS_KEYS, KeyBind("w", WALKTHROUGH_PREVIOUS), at=WALKTHROUGH),
        KeyOffer(None, KeyBind("RET", WALKTHROUGH_GOTO), KeyBind("<mouse-1>", WALKTHROUGH_GOTO),
                 KeyBind("n", WALKTHROUGH_NEXT), KeyBind("p", WALKTHROUGH_PREVIOUS), KeyBind("a", WALKTHROUGH_ASK),
                 KeyBind("q", WALKTHROUGH_STOP), at=OUTLINE),
        KeyOffer(None, KeyBind("q", POPUP_CLOSE), KeyBind("RET", ASK), at=POPUP),
    )
    # Placing and stepping through notes changes no file; saving writes into the Workspace and loading
    # replays a file's notes, so those ask.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        "agent-annotations-*": "allow",
        "annotations-*": "allow",
        WALKTHROUGH_SAVE: "prompt",
        WALKTHROUGH_LOAD: "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import INITIAL_KEY_STATE, REGION
        from kelpye.interfaces.ui.view import Region
        from kelpye_core_plugins.annotations.implementations import commands, llm_context
        from kelpye_core_plugins.annotations.implementations.resolve import Resolver
        from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore
        from kelpye_core_plugins.annotations.implementations.tools import TOOLS
        from kelpye_core_plugins.annotations.implementations.walkthrough import WalkthroughsService
        from kelpye_core_plugins.annotations.interfaces import FACES, SETTINGS
        from kelpye_core_plugins.annotations.interfaces.service import Annotations, Walkthroughs
        from kelpye_core_plugins.evil.interfaces import NORMAL

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(OUTLINE)
        api.register_buffer_type(POPUP)
        api.register_activity(WALKTHROUGH)
        outline = api.at(OUTLINE)
        outline.values.set(INITIAL_KEY_STATE, NORMAL)  # j / k move as in any read-only Buffer
        outline.values.set(REGION, Region.RIGHT)
        store = AnnotationsStore(api, Resolver(api))
        walks = WalkthroughsService(api, store)
        api.provide(Annotations, store)
        api.provide(Walkthroughs, walks)
        commands.register(api, store, walks)
        llm_context.register(api, store)
        for tool in TOOLS:
            api.register_extension(tool)


__all__ = ["AnnotationsPlugin"]
