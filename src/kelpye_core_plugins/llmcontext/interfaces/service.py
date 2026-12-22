"""Building LLM Contexts: ``LLMContextBuilder``, a Service at GLOBAL, and
the ``LLMContextBuilt`` Event.

A build asks every source (``ASK_SECONDS``), then for each Item:

- gates it by the asking session's Agent Permissions (``models.Why``): its
  ``permission`` allowed or granted sends it, at prompt it is linked (never
  asked at question time), denied leaves it out, as does a denied
  ``TITLE_PERMISSION``. Another session's text is only linked; so is a
  Buffer outside every Workspace other than the one asked about. What the
  user named in the question (``Reason.MENTION``) is sent unless denied, and
  what they took out of it (``Question.without``) never. Prompt
  Buffers are never sent, nor the View's Items while a secret prompt is active;
- redacts title, text and facts (``redact.Redactor``);
- fits it to the budget: text past ``llmcontext.max_item_lines`` is cut, then
  lowest priority first, Items are linked and then left out. REQUIRED Items
  always stay;
- renders it (``runtime/content.py`` ``Capabilities``), untrusted text fenced, question last.

Spans: ``llmcontext.assemble``, ``.redact``, ``.pack`` and ``.render``, with
counts only.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye.interfaces.runtime.content import Capabilities
from kelpye.interfaces.runtime.events import Event
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, LLMContext, LLMContextId, Question


class LLMContextBuilder(ABC):
    @abstractmethod
    async def build(self, question: Question, session: AgentSessionInfo,
                    capabilities: Capabilities = Capabilities(), *, max_tokens: int | None = None) -> LLMContext:
        """Build, keep and return the LLM Context for ``question``, gated by
        ``session``'s Permissions; ``max_tokens`` lowers the budget below
        ``llmcontext.max_tokens``. Publishes ``LLMContextBuilt``."""

    @abstractmethod
    async def preview(self, question: Question, session: AgentSessionInfo,
                      capabilities: Capabilities = Capabilities()) -> Sequence[Entry]:
        """What ``build`` would do now with each Item; nothing is kept or published."""

    @abstractmethod
    def get(self, id: str) -> LLMContext | None: ...

    @abstractmethod
    def recent(self, session: str | None = None) -> Sequence[LLMContext]:
        """Kept builds, newest first, at most ``MAX_KEPT``; only ``session``'s
        (an ``AgentSessionInfo.owner``) if given."""


@dataclass(frozen=True, kw_only=True)
class LLMContextBuilt(Event):
    """Counts only; ``llmcontext-show`` shows the rest. Its cause is the
    Command run or tool call that asked."""

    context: LLMContextId
    session: str
    included: int
    linked: int
    excluded: int
    missed: int
    tokens: int
    redactions: int
