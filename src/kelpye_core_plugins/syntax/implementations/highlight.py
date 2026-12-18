"""The ``syntax`` Plugin's highlighting (``syntax/interfaces/highlight.py``)."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Literal

from kelpye import _native
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, LoadEnded
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.notification import Level
from kelpye_core_plugins.syntax.interfaces import (
    ENABLED,
    GRAMMAR_NAME,
    LANGUAGES,
    GrammarError,
    GrammarInstallEnded,
    GrammarName,
    GrammarsCleaned,
)
from kelpye_core_plugins.syntax.interfaces.highlight import (
    AGENT_DESCRIBE,
    DESCRIBE,
    MAX_FILE_BYTES,
    MAX_QUERY_BYTES,
    PARSE_BUDGET_MS,
    CaptureAt,
    CaptureFace,
    ComposedQuery,
    DroppedPart,
    Highlighting,
    QueryPart,
    QueryProvider,
    SyntaxAt,
    SyntaxParsed,
    compose,
    face_for_capture,
    user_part,
)

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.extension import Registrar
    from kelpye.interfaces.runtime.plugin import PluginApi
    from kelpye.interfaces.text.buffer import Buffer, BufferId
    from kelpye.interfaces.ui.style import Face
    from kelpye.interfaces.ui.view import View
    from kelpye_core_plugins.syntax.implementations.grammars import SyntaxGrammars

_CAPTURE = re.compile(r';[^\n]*|"(?:[^"\\]|\\.)*"|@([A-Za-z0-9_.\-]+)')
_WAIT_S = 1.0  # how long one wait for landed parses blocks a thread


def _captures(text: str) -> list[str]:
    """The capture names a query part uses, in order of first use."""
    return list(dict.fromkeys(m.group(1) for m in _CAPTURE.finditer(text) if m.group(1)))


@dataclass(slots=True)
class _Query:
    """A Grammar's compiled query, or why there is none."""

    why: Literal["ok", "not-installed", "no-query"]
    composed: ComposedQuery | None = None
    native: _native.HighlightQuery | None = None
    starts: tuple[int, ...] = ()  # each used part's first row in the joined source

    def source_of(self, pattern: int) -> tuple[QueryPart | None, int | None]:
        if self.native is None or self.composed is None or pattern >= len(self.native.pattern_rows):
            return None, None
        row = self.native.pattern_rows[pattern]
        i = max(k for k, start in enumerate(self.starts) if start <= row)
        return self.composed.parts[i], row - self.starts[i]


@dataclass(slots=True)
class _Doc:
    doc: _native.SyntaxDocument
    grammar: GrammarName
    native: _native.HighlightQuery
    limits: tuple[int, int]


def _join(parts: list[QueryPart]) -> tuple[str, tuple[int, ...]]:
    starts, row = [], 0
    for p in parts:
        starts.append(row)
        row += p.text.count("\n") + 1
    return "\n".join(p.text for p in parts), tuple(starts)


class SyntaxHighlighting(Highlighting):
    def __init__(self, api: PluginApi, grammars: SyntaxGrammars, provider: QueryProvider) -> None:
        self._api = api
        self._grammars = grammars
        self._provider = provider
        self._engine = _native.SyntaxEngine()
        self._contributions: list[QueryPart] = []
        self._queries: dict[GrammarName, _Query] = {}
        self._docs: dict[BufferId, _Doc] = {}
        self._detected: dict[str, GrammarName | None] = {}
        self._drawn: dict[int, tuple[int, ...]] = {}

    # --- queries ---------------------------------------------------------------------------------

    def contribute(self, registrar: Registrar, grammar: GrammarName, text: str, *, replace: bool = False) -> None:
        if not isinstance(grammar, str) or not GRAMMAR_NAME.match(grammar):
            raise ValueError(f"not a grammar name: {grammar!r:.60}")
        if len(text.encode()) > MAX_QUERY_BYTES:
            raise ValueError(f"a query part is at most {MAX_QUERY_BYTES} bytes")
        part = QueryPart(grammar, "plugin", text, replace=replace, owner=registrar.owner)
        self._contributions.append(part)
        self._queries.pop(grammar, None)

        async def until_unloaded() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                if part in self._contributions:
                    self._contributions.remove(part)
                    self._queries.pop(grammar, None)

        registrar.spawn_task(until_unloaded(), name=f"syntax query part for {grammar}")

    def invalidate(self) -> None:
        """Compose and compile every query again when next needed."""
        self._queries.clear()
        self._detected.clear()

    def _parts(self, grammar: GrammarName) -> list[QueryPart]:
        parts: list[QueryPart] = []
        base = self._provider.highlights(grammar)
        if base is not None:
            parts.append(base)
        parts += [p for p in self._contributions if p.grammar == grammar]
        config = self._api.config_dir
        if config is not None:
            try:
                user = user_part(config, grammar)
            except ValueError as e:
                self._api.notifications.notify(f"your {grammar} highlight query isn't used: {e}", Level.WARNING)
                user = None
            if user is not None:
                parts.append(user)
        return list(compose(parts))

    def _query(self, grammar: GrammarName) -> _Query:
        q = self._queries.get(grammar)
        if q is None:
            q = self._queries[grammar] = self._compile(grammar)
        return q

    def _compile(self, grammar: GrammarName) -> _Query:
        used = self._parts(grammar)
        if not used:
            return _Query("no-query")
        try:
            loader = self._grammars.store().loader()
        except GrammarError:
            return _Query("not-installed")
        dropped: list[DroppedPart] = []
        with self._api.span("syntax.compile", parts=len(used)):
            while used:
                source, starts = _join(used)
                try:
                    native = self._engine.compile(loader, grammar, source)
                except GrammarError:
                    return _Query("not-installed")
                except _native.QueryError as e:
                    i = max(k for k, start in enumerate(starts) if start <= e.row)
                    part = used.pop(i)
                    d = DroppedPart(part, e.kind, e.row - starts[i], e.column, e.reason)
                    dropped.append(d)
                    self._api.notifications.notify(f"a {grammar} highlight query part ({part.origin}"
                                                   f"{f' {part.owner}' if part.owner else ''}) is left out: "
                                                   f"{d.kind} at {d.row + 1}:{d.column + 1}: {d.reason}", Level.WARNING)
                    continue
                self._grammars.note_loaded(grammar)
                q = _Query("ok", ComposedQuery(grammar, tuple(used)), native, starts)
                disabled = []
                for pattern, _, predicate in native.disabled_patterns:
                    part, row = q.source_of(pattern)
                    if part is not None and row is not None:
                        disabled.append((part, row, predicate))
                q.composed = ComposedQuery(grammar, tuple(used), tuple(dropped), tuple(disabled), self._unknown(used))
                return q
        return _Query("ok", ComposedQuery(grammar, (), tuple(dropped)))

    @staticmethod
    def _unknown(parts: list[QueryPart]) -> tuple[tuple[QueryPart, str], ...]:
        from kelpye_core_plugins.syntax.interfaces.highlight import CAPTURE_ROOTS

        return tuple((p, name) for p in parts for name in sorted(_captures(p.text))
                     if not name.startswith("_") and name.split(".")[0] not in CAPTURE_ROOTS)

    def query(self, grammar: GrammarName) -> ComposedQuery | None:
        return self._query(grammar).composed

    # --- Buffers ---------------------------------------------------------------------------------

    def _detect(self, file_name: str) -> GrammarName | None:
        if file_name not in self._detected:
            try:
                detected = self._grammars.store().loader().detect(file_name)
            except GrammarError:
                detected = None
            self._detected[file_name] = detected
        return self._detected[file_name]

    def grammar_for(self, buffer: Buffer) -> GrammarName | None:
        loc = buffer.location
        file_name = loc.path.name if loc is not None else buffer.name
        detected = self._detect(file_name)
        for entry in self._api.settings.get(LANGUAGES):
            if entry.matches(file_name, detected):
                return entry.name
        return None

    def _faces(self, native: _native.HighlightQuery) -> list[CaptureFace | None]:
        """Each Capture's Face; tells the query which Captures are drawn."""
        find = self._api.settings.find
        faces = [face_for_capture(name, lambda f: find(f"face.{f}") is not None) for name in native.capture_names]
        drawn = tuple(i for i, f in enumerate(faces) if f is not None)
        if self._drawn.get(id(native)) != drawn:
            self._drawn[id(native)] = drawn
            native.set_drawn(drawn)
        return faces

    def _state(self, buffer: Buffer) -> tuple[str, GrammarName | None, _Query | None]:
        if not self._api.settings.get(ENABLED, buffer):
            return "disabled", None, None
        grammar = self.grammar_for(buffer)
        if grammar is None:
            return "no-grammar", None, None
        if buffer.shared_text() is None:
            return "masked", grammar, None
        q = self._query(grammar)
        if q.native is None:
            return ("no-query" if q.why == "ok" else q.why), grammar, q
        return "ok", grammar, q

    def _doc(self, buffer: Buffer) -> _Doc | None:
        why, grammar, q = self._state(buffer)
        if why != "ok":
            self._docs.pop(buffer.id, None)
            return None
        assert grammar is not None and q is not None and q.native is not None
        limits = (self._api.settings.get(MAX_FILE_BYTES, buffer), self._api.settings.get(PARSE_BUDGET_MS))
        d = self._docs.get(buffer.id)
        if d is not None and (d.grammar != grammar or d.limits != limits):
            d = None
        if d is not None and d.native is not q.native:
            try:
                d.doc.set_query(q.native)
                d.native = q.native
            except ValueError:
                d = None
        if d is None:
            text = buffer.shared_text()
            assert text is not None
            d = self._docs[buffer.id] = _Doc(
                self._engine.open(text, q.native, max_bytes=limits[0], budget_ms=limits[1]),
                grammar, q.native, limits)
        return d

    def closed(self, buffer: BufferId) -> None:
        self._docs.pop(buffer, None)

    # --- drawing ---------------------------------------------------------------------------------

    def decorate(self, view: View, first_line: int, last_line: int) -> list[Span]:
        d = self._doc(view.buffer)
        if d is None:
            return []
        _, _, packed = d.doc.highlights(first_line, last_line)
        if not packed:
            return []
        faces = self._faces(d.native)
        ints = memoryview(packed).cast("I").tolist()
        spans: list[Span] = []
        for i in range(0, len(ints), 5):
            f = faces[ints[i + 4]]
            if f is not None:
                spans.append(Span(Range(Position(ints[i], ints[i + 1]), Position(ints[i + 2], ints[i + 3])), f.face))
        return spans

    async def wake(self) -> None:
        """Redraw when a parse past the budget lands, by emitting ``SyntaxParsed``."""
        try:
            while True:
                ids = await asyncio.to_thread(self._engine.wait_parsed, _WAIT_S)
                for buffer, d in list(self._docs.items()):
                    if d.doc.id in ids:
                        b = self._api.buffers.get(buffer)
                        if b is not None:
                            self._api.emit(SyntaxParsed(scope=b.scope, buffer=buffer, grammar=d.grammar))
        finally:
            self._engine.close()

    # --- provenance ------------------------------------------------------------------------------

    def describe(self, view: View, at: Position) -> SyntaxAt:
        buffer = view.buffer
        why, grammar, q = self._state(buffer)
        composed = q.composed if q is not None else None
        if why != "ok":
            return SyntaxAt(buffer.name, grammar, why, None, None, (), composed)  # type: ignore[arg-type]
        d = self._doc(buffer)
        assert d is not None and q is not None
        found = d.doc.captures_at(at.line, at.col)
        _, revision, tree_revision, state, _ = d.doc.status()
        faces = self._faces(d.native)
        names = d.native.capture_names
        last_drawn = max((k for k, (c, _) in enumerate(found) if faces[c] is not None), default=None)
        captures = []
        for k, (c, pattern) in enumerate(found):
            part, row = q.source_of(pattern)
            captures.append(CaptureAt(names[c], faces[c], k == last_drawn, part, row))
        return SyntaxAt(buffer.name, grammar, state, revision, tree_revision, tuple(captures), composed)

    def describe_text(self, view: View, at: Position) -> str:
        s = self.describe(view, at)
        lines = [f"{s.buffer} at {at.line + 1}:{at.col + 1}", f"Grammar: {s.grammar or 'none'}", f"State: {s.state}"]
        if s.revision is not None:
            lines.append(f"Text revision {s.revision}, tree parsed at {s.tree_revision}")
        lines += ["", "Captures (lowest precedence first):" if s.captures else "No Captures here."]
        for c in s.captures:
            if c.face is None:
                face = "draws nothing (no declared face)"
            else:
                chain = " → ".join(self._api.faces.explain(c.face.face, view).chain)
                face = f"face {c.face.face} (tried {', '.join(c.face.tried)}; built from {chain})"
            lines.append(f"  @{c.capture} → {face} ← {c.source}{'   [drawn]' if c.drawn else ''}")
        if s.query is not None:
            lines += ["", "Query parts in use (lowest first):"]
            lines += [f"  {_part_label(p)}" for p in s.query.parts]
            lines += [f"  left out: {_part_label(d.part)}: {d.kind} at {d.row + 1}:{d.column + 1}: {d.reason}"
                      for d in s.query.dropped]
            if s.query.disabled:
                lines.append(f"  {len(s.query.disabled)} patterns disabled (predicates not applied, e.g. "
                             f"#is-not? local, so some variables draw with their general Capture)")
            if s.query.unknown:
                lines.append("  Capture names kelpye doesn't know (they draw nothing): "
                             + ", ".join(f"@{n} ({_part_label(p)})" for p, n in s.query.unknown))
        return "\n".join(lines) + "\n"


def _part_label(p: QueryPart) -> str:
    if p.origin == "user":
        return f"user {p.path}"
    if p.origin == "base":
        return f"{p.owner} {p.grammar}"
    return f"plugin {p.owner}{' (replaces)' if p.replace else ''}"


def _json(s: SyntaxAt) -> dict[str, Json]:
    return {
        "buffer": s.buffer, "grammar": s.grammar, "state": s.state, "revision": s.revision,
        "tree_revision": s.tree_revision,
        "captures": [{"capture": c.capture, "face": c.face.face if c.face else None,
                      "tried": list(c.face.tried) if c.face else [], "drawn": c.drawn, "source": c.source}
                     for c in s.captures],
        "parts": [_part_label(p) for p in s.query.parts] if s.query else [],
    }


def activate(api: PluginApi, grammars: SyntaxGrammars) -> SyntaxHighlighting:
    from kelpye_core_plugins.syntax.implementations.queries import VendoredQueries

    hl = SyntaxHighlighting(api, grammars, VendoredQueries())
    api.provide(Highlighting, hl)
    api.view_decorator(hl.decorate)
    api.subscribe(BufferClosed, lambda r: hl.closed(r.event.buffer))

    def again(r: EventRecord[LoadEnded] | EventRecord[GrammarInstallEnded] | EventRecord[GrammarsCleaned]) -> None:
        hl.invalidate()

    api.subscribe(LoadEnded, again)
    api.subscribe(GrammarInstallEnded, again)
    api.subscribe(GrammarsCleaned, again)
    api.spawn_task(hl.wake(), name="syntax-parsed")

    @command(DESCRIBE, label="describe syntax at point")
    def describe_at_point(ctx: CommandContext) -> str:
        """Show what highlights the cursor's position: each tree-sitter Capture there, the face it maps to and
        the faces that face builds on, the query file and line of its pattern, and the query parts in use."""
        text = hl.describe_text(ctx.view, ctx.view.selections.main.head)
        grammars.show(ctx, text, name="*syntax*")
        return text

    api.register_command(describe_at_point)

    class SyntaxAtPoint(AgentTool):
        name: ClassVar[str] = AGENT_DESCRIBE
        description: ClassVar[str] = (
            "What highlights one position of the active View's Buffer: {buffer, grammar, state, revision, "
            "tree_revision, captures: [{capture, face, tried, drawn, source}], parts}. source is the query file and "
            "line of the pattern; state says why nothing is highlighted (disabled, no-grammar, not-installed, ...).")
        input_schema: ClassVar[JsonObject] = {
            "type": "object",
            "properties": {"line": {"type": "integer", "minimum": 0}, "col": {"type": "integer", "minimum": 0}},
            "required": ["line", "col"],
            "additionalProperties": False,
        }
        read_only: ClassVar[bool] = True
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            client = api.active_client()
            if client is None:
                return ToolResult.text("no View to describe", error=True)
            line, col = args.get("line"), args.get("col")
            if not isinstance(line, int) or not isinstance(col, int):
                return ToolResult.text("line and col are integers", error=True)
            return ToolResult.json(_json(hl.describe(client.view, Position(line, col))))

    api.register_extension(SyntaxAtPoint)
    return hl
