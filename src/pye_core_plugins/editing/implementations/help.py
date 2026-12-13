"""``M-x`` and the describe commands (ADR 0016): what a key, a command or a
Setting does and where it came from, for people and agents alike.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from pye.interfaces.runtime.command import Ask, CommandContext, command
from pye.interfaces.text.text import Position, Range, TextEdit
from pye.interfaces.ui.keymap import Bound, KeySequence, Prefix, format_keys, parse_keys
from pye.interfaces.ui.prompt import Candidate
from pye.interfaces.ui.view import Direction

if TYPE_CHECKING:
    from pye.interfaces.runtime.plugin import PluginApi

HELP = "*Help*"


def _summary(doc: str) -> str:
    return doc.strip().split("\n", 1)[0] if doc else ""


def describe_bound(bound: Bound) -> str:
    """What a binding runs, where it came from, then what the command says it
    does, e.g. ``evil-delete() — evil, user scope, normal state: Delete …``."""
    parts = [bound.owner or "?"]
    if bound.scope is not None:
        parts.append(f"{bound.scope.kind.name.lower()} scope")
    else:
        parts.append("transient keymap")
    if bound.state is not None:
        parts.append(f"{bound.state} state")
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

        def origin(p: Any) -> str:
            where = f"{p.source}" + (f" ({p.file})" if getattr(p, "file", None) else "")
            return f"{where} at {p.scope.kind.name.lower()} scope"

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

    for fn in (execute_command, describe_key, describe_command, describe_setting):
        api.register_command(fn)
