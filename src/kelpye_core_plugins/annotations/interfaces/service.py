"""The Services: ``Annotations`` (placing, anchoring and drawing notes) and
the live Walkthrough's ``WalkthroughControl``, plus the Plugin's Events.

Every annotation comes from an **Origin**: the Agent Session whose tool
call placed it, or a replayed Walkthrough file (``walkthrough:<name>``,
never an agent's label, since a file's ``agent`` is only self-reported).
What is drawn for an Origin carries its label as an Owner Label.

Anchoring: a placed annotation is ``Resolved`` to a range of a Buffer and
follows that Buffer's edits. When its range collapses, can't be mapped, or
no longer holds the quoted text, its Selector is resolved again; if that
fails it is ``Stale``, drawn with ``annotation-stale`` while it still has a
range. A terminal command's annotation is resolved again after every
copy-mode snapshot. Annotations and the live Walkthrough are lost on a
Reload.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.events import Event, EventId
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Range
from kelpye_core_plugins.annotations.interfaces.models import Annotation, Walkthrough, WalkthroughDraft

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.agent import ToolContext
    from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, SessionId
    from kelpye.interfaces.runtime.command import ClientContext, CommandContext
    from kelpye.interfaces.ui.view import View


@dataclass(frozen=True, slots=True)
class Origin:
    """Who placed annotations: ``owner`` (an Agent Session's owner, or
    ``walkthrough:<name>`` for a replayed file), drawn under ``label``, its
    Owner Label. ``cause`` is the Event that placed them (a tool call's
    ``AgentToolCalled``), ``session`` the Agent Session, and ``turn`` its Turn then."""

    owner: str
    label: str
    cause: EventId | None = None
    session: SessionId | None = None
    turn: str | None = None

    @property
    def key(self) -> str:
        """What its annotations are grouped, listed, cleared and ended by:
        its session, which keeps its id when it is stopped and resumed, else ``owner``."""
        return self.session or self.owner

    @classmethod
    def of_session(cls, session: AgentSessionInfo, *, cause: EventId | None = None,
                   turn: str | None = None) -> Origin:
        return cls(session.need_live().owner, session.label, cause, session.id, turn)

    @classmethod
    def of_tool_call(cls, ctx: ToolContext) -> Origin:
        return cls.of_session(ctx.session, cause=ctx.cause, turn=ctx.turn)

    @classmethod
    def of_file(cls, name: str) -> Origin:
        """A replayed Walkthrough file ``name``."""
        return cls(f"walkthrough:{name}", f"walkthrough:{name}")


class StaleReason(StrEnum):
    NOT_FOUND = "not-found"  # the symbol, quote, line, file or command isn't there
    AMBIGUOUS = "ambiguous"  # the quote or symbol matches more than one place
    NO_PROVIDER = "no-provider"  # nothing answers symbols, or terminal commands, for that Buffer
    REFUSED = "refused"  # annotations.agent_files, a prompt Buffer, or a path leaving the Workspace
    CHANGED = "changed"  # edits removed or changed the anchored text
    CLOSED = "closed"  # its Buffer was closed; opening the file again finds it again
    NOT_SHOWN = "not-shown"  # a terminal command's output isn't in the copy-mode text (yet)
    REPLAYED = "replayed"  # a terminal command in a replayed file: that terminal's history is gone


@dataclass(frozen=True, slots=True)
class Resolved:
    """Where an annotation is: ``range`` of ``buffer`` at ``version``.
    ``location`` is the file or directory, if there is one; a directory has
    neither ``buffer`` nor ``range``."""

    location: Location | None
    buffer: BufferId | None
    range: Range | None
    version: int


@dataclass(frozen=True, slots=True)
class Stale:
    """Why an annotation isn't anchored. ``detail`` is one line and never
    quotes file text. ``buffer`` and ``range`` are where it was last, while
    the edits since can still be followed."""

    reason: StaleReason
    detail: str
    buffer: BufferId | None = None
    range: Range | None = None


@dataclass(frozen=True, slots=True)
class Placed:
    """One annotation as kelpye holds it. ``id`` is kelpye's (``a<n>``);
    ``walkthrough`` and ``step`` (1-based) are set for a Walkthrough's steps."""

    id: str
    annotation: Annotation
    origin: Origin
    resolution: Resolved | Stale
    walkthrough: str | None = None
    step: int | None = None


@dataclass(frozen=True, slots=True)
class OriginState:
    """The annotations of one ``Origin.key``, under the Origin that placed
    the newest: ``visible`` while drawn, ``ended`` once its Agent Session
    stopped."""

    origin: Origin
    count: int
    visible: bool
    ended: bool


class Unresolvable(ValueError):
    """``Annotations.add`` placed nothing: ``failures`` holds every failing
    item's index and why, in index order."""

    def __init__(self, failures: Sequence[tuple[int, Stale]]) -> None:
        self.failures = tuple(failures)
        super().__init__("; ".join(f"[{i}] {s.reason}: {s.detail}" for i, s in self.failures))


class Annotations(ABC):
    """Placed annotations, a Service at GLOBAL."""

    @abstractmethod
    async def add(self, origin: Origin, items: Sequence[Annotation], *, view: View | None = None,
                  partial: bool = False) -> tuple[Placed, ...]:
        """Resolve and draw ``items`` for ``origin``. Paths resolve against
        the Current Workspace of ``view``'s Client and must lie in it, or in the Workspace a session
        kelpye launched works in, under ``annotations.agent_files``.
        All or nothing: raises Unresolvable naming every failure, unless
        ``partial``, which places failures as Stale. Raises ValueError past
        ``MAX_PER_SESSION``."""

    @abstractmethod
    def remove(self, key: str, ids: Collection[str] | None = None) -> tuple[str, ...]:
        """Remove ``key``'s annotations (only those in ``ids``, if given);
        returns the ids removed. Walkthrough steps go with their Walkthrough."""

    @abstractmethod
    def get(self, id: str) -> Placed | None: ...

    @abstractmethod
    def placed(self, *, key: str | None = None, buffer: Buffer | None = None,
               within: Range | None = None) -> Sequence[Placed]:
        """Annotations as they are now, ranges mapped through the edits
        since, ordered by Buffer position; only ``key``'s, those in
        ``buffer`` and those intersecting ``within``, if given."""

    @abstractmethod
    def origins(self) -> Sequence[OriginState]: ...

    @abstractmethod
    def set_visible(self, key: str, visible: bool) -> None:
        """Draw or hide ``key``'s annotations, an ended Origin's included.
        Raises KeyError for an unknown Origin."""

    @abstractmethod
    def end(self, key: str) -> None:
        """``key``'s session stopped: hide its annotations, but
        keep them for ``set_visible`` (the newest ``MAX_ENDED`` ended)."""


@dataclass(frozen=True, slots=True)
class WalkthroughState:
    """A live Walkthrough. ``id`` is its Activity run's; ``current`` the
    1-based step shown last, None before the first; ``file`` the file it
    was replayed from."""

    id: str
    walkthrough: WalkthroughDraft
    origin: Origin
    steps: tuple[Placed, ...]
    current: int | None
    file: Walkthrough | None = None


class WalkthroughControl(ABC):
    """The live Walkthrough, a Service at ``WALKTHROUGH``'s Scope and at its
    outline Buffer's."""

    @property
    @abstractmethod
    def state(self) -> WalkthroughState: ...

    @abstractmethod
    async def go(self, client: ClientContext, step: int) -> Placed:
        """Show ``step`` (1-based) in ``client``: its file in the View being
        worked in, the cursor at its start (which opens its popup), the
        outline marking it. Raises ValueError for a step out of range."""

    async def next(self, client: ClientContext) -> Placed:
        current = self.state.current
        if current is not None and current >= len(self.state.steps):
            raise ValueError("this is the last step")
        return await self.go(client, (current or 0) + 1)

    async def previous(self, client: ClientContext) -> Placed:
        current = self.state.current
        if current is None or current <= 1:
            raise ValueError("this is the first step")
        return await self.go(client, current - 1)

    @abstractmethod
    def show_outline(self, client: ClientContext, *, focus: bool = True) -> View:
        """Show the outline in ``client``, in its ``ui.region`` (the right
        dock by default), or go to where it shows."""

    @abstractmethod
    def step_at(self, line: int) -> int:
        """The step the outline shows on ``line`` (0-based). Raises
        ValueError for a line showing none."""

    @abstractmethod
    async def ask(self, ctx: CommandContext, question: str) -> None:
        """Send a follow-up about the current step (``FollowUps``), asked by
        ``ctx``. Raises ValueError when no assistant handles this
        Walkthrough's Origin."""

    @abstractmethod
    def quit(self) -> None:
        """End the Walkthrough: its run, outline and steps."""


class Walkthroughs(ABC):
    """Starting Walkthroughs, a Service at GLOBAL."""

    @abstractmethod
    async def start(self, origin: Origin, walkthrough: WalkthroughDraft, *, client: ClientContext | None,
                    view: View | None, file: Walkthrough | None = None) -> WalkthroughState:
        """Resolve every step and begin a run of ``WALKTHROUGH``, with its
        outline beside ``view`` and step 1 shown in ``client``.

        A live Walkthrough of the same Origin is replaced; another Origin's
        only once the user says yes on ``client`` (ValueError if they say no
        or there is no Client). A replay (``file`` given) marks failing
        steps Stale, its terminal-command steps always; otherwise any
        failing step raises Unresolvable and nothing starts."""


# --- events ----------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class AnnotationsChanged(Event):
    """``key``'s (``Origin.key``) annotations were added, removed, hidden or shown."""

    key: str
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    visible: bool = True


@dataclass(frozen=True, kw_only=True)
class WalkthroughStepped(Event):
    walkthrough: str
    step: int  # 1-based
    title: str


class WalkthroughEndReason(StrEnum):
    STOPPED = "stopped"  # annotations-walkthrough-stop, a tool, or activity-stop
    REPLACED = "replaced"  # another Walkthrough started
    GONE = "gone"  # the Plugin unloaded


@dataclass(frozen=True, kw_only=True)
class WalkthroughEnded(Event):
    walkthrough: str
    reason: WalkthroughEndReason
