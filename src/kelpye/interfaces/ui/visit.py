"""Visit: files opened in a Client's window from outside it (``kelpye FILE``).

A Visit goes to the Client whose Layout shows the Buffer named by
``terminal`` (the most recently active of them), else the most recently
active Client. There the ``files-visit`` Command opens the files beside
that View, as the user, placed by ``visit.placement`` (``core_settings``,
read at that View). With no Client attached nothing is opened and
``Visiting.client`` is None; the opener then opens a window itself
(``Hello.visit``).

With ``wait`` the opener waits until every Buffer is finished:

- ``visit-done`` (saves) or closing the Buffer finishes it;
  ``visit-cancel`` (doesn't save) aborts it. Their keys are
  ``visit.keys``, bound at each waited Buffer's Scope while it waits.
- Closing the View the Visit opened finishes all of them.
- The Client detaching or the core closing ends the wait as not ok.

Trust: only the socket's user id check (``serve``) guards a Visit, which
grants nothing a window's ``Hello.visit`` doesn't. ``terminal`` is a hint
the opener read from ``$KELPYE_TERMINAL``, never verified; the peer
process is recorded for provenance only.

Provenance: ``files-visit`` records ``cwd``, the paths and where the Visit
came from in its ``CommandInvoked`` args, so each Buffer's
``BufferCreated.cause`` leads to it. The ``visit`` span carries no paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from kelpye.interfaces.ui.client import ClientId, check_paths

VISIT_FILES = "files-visit"
VISIT_DONE = "visit-done"
VISIT_ABORT = "visit-cancel"
SOCKET_ENV = "KELPYE_SOCKET"
"""Set by a served core in its own environment, so every local process it starts can reach it."""
TERMINAL_ENV = "KELPYE_TERMINAL"
"""Set by the terminal Plugin for its shell: the terminal Buffer's id."""
MAX_TERMINAL = 64


@dataclass(frozen=True, slots=True)
class Visit:
    """Open ``files``, absolute or relative to ``cwd`` (absolute), on the
    core's local Host. ``files`` keeps ``Hello.visit``'s limits and holds at
    least one path; ``terminal`` is at most ``MAX_TERMINAL`` printable ASCII
    characters. Raises ValueError otherwise.
    """

    protocol_version: int
    cwd: str
    files: tuple[str, ...]
    terminal: str | None = None
    wait: bool = False

    def __post_init__(self) -> None:
        if not self.files:
            raise ValueError("no files to visit")
        check_paths(self.cwd, self.files)
        t = self.terminal
        if t is not None and not (0 < len(t) <= MAX_TERMINAL and all("!" <= c <= "~" for c in t)):
            raise ValueError("terminal is 1-64 printable ASCII characters")


class Visiting(Protocol):
    """One Visit, from ``Core.visit``."""

    @property
    def client(self) -> ClientId | None:
        """The Client the files opened in; None if no Client was attached."""
        ...

    async def wait(self) -> bool:
        """For a Visit with ``wait``: True once every Buffer is finished,
        False if any was aborted or the Client or core went away. Raises
        ValueError for a Visit without ``wait`` or that opened nothing.
        """
        ...

    async def close(self) -> None:
        """Stop waiting: the Buffers stay open and their keys are unbound.
        Calling it twice, or after the wait ended, does nothing.
        """
        ...
