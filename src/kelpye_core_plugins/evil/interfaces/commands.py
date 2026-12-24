"""The evil Plugin's Command declarations."""

from __future__ import annotations

from typing import Literal

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("evil-state-set", label="set state")
def evil_state_set(state: str) -> None:
    """Put the View in one of evil's states: normal, insert, visual, operator-pending or emacs."""


@abstract_command("evil-normal", label="normal state")
def evil_normal() -> None:
    """Leave insert state (ESC): repeat the insert for its count and step left."""


@abstract_command("evil--normal-escape", label="keep primary cursor", internal=True)
def evil__normal_escape() -> None:
    """ESC in normal state: keep only the primary cursor."""


@abstract_command("evil-argument-digit", label="count")
def evil_argument_digit(digit: int) -> None:
    """Add a digit to the pending count; 0 with no count moves to the line's start."""


@abstract_command("evil-register-use", label="use register")
def evil_register_use(name: str | None = None) -> None:
    """Name the register for the next command (vim's ``"``)."""


@abstract_command("evil-move", label="motion")
def evil_move(motion: str, count: int | None = None, char: str | None = None, extend: bool = False) -> None:
    """Move every cursor by a vim motion (``word``, ``line-end``, ``find`` ...); in visual state, extend."""


@abstract_command("evil-operator-start", label="operator")
def evil_operator_start(operator: str, count: int | None = None, register: str | None = None) -> None:
    """Wait for a motion or text object for ``operator`` (d, c, y ...); in visual state, apply it to the
    selection."""


@abstract_command("evil-operator-apply", label="operator")
def evil_operator_apply(operator: str | None = None, motion: str | None = None, object: str | None = None,
                        inner: bool = False, char: str | None = None, count: int | None = None,
                        operator_count: int | None = None, register: str | None = None) -> None:
    """Apply ``operator`` over a ``motion`` (or ``line``, ``selection``) or a text ``object``,
    at every Selection, as one change."""


@abstract_command("evil-visual", label="visual")
def evil_visual(kind: Literal["char", "line"] = "char") -> None:
    """Start visual state (``v``/``V``); the same key again leaves it, the other switches kind."""


@abstract_command("evil-visual-restore", label="reselect visual")
def evil_visual_restore() -> None:
    """Select the last visual Selections of this Buffer again (``gv``)."""


@abstract_command("evil-visual-exchange", label="swap selection ends")
def evil_visual_exchange() -> None:
    """Swap each visual Selection's ends (``o``)."""


@abstract_command("evil-visual-object-select", label="text object")
def evil_visual_object_select(object: str, inner: bool = False, count: int | None = None,
                              char: str | None = None) -> None:
    """Select a text object around each Selection (``viw``, ``va(`` ...)."""


@abstract_command("evil-visual-insert", label="insert at selection")
def evil_visual_insert(at: Literal["start", "end"]) -> None:
    """Insert at the start or end of each visual Selection (``I``/``A``)."""


@abstract_command("evil-insert", label="insert")
def evil_insert(at: Literal["here", "after", "indent", "line-end", "line-start", "last-insert"] = "here",
                count: int | None = None) -> None:
    """Enter insert state at a place relative to each cursor (``i a I A gI gi``)."""


@abstract_command("evil-line-open", label="open line")
def evil_line_open(above: bool = False, count: int | None = None) -> None:
    """Open a line below (``o``) or above (``O``) and insert there."""


@abstract_command("evil-normal-once", label="one normal command")
def evil_normal_once() -> None:
    """Run one normal-state command, then return to insert state (``C-o``)."""


@abstract_command("evil-register-insert", label="insert register")
def evil_register_insert(name: str | None = None) -> None:
    """Insert a register's text at every cursor (``C-r``)."""


@abstract_command("evil-to-indent-delete", label="delete to indent")
def evil_to_indent_delete() -> None:
    """Delete back to the line's first non-blank, or to its start (``C-u`` in insert)."""


@abstract_command("evil-char-replace", label="replace char")
def evil_char_replace(char: str | None = None, count: int | None = None) -> None:
    """Replace ``count`` characters under each cursor with ``char`` (``r``)."""


@abstract_command("evil-char-case-toggle", label="toggle case")
def evil_char_case_toggle(count: int | None = None) -> None:
    """Toggle the case of ``count`` characters and move past them (``~``)."""


@abstract_command("evil-lines-join", label="join lines")
def evil_lines_join(spaces: bool = True, count: int | None = None) -> None:
    """Join lines (``J``, ``gJ``)."""


@abstract_command("evil-paste", label="paste")
def evil_paste(after: bool = True, count: int | None = None, register: str | None = None) -> None:
    """Paste a register after (``p``) or before (``P``) each cursor, or over a visual Selection."""


@abstract_command("evil-repeat", label="repeat")
def evil_repeat(count: int | None = None) -> None:
    """Repeat the last change made by this actor (``.``), with a new count if given."""


@abstract_command("evil-undo-boundary-set", label="undo boundary")
def evil_undo_boundary_set() -> None:
    """Start a new undo step inside the current insert session (vim's ``C-g u``)."""


@abstract_command("evil-mark-set", label="set mark")
def evil_mark_set(name: str | None = None) -> None:
    """Set mark ``name`` (a-z in this Buffer, A-Z across Buffers) at the cursor (``m``)."""


@abstract_command("evil-marks-list", label="list marks")
def evil_marks_list() -> dict[str, list[int]]:
    """This Buffer's marks and the global marks set in it, as [line, col] (0-based)."""
    ...


@abstract_command("evil-jump", label="jump list")
def evil_jump(steps: int = -1) -> None:
    """Move through this View's jump list (``C-o`` back, ``TAB`` forward)."""


@abstract_command("evil-line-cut", label="kill line")
def evil_line_cut() -> None:
    """Delete to the end of the line, or the line break at its end, into the unnamed register (Emacs C-k)."""


@abstract_command("evil-anchor-set", label="set anchor")
def evil_anchor_set() -> None:
    """Start a Selection at each cursor (Emacs C-SPC); motions with extend grow it."""


@abstract_command("evil-region-cut", label="kill region")
def evil_region_cut(keep: bool = False) -> None:
    """Copy (``keep``) or cut each Selection into the unnamed register (Emacs M-w, C-w)."""


@abstract_command("evil--mouse", label="mouse", internal=True)
def evil__mouse(action: Literal["click", "drag", "word", "line", "wheel-up", "wheel-down"]) -> None:
    """Mouse input in evil's states: click moves the cursor, drag and double/triple click select."""


@abstract_command("evil-ex", label="ex command")
def evil_ex(line: str | None = None, range: str | None = None) -> None:
    """Run an ex command line (``:``), e.g. ``%s/foo/bar/g``, ``w``, ``q!`` or any command name."""


@abstract_command("evil-macro-toggle", label="record macro")
def evil_macro_toggle(register: str | None = None) -> None:
    """Start recording typed keys into a register (``q``), or stop (``q`` again)."""


@abstract_command("evil-macro-execute", label="run macro")
def evil_macro_execute(register: str | None = None, count: int | None = None, confirm: bool = False) -> None:
    """Replay the keys in a register (``@a``; ``@@`` repeats, ``@:`` reruns the last ex line)."""


@abstract_command("evil-search", label="search")
def evil_search(pattern: str | None = None, backward: bool = False, count: int | None = None) -> None:
    """Search forward (``/``) or backward (``?``) for a Python regular expression."""


@abstract_command("evil-selection-search", label="search selection")
def evil_selection_search(backward: bool = False) -> None:
    """Search for the selected text (``*``/``#`` in visual state)."""


@abstract_command("evil-search-clear", label="clear search")
def evil_search_clear() -> None:
    """Clear search highlights (``:noh``)."""
