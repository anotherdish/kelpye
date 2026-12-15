"""``ResolveLink`` (``terminal/interfaces/links.py``)."""

from __future__ import annotations

import posixpath
import re
import unicodedata
from pathlib import PurePosixPath
from urllib.parse import unquote_to_bytes

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.terminal.interfaces.links import MAX_LINK_TOKEN, FileLink, LinkBase, LinkTarget, Osc8, UrlLink

_QUOTES = "\"'"
_OPENERS = "\"'`([{<"
_CLOSERS = "\"'`>"  # always stripped from the end; ) ] } only when unbalanced
_PAIRS = {")": "(", "]": "[", "}": "{"}
_TRAILING = ".,;:"
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_LINE_COL = re.compile(r"(.+?):([0-9]+)(?::([0-9]+))?")


def resolve_link(line: str, index: int, osc8: Osc8 | None, base: LinkBase) -> LinkTarget | None:
    if not 0 <= index < len(line):
        return None
    if osc8 is not None:
        return _target(osc8.target, base, osc8.text)
    token = _token(line, index)
    if token is None or len(token) > MAX_LINK_TOKEN or not _clean(token):
        return None
    token = _strip(token)
    if not token:
        return None
    if _SCHEME.match(token):
        return _target(token, base, None)
    return _path(token, base)


def _clean(text: str) -> bool:
    """No control character, U+FFFD or lone surrogate."""
    return not any(c == "�" or unicodedata.category(c) in ("Cc", "Cs") for c in text)


def _token(line: str, index: int) -> str | None:
    """Step 1: the quoted text around ``index``, else its run of non-whitespace."""
    start = None
    for i, c in enumerate(line):
        if c not in _QUOTES:
            continue
        if start is None:
            if i == 0 or line[i - 1].isspace() or line[i - 1] in _OPENERS or line[i - 1] == "=":
                start = i
        elif c == line[start] and (i + 1 == len(line) or line[i + 1].isspace() or line[i + 1] in _TRAILING + ")]}>"):
            if start <= index <= i:
                return line[start + 1:i]
            start = None
    if line[index].isspace():
        return None
    lo = index
    while lo > 0 and not line[lo - 1].isspace():
        lo -= 1
    hi = index + 1
    while hi < len(line) and not line[hi].isspace():
        hi += 1
    return line[lo:hi]


def _strip(token: str) -> str:
    """Step 2: surrounding quotes and brackets, then trailing punctuation and
    unbalanced closing brackets, until nothing changes."""
    while True:
        before = token
        token = token.lstrip(_OPENERS).rstrip(_CLOSERS + _TRAILING)
        if token and token[-1] in _PAIRS and token.count(token[-1]) > token.count(_PAIRS[token[-1]]):
            token = token[:-1]
        if token == before:
            return token


def _target(target: str, base: LinkBase, shown: str | None) -> LinkTarget | None:
    """An OSC 8 target (``shown`` is its text) or a plain-text ``scheme://`` token."""
    if len(target) > MAX_LINK_TOKEN or not _clean(target):
        return None
    scheme, sep, rest = target.partition("://")
    scheme = scheme.lower() if sep else ""
    if scheme in ("http", "https"):
        return UrlLink(target)
    if scheme != "file":
        return None
    authority, slash, path = rest.partition("/")
    host = authority.lower()
    if not slash or "?" in path or "#" in path or _BAD_PERCENT.search(path):
        return None
    if host not in ("", "localhost") and host not in base.file_hosts:
        return None  # userinfo and ports fall here too: "@" and ":" are never in a hostname
    try:
        decoded = unquote_to_bytes(path).decode("utf-8")
    except UnicodeDecodeError:
        return None
    parts = decoded.split("/")
    if not _clean(decoded) or any(p in (".", "..") for p in parts):
        return None
    location = Location(base.host, PurePosixPath("/" + "/".join(p for p in parts if p)))
    if shown is None:
        return FileLink(location, None, None, "text", True)
    return FileLink(location, None, None, "osc8", _names(shown, location.path))


def _names(shown: str, path: PurePosixPath) -> bool:
    """Whether ``shown`` is a non-empty path-component suffix of ``path``."""
    text = _strip(shown.strip())
    m = _LINE_COL.fullmatch(text)
    if m:
        text = m.group(1)
    if not text or not _clean(text):
        return False
    want = PurePosixPath(text)
    if want.is_absolute():
        return want == path
    return len(want.parts) < len(path.parts) and path.parts[-len(want.parts):] == want.parts


def _path(token: str, base: LinkBase) -> FileLink | None:
    """Step 4: a path with an optional ``:line[:col]`` suffix."""
    line = col = None
    m = _LINE_COL.fullmatch(token)
    if m and int(m.group(2)) >= 1 and (m.group(3) is None or int(m.group(3)) >= 1):
        token = m.group(1)
        line, col = int(m.group(2)), (int(m.group(3)) if m.group(3) else None)
    if token == "~" or token.startswith("~/"):
        full = f"{base.home}/{token[1:]}"
    elif token.startswith("~"):
        return None
    elif token.startswith("/"):
        full = token
    else:
        full = f"{base.cwd}/{token}"
    path = PurePosixPath("/" + posixpath.normpath(full).lstrip("/"))
    return FileLink(Location(base.host, path), line, col, "text", True)
