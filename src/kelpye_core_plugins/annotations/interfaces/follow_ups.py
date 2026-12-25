"""Follow-up questions: what the user asks about an annotation or a
Walkthrough step goes to whatever assistant provides ``FollowUps`` (a
Service at GLOBAL, looked up at each use). Without one, popups list no
follow-ups and ``annotations-ask`` fails with "no assistant is available".

A follow-up is only ever text handed to the assistant: an annotation's
``follow_ups`` are shown and sent as questions, never run. Its ``about``
asks the LLM Context for the annotation's anchored text and the note.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kelpye.interfaces.runtime.events import EventId
from kelpye_core_plugins.annotations.interfaces.service import Origin, Placed, WalkthroughState
from kelpye_core_plugins.llmcontext.interfaces.models import About

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import ClientContext
    from kelpye.interfaces.ui.view import View

NO_ASSISTANT = "no assistant is available"


@dataclass(frozen=True)
class AnnotationAbout(About):
    """A question about the annotation ``id`` (``Placed.id``)."""

    id: str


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

    @property
    def about(self) -> AnnotationAbout | None:
        return AnnotationAbout(self.annotation.id) if self.annotation is not None else None


class FollowUps(ABC):
    @abstractmethod
    def handles(self, origin: Origin) -> bool:
        """Whether follow-ups about ``origin``'s annotations come here."""

    @abstractmethod
    async def ask(self, follow_up: FollowUp) -> None: ...
