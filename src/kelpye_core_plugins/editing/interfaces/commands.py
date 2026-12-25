"""The editing Plugin's Command declarations."""

from __future__ import annotations

from typing import Literal

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye.interfaces.text.text import Range, TextEdit
from kelpye.interfaces.ui.view import Axis, Direction, Region
from kelpye_core_plugins.editing.interfaces import TextObject, Unit


@abstract_command("buffer-next", label="next buffer")
def buffer_next() -> None:
    """Show the next Buffer, wrapping: by name, or in tab order with bufferline."""


@abstract_command("buffer-previous", label="previous buffer")
def buffer_previous() -> None:
    """Show the previous Buffer, wrapping: by name, or in tab order with bufferline."""


@abstract_command("text-insert", label="insert text")
def text_insert(text: str | None = None) -> None:
    """Insert ``text`` (from a key: what it typed) at every cursor, replacing non-empty Selections."""


@abstract_command("clipboard-paste", label="paste", consequence="Put your clipboard's text in a Buffer")
def clipboard_paste() -> None:
    """Insert the system clipboard's text at every cursor, replacing non-empty Selections."""


@abstract_command("newline-insert", label="newline")
def newline_insert(indent: bool = True) -> None:
    """Break the line at every cursor, copying the line's indentation."""


@abstract_command("indent-insert", label="insert tab")
def indent_insert() -> None:
    """Insert one indentation unit (``editing.indent_unit``) at every cursor."""


@abstract_command("line-open", label="open line")
def line_open(above: bool = False, count: int | None = None) -> None:
    """Open ``count`` new lines below (or above) each cursor's line, indented like it."""


@abstract_command("delete", label="delete")
def delete(unit: Unit, count: int | None = None) -> None:
    """Delete each non-empty Selection, or from each cursor ``count`` ``unit``s on."""


@abstract_command("range-delete", label="delete range")
def range_delete(ranges: list[Range] | None = None) -> None:
    """Delete ``ranges`` (default: the Selections), in one batch."""


@abstract_command("range-replace", label="replace range")
def range_replace(range: Range, text: str) -> None:
    """Replace ``range`` with ``text``."""


@abstract_command("edits-apply", label="apply edits")
def edits_apply(edits: list[TextEdit]) -> None:
    """Apply ``edits`` as one batch (ranges refer to the text before it)."""


@abstract_command("case-change", label="change case")
def case_change(mode: Literal["upper", "lower", "toggle"], ranges: list[Range] | None = None) -> None:
    """Upper-case, lower-case or toggle the case of ``ranges`` (default: the Selections)."""


@abstract_command("lines-shift", label="shift lines")
def lines_shift(by: int, ranges: list[Range] | None = None) -> None:
    """Indent (``by`` > 0) or dedent the lines each range touches by ``by`` indentation units."""


@abstract_command("lines-join", label="join lines")
def lines_join(count: int | None = None, spaces: bool = True) -> None:
    """Join each cursor's line with the ``count`` - 1 lines below it (at least one), vim J/gJ."""


@abstract_command("chars-transpose", label="transpose chars")
def chars_transpose() -> None:
    """Swap the characters around each cursor (Emacs C-t)."""


@abstract_command("move", label="move")
def move(unit: Unit, count: int | None = None, char: str | None = None, extend: bool = False) -> None:
    """Move each cursor ``count`` ``unit``s; with ``extend``, keep each Selection's anchor."""


@abstract_command("object-select", label="select object")
def object_select(object: TextObject, inner: bool = False, count: int | None = None, char: str | None = None) -> None:
    """Select the text object around each cursor."""


@abstract_command("ranges-select", label="select ranges")
def ranges_select(ranges: list[Range], primary: int = 0) -> None:
    """Make ``ranges`` the Selections, each with its head at its end."""


@abstract_command("buffer-select", label="select all")
def buffer_select() -> None:
    """Select the whole Buffer."""


@abstract_command("selections-collapse", label="collapse selections")
def selections_collapse() -> None:
    """Keep one cursor, at the primary Selection's head."""


@abstract_command("line-goto", label="go to line")
def line_goto(line: int = ASKED) -> None:
    """Move to the first non-blank of ``line`` (1-based, clamped)."""


@abstract_command("scroll", label="scroll")
def scroll(rows: int) -> None:
    """Scroll ``rows`` rows (negative: up); cursors move only to stay visible."""


@abstract_command("pointer-scroll", label="scroll under pointer")
def pointer_scroll(rows: int) -> None:
    """Scroll the View under the mouse (from another key, the current one) ``rows`` rows (negative: up),
    leaving its cursors where they are, even off screen."""


@abstract_command("page-scroll", label="scroll page")
def page_scroll(halves: int = 2) -> None:
    """Scroll by ``halves`` half screens (vim C-f/C-b are ±2, C-d/C-u ±1), moving the cursors with the page."""


@abstract_command("recenter", label="recenter")
def recenter(where: Literal["top", "center", "bottom"] = "center") -> None:
    """Scroll so the cursor's row is at the top, center or bottom of the View."""


@abstract_command("undo", label="undo")
def undo(count: int | None = None) -> None:
    """Undo ``count`` steps."""


@abstract_command("redo", label="redo")
def redo(count: int | None = None) -> None:
    """Redo ``count`` steps."""


@abstract_command("undo-travel", label="undo history travel")
def undo_travel(steps: int) -> None:
    """Move ``steps`` states through the whole Undo Tree in the order they were made (vim g-/g+)."""


@abstract_command("file-open", label="find file")
def file_open(path: str = ASKED) -> None:
    """Open ``path`` (relative to the Buffer's directory, on the same Host) in this View; a file lying in
    no Workspace adopts the Current one."""


@abstract_command("buffer-save", label="save buffer")
def buffer_save(force: bool = False) -> None:
    """Save the Buffer to its file; ``force`` overwrites a file changed on disk."""


@abstract_command("buffer-write", label="write file as")
def buffer_write(path: str = ASKED, force: bool = False) -> None:
    """Save the Buffer under ``path``, which it then shows."""


@abstract_command("buffers-save", label="save all buffers")
def buffers_save() -> None:
    """Save every modified Buffer that has a file."""


@abstract_command("buffer-revert", label="revert buffer")
def buffer_revert() -> None:
    """Reload the Buffer from its file, as one undoable step."""


@abstract_command("buffer-switch", label="switch buffer")
def buffer_switch(name: str = ASKED) -> None:
    """Show the Buffer named ``name`` in this View (from a dock, see ``show_in``)."""


@abstract_command("buffer-kill", label="kill buffer")
def buffer_kill(name: str | None = None, force: bool = False) -> None:
    """Close the Buffer ``name`` (default: this View's), first asking with
    its close reasons (unsaved changes, a running job) unless ``force``."""


@abstract_command("view-split", label="split view")
def view_split(side: Direction = Direction.RIGHT) -> None:
    """Split this View, showing the same Buffer on ``side``."""


@abstract_command("view-close", label="close view")
def view_close() -> None:
    """Close this View."""


@abstract_command("view-others-close", label="close other views")
def view_others_close() -> None:
    """Close every other View in this View's Region (main or a dock), except dedicated ones
    (``ui.dedicated``), such as a tab bar."""


@abstract_command("view-zoom-toggle", label="toggle zoom view")
def view_zoom_toggle(count: int | None = None) -> None:
    """Unzoom this View's Containers, or if none is zoomed, show only this View (and dedicated ones,
    such as a tab bar) in its ``count`` nearest Containers, or all of them."""


@abstract_command("view-focus", label="focus view")
def view_focus(direction: Direction) -> None:
    """Focus the View in ``direction``."""


@abstract_command("view-move", label="move view")
def view_move(direction: Direction) -> None:
    """Move this View one step in ``direction``."""


@abstract_command("view-resize", label="resize view")
def view_resize(axis: Axis, by: int = 1, to: float | None = None, count: int | None = None) -> None:
    """Grow this View by ``by`` times ``count`` Cells along ``axis`` (shrink when negative), or with
    ``to`` make it that fraction (between 0 and 1) of its split's flexible space."""


@abstract_command("view-balance", label="balance views")
def view_balance() -> None:
    """Give the flexible Views of every split an equal share."""


@abstract_command("view-region-move", label="move view to region")
def view_region_move(region: Region = ASKED) -> None:
    """Move this View to ``region``: main, or the left, right or bottom dock."""


@abstract_command("dock-toggle", label="toggle dock")
def dock_toggle(region: Region = ASKED) -> None:
    """Hide the dock at ``region`` (left, right or bottom), or show it again. Without ``region``,
    hide the dock holding this View; outside a dock, ask which."""


@abstract_command("dock-focus", label="focus dock")
def dock_focus(region: Region = ASKED) -> None:
    """Focus the most recently active View of the dock at ``region``, showing it if hidden."""


@abstract_command("argument-digit", label="digit argument")
def argument_digit(digit: int) -> None:
    """Add ``digit`` to the count for the next command (Emacs M-0..M-9)."""


@abstract_command("argument-negative", label="negative argument")
def argument_negative() -> None:
    """Make the next command's count negative (Emacs M--)."""


@abstract_command("argument-universal", label="universal argument")
def argument_universal() -> None:
    """C-u: multiply the next command's count by four."""


@abstract_command("prompt-accept", label="accept")
def prompt_accept() -> None:
    """Accept the prompt's selected candidate, or its input, remembering it for C-p."""


@abstract_command("prompt-cancel", label="cancel")
def prompt_cancel() -> None:
    """Cancel the prompt."""


@abstract_command("prompt-history-previous", label="previous history")
def prompt_history_previous() -> None:
    """Put the previous input of this kind of prompt in the prompt."""


@abstract_command("prompt-history-next", label="next history")
def prompt_history_next() -> None:
    """Put the next input of this kind of prompt in the prompt."""


@abstract_command("prompt-next", label="next candidate")
def prompt_next(count: int | None = None) -> None:
    """Select the ``count``-th next candidate, or, with none, the next history entry."""


@abstract_command("prompt-previous", label="previous candidate")
def prompt_previous(count: int | None = None) -> None:
    """Select the ``count``-th previous candidate, or, with none, the previous history entry."""


@abstract_command("prompt-select", label="select candidate")
def prompt_select(index: int) -> None:
    """Select candidate ``index``, negative counting from the end (``gg``/``G``)."""


@abstract_command("prompt-mark-toggle", label="toggle mark")
def prompt_mark_toggle() -> None:
    """Mark the selected candidate of a prompt that accepts several, or unmark it."""


@abstract_command("ignore", label="ignore")
def ignore() -> None:
    """Do nothing. Bound to shadow keys where they don't belong, such as the leader in a prompt."""


@abstract_command("key-describe", label="describe key")
def key_describe(keys: str = ASKED) -> str:
    """Say what ``keys`` run in the current View and where that binding came from; with other bindings
    or tombstones of the keys, list them all top first: shadowed, hidden and hiding."""
    ...


@abstract_command("command-describe", label="describe command")
def command_describe(name: str = ASKED) -> str:
    """Show a command's documentation, keys, the Plugin that provides it, where it is declared and
    implemented, and every place that binds it."""
    ...


@abstract_command("setting-describe", label="describe setting")
def setting_describe(name: str = ASKED) -> str:
    """Show a Setting's value here and its stack, top first: who set each value, in which Scope, Layer and
    file:line, and what is shadowed; for a merged Setting, where each key came from and what was removed."""
    ...


@abstract_command("face-describe", label="describe face")
def face_describe(name: str = ASKED) -> str:
    """Show how a face looks in the current View and why: the faces it builds on, which face, owner and
    Layer set each field, the palette key behind each colour and who set it, and keys the palette lacks.
    For a core-only face (owner-label, view-border-agent) it says the face is the core's own: #rrggbb only,
    GLOBAL only, drawn over the built-in palette (ui/chrome.py)."""
    ...


@abstract_command("buffer-type-describe", label="describe buffer type")
def buffer_type_describe(name: str = ASKED) -> str:
    """Show a Buffer Type: what it is, its parents, who registered it, why the
    current Buffer has its type, and the keys and Settings set at it. A
    name no Plugin has registered shows what config set for it, waiting."""
    ...


@abstract_command("activities-show", label="describe activities")
def activities_show() -> str:
    """List the live Activity runs, newest first: who owns each, who began it and what caused that,
    then every registered Activity with the keys bound at its Scope, which apply while it runs."""
    ...


@abstract_command("activity-stop", label="end activity")
def activity_stop(run: str = ASKED) -> None:
    """End one live Activity run (``activities-show`` lists them), removing what it contributed."""
