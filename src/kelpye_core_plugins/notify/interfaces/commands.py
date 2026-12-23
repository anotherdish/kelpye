"""The notify Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye_core_plugins.notify.interfaces import TOASTS


@abstract_command("notify--click", label="open clicked notification", applies_to=TOASTS, internal=True)
def notify__click() -> None:
    """Open the clicked toast's notification in full, acknowledging it."""
