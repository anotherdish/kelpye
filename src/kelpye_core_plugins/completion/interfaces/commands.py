"""The completion Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("completion", label="complete")
def completion() -> None:
    """Ask for completions at the cursor now."""


@abstract_command("completion-select", label="select completion")
def completion_select(delta: int = 1) -> None:
    """Move the completion popup's selection by ``delta`` rows, wrapping."""


@abstract_command("completion-accept", label="accept completion")
def completion_accept() -> None:
    """Insert the selected completion."""


@abstract_command("completion-enter", label="accept completion or enter")
def completion_enter() -> None:
    """Insert the selected completion; when it is typed in full already, close the popup and do what the
    key pressed does without it."""


@abstract_command("completion-close", label="dismiss completion")
def completion_close() -> None:
    """Close the completion popup."""
