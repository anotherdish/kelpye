"""pye's shipped defaults, run by ``api.system_init()`` (ADR 0017).

Your init.py calls api.system_init() on its first line; delete that line to
start from a bare core. Anything init.py sets afterwards wins, and
describe-setting / describe-key say which file set a value.

This file enables the bundled Plugins with every one of their Settings
written out, so it reads as the complete default configuration. To change
one, set it again in init.py, e.g. ``api.enable(EvilPlugin, escape_keys="jj")``.
"""

from __future__ import annotations

from pye.interfaces.runtime.plugin import UserApi
from pye.interfaces.ui.keymap import KeyBind, KeyPrefix
from pye_core_plugins import (
    AgentPlugin,
    BuffersPicker,
    CommandsPicker,
    CompletionPlugin,
    EditingPlugin,
    EvilPlugin,
    ExportKeys,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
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
        initial_state="normal",          # normal, insert, emacs, or "" for none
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
    # The built-in Agent Tools, for Agent Sessions attached with `pye-core mcp`.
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
        keys={                           # every picker's keys: {state: {key: action}}, "*" = any state
            "*": {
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
    api.configure(BuffersPicker, keys={"normal": {"d d": "kill"}, "insert": {"M-d": "kill"}})
    api.configure(LinesPicker, keys={})
    api.configure(CommandsPicker, keys={})
    api.configure(KeymapsPicker, keys={})
    api.configure(SettingsPicker, keys={})
    api.configure(MarksPicker, keys={"normal": {"d d": "delete"}})
    api.configure(RegistersPicker, keys={"normal": {"d d": "clear"}})
    # Keys of a Buffer of exported results (C-q).
    api.configure(ExportKeys, keys={"*": {"RET": "goto"}, "normal": {"g f": "goto"}})

    # Which-key shows each command's label or the first line of its doc,
    # and these names for the prefixes.
    leader = (
        KeyPrefix("SPC f", "file"),
        KeyPrefix("SPC b", "buffer"),
        KeyPrefix("SPC w", "view"),
        KeyPrefix("SPC h", "help"),
        KeyPrefix("SPC s", "search"),
        KeyPrefix("SPC q", "quit"),
        KeyBind("SPC SPC", "execute-command"),
        KeyBind("SPC :", "execute-command"),
        KeyBind("SPC f f", "findandpick-files"),
        KeyBind("SPC f p", "findandpick"),  # choose a picker
        KeyBind("SPC f F", "find-file"),
        KeyBind("SPC f s", "save-buffer"),
        KeyBind("SPC f w", "write-file"),
        KeyBind("SPC f S", "save-all"),
        KeyBind("SPC f R", "revert-buffer"),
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
        KeyBind("SPC h c", "findandpick-commands"),
        KeyBind("SPC h k", "findandpick-keymaps"),
        KeyBind("SPC h s", "findandpick-settings"),
        KeyBind("SPC h K", "describe-key"),
        KeyBind("SPC h C", "describe-command"),
        KeyBind("SPC h S", "describe-setting"),
        KeyBind("SPC h p", "describe-plugins"),
        KeyBind("SPC s s", "findandpick-lines"),
        KeyBind("SPC s c", "evil-search-clear"),
        KeyBind("SPC /", "findandpick-live-grep"),
        KeyBind("SPC *", "findandpick-grep-word"),
        KeyBind("SPC '", "findandpick-resume"),
        KeyBind("SPC q q", "exit-pye"),
        KeyBind("] q", "findandpick-next-result"),
        KeyBind("[ q", "findandpick-previous-result"),
    )
    for state in ("normal", "visual"):
        api.state_keymap(state).bind(*leader)
