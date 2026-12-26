"""The ``annotations`` Plugin: agents anchor Markdown notes on code and run
guided Walkthroughs through them (``annotations/interfaces``).

It offers its keys in its ``ANNOTATIONS`` group (the starter: ``SPC a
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
from kelpye.interfaces.runtime.agent_permissions import Glob, PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.annotations.interfaces import (
    ANNOTATIONS,
    OUTLINE,
    PLUGIN,
    POPUP,
    WALKTHROUGH,
    WALKTHROUGH_KEYS,
)
from kelpye_core_plugins.annotations.interfaces.commands import (
    annotations_ask,
    annotations_clear,
    annotations_next,
    annotations_popup_close,
    annotations_previous,
    annotations_show,
    annotations_toggle,
    annotations_walkthrough_ask,
    annotations_walkthrough_goto,
    annotations_walkthrough_load,
    annotations_walkthrough_next,
    annotations_walkthrough_outline_show,
    annotations_walkthrough_previous,
    annotations_walkthrough_save,
    annotations_walkthrough_stop,
)


class AnnotationsPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(ANNOTATIONS, KeyBind("m", annotations_show), KeyBind("f", annotations_ask), KeyBind("t", annotations_toggle), KeyBind("c", annotations_clear)),
        KeyOffer(WALKTHROUGH_KEYS, KeyBind("o", annotations_walkthrough_outline_show), KeyBind("g", annotations_walkthrough_goto),
                 KeyBind("s", annotations_walkthrough_save), KeyBind("l", annotations_walkthrough_load), KeyBind("q", annotations_walkthrough_stop)),
        KeyOffer(NEXT_KEYS, KeyBind("a", annotations_next)),
        KeyOffer(PREVIOUS_KEYS, KeyBind("a", annotations_previous)),
        KeyOffer(NEXT_KEYS, KeyBind("w", annotations_walkthrough_next), scope=WALKTHROUGH),
        KeyOffer(PREVIOUS_KEYS, KeyBind("w", annotations_walkthrough_previous), scope=WALKTHROUGH),
        KeyOffer(None, KeyBind("RET", annotations_walkthrough_goto), KeyBind("<mouse-1>", annotations_walkthrough_goto),
                 KeyBind("n", annotations_walkthrough_next), KeyBind("p", annotations_walkthrough_previous), KeyBind("a", annotations_walkthrough_ask),
                 KeyBind("q", annotations_walkthrough_stop), scope=OUTLINE),
        KeyOffer(None, KeyBind("q", annotations_popup_close), KeyBind("RET", annotations_ask), scope=POPUP),
    )
    # Placing and stepping through notes changes no file; saving writes into the Workspace and loading
    # replays a file's notes, so those ask.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({
        Glob("agent-annotations-*"): "allow",
        Glob("annotations-*"): "allow",
        annotations_walkthrough_save: "prompt",
        annotations_walkthrough_load: "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import INITIAL_VIEW_TYPES, REGION
        from kelpye.interfaces.ui.view import Region
        from kelpye.interfaces.ui.view_type import INPUT
        from kelpye_core_plugins.annotations.implementations import commands, llm_context
        from kelpye_core_plugins.annotations.implementations.kept import keep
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
        outline = api.in_scope(OUTLINE)
        outline.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})  # j / k move as in any read-only Buffer
        outline.values.set(REGION, Region.RIGHT)
        store = AnnotationsStore(api, Resolver(api))
        walks = WalkthroughsService(api, store)
        keep(api, store, walks)
        api.provide(Annotations, store)
        api.provide(Walkthroughs, walks)
        commands.register(api, store, walks)
        llm_context.register(api, store)
        for tool in TOOLS:
            api.register_extension(tool)


__all__ = ["AnnotationsPlugin"]
