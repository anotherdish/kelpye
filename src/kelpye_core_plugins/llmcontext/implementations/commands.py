"""``show-llm-context`` and ``describe-llm-context-sources``: read-only
Buffers saying what was sent and why, and which sources answer here."""

from __future__ import annotations

from kelpye.interfaces.config.scope import Provenance
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.prompt import Candidate
from kelpye_core_plugins.llmcontext.interfaces import DESCRIBE_SOURCES, SHOW
from kelpye_core_plugins.llmcontext.interfaces.models import Entry, LLMContext, LLMContextRequest
from kelpye_core_plugins.llmcontext.interfaces.redact import Redactor
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder

SOURCES_BUFFER = "*llm-context-sources*"


def _where(p: Provenance) -> str:
    at = f" at {p.scope.kind.name.lower()}{':' + p.scope.key if p.scope.key else ''}" if p.scope is not None else ""
    return p.source + at + (f" ({p.file})" if p.file else "")


def _entry(e: Entry) -> list[str]:
    decided = ""
    if e.decided_by is not None:
        d = e.decided_by
        decided = f", {d.policy} by {d.key or 'no key (default prompt)'}" + (
            f" in {d.provenance.file or d.provenance.source}" if d.provenance is not None else "")
    redacted = (", redacted " + " ".join(f"{rule}×{n}" for rule, n in e.redactions)) if e.redactions else ""
    return [
        f"{e.reason:14} {e.inclusion:9} {e.why:18} {e.title}",
        f"    {e.target.uri()}",
        f"    from {e.provider} ({_where(e.provenance)}), permission {e.permission or 'none (your configuration)'}"
        f"{decided}{', untrusted' if e.untrusted else ''}{redacted}, {e.bytes} bytes, {e.tokens} tokens",
    ]


def describe(c: LLMContext) -> str:
    lines = [
        f"LLM Context {c.id} for {c.session.label} ({c.session.owner})",
        f"question: {c.question!r}" if c.question else "question: none (the agent asked for the context)",
        f"view {c.view}; {c.tokens} of {c.budget} tokens sent; built in {c.built * 1000:.0f} ms"
        + (f"; cause event {c.cause}" if c.cause is not None else ""),
        "",
        f"{'reason':14} {'inclusion':9} {'why':18} title",
    ]
    for e in c.entries:
        lines += _entry(e)
    if c.misses:
        lines += ["", "sources that gave nothing:"]
        lines += [f"    {m.provider:16} {m.miss}  ({_where(m.provenance)})" for m in c.misses]
    return "\n".join(lines) + "\n"


def register(api: PluginApi) -> None:
    def show_text(ctx: CommandContext, name: str, text: str) -> Buffer:
        old = api.buffers.named(name)
        if old is not None:
            api.buffers.close(old)
        buffer = api.buffers.create(name, text=text, read_only=True)
        ctx.view.show(buffer)
        return buffer

    async def choose(ctx: CommandContext) -> LLMContext:
        builder = api.service(LLMContextBuilder)
        newest = builder.recent()
        if not newest:
            raise ValueError("no LLM Context has been built yet")
        sessions = {c.session.owner: c for c in reversed(newest)}  # each session's newest, newest last
        if len(sessions) == 1 or not ctx.has_client:
            return newest[0]
        candidates = [Candidate(f"{c.session.label}  {c.id}", c) for c in reversed(sessions.values())]
        picked = await ctx.prompt.choose("LLM Context of: ", candidates)
        return picked if isinstance(picked, LLMContext) else newest[0]

    @command(SHOW, label="show LLM context")
    async def show(ctx: CommandContext, context: str | None = None) -> str:
        """Show what an LLM Context sent and why: each Item's target, reason, inclusion, the deciding
        Permission, redactions and size, and the sources that gave nothing. Default: the newest, of the
        session you choose when there are several."""
        if context is None:
            c = await choose(ctx)
        else:
            found = api.service(LLMContextBuilder).get(context)
            if found is None:
                raise ValueError(f"no LLM Context {context[:20]!r} is kept")
            c = found
        text = describe(c)
        show_text(ctx, f"*llm-context {c.id}*", text)
        return text

    @command(DESCRIBE_SOURCES, label="LLM context sources")
    def describe_sources(ctx: CommandContext) -> str:
        """Show the sources of the LLM Context at this View, in rank order, the excluded ones with why, and
        the redaction rules applied."""
        rows = ["Sources (providers of llm-context) here:", ""]
        for info in api.describe_providers(LLMContextRequest, ctx.view):
            p = info.provider
            place = f"{info.rank:>4}" if info.rank is not None else "   -"
            why = "" if info.excluded is None else f"  {info.excluded}" + (
                f" by {_where(info.by)}" if info.by is not None else "")
            rows.append(f"{place}  {p.name:16} {_where(p.provenance)}{why}")
        rows += ["", "Redaction rules (llmcontext.redact_off turns one off):", ""]
        rows += [f"    {r.id:28} {r.description}" for r in api.service(Redactor).rules()]
        text = "\n".join(rows) + "\n"
        show_text(ctx, SOURCES_BUFFER, text)
        return text

    api.register_command(show)
    api.register_command(describe_sources)
