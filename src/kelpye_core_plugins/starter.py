"""Your kelpye configuration: kelpye runs activate(api) when it starts, and
again on M-x config-reload.

It enables the bundled Plugins, binds the keys each one offers, places the
groups those keys are in (SPC and M-SPC reach the leader, C-h help, g
and z vim's g and z keys ...) and allows agents what each Plugin offers.
Change a line, or delete one to leave that part out. Each Plugin's Settings
have their defaults until set here, e.g. api.enable(EvilPlugin,
escape_keys="jj"). SPC h v describes a Setting, SPC h k a key (with every
group it crossed and where each was placed), SPC h b lists the keys here, and
C-h after any prefix lists the keys under it.
"""

from __future__ import annotations

from kelpye.interfaces.core_defaults import (
    AGENTS,
    BUFFER,
    CORE_AGENT_PERMISSIONS,
    CTL_C,
    EVAL,
    FILE,
    GOTO,
    HELP,
    LANG,
    LEADER,
    LOCAL,
    NEXT,
    NOTIFY,
    OPEN,
    PLAIN,
    PREVIOUS,
    PROJECT,
    QUIT,
    SEARCH,
    TOGGLE,
    TYPING,
    VIEW,
    WINDOW,
)
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, AGENT_SERVERS  # noqa: F401
from kelpye.interfaces.runtime.agent_sessions import AgentServer  # noqa: F401
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins import (
    AgentPlugin,
    AnnotationsPlugin,
    AssistantPlugin,
    BrowserPlugin,
    BufferlinePlugin,
    CompletionPlugin,
    ConsolePlugin,
    EditingPlugin,
    EvilPlugin,
    FileSyncPlugin,
    FiledialPlugin,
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
from kelpye_core_plugins.annotations.interfaces import ANNOTATIONS, WALKTHROUGH_KEYS
from kelpye_core_plugins.evil.interfaces import CTL_X, EMACS, INSERT, NORMAL, VISUAL
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.terminal.interfaces import TERMINAL, TERMINAL_ESCAPE

# For the language-server lines in activate:
from kelpye_core_plugins.lang.interfaces.buffer_types import CPP, GO, JAVASCRIPT, PYTHON, RUST, TYPESCRIPT, C  # noqa: F401
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS  # noqa: F401
# For the dock lines in activate:
from kelpye.interfaces.core_settings import DOCK_RIGHT_SIZE, REGION  # noqa: F401
from kelpye.interfaces.ui.view import Region  # noqa: F401
from kelpye_core_plugins.assistant.interfaces import ASSISTANT  # noqa: F401

PLUGINS = (
    EditingPlugin,      # editing commands; q closes Plugin-owned Buffers (image, review)
    EvilPlugin,         # vim's modal editing
    ConsolePlugin,      # typing in and browsing terminals, the Python Console and Agent Sessions
    WhichKeyPlugin,     # the next keys, after a pause in a sequence
    NotifyPlugin,       # notifications as toasts in a corner (SPC n)
    CompletionPlugin,   # a prompt's candidates under it
    AgentPlugin,        # Agent Tools for Agent Sessions (kelpye-core mcp)
    FindAndPickPlugin,  # pickers: files, grep, buffers, commands, ...
    FiledialPlugin,     # move this file by editing its path (SPC f m); walk directories (M--)
    LangPlugin,         # language features from Providers: diagnostics, hover, go to definition (SPC l)
    LspPlugin,          # language servers as those Providers (SPC l I lists them)
    AnnotationsPlugin,  # agents' notes on code and guided walkthroughs (SPC a)
    LLMContextPlugin,   # what an assistant is sent with a question (llmcontext-show)
    FileSyncPlugin,     # files changed outside kelpye
    AssistantPlugin,    # talk to the agents in agent.servers, one buffer per session (SPC a)
    ReplPlugin,         # the Python Console and eval commands
    ImagePlugin,        # image-show
    BrowserPlugin,      # your browser: links open in it, and agents can control it (browser-show)
    TerminalPlugin,     # terminals (SPC o t; SPC o T the default one)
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

    # Let agents started from kelpye see and control every tab of your running Chrome, signed in
    # as you, without kelpye asking or logging. browser-show says what is still missing.
    # api.enable(BrowserPlugin, mcp=True, default="chrome")  # or "system", when Chrome is the default

    # Language servers: uncomment a line to start that server for Buffers of its type. Each is a
    # program you install yourself (kelpye never downloads one); in a Workspace you haven't
    # trusted, kelpye asks before starting it. TYPESCRIPT and JAVASCRIPT cover tsx and jsx.
    # api.in_scope(PYTHON).values.set(LANGUAGE_SERVERS, ("pyright", "ruff"))
    # api.in_scope(GO).values.set(LANGUAGE_SERVERS, ("gopls",))
    # api.in_scope(RUST).values.set(LANGUAGE_SERVERS, ("rust-analyzer",))
    # api.in_scope(C).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.in_scope(CPP).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.in_scope(TYPESCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))
    # api.in_scope(JAVASCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))

    # Agents the assistant launches over ACP (SPC a n). Each is a program you install and log in
    # to yourself; these commands change between releases, so verify the command for your install
    # before uncommenting. With more than one, api.enable(AssistantPlugin, default_agent="claude")
    # picks which SPC a n and SPC a q start.
    # api.values.set(AGENT_SERVERS, {
    #     "claude": AgentServer(("claude-agent-acp",)),  # Claude Code's ACP adapter (agentclientprotocol/claude-agent-acp)
    #     "gemini": AgentServer(("gemini", "--experimental-acp")),  # Gemini CLI
    #     "copilot": AgentServer(("copilot", "--acp")),  # GitHub Copilot CLI
    # })

    # Docks: Agent Sessions and Walkthrough outlines open in the right dock, everything
    # else in the main area (ui.region at each Buffer Type); the default terminal (SPC o T) and
    # the Python Console (SPC o r) move to the bottom dock while the main area shows text. C-w d (SPC v d)
    # toggles, focuses and moves between them. Sizes are Cells, drawn at most 40% of the window.
    # api.in_scope(ASSISTANT).values.set(REGION, Region.LEFT)
    # api.values.set(DOCK_RIGHT_SIZE, 100)

    # Keys: what the core and each Plugin offer, a later Plugin's winning where two offer the same
    # keys (the Init Report lists each such conflict). Then where each group is reached from.
    api.bind_keys(*PLUGINS)
    # A Scope says where keys apply: NORMAL, a Buffer Type such as PYTHON, or with & where both
    # hold (PYTHON & NORMAL) and with | in each (NORMAL | VISUAL).
    keymap = api.in_scope(NORMAL | VISUAL).keymap
    keymap.bind(
        KeyBind("SPC", LEADER),
        KeyBind("C-w", WINDOW),
        KeyBind("]", NEXT),
        KeyBind("[", PREVIOUS),
        KeyBind("g", GOTO),
        KeyBind("z", VIEW),
    )
    keymap.include(PLAIN)  # K, M-1 ... as they are
    api.in_scope(INSERT).keymap.include(TYPING)  # C-n completes
    api.in_scope(EMACS).keymap.group("C-x", CTL_X).bind(KeyBind("p", PROJECT))  # Emacs's C-x p project keys
    # In every state and Buffer, prompts aside: M-SPC is the leader too, C-h help, C-c this Buffer's actions.
    api.keymap.bind(KeyBind("M-SPC", LEADER), KeyBind("C-h", HELP), KeyBind("C-c", CTL_C))
    # api.keymap.bind(KeyBind("M-m", LEADER))  # a leader no terminal program wants, instead of M-SPC
    api.in_scope(PROMPT).keymap.hide("M-SPC", "M--")  # a prompt takes typing, not the leader (evil blocks SPC there)
    # A terminal sends every key to its program but M-x, C-v (paste), M-SPC (the leader) and C-\ (its
    # escape: C-\ C-v sends C-v, C-\ C-q any next key, C-\ C-n copy mode). C-h goes to the program, and
    # C-c too, but copies in copy mode (drag to select).
    api.in_scope(TERMINAL & LIVE_INPUT).keymap.bind(KeyBind("M-SPC", LEADER), KeyBind("C-\\", TERMINAL_ESCAPE))
    api.in_group(LEADER).bind(
        KeyBind("f", FILE),
        KeyBind("b", BUFFER),
        KeyBind("h", HELP),
        KeyBind("s", SEARCH),
        KeyBind("v", WINDOW),
        KeyBind("l", LANG),
        KeyBind("e", EVAL),
        KeyBind("n", NOTIFY),
        KeyBind("a", AGENTS),
        KeyBind("q", QUIT),
        KeyBind("o", OPEN),
        KeyBind("m", LOCAL),
        KeyBind("t", TOGGLE),
        KeyBind("p", PROJECT),
    )
    api.in_group(AGENTS).bind(KeyBind("m", ANNOTATIONS), KeyBind("w", WALKTHROUGH_KEYS))

    # What Agent Sessions may do (findandpick picker=agent-permissions lists it). Each Plugin
    # offers rules for its own Commands and Agent Tools; anything no rule names asks you.
    # Change one after these, e.g. api.values.update(AGENT_PERMISSIONS, {buffer_save: "allow"}).
    api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS)
    for plugin in PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
