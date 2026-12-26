"""The annotations Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye_core_plugins.annotations.interfaces import WALKTHROUGH


@abstract_command("annotations-show", label="show annotation")
def annotations_show() -> None:
    """Show the annotation at point in a popup; again, go into the popup."""


@abstract_command("annotations-next", label="next annotation")
def annotations_next(count: int = 1) -> None:
    """Go to the next annotation in this Buffer, wrapping around, and show it."""


@abstract_command("annotations-previous", label="previous annotation")
def annotations_previous(count: int = 1) -> None:
    """Go to the previous annotation in this Buffer, wrapping around, and show it."""


@abstract_command("annotations-ask", label="ask about annotation")
def annotations_ask(question: str | None = None) -> None:
    """Ask the assistant a follow-up about the annotation at point, or the
    one in this popup (RET on a ``?`` line asks that question)."""


@abstract_command("annotations-toggle", label="toggle annotations")
def annotations_toggle(origin: str | None = None) -> None:
    """Hide or show one Origin's annotations, or everyone's."""


@abstract_command("annotations-clear", label="clear annotations")
def annotations_clear(origin: str | None = None) -> None:
    """Remove one Origin's annotations, or everyone's (a live Walkthrough's steps stay)."""


@abstract_command("annotations-popup-close", label="close annotation")
def annotations_popup_close() -> None:
    """Close this Client's annotation popup."""


@abstract_command("annotations-walkthrough-next", label="next step", during=WALKTHROUGH)
def annotations_walkthrough_next(count: int = 1) -> None:
    """Show the Walkthrough's next step."""


@abstract_command("annotations-walkthrough-previous", label="previous step", during=WALKTHROUGH)
def annotations_walkthrough_previous(count: int = 1) -> None:
    """Show the Walkthrough's previous step."""


@abstract_command("annotations-walkthrough-goto", label="go to step", during=WALKTHROUGH)
def annotations_walkthrough_goto(step: int | None = None) -> None:
    """Show step ``step``; without it, the step on the outline line at point
    or clicked."""


@abstract_command("annotations-walkthrough-outline-show", label="walkthrough outline", during=WALKTHROUGH)
def annotations_walkthrough_outline_show() -> None:
    """Show the Walkthrough's outline, or go to it."""


@abstract_command("annotations-walkthrough-ask", label="ask about step", during=WALKTHROUGH)
def annotations_walkthrough_ask(question: str | None = None) -> None:
    """Ask the assistant a follow-up about the current step."""


@abstract_command("annotations-walkthrough-stop", label="stop walkthrough", during=WALKTHROUGH)
def annotations_walkthrough_stop() -> None:
    """End the Walkthrough: its outline and steps go."""


@abstract_command("annotations-walkthrough-save", label="save walkthrough", during=WALKTHROUGH,
                  consequence="Write the Walkthrough to .kelpye/walkthroughs in the Workspace")
def annotations_walkthrough_save(name: str = ASKED) -> str:
    """Save the Walkthrough as ``<Current Workspace>/.kelpye/walkthroughs/<name>.json``,
    with its JSON Schema beside it. Returns the file's path."""
    ...


@abstract_command("annotations-walkthrough-load", label="load walkthrough",
                  consequence="Read a saved Walkthrough file and replay it")
def annotations_walkthrough_load(path: str = ASKED) -> str:
    """Replay a saved Walkthrough: by name from ``.kelpye/walkthroughs``, or
    a path. Steps that no longer resolve are marked stale. Returns its id."""
    ...
