"""The ``completion`` Plugin's contract: candidate lists under a prompt,
and completion in the text being typed.

Prompt: while a prompt offers candidates, a Floating View lists them under
it (``completion.show``), ranked by the fuzzy matcher set as
``prompt.rank``.

In a Buffer: the Plugin asks ``Completions`` (``lang/interfaces/requests.py``)
of every Provider at the Buffer and shows the merged answers in a popup.

- Automatically (``completion.auto``) only after the user's own typing
  (``text-insert`` whose source is ``"user"``) where the Buffer is editable
  (``Buffer.editable_at``), prompts aside: once the word before the cursor is ``completion.min_prefix``
  characters long, or right after a non-word, non-blank character (asked
  ``TriggerKind.TYPED`` with it). The ask waits ``completion.delay``
  seconds after the last key; a new key restarts the wait and cancels an
  ask in flight.
- ``AT_POINT`` asks at once (``TriggerKind.INVOKED``).
- While the popup is open, typing and deleting re-rank the items it has; it
  asks again only when an answer was ``incomplete``
  (``TriggerKind.INCOMPLETE``) or a non-word character starts something new.
- Items are ranked by a literal fuzzy match of their ``filter_text`` (else
  ``label``) against the text from their edit's start to the cursor. Each
  row shows the label, kind and ``[provider]``.
- It closes on a Key State change, focus moving away, the View showing
  another Buffer, the cursor leaving the word, C-g, ``DISMISS``, or no item
  matching.
- While it is open, the ``MENU`` Extension is attached to the View: its
  keys (``MenuConfig.keys``) beat every other Keymap there. With no popup
  those keys do what they otherwise do (TAB indents).
- Accepting replaces the text from the item's edit start (mapped through
  later edits) to the cursor with the edit's text, and applies its
  ``extra_edits``, in one Edit Group of the primary cursor's View, so an
  insert session's undo step and ``.`` include it. An item that has no
  ``extra_edits`` is first resolved (``ResolveCompletion``, briefly).
- With ``completion.documentation``, the selected item's documentation
  (resolved from its Provider) shows in a float beside the popup.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import C_G, parse_keys

PLUGIN = "completion"

AT_POINT = "completion"
SELECT = "completion-select"
ACCEPT = "completion-accept"
ENTER = "completion-enter"  # accept, or what the key does without the popup once the item is typed in full
DISMISS = "completion-close"
COMMANDS = (AT_POINT, SELECT, ACCEPT, ENTER, DISMISS)

MENU = "completion-menu"
"""The Extension attached to a View while its popup is open."""
POPUP = "*completion*"
DOCS = "*completion-doc*"
PROMPT_LIST = "*completions*"
MAX_ROWS = 10


def _at_least(low: float, kind: type) -> Any:
    def check(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, kind | int) or value < low:
            raise ValueError(f"must be a number of at least {low}")
        return kind(value)
    return check


SHOW: Setting[bool] = Setting(
    "completion.show", bool, True,
    "Whether the candidate list appears under a prompt. A Plugin that draws its own list, such as "
    "findandpick, sets it to False at the prompt View while it is up.",
    read_at="view", workspace="always")
AUTO: Setting[bool] = Setting(
    "completion.auto", bool, True, "Whether completion pops up by itself as you type.",
    read_at="buffer", workspace="always")
MIN_PREFIX: Setting[int] = Setting(
    "completion.min_prefix", int, 2, "How long the word before the cursor must be for completion to pop up.",
    read_at="buffer", workspace="always", validate=_at_least(1, int))
DELAY: Setting[float] = Setting(
    "completion.delay", float, 0.08, "Seconds after the last key before completion asks.",
    read_at="buffer", workspace="always", validate=_at_least(0, float))
DOCUMENTATION: Setting[bool] = Setting(
    "completion.documentation", bool, True, "Whether the selected item's documentation shows beside the popup.",
    read_at="view", workspace="always")
SETTINGS = (SHOW, AUTO, MIN_PREFIX, DELAY, DOCUMENTATION)


class MenuAction(StrEnum):
    NEXT = "next"
    PREVIOUS = "previous"
    ACCEPT = "accept"
    ENTER = "enter"  # accept, unless the item is already typed in full: then as if the popup weren't open
    DISMISS = "dismiss"


ACTION_COMMANDS: Mapping[MenuAction, tuple[str, Mapping[str, int]]] = MappingProxyType({
    MenuAction.NEXT: (SELECT, {"delta": 1}),
    MenuAction.PREVIOUS: (SELECT, {"delta": -1}),
    MenuAction.ACCEPT: (ACCEPT, {}),
    MenuAction.ENTER: (ENTER, {}),
    MenuAction.DISMISS: (DISMISS, {}),
})


def check_menu_keys(value: Any) -> Mapping[str, MenuAction]:
    """``{key: action}``, keys in ``parse_keys`` notation without C-g."""
    if not isinstance(value, Mapping):
        raise ValueError("keys must be a table of {key: action}")  # noqa: TRY004 (Setting validators raise ValueError)
    out: dict[str, MenuAction] = {}
    for keys, action in value.items():
        if not isinstance(keys, str) or C_G in parse_keys(keys):
            raise ValueError(f"bad key {keys!r:.40}")
        try:
            out[keys] = MenuAction(action)
        except ValueError:
            raise ValueError(f"bad action {action!r:.40}: one of {', '.join(MenuAction)}") from None
    return MappingProxyType(out)


DEFAULT_MENU_KEYS = check_menu_keys({
    "C-n": MenuAction.NEXT, "<down>": MenuAction.NEXT, "C-p": MenuAction.PREVIOUS, "<up>": MenuAction.PREVIOUS,
    "TAB": MenuAction.ACCEPT, "C-y": MenuAction.ACCEPT, "C-e": MenuAction.DISMISS,
})


@dataclass(frozen=True)
class MenuConfig:
    keys: Mapping[str, MenuAction] = field(default_factory=lambda: DEFAULT_MENU_KEYS, metadata={
        "validate": check_menu_keys,
        "doc": "Keys bound while the completion popup is open, {key: action}; actions: "
               + ", ".join(MenuAction) + ". RET and ESC are left to typing.",
    })


AGENT_PERMISSIONS: Mapping[str, Policy] = MappingProxyType(dict.fromkeys(COMMANDS, "allow"))

__all__ = [
    "ACCEPT",
    "ACTION_COMMANDS",
    "AGENT_PERMISSIONS",
    "AT_POINT",
    "AUTO",
    "COMMANDS",
    "DEFAULT_MENU_KEYS",
    "DELAY",
    "DISMISS",
    "DOCS",
    "DOCUMENTATION",
    "ENTER",
    "MAX_ROWS",
    "MENU",
    "MIN_PREFIX",
    "PLUGIN",
    "POPUP",
    "PROMPT_LIST",
    "SELECT",
    "SETTINGS",
    "SHOW",
    "MenuAction",
    "MenuConfig",
    "check_menu_keys",
]
