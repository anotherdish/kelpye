"""The Python Shell (CONTEXT.md): the core's one in-process IPython, which
the Python Console and the ``agent-repl-*`` Agent Tools are two frontends on. Reached as
``PluginApi.python``.

Shell:

- Created on first use and owned by the core, so it, its namespace and its
  kept Evaluations survive a Reload.
- One namespace, shared by everyone allowed to evaluate. It starts with
  ``NAMESPACE``: ``core``; ``api``, which resolves on each use to the
  running Evaluation's actor, so what a cell registers or spawns through it
  belongs to that actor (in the Python Console it is ``init.py``'s own ``UserApi``:
  what it binds or sets replaces ``init.py``'s, until a Reload); and ``view()``, ``buffer()``, ``client()``, which
  give the Evaluation's ``view`` (its Buffer, its Client), else the most
  recently focused one. After each Reload these names are bound again and
  the next Evaluation's outputs start with a ``stderr`` ``Stream`` note
  naming the Init Report (``*init*``).
- IPython's own configuration and startup files under ``~/.ipython`` are
  never read, and nothing is written there.

Evaluations:

- Run one at a time, first in first out, on the core's event loop. A cell
  may ``await`` at top level; a cell that doesn't await holds the loop, and
  so every Client, until it returns.
- Numbered from 1 for the core's life; the number is ``In [n]``.
- Run acting as the caller's actor, or as the core's sub-owner
  ``core:console`` for ``console=True`` (no Owner Label: it is the user).
  That actor is the ``source`` of ``EvaluationStarted`` and
  ``EvaluationFinished``; the first is the Cause of everything the code
  does. The actor owns the Span ``python.eval`` (no code recorded).
- Output written to ``sys.stdout``/``sys.stderr`` by an Evaluation's own
  code, including tasks it starts, is its ``Stream`` output while it runs;
  other writes, and a task's writes after its Evaluation finished, go
  where they always went. A finished Evaluation never changes. Results and ``display()`` calls are MIME
  bundles.
- An Evaluation has no input: ``input()``, ``breakpoint()`` and ``%debug``
  fail with IPython's ``StdinNotImplementedError`` instead of reading the
  core's stdin.

Who may evaluate (``evaluate``, ``complete``, ``cancel``, ``history``):

- Any Plugin, and the user through the Python Console. A Plugin is trusted to pass
  ``console=True`` only for code the user gave it: that code then writes
  the user's own configuration.
- An Agent Session, through whatever its Agent Permissions let it use, e.g.
  the ``agent-repl-eval`` Agent Tool (``runtime/agent_permissions.py``). It
  can't pass ``console=True``: the check is on the actor (a Command run's
  actor is whoever asked for it), so ``agent-command-run``/``agent-keys-send`` into the
  Console and the eval Commands raise PermissionError for an agent. Its
  code still can't change the running Configuration
  (``ConfigurationRefused``). ``watch`` isn't checked: it shows what the
  Console Buffer already shows.
- ``evaluate`` from inside a running Evaluation raises RuntimeError: it
  would wait on itself.

Interrupting:

- ``cancel(n)`` cancels a running Evaluation's task, which ends
  ``cancelled``, or drops a queued one.
- ``INTERRUPT_SIGNAL`` sent to the core's process, installed at startup
  whether or not the Shell exists: if the running Evaluation's code is on
  the interrupted stack it raises KeyboardInterrupt there (status
  ``interrupted``); if the running Evaluation is awaiting, its task is
  cancelled and it also ends ``interrupted``; with none running it does
  nothing. Code stuck in C that never checks for signals, and a task the
  Evaluation started, aren't interrupted.
- A Client that has had no Frame for ``BUSY_SECONDS`` after sending input
  tells the user the core is busy and offers to send ``INTERRUPT_SIGNAL``.
  It sends it only to a core whose pid is the socket's peer pid (so never
  through a forwarded socket).
"""

from __future__ import annotations

import signal
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from kelpye.interfaces.runtime.events import Event

if TYPE_CHECKING:
    from kelpye.interfaces.ui.view import View

INTERRUPT_SIGNAL = signal.SIGUSR1
BUSY_SECONDS = 1.0
NAMESPACE = ("core", "api", "view", "buffer", "client")
KEPT_EVALUATIONS = 1000
"""How many finished Evaluations ``watch`` replays, newest kept."""

type MimeBundle = Mapping[str, str | bytes]
"""MIME type to data; always has ``text/plain``. Binary types are bytes."""


@dataclass(frozen=True, slots=True)
class Stream:
    name: Literal["stdout", "stderr"]
    text: str


@dataclass(frozen=True, slots=True)
class Display:
    """One ``display()`` call."""

    bundle: MimeBundle


@dataclass(frozen=True, slots=True)
class Result:
    """The cell's value, ``Out[n]``. Absent when it is None or ends in ``;``."""

    bundle: MimeBundle


@dataclass(frozen=True, slots=True)
class Failure:
    """An exception that ended the cell. ``traceback`` lines have no
    terminal escapes.
    """

    ename: str
    evalue: str
    traceback: tuple[str, ...]


type Output = Stream | Display | Result | Failure
type Status = Literal["queued", "running", "ok", "error", "cancelled", "interrupted"]


@dataclass(frozen=True, slots=True)
class Evaluation:
    """One Evaluation as it stands. ``actor`` is its owner, ``label`` that
    owner's Owner Label (None for the user). ``outputs`` grow while it runs.
    """

    number: int
    code: str
    actor: str
    label: str | None
    status: Status
    outputs: tuple[Output, ...] = ()


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    kind: str  # IPython's type: "function", "module", "magic", "path", ...


@dataclass(frozen=True, slots=True)
class Completions:
    """Matches that replace ``code[start:end]``; offsets count code points."""

    start: int
    end: int
    matches: tuple[Completion, ...]


class PythonShell(ABC):
    @abstractmethod
    async def evaluate(self, code: str, *, view: View | None = None, console: bool = False) -> Evaluation:
        """Queue ``code`` and return its finished Evaluation (status ``ok``,
        ``error``, ``cancelled`` or ``interrupted``); a failure in the code
        is a ``Failure`` output, never raised. Cancelling the caller cancels
        the Evaluation. Raises PermissionError as described in the module
        docstring.
        """
        ...

    @abstractmethod
    def check(self, code: str) -> tuple[Literal["complete", "incomplete", "invalid"], int]:
        """Whether ``code`` is ready to run, and the indent for its next
        line when incomplete, else 0 (IPython's rules). What RET does in the
        Console.
        """
        ...

    @abstractmethod
    async def complete(self, code: str, cursor: int) -> Completions:
        """Completions at ``cursor`` (a code point offset), from the live
        namespace. Raises PermissionError like ``evaluate``.
        """
        ...

    @abstractmethod
    def cancel(self, number: int) -> bool:
        """Cancel Evaluation ``number`` if it is queued or running; False if
        it isn't. Whoever started it.
        """
        ...

    @abstractmethod
    def watch(self, since: int = 0) -> AsyncIterator[Evaluation]:
        """The kept Evaluations numbered after ``since``, oldest first, then
        each Evaluation again every time it changes, until the caller stops
        iterating. A frontend draws from this, so it can rebuild after a
        Reload.
        """
        ...

    @abstractmethod
    def history(self, limit: int = 1000) -> Sequence[str]:
        """The code of console Evaluations, newest first, across restarts:
        kept in ``$XDG_STATE_HOME/kelpye/python-history``, readable only by the
        user.
        """
        ...


@dataclass(frozen=True, kw_only=True)
class EvaluationStarted(Event):
    """Scope: the Evaluation's ``view.scope_path``, else ``GLOBAL_PATH``.
    ``source`` is its actor. Carries no code.
    """

    number: int


@dataclass(frozen=True, kw_only=True)
class EvaluationFinished(Event):
    number: int
    status: Status


__all__ = [
    "BUSY_SECONDS", "INTERRUPT_SIGNAL", "KEPT_EVALUATIONS", "NAMESPACE",
    "Completion", "Completions", "Display", "Evaluation", "EvaluationFinished", "EvaluationStarted",
    "Failure", "MimeBundle", "Output", "PythonShell", "Result", "Status", "Stream",
]
