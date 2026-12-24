"""``M-x`` and the describe commands: what a key, a command, a Setting or
a face does and where it came from, for people and agents alike.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any

from kelpye.interfaces.commands import command_execute
from kelpye.interfaces.config.scope import Provenance, Scope
from kelpye.interfaces.config.settings import Resolved, Setting
from kelpye.interfaces.core_settings import FACE_OWNER_LABEL, FACE_VIEW_BORDER_AGENT, INITIAL_VIEW_TYPES
from kelpye.interfaces.runtime.activity import Activities, Activity, RunInfo
from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.events import CommandInvoked
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import (
    BindSite,
    Bound,
    Candidate as BindingCandidate,
    Hidden,
    KeymapInfo,
    KeySequence,
    Lost,
    Prefix,
    format_keys,
    group_trail,
    parse_keys,
)
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.editing.interfaces import commands as declared

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

HELP = "*Help*"


def _summary(doc: str) -> str:
    return doc.strip().split("\n", 1)[0] if doc else ""


def scope_name(scope: Scope | None) -> str:
    """The Scope, or ``default`` for a declared default's."""
    return "default" if scope is None else str(scope)


def first_at(r: Resolved[Any], scopes: set[Scope]) -> Resolved[Any] | None:
    """The first of ``r`` and what it shadows set at one of ``scopes``."""
    return next((x for x in (r, *r.stack[1:]) if x.provenance.scope in scopes), None)


def who(owner: str, file: str | None, line: int | None) -> str:
    """``user (init.py:12)``: an owner, and where the user's config code wrote for it."""
    return owner + (f" ({file}" + (f":{line}" if line is not None else "") + ")" if file is not None else "")


CORE_ONLY_FACES = frozenset(s.name.removeprefix("face.") for s in (FACE_OWNER_LABEL, FACE_VIEW_BORDER_AGENT))
"""Faces only the core draws with (ui/style.py ``Face``)."""


def origin(p: Provenance) -> str:
    """Who supplied a value, and where: ``user (init.py:12) at python type, user layer``."""
    return (f"{who(p.source, p.file, p.line)} at {scope_name(p.scope)}" + (f", rule {p.rule}" if p.rule else "")
            + (f", {p.layer} layer" if p.layer else ""))


def binding_origin(b: Bound | Hidden) -> str:
    """Where a binding or tombstone came from: owner and file:line, Scope, Layer."""
    parts = [who(b.owner or "?", b.file, b.line), scope_name(b.scope) if b.scope is not None else "transient keymap"]
    if isinstance(b, Bound) and b.group is not None:
        parts.append(f"{b.group.name} group")
    if isinstance(b, Bound) and b.offered_by is not None:
        parts.append(f"offered by {b.offered_by}")
    if isinstance(b, Bound) and b.via == "default":
        parts.append("keymap default")
    if b.layer is not None:
        parts.append(f"{b.layer} layer")
    return ", ".join(parts)


def bind_site(b: BindSite) -> str:
    """One line of ``KeyResolver.binds``: ``b in the next group — user (init.py:12), offered by bufferline``."""
    place = f"in the {b.group.name} group, " if b.group is not None else ""
    return (f"{format_keys(b.keys)} {place}at {scope_name(b.scope)} — {who(b.owner, b.file, b.line)}"
            + (f", offered by {b.offered_by}" if b.offered_by is not None else ""))


def describe_bound(bound: Bound) -> str:
    """What a binding runs, where it came from, then what the command says it
    does, e.g. ``evil-delete() — evil, normal view, plugin layer: Delete …``."""
    args = ", ".join(f"{k}={v!r}" for k, v in bound.args)
    what = bound.label or bound.doc
    return f"{bound.command}({args}) — {binding_origin(bound)}" + (f": {what}" if what else "")


def run_line(run: RunInfo) -> str:
    """``walk#2, started by user``, with the starter's Owner Label if it has one."""
    by = f"{run.actor} [{run.actor_label}]" if run.actor_label is not None else run.actor
    return f"{run.id}, started by {by}"


def activity_clause(activities: Activities, bound: Bound) -> str:
    """``; active: walk#2, started by user`` for a binding at an Activity's Scope, else ``""``."""
    activity = next((m for m in bound.scope.members if isinstance(m, Activity)), None) if bound.scope else None
    if activity is None:
        return ""
    runs = [r for r in activities.running() if r.activity == activity]
    return "; active: " + "; ".join(run_line(r) for r in runs) if runs else "; not running"


def keymap_place(info: KeymapInfo, scope: Scope) -> str:
    """Which of the Keymaps ``KeyResolver.keymaps(scope)`` lists ``info`` is:
    its group, and what else must hold than ``scope``."""
    more = " & ".join(str(m) for m in info.scope.members if m != scope)
    return (f"{info.group.name} group" if info.group is not None else "own keys") + (f", in {more}" if more else "")


def key_stack(found: Sequence[BindingCandidate], runs: Bound | None) -> list[str]:
    """``KeyResolver.explain`` top first, each marked by what it does here, or why it doesn't."""
    transient = runs is not None and runs.via == "transient"
    lines: list[str] = []
    for c in found:
        if isinstance(c.binding, Hidden):
            what = f"hides {format_keys(c.binding.keys)} — {binding_origin(c.binding)}"
            lines.append(f"  {what}" if c.lost is None else f"  shadowed ({c.lost}): {what}")
            continue
        lost = "transient keymap" if transient and c.lost is None else c.lost
        mark = "runs" if lost is None else "hidden" if lost is Lost.HIDDEN else f"shadowed ({lost})"
        lines.append(f"  {mark}: {describe_bound(c.binding)}")
    return lines


def setting_stack(r: Resolved[Any], setting: Setting[Any]) -> list[str]:
    """A Setting's stack, top first: each entry's value, and for a merged
    Setting the keys it hides, then what the fold hid."""
    merge = setting.merge
    lines = ["Stack (top first):"]
    for i, e in enumerate(r.stack):
        mark = "merged" if merge else "sets it" if i == 0 else "shadowed"
        lines.append(f"  {mark}: {e.value!r} — {origin(e.provenance)}")
        if e.removed:
            lines.append(f"    removes {', '.join(repr(k) for k in e.removed)} below it")
        if e.cleared is not None:
            lines.append("    clears everything below it")
    mark = "cleared" if r.cleared is not None else "merged" if merge else "shadowed" if r.stack else "sets it"
    lines.append(f"  {mark}: {setting.default!r} — the declared default")
    if r.keys and merge:
        value: Any = r.value
        lines += ["Keys:", *(f"  {k!r}: {value[k]!r} from {origin(p)}" if isinstance(value, Mapping)
                             else f"  {k!r} from {origin(p)}" for k, p in r.keys.items())]
    if r.removed:
        lines += ["Removed:", *(f"  {k!r} by {origin(p)}" for k, p in r.removed.items())]
    if r.cleared is not None:
        lines.append(f"Cleared by {origin(r.cleared)}")
    lines += [f"Ignored: {s.value!r} from {origin(s.provenance)}" for s in r.ignored]
    return lines


def target_view(ctx: CommandContext) -> View:
    """The View a dispatcher's Command runs at, and where its availability is
    judged: the run's View, never the prompt View (runtime/command.py)."""
    return ctx.layout.recent_view() if ctx.view.prompt else ctx.view


def register(api: PluginApi) -> None:
    help_buffer: list[Any] = []

    def show_help(ctx: CommandContext, body: str) -> None:
        """Put ``body`` in the ``*Help*`` Buffer and show it beside the current View."""
        b = help_buffer[0] if help_buffer else None
        if b is None or api.buffers.get(b.id) is not b:
            b = api.buffers.create(HELP, text=body, read_only=True)
            help_buffer[:] = [b]
        else:
            text = b.text
            last = text.line_count - 1
            b.apply([TextEdit(Range(Position(0, 0), Position(last, len(text.line(last)))), body)])
        if any(v.buffer is b for v in ctx.layout.views()):
            return
        if ctx.view.prompt:
            return
        ctx.layout.open(b, beside=ctx.view, side=Direction.DOWN, focus=False)

    def command_candidates(at: View | None = None, *, internal: bool = True) -> list[Candidate[str]]:
        """Every Command, or with ``at`` those available there (``Commands.unavailable``);
        internal ones only with ``internal``."""
        return [Candidate(s.name, s.name, _summary(s.doc)) for s in sorted(api.commands.all(), key=lambda s: s.name)
                if (internal or not s.internal) and (at is None or api.commands.unavailable(s.name, at) is None)]

    async def choose_command(ctx: CommandContext, label: str) -> str:
        return await ctx.prompt.choose(label, command_candidates())

    async def pick_command(ctx: CommandContext, label: str) -> str:
        """The Commands available at the run's target View, for a dispatcher: answered
        only by the run's source (runtime/agent_permissions.py)."""
        return await ctx.prompt.choose(label, command_candidates(target_view(ctx), internal=False),
                                       answerer=api.agent_permissions.answerer())

    async def read_key_sequence(ctx: CommandContext, label: str) -> str:
        ctx.notify(label)
        keys: KeySequence = ()
        kb = ctx.keyboard
        while True:
            key = await kb.read_key()
            keys = (*keys, key.chord)
            r = api.keys.resolve(keys, ctx.view)
            if not isinstance(r, Prefix) or len(keys) >= 8:
                return format_keys(keys)

    def choose_setting_names() -> list[Candidate[str]]:
        return [Candidate(s.name, s.name, _summary(s.doc)) for s in sorted(api.settings.declared(), key=lambda s: s.name)]

    async def choose_setting(ctx: CommandContext, label: str) -> str:
        return await ctx.prompt.choose(label, choose_setting_names())

    @implements(command_execute)
    async def execute_command(ctx: CommandContext, name: Annotated[str, Ask("M-x ", using=pick_command)]) -> None:
        await api.commands.run(name, view=target_view(ctx), chosen=True)

    @implements(declared.key_describe)
    def describe_key(ctx: CommandContext, keys: Annotated[str, Ask("Describe key: ", using=read_key_sequence)]) -> str:
        seq = parse_keys(keys)
        desc = ctx.keyboard.describe(seq[:-1] if len(seq) > 1 else ())
        bound = next((c.bound for c in desc.choices if c.chord == seq[-1] and c.bound is not None), None)
        if bound is None and len(seq) == 1 and seq[0].printable:
            bound = desc.default
        if bound is None:
            r = api.keys.resolve(seq, ctx.view)
            bound = r if isinstance(r, Bound) else None
        if bound is None:
            line = f"{keys} is undefined here"
        else:
            line = f"{keys} runs {describe_bound(bound)}{activity_clause(api.activities, bound)}"
        ctx.notify(line)
        found = api.keys.explain(seq, ctx.view)
        trail = [f"Reached: {group_trail(bound, seq)}"] if bound is not None and bound.path else []
        if len(found) < 2 and not trail:
            return line
        stack = ["", "Stack (top first):", *key_stack(found, bound)] if len(found) > 1 else []
        types = ", ".join(t.name for t in ctx.view.types)
        entered = [f"View types (last entered first): {types}"] if types else []
        body = "\n".join([line, *entered, *trail, *stack, ""])
        show_help(ctx, body)
        return body

    @implements(declared.command_describe)
    def describe_command(ctx: CommandContext, name: Annotated[str, Ask("Describe command: ", using=choose_command)]) -> str:
        spec = api.commands.get(name)
        if spec is None:
            raise ValueError(f"no command {name!r}")
        keys = ", ".join(format_keys(k) for k in ctx.keyboard.where_is(name)) or "no keys"
        shadows = f"\nIt replaces the {name} of {spec.shadows.provenance.source}." if spec.shadows else ""
        label = f" ({spec.label})" if spec.label else ""
        defined = "".join(f"\n{line}" for line in spec.source_lines)
        why = api.commands.unavailable(name, target_view(ctx))
        applies = (f"\nApplies to: {', '.join(t.name for t in spec.applies_to)}" if spec.applies_to else "")
        unavailable = f"\nUnavailable here: {why.rule}, from {origin(why.provenance)}" if why is not None else ""
        internal = "\nInternal: plumbing a binding runs, left out of M-x and the commands picker." if spec.internal else ""
        sites = [f"  {bind_site(b)}" for b in api.keys.binds(name)]
        bound = "\n".join(["\nBound at:", *sites, ""]) if sites else ""
        body = (f"{name}{label}\n\nProvided by {spec.provenance.source}.{shadows}{defined}{applies}{unavailable}{internal}\n"
                f"Keys here: {keys}\n\n{spec.doc or 'Not documented.'}\n{bound}")
        show_help(ctx, body)
        return body

    @implements(declared.setting_describe)
    def describe_setting(ctx: CommandContext, name: Annotated[str, Ask("Describe setting: ", using=choose_setting)]) -> str:
        setting = api.settings.find(name)
        if setting is None:
            raise ValueError(f"no setting {name!r}")
        r = api.settings.resolve(setting, ctx.view)
        lines = [name, "", f"Value: {r.value!r}", f"Set by: {origin(r.provenance)}",
                 *setting_stack(r, setting), "", setting.doc or "Not documented.", ""]
        body = "\n".join(lines)
        show_help(ctx, body)
        return body

    async def choose_face(ctx: CommandContext, label: str) -> str:
        names = sorted(s.name.removeprefix("face.") for s in api.settings.declared() if s.name.startswith("face."))
        return await ctx.prompt.choose(label, [Candidate(n, n) for n in names])

    @implements(declared.face_describe)
    def describe_face(ctx: CommandContext, name: Annotated[str, Ask("Describe face: ", using=choose_face)]) -> str:
        if name in CORE_ONLY_FACES:
            body = (f"{name}\n\nThe core's own face: only the core draws with it, and it is left out of any "
                    "Plugin's face stack or inherit list. It takes only #rrggbb colours, only its GLOBAL value "
                    "counts, and the core draws it over the built-in palette, never the live one, kept visible "
                    "by a minimum contrast (ui/chrome.py).\n")
            show_help(ctx, body)
            return body
        e = api.faces.explain(name, ctx.view)
        s = e.style
        lines = [name + ("" if e.declared else " (not declared: it contributes nothing)"), "",
                 f"Drawn here: fg {s.fg}, bg {s.bg}"
                 + "".join(f", {flag}" for flag in ("bold", "italic", "underline") if getattr(s, flag)),
                 "Built from (lowest priority first): " + " → ".join(e.chain), "", "Fields:"]
        for f in e.fields:
            key = (f" from palette key {f.key}"
                   + (f" set by {origin(f.key_provenance)}" if f.key_provenance is not None else "")) if f.key else ""
            lines.append(f"  {f.field} = {f.value!r} by face {f.face}, {origin(f.provenance)}{key}")
        if e.missing_keys:
            lines += ["", "Palette keys ui.palette lacks here (those fields contribute nothing):",
                      *(f"  {key} in face {face}" for face, key in e.missing_keys)]
        if e.fallback:
            lines += ["", "face.default left a colour unset, so the built-in palette's is used."]
        setting = api.settings.find(f"face.{name}")
        lines += ["", (setting.doc or "Not documented.") if setting is not None else "", ""]
        body = "\n".join(lines)
        show_help(ctx, body)
        return body

    async def choose_buffer_type(ctx: CommandContext, label: str) -> str:
        here = ctx.view.buffer.type
        types = sorted(api.buffer_types.all(), key=lambda t: (t != here, t.name))
        return await ctx.prompt.choose(label, [Candidate(t.name, t.name, t.label) for t in types])

    @implements(declared.buffer_type_describe)
    def describe_buffer_type(
        ctx: CommandContext, name: Annotated[str, Ask("Describe buffer type: ", using=choose_buffer_type)]
    ) -> str:
        t = api.buffer_types.get(name)
        scope = t if t is not None else BufferType(name, name)
        if t is None:
            lines = [f"{name}: not registered by any Plugin", "", "Waiting for it to be registered:"]
        else:
            registered = api.buffer_types.provenance(t)
            family = "owned" if t.owned else "file"
            lines = [f"{t.name} ({t.label})", "", t.doc or "Not documented.", "",
                     "Lineage: " + " → ".join(x.name for x in t.lineage) + f" ({family} type)"]
            if registered is not None:
                lines.append(f"Registered by: {registered.source}"
                             + (f" ({registered.file})" if registered.file else ""))
            buffer = ctx.view.buffer
            if buffer.type.is_a(t):
                chosen = api.buffer_types.chosen(buffer)
                why = origin(chosen) if chosen is not None else "nothing chose another type"
                lines.append(f"{buffer.name} is {buffer.type.name}: {why}")
            initial = api.settings.get(INITIAL_VIEW_TYPES, t).values()  # at the type: its lineage, then GLOBAL
            lines += ["", f"View types a View starts in: {', '.join(x.name for x in initial if x is not None) or 'none'}"]
        lines += ["", "Keys:"]
        infos = api.keys.keymaps(scope)
        for info in infos:
            where = keymap_place(info, scope)
            lines.append(f"  {where}, bound by {info.owner}:")
            lines += [f"    {format_keys(kb.keys)}  {kb.target.command.name}"
                      + (f" {dict(kb.target.args)}" if kb.target.args else "")
                      + (f"  ({file})" if file else "") for kb, file in info.bindings]
            lines += [f"    {format_keys(kb.keys)}  +{kb.target.label} ({kb.target.name} group)" for kb in info.placed]
            lines += [f"    (included)  +{g.label} ({g.name} group)" for g in info.includes]
            if info.default is not None:
                lines.append(f"    other printable keys  {info.default}")
        if not infos:
            lines.append("  none")
        lines += ["", "Settings:"]
        values = [] if t is None else [
            (setting.name, r) for setting in sorted(api.settings.declared(), key=lambda x: x.name)
            if (r := first_at(api.settings.resolve(setting, t), {scope})) is not None  # type: ignore[assignment]
        ]
        lines += [f"  {n} = {r.value!r}  from {origin(r.provenance)}" for n, r in values] or ["  none"]
        body = "\n".join([*lines, ""])
        show_help(ctx, body)
        return body

    @implements(declared.activities_show)
    def describe_activities(ctx: CommandContext) -> str:
        lines = ["Running (newest first):"]
        for run in api.activities.running():
            lines.append(f"  {run_line(run)}; owner {run.owner}; caused by {start_cause(run)}")
        if len(lines) == 1:
            lines.append("  none")
        lines += ["", "Activities:"]
        for activity in api.activities.registered():
            registered = api.activities.provenance(activity)
            lines.append(f"  {activity.name} ({activity.label}), registered by "
                         f"{registered.source if registered else '?'}" + (f": {activity.doc}" if activity.doc else ""))
            for info in api.keys.keymaps(activity):
                where = keymap_place(info, activity)
                lines += [f"    {format_keys(kb.keys)}  {kb.target.command.name}  ({where}, {who(info.owner, file, None)})"
                          for kb, file in info.bindings]
        body = "\n".join([*lines, ""])
        show_help(ctx, body)
        return body

    def start_cause(run: RunInfo) -> str:
        """What began ``run``: ``command export-results``, an Event's type, or ``unknown`` once evicted."""
        started = api.events.get(run.started) if run.started is not None else None
        cause = api.events.get(started.cause) if started is not None and started.cause is not None else None
        if cause is None:
            return "unknown"
        if isinstance(cause.event, CommandInvoked):
            return f"command {cause.event.command}"
        return type(cause.event).__name__

    async def choose_run(ctx: CommandContext, label: str) -> str:
        runs = api.activities.running()
        if not runs:
            raise ValueError("no Activity is running")
        return await ctx.prompt.choose(label, [Candidate(r.id, r.id, r.activity.label) for r in runs])

    @implements(declared.activity_stop)
    def end_activity(ctx: CommandContext, run: Annotated[str, Ask("End activity: ", using=choose_run)]) -> None:
        api.activities.end(run)
        ctx.notify(f"ended {run}")

    for fn in (execute_command, describe_key, describe_command, describe_setting, describe_face, describe_buffer_type,
               describe_activities, end_activity):
        api.register_command(fn)
