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

from kelpye.interfaces.core_defaults import GOTO, HELP, LANG, PLAIN
from kelpye.interfaces.core_defaults import NEXT as NEXT_KEYS
from kelpye.interfaces.core_defaults import PREVIOUS as PREVIOUS_KEYS
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.findandpick import FindAndPickPlugin
from kelpye_core_plugins.lang.interfaces import HOVER_TYPE, PLUGIN
from kelpye_core_plugins.lang.interfaces.commands import (
    lang_action_pick,
    lang_declaration_goto,
    lang_declarations_pick,
    lang_definition_goto,
    lang_definitions_pick,
    lang_diagnostic_next,
    lang_diagnostic_previous,
    lang_diagnostics_pick,
    lang_format,
    lang_hover_close,
    lang_hover_show,
    lang_implementation_goto,
    lang_implementations_pick,
    lang_references_pick,
    lang_rename,
    lang_symbols_pick,
    lang_type_definition_goto,
    lang_type_definitions_pick,
    lang_workspace_diagnostics_pick,
    lang_workspace_symbols_pick,
)


class LangPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (FindAndPickPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(GOTO, KeyBind("d", lang_definition_goto), KeyBind("D", lang_declaration_goto), KeyBind("r", lang_references_pick),
                 KeyBind("y", lang_type_definition_goto)),
        KeyOffer(PLAIN, KeyBind("K", lang_hover_show)),
        KeyOffer(HELP, KeyBind("o", lang_hover_show)),  # Emacs's C-h o describes the symbol at point
        KeyOffer(NEXT_KEYS, KeyBind("d", lang_diagnostic_next)),
        KeyOffer(PREVIOUS_KEYS, KeyBind("d", lang_diagnostic_previous)),
        KeyOffer(LANG, KeyBind("r", lang_rename), KeyBind("a", lang_action_pick), KeyBind("f", lang_format), KeyBind("s", lang_symbols_pick),
                 KeyBind("S", lang_workspace_symbols_pick), KeyBind("d", lang_diagnostics_pick),
                 KeyBind("D", lang_workspace_diagnostics_pick), KeyBind("i", lang_implementation_goto)),
        KeyOffer(None, KeyBind("q", lang_hover_close), at=HOVER_TYPE),
    )
    # Reading, moving and formatting the Buffer an agent works in are allowed; rename and code
    # actions can edit and save many files, and run a server's command, so they ask.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        **dict.fromkeys((
            lang_hover_show.name, lang_hover_close.name, lang_definition_goto.name, lang_declaration_goto.name, lang_type_definition_goto.name, lang_implementation_goto.name, lang_diagnostic_next.name,
            lang_diagnostic_previous.name, lang_format.name, lang_definitions_pick.name, lang_declarations_pick.name, lang_type_definitions_pick.name,
            lang_implementations_pick.name, lang_references_pick.name, lang_symbols_pick.name, lang_workspace_symbols_pick.name, lang_diagnostics_pick.name,
            lang_workspace_diagnostics_pick.name,
        ), "allow"),
        lang_rename.name: "prompt",
        lang_action_pick.name: "prompt",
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
        api.register_buffer_type(HOVER_TYPE)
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
