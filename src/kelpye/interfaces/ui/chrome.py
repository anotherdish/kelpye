"""View chrome: the space around and between Views, and the Outline a Client
draws on each one. The core owns the vocabulary (the ``ui.view.*``
Settings and ``view-border*`` faces in ``core_settings.py``); Plugins such
as ``prettyview`` only set values. ``describe-setting`` explains any
value, Provenance included.

Units. Layout stays in Cells: gap, margin and padding are whole Cells and
the core reserves them. Outline width and radius are logical pixels, which
the core passes through and the Client paints; they never change a Cell.

Geometry (per Client, from ``Layout``):

- ``ui.view.margin`` insets the Container tree from the window's edges.
- ``ui.view.gap`` is owned by the split, not its children: between each
  pair of neighbours a SPLIT_H Container leaves ``columns`` and a SPLIT_V
  one ``rows``. Gap and margin cells belong to no View and show
  ``Frame.backdrop``; a click there does nothing. While
  ``ui.view.border`` resolved at GLOBAL is 0, a SPLIT_H gap's first
  column draws ``SEPARATOR`` as today; one View's own border never
  removes it. So the defaults lay out exactly as before chrome.
- Tab and title rows of TABBED and STACKED Containers sit in the
  Container's slot, outside their children's chrome.
- ``ui.view.padding`` insets a View's text area (gutter, Lines, Embeds)
  from what its header rows and mode line leave of its area: header rows
  stay at the area's top and the mode line at its bottom, at the area's
  full width, with the padding between them and the text. It shrinks as
  needed so the text area keeps at least one column and one row. A
  Floating View draws its header rows as its own Lines, so its text area
  starts at its first header row (still inside the padding). A Floating View's content-sized area grows by twice its padding
  before it is clamped to the window.
- A mouse event in a View's padding goes to that View as on its text:
  ``MouseTarget.region`` is TEXT, ``row``/``col`` stay relative to the
  area, and ``pos`` is that of the nearest text cell.
- The Echo Area has no chrome.

Chrome applies to tree Views and Floating Views whose ``ui.view.chrome``
is on. A View with it off has no padding, Outline or rounding.

Outline. A View with chrome and ``ui.view.border > 0`` gets an Outline of
that width and ``ui.view.radius``, in ``view-border-active`` for the
active View and ``view-border`` otherwise, both resolved at the View.

Agent floor. A View with a sub-owner (an Agent Session or other child
Owner opened it, made its Buffer or its Embed: the same Owners whose
labels the View shows) always gets an Outline, whatever any Setting
says, ``ui.view.chrome`` included:

- its width is ``max(ui.view.border, 1)``;
- its colour is ``view-border-agent`` resolved at GLOBAL; if that fg
  would equal the View's base bg, the face's declared default is used;
- this beats focus: an agent's active View shows focus through its mode
  line and cursor.

The Owner Label row or mode-line prefix stays as well, so a Client that
draws no Outline still labels the View.

The agent exception. Agent Sessions never change the Configuration
(``ConfigurationRefused``), with one exception, checked in one place
(the Configuration layer's write check): a write is allowed when its
actor is an Agent Session (or acts for one) and

- the Setting is in ``AGENT_SETTINGS``, and
- the Scope is a View's own Scope, and
- that View's sub-owners include the acting session's Owner or one of
  its descendants (by Owner identity, not label text).

Such values are owned by the session's Owner, so they go when the session
ends or the View closes, and Provenance names the session. The set only
grows by editing ``AGENT_SETTINGS``. ``agent-python-eval`` meets the same
check, so it is no wider.

Command (a Permission named by its command name, ``runtime/agent_permissions.py``):

``set-view-chrome(padding_columns=None, padding_rows=None, border=None,
radius=None, clear=False)`` sets ``AGENT_SETTINGS`` at the target View's
own Scope (``ctx.view``); every argument is a scalar, so agents see them
all. None leaves a value as it is (one padding half alone keeps the
other's value resolved at the View), ``clear`` first removes the values this
writer set there. Run by an Agent Session, it writes as that session
under the exception above (PermissionDenied for a View it doesn't own).
Run by the user, it writes as the ``user`` Owner, so the values outrank
an agent's and last until the View closes or the next load. Its default
policy is "allow" (``system-init.py``): cosmetic, its own Views only, and
the agent floor holds whatever it sets.
"""

from __future__ import annotations

from typing import Any

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.settings import Setting

SET_VIEW_CHROME = "set-view-chrome"

AGENT_SETTINGS: frozenset[Setting[Any]] = frozenset({cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS})
"""The only Settings an Agent Session may set, and only at its own Views' Scopes."""

SEPARATOR = "│"
"""Drawn in a SPLIT_H gap's first column while ``ui.view.border`` is 0 at GLOBAL."""
