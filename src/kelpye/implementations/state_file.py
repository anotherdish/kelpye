"""One JSON file of kelpye's saved state, private and shared between cores.

``update`` takes an ``flock`` on ``<file>.lock``, reads the file again,
applies one change and replaces the file atomically, so concurrent cores
keep each other's records. The directory is made 0700 and the file 0600; the
file and its lock are never opened through a symlink. A file that can't be
read or parsed counts as empty: the problem is reported, not raised, and
the next ``update`` moves it aside to ``<file>.unreadable``.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
from collections.abc import Callable
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024


class StateFile[T]:
    """``decode`` parses the file's JSON, raising ValueError, TypeError or
    KeyError for anything else; ``consequence`` ends "couldn't read it, so ..."."""

    def __init__(self, path: Path, *, decode: Callable[[object], T], encode: Callable[[T], object],
                 empty: Callable[[], T], consequence: str, report: Callable[[str], None]) -> None:
        self.path = path
        self._decode, self._encode, self._empty = decode, encode, empty
        self._consequence, self._report = consequence, report

    def read(self) -> T:
        return self._read()[0]

    def _read(self) -> tuple[T, bool]:
        """The contents, and False when a file is there but unreadable."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return self._empty(), True
        except OSError as e:  # ELOOP for a symlink
            self._report(f"couldn't read {self.path}, so {self._consequence}: {e.strerror or e}")
            return self._empty(), False
        try:
            with os.fdopen(fd, "rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError(f"it is over {MAX_BYTES} bytes")
            return self._decode(json.loads(data)), True
        except (OSError, ValueError, TypeError, KeyError) as e:  # JSONDecodeError and UnicodeDecodeError included
            self._report(f"ignored the unreadable {self.path}, so {self._consequence}: {e}")
            return self._empty(), False

    def update(self, change: Callable[[T], T]) -> T:
        """Replace the contents with ``change`` of them, under the lock.
        Raises OSError when it can't be saved, changing nothing."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(f"{self.path}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current, readable = self._read()
            if not readable:  # kept for the user to look at, never followed
                aside = self.path.with_name(self.path.name + ".unreadable")
                os.replace(self.path, aside)
                self._report(f"moved the unreadable {self.path} aside to {aside.name}")
            new = change(current)
            self._write(new)
            return new
        finally:
            os.close(lock)  # releases the flock

    def _write(self, contents: T) -> None:
        temp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(6)}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(fd, 0o600)
                json.dump(self._encode(contents), f, indent=1, ensure_ascii=False)
                f.flush()
                os.fsync(fd)
            os.replace(temp, self.path)  # a symlink there is replaced, never followed
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
