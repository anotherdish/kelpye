"""Running ex command lines (``:``) and keyboard macros (``q``, ``@``).

Ex runs a fixed table of commands; any other name runs the kelpye command of
that name, exactly as ``M-x`` would, with the run's actor. Ex is a
dispatcher (runtime/agent_permissions.py): every Command a line runs is run
``chosen``, so an agent's ``:w`` is checked as ``buffer-save``. Macros are key
sequences: recorded from the user's own typed keys and replayed with
``Keyboard.feed`` as the actor who runs ``@``.

In a Buffer a Visit waits for (``kelpye --wait``, ui/visit.py), ``:wq`` and
``:x`` save and finish it (``visit-done``), ``:q`` finishes it unsaved, and
``:cq`` aborts it (``visit-cancel``), as vim does for ``git commit``.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Annotated, Any

from kelpye_core_plugins.editing.interfaces.commands import buffer_next, buffer_previous
from kelpye_core_plugins.evil.implementations import ex
from kelpye_core_plugins.evil.implementations import motions as m
from kelpye_core_plugins.evil.implementations import search as _search
from kelpye_core_plugins.evil.implementations.commands import read_char
from kelpye_core_plugins.evil.implementations.state import (
    CONFIRM_FOREIGN_MACROS,
    SEARCH_CASE,
    SUBSTITUTE_MAX,
    EvilState,
    actor,
    view_of_scope,
)
from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye_core_plugins.editing.interfaces import CannotMove
from kelpye_core_plugins.evil.interfaces import NORMAL, VISUAL, MacroRecording, RegisterValue
from kelpye.interfaces.runtime.command import CommandContext, PendingArg
from kelpye.interfaces.runtime.events import KeyInput
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import KeyChord, format_keys, parse_keys
from kelpye.interfaces.ui.prompt import USER, Candidate
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.commands import kelpye_exit, visit_cancel, visit_done
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.ui.view import Direction
from kelpye_core_plugins.editing.interfaces.commands import (
    buffer_kill,
    buffer_revert,
    buffer_save,
    buffer_switch,
    buffer_write,
    buffers_save,
    file_open,
    lines_join,
    redo,
    undo,
    view_close,
    view_others_close,
    view_split,
)
from kelpye_core_plugins.evil.interfaces import commands as declared

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

Count = Annotated[int | None, PendingArg()]

EX_NAMES = ("w", "write", "wa", "wall", "q", "quit", "qa", "qall", "wq", "x", "cq", "cquit", "e", "edit", "b",
            "buffer", "bd", "bdelete", "bn", "bnext", "bp", "bprevious", "s", "substitute", "g", "global", "v",
            "vglobal", "d", "delete", "y", "yank", "j", "join", "noh", "nohlsearch", "reg", "registers", "marks", "sp",
            "split", "vs", "vsplit", "on", "only", "u", "undo", "red", "redo")


def register(api: PluginApi, ev: EvilState) -> None:
    async def run_line(ctx: CommandContext, view: View, line: str) -> None:
        cmd = ex.parse(line)
        text = view.buffer.text
        cur = view.selections.main.head.line

        def mark_line(name: str) -> int | None:
            p = ev.mark(view, name)
            if p is None:
                return None
            if name == ">" and p.col == 0 and p.line > 0:
                return p.line - 1  # a visual Selection's end just after a line break
            return p.line

        first, last = ex.resolve(cmd.range, cur, text.line_count - 1, mark_line)
        name, bang, args = cmd.name, cmd.bang, cmd.args
        with api.span("evil.ex"):
            if cmd.substitute is not None:
                await substitute(ctx, view, cmd.substitute, first, last if cmd.range else first)
                return
            if cmd.global_ is not None:
                g_first, g_last = (first, last) if cmd.range else (0, text.line_count - 1)
                await global_(ctx, view, cmd.global_, g_first, g_last)
                return
            match name:
                case "":
                    ev.push_jump(view)
                    ev.cursors(view, [m.first_non_blank(text, last)], 0)
                    view.reveal(view.selections.main.head)
                case "w" | "write":
                    if args:
                        await api.commands.run(buffer_write.with_args(path=args, force=bang), view=view, chosen=True)
                    else:
                        await api.commands.run(buffer_save.with_args(force=bang), view=view, chosen=True)
                case "wa" | "wall":
                    await api.commands.run(buffers_save, view=view, chosen=True)
                case "q" | "quit" if api.visit_waiting(view.buffer):
                    if view.buffer.modified and not bang:
                        raise ValueError("no write since last change (add ! to override)")
                    await api.commands.run(visit_done.with_args(save=False), view=view, chosen=True)
                case "q" | "quit":
                    await quit_view(ctx, view, bang)
                case "qa" | "qall":
                    await api.commands.run(kelpye_exit, view=view, chosen=True)
                case "wq" | "x" if api.visit_waiting(view.buffer):
                    await api.commands.run(visit_done, view=view, chosen=True)
                case "wq":
                    await api.commands.run(buffer_save.with_args(force=bang), view=view, chosen=True)
                    await quit_view(ctx, view, bang)
                case "x":
                    if view.buffer.modified:
                        await api.commands.run(buffer_save, view=view, chosen=True)
                    await quit_view(ctx, view, bang)
                case "cq" | "cquit":
                    if not api.visit_waiting(view.buffer):
                        raise ValueError("no Visit is waiting for this buffer (kelpye --wait)")
                    await api.commands.run(visit_cancel, view=view, chosen=True)
                case "e" | "edit":
                    if args:
                        await api.commands.run(file_open.with_args(path=args), view=view, chosen=True)
                    elif bang or not view.buffer.modified:
                        await api.commands.run(buffer_revert, view=view, chosen=True)
                    else:
                        raise ValueError("no write since last change (add ! to override)")
                case "b" | "buffer":
                    named: dict[str, Any] = {"name": args} if args else {}
                    await api.commands.run(buffer_switch.with_args(**named), view=view, chosen=True)
                case "bd" | "bdelete":
                    await api.commands.run(buffer_kill.with_args(name=args or None, force=bang), view=view, chosen=True)
                case "bn" | "bnext":
                    await api.commands.run(buffer_next, view=view, chosen=True)
                case "bp" | "bprevious":
                    await api.commands.run(buffer_previous, view=view, chosen=True)
                case "sp" | "split":
                    await api.commands.run(view_split.with_args(side=Direction.DOWN), view=view, chosen=True)
                case "vs" | "vsplit":
                    await api.commands.run(view_split.with_args(side=Direction.RIGHT), view=view, chosen=True)
                case "on" | "only":
                    await api.commands.run(view_others_close, view=view, chosen=True)
                case "u" | "undo":
                    await api.commands.run(undo, view=view, chosen=True)
                case "red" | "redo":
                    await api.commands.run(redo, view=view, chosen=True)
                case "d" | "delete" | "y" | "yank":
                    reg = args[:1] or None
                    rng = m.whole_lines(text, first, last)
                    texts = (text.slice(Range(Position(first, 0), Position(last, len(text.line(last))))),)
                    origin = "yank" if name.startswith("y") else "delete"
                    ev.write_register(view, reg, RegisterValue(texts, "line", actor.get(), origin))  # type: ignore[arg-type]
                    if origin == "delete":
                        view.buffer.apply([TextEdit(rng, "")])
                        new = view.buffer.text
                        ev.cursors(view, [m.first_non_blank(new, min(first, new.line_count - 1))], 0)
                case ">" | "<":
                    indent = api.settings.find("editing.indent_unit")
                    unit = api.settings.get(indent, view) if indent is not None else "    "
                    edits = []
                    for ln in range(first, last + 1):
                        s = text.line(ln)
                        if name == ">":
                            if s:
                                edits.append(TextEdit(Range(Position(ln, 0), Position(ln, 0)), unit))
                        else:
                            cut = 0
                            while cut < min(len(s), len(unit)) and s[cut] in " \t":
                                cut += 1
                            if cut:
                                edits.append(TextEdit(Range(Position(ln, 0), Position(ln, cut)), ""))
                    if edits:
                        view.buffer.apply(edits)
                case "j" | "join":
                    ev.cursors(view, [Position(first, 0)], 0)
                    await api.commands.run(lines_join.with_args(count=max(last - first + 1, 2)), view=view, chosen=True)
                case "noh" | "nohlsearch":
                    await _search.highlight(ev, view, None)
                case "reg" | "registers":
                    show_registers(ctx, args)
                case _:
                    await run_command(ctx, view, name, args)

    async def quit_view(ctx: CommandContext, view: View, bang: bool) -> None:
        views = [v for v in ctx.layout.views() if api.settings.get(FOCUSABLE, v)]  # not a tab bar
        if len(views) > 1:
            await api.commands.run(view_close, view=view, chosen=True)
            return
        if not bang:
            buffers = api.buffers.all()
            modified = [b.name for b in buffers if b.modified and b.location is not None]
            # Close-guard reasons, such as a running terminal job; a modified
            # Buffer's first reason is its unsaved changes, listed above.
            asked = await asyncio.gather(*(api.buffers.close_reasons(b) for b in buffers))
            others = [r for b, rs in zip(buffers, asked, strict=True) for r in rs[1 if b.modified else 0:]]
            if modified or others:
                parts = [f"unsaved changes in {', '.join(modified[:3])}"] if modified else []
                raise ValueError(f"{'; '.join(parts + others[:3])} (add ! to override)")
        await api.commands.run(kelpye_exit, view=view, chosen=True)

    async def run_command(ctx: CommandContext, view: View, name: str, args: str) -> None:
        spec = api.commands.get(name)
        if spec is None:
            raise ValueError(f"not an editor command: {name}")
        if not args:
            await api.commands.run(name, view=view, chosen=True)
            return
        required = [p.name for p in spec.params if p.keyword and p.inject is None and not p.has_default and p.type is str]
        if len(required) != 1:
            raise ValueError(f"{name} takes arguments; use M-x")
        named: dict[str, Any] = {required[0]: args}
        await api.commands.run(name, view=view, chosen=True, **named)

    def show_registers(ctx: CommandContext, names: str) -> None:
        rows = []
        for name, value in sorted(ev.registers.registers().items()):
            if names and name not in names:
                continue
            preview = value.text.replace("\n", "^J")[:60]
            rows.append(f'"{name}  {value.kind:4}  {value.writer:12}  {preview}')
        ctx.notify("\n".join(rows) if rows else "no registers")

    async def substitute(ctx: CommandContext, view: View, sub: ex.Substitute, first: int, last: int) -> None:
        pattern = sub.pattern
        if not pattern:
            if ev.last_search is None:
                raise ValueError("no previous pattern")
            pattern = ev.last_search[0]
        else:
            ev.last_search = (pattern, False)
        if sub.count is not None:
            first = last
            last = min(first + sub.count - 1, view.buffer.text.line_count - 1)
        case = "ignore" if "i" in sub.flags else "sensitive" if "I" in sub.flags else ev.setting(SEARCH_CASE, view)
        with api.span("evil.substitute") as span:
            result = await ev.ed.replace(view.buffer.text, pattern, ex.python_template(sub.replacement),
                                         lines=(first, last), every="g" in sub.flags, case=case,  # type: ignore[arg-type]
                                         limit=ev.setting(SUBSTITUTE_MAX, view))
            span.set("matches", result.count)
        if result.timed_out:
            raise ValueError("substitute timed out")
        if not result.edits:
            raise CannotMove(f"pattern not found: {pattern}")
        if "n" in sub.flags:
            ctx.notify(f"{result.count} match{'es' if result.count != 1 else ''}")
            return
        view.buffer.apply(list(result.edits))
        new = view.buffer.text
        last_line = min(result.edits[-1].range.start.line, new.line_count - 1)
        ev.cursors(view, [m.first_non_blank(new, last_line)], 0)
        ctx.notify(f"{result.count} substitution{'s' if result.count != 1 else ''}"
                    + (" (limit reached)" if result.truncated else ""))
        await _search.highlight(ev, view, pattern)

    async def global_(ctx: CommandContext, view: View, g: ex.Global, first: int, last: int) -> None:
        text = view.buffer.text
        found = await ev.ed.find_all(text, g.pattern, within=Range(Position(first, 0), Position(last, len(text.line(last)))),
                                     limit=ev.setting(SUBSTITUTE_MAX, view), case=ev.setting(SEARCH_CASE, view))  # type: ignore[arg-type]
        if found.timed_out:
            raise ValueError("global timed out")
        hit = {r.start.line for r in found.ranges}
        # An empty match (e.g. ^) has no range in find_all; count lines that match at all.
        if not found.ranges:
            import regex

            try:
                rx = regex.compile(g.pattern, regex.VERSION0)
            except regex.error as e:
                raise ValueError(f"bad pattern: {e}") from None
            hit = {ln for ln in range(first, last + 1) if rx.search(text.line(ln), timeout=0.1)}
        lines = [ln for ln in range(first, last + 1) if (ln in hit) != g.invert]
        sub_cmd = g.command.strip()
        if sub_cmd in ("d", "delete"):
            edits = []
            for ln in lines:
                edits.append(TextEdit(m.whole_lines(text, ln, ln), ""))
            if edits:
                view.buffer.apply(_disjoint(edits))
            return
        parsed = ex.parse(sub_cmd)
        if parsed.substitute is not None:
            edits_all: list[TextEdit] = []
            for ln in lines:
                pat = parsed.substitute.pattern or g.pattern
                result = await ev.ed.replace(text, pat, ex.python_template(parsed.substitute.replacement),
                                             lines=(ln, ln), every="g" in parsed.substitute.flags,
                                             case=ev.setting(SEARCH_CASE, view))  # type: ignore[arg-type]
                if result.timed_out:
                    raise ValueError("global timed out")
                edits_all.extend(result.edits)
            if edits_all:
                view.buffer.apply(edits_all)
            return
        if sub_cmd in ("p", "print"):
            ctx.notify("\n".join(text.line(ln) for ln in lines[:20]))
            return
        raise ValueError("only d, s and p work under :g")

    async def ex_complete(ctx: CommandContext, view: View, label: str, initial: str) -> str:
        available = {s.name for s in api.commands.all()
                     if not s.internal and api.commands.unavailable(s.name, view) is None}
        names = sorted(set(EX_NAMES) | available)
        # A dispatcher: only the run's source answers (runtime/agent_permissions.py).
        value = await ctx.prompt.choose(label, [Candidate(n, n) for n in names], initial=initial, require_match=False,
                                        answerer=api.agent_permissions.answerer())
        return value

    @implements(declared.evil_ex)
    async def evil_ex(ctx: CommandContext, view: View, line: str | None, range: str | None) -> None:
        if VISUAL in view.types:
            ev.set_state(view, NORMAL)
        if line is None:
            line = await ex_complete(ctx, view, ":", range or "")
        line = line.strip()
        if not line:
            return
        ev.last_ex[actor.get()] = line
        await run_line(ctx, view, line)

    # --- macros ----------------------------------------------------------------------------

    recording: dict[str, Any] = {}  # View id of the recording Client's active View -> state

    @implements(declared.evil_macro_toggle)
    async def evil_macro_toggle(ctx: CommandContext, view: View, register: str | None) -> None:
        rec = recording.pop("current", None)
        if rec is not None:
            rec["sub"].cancel()
            keys: list[KeyChord] = rec["keys"]
            stop = list(ctx.keys)  # the keys that stopped it, if their KeyInput was delivered before this run
            if stop and keys[-len(stop):] == stop:
                del keys[-len(stop):]
            value = RegisterValue((format_keys(tuple(keys)) if keys else "",), "char", rec["actor"], "record")
            ev.registers.set_register(rec["register"], value)
            api.emit(MacroRecording(scope=view.scope_path, view=view.id, register=None))
            return
        if register is None:
            register = await read_char(ctx)
        if not (register.isalnum() or register == '"'):
            raise ValueError(f"can't record into register {register!r}")
        who = actor.get()
        keys = []

        def on_key(r: Any) -> None:
            e = r.event
            if r.source == who and not e.fed and len(keys) < 10_000:
                v = view_of_scope(api, e.scope)
                if v is None or api.client_for(v) is client:
                    keys.append(e.chord)

        client = api.client_for(view)
        sub = api.subscribe(KeyInput, on_key)
        recording["current"] = {"register": register, "keys": keys, "actor": who, "sub": sub}
        api.emit(MacroRecording(scope=view.scope_path, view=view.id, register=register))
        ctx.notify(f"recording @{register}")

    @implements(declared.evil_macro_execute)
    async def evil_execute_macro(ctx: CommandContext, view: View, register: str | None, count: Count,
                                 confirm: bool) -> None:
        if register is None:
            register = await read_char(ctx)
        who = actor.get()
        if register == "@":
            register = ev.last_macro.get(who)
            if register is None:
                raise CannotMove("no previous macro")
        if register == ":":
            line = ev.last_ex.get(who)
            if line is None:
                raise CannotMove("no previous command line")
            for _ in range(count or 1):
                await run_line(ctx, view, line)
            return
        value = await ev.read_register(ctx, view, register)
        if value is None or not value.text:
            raise ValueError(f"register {register} is empty")
        try:
            keys = parse_keys(value.text)
        except ValueError:
            raise ValueError(f"register {register} doesn't hold keys") from None
        foreign = value.writer != who or value.origin == "clipboard"
        shown = value.text[:60]
        if _by_agent(api, value.writer):
            # Replayed keys run as whoever runs @, unchecked for the user: always the user's call.
            if not await ctx.prompt.confirm(f"Run keys written by {value.writer}? {shown} ", answerer=USER):
                return
        elif foreign and not confirm and ev.setting(CONFIRM_FOREIGN_MACROS, view):
            if not await ctx.prompt.confirm(f"Run keys written by {value.writer}? {shown} "):
                return
        ev.last_macro[who] = register
        from kelpye.interfaces.ui.keymap import Key

        seq = [Key(k, k.key if k.printable else None) for k in keys]
        with api.span("evil.macro.replay", keys=len(seq)):
            for _ in range(max(count or 1, 1)):
                await ctx.keyboard.feed(seq)

    for fn in (evil_ex, evil_macro_toggle, evil_execute_macro):
        api.register_command(fn)


def _by_agent(api: PluginApi, writer: str) -> bool:
    """Whether ``writer`` is an Agent Session, attached or ended (its owner
    ``core:agent-<n>``, runtime/agent.py), or acts within one."""
    if any(writer == s.owner or writer.startswith(s.owner + ":") for s in api.agent_sessions()):
        return True
    return re.fullmatch(r"core:agent-[0-9]+(:.*)?", writer) is not None


def _disjoint(edits: list[TextEdit]) -> list[TextEdit]:
    out: list[TextEdit] = []
    for e in sorted(edits, key=lambda e: (e.range.start, e.range.end)):
        if out and e.range.start < out[-1].range.end:
            prev = out[-1]
            out[-1] = TextEdit(Range(prev.range.start, max(prev.range.end, e.range.end)), prev.text)
        else:
            out.append(e)
    return out
