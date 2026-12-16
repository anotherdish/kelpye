"""The bundled ``bufferline`` Plugin's contract: a row of tabs, one per
listed Buffer, across the top of every Client's Layout.

The strip. The tabs are the listed Buffers that pass ``bufferline.filter``,
in an order the Plugin keeps (in memory, one order for every Client):

- A new Buffer goes at the end (``bufferline.insert = "end"``), or right
  after the active tab of the most recently active Client
  (``"after-current"``; at the end when there is none). Buffers open
  before the Plugin is enabled come first, least recently shown first.
- Showing a Buffer never reorders (unlike ``Buffers.all()``, which is most
  recently shown first); only ``bufferline-move-left`` / ``-right`` do.
- A closed Buffer's tab goes. Unlisted Buffers never have one.
- ``bufferline.filter`` is applied at each draw and lookup; a filter that
  raises keeps the tab and its error is reported once.

``ordinal`` is a tab's 1-based place in the strip. Relative to one Client, a
tab is ``active`` when its Buffer is shown in that Client's active View (the
most recently active tree View while a Floating View or the prompt is
active), ``visible`` when shown in another of its tree Views, else
``hidden``.

The bar. Each Client gets one View at the top edge of its tree
(``Layout.open(beside=None, side=UP, size=Cells(1), focus=False)``), showing
the unlisted ``BUFFERLINE`` Buffer ``*bufferline*``. Its row is drawn by a
View decorator each Frame; the Buffer's text stays empty. The Plugin sets
``ui.focusable = False`` and ``ui.dedicated = True`` at that View's own
Scope (``api.at(view)``), and ``ui.show_mode_line = False`` at
``BUFFERLINE``, where the user may restyle or rebind it. So focus never
moves to it, ``close-other-views`` leaves it, and the bar has no gutter
and no mode line. It is opened for each attached Client on enable and on
``ClientAttached`` for later ones, and closed on disable.

The bar is kept in step, not opened once: after anything that could
change it, each Client's Layout has exactly one ``BUFFERLINE`` View while
that Client's ``shown`` flag (``bufferline-toggle``) is True and the strip
isn't auto-hidden (``bufferline.auto_hide`` with at most one tab after the
filter), and none otherwise. ``shown`` is per Client and not
Configuration: it starts True for each Client on every load, and any
actor, an Agent Session included, may flip it.

Drawing. Each tab is `` {ordinal} {name} `` (the Buffer's unique name,
sanitized like titles: control and bidi characters are never drawn) with `` ●`` before the closing
space when its Buffer is ``modified``, drawn in ``bufferline-active``,
``bufferline-visible`` or ``bufferline-hidden`` (resolved at the bar View).
Only whole tabs are drawn. When they don't fit, the strip scrolls so the
active tab is whole on screen, and ``‹ N `` at the left / `` M ›`` at the
right count the tabs left out on each side, in ``bufferline-hidden``.
While ``bufferline-pick`` waits, the drawn tabs' ordinals are replaced by
letters, ``PICK_LETTERS`` in order from the leftmost drawn tab.

Commands. Each acts on the run's target View (``ctx.view``) and its
Buffer's place in the strip; a Buffer with no tab (unlisted, filtered out)
counts as before the first tab.

- ``next-buffer`` / ``previous-buffer`` (``NEXT`` / ``PREVIOUS``): the
  Plugin registers both, shadowing editing's by-name cycling while it is
  enabled (``CommandSpec.shadows``), so every key and ex command bound to
  them (``:bn``, ``SPC b n``) follows the strip. Same parameters as
  editing's. Show the next / previous tab, wrapping. The Plugin requires
  ``editing``, so editing can't be reloaded over the shadow.
- ``bufferline-goto(n)``: show tab ``n`` (asked for when not given);
  ValueError past the last.
- ``bufferline-move-left`` / ``-right``: swap the View's tab with its
  neighbour; nothing at the edge.
- ``bufferline-pick``: draw letter hints and read one key
  (``Keyboard.read_key``; C-g cancels, and a key that is no hint changes
  nothing); show that tab. Interactive only (``Unattended`` in an
  unattended run): agents use ``bufferline-goto``.
- ``bufferline-close-others`` / ``-left`` / ``-right(force=False)``: close
  every other tab's Buffer / those left / right of the View's. Each Buffer
  with ``Buffers.close_reasons`` is asked about first, like ``kill-buffer``,
  in strip order; "no" keeps that one and the rest still close. ``force``
  skips asking.
- ``bufferline-toggle(show=None)``: flip the target View's Client's
  ``shown``, or set it.
- ``bufferline-click`` / ``bufferline-close-click``: for mouse keys on the
  bar (``applies_to=BUFFERLINE``, so unavailable anywhere else). Read
  ``ctx.mouse.col``: on a tab, show its Buffer in ``ctx.view`` (the active
  View, which keeps focus) / close it as above; on ``‹ N`` / ``M ›``, show
  the nearest tab left out on that side; elsewhere nothing. ValueError
  without a mouse key.

Keys. The Plugin binds ``BAR_KEYS`` at ``BUFFERLINE``: every mouse key, so
nothing else acts on the bar. ``BINDINGS`` are the global and leader keys
``system-init.py`` binds in evil's normal and visual states.

Agent Tool ``agent-bufferline-list`` (read-only, targets a Client): the strip
as JSON ``{"tabs": [Tab...], "shown": bool}`` (``shown``: the target
Client's flag, False with no Client), tabs in order, each
``{"id", "name", "ordinal", "modified", "state"}`` with ``state`` relative
to the target Client (every tab ``hidden`` with no Client attached).

Every Command and the Agent Tool are configured only through
``agent.permissions``; the Plugin adds no rules of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.style import Style

PLUGIN = "bufferline"
BUFFERLINE = BufferType("bufferline", "Buffer line", parent=SPECIAL,
                        doc="The row of tabs at the top of a Client's Layout; drawn, its text is empty.")

NEXT = "next-buffer"  # shadowed: the next tab, wrapping
PREVIOUS = "previous-buffer"  # shadowed: the previous tab, wrapping
GOTO = "bufferline-goto"  # (n: int, asked) 1-based ordinal
MOVE_LEFT = "bufferline-move-left"
MOVE_RIGHT = "bufferline-move-right"
PICK = "bufferline-pick"  # interactive: letter hints, then one key
CLOSE_OTHERS = "bufferline-close-others"  # (force: bool = False)
CLOSE_LEFT = "bufferline-close-left"  # (force: bool = False)
CLOSE_RIGHT = "bufferline-close-right"  # (force: bool = False)
TOGGLE = "bufferline-toggle"  # (show: bool | None)
CLICK = "bufferline-click"  # applies_to BUFFERLINE
CLOSE_CLICK = "bufferline-close-click"  # applies_to BUFFERLINE; asks like CLOSE_OTHERS

AGENT_LIST = "agent-bufferline-list"

PICK_LETTERS = "asdfghjklqwertyuiopzxcvbnm"
"""Hint letters for the drawn tabs, left to right; tabs past the 26th drawn have none."""

_MOUSE = (*(f"<mouse-{b}{s}>" for b in (1, 2, 3) for s in ("", "-release", "-drag")),
          "<double-mouse-1>", "<triple-mouse-1>", "<wheel-up>", "<wheel-down>", "<wheel-left>", "<wheel-right>")

BAR_KEYS: Mapping[str, str] = {  # bound by the Plugin at BUFFERLINE, with no Key State
    **dict.fromkeys(_MOUSE, "ignore"),
    "<mouse-1>": CLICK,
    "<mouse-2>": CLOSE_CLICK,
}

BINDINGS: Mapping[str, str | tuple[str, Mapping[str, Any]]] = {  # system-init.py, evil's NORMAL and VISUAL
    **{f"M-{n}": (GOTO, {"n": n}) for n in range(1, 10)},
    "] b": NEXT,
    "[ b": PREVIOUS,
    "SPC b j": PICK,  # SPC b p stays previous-buffer
    "SPC b <": MOVE_LEFT,
    "SPC b >": MOVE_RIGHT,
    "SPC b o": CLOSE_OTHERS,
}

type Insert = Literal["end", "after-current"]
type TabState = Literal["active", "visible", "hidden"]
type Filter = Callable[[Buffer], bool]


@dataclass(frozen=True, slots=True)
class Tab:
    """One tab, as ``agent-bufferline-list`` returns it (see the module docstring)."""

    id: BufferId
    name: str
    ordinal: int
    modified: bool
    state: TabState


def _one_of(allowed: tuple[str, ...]) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}, not {value!r:.40}")
        return value

    return check


def _filter(value: Any) -> Filter | None:
    if value is not None and not callable(value):
        raise ValueError("a function of a Buffer returning bool, or None")
    return value


# The strip is one order shared by every Client, so its Settings are read
# globally: no directory file sets them.
SCOPE: Setting[Literal["global"]] = Setting(
    f"{PLUGIN}.scope", str, "global",
    "Which Buffers share one strip: global (every Client the same). Only global for now.",
    read_at="global", validate=_one_of(("global",)))
INSERT: Setting[Insert] = Setting(
    f"{PLUGIN}.insert", str, "end",
    "Where a new Buffer's tab goes: end, or after-current (right after the active tab).",
    read_at="global", validate=_one_of(("end", "after-current")))
FILTER: Setting[Filter | None] = Setting(
    f"{PLUGIN}.filter", object, None,
    "Which listed Buffers get a tab: a function of a Buffer returning bool. None: every listed Buffer.",
    read_at="global", code_only=True, validate=_filter)
AUTO_HIDE: Setting[bool] = Setting(
    f"{PLUGIN}.auto_hide", bool, False,
    "Hide the bar while the strip has at most one tab.",
    read_at="global")

SETTINGS = (SCOPE, INSERT, FILTER, AUTO_HIDE)

# Faces follow the default policy: an untrusted Workspace can't restyle them.
FACE_ACTIVE = face("bufferline-active", Style(inherit=("tab-active",)), "The active tab.")
FACE_VISIBLE = face("bufferline-visible", Style(inherit=("tab",), bold=True),
                    "Tabs of Buffers shown in another View of the Client.")
FACE_HIDDEN = face("bufferline-hidden", Style(inherit=("tab",)),
                   "Other tabs, and the counts of tabs that don't fit.")

FACES = (FACE_ACTIVE, FACE_VISIBLE, FACE_HIDDEN)
