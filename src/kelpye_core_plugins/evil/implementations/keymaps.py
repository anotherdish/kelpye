"""evil's default keys, as data: one table per Key State, and its ``g``,
``z`` and ``C-x`` keys for the ``GOTO``, ``VIEW`` and ``CTL_X`` Keyspaces
(``init.py`` mounts them; normal and visual state share ``GOTO`` and
``VIEW``).

Each entry is ``keys: (command, args)``. ``count``, ``register``,
``operator`` and ``operator_count`` come from Pending Arguments.
"""

from __future__ import annotations

from typing import Any

from kelpye_core_plugins.evil.interfaces import EMACS, NORMAL
from kelpye.interfaces.ui.keymap import KeyBind

type Table = dict[str, tuple[str, dict[str, Any]]]


def binds(table: Table) -> list[KeyBind]:
    """``table`` as bindings, for one ``Keymap.bind`` call."""
    return [KeyBind(keys, cmd, args) for keys, (cmd, args) in table.items()]

MOTION_KEYS: dict[str, str] = {
    "h": "left", "<left>": "left", "DEL": "left", "l": "right", "<right>": "right",
    "j": "down", "<down>": "down", "C-n": "down", "k": "up", "<up>": "up", "C-p": "up",
    "g j": "line-down", "g k": "line-up", "g 0": "row-start", "g $": "row-end",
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
"""Motions, bound in normal, visual and operator-pending state (``g`` ones
in normal and visual state through ``GOTO``). ``0`` is a digit when a count
is pending, else ``line-start``. While the View wraps, uncounted ``j``/``k``
outside operators move by screen row and ``g j``/``g k`` by line; ``g 0``/``g $``
go to the screen row's start/end."""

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
        table[str(n)] = ("evil-argument-digit", {"digit": n})
    table["0"] = ("evil-argument-digit", {"digit": 0})
    table['"'] = ("evil-register-use", {})


def normal() -> Table:
    t: Table = {}
    _digits(t)
    for keys, motion in MOTION_KEYS.items():
        t[keys] = ("evil-move", {"motion": motion})
    for keys, op in OPERATOR_KEYS.items():
        t[keys] = ("evil-operator-start", {"operator": op})
    t.update({
        "x": ("evil-operator-apply", {"operator": "delete", "motion": "right"}),
        "<delete>": ("evil-operator-apply", {"operator": "delete", "motion": "right"}),
        "X": ("evil-operator-apply", {"operator": "delete", "motion": "left"}),
        "D": ("evil-operator-apply", {"operator": "delete", "motion": "line-end"}),
        "C": ("evil-operator-apply", {"operator": "change", "motion": "line-end"}),
        "Y": ("evil-operator-apply", {"operator": "yank", "motion": "line"}),
        "s": ("evil-operator-apply", {"operator": "change", "motion": "right"}),
        "S": ("evil-operator-apply", {"operator": "change", "motion": "line"}),
        "~": ("evil-char-case-toggle", {}),
        "r": ("evil-char-replace", {}),
        "i": ("evil-insert", {"at": "here"}), "a": ("evil-insert", {"at": "after"}),
        "I": ("evil-insert", {"at": "indent"}), "A": ("evil-insert", {"at": "line-end"}),
        "<insert>": ("evil-insert", {"at": "here"}),
        "o": ("evil-line-open", {"above": False}), "O": ("evil-line-open", {"above": True}),
        "v": ("evil-visual", {"kind": "char"}), "V": ("evil-visual", {"kind": "line"}),
        "p": ("evil-paste", {"after": True}), "P": ("evil-paste", {"after": False}),
        "J": ("evil-lines-join", {"spaces": True}),
        "u": ("undo", {}), "C-r": ("redo", {}),
        ".": ("evil-repeat", {}),
        "q": ("evil-macro-toggle", {}), "@": ("evil-macro-execute", {}),
        "m": ("evil-mark-set", {}),
        "/": ("evil-search", {"backward": False}), "?": ("evil-search", {"backward": True}),
        ":": ("evil-ex", {}),
        "C-o": ("evil-jump", {"steps": -1}), "TAB": ("evil-jump", {"steps": 1}),
        "C-e": ("scroll", {"rows": 1}), "C-y": ("scroll", {"rows": -1}),
        "C-d": ("page-scroll", {"halves": 1}), "C-u": ("page-scroll", {"halves": -1}),
        "C-f": ("page-scroll", {"halves": 2}), "C-b": ("page-scroll", {"halves": -2}),
        "<page-down>": ("page-scroll", {"halves": 2}), "<page-up>": ("page-scroll", {"halves": -2}),
        "Z Z": ("evil-ex", {"line": "x"}), "Z Q": ("evil-ex", {"line": "q!"}),
        "ESC": ("evil--normal-escape", {}),
        "C-z": ("evil-state-set", {"state": EMACS.name}),
    })
    t.update(MOUSE_NORMAL)
    return _without_prefix(t, "g")


def _without_prefix(t: Table, prefix: str) -> Table:
    """``t`` without the keys under ``prefix``: they are a Keyspace's."""
    return {k: v for k, v in t.items() if not k.startswith(prefix + " ")}


def goto() -> Table:
    """The ``g`` keys of normal state, for the ``GOTO`` Keyspace that normal
    and visual state share: motions, case operators (on the selection in
    visual state), inserts, joins, undo travel."""
    t: Table = {}
    for keys, motion in MOTION_KEYS.items():
        if keys.startswith("g "):
            t[keys[2:]] = ("evil-move", {"motion": motion})
    for keys, op in OPERATOR_KEYS.items():
        if keys.startswith("g "):
            t[keys[2:]] = ("evil-operator-start", {"operator": op})
    t.update({
        "I": ("evil-insert", {"at": "line-start"}), "i": ("evil-insert", {"at": "last-insert"}),
        "v": ("evil-visual-restore", {}),
        "J": ("evil-lines-join", {"spaces": False}),
        "-": ("undo-travel", {"steps": -1}), "+": ("undo-travel", {"steps": 1}),
    })
    return t


def view() -> Table:
    """The ``z`` keys, for the ``VIEW`` Keyspace: where the View scrolls to."""
    return {"z": ("recenter", {"where": "center"}), "t": ("recenter", {"where": "top"}),
            "b": ("recenter", {"where": "bottom"})}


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
            t[f"{prefix} {keys}"] = ("evil-visual-object-select", args)
    sel = {"motion": "selection"}
    for keys, op in (("d", "delete"), ("x", "delete"), ("<delete>", "delete"), ("y", "yank"), ("c", "change"),
                     ("s", "change"), (">", "shift-right"), ("<", "shift-left"), ("~", "toggle-case"),
                     ("u", "lower"), ("U", "upper"), ("g ~", "toggle-case"), ("g u", "lower"), ("g U", "upper")):
        t[keys] = ("evil-operator-apply", {"operator": op, **sel})
    for keys, op in (("D", "delete"), ("X", "delete"), ("Y", "yank"), ("C", "change"), ("S", "change"),
                     ("R", "change")):
        t[keys] = ("evil-operator-apply", {"operator": op, "motion": "selection-lines"})
    t.update({
        "J": ("evil-lines-join", {"spaces": True}), "g J": ("evil-lines-join", {"spaces": False}),
        "p": ("evil-paste", {"after": True}), "P": ("evil-paste", {"after": False}),
        "o": ("evil-visual-exchange", {}), "O": ("evil-visual-exchange", {}),
        "v": ("evil-visual", {"kind": "char"}), "V": ("evil-visual", {"kind": "line"}),
        "ESC": ("evil-state-set", {"state": NORMAL.name}),
        ":": ("evil-ex", {"range": "'<,'>"}),
        "I": ("evil-visual-insert", {"at": "start"}), "A": ("evil-visual-insert", {"at": "end"}),
        "*": ("evil-selection-search", {"backward": False}), "#": ("evil-selection-search", {"backward": True}),
        "r": ("evil-char-replace", {}),
        "C-z": ("evil-state-set", {"state": EMACS.name}),
    })
    t.update(MOUSE_NORMAL)
    return _without_prefix(t, "g")


def operator_pending() -> Table:
    t: Table = {}
    _digits(t)
    del t['"']
    for keys, motion in MOTION_KEYS.items():
        t[keys] = ("evil-operator-apply", {"motion": motion})
    for prefix, inner in (("i", True), ("a", False)):
        for keys, (obj, char) in OBJECT_KEYS.items():
            args: dict[str, Any] = {"object": obj, "inner": inner}
            if char is not None:
                args["char"] = char
            t[f"{prefix} {keys}"] = ("evil-operator-apply", args)
    for keys in ("d", "y", "c", ">", "<", "~", "u", "U", "g ~", "g u", "g U"):
        t[keys] = ("evil-operator-apply", {"motion": "line"})
    t["ESC"] = ("evil-state-set", {"state": NORMAL.name})
    return t


def insert() -> Table:
    """Insert state; typing inserts (the Keymap's default), and
    ``evil.escape_keys`` are caught as they are typed (``EvilState.middleware``)."""
    t: Table = {
        "ESC": ("evil-normal", {}), "C-[": ("evil-normal", {}),
        "RET": ("newline-insert", {}), "TAB": ("indent-insert", {}),
        "DEL": ("delete", {"unit": "char", "count": -1}),
        "<delete>": ("delete", {"unit": "char"}),
        "C-w": ("delete", {"unit": "word-start", "count": -1}),
        "C-u": ("evil-to-indent-delete", {}),
        "C-r": ("evil-register-insert", {}),
        "C-o": ("evil-normal-once", {}),
        "C-t": ("lines-shift", {"by": 1}), "C-d": ("lines-shift", {"by": -1}),
        "<left>": ("move", {"unit": "column", "count": -1}), "<right>": ("move", {"unit": "column", "count": 1}),
        "<up>": ("move", {"unit": "line", "count": -1}), "<down>": ("move", {"unit": "line", "count": 1}),
        "<home>": ("move", {"unit": "line-start"}), "<end>": ("move", {"unit": "line-end"}),
        "C-z": ("evil-state-set", {"state": EMACS.name}),
    }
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
        "C-v": ("page-scroll", {"halves": 2}), "M-v": ("page-scroll", {"halves": -2}),
        "C-d": ("delete", {"unit": "char"}), "<delete>": ("delete", {"unit": "char"}),
        "DEL": ("delete", {"unit": "char", "count": -1}),
        "M-d": ("delete", {"unit": "word-end"}), "M-DEL": ("delete", {"unit": "word-start", "count": -1}),
        "C-k": ("evil-line-cut", {}),
        "C-SPC": ("evil-anchor-set", {}),
        "C-w": ("evil-region-cut", {"keep": False}), "M-w": ("evil-region-cut", {"keep": True}),
        "C-y": ("evil-paste", {"after": False, "register": '"'}),
        "C-/": ("undo", {}), "C-_": ("undo", {}),
        "RET": ("newline-insert", {}), "TAB": ("indent-insert", {}),
        "C-u": ("argument-universal", {}),
        "C-z": ("evil-state-set", {"state": NORMAL.name}),
    }
    for n in range(10):
        t[f"M-{n}"] = ("argument-digit", {"digit": n})
    t["M--"] = ("argument-negative", {})
    t.update(MOUSE_INSERT)
    return t


def ctl_x() -> Table:
    """Emacs's ``C-x`` keys, for the ``CTL_X`` Keyspace (mounted at ``C-x`` in emacs state)."""
    return {
        "C-s": ("buffer-save", {}), "C-w": ("buffer-write", {}), "C-f": ("file-open", {}),
        "b": ("buffer-switch", {}), "k": ("buffer-kill", {}),
        "2": ("view-split", {"side": "down"}), "3": ("view-split", {"side": "right"}),
        "0": ("view-close", {}), "1": ("view-others-close", {}),
        "o": ("view-focus", {"direction": "right"}),
    }


PROMPT_BLOCKED = ("SPC", ":", "/", "?", "@", "o", "O", "v", "V", "g v", "C-w", "C-z", "C-o", "Z", "m",
                  ".", "*", "#", "g *", "g #", "]", "[", "<mouse-1-drag>", "<double-mouse-1>",
                  "<triple-mouse-1>")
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
        "ESC": ("evil-normal", {}), "C-[": ("evil-normal", {}),
        "DEL": ("delete", {"unit": "char", "count": -1}),
        "<delete>": ("delete", {"unit": "char"}),
        "C-w": ("delete", {"unit": "word-start", "count": -1}),
        "C-u": ("evil-to-indent-delete", {}),
        "C-r": ("evil-register-insert", {}),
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
    "<mouse-1>": ("evil--mouse", {"action": "click"}),
    "<mouse-1-drag>": ("evil--mouse", {"action": "drag"}),
    "<double-mouse-1>": ("evil--mouse", {"action": "word"}),
    "<triple-mouse-1>": ("evil--mouse", {"action": "line"}),
    "<wheel-up>": ("evil--mouse", {"action": "wheel-up"}),
    "<wheel-down>": ("evil--mouse", {"action": "wheel-down"}),
}
MOUSE_INSERT: Table = MOUSE_NORMAL
