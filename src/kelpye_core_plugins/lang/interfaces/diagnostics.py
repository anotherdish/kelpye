"""The diagnostics ``lang`` shows in Buffers: every ``Diagnostics`` Provider's
latest report, mapped to the Buffer's current text.

``lang`` asks a shown Buffer's Providers again (debounced, one ask in
flight per Buffer) when one of them publishes ``DiagnosticsChanged`` for
it, when Providers come or go, and when the Buffer opens or is shown again.
A Provider that misses an ask (timeout, error) keeps its last report; one
with nothing to say, or withdrawn, has none. A report older than the
Buffer's edits can be mapped through is dropped.

Each refresh draws Spans in ``diagnostic-{severity}``, one gutter mark per
line (its worst severity) and, as ``lang.diagnostic_text`` says, the
line's worst message with ``(+n)`` for the rest, then publishes
``DiagnosticsShown``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from kelpye.interfaces.runtime.events import BufferEvent
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.lang.interfaces.requests import Diagnostic


@dataclass(frozen=True, slots=True)
class Shown:
    """``diagnostic``, ranged against the Buffer's current text, from ``provider``."""

    diagnostic: Diagnostic
    provider: ProviderRef


class ShownDiagnostics(ABC):
    """The Service (at GLOBAL) behind next/previous diagnostic, the
    diagnostics pickers, hover and code-action context."""

    @abstractmethod
    def current(self, buffer: Buffer) -> Sequence[Shown]:
        """What ``buffer`` shows now, sorted by position then severity
        (worst first); empty for a Buffer never refreshed."""


@dataclass(frozen=True, kw_only=True)
class DiagnosticsShown(BufferEvent):
    """``buffer``'s shown diagnostics were refreshed."""
