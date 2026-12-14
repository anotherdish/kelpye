"""evil's default Keymaps, as data: one table per Key State (ADR 0016).

Each entry is ``keys: (command, args)``. ``count``, ``register``,
``operator`` and ``operator_count`` come from Pending Arguments.
"""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.plugins.evil import EMACS, NORMAL
from kelpye.interfaces.ui.keymap import KeyBind

type Table = dict[str, tuple[str, dict[str, Any]]]


def binds(table: Table) -> list[KeyBind]:
    """``table`` as bindings, for one ``Keymap.bind`` call."""
    return [KeyBind(keys, cmd, args) for keys, (cmd, args) in table.items()]

MOTION_KEYS: dict[str, str] = {
    "h": "left", "<left>": "left", "DEL": "left", "l": "right", "<right>": "right", "SPC": "right",
    "j": "down", "<down>": "down", "C-n": "down", "k": "up", "<up>": "up", "C-p": "up",
    "w": "word", "W": "big-word", "b": "back-word", "B": "back-big-word",
    "e": "word-end", "E": "big-word-end", "g e": "back-word-end", "g E": "back-big-word-end",
    "^": "line-indent", "$": "line-end", "<home>": "line-start", "<end>": "line-end", "g _": "last-non-blank",
    "+": "next-line-indent", "RET": "next-line-indent", "-": "prev-line-indent", "_": "line-indent-count",
    "g g": "buffer-start", "G": "buffer-end",
    "}": "paragraph", "{": "back-paragraph", ")": "sentence", "(": "back-sentence", "%": "bracket",
    "f": "find", "t": "till", "F": "back-find", "T": "back-till", ";": "repeat-find", ",": "reverse-find",
    "H": "view-top", "M": "view-middle", "L": "view-bottom", "|": "column",
    "`": "mark", "'": "mark-line",
    "n": "search-next", "N": "search-prev", "*": "search-word", "#": "back-search-word",
    "g *": "search-word-part", "g #": "back-search-word-part",
}
"""Motions, bound in normal, visual and operator-pending state. ``0`` is a
digit when a count is pending, else ``line-start``."""

OBJECT_KEYS: dict[str, tuple[str, str | None]] = {
    "w": ("word", None), "W": ("big-word", None), "s": ("sentence", None), "p": ("paragraph", None),
    '"': ("quote", '"'), "'": ("quote", "'"), "`": ("quote", "`"),
    "(": ("bracket", "("), ")": ("bracket", "("), "b": ("bracket", "("),
    "[": ("bracket", "["), "]": ("bracket", "["),
    "{": ("bracket", "{"), "}": ("bracket", "{"), "B": ("bracket", "{"),
    "<": ("bracket", "<"), ">": ("bracket", "<"),
}

OPERATOR_KEYS: dict[str, str] = {
    "d": "delete", "y": "yank", "c": "change", ">": "shift-right", "<": "shift-left",
    "g ~": "toggle-case", "g u": "lower", "g U": "upper",
}


def _digits(table: Table) -> None:
    for n in range(1, 10):
        table[str(n)] = ("evil-digit-argument", {"digit": n})
    table["0"] = ("evil-digit-argument", {"digit": 0})
    table['"'] = ("evil-use-register", {})


def normal() -> Table:
    t: Table = {}
    _digits(t)
    for keys, motion in MOTION_KEYS.items():
        t[keys] = ("evil-move", {"motion": motion})
    for keys, op in OPERATOR_KEYS.items():
        t[keys] = ("evil-operator-start", {"operator": op})
    t.update({
        "x": ("evil-operator", {"operator": "delete", "motion": "right"}),
        "<delete>": ("evil-operator", {"operator": "delete", "motion": "right"}),
        "X": ("evil-operator", {"operator": "delete", "motion": "left"}),
        "D": ("evil-operator", {"operator": "delete", "motion": "line-end"}),
        "C": ("evil-operator", {"operator": "change", "motion": "line-end"}),
        "Y": ("evil-operator", {"operator": "yank", "motion": "line"}),
        "s": ("evil-operator", {"operator": "change", "motion": "right"}),
        "S": ("evil-operator", {"operator": "change", "motion": "line"}),
        "~": ("evil-toggle-case-char", {}),
        "r": ("evil-replace-char", {}),
        "i": ("evil-insert", {"at": "here"}), "a": ("evil-insert", {"at": "after"}),
        "I": ("evil-insert", {"at": "indent"}), "A": ("evil-insert", {"at": "line-end"}),
        "g I": ("evil-insert", {"at": "line-start"}), "g i": ("evil-insert", {"at": "last-insert"}),
        "<insert>": ("evil-insert", {"at": "here"}),
        "o": ("evil-open-line", {"above": False}), "O": ("evil-open-line", {"above": True}),
        "v": ("evil-visual", {"kind": "char"}), "V": ("evil-visual", {"kind": "line"}),
        "g v": ("evil-visual-restore", {}),
        "p": ("evil-paste", {"after": True}), "P": ("evil-paste", {"after": False}),
        "J": ("evil-join", {"spaces": True}), "g J": ("evil-join", {"spaces": False}),
        "u": ("undo", {}), "C-r": ("redo", {}),
        "g -": ("undo-travel", {"steps": -1}), "g +": ("undo-travel", {"steps": 1}),
        ".": ("evil-repeat", {}),
        "q": ("evil-macro-toggle", {}), "@": ("evil-execute-macro", {}),
        "m": ("evil-set-mark", {}),
        "/": ("evil-search", {"backward": False}), "?": ("evil-search", {"backward": True}),
        ":": ("evil-ex", {}),
        "C-o": ("evil-jump", {"steps": -1}), "TAB": ("evil-jump", {"steps": 1}),
        "C-e": ("scroll", {"lines": 1}), "C-y": ("scroll", {"lines": -1}),
        "C-d": ("scroll-page", {"halves": 1}), "C-u": ("scroll-page", {"halves": -1}),
        "C-f": ("scroll-page", {"halves": 2}), "C-b": ("scroll-page", {"halves": -2}),
        "<page-down>": ("scroll-page", {"halves": 2}), "<page-up>": ("scroll-page", {"halves": -2}),
        "z z": ("recenter", {"where": "center"}), "z t": ("recenter", {"where": "top"}),
        "z b": ("recenter", {"where": "bottom"}),
        "Z Z": ("evil-ex", {"line": "x"}), "Z Q": ("evil-ex", {"line": "q!"}),
        "ESC": ("evil-normal-escape", {}),
        "C-z": ("evil-set-state", {"state": EMACS.name}),
        "C-w v": ("split-view", {"side": "right"}), "C-w s": ("split-view", {"side": "down"}),
        "C-w c": ("close-view", {}), "C-w q": ("close-view", {}), "C-w o": ("close-other-views", {}),
        "C-w h": ("focus-view", {"direction": "left"}), "C-w j": ("focus-view", {"direction": "down"}),
        "C-w k": ("focus-view", {"direction": "up"}), "C-w l": ("focus-view", {"direction": "right"}),
    })
    t.update(MOUSE_NORMAL)
    return t


def visual() -> Table:
    t: Table = {}
    _digits(t)
    for keys, motion in MOTION_KEYS.items():
        t[keys] = ("evil-move", {"motion": motion, "extend": True})
    for prefix, inner in (("i", True), ("a", False)):
        for keys, (obj, char) in OBJECT_KEYS.items():
            args: dict[str, Any] = {"object": obj, "inner": inner}
            if char is not None:
                args["char"] = char
            t[f"{prefix} {keys}"] = ("evil-visual-object", args)
    sel = {"motion": "selection"}
    for keys, op in (("d", "delete"), ("x", "delete"), ("<delete>", "delete"), ("y", "yank"), ("c", "change"),
                     ("s", "change"), (">", "shift-right"), ("<", "shift-left"), ("~", "toggle-case"),
                     ("u", "lower"), ("U", "upper"), ("g ~", "toggle-case"), ("g u", "lower"), ("g U", "upper")):
        t[keys] = ("evil-operator", {"operator": op, **sel})
    for keys, op in (("D", "delete"), ("X", "delete"), ("Y", "yank"), ("C", "change"), ("S", "change"),
                     ("R", "change")):
        t[keys] = ("evil-operator", {"operator": op, "motion": "selection-lines"})
    t.update({
        "J": ("evil-join", {"spaces": True}), "g J": ("evil-join", {"spaces": False}),
        "p": ("evil-paste", {"after": True}), "P": ("evil-paste", {"after": False}),
        "o": ("evil-visual-exchange", {}), "O": ("evil-visual-exchange", {}),
        "v": ("evil-visual", {"kind": "char"}), "V": ("evil-visual", {"kind": "line"}),
        "ESC": ("evil-set-state", {"state": NORMAL.name}),
        ":": ("evil-ex", {"range": "'<,'>"}),
        "I": ("evil-visual-insert", {"at": "start"}), "A": ("evil-visual-insert", {"at": "end"}),
        "*": ("evil-search-selection", {"backward": False}), "#": ("evil-search-selection", {"backward": True}),
        "r": ("evil-replace-char", {}),
        "C-z": ("evil-set-state", {"state": EMACS.name}),
    })
    t.update(MOUSE_NORMAL)
    return t


def operator_pending() -> Table:
    t: Table = {}
    _digits(t)
    del t['"']
    for keys, motion in MOTION_KEYS.items():
        t[keys] = ("evil-operator", {"motion": motion})
    for prefix, inner in (("i", True), ("a", False)):
        for keys, (obj, char) in OBJECT_KEYS.items():
            args: dict[str, Any] = {"object": obj, "inner": inner}
            if char is not None:
                args["char"] = char
            t[f"{prefix} {keys}"] = ("evil-operator", args)
    for keys in ("d", "y", "c", ">", "<", "~", "u", "U", "g ~", "g u", "g U"):
        t[keys] = ("evil-operator", {"motion": "line"})
    t["ESC"] = ("evil-set-state", {"state": NORMAL.name})
    return t


def insert(escape_keys: str) -> Table:
    t: Table = {
        "ESC": ("evil-normal-state", {}), "C-[": ("evil-normal-state", {}),
        "RET": ("insert-newline", {}), "TAB": ("insert-tab", {}),
        "DEL": ("delete", {"unit": "char", "count": -1}), "C-h": ("delete", {"unit": "char", "count": -1}),
        "<delete>": ("delete", {"unit": "char"}),
        "C-w": ("delete", {"unit": "word-start", "count": -1}),
        "C-u": ("evil-delete-to-indent", {}),
        "C-r": ("evil-insert-register", {}),
        "C-o": ("evil-insert-one-command", {}),
        "C-t": ("shift-lines", {"by": 1}), "C-d": ("shift-lines", {"by": -1}),
        "<left>": ("move", {"unit": "column", "count": -1}), "<right>": ("move", {"unit": "column", "count": 1}),
        "<up>": ("move", {"unit": "line", "count": -1}), "<down>": ("move", {"unit": "line", "count": 1}),
        "<home>": ("move", {"unit": "line-start"}), "<end>": ("move", {"unit": "line-end"}),
        "C-n": ("move", {"unit": "line", "count": 1}), "C-p": ("move", {"unit": "line", "count": -1}),
        "C-z": ("evil-set-state", {"state": EMACS.name}),
    }
    if len(escape_keys) == 2:
        t[escape_keys[1]] = ("evil-escape-key", {"key": escape_keys[1]})
    t.update(MOUSE_INSERT)
    return t


def emacs() -> Table:
    t: Table = {
        "C-f": ("move", {"unit": "char"}), "C-b": ("move", {"unit": "char", "count": -1}),
        "C-n": ("move", {"unit": "line"}), "C-p": ("move", {"unit": "line", "count": -1}),
        "<right>": ("move", {"unit": "char"}), "<left>": ("move", {"unit": "char", "count": -1}),
        "<down>": ("move", {"unit": "line"}), "<up>": ("move", {"unit": "line", "count": -1}),
        "C-a": ("move", {"unit": "line-start"}), "C-e": ("move", {"unit": "line-end"}),
        "M-f": ("move", {"unit": "word-end"}), "M-b": ("move", {"unit": "word-start", "count": -1}),
        "M-<": ("move", {"unit": "buffer", "count": -1}), "M->": ("move", {"unit": "buffer"}),
        "C-v": ("scroll-page", {"halves": 2}), "M-v": ("scroll-page", {"halves": -2}),
        "C-d": ("delete", {"unit": "char"}), "<delete>": ("delete", {"unit": "char"}),
        "DEL": ("delete", {"unit": "char", "count": -1}),
        "M-d": ("delete", {"unit": "word-end"}), "M-DEL": ("delete", {"unit": "word-start", "count": -1}),
        "C-k": ("evil-kill-line", {}),
        "C-SPC": ("evil-set-anchor", {}),
        "C-w": ("evil-kill-region", {"keep": False}), "M-w": ("evil-kill-region", {"keep": True}),
        "C-y": ("evil-paste", {"after": False, "register": '"'}),
        "C-/": ("undo", {}), "C-_": ("undo", {}),
        "RET": ("insert-newline", {}), "TAB": ("insert-tab", {}),
        "C-x C-s": ("save-buffer", {}), "C-x C-w": ("write-file", {}), "C-x C-f": ("find-file", {}),
        "C-x b": ("switch-buffer", {}), "C-x k": ("kill-buffer", {}),
        "C-x 2": ("split-view", {"side": "down"}), "C-x 3": ("split-view", {"side": "right"}),
        "C-x 0": ("close-view", {}), "C-x 1": ("close-other-views", {}),
        "C-x o": ("focus-view", {"direction": "right"}),
        "C-u": ("universal-argument", {}),
        "C-z": ("evil-set-state", {"state": NORMAL.name}),
    }
    for n in range(10):
        t[f"M-{n}"] = ("digit-argument", {"digit": n})
    t["M--"] = ("negative-argument", {})
    t.update(MOUSE_INSERT)
    return t


PROMPT_BLOCKED = ("SPC", ":", "/", "?", "@", "o", "O", "v", "V", "g v", "C-w", "C-z", "C-o", "Z", "m",
                  ".", "*", "#", "g *", "g #", "<mouse-1-drag>", "<double-mouse-1>", "<triple-mouse-1>")
"""Normal-state keys that do nothing in a prompt: the leader, ex, search,
macros, new lines, visual and emacs state, windows, jumps, marks and
``.`` would reach beyond the one-line input."""


def _prompt_common() -> Table:
    return {
        "RET": ("prompt-accept", {}),
        "C-p": ("prompt-history-previous", {}), "C-n": ("prompt-history-next", {}),
        "<up>": ("prompt-previous", {}), "<down>": ("prompt-next", {}),
        "TAB": ("prompt-next", {}), "<backtab>": ("prompt-previous", {}),
    }


def prompt() -> Table:
    """A prompt View's insert state. ESC leaves for normal state; typing
    inserts (the Keymap's default), so ``evil.escape_keys`` don't apply."""
    t = _prompt_common()
    t.update({
        "ESC": ("evil-normal-state", {}), "C-[": ("evil-normal-state", {}),
        "DEL": ("delete", {"unit": "char", "count": -1}), "C-h": ("delete", {"unit": "char", "count": -1}),
        "<delete>": ("delete", {"unit": "char"}),
        "C-w": ("delete", {"unit": "word-start", "count": -1}),
        "C-u": ("evil-delete-to-indent", {}),
        "C-r": ("evil-insert-register", {}),
        "<left>": ("move", {"unit": "column", "count": -1}), "<right>": ("move", {"unit": "column", "count": 1}),
        "<home>": ("move", {"unit": "line-start"}), "<end>": ("move", {"unit": "line-end"}),
        "C-a": ("move", {"unit": "line-start"}), "C-e": ("move", {"unit": "line-end"}),
        "C-o": ("ignore", {}), "C-t": ("ignore", {}), "C-d": ("ignore", {}), "C-z": ("ignore", {}),
    })
    return t


def prompt_normal() -> Table:
    """A prompt View's normal state, over the usual normal-state Keymaps:
    ESC or ``q`` cancels, ``j``/``k`` and ``gg``/``G`` move the selection,
    RET accepts; other motions and operators edit the input."""
    t = _prompt_common()
    t.update({
        "ESC": ("prompt-cancel", {}), "C-[": ("prompt-cancel", {}), "q": ("prompt-cancel", {}),
        "j": ("prompt-next", {}), "k": ("prompt-previous", {}),
        "g g": ("prompt-select", {"index": 0}), "G": ("prompt-select", {"index": -1}),
    })
    for keys in PROMPT_BLOCKED:
        t[keys] = ("ignore", {})
    return t


MOUSE_NORMAL: Table = {
    "<mouse-1>": ("evil-mouse", {"action": "click"}),
    "<mouse-1-drag>": ("evil-mouse", {"action": "drag"}),
    "<double-mouse-1>": ("evil-mouse", {"action": "word"}),
    "<triple-mouse-1>": ("evil-mouse", {"action": "line"}),
    "<wheel-up>": ("evil-mouse", {"action": "wheel-up"}),
    "<wheel-down>": ("evil-mouse", {"action": "wheel-down"}),
}
MOUSE_INSERT: Table = MOUSE_NORMAL
