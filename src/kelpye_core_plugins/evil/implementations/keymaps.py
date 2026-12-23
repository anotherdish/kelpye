"""evil's default keys, as data: one table per Key State, and its ``g``,
``z`` and ``C-x`` keys for the ``GOTO``, ``VIEW`` and ``CTL_X`` Keyspaces
(``init.py`` mounts them; normal and visual state share ``GOTO`` and
``VIEW``).

Each entry is ``keys: command``. ``count``, ``register``,
``operator`` and ``operator_count`` come from Pending Arguments.
"""

from __future__ import annotations

from typing import Any

from kelpye_core_plugins.evil.interfaces import EMACS, NORMAL
from kelpye.interfaces.runtime.declaration import Runnable
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import Direction
from kelpye_core_plugins.editing.interfaces import Unit
from kelpye_core_plugins.editing.interfaces.commands import (
    argument_digit,
    argument_negative,
    argument_universal,
    buffer_kill,
    buffer_save,
    buffer_switch,
    buffer_write,
    delete,
    file_open,
    ignore,
    indent_insert,
    lines_shift,
    move,
    newline_insert,
    page_scroll,
    prompt_accept,
    prompt_cancel,
    prompt_history_next,
    prompt_history_previous,
    prompt_next,
    prompt_previous,
    prompt_select,
    recenter,
    redo,
    scroll,
    undo,
    undo_travel,
    view_close,
    view_focus,
    view_others_close,
    view_split,
)
from kelpye_core_plugins.evil.interfaces.commands import (
    evil__mouse,
    evil__normal_escape,
    evil_anchor_set,
    evil_argument_digit,
    evil_char_case_toggle,
    evil_char_replace,
    evil_ex,
    evil_insert,
    evil_jump,
    evil_line_cut,
    evil_line_open,
    evil_lines_join,
    evil_macro_execute,
    evil_macro_toggle,
    evil_mark_set,
    evil_move,
    evil_normal,
    evil_normal_once,
    evil_operator_apply,
    evil_operator_start,
    evil_paste,
    evil_region_cut,
    evil_register_insert,
    evil_register_use,
    evil_repeat,
    evil_search,
    evil_selection_search,
    evil_state_set,
    evil_to_indent_delete,
    evil_visual,
    evil_visual_exchange,
    evil_visual_insert,
    evil_visual_object_select,
    evil_visual_restore,
)

type Table = dict[str, Runnable[Any]]


def binds(table: Table) -> list[KeyBind]:
    """``table`` as bindings, for one ``Keymap.bind`` call."""
    return [KeyBind(keys, command) for keys, command in table.items()]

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
        table[str(n)] = evil_argument_digit.with_args(digit=n)
    table["0"] = evil_argument_digit.with_args(digit=0)
    table['"'] = evil_register_use


def normal() -> Table:
    t: Table = {}
    _digits(t)
    for keys, motion in MOTION_KEYS.items():
        t[keys] = evil_move.with_args(motion=motion)
    for keys, op in OPERATOR_KEYS.items():
        t[keys] = evil_operator_start.with_args(operator=op)
    t.update({
        "x": evil_operator_apply.with_args(operator="delete", motion="right"),
        "<delete>": evil_operator_apply.with_args(operator="delete", motion="right"),
        "X": evil_operator_apply.with_args(operator="delete", motion="left"),
        "D": evil_operator_apply.with_args(operator="delete", motion="line-end"),
        "C": evil_operator_apply.with_args(operator="change", motion="line-end"),
        "Y": evil_operator_apply.with_args(operator="yank", motion="line"),
        "s": evil_operator_apply.with_args(operator="change", motion="right"),
        "S": evil_operator_apply.with_args(operator="change", motion="line"),
        "~": evil_char_case_toggle,
        "r": evil_char_replace,
        "i": evil_insert.with_args(at="here"), "a": evil_insert.with_args(at="after"),
        "I": evil_insert.with_args(at="indent"), "A": evil_insert.with_args(at="line-end"),
        "<insert>": evil_insert.with_args(at="here"),
        "o": evil_line_open.with_args(above=False), "O": evil_line_open.with_args(above=True),
        "v": evil_visual.with_args(kind="char"), "V": evil_visual.with_args(kind="line"),
        "p": evil_paste.with_args(after=True), "P": evil_paste.with_args(after=False),
        "J": evil_lines_join.with_args(spaces=True),
        "u": undo, "C-r": redo,
        ".": evil_repeat,
        "q": evil_macro_toggle, "@": evil_macro_execute,
        "m": evil_mark_set,
        "/": evil_search.with_args(backward=False), "?": evil_search.with_args(backward=True),
        ":": evil_ex,
        "C-o": evil_jump.with_args(steps=-1), "TAB": evil_jump.with_args(steps=1),
        "C-e": scroll.with_args(rows=1), "C-y": scroll.with_args(rows=-1),
        "C-d": page_scroll.with_args(halves=1), "C-u": page_scroll.with_args(halves=-1),
        "C-f": page_scroll.with_args(halves=2), "C-b": page_scroll.with_args(halves=-2),
        "<page-down>": page_scroll.with_args(halves=2), "<page-up>": page_scroll.with_args(halves=-2),
        "Z Z": evil_ex.with_args(line="x"), "Z Q": evil_ex.with_args(line="q!"),
        "ESC": evil__normal_escape,
        "C-z": evil_state_set.with_args(state=EMACS.name),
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
            t[keys[2:]] = evil_move.with_args(motion=motion)
    for keys, op in OPERATOR_KEYS.items():
        if keys.startswith("g "):
            t[keys[2:]] = evil_operator_start.with_args(operator=op)
    t.update({
        "I": evil_insert.with_args(at="line-start"), "i": evil_insert.with_args(at="last-insert"),
        "v": evil_visual_restore,
        "J": evil_lines_join.with_args(spaces=False),
        "-": undo_travel.with_args(steps=-1), "+": undo_travel.with_args(steps=1),
    })
    return t


def view() -> Table:
    """The ``z`` keys, for the ``VIEW`` Keyspace: where the View scrolls to."""
    return {"z": recenter.with_args(where="center"), "t": recenter.with_args(where="top"),
            "b": recenter.with_args(where="bottom")}


def visual() -> Table:
    t: Table = {}
    _digits(t)
    for keys, motion in MOTION_KEYS.items():
        t[keys] = evil_move.with_args(motion=motion, extend=True)
    for prefix, inner in (("i", True), ("a", False)):
        for keys, (obj, char) in OBJECT_KEYS.items():
            args: dict[str, Any] = {"object": obj, "inner": inner}
            if char is not None:
                args["char"] = char
            t[f"{prefix} {keys}"] = evil_visual_object_select.with_args(**args)
    sel = {"motion": "selection"}
    for keys, op in (("d", "delete"), ("x", "delete"), ("<delete>", "delete"), ("y", "yank"), ("c", "change"),
                     ("s", "change"), (">", "shift-right"), ("<", "shift-left"), ("~", "toggle-case"),
                     ("u", "lower"), ("U", "upper"), ("g ~", "toggle-case"), ("g u", "lower"), ("g U", "upper")):
        t[keys] = evil_operator_apply.with_args(operator=op, **sel)
    for keys, op in (("D", "delete"), ("X", "delete"), ("Y", "yank"), ("C", "change"), ("S", "change"),
                     ("R", "change")):
        t[keys] = evil_operator_apply.with_args(operator=op, motion="selection-lines")
    t.update({
        "J": evil_lines_join.with_args(spaces=True), "g J": evil_lines_join.with_args(spaces=False),
        "p": evil_paste.with_args(after=True), "P": evil_paste.with_args(after=False),
        "o": evil_visual_exchange, "O": evil_visual_exchange,
        "v": evil_visual.with_args(kind="char"), "V": evil_visual.with_args(kind="line"),
        "ESC": evil_state_set.with_args(state=NORMAL.name),
        ":": evil_ex.with_args(range="'<,'>"),
        "I": evil_visual_insert.with_args(at="start"), "A": evil_visual_insert.with_args(at="end"),
        "*": evil_selection_search.with_args(backward=False), "#": evil_selection_search.with_args(backward=True),
        "r": evil_char_replace,
        "C-z": evil_state_set.with_args(state=EMACS.name),
    })
    t.update(MOUSE_NORMAL)
    return _without_prefix(t, "g")


def operator_pending() -> Table:
    t: Table = {}
    _digits(t)
    del t['"']
    for keys, motion in MOTION_KEYS.items():
        t[keys] = evil_operator_apply.with_args(motion=motion)
    for prefix, inner in (("i", True), ("a", False)):
        for keys, (obj, char) in OBJECT_KEYS.items():
            args: dict[str, Any] = {"object": obj, "inner": inner}
            if char is not None:
                args["char"] = char
            t[f"{prefix} {keys}"] = evil_operator_apply.with_args(**args)
    for keys in ("d", "y", "c", ">", "<", "~", "u", "U", "g ~", "g u", "g U"):
        t[keys] = evil_operator_apply.with_args(motion="line")
    t["ESC"] = evil_state_set.with_args(state=NORMAL.name)
    return t


def insert() -> Table:
    """Insert state; typing inserts (the Keymap's default), and
    ``evil.escape_keys`` are caught as they are typed (``EvilState.middleware``)."""
    t: Table = {
        "ESC": evil_normal, "C-[": evil_normal,
        "RET": newline_insert, "TAB": indent_insert,
        "DEL": delete.with_args(unit=Unit.CHAR, count=-1),
        "<delete>": delete.with_args(unit=Unit.CHAR),
        "C-w": delete.with_args(unit=Unit.WORD_START, count=-1),
        "C-u": evil_to_indent_delete,
        "C-r": evil_register_insert,
        "C-o": evil_normal_once,
        "C-t": lines_shift.with_args(by=1), "C-d": lines_shift.with_args(by=-1),
        "<left>": move.with_args(unit=Unit.COLUMN, count=-1), "<right>": move.with_args(unit=Unit.COLUMN, count=1),
        "<up>": move.with_args(unit=Unit.LINE, count=-1), "<down>": move.with_args(unit=Unit.LINE, count=1),
        "<home>": move.with_args(unit=Unit.LINE_START), "<end>": move.with_args(unit=Unit.LINE_END),
        "C-z": evil_state_set.with_args(state=EMACS.name),
    }
    t.update(MOUSE_INSERT)
    return t


def emacs() -> Table:
    t: Table = {
        "C-f": move.with_args(unit=Unit.CHAR), "C-b": move.with_args(unit=Unit.CHAR, count=-1),
        "C-n": move.with_args(unit=Unit.LINE), "C-p": move.with_args(unit=Unit.LINE, count=-1),
        "<right>": move.with_args(unit=Unit.CHAR), "<left>": move.with_args(unit=Unit.CHAR, count=-1),
        "<down>": move.with_args(unit=Unit.LINE), "<up>": move.with_args(unit=Unit.LINE, count=-1),
        "C-a": move.with_args(unit=Unit.LINE_START), "C-e": move.with_args(unit=Unit.LINE_END),
        "M-f": move.with_args(unit=Unit.WORD_END), "M-b": move.with_args(unit=Unit.WORD_START, count=-1),
        "M-<": move.with_args(unit=Unit.BUFFER, count=-1), "M->": move.with_args(unit=Unit.BUFFER),
        "C-v": page_scroll.with_args(halves=2), "M-v": page_scroll.with_args(halves=-2),
        "C-d": delete.with_args(unit=Unit.CHAR), "<delete>": delete.with_args(unit=Unit.CHAR),
        "DEL": delete.with_args(unit=Unit.CHAR, count=-1),
        "M-d": delete.with_args(unit=Unit.WORD_END), "M-DEL": delete.with_args(unit=Unit.WORD_START, count=-1),
        "C-k": evil_line_cut,
        "C-SPC": evil_anchor_set,
        "C-w": evil_region_cut.with_args(keep=False), "M-w": evil_region_cut.with_args(keep=True),
        "C-y": evil_paste.with_args(after=False, register='"'),
        "C-/": undo, "C-_": undo,
        "RET": newline_insert, "TAB": indent_insert,
        "C-u": argument_universal,
        "C-z": evil_state_set.with_args(state=NORMAL.name),
    }
    for n in range(10):
        t[f"M-{n}"] = argument_digit.with_args(digit=n)
    t["M--"] = argument_negative
    t.update(MOUSE_INSERT)
    return t


def ctl_x() -> Table:
    """Emacs's ``C-x`` keys, for the ``CTL_X`` Keyspace (mounted at ``C-x`` in emacs state)."""
    return {
        "C-s": buffer_save, "C-w": buffer_write, "C-f": file_open,
        "b": buffer_switch, "k": buffer_kill,
        "2": view_split.with_args(side=Direction.DOWN), "3": view_split.with_args(side=Direction.RIGHT),
        "0": view_close, "1": view_others_close,
        "o": view_focus.with_args(direction=Direction.RIGHT),
    }


PROMPT_BLOCKED = ("SPC", ":", "/", "?", "@", "o", "O", "v", "V", "g v", "C-w", "C-z", "C-o", "Z", "m",
                  ".", "*", "#", "g *", "g #", "]", "[", "<mouse-1-drag>", "<double-mouse-1>",
                  "<triple-mouse-1>")
"""Normal-state keys that do nothing in a prompt: the leader, ex, search,
macros, new lines, visual and emacs state, windows, jumps, marks and
``.`` would reach beyond the one-line input."""


def _prompt_common() -> Table:
    return {
        "RET": prompt_accept,
        "C-p": prompt_history_previous, "C-n": prompt_history_next,
        "<up>": prompt_previous, "<down>": prompt_next,
        "TAB": prompt_next, "<backtab>": prompt_previous,
    }


def prompt() -> Table:
    """A prompt View's insert state. ESC leaves for normal state; typing
    inserts (the Keymap's default), so ``evil.escape_keys`` don't apply."""
    t = _prompt_common()
    t.update({
        "ESC": evil_normal, "C-[": evil_normal,
        "DEL": delete.with_args(unit=Unit.CHAR, count=-1),
        "<delete>": delete.with_args(unit=Unit.CHAR),
        "C-w": delete.with_args(unit=Unit.WORD_START, count=-1),
        "C-u": evil_to_indent_delete,
        "C-r": evil_register_insert,
        "<left>": move.with_args(unit=Unit.COLUMN, count=-1), "<right>": move.with_args(unit=Unit.COLUMN, count=1),
        "<home>": move.with_args(unit=Unit.LINE_START), "<end>": move.with_args(unit=Unit.LINE_END),
        "C-a": move.with_args(unit=Unit.LINE_START), "C-e": move.with_args(unit=Unit.LINE_END),
        "C-o": ignore, "C-t": ignore, "C-d": ignore, "C-z": ignore,
    })
    return t


def prompt_normal() -> Table:
    """A prompt View's normal state, over the usual normal-state Keymaps:
    ESC or ``q`` cancels, ``j``/``k`` and ``gg``/``G`` move the selection,
    RET accepts; other motions and operators edit the input."""
    t = _prompt_common()
    t.update({
        "ESC": prompt_cancel, "C-[": prompt_cancel, "q": prompt_cancel,
        "j": prompt_next, "k": prompt_previous,
        "g g": prompt_select.with_args(index=0), "G": prompt_select.with_args(index=-1),
    })
    for keys in PROMPT_BLOCKED:
        t[keys] = ignore
    return t


MOUSE_NORMAL: Table = {
    "<mouse-1>": evil__mouse.with_args(action="click"),
    "<mouse-1-drag>": evil__mouse.with_args(action="drag"),
    "<double-mouse-1>": evil__mouse.with_args(action="word"),
    "<triple-mouse-1>": evil__mouse.with_args(action="line"),
    "<wheel-up>": evil__mouse.with_args(action="wheel-up"),
    "<wheel-down>": evil__mouse.with_args(action="wheel-down"),
}
MOUSE_INSERT: Table = MOUSE_NORMAL
