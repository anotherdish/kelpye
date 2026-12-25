"""Implements ``LLMContextBuilder``: ask the sources, gate, redact, pack,
render, keep. Nothing unredacted outlives a build."""

from __future__ import annotations

import hashlib
import time
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import count

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye.interfaces.runtime.agent_permissions import Decision
from kelpye.interfaces.runtime.content import Capabilities, LinkPart, Part, TextPart
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye_core_plugins.llmcontext.implementations.gate import VIEW_REASONS, Facts, gate, untrusted
from kelpye_core_plugins.llmcontext.implementations.pack import Candidate, count_tokens, cut, pack
from kelpye_core_plugins.llmcontext.implementations.render import Sendable, render, render_item
from kelpye_core_plugins.llmcontext.interfaces import (
    ASK_SECONDS,
    MAX_ITEM_LINES,
    MAX_KEPT,
    MAX_TOKENS,
    TITLE_PERMISSION,
)
from kelpye_core_plugins.llmcontext.interfaces.models import (
    Entry,
    Inclusion,
    LLMContext,
    LLMContextId,
    LLMContextItem,
    LLMContextRequest,
    Question,
    SourceMiss,
    Why,
    ref_of,
)
from kelpye_core_plugins.llmcontext.interfaces.redact import Redactor
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder, LLMContextBuilt


@dataclass(slots=True)
class _Gated:
    """One Item through the build. ``title``, ``body`` and ``facts`` are the
    redacted ones once redaction has run."""

    provider: ProviderRef
    item: LLMContextItem
    inclusion: Inclusion
    why: Why
    decision: Decision | None
    untrusted: bool
    uri: str
    title: str = ""
    body: str | None = None
    facts: tuple[tuple[str, str], ...] = ()
    redactions: tuple[tuple[str, int], ...] = ()
    parts: tuple[Part, ...] = ()

    def sendable(self, inclusion: Inclusion) -> Sendable:
        it = self.item
        return Sendable(reason=it.reason, priority=it.priority, title=self.title, uri=self.uri,
                        name=it.target.name(), inclusion=inclusion, untrusted=self.untrusted,
                        origin=it.text_origin, body=self.body, mime=it.mime, facts=self.facts)

    def entry(self) -> Entry:
        it = self.item
        sent = "\n".join(part_text(p) for p in self.parts)
        return Entry(provider=self.provider.name, provenance=self.provider.provenance, reason=it.reason,
                     priority=it.priority, title=self.title, target=it.target, text_origin=it.text_origin,
                     permission=it.permission, untrusted=self.untrusted, inclusion=self.inclusion, why=self.why,
                     decided_by=self.decision, redactions=self.redactions, bytes=len(sent.encode("utf-8")),
                     tokens=_tokens(self.parts),
                     fingerprint=hashlib.sha256(sent.encode("utf-8")).hexdigest()[:16] if self.parts else "")


@dataclass(frozen=True, slots=True)
class _Assembled:
    entries: tuple[Entry, ...]
    misses: tuple[SourceMiss, ...]
    parts: tuple[Part, ...]
    tokens: int
    budget: int
    redactions: int
    seconds: float


def part_text(part: Part) -> str:
    if isinstance(part, TextPart):
        return part.text
    if isinstance(part, LinkPart):
        return f"{part.uri} {part.name} {part.title}"
    return f"{part.uri} {part.text}"


def _clean(redactor: Redactor, text: str, counts: Counter[str]) -> str:
    r = redactor.redact(text)
    counts.update(dict(r.counts))
    return r.text


def _tokens(parts: Sequence[Part]) -> int:
    return sum(count_tokens(part_text(p)) for p in parts)


class Builder(LLMContextBuilder):
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._kept: deque[LLMContext] = deque(maxlen=MAX_KEPT)
        self._ids = count(1)

    def get(self, id: str) -> LLMContext | None:
        return next((c for c in self._kept if c.id == id), None)

    def recent(self, session: str | None = None) -> Sequence[LLMContext]:
        return [c for c in reversed(self._kept) if session is None or c.session.id == session]

    async def build(self, question: Question, session: AgentSessionInfo,
                    capabilities: Capabilities = Capabilities(), *, max_tokens: int | None = None) -> LLMContext:
        api = self.api
        a = await self._assemble(question, session, capabilities, max_tokens)
        context = LLMContext(
            id=LLMContextId(f"c{next(self._ids)}"), session=session, question=question.text,
            view=question.view.id, entries=a.entries, misses=a.misses, parts=a.parts, tokens=a.tokens,
            budget=a.budget, cause=question.cause, built=a.seconds, at=time.time())
        self._kept.append(context)
        api.emit(LLMContextBuilt(
            scope=GLOBAL_PATH, context=context.id, session=session.id,
            included=sum(e.inclusion is Inclusion.INCLUDED for e in a.entries),
            linked=sum(e.inclusion is Inclusion.LINKED for e in a.entries),
            excluded=sum(e.inclusion is Inclusion.EXCLUDED for e in a.entries),
            missed=len(a.misses), tokens=a.tokens, redactions=a.redactions))
        return context

    async def preview(self, question: Question, session: AgentSessionInfo,
                      capabilities: Capabilities = Capabilities()) -> Sequence[Entry]:
        return (await self._assemble(question, session, capabilities, None)).entries

    async def _assemble(self, question: Question, session: AgentSessionInfo, capabilities: Capabilities,
                        max_tokens: int | None) -> _Assembled:
        api = self.api
        started = time.monotonic()
        budget = api.settings.get(MAX_TOKENS)
        if max_tokens is not None:
            budget = max(1, min(budget, max_tokens))
        with api.span("llmcontext.assemble") as span:
            gated, misses = await self._gate(question, session)
            span.set("items", len(gated))
            span.set("misses", len(misses))
            with api.span("llmcontext.redact") as s:
                redactions = self._redact(gated)
                s.set("redactions", redactions)
            with api.span("llmcontext.pack") as s:
                self._pack(gated, budget - count_tokens(question.text), capabilities)
                s.set("budget", budget)
            with api.span("llmcontext.render") as s:
                sent = [g for g in gated if g.inclusion is not Inclusion.EXCLUDED]
                parts = render([g.sendable(g.inclusion) for g in sent], question.text, capabilities)
                for g in sent:
                    g.parts = render_item(g.sendable(g.inclusion), capabilities)
                tokens = _tokens(parts)
                s.set("parts", len(parts))
                s.set("tokens", tokens)
            return _Assembled(tuple(g.entry() for g in gated), misses, parts, tokens, budget, redactions,
                              time.monotonic() - started)

    async def _gate(self, question: Question, session: AgentSessionInfo) -> tuple[list[_Gated], tuple[SourceMiss, ...]]:
        api = self.api
        view = question.view
        asking = api.ask(LLMContextRequest(view=view, about=question.about, mentions=question.mentions,
                                           reader=question.reader, directory=session.directory), at=view, timeout=ASK_SECONDS)
        answers = await asking.collect()
        misses = tuple(SourceMiss(p.name, p.provenance, m) for p, m in asking.misses.items())
        permissions = api.agent_permissions
        now = api.agent_sessions.get(session.id)
        live = now.live if now is not None and session.live is not None and now.live is not None \
            and now.live.owner == session.live.owner else session.live
        grants = live.grants if live is not None else frozenset()
        title = permissions.decide(TITLE_PERMISSION)
        client = question.client or api.client_for(view)
        active = client.prompt.active if client is not None else None
        secret = active is not None and active.secret
        out: list[_Gated] = []
        for answer in answers:
            for it in answer.value:
                if not isinstance(it, LLMContextItem):
                    continue
                t = it.target
                buffer = api.buffers.get(t.buffer) if t.buffer is not None else None
                if buffer is None and t.location is not None:
                    buffer = api.buffers.find(t.location)
                where = t.location if t.location is not None else buffer.directory if buffer is not None else None
                its_own = t.buffer is None and t.location == session.directory  # only names where it works
                outside = not its_own and (where is None or api.workspaces.workspace_of(where) is None)
                trusted = where is not None and api.workspaces.trust_of(where) is not None
                decision = permissions.decide(it.permission) if it.permission is not None else None
                facts = Facts(
                    session=session.id, grants=grants, title=title, decision=decision,
                    prompt_buffer=buffer is not None and buffer.type.is_a(PROMPT),
                    secret_prompt=secret and it.reason in VIEW_REASONS,
                    outside_workspace=it.permission is not None and outside
                    and (buffer is None or buffer.id != view.buffer.id))
                inclusion, why = gate(it, facts)
                if ref_of(answer.provider.name, it.reason, t) in question.without:
                    inclusion, why = Inclusion.EXCLUDED, Why.REMOVED
                out.append(_Gated(answer.provider, it, inclusion, why,
                                  title if why is Why.TITLE_DENIED else decision, untrusted(it.text_origin, trusted),
                                  it.target.uri(question.reader)))
        return out, misses

    def _redact(self, gated: list[_Gated]) -> int:
        """Redact every title, and the text and facts of every Item that may be sent."""
        redactor = self.api.service(Redactor)
        total = 0
        for g in gated:
            counts: Counter[str] = Counter()
            g.title = _clean(redactor, g.item.title, counts)
            if g.inclusion is Inclusion.INCLUDED:
                if g.item.body is not None:
                    g.body = _clean(redactor, g.item.body, counts)
                g.facts = tuple((k, _clean(redactor, v, counts)) for k, v in g.item.facts)
            g.redactions = tuple(sorted(counts.items()))
            total += counts.total()
        return total

    def _pack(self, gated: list[_Gated], budget: int, capabilities: Capabilities) -> None:
        max_lines = self.api.settings.get(MAX_ITEM_LINES)
        for g in gated:
            if g.inclusion is Inclusion.INCLUDED and g.body is not None:
                g.body, was_cut = cut(g.body, max_lines)
                if was_cut:
                    g.why = Why.CUT
        candidates = [Candidate(g.item.priority, g.inclusion,
                                _tokens(render_item(g.sendable(Inclusion.INCLUDED), capabilities))
                                if g.inclusion is Inclusion.INCLUDED else 0,
                                _tokens(render_item(g.sendable(Inclusion.LINKED), capabilities)))
                      for g in gated]
        for g, (inclusion, why) in zip(gated, pack(candidates, budget), strict=True):
            if why is not None:
                g.inclusion, g.why = inclusion, why
                if inclusion is not Inclusion.INCLUDED:
                    g.body, g.facts = None, ()
