"""The bufferline Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye.interfaces.ui.view import Direction
from kelpye_core_plugins.bufferline.interfaces import BUFFERLINE


@abstract_command("bufferline-goto", label="go to tab")
def bufferline_goto(n: int = ASKED) -> None:
    """Show tab ``n`` (1-based)."""


@abstract_command("bufferline-move", label="move tab")
def bufferline_move(direction: Direction) -> None:
    """Swap this View's tab with its neighbour in ``direction`` (left or right)."""


@abstract_command("bufferline-pick", label="pick tab")
def bufferline_pick() -> None:
    """Letter the drawn tabs, then show the one whose letter is typed (C-g cancels)."""


@abstract_command("bufferline-others-close", label="close other tabs")
def bufferline_others_close(force: bool = False) -> None:
    """Close every other tab's Buffer, asking about each with unsaved changes or a running job unless ``force``."""


@abstract_command("bufferline-left-close", label="close tabs to the left")
def bufferline_left_close(force: bool = False) -> None:
    """Close the Buffers of the tabs left of this View's, asking like close-others."""


@abstract_command("bufferline-right-close", label="close tabs to the right")
def bufferline_right_close(force: bool = False) -> None:
    """Close the Buffers of the tabs right of this View's, asking like close-others."""


@abstract_command("bufferline-toggle", label="toggle bufferline")
def bufferline_toggle(show: bool | None = None) -> None:
    """Hide or show this Client's bufferline (``show``: set it instead). Not saved."""


@abstract_command("bufferline--click", label="show clicked tab", applies_to=BUFFERLINE, internal=True)
def bufferline__click() -> None:
    """Show the clicked tab's Buffer in the active View; on an overflow count, the nearest tab left out."""


@abstract_command("bufferline--close-click", label="close clicked tab", applies_to=BUFFERLINE, internal=True)
def bufferline__close_click() -> None:
    """Close the clicked tab's Buffer, asking like close-others."""
