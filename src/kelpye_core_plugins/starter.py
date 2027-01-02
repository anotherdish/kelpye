"""The starter configuration: kelpye runs its activate(api) while there is no
init.py, and an init.py runs it with

    from kelpye_core_plugins import starter
    starter.activate(api)

and then changes what it wants to (M-x starter-config-save writes that init.py).

It enables the bundled Plugins, binds the keys each one offers, places the
groups those keys are in (M-m reaches the leader, C-h help, g
and z vim's g and z keys ...) and allows agents what each Plugin offers.
M-m h v describes a Setting, M-m h k a key (with every group it crossed and
where each was placed), M-m h b lists the keys here, and C-h after any prefix
lists the keys under it.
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
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import LIVE_INPUT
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
    FiledialPlugin,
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
from kelpye_core_plugins.annotations.interfaces import ANNOTATIONS, WALKTHROUGH_KEYS
from kelpye_core_plugins.evil.interfaces import CTL_X, EMACS, INSERT, NORMAL, VISUAL
from kelpye_core_plugins.terminal.interfaces import TERMINAL, TERMINAL_ESCAPE

PLUGINS = (
    EditingPlugin,      # editing commands; q closes Plugin-owned Buffers (image, review)
    EvilPlugin,         # vim's modal editing
    ConsolePlugin,      # typing in and browsing terminals, the Python Console and Agent Sessions
    WhichKeyPlugin,     # the next keys, after a pause in a sequence
    NotifyPlugin,       # notifications as toasts in a corner (M-m n)
    CompletionPlugin,   # a prompt's candidates under it
    AgentPlugin,        # Agent Tools for Agent Sessions (kelpye-core mcp)
    FindAndPickPlugin,  # pickers: files, grep, buffers, commands, ...
    FiledialPlugin,     # move this file by editing its path (M-m f m); walk directories (M--)
    LangPlugin,         # language features from Providers: diagnostics, hover, go to definition (M-m l)
    LspPlugin,          # language servers as those Providers (M-m l I lists them); none starts until init.py names it
    AnnotationsPlugin,  # agents' notes on code and guided walkthroughs (M-m a)
    LLMContextPlugin,   # what an assistant is sent with a question (llmcontext-show)
    FileSyncPlugin,     # files changed outside kelpye
    ReplPlugin,         # the Python Console and eval commands
    ImagePlugin,        # image-show
    BrowserPlugin,      # your browser: links open in it, and agents can control it (browser-show)
    TerminalPlugin,     # terminals (M-m o t; M-m o T the default one)
    AssistantPlugin,    # your coding agents in the side panel (M-m a)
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

    # Keys: what the core and each Plugin offer, a later Plugin's winning where two offer the same
    # keys (the Init Report lists each such conflict). Then where each group is reached from.
    api.bind_keys(*PLUGINS)
    # A Scope says where keys apply: NORMAL, a Buffer Type such as PYTHON, or with & where both
    # hold (PYTHON & NORMAL) and with | in each (NORMAL | VISUAL).
    keymap = api.in_scope(NORMAL | VISUAL).keymap
    keymap.bind(
        KeyBind("C-w", WINDOW),
        KeyBind("]", NEXT),
        KeyBind("[", PREVIOUS),
        KeyBind("g", GOTO),
        KeyBind("z", VIEW),
    )
    keymap.include(PLAIN)  # K, M-1 ... as they are
    api.in_scope(INSERT).keymap.include(TYPING)  # C-n completes
    api.in_scope(EMACS).keymap.group("C-x", CTL_X).bind(KeyBind("p", PROJECT))  # Emacs's C-x p project keys
    # In every state and Buffer, prompts aside: M-m is the leader, C-h help, C-c this Buffer's actions.
    api.keymap.bind(KeyBind("M-m", LEADER), KeyBind("C-h", HELP), KeyBind("C-c", CTL_C))
    api.in_scope(PROMPT).keymap.hide("M-m", "M--")  # a prompt takes typing, not the leader
    # A terminal sends every key to its program but M-x, C-v (paste), M-m (the leader) and C-\ (its
    # escape: C-\ C-v sends C-v, C-\ C-q any next key, C-\ C-n copy mode). C-h goes to the program, and
    # C-c too, but copies in copy mode (drag to select).
    api.in_scope(TERMINAL & LIVE_INPUT).keymap.bind(KeyBind("M-m", LEADER), KeyBind("C-\\", TERMINAL_ESCAPE))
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
    api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS)
    for plugin in PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
