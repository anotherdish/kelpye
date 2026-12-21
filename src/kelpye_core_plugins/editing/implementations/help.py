"""``M-x`` and the describe commands: what a key, a command, a Setting or
a face does and where it came from, for people and agents alike.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any

from kelpye.interfaces.config.scope import Provenance, ScopeKind, ScopeRef
from kelpye.interfaces.config.settings import Resolved, Setting
from kelpye.interfaces.core_settings import FACE_OWNER_LABEL, FACE_VIEW_BORDER_AGENT, INITIAL_KEY_STATE
from kelpye.interfaces.runtime.activity import Activities, RunInfo
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.events import CommandInvoked
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import Bound, Hidden, KeySequence, Prefix, format_keys, mount_trail, parse_keys
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import Direction, View

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

HELP = "*Help*"


def _summary(doc: str) -> str:
    return doc.strip().split("\n", 1)[0] if doc else ""


def scope_name(ref: ScopeRef | None) -> str:
    """``global scope``, ``python type`` for a Buffer Type's Scope,
    ``directory /src`` for a directory's, ``activity results`` for an
    Activity's, or ``default`` for a declared default."""
    if ref is None:
        return "default"
    if ref.kind is ScopeKind.BUFFER_TYPE:
        return f"{ref.key} type"
    if ref.kind is ScopeKind.DIRECTORY:
        return f"directory {ref.key}"
    if ref.kind is ScopeKind.ACTIVITY:
        return f"activity {ref.key}"
    return f"{ref.kind.name.lower()} scope"


def first_at(r: Resolved[Any], scopes: set[ScopeRef]) -> Resolved[Any] | None:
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
    """Where a binding or tombstone came from: owner and file:line, Scope, Key State, Layer."""
    parts = [who(b.owner or "?", b.file, b.line), scope_name(b.scope) if b.scope is not None else "transient keymap"]
    if isinstance(b, Bound) and b.keyspace is not None:
        parts.append(f"{b.keyspace.name} keyspace")
    if isinstance(b, Bound) and b.offered_by is not None:
        parts.append(f"offered by {b.offered_by}")
    if b.state is not None:
        parts.append(f"{b.state.name} state")
    if isinstance(b, Bound) and b.via == "default":
        parts.append("keymap default")
    if b.layer is not None:
        parts.append(f"{b.layer} layer")
    return ", ".join(parts)


def describe_bound(bound: Bound) -> str:
    """What a binding runs, where it came from, then what the command says it
    does, e.g. ``evil-delete() — evil, plugin layer, global scope, normal state: Delete …``."""
    args = ", ".join(f"{k}={v!r}" for k, v in bound.args)
    what = bound.label or bound.doc
    return f"{bound.command}({args}) — {binding_origin(bound)}" + (f": {what}" if what else "")


def run_line(run: RunInfo) -> str:
    """``walk#2, started by user``, with the starter's Owner Label if it has one."""
    by = f"{run.actor} [{run.actor_label}]" if run.actor_label is not None else run.actor
    return f"{run.id}, started by {by}"


def activity_clause(activities: Activities, bound: Bound) -> str:
    """``; active: walk#2, started by user`` for a binding at an Activity's Scope, else ``""``."""
    if bound.scope is None or bound.scope.kind is not ScopeKind.ACTIVITY:
        return ""
    runs = [r for r in activities.running() if r.activity.name == bound.scope.key]
    return "; active: " + "; ".join(run_line(r) for r in runs) if runs else "; not running"


def key_stack(found: Sequence[Bound | Hidden], runs: Bound | None) -> list[str]:
    """``KeyResolver.bindings`` top first, each marked by what it does here."""
    lines: list[str] = []
    hidden = False
    for b in found:
        if isinstance(b, Hidden):
            lines.append(f"  hides {format_keys(b.keys)} — {binding_origin(b)}")
            hidden = True
            continue
        mark = "runs" if b == runs and not lines else "hidden" if hidden else "shadowed"
        lines.append(f"  {mark}: {describe_bound(b)}")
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
    return ctx.layout.recent_tree_view() if ctx.view.prompt else ctx.view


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
            r = api.keys.resolve(keys, ctx.view, ctx.view.key_state)
            if not isinstance(r, Prefix) or len(keys) >= 8:
                return format_keys(keys)

    def choose_setting_names() -> list[Candidate[str]]:
        return [Candidate(s.name, s.name, _summary(s.doc)) for s in sorted(api.settings.declared(), key=lambda s: s.name)]

    async def choose_setting(ctx: CommandContext, label: str) -> str:
        return await ctx.prompt.choose(label, choose_setting_names())

    @command("command-execute", label="run command")
    async def execute_command(ctx: CommandContext, name: Annotated[str, Ask("M-x ", using=pick_command)]) -> None:
        """Run the command ``name``; its own arguments are asked for as it runs."""
        await api.commands.run(name, view=target_view(ctx), chosen=True)

    @command("key-describe", label="describe key")
    def describe_key(ctx: CommandContext, keys: Annotated[str, Ask("Describe key: ", using=read_key_sequence)]) -> str:
        """Say what ``keys`` run in the current View and where that binding came from; with other bindings
        or tombstones of the keys, list them all top first: shadowed, hidden and hiding."""
        seq = parse_keys(keys)
        desc = ctx.keyboard.describe(seq[:-1] if len(seq) > 1 else ())
        bound = next((c.bound for c in desc.choices if c.chord == seq[-1] and c.bound is not None), None)
        if bound is None and len(seq) == 1 and seq[0].printable:
            bound = desc.default
        if bound is None:
            r = api.keys.resolve(seq, ctx.view, ctx.view.key_state)
            bound = r if isinstance(r, Bound) else None
        if bound is None:
            line = f"{keys} is undefined here"
        else:
            line = f"{keys} runs {describe_bound(bound)}{activity_clause(api.activities, bound)}"
        ctx.notify(line)
        found = api.keys.bindings(seq, ctx.view, ctx.view.key_state)
        trail = [f"Reached: {mount_trail(bound, seq)}"] if bound is not None and bound.path else []
        if len(found) < 2 and not trail:
            return line
        stack = ["", "Stack (top first):", *key_stack(found, bound)] if len(found) > 1 else []
        body = "\n".join([line, *trail, *stack, ""])
        show_help(ctx, body)
        return body

    @command("command-describe", label="describe command")
    def describe_command(ctx: CommandContext, name: Annotated[str, Ask("Describe command: ", using=choose_command)]) -> str:
        """Show a command's documentation, keys, the Plugin that provides it and where it is defined."""
        spec = api.commands.get(name)
        if spec is None:
            raise ValueError(f"no command {name!r}")
        keys = ", ".join(format_keys(k) for k in ctx.keyboard.where_is(name)) or "no keys"
        shadows = f"\nIt replaces the {name} of {spec.shadows.provenance.source}." if spec.shadows else ""
        label = f" ({spec.label})" if spec.label else ""
        where = spec.defined_at
        defined = f"\nDefined at {where}" if where else ""
        why = api.commands.unavailable(name, target_view(ctx))
        applies = (f"\nApplies to: {', '.join(t.name for t in spec.applies_to)}" if spec.applies_to else "")
        unavailable = f"\nUnavailable here: {why.rule}, from {origin(why.provenance)}" if why is not None else ""
        internal = "\nInternal: plumbing a binding runs, left out of M-x and the commands picker." if spec.internal else ""
        body = (f"{name}{label}\n\nProvided by {spec.provenance.source}.{shadows}{defined}{applies}{unavailable}{internal}\n"
                f"Keys here: {keys}\n\n{spec.doc or 'Not documented.'}\n")
        show_help(ctx, body)
        return body

    @command("setting-describe", label="describe setting")
    def describe_setting(ctx: CommandContext, name: Annotated[str, Ask("Describe setting: ", using=choose_setting)]) -> str:
        """Show a Setting's value here and its stack, top first: who set each value, in which Scope, Layer and
        file:line, and what is shadowed; for a merged Setting, where each key came from and what was removed."""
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

    @command("face-describe", label="describe face")
    def describe_face(ctx: CommandContext, name: Annotated[str, Ask("Describe face: ", using=choose_face)]) -> str:
        """Show how a face looks in the current View and why: the faces it builds on, which face, owner and
        Layer set each field, the palette key behind each colour and who set it, and keys the palette lacks.
        For a core-only face (owner-label, view-border-agent) it says the face is the core's own: #rrggbb only,
        GLOBAL only, drawn over the built-in palette (ui/chrome.py)."""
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

    @command("buffer-type-describe", label="describe buffer type")
    def describe_buffer_type(
        ctx: CommandContext, name: Annotated[str, Ask("Describe buffer type: ", using=choose_buffer_type)]
    ) -> str:
        """Show a Buffer Type: what it is, its parents, who registered it, why the
        current Buffer has its type, and the keys and Settings set at it. A
        name no Plugin has registered shows what config set for it, waiting."""
        t = api.buffer_types.get(name)
        scope = t.scope if t is not None else ScopeRef(ScopeKind.BUFFER_TYPE, name)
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
            initial = api.settings.get(INITIAL_KEY_STATE, t)  # at the type: its lineage, then GLOBAL
            lines += ["", f"Key State a View starts in: {initial.name if initial else 'none'}"]
        lines += ["", "Keys:"]
        infos = api.keys.keymaps(scope)
        for info in infos:
            where = (f"{info.keyspace.name} keyspace" if info.keyspace is not None
                     else f"{info.state.name} state" if info.state is not None else "any state")
            lines.append(f"  {where}, bound by {info.owner}:")
            lines += [f"    {format_keys(kb.keys)}  {kb.command}" + (f" {dict(kb.args)}" if kb.args else "")
                      + (f"  ({file})" if file else "") for kb, file in info.bindings]
            lines += [f"    {format_keys(m.keys) if m.keys else '(included)'}  +{m.label or m.keyspace.label}"
                      f" ({m.keyspace.name} keyspace)" for m in info.mounts]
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

    @command("activities-show", label="describe activities")
    def describe_activities(ctx: CommandContext) -> str:
        """List the live Activity runs, newest first: who owns each, who began it and what caused that,
        then every registered Activity with the keys bound at its Scope, which apply while it runs."""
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
            for info in api.keys.keymaps(activity.scope):
                where = (f"{info.keyspace.name} keyspace" if info.keyspace is not None
                         else f"{info.state.name} state" if info.state is not None else "any state")
                lines += [f"    {format_keys(kb.keys)}  {kb.command}  ({where}, {who(info.owner, file, None)})"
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

    @command("activity-stop", label="end activity")
    def end_activity(ctx: CommandContext, run: Annotated[str, Ask("End activity: ", using=choose_run)]) -> None:
        """End one live Activity run (``activities-show`` lists them), removing what it contributed."""
        api.activities.end(run)
        ctx.notify(f"ended {run}")

    for fn in (execute_command, describe_key, describe_command, describe_setting, describe_face, describe_buffer_type,
               describe_activities, end_activity):
        api.register_command(fn)
