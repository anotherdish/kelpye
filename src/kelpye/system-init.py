"""kelpye's shipped defaults, run by ``api.system_init()``.

Your init.py calls api.system_init() on its first line; delete that line to
start from a bare core. What this file sets is in the "configured" Layer,
so anything init.py sets wins, before or after the call, and
describe-setting / describe-key say which file and line set a value.

This file enables the bundled Plugins with every one of their Settings
written out, so it reads as the complete default configuration. To change
one, set it again in init.py, e.g. ``api.enable(EvilPlugin, escape_keys="jj")``.
"""

from __future__ import annotations

from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye_core_plugins.bufferline.interfaces import BINDINGS as BUFFERLINE_BINDINGS
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL, VISUAL
from kelpye_core_plugins.repl.interfaces import BINDINGS as REPL_BINDINGS
from kelpye_core_plugins.terminal.interfaces import BINDINGS as TERMINAL_BINDINGS
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.ui.keymap import ANY_STATE, KeyBind, KeyPrefix
from kelpye_core_plugins import (
    AgentPermissionsPicker,
    AgentPlugin,
    BufferlinePlugin,
    BuffersPicker,
    CommandsPicker,
    CompletionPlugin,
    EditingPlugin,
    EvilPlugin,
    ExportKeys,
    FileSyncPlugin,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    ImagePlugin,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    PrettyviewPlugin,
    RegistersPicker,
    ReplPlugin,
    SettingsPicker,
    SyntaxPlugin,
    TerminalPlugin,
    ThemePlugin,
    WhichKeyPlugin,
)


def activate(api: UserApi) -> None:
    api.enable(
        EditingPlugin,
        indent_unit="    ",      # what one level of indentation inserts and shifts by
        prompt_history=100,      # inputs kept per prompt for C-p / C-n (never secret ones)
        max_pattern=1024,        # longest search pattern, in code points
        search_timeout=0.25,     # seconds a search or substitution may run (0.01-2.0)
    )
    api.enable(
        EvilPlugin,
        # evil sets keys.initial_state to normal; override with api.values.set(INITIAL_KEY_STATE, ...)
        escape_keys="jk",                # two quick keys that leave insert state; "" for none
        escape_delay=0.2,                # seconds within which the second escape key must follow
        clipboard="unnamedplus",         # unnamedplus: the unnamed register is the clipboard; or none
        search_case="smart",             # smart, sensitive or ignore
        search_wrap=True,                # searches continue from the other end
        search_highlight=True,           # highlight every match of the last search
        search_max_highlights=1000,      # most matches highlighted at once
        substitute_max=100_000,          # most replacements one :s or :g makes
        confirm_foreign_macros=False,    # ask before replaying keys another actor wrote
    )
    api.enable(
        WhichKeyPlugin,
        delay=0.4,                       # seconds of pause before the next-keys list appears
        max_height=12,                   # most rows the list shows
    )
    api.enable(
        CompletionPlugin,
        show=True,                       # list a prompt's candidates under it (findandpick hides it for its own)
    )
    # The built-in Agent Tools, for Agent Sessions attached with `kelpye-core mcp`.
    # Turn one off with its Setting, e.g. agent-send-keys.enabled = False.
    api.enable(AgentPlugin)
    api.enable(
        FindAndPickPlugin,
        hidden=False,                    # include hidden files and directories
        follow_symlinks=False,           # follow symbolic links while listing and searching
        max_results=10_000,              # most entries one search collects
        debounce=0.05,                   # seconds after typing before a live search or preview runs
        preview_max_bytes=262_144,       # largest file the preview reads
        layout="horizontal",             # horizontal, vertical (preview below) or bottom
        width=0.8,                       # fraction of the screen the picker covers
        height=0.8,
        rg_args=(),                      # extra rg flags, e.g. ("--glob=!*.min.js",)
        preview_opens_buffers=False,     # True previews by opening Buffers: their modes and Plugins run
        keys={                           # every picker's keys: {state: {key: action}}
            ANY_STATE: {
                "TAB": "mark",           # mark or unmark, then move down
                "C-q": "export",         # marked entries, else all results, to a Buffer; ]q / [q step through
                "C-v": "vsplit",         # open beside
                "C-s": "split",          # open below
                "C-u": "preview-up",
                "C-d": "preview-down",
                "C-SPC": "refine",       # freeze the results and filter them with a new query; again to go back
                "C-n": "next",
                "C-p": "previous",
                "C-j": "next",
                "C-k": "previous",
            },
        },
    )
    # Each picker's own keys, added to findandpick's while it is open.
    api.configure(FilesPicker, keys={})
    api.configure(LiveGrepPicker, keys={})
    api.configure(GrepWordPicker, keys={})
    api.configure(BuffersPicker, keys={NORMAL: {"d d": "kill"}, INSERT: {"M-d": "kill"}})
    api.configure(LinesPicker, keys={})
    api.configure(CommandsPicker, keys={})
    api.configure(KeymapsPicker, keys={})
    api.configure(SettingsPicker, keys={})
    api.configure(MarksPicker, keys={NORMAL: {"d d": "delete"}})
    api.configure(RegistersPicker, keys={NORMAL: {"d d": "clear"}})
    api.configure(AgentPermissionsPicker, keys={})
    # Keys of a Buffer of exported results (C-q).
    api.configure(ExportKeys, keys={ANY_STATE: {"RET": "goto"}, NORMAL: {"g f": "goto"}})
    # The Python Console (*python*) and eval commands. The Console is a repl Buffer in the
    # ipython Key State, with its own keys (RET, TAB, arrows, C-a/C-e, ...); evil's don't apply.
    api.enable(
        ReplPlugin,
        max_output=20_000,               # characters of printed text an agent-python-eval result keeps
    )
    # show-image opens an image in its own View; q or close-view closes it.
    api.enable(
        ImagePlugin,
        where="float",                   # float (centred over the screen) or split (beside the current View)
        side="right",                    # a split's side: left, right, up or down
    )
    # Files changed outside kelpye: reload, merge, or review the changes (keys in the review: a r A R n p RET q).
    api.enable(
        FileSyncPlugin,
        prompt="on-conflict",            # on-conflict (only changes overlapping unsaved edits), always, or never
        max_diff_bytes=2 * 1024 * 1024,  # larger files aren't diffed
    )
    # Terminals (SPC o t): every key goes to the program except C-g and C-\ (C-\ C-n: copy mode,
    # evil's normal state over the scrollback; i, a or q: back). Any of these can be set per Host
    # or directory with api.at(directory("<host>")).values.set(...).
    api.enable(
        TerminalPlugin,
        shell=(),                        # the shell's argv; () for the Host's login shell
        env={},                          # environment variables added for the shell
        shell_integration=True,          # bash, zsh and fish report commands and exit codes (history, agent tools)
        clipboard_write="allow",         # programs setting the clipboard (OSC 52): allow, prompt or deny
        clipboard_read="prompt",         # programs reading the clipboard: allow, prompt or deny
        scrollback_lines=10_000,         # lines kept above the screen
        agent_output_max=20_000,         # characters of output agent-terminal-run returns
    )
    # A row of tabs, one per listed Buffer, across the top of each window. next-buffer and
    # previous-buffer (] b, [ b, SPC b n, SPC b p, :bn) follow its order; click a tab to show it,
    # middle-click to close it. bufferline-toggle hides it for this window until restart.
    api.enable(
        BufferlinePlugin,
        scope="global",                  # every window shares one order of tabs (the only choice for now)
        insert="end",                    # a new Buffer's tab: end, or after-current (after the active tab)
        filter=None,                     # code only: a function of a Buffer, True to give it a tab; None: all listed
        auto_hide=False,                 # hide the bar while there is at most one tab
    )
    # The look of View chrome (gaps, margins, padding, borders, rounding): default, minimal,
    # rounded or spacious. prettyview-preset picks one until the next load; your own ui.view.*
    # values and view-border faces win over a preset's.
    api.enable(
        PrettyviewPlugin,
        preset="default",                # default (the core's look), minimal, rounded or spacious
    )
    # Colours: a theme sets the palette (ui.palette) and single faces. Themes are
    # <config>/themes/<name>.toml or bundled (gruvbox-dark); list-themes shows them, load-theme
    # tries one until the next load. The theme is applied when the load ends, after your init.py,
    # so api.enable(ThemePlugin, name="default") anywhere in init.py works and it restyles
    # every Plugin's faces. Your own palette keys and faces win over a theme's, e.g.
    # api.values.update(PALETTE, {"blue": "#0000ff"}) or api.values.set(FACE_KEYWORD, Style(fg="red")).
    api.enable(
        ThemePlugin,
        name="gruvbox-dark",             # a theme file's name, or "default" for the core's look
    )
    # Tree-sitter Grammars. When a load ends, the missing ones of languages are installed in the
    # background from the tree-sitter-language-pack release this kelpye was built with: one bundle
    # for this platform, checked against a digest built into kelpye (else you are asked first).
    # syntax-grammars lists them and where each came from; syntax-install-grammars installs more,
    # e.g. names=("go",); syntax-clean-grammars empties the cache. install, install_from and
    # cache_dir are only read from config code (here or init.py), never a directory's settings.
    api.enable(
        SyntaxPlugin,
        enabled=True,
        languages=["python", "rust", "javascript", "typescript", "json", "toml", "yaml", "markdown", "bash", "c"],
        install="auto",                  # auto (without asking), ask, or never (only the command installs);
                                         # KELPYE_OFFLINE=1 in the environment downloads nothing (air-gapped, CI)
        install_from=None,               # None: the release on GitHub; an https:// mirror; a local directory
        cache_dir=None,                  # None: ~/.cache/tree-sitter-language-pack; it and every folder above
                                         # it must be private to you (a sticky one like /tmp is fine above it)
    )

    # What Agent Sessions may do (runtime/agent_permissions.py, findandpick picker=agent-permissions).
    # Every Command and Agent Tool is a Permission named by its own name. A key is a Permission name, a
    # prefix ending in *, or *; an exact name beats any prefix and the longest prefix wins.
    #   allow:  runs. Listed here: what only changes kelpye's own Buffers, Views, Selections and
    #           prompts, reads kelpye's state, or finds in the project (the pickers). Dispatchers (execute-command, evil-ex, the
    #           commands and keymaps pickers, evil-repeat) are allowed because each Command
    #           they run is checked as its own Permission: an agent's :w is checked as save-buffer.
    #   prompt: asks you each time: no, once, or for this session. Everything not listed,
    #           including what reaches outside kelpye: files, the clipboard, Python, other
    #           processes, the configuration, exiting.
    #   deny:   refused, and denied Agent Tools aren't offered to agents at all.
    # Change single entries in init.py, e.g. api.values.update(AGENT_PERMISSIONS, {"save-buffer": "allow"}).
    api.values.update(AGENT_PERMISSIONS, {
        "agent-attach": "prompt",                # an agent attaching asks you yes or no
        # agent: the bundled Agent Tools. Reading kelpye's state, and the two transports, whose
        # Commands are checked as their own Permissions. agent-read-clipboard reads your system
        # clipboard: prompt.
        "agent-get-state": "allow",
        "agent-get-screen": "allow",
        "agent-read-buffer": "allow",
        "agent-read-embed": "allow",
        "agent-list-commands": "allow",
        "agent-describe-command": "allow",
        "agent-read-events": "allow",
        "agent-wait-events": "allow",
        "agent-run-command": "allow",
        "agent-send-keys": "allow",
        "agent-read-clipboard": "prompt",
        # repl: agent-python-eval and agent-python-complete run Python in kelpye's process, which
        # reaches everything: prompt (by "*"). The Console's eval Commands refuse agents anyway.
        "open-python-console": "allow",
        "console-history": "allow",
        "console-cancel": "allow",
        # core: agent-stop stops only the agent itself. Prompt: reload-config (its ask lists the
        # changed config files), exit-kelpye, close-window (detaches or exits), visit-files (opens files),
        # visit-done and visit-abort (save or close a Buffer a Visit waits for).
        "agent-stop": "allow",
        "show-agent-log": "allow",
        "describe-plugins": "allow",
        "close-init-report": "allow",
        "set-view-chrome": "allow",             # padding, Outline and rounding of its own Views only
        "list-themes": "allow",                  # theme: reading only
        # They write Configuration, so agents are refused them anyway; deny shows agents that up front
        # (agent-list-commands lists each policy) and never asks you about them.
        "load-theme": "deny",
        "prettyview-preset": "deny",
        # syntax: listing Grammars reads kelpye's state. Installing downloads and later loads native
        # code, and cleaning deletes the cache: prompt.
        "syntax-grammars": "allow",
        "agent-syntax-grammars": "allow",
        "syntax-describe-at-point": "allow",     # reading only: what highlights a position
        "agent-syntax-at-point": "allow",
        "syntax-install-grammars": "prompt",
        "syntax-clean-grammars": "prompt",
        # editing: text, Selections, Views, Buffers by name, prompts and help. Prompt: find-file,
        # revert-buffer (read files), save-buffer, save-all, write-file (write them), kill-buffer
        # (can drop unsaved changes).
        "prompt-*": "allow",                     # answering prompts the agent may answer
        "apply-edits": "allow",
        "change-case": "allow",
        "close-other-views": "allow",
        "close-view": "allow",
        "collapse-selections": "allow",
        "delete": "allow",
        "delete-range": "allow",
        "describe-command": "allow",
        "describe-key": "allow",
        "describe-setting": "allow",
        "describe-face": "allow",
        "digit-argument": "allow",
        "execute-command": "allow",              # M-x: the Command picked is checked itself
        "focus-view": "allow",
        "goto-line": "allow",
        "ignore": "allow",
        "insert-newline": "allow",
        "insert-tab": "allow",
        "insert-text": "allow",
        "join-lines": "allow",
        "move": "allow",
        "move-view": "allow",
        "negative-argument": "allow",
        "next-buffer": "allow",
        "open-line": "allow",
        "previous-buffer": "allow",
        "recenter": "allow",
        "redo": "allow",
        "replace-range": "allow",
        "scroll": "allow",
        "scroll-page": "allow",
        "select-all": "allow",
        "select-object": "allow",
        "select-ranges": "allow",
        "shift-lines": "allow",
        "split-view": "allow",
        "switch-buffer": "allow",
        "show-buffer": "allow",
        "toggle-zoom-view": "allow",
        "transpose-chars": "allow",
        "undo": "allow",
        "undo-travel": "allow",
        "universal-argument": "allow",
        # evil: motions, operators, states, search, marks, macros. With clipboard="unnamedplus"
        # yanks and deletes also write your clipboard. Prompt: evil-paste, evil-insert-register
        # (can read your clipboard).
        "evil-delete-to-indent": "allow",
        "evil-digit-argument": "allow",
        "evil-escape-key": "allow",
        "evil-ex": "allow",                      # each Command a line runs is checked itself
        "evil-execute-macro": "allow",           # replayed keys are checked as the agent's own
        "evil-insert": "allow",
        "evil-insert-one-command": "allow",
        "evil-join": "allow",
        "evil-jump": "allow",
        "evil-kill-line": "allow",
        "evil-kill-region": "allow",
        "evil-macro-toggle": "allow",
        "evil-marks": "allow",
        "evil-mouse": "allow",
        "evil-move": "allow",
        "evil-normal-escape": "allow",
        "evil-normal-state": "allow",
        "evil-open-line": "allow",
        "evil-operator": "allow",
        "evil-operator-start": "allow",
        "evil-repeat": "allow",                  # the repeated Command is checked itself
        "evil-replace-char": "allow",
        "evil-search": "allow",
        "evil-search-clear": "allow",
        "evil-search-selection": "allow",
        "evil-set-anchor": "allow",
        "evil-set-mark": "allow",
        "evil-set-state": "allow",
        "evil-toggle-case-char": "allow",
        "evil-undo-boundary": "allow",
        "evil-use-register": "allow",
        "evil-visual": "allow",
        "evil-visual-exchange": "allow",
        "evil-visual-insert": "allow",
        "evil-visual-object": "allow",
        "evil-visual-restore": "allow",
        # findandpick: the pickers. files, live-grep and grep-word read files under the project
        # root, and registers can show your clipboard, so they are left to "*" (prompt);
        # findandpick picker=<name> runs the picker's own command, so the same policy applies.
        "findandpick": "allow",
        "findandpick-action": "allow",
        "findandpick-agent-permissions": "allow",     # only your typing picks in it
        "findandpick-buffers": "allow",
        "findandpick-commands": "allow",         # the Command picked is checked itself
        "findandpick-keymaps": "allow",          # the Command picked is checked itself
        "findandpick-lines": "allow",
        "findandpick-marks": "allow",
        "findandpick-next-result": "allow",
        "findandpick-previous-result": "allow",
        "findandpick-results": "allow",
        "findandpick-resume": "allow",
        "findandpick-settings": "allow",
        # file-sync: moving through a review. Prompt: file-sync-review, and accepting or
        # rejecting hunks (they reconcile a Buffer with its file on disk).
        "file-sync-defer": "allow",
        "file-sync-goto": "allow",
        "file-sync-next-hunk": "allow",
        "file-sync-previous-hunk": "allow",
        # image: show-image reads a file: prompt.
        # terminal: copy mode and back only change a View; reading a terminal's screen and
        # command history is like reading any Buffer. Prompt: starting terminals, keys and
        # pastes into them (they run programs), opening links, and agent-terminal-run and
        # agent-terminal-send-keys. A program's clipboard read in a terminal an agent has
        # used never goes past agent-read-clipboard (prompt).
        "agent-terminal-read-screen": "allow",
        "agent-terminal-history": "allow",
        "terminal-copy-mode": "allow",
        "terminal-mode": "allow",
        "terminal-read-only": "allow",
        # bufferline: reading and moving between tabs and hiding the bar only change Views and
        # the Plugin's order. Prompt: the close commands (by "*"; they can drop unsaved changes).
        "agent-bufferline-list": "allow",
        "bufferline-goto": "allow",
        "bufferline-move-left": "allow",
        "bufferline-move-right": "allow",
        "bufferline-pick": "allow",
        "bufferline-toggle": "allow",
    })

    # Which-key shows each command's label or the first line of its doc,
    # and these names for the prefixes.
    leader = (
        KeyPrefix("SPC f", "file"),
        KeyPrefix("SPC b", "buffer"),
        KeyPrefix("SPC w", "view"),
        KeyPrefix("SPC h", "help"),
        KeyPrefix("SPC s", "search"),
        KeyPrefix("SPC q", "quit"),
        KeyPrefix("SPC e", "eval"),
        KeyPrefix("SPC o", "open"),
        KeyPrefix("]", "next"),
        KeyPrefix("[", "previous"),
        KeyBind("SPC SPC", "execute-command"),
        KeyBind("SPC :", "execute-command"),
        KeyBind("SPC f f", "findandpick-files"),
        KeyBind("SPC f p", "findandpick"),  # choose a picker
        KeyBind("SPC f F", "find-file"),
        KeyBind("SPC f s", "save-buffer"),
        KeyBind("SPC f w", "write-file"),
        KeyBind("SPC f S", "save-all"),
        KeyBind("SPC f R", "revert-buffer"),
        KeyBind("SPC f d", "file-sync-review"),
        KeyBind("SPC b b", "findandpick-buffers"),
        KeyBind("SPC b B", "switch-buffer"),
        KeyBind("SPC b d", "kill-buffer"),
        KeyBind("SPC b n", "next-buffer"),
        KeyBind("SPC b p", "previous-buffer"),
        KeyBind("SPC w v", "split-view", {"side": "right"}),
        KeyBind("SPC w s", "split-view", {"side": "down"}),
        KeyBind("SPC w h", "focus-view", {"direction": "left"}),
        KeyBind("SPC w j", "focus-view", {"direction": "down"}),
        KeyBind("SPC w k", "focus-view", {"direction": "up"}),
        KeyBind("SPC w l", "focus-view", {"direction": "right"}),
        KeyBind("SPC w H", "move-view", {"direction": "left"}),
        KeyBind("SPC w J", "move-view", {"direction": "down"}),
        KeyBind("SPC w K", "move-view", {"direction": "up"}),
        KeyBind("SPC w L", "move-view", {"direction": "right"}),
        KeyBind("SPC w c", "close-view"),
        KeyBind("SPC w o", "close-other-views"),
        KeyBind("SPC w z", "toggle-zoom-view"),
        KeyBind("SPC h c", "findandpick-commands"),
        KeyBind("SPC h k", "findandpick-keymaps"),
        KeyBind("SPC h s", "findandpick-settings"),
        KeyBind("SPC h K", "describe-key"),
        KeyBind("SPC h C", "describe-command"),
        KeyBind("SPC h S", "describe-setting"),
        KeyBind("SPC h F", "describe-face"),
        KeyBind("SPC h t", "load-theme"),
        KeyBind("SPC h p", "describe-plugins"),
        KeyBind("SPC s s", "findandpick-lines"),
        KeyBind("SPC s c", "evil-search-clear"),
        KeyBind("SPC /", "findandpick-live-grep"),
        KeyBind("SPC *", "findandpick-grep-word"),
        KeyBind("SPC '", "findandpick-resume"),
        KeyBind("SPC q q", "exit-kelpye"),
        KeyBind("] q", "findandpick-next-result"),
        KeyBind("[ q", "findandpick-previous-result"),
        *(KeyBind(keys, command) for keys, command in REPL_BINDINGS.items()),  # SPC e e/r/b/l, SPC o p
        *(KeyBind(keys, command) for keys, command in TERMINAL_BINDINGS.items()),  # SPC o t
        # M-1..M-9 (tab n), ] b / [ b, SPC b j (pick by letter), SPC b < / > (move), SPC b o (close others)
        *(KeyBind(k, t) if isinstance(t, str) else KeyBind(k, *t) for k, t in BUFFERLINE_BINDINGS.items()),
    )
    for state in (NORMAL, VISUAL):
        api.state_keymap(state).bind(*leader)
    # Buffers whose content and keys a Plugin owns (image, disk-change review, the Console ...)
    # start with no Key State, so the leader above doesn't reach them.
    api.at(SPECIAL).keymap.bind(KeyBind("q", "close-view"))
