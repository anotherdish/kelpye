"""Pickers over the editor itself: commands, keymaps and settings, each
with where it came from, so the configuration is searchable."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any, ClassVar

from kelpye.interfaces.config.scope import Provenance, ScopeKind, ScopeRef
from kelpye_core_plugins.findandpick.interfaces import SOURCE, Entry, FindContext, Picker, Preview
from kelpye.interfaces.ui.keymap import MAX_SEQUENCE, ArgValue, Bound, KeySequence, KeyState, format_keys, mount_trail
from kelpye.interfaces.ui.prompt import Answerer
from kelpye_core_plugins.findandpick.implementations.search import clean

type Binding = tuple[str, str, tuple[tuple[str, ArgValue], ...]]
"""(keys, command, args)."""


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


def _who(owner: str, file: str | None, line: int | None) -> str:
    return owner + (f" ({file}" + (f":{line}" if line is not None else "") + ")" if file is not None else "")


def _origin(p: Provenance) -> str:
    return (f"{_who(p.source, p.file, p.line)}, {scope_name(p.scope)}" + (f", rule {p.rule}" if p.rule else "")
            + (f", {p.layer} layer" if p.layer else ""))


def describe_binding(bound: Bound) -> str:
    """Where a binding came from: owner and config file:line, Scope, Key State and Layer."""
    parts = [_who(bound.owner or "?", bound.file, bound.line),
             scope_name(bound.scope) if bound.scope is not None else "transient keymap"]
    if bound.keyspace is not None:
        parts.append(f"{bound.keyspace.name} keyspace")
    if bound.state is not None:
        parts.append(f"{bound.state.name} state")
    if bound.layer is not None:
        parts.append(f"{bound.layer} layer")
    if bound.offered_by is not None:
        parts.append(f"offered by {bound.offered_by}")
    return ", ".join(parts)


def _call(command: str, args: Sequence[tuple[str, ArgValue]]) -> str:
    return command + "".join(f" {k}={v}" for k, v in args)


def _key_state(ctx: FindContext) -> KeyState | None:
    return ctx.view.key_state if ctx.view is not None else None


def _cannot(picker: Picker[Any], action: str) -> ValueError:
    return ValueError(f"{picker.name} can't {action}")


class CommandsPicker(Picker[str]):
    """Every command available where the picker was opened, with its summary
    and keys, found by any of them; picking one runs it."""

    name: ClassVar[str] = "findandpick-commands"
    short: ClassVar[str] = "commands"
    description: ClassVar[str] = "Commands, searched by name, summary and keys; picking one runs it"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        for spec in sorted(ctx.api.commands.all(), key=lambda s: s.name):
            if spec.internal or ctx.api.commands.unavailable(spec.name, ctx.view) is not None:
                continue  # plumbing, or hidden where it would run (runtime/command.py)
            keys = ctx.api.keys.where_is(spec.name, ctx.view, _key_state(ctx))
            shown = ", ".join(format_keys(k) for k in keys[:3])
            detail = _summary(spec.doc) + (f"  [{shown}]" if shown else "")
            yield Entry(spec.name, spec.name, detail=clean(detail), match_detail=True)

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        spec = ctx.api.commands.get(entry.value)
        if spec is None:
            return None
        keys = ", ".join(format_keys(k) for k in ctx.api.keys.where_is(spec.name, ctx.view, _key_state(ctx)))
        shadows = f"\nIt replaces the {spec.name} of {spec.shadows.provenance.source}." if spec.shadows else ""
        where = spec.defined_at
        defined = f"\nDefined at {where}" if where else ""
        return Preview(text=f"{spec.name}\n\nProvided by {_origin(spec.provenance)}.{shadows}{defined}\n"
                            f"Keys here: {keys or 'none'}\n\n{spec.doc or 'Not documented.'}\n")

    async def act(self, action: str, entries: Sequence[Entry[str]], ctx: FindContext) -> bool:
        if action != "default":
            raise _cannot(self, action)
        for e in entries:
            await ctx.api.commands.run(e.value, view=ctx.need_view(), chosen=True)
        return False


class KeymapsPicker(Picker[Binding]):
    """Every key sequence bound where the picker was opened (in that View's
    Key State), with the command it runs and where the binding came from;
    picking one runs it."""

    name: ClassVar[str] = "findandpick-keymaps"
    short: ClassVar[str] = "keymaps"
    description: ClassVar[str] = "Key bindings here, with where each came from; picking one runs it"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)

    def _walk(self, ctx: FindContext, prefix: KeySequence) -> Iterator[tuple[KeySequence, Bound]]:
        for choice in ctx.api.keys.describe(prefix, ctx.view, _key_state(ctx)):
            seq = (*prefix, choice.chord)
            if choice.bound is not None:
                yield seq, choice.bound
            elif len(seq) < MAX_SEQUENCE:
                yield from self._walk(ctx, seq)

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Binding]]:
        for seq, bound in self._walk(ctx, ()):
            keys = format_keys(seq)
            call = _call(bound.command, bound.args)
            detail = describe_binding(bound) + (f"; {mount_trail(bound, seq)}" if bound.path else "")
            yield Entry(clean(f"{keys}  {call}"), (keys, bound.command, bound.args), detail=clean(detail))

    def preview(self, entry: Entry[Binding], ctx: FindContext) -> Preview | None:
        keys, command, args = entry.value
        spec = ctx.api.commands.get(command)
        doc = spec.doc if spec is not None and spec.doc else "Not documented."
        return Preview(text=f"{keys} runs {_call(command, args)}\n\nBound by {entry.detail}.\n\n{doc}\n")

    async def act(self, action: str, entries: Sequence[Entry[Binding]], ctx: FindContext) -> bool:
        if action != "default":
            raise _cannot(self, action)
        for e in entries:
            _, command, args = e.value
            kwargs: dict[str, Any] = dict(args)
            await ctx.api.commands.run(command, view=ctx.need_view(), chosen=True, **kwargs)
        return False


class SettingsPicker(Picker[str]):
    """Every declared Setting with its value where the picker was opened and
    who set it; picking one describes it."""

    name: ClassVar[str] = "findandpick-settings"
    short: ClassVar[str] = "settings"
    description: ClassVar[str] = "Settings, with their values here and who set them"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        settings = ctx.api.settings
        for setting in sorted(settings.declared(), key=lambda s: s.name):
            value = settings.get(setting, ctx.view)
            yield Entry(setting.name, setting.name, detail=clean(f"{value!r:.60}  {_summary(setting.doc)}"))

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        settings = ctx.api.settings
        setting = settings.find(entry.value)
        if setting is None:
            return None
        r = settings.resolve(setting, ctx.view)
        files = "never" if setting.read_at == "global" else setting.workspace or "trusted"
        lines = [setting.name, "", f"Value: {r.value!r}", f"Set by: {_origin(r.provenance)}",
                 f"Read at: {setting.read_at}", f"Directory config files: {files}"]
        lines += ["Stack (top first):", *(f"  {s.value!r} — {_origin(s.provenance)}" for s in r.stack)]
        lines += [f"Ignored: {s.value!r} from {_origin(s.provenance)}" for s in r.ignored]
        lines += ["", setting.doc or "Not documented.", ""]
        return Preview(text="\n".join(lines))

    async def act(self, action: str, entries: Sequence[Entry[str]], ctx: FindContext) -> bool:
        if action != "default":
            raise _cannot(self, action)
        for e in entries:
            await ctx.api.commands.run("setting-describe", view=ctx.need_view(), name=e.value)
        return False
