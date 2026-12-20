"""The ``findandpick`` Plugin: find files, text, Buffers, commands, keys and
more, and pick from them with a preview (Telescope-style).

``findandpick picker=<name>`` opens a picker: a centred results pane and a
preview pane, with the query in the Echo Area. Pickers are Extensions
(``kelpye_core_plugins.findandpick.interfaces.Picker``), so any Plugin can add one
by registering it. ``TAB`` marks, ``C-q`` exports the results to a Buffer
(a run of the ``RESULTS`` Activity: ``]q`` / ``[q`` step through them from
any View until it closes), ``C-SPC`` freezes the results and
filters them again, ``C-v`` / ``C-s`` open in a split, ``C-u`` / ``C-d``
scroll the preview, and ``findandpick picker=resume`` reopens the last
picker as it was. An agent running it unattended gets the ranked entries.
``findandpick picker=agent-permissions`` lists every Agent Permission with how
``agent.permissions`` decides it and which sessions hold it, and revokes.

Searching runs ``rg`` on the Buffer's Host (never through a shell), else
``git ls-files`` in a trusted Workspace, else a walk in Python; see
``implementations/search.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye_core_plugins.completion import CompletionPlugin
from kelpye_core_plugins.findandpick.implementations.export import ExportKeys
from kelpye_core_plugins.findandpick.implementations.pickers import (
    PICKERS,
    AgentPermissionsPicker,
    BuffersPicker,
    CommandsPicker,
    FilesPicker,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
)
from kelpye_core_plugins.findandpick.interfaces import RESULTS


class FindAndPickPlugin(Plugin):
    name: ClassVar[str] = "findandpick"
    requires: ClassVar[tuple[type[Plugin], ...]] = (CompletionPlugin,)
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("f", "file"),
        KeyBind("f f", "findandpick-files"),
        KeyBind("f p", "findandpick"),  # choose a picker
        KeyPrefix("b", "buffer"),
        KeyBind("b b", "findandpick-buffers"),
        KeyPrefix("h", "help"),
        KeyBind("h c", "findandpick-commands"),
        KeyBind("h k", "findandpick-keymaps"),
        KeyBind("h s", "findandpick-settings"),
        KeyPrefix("s", "search"),
        KeyBind("s s", "findandpick-lines"),
        KeyBind("/", "findandpick-live-grep"),
        KeyBind("*", "findandpick-grep-word"),
        KeyBind("'", "findandpick-resume"),
    )
    activity_keybinds: ClassVar[Mapping[Activity, tuple[KeyEntry, ...]]] = MappingProxyType({
        RESULTS: (
            KeyPrefix("]", "next"),
            KeyPrefix("[", "previous"),
            KeyBind("] q", "findandpick-result-next"),
            KeyBind("[ q", "findandpick-result-previous"),
        ),
    })
    # files, live-grep and grep-word read files under the project root, and registers can show
    # your clipboard, so they are left to prompt; findandpick picker=<name> runs the picker's own
    # command, so the same policy applies.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys((
        "findandpick", "findandpick--action",
        "findandpick-agent-permissions",         # only your typing picks in it
        "findandpick-buffers",
        "findandpick-commands",                  # the Command picked is checked itself
        "findandpick-keymaps",                   # the Command picked is checked itself
        "findandpick-lines", "findandpick-marks", "findandpick-result-next", "findandpick-result-previous",
        "findandpick-result-goto", "findandpick-resume", "findandpick-settings",
    ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.findandpick.implementations.session import FindAndPick, PickersService
        from kelpye_core_plugins.findandpick.implementations.settings import FACES, SETTINGS
        from kelpye_core_plugins.findandpick.interfaces import Pickers

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        for picker in PICKERS:
            api.register_extension(picker)
        api.register_extension(ExportKeys)
        api.register_activity(RESULTS)
        fap = FindAndPick(api)
        fap.register(PICKERS)
        api.provide(Pickers, PickersService(fap))


__all__ = [
    "AgentPermissionsPicker",
    "BuffersPicker",
    "CommandsPicker",
    "ExportKeys",
    "FilesPicker",
    "FindAndPickPlugin",
    "GrepWordPicker",
    "KeymapsPicker",
    "LinesPicker",
    "LiveGrepPicker",
    "MarksPicker",
    "RegistersPicker",
    "SettingsPicker",
]
