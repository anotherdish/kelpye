"""Rename, code actions and formatting (on command and on save)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Miss, ProviderRef, Request
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye_core_plugins.editing.interfaces import INDENT_UNIT
from kelpye_core_plugins.lang.implementations.why import Asked, why
from kelpye_core_plugins.lang.interfaces import FORMAT_ON_SAVE, provider_tag
from kelpye_core_plugins.lang.interfaces.diagnostics import ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.edits import WorkspaceEdits, provider_root
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeActionKind,
    CodeActions,
    Format,
    FormatOptions,
    PrepareRename,
    Rename,
    RunCodeAction,
)

log = logging.getLogger(__name__)
_WORD = re.compile(r"\w+")
RENAME_TIMEOUT = 30.0
"""Seconds a Rename may take: a server may search the whole project."""
RUN_ACTION_TIMEOUT = 60.0
"""Seconds running a code action may take: its command may edit many files."""


def word_at(text: Text, pos: Position) -> str:
    for m in _WORD.finditer(text.line(pos.line)):
        if m.start() <= pos.col <= m.end():
            return m.group()
    return ""


def overlaps(a: Range, b: Range) -> bool:
    return a.start <= b.end and b.start <= a.end


async def nothing(api: PluginApi, ctx: CommandContext, kind: type[Request[Any]], asked: Asked, what: str) -> Any:
    """A command found no ``what``: say why, as a warning or, unattended, as
    its result (``Why.row``)."""
    explained = await why(api, ctx.view.buffer, kind, asked, what)
    if ctx.unattended:
        return explained.row()
    ctx.notify(explained.message(), Level.WARNING)
    return None


# --- rename ---------------------------------------------------------------------------


async def rename(api: PluginApi, ctx: CommandContext, new_name: str) -> Any:
    """Ask the first PrepareRename Provider what is renamed (else the word at
    point) for the prompt's initial text, then ask that Provider to rename;
    an explicit ``new_name`` asks the first Rename Provider. Returns the
    edit's outcome; with no edit, says why (unattended: ``Why.row``)."""
    view, buffer = ctx.view, ctx.view.buffer
    pos = view.selections.main.head
    preparer: ProviderRef | None = None
    old = word_at(buffer.text, pos)
    if not new_name:
        async with api.ask(PrepareRename(buffer=buffer, position=pos)) as asking:
            target = await asking.first()
        if target is not None:
            preparer, old = target.provider, target.value.placeholder
        new_name = (await ctx.prompt.read_text(f"Rename {old} to: ", initial=old)).strip()
        if not new_name or new_name == old:
            return None
    request = Rename(buffer=buffer, position=pos, new_name=new_name)
    if preparer is not None:
        provider, edit = preparer, await api.ask_one(preparer, request, timeout=RENAME_TIMEOUT)
        asked = Asked((preparer,))
    else:
        async with api.ask(request, timeout=RENAME_TIMEOUT) as asking:
            answer = await asking.first()
            asked = Asked.of(asking)
        provider, edit = (answer.provider, answer.value) if answer is not None else (None, None)
    if provider is None or edit is None:
        return await nothing(api, ctx, Rename, asked, f"rename of {old or 'this'}")
    report = await api.service(WorkspaceEdits).apply(
        edit, root=provider_root(provider, buffer), title=f"Rename {old} to {new_name} {provider_tag(provider)}",
        confirm_in=view)
    return report.outcome.value


# --- code actions ---------------------------------------------------------------------


async def offered(api: PluginApi, ctx: CommandContext, kind: CodeActionKind | None
                  ) -> tuple[list[tuple[ProviderRef, CodeAction]], Asked]:
    """Every Provider's actions for the selection, preferred first, then by
    rank, and who was asked."""
    view, buffer = ctx.view, ctx.view.buffer
    selected = view.selections.main.range
    diagnostics = tuple(s.diagnostic for s in api.service(ShownDiagnostics).current(buffer)
                        if overlaps(s.diagnostic.range, selected))
    only = frozenset({kind}) if kind is not None else None
    async with api.ask(CodeActions(buffer=buffer, range=selected, diagnostics=diagnostics, only=only)) as asking:
        answers = await asking.collect()
        asked = Asked.of(asking)
    actions = [(a.provider, action) for a in answers for action in a.value
               if kind is None or (action.kind is not None and action.kind.within(kind))]
    return sorted(actions, key=lambda pa: not pa[1].preferred), asked


def describe(provider: ProviderRef, action: CodeAction) -> dict[str, Any]:
    return {"title": action.title, "kind": action.kind.value if action.kind else None, "provider": provider.name,
            "preferred": action.preferred, "disabled": action.disabled}


async def code_action(api: PluginApi, ctx: CommandContext, title: str, kind: str) -> Any:
    """Choose an action (disabled ones can't be) and ask its Provider to run
    it. ``title`` or ``kind`` matching exactly one runs it without asking;
    unattended, several are returned for the caller to choose by title.
    None offered says why (unattended: ``Why.row``)."""
    actions, asked = await offered(api, ctx, CodeActionKind(kind) if kind else None)
    if not actions:
        return await nothing(api, ctx, CodeActions, asked, f"{kind} code action" if kind else "code action")
    if title:
        actions = [pa for pa in actions if pa[1].title == title]
    choosable = [pa for pa in actions if pa[1].disabled is None]
    if not choosable:
        disabled = f": {actions[0][1].disabled}" if actions else ""
        raise ValueError(f"no code action{f' {title!r}' if title else ''} here{disabled}")
    if (title or kind) and len(choosable) == 1:
        provider, action = choosable[0]
    elif ctx.unattended:
        return [describe(*pa) for pa in actions]
    else:
        candidates = [Candidate(a.title, (p, a), detail=" ".join(
            x for x in (a.kind.value if a.kind else "", "preferred" if a.preferred else "", provider_tag(p)) if x))
            for p, a in choosable]
        chosen = await ctx.prompt.choose("Code action: ", candidates)
        if isinstance(chosen, str):
            return None
        provider, action = chosen
    report = await api.ask_one(provider, RunCodeAction(action=action, view=ctx.view), timeout=RUN_ACTION_TIMEOUT)
    return report.outcome.value if report is not None else None


# --- format ---------------------------------------------------------------------------


def format_options(api: PluginApi, buffer: Buffer) -> FormatOptions:
    try:
        unit = api.settings.get(INDENT_UNIT, buffer)
    except KeyError:  # editing isn't enabled
        unit = INDENT_UNIT.default
    if "\t" in unit or not unit:
        return FormatOptions(tab_size=4, insert_spaces=False)
    return FormatOptions(tab_size=len(unit), insert_spaces=True)


async def format_edits(api: PluginApi, buffer: Buffer, range: Range | None
                       ) -> tuple[Sequence[TextEdit] | None, Asked]:
    """The first Format answer, if the Buffer is still at the asked version,
    and who was asked."""
    request = Format(buffer=buffer, options=format_options(api, buffer), range=range)
    with api.span("lang.format"):
        async with api.ask(request) as asking:
            answer = await asking.first()
            asked = Asked.of(asking)
    if answer is None or buffer.version != request.version:
        return None, asked
    return answer.value, asked


async def format_command(api: PluginApi, ctx: CommandContext) -> Any:
    """Format the selection when it isn't empty (visual), else the Buffer;
    no Provider formatting it says why (unattended: ``Why.row``)."""
    view, buffer = ctx.view, ctx.view.buffer
    selected = view.selections.main.range
    edits, asked = await format_edits(api, buffer, None if selected.empty else selected)
    if edits is None:
        return await nothing(api, ctx, Format, asked, "formatting")
    if edits:
        buffer.apply(edits)
    return None


def format_on_save(api: PluginApi) -> Any:
    """The save transform: formats Buffers where ``lang.format_on_save`` is
    set. A Provider timing out or failing warns and saves unformatted; it
    never stops a save."""

    async def transform(buffer: Buffer) -> Sequence[TextEdit]:
        if not api.settings.get(FORMAT_ON_SAVE, buffer):
            return ()
        key = f"lang-format-on-save:{buffer.id}"
        try:
            edits, asked = await format_edits(api, buffer, None)
        except Exception as e:
            log.exception("format on save of %s failed", buffer.name)
            api.notifications.notify(f"Saved {buffer.name} unformatted: {e}", Level.WARNING, key=key)
            return ()
        failed = [f"{p.name} {m.value}" for p, m in asked.misses.items() if m in (Miss.TIMEOUT, Miss.ERROR)]
        if edits is None and failed:
            api.notifications.notify(f"Saved {buffer.name} unformatted: {', '.join(failed)}", Level.WARNING,
                                     key=key)
        return edits or ()

    return transform
