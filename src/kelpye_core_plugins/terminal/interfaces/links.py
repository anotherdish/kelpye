"""What a link in a terminal's output is: ``ResolveLink`` reads the token
under a cell, or the OSC 8 hyperlink on it, into a ``LinkTarget``.

Resolving is pure: no I/O, no Settings, no Session. Whether a file exists,
whether to ask first, and where it opens are ``terminal-open-link``'s
(``plugins/terminal.py``). Everything here comes from program output, so it
is untrusted: a result is either a well-formed target or None, and no input
makes resolving raise.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from kelpye.interfaces.hosts.location import HostId, Location

MAX_LINK_TOKEN = 4096
"""Code points. A longer token or OSC 8 target resolves to None."""


@dataclass(frozen=True, slots=True)
class UrlLink:
    """An ``http`` or ``https`` URL, as written (untrusted)."""

    url: str


@dataclass(frozen=True, slots=True)
class FileLink:
    """A file on ``location``'s Host.

    ``line`` and ``col`` are 1-based, as written in ``path:line:col``; None
    when not given (always for OSC 8). ``source`` says where the path came
    from: an OSC 8 hyperlink's target or the plain text under the cell.
    ``text_matches`` is True for ``"text"``, and for ``"osc8"`` when the
    link's visible text names its target (see ``ResolveLink``).
    """

    location: Location
    line: int | None
    col: int | None
    source: Literal["osc8", "text"]
    text_matches: bool


type LinkTarget = UrlLink | FileLink


@dataclass(frozen=True, slots=True)
class Osc8:
    """The OSC 8 hyperlink on the clicked cell: its ``target`` as the
    program wrote it, and ``text``, the visible text of the run of cells
    carrying that link (around the clicked cell).
    """

    target: str
    text: str


@dataclass(frozen=True, slots=True)
class LinkBase:
    """What a path resolves against.

    - ``host``: the terminal's Host; every ``FileLink`` is on it.
    - ``cwd``: the directory relative paths resolve against (the directory
      the shell last reported, else the one it started in); absolute.
    - ``home``: for ``~`` and ``~/``; absolute.
    - ``file_hosts``: URL hosts, lower-case, that name ``host`` in a
      ``file://`` URL besides the empty one and ``localhost``, which always
      do (e.g. the Host's own hostname).
    """

    host: HostId
    cwd: PurePosixPath
    home: PurePosixPath
    file_hosts: frozenset[str] = frozenset()


type ResolveLink = Callable[[str, int, Osc8 | None, LinkBase], LinkTarget | None]
"""``resolve_link(line, index, osc8, base)``: the link at ``line[index]``.

``line`` is the clicked line's text, a soft-wrapped line already joined
with the rows it wrapped onto; ``index`` is the clicked character's index
in it (code points). None when there is no link, or ``index`` is outside
``line``.

With ``osc8``, its ``target`` is the link and the text is not read:

- ``http://`` and ``https://`` give ``UrlLink(target)``.
- ``file://<host>/<path>`` gives ``FileLink(source="osc8")`` when
  ``<host>`` (compared lower-case) is empty, ``localhost`` or in
  ``base.file_hosts``. The path is percent-decoded as strict UTF-8 and
  must be absolute. None for any other host, userinfo or port, a query or
  fragment, malformed percent-encoding, a ``.`` or ``..`` segment (encoded
  or not), or NUL or another control character after decoding.
- ``text_matches`` is True when ``osc8.text`` (surrounding whitespace
  removed, stripped as in step 2 below, any ``:line:col`` dropped, ``~``
  not expanded) is a non-empty path-component suffix of the target's
  path: ``src/a.py`` names ``/w/src/a.py``; ``a.py`` doesn't name
  ``/w/ba.py``.
- Any other scheme gives None.

Without ``osc8``, the token under ``index`` is read from ``line``:

1. If ``index`` is inside a pair of matching quotes (``"`` or ``'``) on the
   line, the token is what they enclose, spaces included. Otherwise it is
   the run of non-whitespace around ``index``; None on whitespace.
2. Surrounding quotes and brackets (``"'`([{<`` before, ``"'`)]}>`` after)
   are stripped, then trailing ``.,;:`` and unbalanced ``)`` ``]`` ``}``,
   repeatedly: ``(a.py:3),`` is ``a.py:3``; ``f(1).txt`` stays whole.
3. A token starting ``http://`` or ``https://`` gives ``UrlLink(token)``;
   ``file://`` is read as an OSC 8 target is above, with
   ``source="text"``; any other ``<scheme>://`` gives None.
4. Otherwise it is a path. A ``:line`` or ``:line:col`` suffix of decimal
   digits, each at least 1, is split off into ``line`` and ``col``. ``~``
   and ``~/...`` are under ``base.home`` (``~user`` gives None), an
   absolute path stays, and any other is under ``base.cwd``. ``.`` and
   ``..`` are normalised lexically, never above ``/``. The result is
   ``FileLink(source="text", text_matches=True)``.

None, too, for an empty token, a token or target longer than
``MAX_LINK_TOKEN``, or one holding NUL, another control character, U+FFFD
(what undecodable output shows as) or a lone surrogate. Whether the file
exists is not checked.
"""
