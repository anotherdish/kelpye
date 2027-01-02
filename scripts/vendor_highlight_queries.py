"""Vendor the ``syntax`` Plugin's base Highlight Queries from tree-sitter-language-pack.

A development tool: run by a maintainer, never at build or app runtime. It
downloads the pack's ``parser-sources`` archive into a fresh temporary
directory, refuses it unless it matches ``ARCHIVE_SHA256`` (pinned here, not
read from the release host), reads each wanted language's own
``parsers/<lang>/queries/highlights.scm`` and ``LICENSE`` from it, normalises
the query, and writes into ``QUERIES`` (src/kelpye_core_plugins/syntax/queries):

- ``<lang>/highlights.scm``: the normalised query, with a header naming its source;
- ``<lang>/LICENSE``: the licence of each grammar repository it came from;
- ``provenance.json``: per language, the repository, revision, licence and
  patches (from the archive's ``sources/grammars.lock.json``), the source and
  vendored SHA-256s, and every rename, translation and drop.

Usage::

    uv run python scripts/vendor_highlight_queries.py [LANG ...] [--archive PATH]

With no languages, ``STARTER``. ``--archive`` uses an archive already on disk
(still verified). To move to another pack release, change ``PACK_VERSION`` and
``ARCHIVE_SHA256`` together, after checking the new archive's digest out of
band.

Normalisation (``normalise``), deterministic and covered by
tests/unit/scripts/test_vendor_highlight_queries.py:

- Capture names. kelpye's Captures use nvim-treesitter's current names
  (``CAPTURE_ROOTS`` in syntax/interfaces/highlight.py). Every capture whose
  name, or a dotted prefix of it, is a key of ``RENAMES`` is renamed, longest
  prefix first and keeping the rest (``@text.title.1`` -> ``@markup.heading.1``),
  everywhere it occurs, so predicates keep naming their capture. There is no
  alias table at runtime: a query that isn't vendored must use current names.
- Predicates. Only the ones kelpye's engine applies are kept (``SUPPORTED``,
  native/src/interfaces/syntax.rs). ``#lua-match?`` and ``#not-lua-match?``
  become ``#match?`` and ``#not-match?`` when ``lua_to_regex`` proves the
  pattern means the same; any other predicate or directive drops the whole
  top-level pattern using it, leaving a comment in its place. Dropping a
  pattern can only highlight less, never wrongly; removing just the predicate
  could make the pattern match too much.
- Composition. ``COMPOSE`` lists languages whose upstream query builds on
  another's (tree-sitter-typescript's own tree-sitter.json pairs its query
  with tree-sitter-javascript's); those are joined in the order given, the
  general one first, since in kelpye a later pattern wins a tie.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

PACK = "tree-sitter-language-pack"
PACK_VERSION = "2.2.0"
ARCHIVE = f"parser-sources-{PACK_VERSION}.tar.zst"
ARCHIVE_URL = f"https://github.com/xberg-io/{PACK}/releases/download/v{PACK_VERSION}/{ARCHIVE}"
ARCHIVE_SHA256 = "e6826990cdfe1198903b9241192bae885f4a580ee9559784054956db1656ab86"

ROOT = Path(__file__).resolve().parents[1]
QUERIES = ROOT / "src" / "kelpye_core_plugins" / "syntax" / "queries"
PROVENANCE = "provenance.json"
QUERY_FILE = "highlights.scm"

STARTER = ("python", "rust", "javascript", "typescript", "json", "toml", "yaml", "markdown", "bash", "c",
           "proto")
COMPOSE: Mapping[str, tuple[str, ...]] = {"typescript": ("javascript", "typescript")}
LOCK_MEMBER = "sources/grammars.lock.json"
LANGUAGE = re.compile(r"[a-z0-9_]{1,32}\Z")

MAX_ARCHIVE_BYTES = 64 << 20
MAX_UNPACKED_BYTES = 4 << 30
MAX_MEMBER_BYTES = 1 << 20
MAX_LOCK_BYTES = 8 << 20

# Legacy capture name (or dotted prefix) -> current name. From nvim-treesitter's
# 2024 capture rename (its CONTRIBUTING.md), plus the older tree-sitter standard
# names the pack's own queries still use.
RENAMES: Mapping[str, str] = {
    # nvim-treesitter
    "parameter": "variable.parameter",
    "field": "property",  # nvim says variable.member; kelpye draws fields with the property Face
    "method": "function.method",
    "namespace": "module",
    "float": "number.float",
    "symbol": "string.special.symbol",
    "string.regex": "string.regexp",
    "conditional": "keyword.conditional",
    "repeat": "keyword.repeat",
    "include": "keyword.import",
    "exception": "keyword.exception",
    "storageclass": "keyword.modifier",
    "keyword.storage": "keyword.modifier",
    "type.qualifier": "keyword.modifier",
    "debug": "keyword.debug",
    "define": "keyword.directive.define",
    "preproc": "keyword.directive",
    "todo": "comment.todo",
    "text": "markup",
    "text.title": "markup.heading",
    "text.literal": "markup.raw",
    "text.uri": "markup.link.url",
    "text.reference": "markup.link",
    "text.emphasis": "markup.italic",
    "text.strike": "markup.strikethrough",
    "text.todo": "comment.todo",
    "text.note": "comment.note",
    "text.warning": "comment.warning",
    "text.danger": "comment.error",
    "text.diff.add": "diff.plus",
    "text.diff.delete": "diff.minus",
    "text.diff.change": "diff.delta",
    # older tree-sitter standard names
    "escape": "string.escape",
    "delimiter": "punctuation.delimiter",
    "function.special": "function.macro",
}

# The predicates and directives kelpye's engine applies or accepts.
SUPPORTED = frozenset({
    "eq?", "not-eq?", "any-eq?", "any-not-eq?",
    "match?", "not-match?", "any-match?", "any-not-match?",
    "any-of?", "not-any-of?",
    "set!",
})
TRANSLATED = {"lua-match?": "match?", "not-lua-match?": "not-match?"}


class VendorError(Exception):
    pass


# --- capture names ------------------------------------------------------------------------------


def legacy_prefix(capture: str) -> str | None:
    """The longest dotted prefix of ``capture`` (without ``@``) that
    ``RENAMES`` renames, or None if the name is current."""
    parts = capture.split(".")
    for n in range(len(parts), 0, -1):
        prefix = ".".join(parts[:n])
        if prefix in RENAMES:
            return prefix
    return None


def rename(capture: str) -> str:
    prefix = legacy_prefix(capture)
    return capture if prefix is None else RENAMES[prefix] + capture[len(prefix):]


# --- Lua patterns -------------------------------------------------------------------------------

_LUA_CLASSES = {
    "a": "A-Za-z", "d": "0-9", "l": "a-z", "u": "A-Z", "w": "A-Za-z0-9", "x": "0-9A-Fa-f",
    "s": "\\t\\n\\x0B\\x0C\\r ", "p": "!-/:-@\\[-`{-~",
}
_LUA_MAGIC = set("^$()%.[]*+-?")
_REGEX_SAFE = re.compile(r"[A-Za-z0-9_ ]")


def _regex_literal(c: str) -> str:
    return c if _REGEX_SAFE.fullmatch(c) else "\\" + c if c.isprintable() else f"\\x{ord(c):02X}"


def lua_to_regex(pattern: str) -> str | None:
    """A regex that matches exactly the texts ``pattern`` does under
    ``string.find``, or None when that can't be shown simply.

    Accepted: a leading ``^`` and trailing ``$``; printable ASCII literals
    (``%`` escapes the magic ones); the ASCII classes ``%a %d %l %u %w %x %s
    %p``; sets of those, without ``^``; each optionally followed by ``*``,
    ``+``, ``?`` or ``-``. Every item matches one ASCII byte, so matching
    bytes (Lua) and code points (regex) agree; ``-`` is lazy, which can't
    change whether there is a match. Anything else, such as ``.``, negated
    classes and sets, ``%b``, ``%f`` or captures, is refused."""
    if not pattern.isascii():
        return None
    out: list[str] = []
    i, end = 0, len(pattern)
    if pattern.startswith("^"):
        out.append("^")
        i = 1
    anchored_end = end > i and pattern.endswith("$") and not _escaped(pattern, end - 1)
    if anchored_end:
        end -= 1
    while i < end:
        c = pattern[i]
        if c == "%":
            if i + 1 >= end:
                return None
            e = pattern[i + 1]
            if e in _LUA_CLASSES:
                item = f"[{_LUA_CLASSES[e]}]"
            elif not e.isalnum() and e.isprintable():
                item = _regex_literal(e)
            else:
                return None
            i += 2
        elif c == "[":
            close = _set_end(pattern, i, end)
            if close is None:
                return None
            body = _lua_set(pattern[i + 1:close])
            if body is None:
                return None
            item = f"[{body}]"
            i = close + 1
        elif c in _LUA_MAGIC or not c.isprintable():
            return None
        else:
            item = _regex_literal(c)
            i += 1
        if i < end and pattern[i] in "*+?-":
            item += "*?" if pattern[i] == "-" else pattern[i]
            i += 1
        out.append(item)
    if anchored_end:
        out.append("$")
    return "".join(out)


def _escaped(pattern: str, index: int) -> bool:
    n = 0
    while index - 1 - n >= 0 and pattern[index - 1 - n] == "%":
        n += 1
    return n % 2 == 1


def _set_end(pattern: str, start: int, end: int) -> int | None:
    i = start + 1
    while i < end:
        if pattern[i] == "%":
            i += 2
            continue
        if pattern[i] == "]" and i > start + 1:
            return i
        i += 1
    return None


def _lua_set(body: str) -> str | None:
    if not body or body.startswith("^"):
        return None
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "%":
            if i + 1 >= len(body):
                return None
            e = body[i + 1]
            if e in _LUA_CLASSES:
                out.append(_LUA_CLASSES[e])
            elif not e.isalnum() and e.isprintable():
                out.append("\\" + e)
            else:
                return None
            i += 2
        elif i + 2 < len(body) and body[i + 1] == "-":
            lo, hi = c, body[i + 2]
            if not (lo.isalnum() and hi.isalnum() and lo <= hi) or hi == "%":
                return None
            out.append(f"{lo}-{hi}")
            i += 3
        elif c.isprintable():
            out.append(c if _REGEX_SAFE.fullmatch(c) else "\\" + c)
            i += 1
        else:
            return None
    return "".join(out)


# --- queries ------------------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>;[^\n]*)
  | (?P<string>"(?:[^"\\]|\\.)*")
  | (?P<open>[(\[])
  | (?P<close>[)\]])
  | (?P<capture>@[A-Za-z0-9_.\-]+)
  | (?P<predicate>\#[A-Za-z0-9_.\-?!]+)
  | (?P<atom>[^\s()\[\]";@\#\x00-\x1f\x7f]+)
""", re.VERBOSE | re.DOTALL)


@dataclass(frozen=True, slots=True)
class Token:
    kind: str
    text: str
    line: int  # 1-based


def tokenize(text: str) -> list[Token]:
    tokens: list[Token] = []
    pos, line = 0, 1
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.lastgroup is None:
            raise VendorError(f"line {line}: can't read {text[pos:pos + 20]!r}")
        tokens.append(Token(m.lastgroup, m.group(), line))
        line += m.group().count("\n")
        pos = m.end()
    return tokens


def patterns(tokens: Sequence[Token]) -> list[tuple[int, int]]:
    """``(first, last)`` token indices of each top-level pattern: a node
    followed by its quantifiers and captures."""
    spans: list[tuple[int, int]] = []
    depth, start, last, complete = 0, -1, -1, False
    for i, t in enumerate(tokens):
        if t.kind in ("ws", "comment"):
            continue
        if depth == 0:
            if t.kind == "capture" or (t.kind == "atom" and t.text in ("*", "+", "?")):
                if start < 0 or not complete:
                    raise VendorError(f"line {t.line}: {t.text} without a node")
                last = i
                continue
            if t.kind in ("close", "predicate"):
                raise VendorError(f"line {t.line}: unexpected {t.text}")
            if start >= 0:
                spans.append((start, last))
            start, last, complete = i, i, t.kind != "open"
            depth = 1 if t.kind == "open" else 0
            continue
        depth += {"open": 1, "close": -1}.get(t.kind, 0)
        last = i
        complete = depth == 0
    if depth:
        raise VendorError("unbalanced brackets")
    if start >= 0:
        spans.append((start, last))
    return spans


@dataclass
class Normalised:
    text: str
    renamed: dict[str, str] = field(default_factory=dict)
    translated: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)


def _unquote(s: str) -> str:
    out, i = [], 1
    while i < len(s) - 1:
        if s[i] == "\\" and i + 1 < len(s) - 1:
            out.append({"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(s[i + 1], s[i + 1]))
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _translate(tokens: list[Token], index: int) -> tuple[int, str] | None:
    """For the predicate at ``index``: the index of its pattern argument and
    the translated string token, when it translates exactly."""
    args: list[tuple[int, Token]] = []
    for at in range(index + 1, len(tokens)):
        t = tokens[at]
        if t.kind == "close":
            break
        if t.kind not in ("ws", "comment"):
            args.append((at, t))
    if [t.kind for _, t in args] != ["capture", "string"]:
        return None
    at, string = args[1]
    regex = lua_to_regex(_unquote(string.text))
    return None if regex is None else (at, _quote(regex))


def normalise(text: str) -> Normalised:
    """``text`` with current capture names and only ``SUPPORTED`` predicates
    (see the module docstring). Raises VendorError for text it can't read."""
    tokens = tokenize(text)
    result = Normalised("")
    replaced: dict[int, str] = {}
    drop: dict[int, tuple[int, str]] = {}  # first token -> (last token, comment)
    for first, last in patterns(tokens):
        span = range(first, last + 1)
        reasons, swaps = [], {}
        for i in span:
            t = tokens[i]
            if t.kind != "predicate":
                continue
            name = t.text[1:]
            if name in SUPPORTED:
                continue
            translation = _translate(tokens, i) if name in TRANSLATED else None
            if translation is None:
                reasons.append(name)
                continue
            at, string = translation
            swaps[i], swaps[at] = "#" + TRANSLATED[name], string
            result.translated.append({"line": t.line, "from": f"#{name} {tokens[at].text}",
                                      "to": f"#{TRANSLATED[name]} {string}"})
        if reasons:
            names = ", ".join(f"#{r}" for r in sorted(set(reasons)))
            drop[first] = (last, f"; kelpye: dropped a pattern using {names}, which kelpye doesn't apply")
            result.dropped.append({"line": tokens[first].line, "predicates": sorted(set(reasons))})
        else:
            replaced.update(swaps)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if i in drop:
            last, comment = drop[i]
            out.append(comment)
            i = last + 1
            continue
        t = tokens[i]
        if i in replaced:
            out.append(replaced[i])
        elif t.kind == "capture":
            new = rename(t.text[1:])
            if new != t.text[1:]:
                result.renamed[t.text[1:]] = new
            out.append("@" + new)
        else:
            out.append(t.text)
        i += 1
    result.text = "".join(out)
    return result


def captures(text: str) -> set[str]:
    """The capture names (without ``@``) ``text`` uses, predicates included."""
    return {t.text[1:] for t in tokenize(text) if t.kind == "capture"}


def predicates(text: str) -> set[str]:
    return {t.text[1:] for t in tokenize(text) if t.kind == "predicate"}


# --- the archive --------------------------------------------------------------------------------


class _Capped(io.RawIOBase):
    """Reads ``stream`` and raises once more than ``limit`` bytes came out."""

    def __init__(self, stream: IO[bytes], limit: int) -> None:
        self._stream, self._left = stream, limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self._stream.read(len(buffer))
        self._left -= len(data)
        if self._left < 0:
            raise VendorError("the archive unpacks to more than the cap")
        buffer[: len(data)] = data
        return len(data)


def read_members(stream: IO[bytes], wanted: Iterable[str], *, max_bytes: Mapping[str, int] | None = None
                 ) -> dict[str, bytes]:
    """The wanted members of the tar ``stream``, read into memory, never
    onto disk by their archive names. Each must be a regular file, appear
    once and be at most its cap (``max_bytes``, else ``MAX_MEMBER_BYTES``).
    Missing members are left out."""
    wanted = set(wanted)
    caps = max_bytes or {}
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            if member.name not in wanted:
                continue
            if member.name in found:
                raise VendorError(f"{member.name} appears twice in the archive")
            if not member.isreg():
                raise VendorError(f"{member.name} isn't a regular file in the archive")
            cap = caps.get(member.name, MAX_MEMBER_BYTES)
            if member.size > cap:
                raise VendorError(f"{member.name} is over {cap} bytes")
            f = tar.extractfile(member)
            assert f is not None
            found[member.name] = f.read(cap + 1)
    return found


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not newurl.startswith("https://"):
            raise VendorError(f"refusing a redirect off https: {newurl[:80]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, to: Path) -> None:
    opener = urllib.request.build_opener(_HttpsOnly())
    with opener.open(url, timeout=120) as r, open(to, "wb") as f:
        total = 0
        while chunk := r.read(1 << 20):
            total += len(chunk)
            if total > MAX_ARCHIVE_BYTES:
                raise VendorError(f"{url} is over {MAX_ARCHIVE_BYTES} bytes")
            f.write(chunk)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def unpack(archive: Path, wanted: Iterable[str]) -> dict[str, bytes]:
    if shutil.which("zstd") is None:
        raise VendorError("zstd isn't on PATH (Python 3.13 can't read .zst)")
    proc = subprocess.Popen(["zstd", "-d", "-c", "-q", "--memory=256MB", "--", str(archive)],
                            stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    assert proc.stdout is not None
    try:
        stream = io.BufferedReader(_Capped(proc.stdout, MAX_UNPACKED_BYTES), 1 << 20)
        return read_members(stream, wanted, max_bytes={LOCK_MEMBER: MAX_LOCK_BYTES})
    finally:
        proc.stdout.close()
        proc.kill()
        proc.wait()


# --- vendoring ----------------------------------------------------------------------------------


def _source(lock: Mapping[str, Any], language: str) -> dict[str, Any]:
    entry = lock["languages"].get(language)
    if entry is None:
        raise VendorError(f"{language} isn't in the pack")
    grammar = lock["grammars"][entry["grammar"]]
    return {
        "path": f"parsers/{language}/queries/{QUERY_FILE}",
        "repo": grammar["repo"],
        "rev": grammar["rev"],
        "directory": grammar.get("directory"),
        "license": grammar.get("license"),
        "patches": grammar.get("patches", []),
    }


def _write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


def vendor(languages: Sequence[str], members: Mapping[str, bytes], out: Path) -> dict[str, Any]:
    """Writes each language's query and licence under ``out`` and returns
    their provenance entries."""
    lock = json.loads(members[LOCK_MEMBER])
    entries: dict[str, Any] = {}
    for language in languages:
        sources, texts, licences = [], [], []
        for part in COMPOSE.get(language, (language,)):
            source = _source(lock, part)
            raw = members.get(source["path"])
            licence = members.get(f"parsers/{part}/LICENSE")
            if raw is None or licence is None:
                raise VendorError(f"the archive has no {source['path']} or its LICENSE")
            source["sha256"] = hashlib.sha256(raw).hexdigest()
            sources.append(source)
            texts.append((source["path"], raw.decode("utf-8")))
            licences.append(f"{source['repo']} at {source['rev']}:\n\n{licence.decode('utf-8').strip()}\n")
        normalised = [normalise(text) for _, text in texts]
        header = [f"; Vendored from {PACK} {PACK_VERSION} by scripts/vendor_highlight_queries.py, which",
                  "; renamed legacy captures and dropped unsupported predicates (provenance.json).",
                  "; Edits here are overwritten: add patterns through a user or Plugin query instead."]
        body = []
        for (path, _), n in zip(texts, normalised, strict=True):
            body.append(f"; --- {path}\n\n{n.text.strip()}\n" if len(texts) > 1 else f"\n{n.text.strip()}\n")
        text = "\n".join(header) + "\n" + "\n".join(body)
        leftover = sorted(c for c in captures(text) if legacy_prefix(c) is not None)
        if leftover:
            raise VendorError(f"{language}: still legacy after renaming: {leftover}")
        _write(out / language / QUERY_FILE, text)
        _write(out / language / "LICENSE", "\n".join(licences))
        entries[language] = {
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "sources": sources,
            "renamed": dict(sorted({k: v for n in normalised for k, v in n.renamed.items()}.items())),
            "translated": [t for n in normalised for t in n.translated],
            "dropped": [d for n in normalised for d in n.dropped],
        }
    return entries


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("languages", nargs="*", default=list(STARTER))
    parser.add_argument("--archive", type=Path, help=f"a local {ARCHIVE} (verified like a download)")
    args = parser.parse_args(argv)
    languages = list(dict.fromkeys(args.languages))
    for language in languages:
        if not LANGUAGE.match(language):
            parser.error(f"not a grammar name: {language!r}")
    wanted = {LOCK_MEMBER}
    for language in languages:
        for part in COMPOSE.get(language, (language,)):
            wanted |= {f"parsers/{part}/queries/{QUERY_FILE}", f"parsers/{part}/LICENSE"}
    with tempfile.TemporaryDirectory(prefix="kelpye-vendor-") as scratch:
        archive = args.archive
        if archive is None:
            archive = Path(scratch) / ARCHIVE
            print(f"downloading {ARCHIVE_URL}", file=sys.stderr)
            download(ARCHIVE_URL, archive)
        digest = sha256(archive)
        if digest != ARCHIVE_SHA256:
            raise VendorError(f"{archive} has SHA-256 {digest}, not the pinned {ARCHIVE_SHA256}")
        members = unpack(archive, wanted)
    entries = vendor(languages, members, QUERIES)
    provenance_path = QUERIES / PROVENANCE
    old = json.loads(provenance_path.read_text()) if provenance_path.exists() else {}
    if old.get("pack", {}).get("sha256") != ARCHIVE_SHA256:
        stale = sorted(set(old.get("languages", {})) - set(entries))
        if stale:
            raise VendorError(f"vendored from another archive; vendor these too: {' '.join(stale)}")
    provenance = {
        "tool": "scripts/vendor_highlight_queries.py",
        "pack": {"name": PACK, "version": PACK_VERSION, "archive": ARCHIVE_URL, "sha256": ARCHIVE_SHA256},
        "languages": dict(sorted({**old.get("languages", {}), **entries}.items())),
    }
    _write(provenance_path, json.dumps(provenance, indent=2) + "\n")
    for language, entry in entries.items():
        print(f"{language}: {len(entry['renamed'])} renamed, {len(entry['translated'])} translated, "
              f"{len(entry['dropped'])} dropped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except VendorError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
