"""The ``lang`` Plugin: language features answered by Providers
(``lang/interfaces/requests.py``): diagnostics drawn in Buffers, hover,
go to definition and its kin, references and symbols pickers, rename, code
actions and formatting (on save too, with ``lang.format_on_save``), the
``WorkspaceEdits`` Service that applies Providers' edits
(``lang/interfaces/edits.py``), the language Buffer Types
(``lang/interfaces/buffer_types.py``) and the visible diagnostics as an LLM
Context source. Results always name their Provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye_core_plugins.findandpick import FindAndPickPlugin
from kelpye_core_plugins.lang.interfaces import (
    ACTION,
    DECLARATION,
    DECLARATIONS_PICKER,
    DEFINITION,
    DEFINITIONS_PICKER,
    DIAGNOSTICS_PICKER,
    FORMAT,
    HOVER,
    HOVER_CLOSE,
    IMPLEMENTATION,
    IMPLEMENTATIONS_PICKER,
    NEXT_DIAGNOSTIC,
    PLUGIN,
    PREVIOUS_DIAGNOSTIC,
    REFERENCES_PICKER,
    RENAME,
    SYMBOLS_PICKER,
    TYPE_DEFINITION,
    TYPE_DEFINITIONS_PICKER,
    WORKSPACE_DIAGNOSTICS_PICKER,
    WORKSPACE_SYMBOLS_PICKER,
)


class LangPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (FindAndPickPlugin,)
    keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyBind("g d", DEFINITION),
        KeyBind("g D", DECLARATION),
        KeyBind("g r", REFERENCES_PICKER),
        KeyBind("g y", TYPE_DEFINITION),
        KeyBind("K", HOVER),
        KeyBind("] d", NEXT_DIAGNOSTIC),
        KeyBind("[ d", PREVIOUS_DIAGNOSTIC),
    )
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("l", "lang"),
        KeyBind("l r", RENAME),
        KeyBind("l a", ACTION),
        KeyBind("l f", FORMAT),
        KeyBind("l s", SYMBOLS_PICKER),
        KeyBind("l S", WORKSPACE_SYMBOLS_PICKER),
        KeyBind("l d", DIAGNOSTICS_PICKER),
        KeyBind("l D", WORKSPACE_DIAGNOSTICS_PICKER),
        KeyBind("l i", IMPLEMENTATION),
    )
    # Reading, moving and formatting the Buffer an agent works in are allowed; rename and code
    # actions can edit and save many files, and run a server's command, so they ask.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        **dict.fromkeys((
            HOVER, HOVER_CLOSE, DEFINITION, DECLARATION, TYPE_DEFINITION, IMPLEMENTATION, NEXT_DIAGNOSTIC,
            PREVIOUS_DIAGNOSTIC, FORMAT, DEFINITIONS_PICKER, DECLARATIONS_PICKER, TYPE_DEFINITIONS_PICKER,
            IMPLEMENTATIONS_PICKER, REFERENCES_PICKER, SYMBOLS_PICKER, WORKSPACE_SYMBOLS_PICKER, DIAGNOSTICS_PICKER,
            WORKSPACE_DIAGNOSTICS_PICKER,
        ), "allow"),
        RENAME: "prompt",
        ACTION: "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.lang.implementations import commands
        from kelpye_core_plugins.lang.implementations.diagnostics import DiagnosticsController
        from kelpye_core_plugins.lang.implementations.edit_commands import format_on_save
        from kelpye_core_plugins.lang.implementations.edits import Edits
        from kelpye_core_plugins.lang.implementations.hover import HoverUI
        from kelpye_core_plugins.lang.implementations.llm_context import register as llm_context
        from kelpye_core_plugins.lang.implementations.pickers import PICKERS
        from kelpye_core_plugins.lang.interfaces import FACES, SETTINGS
        from kelpye_core_plugins.lang.interfaces.diagnostics import ShownDiagnostics
        from kelpye_core_plugins.lang.interfaces.edits import WorkspaceEdits

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.provide(WorkspaceEdits, Edits(api))
        shown = DiagnosticsController(api)
        api.provide(ShownDiagnostics, shown)
        for picker in PICKERS:
            api.register_extension(picker)
        commands.register(api, shown, HoverUI(api, shown))
        llm_context(api, shown)
        api.add_save_transform(format_on_save(api))
        _register_types(api)


def _register_types(api: PluginApi) -> None:
    """Each language type and its globs, leaving a name another owner registered to it."""
    from kelpye_core_plugins.lang.interfaces.buffer_types import FILES

    types = api.buffer_types
    for t, globs in FILES.items():
        current = types.get(t.name)
        if current is None:
            parent = types.get(t.parent.name) if t.parent is not None else None
            if parent is None or parent.owned:
                continue
            api.register_buffer_type(t)
        elif current.owned:
            continue
        elif (p := types.provenance(current)) is not None and p.source == PLUGIN:
            api.register_buffer_type(t)  # a Reload: lang's own, replaced
        api.buffer_type_files(t, *globs)
