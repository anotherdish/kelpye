"""What is sent to an agent: text, embedded resources and links to them."""

from __future__ import annotations

from dataclasses import dataclass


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


__all__ = ["Capabilities", "Lines", "LinkPart", "Part", "ResourcePart", "TextPart"]
