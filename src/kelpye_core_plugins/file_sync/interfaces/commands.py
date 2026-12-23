"""The file_sync Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("file-sync-review", label="review disk changes")
def file_sync_review() -> None:
    """Review how this Buffer's file changed on disk, hunk by hunk."""


@abstract_command("file-sync-hunk-accept", label="accept disk change")
def file_sync_hunk_accept(hunk: int | None = None) -> None:
    """Take the file's lines for ``hunk`` (1-based; default: the one at the cursor)."""


@abstract_command("file-sync-hunk-reject", label="reject disk change")
def file_sync_hunk_reject(hunk: int | None = None) -> None:
    """Keep the Buffer's lines for ``hunk`` (1-based; default: the one at the cursor)."""


@abstract_command("file-sync-hunks-accept", label="accept remaining disk changes")
def file_sync_hunks_accept() -> None:
    """Take the file's lines for every undecided hunk, and apply the review."""


@abstract_command("file-sync-hunks-reject", label="reject remaining disk changes")
def file_sync_hunks_reject() -> None:
    """Keep the Buffer's lines for every undecided hunk, and apply the review."""


@abstract_command("file-sync-hunk-next", label="next disk change")
def file_sync_hunk_next() -> None:
    """Move to the next hunk of the review."""


@abstract_command("file-sync-hunk-previous", label="previous disk change")
def file_sync_hunk_previous() -> None:
    """Move to the previous hunk of the review."""


@abstract_command("file-sync-hunk-goto", label="go to disk change")
def file_sync_hunk_goto(hunk: int | None = None) -> None:
    """Defer the review and show ``hunk``'s place in the Buffer."""


@abstract_command("file-sync-review-defer", label="review disk changes later")
def file_sync_review_defer() -> None:
    """Close the review, leaving the Buffer marked changed on disk."""
