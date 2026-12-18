"""Your kelpye configuration: kelpye runs activate(api) when it starts, and
again on M-x reload-config.

It enables the bundled Plugins, binds the keys each one offers (under the
SPC leader, in evil's normal and visual states) and allows agents what each
one offers. Everything is here: change a line, or delete one to leave that
part out. Each Plugin's Settings have their defaults until set here, e.g.
api.enable(EvilPlugin, escape_keys="jj"); SPC h s lists them, and
describe-setting, describe-key and describe-plugins say where a value or
key came from.
"""

from __future__ import annotations

from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS, CORE_KEYBINDS, CORE_LEADER_KEYBINDS
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.keymap import key_prefix
from kelpye_core_plugins import (
    AgentPlugin,
    BufferlinePlugin,
    CompletionPlugin,
    EditingPlugin,
    EvilPlugin,
    FileSyncPlugin,
    FindAndPickPlugin,
    ImagePlugin,
    NotifyPlugin,
    PrettyviewPlugin,
    ReplPlugin,
    SyntaxPlugin,
    TerminalPlugin,
    ThemePlugin,
    WhichKeyPlugin,
)
from kelpye_core_plugins.evil.interfaces import NORMAL, VISUAL

PLUGINS = (
    EditingPlugin,      # editing commands; q closes Plugin-owned Buffers (image, review, Console)
    EvilPlugin,         # vim's modal editing
    WhichKeyPlugin,     # the next keys, after a pause in a sequence
    NotifyPlugin,       # notifications as toasts in a corner (SPC n)
    CompletionPlugin,   # a prompt's candidates under it
    AgentPlugin,        # Agent Tools for Agent Sessions (kelpye-core mcp)
    FindAndPickPlugin,  # pickers: files, grep, buffers, commands, ...
    ReplPlugin,         # the Python Console and eval commands
    ImagePlugin,        # show-image
    FileSyncPlugin,     # files changed outside kelpye
    TerminalPlugin,     # terminals (SPC o t)
    BufferlinePlugin,   # a row of tabs
    PrettyviewPlugin,   # View chrome presets
    ThemePlugin,        # colours (theme.name, default gruvbox-dark)
    SyntaxPlugin,       # tree-sitter highlighting
)


def activate(api: UserApi) -> None:
    for plugin in PLUGINS:
        api.enable(plugin)
    # Grammars are native code downloaded from the tree-sitter-language-pack release, checked
    # against a digest built into kelpye. The Setting's default asks first; this installs the
    # missing syntax.languages without asking. KELPYE_OFFLINE=1 downloads nothing.
    api.enable(SyntaxPlugin, install="auto")

    # Keys: each Plugin's leader keys under SPC, and its other keys as they are.
    binds = (
        *key_prefix("SPC", (*CORE_LEADER_KEYBINDS, *(b for p in PLUGINS for b in p.leader_keybinds))),
        *CORE_KEYBINDS,
        *(b for p in PLUGINS for b in p.keybinds),
    )
    for state in (NORMAL, VISUAL):
        api.state_keymap(state).bind(*binds)

    # What Agent Sessions may do (findandpick picker=agent-permissions lists it). Each Plugin
    # offers rules for its own Commands and Agent Tools; anything no rule names asks you.
    # Change one after these, e.g. api.values.update(AGENT_PERMISSIONS, {"save-buffer": "allow"}).
    api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS)
    for plugin in PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
