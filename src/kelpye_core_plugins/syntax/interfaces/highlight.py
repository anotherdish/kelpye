"""Syntax highlighting, the ``syntax`` Plugin's ViewDecorator: Captures of a
Highlight Query (CONTEXT.md) over a Syntax Document, drawn as Faces.

Which Buffers. A Buffer is highlighted when ``syntax.enabled`` is true at
it, its file name (its Location's, else its name) matches an entry of
``syntax.languages`` (``LanguageEntry.matches`` with
``GrammarLoader.detect``, first match wins) whose Grammar is installed,
some Highlight Query part exists for that Grammar, and it has
``Buffer.shared_text`` (so never a masked one). Its Syntax Document
(``kelpye._native.SyntaxDocument``) is opened the first time a View of it
is decorated, with ``syntax.max_file_bytes`` and ``syntax.parse_budget_ms``
as they are then (reopened when either changes), and closed with the
Buffer. Only the document enforces ``max_file_bytes``, so a Buffer edited
back under it is highlighted again. Parsing past the budget moves to a
native worker; the View shows the edited previous tree meanwhile, and when
the parse lands the Plugin emits ``SyntaxParsed``, which schedules a new
Frame.

Captures to Faces (``face_for_capture``). A Capture such as
``keyword.control.import`` is drawn with the longest declared Face among
``keyword-control-import``, ``keyword-control`` and ``keyword``; a Capture
with none, a name starting with ``_``, or characters a Face name can't
hold, draws nothing and never hides another Capture. The roots are the
core's syntax Faces (``core_settings``) and this Plugin's ``FACES``, each
inheriting a core root; other Plugins and Themes may declare finer Faces
(``keyword-control-import``, inheriting ``keyword``). Captures are mapped
again whenever Face declarations change.

Patterns using predicates the engine doesn't apply are disabled, among
them ``#is?``/``#is-not? local``: there is no locals tracking, so some
variables (parameters, globals) that a locals-aware editor colours apart
draw with their general Capture.

Capture names are nvim-treesitter's current ones, whose first segment is in
``CAPTURE_ROOTS``. Older names (``@conditional``, ``@text.title``) are not
translated: like any unknown name they draw nothing, and
``ComposedQuery.unknown`` lists them so ``syntax-at-point-describe`` shows
them. Only the shipped queries are renamed, once, when they are vendored.

Highlight Query parts, lowest precedence first (``compose``):

1. ``base``: the query the ``QueryProvider`` ships for the Grammar, read
   from ``BASE_QUERIES``.
2. ``plugin``: parts contributed through ``Highlighting.contribute``, in
   the order they were contributed; removed when their owner unloads.
3. ``user``: ``<config_dir>/queries/<grammar>/highlights.scm``.

A part extends the parts below it unless it replaces them: a contributed
part says so with ``replace``, a user file replaces unless one of its
leading comment lines is ``; extends`` (Neovim's modeline, any number of
``;``). The parts in use are joined in order, so a later pattern wins a
tie (native/src/interfaces/syntax.rs, Precedence). A part that doesn't
compile is left out and reported (a WARNING notification and
``ComposedQuery.dropped``), and the rest is used. Queries are composed and
compiled again after a load (``config-reload``) or a contribution change.

Provenance. ``syntax-at-point-describe`` and the Agent Tool
``agent-syntax-at-point-describe`` (read-only) say, for one position: the Buffer's
Grammar, the Syntax Document's state, every Capture there in precedence
order with the Face it maps to and how (``CaptureFace.tried``), the face
chain that Face is built from, the query part and line its pattern was
written at (``CaptureAt.source``), which one is drawn, the query parts in use with where each came from, and the
unknown Capture names each part uses (``ComposedQuery.unknown``).
``face-describe`` then explains the Face. Neither includes query text.

Spans: the native ``native.syntax.*`` spans (Grammar name as Label) hang
under the Frame build or Command that asked.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.runtime.events import Event
from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.ui.style import Face, Style
from kelpye_core_plugins.syntax.interfaces import PLUGIN, GrammarName, SyntaxParsed as SyntaxParsed

if TYPE_CHECKING:
    from kelpye._native import SyntaxState
    from kelpye.interfaces.runtime.extension import Registrar
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.text.text import Position
    from kelpye.interfaces.ui.decoration import Span
    from kelpye.interfaces.ui.view import View

DESCRIBE = "syntax-at-point-describe"
AGENT_DESCRIBE = "agent-syntax-at-point-describe"  # {"line": int, "col": int}: the active View's Buffer
QUERY_FILE = "highlights.scm"
BASE_QUERIES = Path(__file__).resolve().parent.parent / "queries"
"""The shipped queries, ``<grammar>/highlights.scm``, vendored from
tree-sitter-language-pack by scripts/vendor_highlight_queries.py with
current capture names and only applied predicates; ``provenance.json``
there says where each came from, ``<grammar>/LICENSE`` its licence."""

CAPTURE_ROOTS = frozenset({
    # the core's syntax Faces
    "comment", "keyword", "string", "number", "constant", "function", "type", "property", "module",
    "attribute", "tag", "variable", "operator", "punctuation", "markup", "diff",
    # this Plugin's FACES
    "boolean", "character", "constructor", "label",
    # current names no Face is declared for until a Plugin or Theme declares one
    "embedded", "none", "spell", "nospell", "conceal",
})
"""First segments of the Capture names kelpye knows; a Capture with any
other (``conditional``, ``text``) is ``unknown``. Names starting with ``_``
are the query's own and never unknown."""
MAX_QUERY_BYTES = 1 << 20
"""The longest query part read or contributed; a longer one is refused."""

EXTENDS = re.compile(r";+\s*extends\s*\Z")
"""A leading comment line that makes a user query file extend, not replace."""

type QueryOrigin = Literal["base", "plugin", "user"]


@dataclass(frozen=True, slots=True)
class QueryPart:
    """One piece of a Grammar's Highlight Query. ``owner``: the contributing
    Plugin for ``plugin``, the provider's name for ``base``, None for
    ``user``; ``path``: the file it was read from, if any."""

    grammar: GrammarName
    origin: QueryOrigin
    text: str
    replace: bool = False
    owner: str | None = None
    path: Path | None = None


@dataclass(frozen=True, slots=True)
class DroppedPart:
    """A part left out because it didn't compile; ``row`` and ``column`` are
    0-based in that part."""

    part: QueryPart
    kind: str
    row: int
    column: int
    reason: str


@dataclass(frozen=True, slots=True)
class ComposedQuery:
    """A Grammar's Highlight Query as compiled: ``parts`` in use, lowest
    precedence first, and the ones ``dropped``. ``disabled`` lists
    ``(part, row, predicate)`` for patterns that never match because their
    predicate isn't applied; ``unknown`` lists ``(part, capture)``, in part
    order then by name, for Captures whose first segment isn't in
    ``CAPTURE_ROOTS``, such as legacy ``conditional``."""

    grammar: GrammarName
    parts: tuple[QueryPart, ...]
    dropped: tuple[DroppedPart, ...] = ()
    disabled: tuple[tuple[QueryPart, int, str], ...] = ()
    unknown: tuple[tuple[QueryPart, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CaptureFace:
    """How a Capture maps to a Face: ``tried`` are the candidates longest
    first, ending at ``face``, the first one declared."""

    capture: str
    face: Face
    tried: tuple[Face, ...]


@dataclass(frozen=True, slots=True)
class CaptureAt:
    """One Capture at a position. ``face`` None: it draws nothing.
    ``part`` and ``row`` (0-based in that part) are where the pattern that
    made it was written."""

    capture: str
    face: CaptureFace | None
    drawn: bool
    part: QueryPart | None = None
    row: int | None = None

    @property
    def source(self) -> str:
        """Where its pattern was written, for people: ``user
        /path/highlights.scm:12``, ``tree-sitter-language-pack 2.2.0
        python/highlights.scm:40`` or ``plugin <owner>:3``."""
        if self.part is None or self.row is None:
            return "unknown"
        line = self.row + 1
        if self.part.origin == "user":
            return f"user {self.part.path}:{line}"
        if self.part.origin == "base":
            return f"{self.part.owner} {self.part.grammar}/{QUERY_FILE}:{line}"
        return f"plugin {self.part.owner}:{line}"


@dataclass(frozen=True, slots=True)
class SyntaxAt:
    """What ``syntax-at-point-describe`` reports. ``state`` is the Syntax
    Document's, or why there is none: ``disabled`` (``syntax.enabled``),
    ``no-grammar`` (no ``syntax.languages`` entry matches),
    ``not-installed``, ``no-query``, ``masked``; ``too-large`` is the
    document's own.
    ``captures``: lowest precedence first."""

    buffer: str
    grammar: GrammarName | None
    state: SyntaxState | Literal["disabled", "no-grammar", "not-installed", "no-query", "masked"]
    revision: int | None
    tree_revision: int | None
    captures: tuple[CaptureAt, ...]
    query: ComposedQuery | None


_SEGMENT = re.compile(r"[a-z0-9]+\Z")


def face_for_capture(capture: str, declared: Callable[[Face], bool]) -> CaptureFace | None:
    """The Face ``capture`` is drawn with, given which Faces are declared,
    or None if it draws nothing."""
    segments = capture.split(".")
    if not all(_SEGMENT.match(s) for s in segments):
        return None
    tried: list[Face] = []
    for n in range(len(segments), 0, -1):
        candidate = "-".join(segments[:n])
        tried.append(candidate)
        if declared(candidate):
            return CaptureFace(capture, candidate, tuple(tried))
    return None


def compose(parts: Sequence[QueryPart]) -> tuple[QueryPart, ...]:
    """The parts in use, from ``parts`` ordered base, then contributions in
    order, then the user's: everything from the last ``replace`` on."""
    last = max((i for i, p in enumerate(parts) if p.replace), default=0)
    return tuple(parts[last:])


def user_part(config_dir: Path, grammar: GrammarName) -> QueryPart | None:
    """The user's query file for ``grammar``, if there is one: ``replace``
    unless a leading comment line matches ``EXTENDS``. ValueError for a
    name that isn't a ``GrammarName``, a file over ``MAX_QUERY_BYTES`` or
    not UTF-8."""
    from kelpye_core_plugins.syntax.interfaces import GRAMMAR_NAME

    if not isinstance(grammar, str) or not GRAMMAR_NAME.match(grammar):
        raise ValueError(f"not a grammar name: {grammar!r:.60}")
    path = config_dir / "queries" / grammar / QUERY_FILE
    try:
        with path.open("rb") as f:
            data = f.read(MAX_QUERY_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_QUERY_BYTES:
        raise ValueError(f"{path} is over {MAX_QUERY_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{path} isn't UTF-8: {e}") from None
    extends = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if not line.startswith(";"):
            break
        extends = extends or bool(EXTENDS.match(line))
    return QueryPart(grammar, "user", text, replace=not extends, path=path)


class QueryProvider(ABC):
    """Where ``base`` Highlight Query parts come from: the Plugin's is
    ``implementations.queries.VendoredQueries``, over ``BASE_QUERIES``. The
    rest of highlighting doesn't depend on which provider is used."""

    @property
    @abstractmethod
    def name(self) -> str:
        """For provenance, e.g. ``tree-sitter-language-pack 2.2.0``."""
        ...

    @abstractmethod
    def highlights(self, grammar: GrammarName) -> QueryPart | None:
        """The base part for ``grammar``, or None. Never fetches.
        ValueError for a name that isn't a ``GrammarName``."""
        ...


class Highlighting(ABC):
    """The ``syntax`` Plugin's highlighting Service, provided at GLOBAL."""

    @abstractmethod
    def contribute(self, registrar: Registrar, grammar: GrammarName, text: str, *, replace: bool = False) -> None:
        """Add a ``plugin`` part for ``grammar`` owned by ``registrar``'s
        owner, removed when that owner unloads. Compiled with the rest when
        next needed; a part that doesn't compile is dropped, not raised.
        ValueError for a name that isn't a ``GrammarName`` or text over
        ``MAX_QUERY_BYTES``."""
        ...

    @abstractmethod
    def query(self, grammar: GrammarName) -> ComposedQuery | None:
        """The Grammar's composed query, compiling it if needed; None if no
        part exists or the Grammar isn't installed."""
        ...

    @abstractmethod
    def grammar_for(self, buffer: Buffer) -> GrammarName | None:
        """The Grammar ``buffer`` is highlighted with, by its file name (its
        Location's, else its name) and ``syntax.languages``, installed or
        not."""
        ...

    @abstractmethod
    def decorate(self, view: View, first_line: int, last_line: int) -> Sequence[Span]:
        """The Spans the ViewDecorator draws for those lines."""
        ...

    @abstractmethod
    def describe(self, view: View, at: Position) -> SyntaxAt:
        """What highlights ``at`` in ``view``'s Buffer."""
        ...


def _int_in(low: int, high: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"an integer from {low} to {high}, not {value!r:.40}")
        return value

    return check


MAX_FILE_BYTES: Setting[int] = Setting(
    f"{PLUGIN}.max_file_bytes", int, 8 << 20,
    "Buffers longer than this many bytes aren't parsed, so aren't highlighted.",
    read_at="buffer", validate=_int_in(0, (1 << 32) - 1),
)
PARSE_BUDGET_MS: Setting[int] = Setting(
    f"{PLUGIN}.parse_budget_ms", int, 20,
    "How long a parse may hold up drawing before it moves to a background thread, which redraws when done.",
    read_at="global", validate=_int_in(0, 1000),
)

SETTINGS = (MAX_FILE_BYTES, PARSE_BUDGET_MS)

# Roots for current capture names no core Face covers, each inheriting a core root.
FACES = (
    face("boolean", Style(inherit=("constant",)), "Boolean literals (capture @boolean)."),
    face("character", Style(inherit=("string",)), "Character literals (capture @character)."),
    face("constructor", Style(inherit=("type",)), "Constructors (capture @constructor)."),
    face("label", Style(inherit=("property",)), "Labels (capture @label)."),
)
