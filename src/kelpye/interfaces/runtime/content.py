"""What is sent to an agent: content blocks one-to-one with the Agent Client
Protocol's ``text``, ``resource`` (embedded) and ``resource_link``."""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.hosts.location import Location


@dataclass(frozen=True, slots=True)
class TextPart:
    text: str


@dataclass(frozen=True, slots=True)
class ResourcePart:
    """An Item's text, embedded. ``priority`` is 0 (least) to 1 (required)."""

    uri: str
    mime: str
    text: str
    priority: float


@dataclass(frozen=True, slots=True)
class LinkPart:
    """An Item sent by its title and URI only. ``size`` is in bytes."""

    uri: str
    name: str
    title: str
    description: str | None = None
    size: int | None = None


type Part = TextPart | ResourcePart | LinkPart


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What the receiving agent takes. Every agent takes ``TextPart`` and
    ``LinkPart``; ``ResourcePart`` only with ``embedded_context``, else its
    text is sent fenced instead."""

    embedded_context: bool = False


@dataclass(frozen=True, slots=True)
class Lines:
    """Lines ``first`` to ``last``, 1-based and inclusive."""

    first: int
    last: int

    def __post_init__(self) -> None:
        if not 1 <= self.first <= self.last:
            raise ValueError(f"bad lines {self.first}-{self.last}")


@dataclass(frozen=True, slots=True)
class Mention:
    """A file or directory the user named in their message, at ``[start,
    end)`` of its text (code points)."""

    start: int
    end: int
    location: Location
    lines: Lines | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.start < self.end:
            raise ValueError(f"bad mention [{self.start}, {self.end})")


__all__ = ["Capabilities", "Lines", "LinkPart", "Mention", "Part", "ResourcePart", "TextPart"]
