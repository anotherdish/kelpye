"""What sources contribute (``LLMContextItem``, answering ``LLMContextRequest``)
and what the builder keeps of each build (``LLMContext``).

An Item's ``title`` is always sent, even when its text isn't, so sources
build it only from what the editor knows (a Buffer's name, a Location, a
Host), never from text a program or an agent wrote (``title_of``).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING, ClassVar, NewType
from urllib.parse import quote

from kelpye.interfaces.config.scope import Provenance
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye.interfaces.runtime.agent_permissions import Decision
from kelpye.interfaces.runtime.content import Lines, Mention, Part
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.runtime.provider import Miss, Request
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.view import View, ViewId
from kelpye_core_plugins.llmcontext.interfaces import MAX_TITLE

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import ClientContext


class Reason(StrEnum):
    """Why an Item is sent. Items are rendered in this order, the most stable
    first so a prompt cache keeps the longest prefix; the question is last."""

    PREAMBLE = "preamble"
    WORKSPACE = "workspace"
    TRAIL = "trail"
    VISIBLE_VIEW = "visible-view"
    ANNOTATIONS = "annotations"
    WALKTHROUGH = "walkthrough"
    DIAGNOSTICS = "diagnostics"
    ACTIVE_VIEW = "active-view"
    SELECTION = "selection"
    MENTION = "mention"  # the user named it in the question
    ANCHOR = "anchor"
    ABOUT = "about"
    OTHER = "other"


class Priority(IntEnum):
    """Which Items lose first when over budget: LOW first. REQUIRED are always sent."""

    LOW = 0
    NORMAL = 1
    HIGH = 2
    REQUIRED = 3


class TextOrigin(StrEnum):
    """Who wrote an Item's text. PROGRAM, WEB and AGENT text is always sent
    fenced as untrusted data; FILE text too unless saved trust covers its
    Location (``Workspaces.trust_of``)."""

    EDITOR = "editor"
    FILE = "file"
    PROGRAM = "program"
    WEB = "web"
    AGENT = "agent"


class Inclusion(StrEnum):
    INCLUDED = "included"  # title and text
    LINKED = "linked"  # title and URI only
    EXCLUDED = "excluded"  # nothing


class Why(StrEnum):
    ALLOWED = "allowed"  # its Permission is allow, or it needs none
    GRANTED = "granted"  # prompt, and the session holds it
    MENTIONED = "mentioned"  # the user named it, which only a denied Permission overrides
    NEEDS_ASK = "needs-ask"  # prompt, not held: linked, never asked at question time
    DENIED = "denied"
    TITLE_DENIED = "title-denied"  # TITLE_PERMISSION is denied
    OTHER_AUTHOR = "other-author"  # another session wrote it
    OUTSIDE_WORKSPACE = "outside-workspace"  # not the asked-about Buffer, and in no Workspace
    PROMPT_BUFFER = "prompt-buffer"
    REMOVED = "removed"  # the user took it out of this question
    SECRET_PROMPT = "secret-prompt"  # a secret prompt is active on the Client
    OVER_BUDGET = "over-budget"
    CUT = "cut"  # sent, its text cut to llmcontext.max_item_lines


def title_of(text: str) -> str:
    """``text`` as a valid title: whitespace runs as one space, control and
    format characters dropped, cut to ``MAX_TITLE``; "?" when nothing is left."""
    kept = "".join(c for c in text if unicodedata.category(c)[0] != "C" or c in "\t\n")
    out = " ".join(kept.split())
    if len(out) > MAX_TITLE:
        out = out[: MAX_TITLE - 1] + "…"
    return out or "?"


def place(buffer: Buffer, workspace: Workspace | None) -> str:
    """Where ``buffer`` is, for a title: its path inside ``workspace`` (the
    asking Client's Current Workspace), else its file's path, else its name."""
    return place_of(buffer.location, workspace) if buffer.location is not None else buffer.name


def place_of(location: Location, workspace: Workspace | None) -> str:
    """``location``'s path inside ``workspace``, else its whole path."""
    root = workspace.root if workspace is not None else None
    if root is not None and root.host == location.host and location.path.is_relative_to(root.path):
        return str(location.path.relative_to(root.path))
    return str(location.path)


def visible_lines(view: View) -> Lines:
    """The lines ``view`` shows now (at least ``top_line``)."""
    shown = view.visible_rows()
    if not shown:
        line = min(view.top_line, view.buffer.text.line_count - 1) + 1
        return Lines(line, line)
    return Lines(shown[0].start.line + 1, shown[-1].end.line + 1)


@dataclass(frozen=True, slots=True)
class Target:
    """What an Item is about: a Location, else a Buffer, optionally some lines."""

    location: Location | None = None
    buffer: BufferId | None = None
    lines: Lines | None = None

    def __post_init__(self) -> None:
        if self.location is None and self.buffer is None:
            raise ValueError("a Target needs a location or a buffer")

    @classmethod
    def of(cls, buffer: Buffer, lines: Lines | None = None) -> Target:
        return cls(buffer.location, buffer.id, lines)

    def uri(self, reader: HostId = LOCAL) -> str:
        """As a program on Host ``reader`` names it: a ``file:`` URI is always a file it can open there."""
        at = self.location
        if at is None:
            base = f"kelpye:buffer/{self.buffer}"
        elif at.host == reader:
            base = Location(LOCAL, at.path).uri()
        else:
            base = at.uri() if at.host != LOCAL else f"kelpye:local{quote(str(at.path))}"
        if self.lines is None:
            return base
        return f"{base}#L{self.lines.first}-L{self.lines.last}"

    def name(self) -> str:
        """A short name: the file's, else the Buffer's id."""
        if self.location is not None:
            return self.location.path.name or str(self.location.path)
        return f"buffer-{self.buffer}"


@dataclass(frozen=True, slots=True)
class ItemRef:
    """The same Item from one build to the next, whatever lines of it are on screen."""

    provider: str
    reason: Reason
    place: Location | BufferId


@dataclass(frozen=True)
class About:
    """What a question is about, beyond its View. Subclasses live with the
    Plugin that owns the thing (the annotations Plugin's ``AnnotationAbout``)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LLMContextItem:
    """One thing a source offers. ``permission`` is the Agent Permission that
    guards reading it (None: the user's own configuration, such as the
    preamble). ``body`` None offers a link only. ``author`` is the id of the
    Agent Session that wrote the text, if one did. ``facts`` are short
    ``(name, value)`` pairs sent with the text.

    Raises ValueError for a title that is empty, longer than ``MAX_TITLE``,
    or has a line break or control character (``title_of`` makes one)."""

    reason: Reason
    priority: Priority
    title: str
    target: Target
    permission: str | None
    text_origin: TextOrigin = TextOrigin.EDITOR
    body: str | None = None
    mime: str = "text/plain"
    facts: tuple[tuple[str, str], ...] = ()
    author: str | None = None

    def __post_init__(self) -> None:
        t = self.title
        if not isinstance(t, str) or not t or len(t) > MAX_TITLE or t != t.strip() \
                or any(unicodedata.category(c)[0] == "C" for c in t):
            raise ValueError(f"bad Item title {t!r:.40}: 1-{MAX_TITLE} characters on one line, no control characters")


@dataclass(frozen=True, kw_only=True)
class LLMContextRequest(Request[tuple[LLMContextItem, ...]]):
    """What a source offers for a question about ``view`` (and ``about``)
    that names ``mentions``, for an agent on Host ``reader`` working in ``directory``.
    Never asked for or of an Agent Session: only the builder asks it."""

    name: ClassVar[str] = "llm-context"
    asked_by_agents: ClassVar[bool] = False
    labelled_providers: ClassVar[bool] = False

    view: View
    about: About | None = None
    mentions: tuple[Mention, ...] = ()
    reader: HostId = LOCAL
    directory: Location | None = None


@dataclass(frozen=True, slots=True)
class Question:
    """One question: ``text`` ("" when an agent asks for the context alone)
    about ``view``, from ``client``, for an agent on Host ``reader``. ``cause`` is the Command run or tool call
    that asked (``CommandContext.invocation``, ``ToolContext.cause``). ``without``: Items the user took out."""

    text: str
    view: View
    client: ClientContext | None = None
    about: About | None = None
    cause: EventId | None = None
    mentions: tuple[Mention, ...] = ()
    reader: HostId = LOCAL
    without: frozenset[ItemRef] = frozenset()


LLMContextId = NewType("LLMContextId", str)
"""``c<n>``, never reused while the core runs."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """What happened to one Item, without its text. ``decided_by`` is the
    configured policy that decided (its ``agent.permissions`` key and file);
    ``redactions`` counts matches per redaction rule; ``bytes`` and ``tokens``
    are what was sent; ``fingerprint`` is a digest of the sent text."""

    provider: str
    provenance: Provenance
    reason: Reason
    priority: Priority
    title: str
    target: Target
    text_origin: TextOrigin
    permission: str | None
    untrusted: bool
    inclusion: Inclusion
    why: Why
    decided_by: Decision | None
    redactions: tuple[tuple[str, int], ...] = ()
    bytes: int = 0
    tokens: int = 0
    fingerprint: str = ""

    @property
    def ref(self) -> ItemRef:
        return ref_of(self.provider, self.reason, self.target)


def ref_of(provider: str, reason: Reason, target: Target) -> ItemRef:
    place = target.location if target.location is not None else target.buffer
    assert place is not None  # Target's invariant
    return ItemRef(provider, reason, place)


@dataclass(frozen=True, slots=True)
class SourceMiss:
    """A source that gave nothing, and why."""

    provider: str
    provenance: Provenance
    miss: Miss


@dataclass(frozen=True, slots=True, kw_only=True)
class LLMContext:
    """One build. ``parts`` are exactly what was sent, redacted; nothing
    unredacted is kept. ``question`` is the question's text. ``built`` is
    how many seconds building took; ``at`` when it finished (``time.time``)."""

    id: LLMContextId
    session: AgentSessionInfo
    question: str
    view: ViewId
    entries: tuple[Entry, ...]
    misses: tuple[SourceMiss, ...]
    parts: tuple[Part, ...]
    tokens: int
    budget: int
    cause: EventId | None
    built: float
    at: float = field(compare=False)
