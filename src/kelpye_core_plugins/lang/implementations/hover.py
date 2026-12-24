"""``lang-hover-show``: every Hover Provider's answer, and the diagnostics under
the cursor, in one read-only Markdown float above the cursor.

Answers stream in as they arrive and are kept in rank order, each headed
``[provider]``; the float opens with the first content. A once Transient
Keymap is pushed meanwhile: the keys bound to ``lang-hover-show`` focus the
float (``q`` closes it there), any other key, C-g or a focus change closes
it, as does moving the cursor of the View it is about. Nothing to show says why.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from kelpye.interfaces.runtime.command import ClientContext, CommandContext
from kelpye.interfaces.runtime.events import EventRecord, SelectionChanged, Subscription, ViewFocused
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Answer, Asking
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.keymap import EndReason, KeyBind, TransientKeymap
from kelpye.interfaces.ui.view import AtPosition, Side, View
from kelpye_core_plugins.lang.implementations.why import Asked, why
from kelpye_core_plugins.lang.interfaces import HOVER_BUFFER, HOVER_TYPE, provider_tag
from kelpye_core_plugins.lang.interfaces.commands import lang_hover_show
from kelpye_core_plugins.lang.interfaces.diagnostics import Shown, ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.requests import Hover, HoverDoc, Markup

WHAT = "hover information"
MAX_WIDTH = 80
MAX_HEIGHT = 20
SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}


def diagnostic_lines(shown: Sequence[Shown]) -> list[str]:
    """``[provider] severity: message (source code)`` per diagnostic."""
    lines = []
    for s in shown:
        d = s.diagnostic
        origin = " ".join(x for x in (d.source, d.code) if x)
        lines.append(f"{provider_tag(s.provider)} {SEVERITY[d.severity]}: {d.message}"
                     + (f" ({origin})" if origin else ""))
    return lines


def doc_text(doc: HoverDoc) -> str:
    text = doc.doc.text.strip("\n")
    return text if doc.doc.markup is Markup.MARKDOWN else f"```text\n{text}\n```"


def under(shown: Sequence[Shown], pos: Position) -> list[Shown]:
    return [s for s in shown if s.diagnostic.range.start <= pos <= s.diagnostic.range.end]


@dataclass(eq=False)
class _Session:
    origin: View
    client: ClientContext
    position: Position
    diagnostics: list[str]
    answers: list[Answer[HoverDoc]] = field(default_factory=list)
    float: View | None = None
    transient: TransientKeymap | None = None
    asking: Asking[HoverDoc] | None = None
    subscriptions: list[Subscription] = field(default_factory=list)
    closed: bool = False


class HoverUI:
    def __init__(self, api: PluginApi, diagnostics: ShownDiagnostics) -> None:
        self._api = api
        self._diagnostics = diagnostics
        self._session: _Session | None = None
        self._buffer: Buffer | None = None

    def _hover_buffer(self) -> Buffer:
        b = self._buffer
        if b is None or self._api.buffers.get(b.id) is not b:
            b = self._buffer = self._api.buffers.create(HOVER_BUFFER, type=HOVER_TYPE, listed=False, read_only=True)
        return b

    async def unattended(self, view: View) -> Any:
        """For a run with nobody to show a float to: the answers, best first,
        or ``Why.row`` when there are none."""
        pos = view.selections.main.head
        async with self._api.ask(Hover(buffer=view.buffer, position=pos)) as asking:
            answers = await asking.collect()
            asked = Asked.of(asking)
        if not answers:
            return (await why(self._api, view.buffer, Hover, asked, WHAT)).row()
        return [{"provider": a.provider.name, "label": a.provider.label, "text": a.value.doc.text} for a in answers]

    async def hover(self, ctx: CommandContext) -> Any:
        if ctx.unattended or not ctx.has_client:
            return await self.unattended(ctx.view)
        s = self._session
        if s is not None and not s.closed and s.origin is ctx.view and s.float is not None \
                and self._api.view(s.float.id) is not None:
            ctx.layout.focus(s.float)
            return None
        self.close()
        view = ctx.view
        client = self._api.client_for(view)
        if client is None:
            raise ValueError("no Client shows this View")
        pos = view.selections.main.head
        s = self._session = _Session(view, client, pos,
                                     diagnostic_lines(under(self._diagnostics.current(view.buffer), pos)))
        binds = [KeyBind(seq, lang_hover_show) for seq in ctx.keyboard.where_is(lang_hover_show) if len(seq) == 1]
        s.transient = ctx.keyboard.transient(*binds, once=True, label="hover",
                                             on_end=lambda reason: self._ended(s, reason))
        s.subscriptions.append(self._api.in_scope(view).subscribe(SelectionChanged, lambda r: self._moved(s, r)))
        s.subscriptions.append(self._api.subscribe(ViewFocused, lambda r: self._focused(s, r)))
        if s.diagnostics:
            self._render(s)
        s.asking = self._api.ask(Hover(buffer=view.buffer, position=pos))
        self._api.spawn_task(self._stream(s, s.asking), name="lang.hover")
        return None

    async def _stream(self, s: _Session, asking: Asking[HoverDoc]) -> None:
        async with asking:
            async for answer in asking:
                if s.closed:
                    return
                s.answers.append(answer)
                s.answers.sort(key=lambda a: a.rank)
                self._render(s)
            asked = Asked.of(asking)
        if not s.closed and not s.answers and not s.diagnostics:
            self.close(s)
            s.client.notify((await why(self._api, s.origin.buffer, Hover, asked, WHAT)).message())

    def _render(self, s: _Session) -> None:
        lines: list[str] = []
        heads: list[int] = []
        for a in s.answers:
            if lines:
                lines.append("")
            heads.append(len(lines))
            lines.append(provider_tag(a.provider))
            lines.extend(doc_text(a.value).split("\n"))
        if s.diagnostics:
            if lines:
                lines.append("")
            lines.extend(s.diagnostics)
        b = self._hover_buffer()
        t = b.text
        end = Position(t.line_count - 1, len(t.line(t.line_count - 1)))
        b.apply([TextEdit(Range(Position(0, 0), end), "\n".join(lines))])
        layer = self._api.decoration_layer(b, "hover")
        layer.replace([Span(Range(Position(h, 0), Position(h, len(lines[h]))), "lang-hover-provider")
                       for h in heads], version=b.version)
        if self._api.view(s.origin.id) is None:
            self.close(s)
            return
        s.float = s.client.layout.float(b, AtPosition(s.origin.id, s.position, Side.ABOVE),
                                        max_width=MAX_WIDTH, max_height=MAX_HEIGHT, face="lang-hover")

    # --- closing ------------------------------------------------------------------------

    def _ended(self, s: _Session, reason: EndReason) -> None:
        if reason != "used":
            self.close(s)

    def _moved(self, s: _Session, record: EventRecord[SelectionChanged]) -> None:
        if record.event.view == s.origin.id:
            self.close(s)

    def _focused(self, s: _Session, record: EventRecord[ViewFocused]) -> None:
        if record.event.view not in (s.origin.id, s.float.id if s.float is not None else None):
            self.close(s)

    def close(self, s: _Session | None = None) -> None:
        """Close ``s`` (default: the open hover)."""
        s = s if s is not None else self._session
        if s is None or s.closed:
            return
        s.closed = True
        if self._session is s:
            self._session = None
        for sub in s.subscriptions:
            sub.cancel()
        if s.transient is not None:
            s.transient.end()
        if s.asking is not None:
            self._api.spawn_task(s.asking.aclose(), name="lang.hover.close")
        if s.float is not None and self._api.view(s.float.id) is not None:
            s.client.layout.close(s.float)
