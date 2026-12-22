"""The ``file-sync`` Plugin's contract: what happens to an open Buffer when
its file changes because of something other than kelpye's own save (another
editor, an agent, a formatter, ``git checkout``). The core notices
(``FileChangedOnDisk``, ``Buffer.disk_changed``); this Plugin decides.

``file-sync.prompt`` says when the user is asked:

- ``on-conflict`` (default): an unmodified Buffer reloads. A modified one
  is merged three ways from ``Buffer.disk_text``: the file's changes that
  don't touch the Buffer's own edits are applied, and only changes that
  overlap them open the review.
- ``always``: every change opens the review.
- ``never``: the file always wins; undo brings back what was replaced.

Whatever the Setting, a deleted file leaves the Buffer as it is, marked
``[deleted on disk]``, and saving creates the file again. A file that
can't be decoded always reloads. A file over ``file-sync.max_diff_bytes``
isn't diffed: an unmodified Buffer reloads, a modified one asks
"reload / keep mine".

The review is a Floating View of a read-only diff Buffer (``REVIEW_BUFFER``)
(``*disk changes: <name>*``): ``-`` lines are the Buffer's, ``+`` lines the
file's. Each hunk is accepted (take the file's lines) or rejected (keep the
Buffer's). Once no hunk is undecided the result is applied as one Edit
Group whose actor is ``core:disk``, so one undo takes it back. A rejected
hunk stays in the Buffer, which is then modified, and the next save
overwrites the file.

The review opens at once only if the Buffer is in the focused View and no
prompt is active; otherwise when the Buffer next gets focus. Deferring it
(``q``) keeps the Buffer marked ``[changed on disk]``; ``file-sync-review``
reopens it, and so does a save the change made fail. If the file or the
Buffer changes while a review is open, it is recomputed, keeping the
decisions on hunks that didn't change.

Another Plugin can have the user review a change of its own the same way,
through the ``DiskReviews`` Service, such as putting back a file they edited since.

Every key is a Command, so an agent can drive a review: the hunk commands
take an optional 1-based ``hunk`` number, else they act on the hunk at the
review's cursor.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType

PLUGIN = "file-sync"
REVIEW_BUFFER = BufferType("file-sync-review", "Disk changes", parent=SPECIAL,
                           doc="A review of a file's changes on disk, hunk by hunk.")

class DiskReviews(ABC):
    """A Service at GLOBAL."""

    @abstractmethod
    async def review(self, buffer: Buffer, base: str, theirs: str, *, title: str) -> None:
        """Have the user decide, hunk by hunk, which changes from ``base`` to
        ``theirs`` ``buffer`` takes; ``title`` says what they are. The result
        is an unsaved edit. It opens as a review of disk changes does, and
        outlasts a save. Raises ValueError for a Buffer that isn't text with a Location."""


PROMPTS = ("on-conflict", "always", "never")


def _prompt(value: Any) -> str:
    if value not in PROMPTS:
        raise ValueError(f"must be one of {', '.join(PROMPTS)}, not {value!r}")
    return value


def _size(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("must be a positive number of bytes")
    return value


PROMPT: Setting[str] = Setting(
    f"{PLUGIN}.prompt", str, "on-conflict",
    "When a file changed on disk opens the review: on-conflict (only changes overlapping the Buffer's unsaved "
    "edits), always, or never (the file always wins).",
    read_at="buffer", workspace="always", validate=_prompt)
MAX_DIFF_BYTES: Setting[int] = Setting(
    f"{PLUGIN}.max_diff_bytes", int, 2 * 1024 * 1024,
    "Files larger than this aren't diffed: a modified Buffer asks whether to reload instead.",
    read_at="buffer", workspace="always", validate=_size)

REVIEW = "file-sync-review"
ACCEPT = "file-sync-hunk-accept"
REJECT = "file-sync-hunk-reject"
ACCEPT_ALL = "file-sync-hunks-accept"
REJECT_ALL = "file-sync-hunks-reject"
NEXT_HUNK = "file-sync-hunk-next"
PREVIOUS_HUNK = "file-sync-hunk-previous"
GOTO = "file-sync-hunk-goto"
DEFER = "file-sync-review-defer"

REVIEW_KEYS: tuple[tuple[str, str], ...] = (
    ("a", ACCEPT),
    ("r", REJECT),
    ("A", ACCEPT_ALL),
    ("R", REJECT_ALL),
    ("n", NEXT_HUNK),
    ("p", PREVIOUS_HUNK),
    ("RET", GOTO),
    ("q", DEFER),
)
"""The keys bound at ``REVIEW_BUFFER``, with no Key State, as ``(keys, command)``."""
