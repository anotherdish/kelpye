"""findandpick's search backend: file listing and text search on a Host.

``find_files`` lists files under a root and ``grep`` searches their lines.
Both prefer ``rg`` on the Host, run through ``Host.spawn`` (never a shell)
with ``--no-config``, the query as the single argv element
``--regexp=<query>``, and ``-- .`` so ``rg`` never reads stdin. Without ``rg``,
files come from ``git ls-files`` (only when the caller says the Workspace is
trusted, since a repository's ``.git/config`` is its author's) or from the
Python walker in ``walk.py``, and ``grep`` matches with the ``regex`` package
under a time budget.

Results are ``Hit`` values streamed from async generators. Closing the
generator (``contextlib.aclosing``, or cancelling the task iterating it) kills
the running process. A process that fails raises ``SearchError`` with its
stderr, after any results it produced; ``rg`` exiting 1 means no matches.

Labels and line text have control and bidirectional-override characters
replaced, one character for one, so match offsets stay valid.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import time
from collections.abc import (
    AsyncGenerator,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import regex

from kelpye.interfaces.hosts.host import FileKind, Host, HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye_core_plugins.findandpick.implementations.walk import WalkLimits, walk
from kelpye_core_plugins.findandpick.interfaces import FindOptions

MAX_QUERY = 1024
MAX_STDERR = 4096
MAX_RECORD = 1 << 20
MAX_TEXT = 1000
MAX_RG_ARGS = 32
MAX_RG_ARG = 256
BINARY_SNIFF = 8192
REPLACEMENT = "\ufffd"
MAX_SPANS = 64

type Report = Callable[[str], None]
"""Called with the backend a search uses ("rg", "git", "walk", "regex"), for spans."""


# -- values ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SearchOptions:
    hidden: bool = False
    follow_symlinks: bool = False
    max_results: int = 10_000
    rg_args: tuple[str, ...] = ()
    """Already checked with ``check_rg_args``."""
    trusted: bool = False
    """Saved trust covers the root (``Workspaces.trust_of``), which allows the ``git`` fallback."""
    regex_timeout: float = 5.0
    """Total matching time for the ``regex`` fallback of one ``grep``."""
    max_file_bytes: int = 1 << 20
    """Larger files are skipped by the ``regex`` fallback."""
    max_depth: int = 32
    max_dirs: int = 50_000


def search_options(o: FindOptions, *, first: Sequence[str] = ()) -> SearchOptions:
    """``first`` go before the user's ``rg_args``, so the user's win."""
    return SearchOptions(hidden=o.hidden, follow_symlinks=o.follow_symlinks, max_results=o.max_results,
                         rg_args=(*first, *o.rg_args), trusted=o.trusted)


@dataclass(frozen=True, slots=True)
class Hit:
    """A file (``line`` None) or a matching line.

    ``path`` is absolute on the Host, or None when the name isn't valid
    UTF-8 (``label`` then shows U+FFFD and the hit can't be opened).
    ``label`` is the path relative to the root, safe to display. ``line``
    and ``col`` are 0-based (``col`` in code points, at the first match).
    ``matches`` are ``(start, end)`` code-point spans in ``text``.
    """

    path: PurePosixPath | None
    label: str
    line: int | None = None
    col: int | None = None
    text: str = ""
    matches: tuple[tuple[int, int], ...] = ()


class SearchError(Exception):
    """A search program failed. ``stderr`` is capped and made safe to display."""

    def __init__(self, program: str, status: int | None, stderr: str) -> None:
        detail = stderr.strip() or (f"exit status {status}" if status is not None else "failed")
        super().__init__(f"{program}: {detail}")
        self.program, self.status, self.stderr = program, status, stderr


class ProgramMissing(SearchError):
    """The program isn't installed on the Host."""


# -- text safety -------------------------------------------------------------

_BIDI = frozenset(map(chr, (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))))
_CLEAN = {i: REPLACEMENT for i in [*range(0x20), 0x7F, *range(0x80, 0xA0)]} | {9: " "} | dict.fromkeys(map(ord, _BIDI), REPLACEMENT)


def clean(text: str) -> str:
    """Replace control characters (tab becomes a space) and bidirectional
    controls with U+FFFD, one for one, so offsets into ``text`` still hold."""
    return text.translate(_CLEAN)


# -- root --------------------------------------------------------------------


def shown(root: Location, home: PurePosixPath) -> str:
    """``~/src/a`` for a local root under home, ``host:/p`` for a remote one."""
    text = str(root.path)
    if root.path.is_relative_to(home) and root.path != home:
        text = "~/" + str(root.path.relative_to(home))
    elif root.path == home:
        text = "~"
    return text if root.host == LOCAL else f"{root.host}:{text}"


def parse_cwd(home: PurePosixPath, cwd: str) -> PurePosixPath:
    """An explicit ``cwd=`` for a search, ``~`` expanding to ``home``.
    Raises ValueError unless it is absolute and normalized after expansion.
    """
    if cwd == "~" or cwd.startswith("~/"):
        cwd = str(home) + cwd[1:]
    return Location(LOCAL, PurePosixPath(_checked_path(cwd))).path  # also rejects NUL


def _checked_path(text: str) -> str:
    if text == "/":
        return text
    text = text.removesuffix("/")
    parts = text.split("/")
    if parts[0] != "" or any(p in ("", ".", "..") for p in parts[1:]):
        raise ValueError(f"not an absolute, normalized path: {text!r}")
    return text


# -- rg_args -----------------------------------------------------------------

# Flags that run programs, change what is searched, or change the output
# format the parsers depend on.
_DENY_LONG = frozenset({
    # run programs
    "--pre", "--pre-glob", "--hostname-bin", "--search-zip",
    # pattern and input sources
    "--regexp", "--file", "--in", "--in0",
    # output modes the parsers rely on
    "--files", "--json", "--no-json", "--null", "--print0", "--count", "--count-matches",
    "--files-with-matches", "--files-without-match", "--quiet", "--vimgrep", "--pretty",
    "--replace", "--only-matching", "--path-separator", "--color", "--colors",
    "--hyperlink-format",
    # other modes
    "--help", "--version", "--type-list", "--pcre2-version", "--generate", "--debug", "--trace",
})
_DENY_SHORT = frozenset("zefclqp0rohV")
# Short flags that take a value; the rest of the cluster is that value.
_SHORT_VALUE = frozenset("EmjgGdtTABCM")


def check_rg_args(value: Any) -> tuple[str, ...]:
    """Validate the ``rg_args`` Setting and freeze it. Raises ValueError.

    At most 32 arguments of at most 256 characters, each one a flag (starts
    with ``-``; values go in the same argument: ``--glob=*.py``, ``-tpy``),
    no control characters, and none of the flags that run programs
    (``--pre``, ``--pre-glob``, ``--hostname-bin``, ``-z``/``--search-zip``),
    supply patterns or inputs (``-e``, ``-f``, ``--in``), or change the output
    format findandpick parses. ``rg`` has no abbreviated long flags, so the
    names are matched exactly.
    """
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise ValueError("rg_args must be a list of strings")  # noqa: TRY004 (Setting validators raise ValueError)
    args = tuple(value)
    if len(args) > MAX_RG_ARGS:
        raise ValueError(f"rg_args has more than {MAX_RG_ARGS} arguments")
    for arg in args:
        if not isinstance(arg, str):
            raise ValueError(f"rg_args entries must be strings, not {type(arg).__name__}")  # noqa: TRY004
        if len(arg) > MAX_RG_ARG:
            raise ValueError(f"rg_args entry longer than {MAX_RG_ARG} characters")
        if clean(arg) != arg:
            raise ValueError(f"rg_args entry has control characters: {arg!r}")
        if not arg.startswith("-") or arg in ("-", "--"):
            raise ValueError(f"rg_args entries must be flags: {arg!r}")
        if arg.startswith("--"):
            name = arg.partition("=")[0]
            if name in _DENY_LONG:
                raise ValueError(f"rg_args can't use {name}")
            continue
        for ch in arg[1:]:
            if ch in _DENY_SHORT:
                raise ValueError(f"rg_args can't use -{ch} (in {arg!r})")
            if ch in _SHORT_VALUE:
                break
    return args


# -- argv --------------------------------------------------------------------


def _common(opts: SearchOptions) -> list[str]:
    out = list(opts.rg_args)
    if opts.hidden:
        out += ["--hidden", "--glob=!.git"]
    if opts.follow_symlinks:
        out.append("--follow")
    return out


def files_argv(opts: SearchOptions) -> list[str]:
    return ["rg", "--no-config", *_common(opts), "--files", "--null", "--", "."]


def check_query(query: str) -> None:
    """Raises ValueError for a query longer than 1024 characters or containing NUL."""
    if len(query) > MAX_QUERY:
        raise ValueError(f"query longer than {MAX_QUERY} characters")
    if "\0" in query:
        raise ValueError("query contains NUL")


def grep_argv(query: str, opts: SearchOptions) -> list[str]:
    check_query(query)
    return ["rg", "--no-config", *_common(opts), "--json", f"--regexp={query}", "--", "."]


GIT_ENV: Mapping[str, str] = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
}


def git_argv() -> list[str]:
    """``core.fsmonitor`` in a repository's config names a program that
    ``ls-files`` would run, so it is always switched off."""
    return [
        "git", "--no-pager",
        "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--deduplicate",
    ]


# -- parsing -----------------------------------------------------------------


def _relative(raw: str) -> PurePosixPath | None:
    """A path a program printed, relative to the root, or None if it isn't one."""
    raw = raw.removeprefix("./")
    if not raw or raw.startswith("/") or "\0" in raw:
        return None
    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return PurePosixPath(raw)


def _hit_path(root: PurePosixPath, raw: bytes) -> tuple[PurePosixPath | None, str] | None:
    """(absolute path or None, label) for a path printed as bytes."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        lossy = raw.decode("utf-8", errors="replace").removeprefix("./")
        return (None, clean(lossy)) if lossy else None
    rel = _relative(text)
    return None if rel is None else (root / rel, clean(str(rel)))


def file_hit(root: PurePosixPath, raw: bytes) -> Hit | None:
    """A ``Hit`` for one NUL-separated path from ``rg --files`` or ``git ls-files -z``."""
    got = _hit_path(root, raw)
    return None if got is None else Hit(got[0], got[1])


def _data(field: Any) -> bytes | None:
    """rg ``--json`` "arbitrary data": ``{"text": str}`` or ``{"bytes": base64}``."""
    if not isinstance(field, dict):
        return None
    text, raw = field.get("text"), field.get("bytes")
    if isinstance(text, str):
        return text.encode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            return base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return None
    return None


def parse_rg_json(root: PurePosixPath, record: bytes) -> Hit | None:
    """A ``Hit`` for an ``rg --json`` "match" message; None for any other line.

    Byte offsets become code-point offsets into the decoded line, which is
    cut to 1000 characters (matches past that are dropped).
    """
    try:
        msg = json.loads(record)
    except (ValueError, RecursionError):
        return None
    if not isinstance(msg, dict) or msg.get("type") != "match" or not isinstance(msg.get("data"), dict):
        return None
    data = msg["data"]
    raw_path, raw_line, number = _data(data.get("path")), _data(data.get("lines")), data.get("line_number")
    if raw_path is None or raw_line is None or not isinstance(number, int) or number < 1:
        return None
    got = _hit_path(root, raw_path)
    if got is None:
        return None
    line_bytes = raw_line.removesuffix(b"\n").removesuffix(b"\r")
    text = line_bytes.decode("utf-8", errors="replace")
    spans = []
    for sub in data.get("submatches") or ():
        start, end = (sub.get("start"), sub.get("end")) if isinstance(sub, dict) else (None, None)
        if not (isinstance(start, int) and isinstance(end, int) and 0 <= start <= end):
            continue
        s = len(line_bytes[:start].decode("utf-8", errors="replace"))
        e = len(line_bytes[:end].decode("utf-8", errors="replace"))
        if s < MAX_TEXT:
            spans.append((s, min(e, MAX_TEXT)))
    return Hit(got[0], got[1], line=number - 1, col=spans[0][0] if spans else 0,
               text=clean(text[:MAX_TEXT]), matches=tuple(spans))


# -- processes ---------------------------------------------------------------


async def records(
    host: Host,
    argv: Sequence[str],
    *,
    cwd: PurePosixPath,
    sep: bytes,
    ok: Collection[int] = (0,),
    env: Mapping[str, str] | None = None,
) -> AsyncGenerator[bytes]:
    """Run ``argv`` and yield its stdout split on ``sep``. Records over 1 MiB
    are dropped. Closing the generator early kills the process.

    Raises ProgramMissing if the program can't be found (spawn raises
    FileNotFoundError, or a remote shell exits 127 without output), and
    SearchError for an exit status not in ``ok``, after the records.
    """
    program = argv[0]
    try:
        proc = await host.spawn(argv, cwd=cwd, env=env)
    except FileNotFoundError:
        raise ProgramMissing(program, None, f"{program} not found") from None
    err = bytearray()

    async def drain() -> None:
        async for chunk in proc.stderr():
            err.extend(chunk[: MAX_STDERR - len(err)])

    drain_task = asyncio.create_task(drain())
    finished = False
    produced = False
    try:
        await proc.close_stdin()
        buf = bytearray()
        skipping = False
        async for chunk in proc.stdout():
            start = 0
            while (i := chunk.find(sep, start)) != -1:
                if not skipping:
                    buf += chunk[start:i]
                    produced = True
                    yield bytes(buf)
                buf.clear()
                skipping = False
                start = i + len(sep)
            if not skipping:
                buf += chunk[start:]
                if len(buf) > MAX_RECORD:
                    buf.clear()
                    skipping = True
        if buf and not skipping:
            produced = True
            yield bytes(buf)
        status = await proc.wait()
        await drain_task
        finished = True
    finally:
        if not finished:
            drain_task.cancel()
            with contextlib.suppress(HostError, OSError, ProcessLookupError):
                await proc.kill()
    if status not in ok:
        stderr = clean(err.decode("utf-8", errors="replace")).replace(REPLACEMENT, " ")
        cls = ProgramMissing if status == 127 and not produced else SearchError
        raise cls(program, status, stderr)


async def _check_root(host: Host, root: PurePosixPath) -> None:
    if (await host.stat(root)).kind != FileKind.DIRECTORY:
        raise NotADirectoryError(str(root))


def _note(report: Report | None, backend: str) -> None:
    if report is not None:
        report(backend)


# -- files -------------------------------------------------------------------


def _is_hidden(rel: str) -> bool:
    return any(part.startswith(".") for part in rel.split("/"))


async def _git_or_walk(host: Host, root: PurePosixPath, opts: SearchOptions,
                       report: Report | None) -> AsyncGenerator[Hit]:
    """Files without ``rg``: ``git ls-files`` when trusted, else (or if git
    isn't installed or the root isn't in a repository) the walker."""
    if opts.trusted:
        _note(report, "git")
        produced = False
        links: dict[PurePosixPath, frozenset[str]] = {}

        async def is_link(path: PurePosixPath) -> bool:
            # git lists a tracked symlink as a file. Without follow_symlinks it
            # is skipped, as rg and the walker do, so the regex fallback can't
            # read through it to a file outside the root. git never lists
            # paths beneath a symlinked directory, so the last part is enough.
            parent = path.parent
            if parent not in links:
                try:
                    entries = await host.list_dir(parent)
                except (HostError, OSError):
                    entries = ()
                links[parent] = frozenset(e.name for e in entries if e.stat.kind == FileKind.SYMLINK)
            return path.name in links[parent]

        try:
            async with contextlib.aclosing(records(host, git_argv(), cwd=root, sep=b"\0", env=GIT_ENV)) as recs:
                async for rec in recs:
                    hit = file_hit(root, rec)
                    if hit is None or (not opts.hidden and _is_hidden(hit.label)):
                        continue
                    if not opts.follow_symlinks and hit.path is not None and await is_link(hit.path):
                        continue
                    produced = True
                    yield hit
            return
        except SearchError:
            if produced:
                raise
    _note(report, "walk")
    limits = WalkLimits(opts.max_depth, opts.max_dirs, opts.max_results)
    async with contextlib.aclosing(walk(host, root, hidden=opts.hidden, follow_symlinks=opts.follow_symlinks,
                                        limits=limits)) as rels:
        async for rel in rels:
            yield Hit(root / rel, clean(str(rel)))


async def _capped(hits: AsyncGenerator[Hit], limit: int) -> AsyncGenerator[Hit]:
    if limit <= 0:
        return
    n = 0
    async with contextlib.aclosing(hits) as it:
        async for hit in it:
            yield hit
            n += 1
            if n >= limit:
                return


async def find_files(host: Host, root: PurePosixPath, opts: SearchOptions,
                     *, report: Report | None = None) -> AsyncGenerator[Hit]:
    """Files under ``root`` (at most ``max_results``): ``rg --files``, else
    ``git ls-files`` (trusted only), else the walker. Raises
    NotADirectoryError / FileNotFoundError for a bad root."""
    await _check_root(host, root)
    async with contextlib.aclosing(_capped(_files(host, root, opts, report), opts.max_results)) as it:
        async for hit in it:
            yield hit


async def _files(host: Host, root: PurePosixPath, opts: SearchOptions, report: Report | None) -> AsyncGenerator[Hit]:
    _note(report, "rg")
    try:
        async with contextlib.aclosing(records(host, files_argv(opts), cwd=root, sep=b"\0", ok=(0, 1))) as recs:
            async for rec in recs:
                if (hit := file_hit(root, rec)) is not None:
                    yield hit
        return
    except ProgramMissing:
        pass
    async with contextlib.aclosing(_git_or_walk(host, root, opts, report)) as hits:
        async for hit in hits:
            yield hit


# -- grep --------------------------------------------------------------------


def _regex_flags(rg_args: Sequence[str], query: str) -> tuple[str, int]:
    """The ``regex`` pattern and flags matching the case and literal flags in ``rg_args``."""
    ignore = smart = fixed = word = False
    for arg in rg_args:
        if arg.startswith("--"):
            ignore = arg == "--ignore-case" or (ignore and arg not in ("--case-sensitive", "--smart-case"))
            smart = arg == "--smart-case" or (smart and arg not in ("--case-sensitive", "--ignore-case"))
            fixed = fixed or arg == "--fixed-strings"
            word = word or arg == "--word-regexp"
            continue
        for ch in arg[1:]:
            if ch in _SHORT_VALUE:
                break
            if ch in "isS":
                ignore, smart = ch == "i", ch == "S"
            fixed = fixed or ch == "F"
            word = word or ch == "w"
    pattern = regex.escape(query) if fixed else query
    if word:
        pattern = rf"\b(?:{pattern})\b"
    if smart:
        ignore = not any(c.isupper() for c in query)
    return pattern, regex.VERSION0 | (regex.IGNORECASE if ignore else 0)


def _match_lines(compiled: Any, text: str, limit: int, deadline: float) -> list[tuple[int, str, list[tuple[int, int]]]]:
    out = []
    for number, line in enumerate(text.splitlines()):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        spans = [m.span() for _, m in zip(range(MAX_SPANS), compiled.finditer(line, timeout=left))]
        if spans:
            out.append((number, line, spans))
            if len(out) >= limit:
                break
    return out


async def _regex_grep(host: Host, root: PurePosixPath, query: str, opts: SearchOptions,
                      report: Report | None) -> AsyncGenerator[Hit]:
    pattern, flags = _regex_flags(opts.rg_args, query)
    try:
        compiled = regex.compile(pattern, flags)
    except regex.error as e:
        raise SearchError("regex", None, f"bad pattern: {e}") from None
    deadline = time.monotonic() + opts.regex_timeout
    found = 0
    async with contextlib.aclosing(_git_or_walk(host, root, opts, report)) as files:
        _note(report, "regex")
        async for f in files:
            if f.path is None:
                continue
            try:
                data, _ = await host.read(f.path, max_bytes=opts.max_file_bytes)
            except (HostError, OSError):
                continue
            if b"\0" in data[:BINARY_SNIFF]:
                continue
            text = data.decode("utf-8", errors="replace")
            try:
                lines = await asyncio.to_thread(_match_lines, compiled, text, opts.max_results - found, deadline)
            except TimeoutError:
                raise SearchError("regex", None, f"search timed out after {opts.regex_timeout:g}s") from None
            for number, line, spans in lines:
                kept = tuple((s, min(e, MAX_TEXT)) for s, e in spans if s < MAX_TEXT)
                found += 1
                yield Hit(f.path, f.label, line=number, col=kept[0][0] if kept else 0,
                          text=clean(line[:MAX_TEXT]), matches=kept)
            if found >= opts.max_results:
                return


async def grep(host: Host, root: PurePosixPath, query: str, opts: SearchOptions,
               *, report: Report | None = None) -> AsyncGenerator[Hit]:
    """Lines under ``root`` matching ``query`` (at most ``max_results``):
    ``rg --json``, else the ``regex`` fallback over listed files. An empty
    query yields nothing. Raises ValueError for a bad query (see
    ``check_query``), SearchError when the search fails.
    """
    check_query(query)
    if not query:
        return
    await _check_root(host, root)
    async with contextlib.aclosing(_capped(_grep(host, root, query, opts, report), opts.max_results)) as it:
        async for hit in it:
            yield hit


async def _grep(host: Host, root: PurePosixPath, query: str, opts: SearchOptions,
                report: Report | None) -> AsyncGenerator[Hit]:
    _note(report, "rg")
    try:
        async with contextlib.aclosing(records(host, grep_argv(query, opts), cwd=root, sep=b"\n", ok=(0, 1))) as recs:
            async for rec in recs:
                if (hit := parse_rg_json(root, rec)) is not None:
                    yield hit
        return
    except ProgramMissing:
        pass
    async with contextlib.aclosing(_regex_grep(host, root, query, opts, report)) as hits:
        async for hit in hits:
            yield hit
