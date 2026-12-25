"""Hosts and Locations as typed values.

These are shared value types, so their behaviour is implemented in this
module. Its contract tests define that behaviour.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import NewType
from urllib.parse import quote, unquote_to_bytes

HostId = NewType("HostId", str)
"""``"local"`` names the local Host. Other ids are names of configured Hosts.

Valid ids match ``[A-Za-z0-9][A-Za-z0-9._-]*``. That pattern is a security
boundary: an id can never start with ``-`` (ssh option injection) and never
contains ``:``, ``/`` or whitespace.
"""

LOCAL = HostId("local")

_HOST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def host_id(value: str) -> HostId:
    """Check the pattern and return the value as a HostId. Raises ValueError otherwise."""
    if not isinstance(value, str) or not _HOST_ID.fullmatch(value):
        raise ValueError(f"invalid host id: {value!r}")
    return HostId(value)


@dataclass(frozen=True, slots=True)
class Location:
    """An absolute path on a specific Host.

    Checked when constructed (ValueError otherwise): ``host`` is a valid
    HostId, and ``path`` is a ``PurePosixPath`` that is absolute, normalized
    (no ``.`` or ``..`` parts, no leading ``//``) and contains no NUL.
    """

    host: HostId
    path: PurePosixPath

    def __post_init__(self) -> None:
        host_id(self.host)
        path = self.path
        if not isinstance(path, PurePosixPath):
            raise ValueError(f"path must be a PurePosixPath, not {type(path).__name__}")
        if path.anchor != "/":
            raise ValueError(f"path must be absolute without a leading '//': {path}")
        if ".." in path.parts or "\0" in str(path):
            raise ValueError(f"path is not normalized or contains NUL: {path!r}")

    @classmethod
    def parse(cls, text: str) -> Location:
        """Accepts ``/p`` and ``file:///p`` (local), and ``<host>:/p`` and
        ``ssh://<host>/p`` (remote).

        - Schemes are case-insensitive. ``file://localhost/p`` is local.
        - The host is never percent-decoded and must match the HostId
          pattern as written.
        - URI paths are percent-decoded as strict UTF-8 and checked after
          decoding, so ``%2E%2E`` and ``%00`` are rejected. ``<host>:/p`` is
          taken literally.
        - A trailing ``/`` is dropped. ``~`` is a literal character, so
          ``~/x`` isn't absolute; expanding it is the file-open command's job.

        Raises ValueError for anything else, including any other ``file``
        authority, an ``ssh`` URI naming ``local``, userinfo, a port, a
        query or a fragment.
        """
        if text.startswith("/"):
            return cls(LOCAL, _absolute_path(text))
        head, _, rest = text.partition(":")
        if not rest.startswith("//"):
            # ``<host>:/p``, taken literally.
            if not rest.startswith("/"):
                raise ValueError(f"not an absolute Location: {text!r}")
            return cls(host_id(head), _absolute_path(rest))

        scheme = head.lower()
        authority, slash, path = rest[2:].partition("/")
        if not slash or "?" in path or "#" in path:
            raise ValueError(f"unsupported URI: {text!r}")
        if scheme == "file" and authority in ("", "localhost"):
            host = LOCAL
        elif scheme == "ssh" and authority != LOCAL:
            host = host_id(authority)
        else:
            raise ValueError(f"unsupported URI: {text!r}")
        if _BAD_PERCENT.search(path):
            raise ValueError(f"malformed percent-encoding: {text!r}")
        return cls(host, _absolute_path("/" + unquote_to_bytes(path).decode("utf-8")))

    def uri(self) -> str:
        """``file:///p`` for local and ``ssh://<host>/p`` for remote. The path
        is encoded with ``urllib.parse.quote(path, safe="/")``: everything but
        unreserved characters and ``/`` is percent-encoded as UTF-8 with
        upper-case hex.

        Equal Locations give the same string, since displays and the wire name directories by it,
        and ``Location.parse(loc.uri()) == loc`` always holds.
        """
        path = quote(str(self.path), safe="/")
        return f"file://{path}" if self.host == LOCAL else f"ssh://{self.host}{path}"

    def is_within(self, root: Location) -> bool:
        """True if on the same Host and ``root.path`` is this path or one of
        its parents. Path components are compared, not string prefixes.
        """
        return self.host == root.host and self.path.is_relative_to(root.path)

    @property
    def parent(self) -> Location:
        """The directory containing this Location; the root's is itself."""
        return Location(self.host, self.path.parent)

    def child(self, name: str) -> Location:
        """Raises ValueError if ``name`` is empty, ``.`` or ``..``, or contains ``/`` or NUL."""
        if name in ("", ".", "..") or "/" in name or "\0" in name:
            raise ValueError(f"invalid path component: {name!r}")
        return Location(self.host, self.path / name)


def where(location: Location) -> str:
    """``location`` as shown to the user: its path, after its Host's name when remote."""
    return str(location.path) if location.host == LOCAL else f"{location.host}:{location.path}"


def _absolute_path(text: str) -> PurePosixPath:
    """``text`` as a path, rejecting what ``PurePosixPath`` would silently
    normalize away (``.`` and empty components). Drops one trailing ``/``.
    """
    if text != "/" and text.endswith("/"):
        text = text[:-1]
    if text != "/" and any(part in ("", ".", "..") for part in text.split("/")[1:]):
        raise ValueError(f"path is not absolute and normalized: {text!r}")
    return PurePosixPath(text)
