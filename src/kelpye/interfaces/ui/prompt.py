"""The Prompt service: how commands ask the user for input (CONTEXT.md).

A prompt is made of ordinary parts, so Python controls all of it:

- Its input is a one-line, unlisted Buffer shown in the Client's prompt
  View in the Echo Area. There is one prompt View per Client for the
  Client's life (``View.prompt`` is True). It has its own VIEW Scope, so
  editing commands, Keymaps and Decoration Layers work in it as usual. The
  label is Virtual Text.
- The core owns the state: the ranked candidates, which one is selected
  and which are marked. Ranking comes from the code-only Setting
  ``core_settings.PROMPT_RANK``.
- Showing candidates is a Plugin's job. It reads ``Prompt.active`` on
  ``PromptChanged`` and draws them however it likes, typically in a
  Floating View. Keys bound in the prompt View's Scope call ``move``,
  ``select``, ``toggle_mark``, ``accept`` and ``cancel``.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from kelpye.interfaces.ui.view import View


ANYONE = "anyone"
USER = "user"
type Answerer = str
"""Who may answer a prompt: ``ANYONE``, ``USER``, or an Agent Session's
owner (see ``Prompt``)."""


class PromptCancelled(Exception):
    """The user cancelled with C-g. A command that is cancelled ends quietly, not as a failure."""


@dataclass(frozen=True, slots=True)
class Candidate[T]:
    label: str
    value: T
    detail: str = ""
    positions: tuple[int, ...] = ()
    """Code-point indices into ``label`` that the input matched, for
    highlighting. The ranker sets them on the copies it returns; with
    ``pick(filter=False)`` the source sets them itself."""
    match_detail: bool = False
    """The input may match ``detail`` as well as ``label``."""
    detail_positions: tuple[int, ...] = ()
    """``positions``, into ``detail``."""


type CandidateStream[T] = AsyncIterable[Candidate[T]]

type Candidates[T] = (
    Sequence[Candidate[T]]
    | CandidateStream[T]
    | Callable[[str], Awaitable[Sequence[Candidate[T]]]]
    | Callable[[str], CandidateStream[T]]
)
"""Where a prompt's candidates come from:

- a fixed list, ranked for the input;
- a stream, run once and ranked for the input as it grows;
- an async function of the input, or a function of the input returning a
  stream, called again whenever the input changes. The previous call is
  cancelled, and a stream is closed, so an async generator's ``finally``
  runs (e.g. to kill a search process).

A stream's candidates are appended and re-ranked in batches while it runs
(``ActivePrompt.loading``), so a slow source shows results as they come.
"""


@dataclass(frozen=True, slots=True)
class Pick[T]:
    """What ``Prompt.pick`` returns.

    ``values`` are the marked candidates' values in the order they were
    marked; without marks, the selected candidate's value; else empty.
    ``action`` is None for a plain accept, else the name given to
    ``Prompt.accept``. ``query`` is the input when the prompt finished.
    """

    values: tuple[T, ...]
    action: str | None
    query: str


@dataclass(frozen=True, slots=True)
class ActivePrompt:
    """The prompt a Client is showing now. ``candidates`` are already ranked
    for the current input and capped at ``prompt.max_candidates``.
    ``owner_label`` is the asking actor's Owner Label (see
    ``Registrar.child``); the core draws it as ``[label]`` before ``label``,
    so a sub-owner's question can't pass for the editor's own.

    - ``multi``: the asker accepts several values (``toggle_mark``).
    - ``marked``: indices into ``candidates`` that are marked.
    - ``marks``: how many candidates are marked, including ones the
      current input filters out.
    - ``loading``: a stream or source call is still running.
    - ``total``: how many candidates the source has given, before ranking
      and the cap.
    """

    label: str
    view: View
    secret: bool
    candidates: Sequence[Candidate[Any]]
    selected: int | None
    require_match: bool
    owner_label: str | None = None
    answerer: Answerer = "anyone"
    multi: bool = False
    marked: frozenset[int] = frozenset()
    marks: int = 0
    loading: bool = False
    total: int = 0


class Prompt(Protocol):
    """One active prompt at a time per Client. The asking methods
    (``read_text``, ``confirm``, ``choose``, ``pick``):

    - raise PromptCancelled on C-g or ``cancel``;
    - raise RuntimeError if this Client already has an active prompt,
      except that a prompt gives way, and its asker gets PromptCancelled,
      when focus has left it and the new asker isn't an Agent Session; the
      core's own question for a Browser (``embed.Browser``) gives way
      always: it is put back to be asked again later;
    - raise ``Unattended`` in an unattended run (``Commands.run``).

    Focus may leave the prompt View (a click, ``view-focus``) and come
    back to it (a click on the Echo Area, ``view-focus`` down); the prompt
    stays active meanwhile.

    When the asking actor has an Owner Label, the core draws it as
    ``[label]`` before the prompt's label (``ActivePrompt.owner_label``).

    ``answerer`` says who may answer (``Answerer``):

    - ``ANYONE``: whoever drives the Client, the user or an Agent Session.
    - ``USER``: only the user's own typing at the Client. Input an Agent
      Session sends (``Keyboard.feed``, ``ClientContext.submit``) is
      dropped while it is active, and calls an Agent Session makes on it
      (``move``, ``select``, ``toggle_mark``, ``accept``, editing the
      input) do nothing. For anything that grants an agent power.
    - an Agent Session's owner (``AgentSessionInfo.owner``): only that
      session, acting as itself or a sub-owner of it. The user's typing
      can't answer it, but the user can always cancel it with C-g; the
      core draws ``for <its Owner Label>`` beside the label. Raises
      ValueError when no such session is attached.

    The input is one line: a newline that gets into it (a paste, say)
    reads as a space.

    The prompt Buffer's type is ``PROMPT``. When a prompt opens, the
    prompt View enters ``ui.initial_view_types`` (no editing scheme unless a
    Plugin sets one at ``PROMPT``); it leaves every View Type when the
    prompt ends.
    """

    async def read_text(
        self, label: str, *, initial: str = "", secret: bool = False, answerer: Answerer = "anyone"
    ) -> str:
        """With ``secret`` set, while the prompt is active:

        - The mask shows each code point of the input as ``*``. Frames show
          it, and reading the prompt Buffer's text gives it, not the input.
        - This Client's input publishes no Events except ``PromptChanged``:
          no ``KeyInput``, ``KeyPending``, ``CommandInvoked`` (so a
          ``TextInput``'s ``text`` isn't logged), ``BufferChanged`` or
          ``SelectionChanged``.
        - The prompt Buffer keeps no undo history.
        - Nothing is recorded by the profiler (see ``runtime/trace.py``).

        So the plaintext never reaches events, logs, traces or other Plugins.
        """
        ...

    async def confirm(self, label: str, *, answerer: Answerer = "anyone") -> bool:
        """``choose(label, [Candidate("yes", True), Candidate("no", False)],
        answerer=answerer)``.
        """
        ...

    async def pick[T](
        self,
        label: str,
        candidates: Candidates[T],
        *,
        initial: str = "",
        require_match: bool = True,
        multi: bool = False,
        actions: Collection[str] = (),
        filter: bool = True,
        marked: Sequence[T] = (),
        selected: T | None = None,
        answerer: Answerer = "anyone",
    ) -> Pick[T]:
        """Offer candidates; return what was picked and how.

        - ``selected`` starts at 0 when ``require_match`` is set and there
          are candidates, otherwise None, and is reset that way on every
          input change. When more candidates arrive for the same input, the
          selected candidate stays selected.
        - ``multi``: ``toggle_mark`` marks candidates, and the marks survive
          input changes and re-ranking. A candidate from a source that is
          called again counts as the marked one when its label and value
          are equal to it.
        - ``actions``: the names ``accept`` may finish this prompt with
          (e.g. ``"split"``), besides a plain accept.
        - ``filter=False``: no ranking; candidates keep the source's order
          and their own ``positions`` (a source that filters for itself,
          such as a search process given the input).
        - ``marked`` and ``selected`` restore an earlier state: candidates
          whose values are equal to them are marked, or selected until the
          selection is moved or the input changes, as they arrive.

        Raises ValueError for ``marked`` without ``multi``.
        """
        ...

    async def choose[T](
        self,
        label: str,
        candidates: Candidates[T],
        *,
        initial: str = "",
        require_match: bool = True,
        answerer: Answerer = "anyone",
    ) -> T | str:
        """``pick`` for one value: the chosen candidate's value, or, when
        ``require_match`` is False and none was chosen, the raw input.
        """
        ...

    @property
    def active(self) -> ActivePrompt | None:
        """The prompt being shown, or None. Changes publish ``PromptChanged``."""
        ...

    def move(self, delta: int) -> None:
        """Move the selection by ``delta`` candidates, wrapping around.
        Does nothing without an active prompt or candidates.
        """
        ...

    def select(self, index: int) -> None:
        """Select candidate ``index``, negative counting from the end, clamped
        into the candidates (``gg``/``G``). Does nothing without an active
        prompt or candidates.
        """
        ...

    def toggle_mark(self) -> None:
        """Mark the selected candidate, or unmark it. Does nothing without
        an active ``multi`` prompt or a selection.
        """
        ...

    def accept(self, action: str | None = None) -> None:
        """Finish the active prompt (see ``Pick``) with the marked
        candidates, else the selected one, else the input.

        A plain accept (``action`` None) does nothing when ``require_match``
        is set and nothing is selected or marked. With an action it always
        finishes, so an action such as "export" needs no selection.

        Does nothing without an active prompt. Raises ValueError for an
        action that isn't in the asking ``pick``'s ``actions``.
        """
        ...

    def cancel(self) -> None:
        """End the active prompt; its caller gets PromptCancelled."""
        ...
