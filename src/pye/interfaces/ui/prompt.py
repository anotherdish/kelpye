"""The Prompt service: how commands ask the user for input (CONTEXT.md).

A prompt is made of ordinary parts, so Python controls all of it:

- Its input is a one-line, unlisted Buffer shown in a prompt View in the
  Echo Area. The View has its own VIEW Scope, so editing commands, Keymaps
  and Decoration Layers work in it as usual. The label is Virtual Text.
- The core owns the state: the ranked candidates and which one is selected.
  Ranking comes from the code-only Setting ``core_settings.PROMPT_RANK``.
- Showing candidates is a Plugin's job. It reads ``Prompt.active`` on
  ``PromptChanged`` and draws them however it likes, typically in a
  Floating View. Keys bound in the prompt View's Scope call ``move``,
  ``accept`` and ``cancel``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from pye.interfaces.ui.view import View


class PromptCancelled(Exception):
    """The user cancelled with C-g. A command that is cancelled ends quietly, not as a failure."""


@dataclass(frozen=True, slots=True)
class Candidate[T]:
    label: str
    value: T
    detail: str = ""


type Candidates[T] = Sequence[Candidate[T]] | Callable[[str], Awaitable[Sequence[Candidate[T]]]]
"""A fixed list, or an async function of the current input. A function call
still running when the input changes is cancelled.
"""


@dataclass(frozen=True, slots=True)
class ActivePrompt:
    """The prompt a Client is showing now. ``candidates`` are already ranked
    for the current input and capped at ``prompt.max_candidates``.
    """

    label: str
    view: View
    secret: bool
    candidates: Sequence[Candidate[Any]]
    selected: int | None
    require_match: bool


class Prompt(Protocol):
    """One active prompt at a time per Client. The ``read_*`` and ``choose``
    methods raise PromptCancelled on C-g or ``cancel``.
    """

    async def read_text(self, label: str, *, initial: str = "", secret: bool = False) -> str:
        """With ``secret`` set, while the prompt is active:

        - Frames show the input masked.
        - No ``KeyInput`` events are published.
        - The prompt Buffer publishes no ``BufferChanged`` and keeps no undo history.
        - Reading the prompt Buffer's text gives the mask, not the input.

        So the plaintext never reaches events, logs, traces or other Plugins.
        """
        ...

    async def confirm(self, label: str) -> bool: ...

    async def choose[T](
        self, label: str, candidates: Candidates[T], *, initial: str = "", require_match: bool = True
    ) -> T | str:
        """Offer candidates and return the chosen candidate's value.

        If ``require_match`` is False and none was chosen, return the raw
        input string instead.
        """
        ...

    @property
    def active(self) -> ActivePrompt | None:
        """The prompt being shown, or None. Changes publish ``PromptChanged``."""
        ...

    def move(self, delta: int) -> None:
        """Move the selection by ``delta`` candidates, wrapping around.
        Does nothing without an active prompt or candidates.
        """
        ...

    def accept(self) -> None:
        """Finish the active prompt with the selected candidate, or with the
        input when nothing is selected. Does nothing when ``require_match``
        is set and there is no selection.
        """
        ...

    def cancel(self) -> None:
        """End the active prompt; its caller gets PromptCancelled."""
        ...
