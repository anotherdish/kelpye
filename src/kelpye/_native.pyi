"""Types of the Rust extension (native/). Keep in step with
native/src/implementations/python.
"""

from collections.abc import Callable, Sequence
from typing import Literal, final

from kelpye.interfaces.text.text import Position, PositionEncoding, Range
from kelpye.interfaces.text.undo import Batch

@final
class RopeText:
    """An immutable ``Text`` (kelpye.interfaces.text.text). Positions are
    read as 64-bit, so one past 32 bits follows the protocol: ``clamp``
    clamps it, ``offset_of`` and ``slice`` raise ValueError."""

    @property
    def line_count(self) -> int: ...
    def line(self, index: int) -> str: ...
    def lines(self, start: int, stop: int) -> list[str]: ...
    def slice(self, range: Range) -> str: ...
    def offset_of(self, pos: Position) -> int: ...
    def position_at(self, offset: int) -> Position: ...
    def clamp(self, pos: Position) -> Position: ...
    def to_units(self, positions: Sequence[Position], encoding: PositionEncoding) -> list[tuple[int, int]]: ...
    def from_units(self, units: Sequence[tuple[int, int]], encoding: PositionEncoding) -> list[Position]: ...
    def applied(self, batch: Batch) -> RopeText: ...

@final
class RopeStorage:
    """The ``TextStorage`` of every Buffer (implementations.core.interfaces.storage).
    Rust consumers share its text without copying it (native/src/interfaces/text.rs).
    Positions are read as in ``RopeText``; ``apply`` raises ValueError for
    one past 32 bits. A masked Buffer's plaintext never goes in one
    (``MaskedStorage``).
    """

    def __init__(self, text: str = "") -> None: ...
    def apply(self, batch: Batch) -> Batch: ...
    def snapshot(self) -> RopeText: ...
    def shared_text(self) -> SharedText:
        """This storage's text for Rust engines."""
    @property
    def line_count(self) -> int: ...
    def line(self, index: int) -> str: ...
    def lines(self, start: int, stop: int) -> list[str]: ...
    def slice(self, range: Range) -> str: ...
    def offset_of(self, pos: Position) -> int: ...
    def position_at(self, offset: int) -> Position: ...
    def clamp(self, pos: Position) -> Position: ...
    def to_units(self, positions: Sequence[Position], encoding: PositionEncoding) -> list[tuple[int, int]]: ...
    def from_units(self, units: Sequence[tuple[int, int]], encoding: PositionEncoding) -> list[Position]: ...
    def applied(self, batch: Batch) -> RopeText: ...

@final
class SharedText:
    """A ``RopeStorage``'s text as Rust engines follow it: read-only, always
    its latest revision, holding no Python object. ``Buffer.shared_text``
    hands it out; a masked Buffer has none."""

    @property
    def revision(self) -> int:
        """0 as created; each applied non-empty batch adds 1."""

type NativeAttr = tuple[str, int | float | bool | str]  # str: a Label (native/src/interfaces/trace.rs)

type NativeSpan = tuple[
    int,  # id, unique among native spans while recording
    int | None,  # parent: another native span's id, or None for one directly under the anchor
    int,  # anchor trace_id: the Python span the native span hangs under
    int,  # anchor span_id
    str,  # name, "native.<engine>.<op>"
    int,  # start_ns, on time.monotonic_ns
    int,  # duration_ns
    tuple[NativeAttr, ...],  # numbers, flags and Labels
    bool,  # failed
]

def trace_start(now_ns: int, max_spans: int, anchor: Callable[[], tuple[int, int] | None]) -> None:
    """Clear and start recording native spans, keeping at most ``max_spans``
    (oldest dropped first). ``now_ns`` is ``time.monotonic_ns()``.
    ``anchor()`` is called on the calling thread when Python calls an
    instrumented method, and returns the active span's ``(trace_id,
    span_id)``, or None to record nothing for that call (no span, or a
    secret Prompt). Starting while recording starts over.

    If ``anchor()`` raises, that call runs unrecorded and the error is
    never raised into it: the first such error of a recording is reported
    through ``sys.unraisablehook``, later ones are dropped.
    """

def trace_stop() -> None:
    """Stop recording; what was recorded stays drainable."""

def drain_spans() -> list[NativeSpan]:
    """Take every native span recorded so far, in the order they finished."""

type FlexNode = tuple[int, int, int, float, float, int]
"""``(parent, kind, gap, grow, shrink, basis)``: ``parent`` the index of an
earlier split node, -1 for the root; ``kind`` 0 leaf, 1 row, 2 column."""

def flex_layout(nodes: Sequence[FlexNode], width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Lay out a flex tree (native/src/interfaces/flex.rs), ``nodes`` in
    preorder: one absolute ``(top, left, width, height)`` per node, in
    order. ValueError for an invalid tree."""

type FailureKind = Literal[
    "invalid-name", "invalid-source", "unknown", "not-installed", "network", "integrity", "cache", "load"
]
type TrustKind = Literal["embedded", "stale-table", "custom-manifest"]
type NativeTrust = tuple[TrustKind, str]  # the kind, and its versions for people ("" for custom-manifest)
type NativeOrigin = tuple[
    str,  # source: "release", an https URL or an absolute path
    NativeTrust,
    str,  # bundle SHA-256
]
type NativeGrammar = tuple[
    str,  # name
    str | None,  # the installed library's SHA-256, None if not installed
    NativeOrigin | None,  # None: not installed by a kelpye store
    str | None,  # license (SPDX)
    str | None,  # upstream repository
    str | None,  # upstream revision
]
type NativeInventory = tuple[
    str,  # pack version
    NativeTrust,
    str,  # cache directory libraries are loaded from
    tuple[NativeGrammar, ...],  # every Grammar the build knows, by name
]
type NativeInstall = tuple[
    str,  # source
    NativeTrust,
    str | None,  # bundle SHA-256, None if nothing was fetched
    tuple[tuple[str, str], ...],  # (name, library SHA-256) per Grammar asked for
]

class GrammarError(Exception):
    """Raised by every ``GrammarStore`` method; ``kind`` says how it failed
    (native/src/interfaces/grammar.rs ``GrammarError``) and ``str()`` is
    ``"<kind>: <reason>"``. ValueError for a ``kind`` that isn't one."""

    def __init__(self, kind: FailureKind, reason: str) -> None: ...
    @property
    def kind(self) -> FailureKind: ...
    @property
    def reason(self) -> str: ...

@final
class GrammarStore:
    """One tree-sitter grammar cache (native/src/interfaces/grammar.rs). Every
    method blocks and releases the GIL; ``install`` uses the network, so run
    it on a worker thread. ``cache_dir`` is a base directory, None for the
    pack's default cache root. Raises GrammarError.
    """

    def __init__(self, cache_dir: str | None = None) -> None: ...
    def trust(self) -> NativeTrust: ...
    def inventory(self) -> NativeInventory: ...
    def install(
        self, names: Sequence[str], source: str | None = None, *, require_embedded: bool = False
    ) -> NativeInstall:
        """``source``: None for the release this build installs from, an
        ``https://`` URL of a directory serving its assets, or an absolute
        path of a directory holding them. ``require_embedded``: refuse
        (``"integrity"``) a bundle verified with any other trust, checked
        when it is verified."""
    def load(self, name: str) -> int:
        """Verify and load an installed Grammar, never downloading; its
        tree-sitter ABI version."""
    def clean(self) -> list[str]:
        """Remove every installed Grammar; the names that were installed."""
    def loader(self) -> GrammarLoader:
        """The load-only handle over this store."""

@final
class GrammarLoader:
    """A ``GrammarStore``'s load-only side, for other Plugins and engines:
    no installing or cleaning. Raises GrammarError."""

    def inventory(self) -> NativeInventory: ...
    def load(self, name: str) -> int:
        """As ``GrammarStore.load``."""
    def detect(self, file_name: str) -> str | None:
        """The Grammar the pack uses for a file named ``file_name`` (no
        directory), by its extension or name, installed or not; None if
        none."""

type QueryErrorKind = Literal["syntax", "node-type", "field", "capture", "predicate", "structure", "language"]

class QueryError(Exception):
    """A highlight query that didn't compile (native/src/interfaces/syntax.rs
    ``QueryError``): ``row`` and ``column`` are 0-based, in the query's
    source; ``str()`` is ``"<kind> at <row+1>:<column+1>: <reason>"``."""

    def __init__(self, kind: QueryErrorKind, row: int, column: int, reason: str) -> None: ...
    @property
    def kind(self) -> QueryErrorKind: ...
    @property
    def row(self) -> int: ...
    @property
    def column(self) -> int: ...
    @property
    def reason(self) -> str: ...

@final
class HighlightQuery:
    """A compiled highlight query for one Grammar (``SyntaxEngine.compile``),
    shared by that Grammar's documents."""

    @property
    def grammar(self) -> str: ...
    @property
    def capture_names(self) -> tuple[str, ...]:
        """By index: what ``SyntaxDocument.highlights`` and ``captures_at``
        refer to."""
    @property
    def disabled_patterns(self) -> tuple[tuple[int, int, str], ...]:
        """(pattern, row, predicate) of each pattern that never matches
        because its predicate isn't applied (``#lua-match?`` ...)."""
    @property
    def pattern_rows(self) -> tuple[int, ...]:
        """The 0-based row of the source each pattern starts at, by pattern
        index (``captures_at``)."""
    def set_drawn(self, captures: Sequence[int]) -> None:
        """Which captures may win a run, by index; applies to every
        document's next ``highlights``. Names starting ``_`` never do."""

type SyntaxState = Literal["unparsed", "parsed", "stale", "too-large", "failed"]
type NativeSyntaxStatus = tuple[
    str,  # grammar
    int,  # text revision
    int | None,  # revision the tree was parsed at, None without a tree
    SyntaxState,
    int,  # text length in bytes
]

@final
class SyntaxDocument:
    """One Buffer's text parsed with one Grammar (native/src/interfaces/syntax.rs).
    Methods release the GIL, never raise for positions outside the text and
    never raise ``PanicException``."""

    @property
    def id(self) -> int: ...
    def highlights(self, first_line: int, last_line: int) -> tuple[int, int | None, bytes]:
        """``(revision, tree_revision, runs)`` for lines ``first_line`` to
        ``last_line`` inclusive, parsing for at most the budget first.
        ``runs`` is native-endian u32 in fives, ``(start_line, start_col,
        end_line, end_col, capture)`` with columns in code points: sorted,
        non-overlapping, each intersecting the lines asked for
        (``memoryview(runs).cast("I")``)."""
    def captures_at(self, line: int, col: int) -> tuple[tuple[int, int], ...]:
        """``(capture, pattern)`` for every capture whose node contains the
        character at ``(line, col)``, drawn or not, lowest precedence first;
        ``query.pattern_rows[pattern]`` is where that pattern was written."""
    def set_query(self, query: HighlightQuery) -> None:
        """Replace the query, keeping the tree. ValueError for another
        Grammar's query."""
    @property
    def query(self) -> HighlightQuery: ...
    def status(self) -> NativeSyntaxStatus: ...

@final
class SyntaxEngine:
    """Compiles highlight queries and opens ``SyntaxDocument``s; owns the
    worker threads that parse past the budget. Workers never call Python:
    a Python thread learns of their parses from ``wait_parsed``."""

    def __init__(self) -> None: ...
    def compile(self, loader: GrammarLoader, grammar: str, source: str) -> HighlightQuery:
        """Load ``grammar`` (never downloading) and compile ``source``
        against it. Raises GrammarError or QueryError."""
    def open(self, text: SharedText, query: HighlightQuery, *, max_bytes: int, budget_ms: int) -> SyntaxDocument:
        """Follow ``text`` from now on; nothing is parsed until asked for."""
    def wait_parsed(self, timeout: float) -> list[int]:
        """Block, without the GIL, until a worker parse lands or ``timeout``
        seconds pass; the ids of documents whose worker parse landed since
        the last call, each once. ``[]`` at once after ``close``."""
    def close(self) -> None:
        """Stop the workers and wake ``wait_parsed``. Documents stay usable;
        a parse past the budget is then abandoned and tried again at the
        next call."""
