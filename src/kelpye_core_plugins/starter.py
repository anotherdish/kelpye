"""Your kelpye configuration: kelpye runs activate(api) when it starts, and
again on M-x reload-config.

It enables the bundled Plugins, binds the keys each one offers (under the
SPC leader, in evil's normal and visual states; keys for typing in its
insert state; keys for while one of its Activities runs) and allows agents what each one offers. Everything is here: change a line, or delete one to leave that
part out. Each Plugin's Settings have their defaults until set here, e.g.
api.enable(EvilPlugin, escape_keys="jj"); SPC h s lists them, and
describe-setting, describe-key and describe-plugins say where a value or
key came from.
"""

from __future__ import annotations

from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS, CORE_KEYBINDS, CORE_LEADER_KEYBINDS
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, AGENT_SERVERS  # noqa: F401
from kelpye.interfaces.runtime.agent_threads import AgentServer  # noqa: F401
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.keymap import key_prefix
from kelpye_core_plugins import (
    AgentPlugin,
    AnnotationsPlugin,
    AssistantPlugin,
    BufferlinePlugin,
    CompletionPlugin,
    EditingPlugin,
    EvilPlugin,
    FileSyncPlugin,
    FindAndPickPlugin,
    ImagePlugin,
    LangPlugin,
    LLMContextPlugin,
    LspPlugin,
    NotifyPlugin,
    PrettyviewPlugin,
    ReplPlugin,
    SyntaxPlugin,
    TerminalPlugin,
    ThemePlugin,
    WhichKeyPlugin,
)
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL, VISUAL

# For the language-server lines in activate:
from kelpye_core_plugins.lang.interfaces.buffer_types import CPP, GO, JAVASCRIPT, PYTHON, RUST, TYPESCRIPT, C  # noqa: F401
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS  # noqa: F401

PLUGINS = (
    EditingPlugin,      # editing commands; q closes Plugin-owned Buffers (image, review, Console)
    EvilPlugin,         # vim's modal editing
    WhichKeyPlugin,     # the next keys, after a pause in a sequence
    NotifyPlugin,       # notifications as toasts in a corner (SPC n)
    CompletionPlugin,   # a prompt's candidates under it
    AgentPlugin,        # Agent Tools for Agent Sessions (kelpye-core mcp)
    FindAndPickPlugin,  # pickers: files, grep, buffers, commands, ...
    LangPlugin,         # language features from Providers: diagnostics, hover, go to definition (SPC l)
    LspPlugin,          # language servers as those Providers (SPC l I lists them)
    AnnotationsPlugin,  # agents' notes on code and guided walkthroughs (SPC a)
    LLMContextPlugin,   # what an assistant is sent with a question (show-llm-context)
    AssistantPlugin,    # talk to the agents in agent.servers, one buffer per thread (SPC a)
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

    # Language servers: uncomment a line to start that server for Buffers of its type. Each is a
    # program you install yourself (kelpye never downloads one); in a Workspace you haven't
    # trusted, kelpye asks before starting it. TYPESCRIPT and JAVASCRIPT cover tsx and jsx.
    # api.at(PYTHON).values.set(LANGUAGE_SERVERS, ("pyright", "ruff"))
    # api.at(GO).values.set(LANGUAGE_SERVERS, ("gopls",))
    # api.at(RUST).values.set(LANGUAGE_SERVERS, ("rust-analyzer",))
    # api.at(C).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.at(CPP).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.at(TYPESCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))
    # api.at(JAVASCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))

    # Agents the assistant launches over ACP (SPC a n). Each is a program you install and log in
    # to yourself; these commands change between releases, so verify the command for your install
    # before uncommenting. With more than one, api.enable(AssistantPlugin, default_agent="claude")
    # picks which SPC a n and SPC a q start.
    # api.values.set(AGENT_SERVERS, {
    #     "claude": AgentServer(("claude-agent-acp",)),  # Claude Code's ACP adapter (agentclientprotocol/claude-agent-acp)
    #     "gemini": AgentServer(("gemini", "--experimental-acp")),  # Gemini CLI
    #     "copilot": AgentServer(("copilot", "--acp")),  # GitHub Copilot CLI
    # })

    # Keys: each Plugin's leader keys under SPC, and its other keys as they are.
    binds = (
        *key_prefix("SPC", (*CORE_LEADER_KEYBINDS, *(b for p in PLUGINS for b in p.leader_keybinds))),
        *CORE_KEYBINDS,
        *(b for p in PLUGINS for b in p.keybinds),
    )
    for state in (NORMAL, VISUAL):
        api.state_keymap(state).bind(*binds)
    api.state_keymap(INSERT).bind(*(b for p in PLUGINS for b in p.insert_keybinds))
    # Keys for while an Activity runs, such as ] q while exported picker results are live,
    # bound at the Activity's Scope so they work from any View and go when it ends.
    for plugin in PLUGINS:
        for activity, activity_binds in plugin.activity_keybinds.items():
            for state in (NORMAL, VISUAL):
                api.at(activity).state_keymap(state).bind(*activity_binds)

    # What Agent Sessions may do (findandpick picker=agent-permissions lists it). Each Plugin
    # offers rules for its own Commands and Agent Tools; anything no rule names asks you.
    # Change one after these, e.g. api.values.update(AGENT_PERMISSIONS, {"save-buffer": "allow"}).
    api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS)
    for plugin in PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
