"""``M-x`` and the describe commands (ADR 0016): what a key, a command or a
Setting does and where it came from, for people and agents alike.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from kelpye.interfaces.config.scope import DEFAULT, USER, Provenance, ScopeKind, ScopePath, ScopeRef
from kelpye.interfaces.core_settings import INITIAL_KEY_STATE
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import Bound, KeySequence, Prefix, format_keys, parse_keys
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import Direction

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

HELP = "*Help*"


def _summary(doc: str) -> str:
    return doc.strip().split("\n", 1)[0] if doc else ""


def scope_name(ref: ScopeRef) -> str:
    """``user scope``, or ``python type`` for a Buffer Type's Scope."""
    return f"{ref.key} type" if ref.kind is ScopeKind.TYPE else f"{ref.kind.name.lower()} scope"


def origin(p: Provenance) -> str:
    """Who supplied a value, and where: ``user (init.py) at python type``."""
    where = p.source + (f" ({p.file})" if p.file else "")
    return f"{where} at {scope_name(p.scope)}" + (f", rule {p.rule}" if p.rule else "")


def describe_bound(bound: Bound) -> str:
    """What a binding runs, where it came from, then what the command says it
    does, e.g. ``evil-delete() — evil, user scope, normal state: Delete …``."""
    parts = [bound.owner or "?"]
    parts.append(scope_name(bound.scope) if bound.scope is not None else "transient keymap")
    if bound.state is not None:
        parts.append(f"{bound.state.name} state")
    if bound.layer == "default":
        parts.append("keymap default")
    if bound.file is not None:
        parts.append(bound.file)
    args = ", ".join(f"{k}={v!r}" for k, v in bound.args)
    what = bound.label or bound.doc
    return f"{bound.command}({args}) — " + ", ".join(parts) + (f": {what}" if what else "")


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

    def command_candidates() -> list[Candidate[str]]:
        return [Candidate(s.name, s.name, _summary(s.doc)) for s in sorted(api.commands.all(), key=lambda s: s.name)]

    async def choose_command(ctx: CommandContext, label: str) -> str:
        return await ctx.prompt.choose(label, command_candidates())

    async def pick_command(ctx: CommandContext, label: str) -> str:
        """``choose_command`` for a dispatcher: answered only by the run's source (runtime/agent_scopes.py)."""
        return await ctx.prompt.choose(label, command_candidates(), answerer=api.agent_scopes.answerer())

    async def read_key_sequence(ctx: CommandContext, label: str) -> str:
        ctx.message(label)
        keys: KeySequence = ()
        kb = ctx.keyboard
        while True:
            key = await kb.read_key()
            keys = (*keys, key.chord)
            r = api.keys.resolve(keys, ctx.view.scope, ctx.view.key_state)
            if not isinstance(r, Prefix) or len(keys) >= 8:
                return format_keys(keys)

    def choose_setting_names() -> list[Candidate[str]]:
        return [Candidate(s.name, s.name, _summary(s.doc)) for s in sorted(api.settings.declared(), key=lambda s: s.name)]

    async def choose_setting(ctx: CommandContext, label: str) -> str:
        return await ctx.prompt.choose(label, choose_setting_names())

    @command("execute-command", label="run command")
    async def execute_command(ctx: CommandContext, name: Annotated[str, Ask("M-x ", using=pick_command)]) -> None:
        """Run the command ``name``; its own arguments are asked for as it runs."""
        target = ctx.view
        if target.prompt:
            target = next(iter(ctx.layout.views()), target)
        await api.commands.run(name, view=target, chosen=True)

    @command("describe-key", label="describe key")
    def describe_key(ctx: CommandContext, keys: Annotated[str, Ask("Describe key: ", using=read_key_sequence)]) -> str:
        """Say what ``keys`` run in the current View and where that binding came from."""
        seq = parse_keys(keys)
        desc = ctx.keyboard.describe(seq[:-1] if len(seq) > 1 else ())
        bound = next((c.bound for c in desc.choices if c.chord == seq[-1] and c.bound is not None), None)
        if bound is None and len(seq) == 1 and seq[0].printable:
            bound = desc.default
        if bound is None:
            r = api.keys.resolve(seq, ctx.view.scope, ctx.view.key_state)
            bound = r if isinstance(r, Bound) else None
        if bound is None:
            line = f"{keys} is undefined here"
        else:
            line = f"{keys} runs {describe_bound(bound)}"
        ctx.message(line)
        return line

    @command("describe-command", label="describe command")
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
        body = (f"{name}{label}\n\nProvided by {spec.provenance.source}.{shadows}{defined}\nKeys here: {keys}\n\n"
                f"{spec.doc or 'Not documented.'}\n")
        show_help(ctx, body)
        return body

    @command("describe-setting", label="describe setting")
    def describe_setting(ctx: CommandContext, name: Annotated[str, Ask("Describe setting: ", using=choose_setting)]) -> str:
        """Show a Setting's value here, which file or Plugin set it (and each key), and what it shadows."""
        setting = api.settings.find(name)
        if setting is None:
            raise ValueError(f"no setting {name!r}")
        r = api.settings.resolve(setting, ctx.view.scope)
        lines = [name, "", f"Value: {r.value!r}", f"Set by: {origin(r.provenance)}"]
        if r.keys:  # a Mapping merged entry by entry (SettingValues.update)
            lines += ["Keys:", *(f"  {k!r}: {r.value[k]!r} from {origin(p)}"  # type: ignore[index]
                                 for k, p in r.keys.items())]
        lines += [f"Shadows: {s.value!r} from {origin(s.provenance)}" for s in r.shadowed]
        lines += [f"Ignored: {s.value!r} from {origin(s.provenance)}" for s in r.ignored]
        lines += ["", setting.doc or "Not documented.", ""]
        body = "\n".join(lines)
        show_help(ctx, body)
        return body

    async def choose_buffer_type(ctx: CommandContext, label: str) -> str:
        here = ctx.view.buffer.type
        types = sorted(api.buffer_types.all(), key=lambda t: (t != here, t.name))
        return await ctx.prompt.choose(label, [Candidate(t.name, t.name, t.label) for t in types])

    @command("describe-buffer-type", label="describe buffer type")
    def describe_buffer_type(
        ctx: CommandContext, name: Annotated[str, Ask("Describe buffer type: ", using=choose_buffer_type)]
    ) -> str:
        """Show a Buffer Type: what it is, its parents, who registered it, why the
        current Buffer has its type, and the keys and Settings set at it. A
        name no Plugin has registered shows what config set for it, waiting."""
        t = api.buffer_types.get(name)
        scope = t.scope if t is not None else ScopeRef(ScopeKind.TYPE, name)
        path: ScopePath = (scope, USER, DEFAULT)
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
            path = (*(x.scope for x in t.lineage), USER, DEFAULT)
            initial = api.settings.get(INITIAL_KEY_STATE, path)
            lines += ["", f"Key State a View starts in: {initial.name if initial else 'none'}"]
        lines += ["", "Keys:"]
        infos = api.keys.keymaps(scope)
        for info in infos:
            where = f"{info.state.name} state" if info.state is not None else "any state"
            lines.append(f"  {where}, bound by {info.owner}:")
            lines += [f"    {format_keys(kb.keys)}  {kb.command}" + (f" {dict(kb.args)}" if kb.args else "")
                      + (f"  ({file})" if file else "") for kb, file in info.bindings]
            lines += [f"    {format_keys(p.keys)}  +{p.label}" for p in info.prefixes]
            if info.default is not None:
                lines.append(f"    other printable keys  {info.default}")
        if not infos:
            lines.append("  none")
        lines += ["", "Settings:"]
        values = [(setting.name, r) for setting in sorted(api.settings.declared(), key=lambda x: x.name)
                  if (r := api.settings.resolve(setting, path)).provenance.scope == scope]
        lines += [f"  {n} = {r.value!r}  from {origin(r.provenance)}" for n, r in values] or ["  none"]
        body = "\n".join([*lines, ""])
        show_help(ctx, body)
        return body

    for fn in (execute_command, describe_key, describe_command, describe_setting, describe_buffer_type):
        api.register_command(fn)
