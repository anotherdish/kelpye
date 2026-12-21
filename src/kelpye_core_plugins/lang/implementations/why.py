"""Why an explicit command found nothing: who was asked and said none, who
timed out or failed, and the gaps Providers report (``ProviderGaps``) for
the ones that weren't there to ask. Asked only once nothing was found, so
finding something costs nothing more."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Asking, Miss, ProviderRef, Request
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.lang.interfaces.requests import Gap, ProviderGaps

MISSED: Mapping[Miss, str] = {
    Miss.NONE: "had nothing", Miss.TIMEOUT: "timed out", Miss.ERROR: "failed",
    Miss.STALE: "answered about an older text", Miss.CANCELLED: "was cancelled",
}


@dataclass(frozen=True, slots=True)
class Asked:
    """Who a Request was asked of, best first, and why those that gave no
    Answer didn't."""

    providers: tuple[ProviderRef, ...] = ()
    misses: Mapping[ProviderRef, Miss] = field(default_factory=dict)

    @staticmethod
    def of(asking: Asking[Any]) -> Asked:
        return Asked(tuple(asking.providers), dict(asking.misses))


@dataclass(frozen=True, slots=True)
class Why:
    """``what`` was found by nobody. ``asked``: Providers that answered
    without it; ``missed``: those that timed out, failed ...; ``gaps``: why
    others weren't there to ask."""

    what: str
    request: str
    asked: tuple[str, ...]
    missed: tuple[tuple[str, Miss], ...]
    gaps: tuple[Gap, ...]

    def message(self) -> str:
        """``No definition found (asked a); b timed out; c isn't running ...``"""
        reasons = [f"{name} {MISSED[miss]}" for name, miss in self.missed] + [gap_text(g) for g in self.gaps]
        if self.asked:
            return "; ".join((f"No {self.what} found (asked {', '.join(self.asked)})", *reasons))
        return f"No {self.what}: " + ("; ".join(reasons) or f"no Provider answers {self.request} here")

    def row(self) -> dict[str, Any]:
        """What an unattended run returns: ``found`` empty, ``why`` the message,
        and its parts."""
        return {
            "found": [], "why": self.message(), "asked": list(self.asked),
            "missed": [{"provider": name, "miss": miss.value} for name, miss in self.missed],
            "gaps": [{"provider": g.provider, "reason": g.reason, "hints": list(g.hints)} for g in self.gaps],
        }


class NothingFound(ValueError):
    """A Picker found nothing, and ``why``."""

    def __init__(self, why: Why) -> None:
        super().__init__(why.message())
        self.why = why


def gap_text(gap: Gap) -> str:
    hints = f" (try {' or '.join(gap.hints)})" if gap.hints else ""
    return f"{gap.provider} {gap.reason}{hints}"


async def why(api: PluginApi, buffer: Buffer, kind: type[Request[Any]], asked: Asked,
              what: str | None = None) -> Why:
    """Why ``kind`` about ``buffer`` found nothing, given who ``asked`` it
    answered; ``what`` (default: ``kind.name``) names what wasn't found."""
    with api.span("lang.why", request=Label(kind.name)) as span:
        async with api.ask(ProviderGaps(buffer=buffer, request=kind)) as asking:
            answers = await asking.collect()
        names = {p.name for p in asked.providers}
        gaps = tuple(g for a in answers for g in a.value if g.provider not in names)
        span.set("gaps", len(gaps))
    misses = asked.misses
    return Why(
        what=what or kind.name.replace("-", " "), request=kind.name,
        asked=tuple(p.name for p in asked.providers if misses.get(p, Miss.NONE) is Miss.NONE),
        missed=tuple((p.name, m) for p in asked.providers if (m := misses.get(p, Miss.NONE)) is not Miss.NONE),
        gaps=gaps)
