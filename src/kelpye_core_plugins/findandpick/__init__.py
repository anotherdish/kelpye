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
picker as it was. files, live-grep and grep-word start in the Current
Workspace (``findandpick.search_start``); ``M-w`` switches to that of the Buffer
they are opened from and back.
An agent running it unattended gets the ranked entries.
``findandpick picker=agents`` lists the attached agents kelpye didn't launch
and shows the Agent Log of the one picked.
``findandpick picker=agent-permissions`` lists every Agent Permission with how
``agent.permissions`` decides it and which sessions hold it, and revokes.
``workspace-list`` lists Workspaces, known ones first, then those found
beneath ``workspace.search_roots``; picking one runs ``workspace-open``,
and ``s`` (``M-s`` while typing) ``workspace-select``.

Searching runs ``rg`` on the search root's Host (never through a shell), else
``git ls-files`` in a trusted Workspace, else a walk in Python; see
``implementations/search.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.commands import workspace_favorite_list, workspace_list
from kelpye.interfaces.core_defaults import (
    AGENTS,
    BUFFER,
    FILE,
    HELP,
    LEADER,
    PROJECT,
    SEARCH,
)
from kelpye.interfaces.core_defaults import NEXT as NEXT_KEYS
from kelpye.interfaces.core_defaults import PREVIOUS as PREVIOUS_KEYS
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.completion import CompletionPlugin
from kelpye_core_plugins.findandpick.implementations.export import ExportKeys
from kelpye_core_plugins.findandpick.implementations.pickers import (
    PICKERS,
    AgentPermissionsPicker,
    AgentsPicker,
    BuffersPicker,
    CommandsPicker,
    FavoriteWorkspacesPicker,
    FilesPicker,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
    WorkspacesPicker,
)
from kelpye_core_plugins.findandpick.interfaces import RESULTS
from kelpye_core_plugins.findandpick.interfaces.commands import (
    findandpick,
    findandpick__action,
    findandpick_agent_permissions,
    findandpick_agents,
    findandpick_buffers,
    findandpick_commands,
    findandpick_files,
    findandpick_grep_word,
    findandpick_keymaps,
    findandpick_lines,
    findandpick_live_grep,
    findandpick_marks,
    findandpick_result_goto,
    findandpick_result_next,
    findandpick_result_previous,
    findandpick_resume,
    findandpick_settings,
)


class FindAndPickPlugin(Plugin):
    name: ClassVar[str] = "findandpick"
    requires: ClassVar[tuple[type[Plugin], ...]] = (CompletionPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(LEADER, KeyBind("SPC", findandpick), KeyBind("/", findandpick_live_grep),
                 KeyBind("*", findandpick_grep_word), KeyBind("'", findandpick_resume)),
        KeyOffer(FILE, KeyBind("f", findandpick_files)),
        KeyOffer(BUFFER, KeyBind("b", findandpick_buffers)),
        KeyOffer(AGENTS, KeyBind("l", findandpick_agents)),
        KeyOffer(HELP, KeyBind("k", findandpick_keymaps), KeyBind("c", findandpick_commands)),
        KeyOffer(SEARCH, KeyBind("s", findandpick_lines)),
        KeyOffer(PROJECT, KeyBind("l", workspace_list), KeyBind("f", workspace_favorite_list)),
        KeyOffer(NEXT_KEYS, KeyBind("q", findandpick_result_next), scope=RESULTS),
        KeyOffer(PREVIOUS_KEYS, KeyBind("q", findandpick_result_previous), scope=RESULTS),
    )
    # files, live-grep and grep-word read files under the search root, and registers can show
    # your clipboard, so they are left to prompt; findandpick picker=<name> runs the picker's own
    # command, so the same policy applies.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(dict.fromkeys((
        findandpick, findandpick__action,
        findandpick_agent_permissions,         # only your typing picks in it
        findandpick_agents,                      # session-log-show is checked itself
        findandpick_buffers,
        findandpick_commands,                    # the Command picked is checked itself
        findandpick_keymaps,                     # the Command picked is checked itself
        findandpick_lines, findandpick_marks, findandpick_result_next, findandpick_result_previous,
        findandpick_result_goto, findandpick_resume, findandpick_settings,
    ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.findandpick.implementations.files import Files
        from kelpye_core_plugins.findandpick.implementations.session import FindAndPick, PickersService
        from kelpye_core_plugins.findandpick.implementations.settings import FACES, SETTINGS
        from kelpye_core_plugins.findandpick.interfaces import Pickers
        from kelpye_core_plugins.findandpick.interfaces.files import FileIndex

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        for picker in PICKERS:
            api.register_extension(picker)
        api.register_extension(ExportKeys)
        api.register_activity(RESULTS)
        fap = FindAndPick(api)
        fap.register(PICKERS)
        api.provide(Pickers, PickersService(fap))
        api.provide(FileIndex, Files(api))


__all__ = [
    "AgentPermissionsPicker",
    "AgentsPicker",
    "BuffersPicker",
    "CommandsPicker",
    "ExportKeys",
    "FavoriteWorkspacesPicker",
    "FilesPicker",
    "FindAndPickPlugin",
    "GrepWordPicker",
    "KeymapsPicker",
    "LinesPicker",
    "LiveGrepPicker",
    "MarksPicker",
    "RegistersPicker",
    "SettingsPicker",
    "WorkspacesPicker",
]
