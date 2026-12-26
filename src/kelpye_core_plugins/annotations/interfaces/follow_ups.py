"""Follow-up questions: what the user asks about an annotation or a
Walkthrough step goes to whatever assistant provides ``FollowUps`` (a
Service at GLOBAL, looked up at each use). Without one, popups list no
follow-ups and ``annotations-ask`` fails with "no assistant is available".

A follow-up is only ever text handed to the assistant: an annotation's
``follow_ups`` are shown and sent as questions, never run.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kelpye.interfaces.runtime.events import EventId
from kelpye_core_plugins.annotations.interfaces.service import Origin, Placed, WalkthroughState

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import ClientContext, CommandContext
    from kelpye.interfaces.ui.view import View

NO_ASSISTANT = "no assistant is available"


@dataclass(frozen=True, slots=True)
class FollowUp:
    """``question`` about ``annotation`` (a Walkthrough's step when
    ``walkthrough`` is set), for the assistant behind ``origin``, asked
    about ``view`` from ``client`` by ``cause`` (the Command run)."""

    origin: Origin
    question: str
    annotation: Placed | None = None
    walkthrough: WalkthroughState | None = None
    view: View = field(kw_only=True)
    client: ClientContext | None = field(kw_only=True)
    cause: EventId | None = field(kw_only=True)


class FollowUps(ABC):
    @abstractmethod
    async def ask(self, ctx: CommandContext, follow_up: FollowUp) -> None:
        """Take ``follow_up`` from the Command run by ``ctx``, which may ask the user more."""
