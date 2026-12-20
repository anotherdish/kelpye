"""What is sent to an agent: content blocks one-to-one with the Agent Client
Protocol's ``text``, ``resource`` (embedded) and ``resource_link``."""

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


__all__ = ["Capabilities", "LinkPart", "Part", "ResourcePart", "TextPart"]
