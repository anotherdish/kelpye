"""The Plugin's own sources, Providers at GLOBAL: the preamble, the
Workspace, the View asked about (its visible lines and selections), the
other focusable Views on screen, the trail of Buffers the user went to, and
what the question mentions: always a link, and the text too when the agent
can't read it from disk (unsaved edits, or a file on another Host)."""

from __future__ import annotations

import asyncio
import difflib
from collections.abc import Iterator, Sequence

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.content import Lines, Mention
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.agent.interfaces import GET_STATE, READ_BUFFER
from kelpye_core_plugins.llmcontext.implementations.pack import count_tokens
from kelpye_core_plugins.llmcontext.implementations.trail import Trail
from kelpye_core_plugins.llmcontext.interfaces import MAX_ITEM_LINES, MAX_TOKENS, PREAMBLE, TRAIL_LENGTH
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Reason,
    Target,
    TextOrigin,
    place,
    place_of,
    title_of,
    visible_lines,
)

MAX_SELECTIONS = 8
MAX_MENTIONED_BYTES = 256 * 1024
"""A mentioned file larger than this is only linked."""

type Items = tuple[LLMContextItem, ...] | None


def numbered(buffer: Buffer, lines: Lines) -> str:
    """``lines`` of ``buffer``, each after its number."""
    return _numbered(buffer.text.lines(lines.first - 1, lines.last), lines)


def _numbered(text: Sequence[str], lines: Lines) -> str:
    width = len(str(lines.last))
    return "\n".join(f"{n:>{width}}  {line}" for n, line in enumerate(text, lines.first))


def _origin(buffer: Buffer) -> TextOrigin:
    return TextOrigin.FILE if buffer.location is not None else TextOrigin.PROGRAM


def _diff(saved: str, now: str) -> str:
    return "\n".join(difflib.unified_diff(saved.split("\n"), now.split("\n"), "saved", "unsaved", lineterm=""))


def _once(mentions: Sequence[Mention]) -> list[Mention]:
    return list({(m.location, m.lines): m for m in mentions}.values())


def register(api: PluginApi, trail: Trail) -> None:
    async def preamble(request: LLMContextRequest) -> Items:
        buffer = request.view.buffer
        text = api.settings.get(PREAMBLE, buffer)
        if not text.strip():
            return None
        return (LLMContextItem(reason=Reason.PREAMBLE, priority=Priority.REQUIRED, title="preamble",
                               target=Target(buffer.directory), permission=None, body=text),)

    def current(request: LLMContextRequest) -> Workspace | None:
        """The asking View's Client's Current Workspace."""
        client = api.client_for(request.view)
        return client.workspace if client is not None else None

    async def workspace(request: LLMContextRequest) -> Items:
        """Where the agent works, the Current Workspace where that differs, and the asked-about Buffer's."""
        ws = current(request)
        binding = request.view.buffer.workspace_binding
        lines: list[str] = []
        where = request.directory
        if where is not None and (ws is None or where != ws.root):
            lines.append(f"you work in: {where.path}")
        if ws is not None:
            trusted = "yes" if api.workspaces.trust_of(ws.root) is not None else "no"
            lines += [f"{'the user\'s current workspace' if lines else 'root'}: {ws.root.path}", f"host: {ws.root.host}", f"trusted: {trusted}"]
        if binding is not None and binding.workspace != ws:
            lines.append(f"this buffer's workspace: {binding.workspace.root.uri()} ({binding.kind.value})")
        if not lines:
            return None
        root = where or (ws.root if ws is not None else binding.workspace.root if binding is not None else None)
        assert root is not None
        return (LLMContextItem(
            reason=Reason.WORKSPACE, priority=Priority.NORMAL, title=title_of(f"workspace {root.path.name}"),
            target=Target(root), permission=GET_STATE, body="\n".join(lines)),)

    async def view(request: LLMContextRequest) -> Items:
        v = request.view
        b = v.buffer
        shown = visible_lines(v)
        where = place(b, current(request))
        head = v.selections.main.head
        facts = [("buffer", b.name), ("type", b.type.name), ("cursor", f"{head.line + 1}:{head.col + 1}")]
        if b.modified:
            facts.append(("modified", "yes"))
        items = [LLMContextItem(
            reason=Reason.ACTIVE_VIEW, priority=Priority.HIGH,
            title=title_of(f"{where} lines {shown.first}-{shown.last}"), target=Target.of(b, shown),
            permission=READ_BUFFER, text_origin=_origin(b), body=numbered(b, shown), facts=tuple(facts))]
        for s in [s for s in v.selections.selections if s.anchor != s.head][:MAX_SELECTIONS]:
            r = s.range
            lines = Lines(r.start.line + 1, r.end.line + 1)
            items.append(LLMContextItem(
                reason=Reason.SELECTION, priority=Priority.REQUIRED,
                title=title_of(f"selection in {where} lines {lines.first}-{lines.last}"), target=Target.of(b, lines),
                permission=READ_BUFFER, text_origin=_origin(b), body=b.text.slice(r)))
        return tuple(items)

    async def views(request: LLMContextRequest) -> Items:
        asked = request.view
        client = api.client_for(asked)
        if client is None:
            return None
        seen = {asked.buffer.id}
        items: list[LLMContextItem] = []
        for v in client.layout.views():
            b = v.buffer
            if b.id in seen or b.type.is_a(PROMPT) or not api.settings.get(FOCUSABLE, v):
                continue  # a tab bar isn't something the user looks at
            seen.add(b.id)
            shown = visible_lines(v)
            items.append(LLMContextItem(
                reason=Reason.VISIBLE_VIEW, priority=Priority.NORMAL,
                title=title_of(f"{place(b, client.workspace)} lines {shown.first}-{shown.last}"), target=Target.of(b, shown),
                permission=GET_STATE))
        return tuple(items) or None

    def showing(buffer: Buffer) -> Iterator[View]:
        for client in api.clients():
            yield from (v for v in client.layout.views() if v.buffer.id == buffer.id)

    async def recent(request: LLMContextRequest) -> Items:
        items: list[LLMContextItem] = []
        here = current(request)
        length = api.settings.get(TRAIL_LENGTH)
        for id in trail.recent():
            if len(items) >= length:
                break
            b = api.buffers.get(id)
            if b is None or id == request.view.buffer.id or b.type.is_a(PROMPT):
                continue
            v = next(showing(b), None)
            line = v.selections.main.head.line + 1 if v is not None else None
            items.append(LLMContextItem(
                reason=Reason.TRAIL, priority=Priority.LOW,
                title=title_of(place(b, here) + (f" line {line}" if line is not None else "")),
                target=Target.of(b, Lines(line, line) if line is not None else None), permission=GET_STATE))
        return tuple(items) or None

    def mention_title(request: LLMContextRequest, m: Mention, what: str = "") -> str:
        lines = f" lines {m.lines.first}-{m.lines.last}" if m.lines is not None else ""
        return title_of(f"{place_of(m.location, current(request))}{lines}{what}")

    async def mentions(request: LLMContextRequest) -> Items:
        return tuple(LLMContextItem(
            reason=Reason.MENTION, priority=Priority.REQUIRED, title=mention_title(request, m),
            target=Target(m.location, lines=m.lines), permission=None) for m in _once(request.mentions)) or None

    async def on_host(m: Mention) -> str | None:
        """The file's text, if it is one of a sendable size."""
        try:
            host = await api.host(m.location.host)
            data, _ = await host.read(m.location.path, max_bytes=MAX_MENTIONED_BYTES)
            text = data.decode("utf-8")
        except (OSError, HostError, UnicodeDecodeError):
            return None
        return None if "\0" in text else text

    async def mentioned(request: LLMContextRequest, m: Mention) -> LLMContextItem | None:
        b = api.buffers.find(m.location)
        away = m.location.host != request.reader
        unsaved = b is not None and b.modified
        if not away and not unsaved:
            return None
        text = str(b.text) if b is not None else await on_host(m)
        if text is None:
            return None
        body, what, mime = text, " unsaved text" if unsaved else " text", "text/plain"
        if m.lines is not None:
            lines = text.split("\n")
            last = min(m.lines.last, len(lines))
            shown = Lines(min(m.lines.first, last), last)
            body = _numbered(lines[shown.first - 1:shown.last], shown)
        elif b is not None and unsaved and not away and b.disk_text is not None \
                and (b.text.line_count > api.settings.get(MAX_ITEM_LINES)
                     or count_tokens(text) > api.settings.get(MAX_TOKENS) // 2):
            body, what, mime = await asyncio.to_thread(_diff, str(b.disk_text), text), " unsaved changes", "text/x-diff"
        if len(body.encode()) > MAX_MENTIONED_BYTES:
            return None
        return LLMContextItem(
            reason=Reason.MENTION, priority=Priority.HIGH, title=mention_title(request, m, what),
            target=Target(m.location, b.id if b is not None else None, m.lines), permission=READ_BUFFER,
            text_origin=TextOrigin.FILE, body=body, mime=mime,
            facts=(("unsaved", "yes: newer than the file on disk"),) if unsaved else ())

    async def mentioned_text(request: LLMContextRequest) -> Items:
        found = await asyncio.gather(*(mentioned(request, m) for m in _once(request.mentions)))
        return tuple(i for i in found if i is not None) or None

    api.add_provider("preamble", LLMContextRequest.answered_by(preamble))
    api.add_provider("workspace", LLMContextRequest.answered_by(workspace))
    api.add_provider("view", LLMContextRequest.answered_by(view))
    api.add_provider("views", LLMContextRequest.answered_by(views))
    api.add_provider("trail", LLMContextRequest.answered_by(recent))
    api.add_provider("mentions", LLMContextRequest.answered_by(mentions))
    api.add_provider("mentioned-text", LLMContextRequest.answered_by(mentioned_text))
