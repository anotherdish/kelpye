"""The Console's Commands and the eval Commands (``plugins/repl.py``)."""

from __future__ import annotations

from typing import Annotated

from kelpye_core_plugins.repl.interfaces import (
    CONSOLE_CANCEL,
    CONSOLE_COMPLETE,
    CONSOLE_HISTORY,
    CONSOLE_SUBMIT,
    EVAL_BUFFER,
    EVAL_EXPRESSION,
    EVAL_LINE,
    EVAL_REGION,
    OPEN_CONSOLE,
)
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.python import Evaluation, Failure, Result
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.transcript import end_of
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.repl.implementations.console import Console
from kelpye_core_plugins.repl.implementations.render import plain
from kelpye.interfaces.ui.notification import Ack, Level


def summary(ev: Evaluation) -> str:
    """The result's ``text/plain``, else the error, else the status."""
    for out in ev.outputs:
        if isinstance(out, Failure):
            return f"{out.ename}: {out.evalue}"
        if isinstance(out, Result):
            return plain(out.bundle)
    return "(no value)" if ev.status == "ok" else f"({ev.status})"


def register(api: PluginApi, console: Console) -> None:
    def target(ctx: CommandContext) -> View | None:
        return ctx.view if ctx.has_client else None

    @command(EVAL_EXPRESSION, label="eval expression")
    async def eval_expression(ctx: CommandContext, code: Annotated[str, Ask("Eval: ")]) -> str:
        """Evaluate ``code`` in the Python Shell and show its value or error in the Echo Area."""
        ev = await api.python.evaluate(code, view=target(ctx), console=True)
        text = summary(ev)
        if ctx.has_client:
            failed = any(isinstance(out, Failure) for out in ev.outputs)
            ctx.notify(text, Level.ERROR if failed else Level.INFO, ack=Ack.TRANSIENT)
        return text

    @command(EVAL_REGION, label="eval region")
    async def eval_region(view: View) -> None:
        """Evaluate the selected text in the Python Shell; it shows in the Console."""
        text = view.buffer.text
        parts = [text.slice(s.range) for s in view.selections.selections if not s.range.empty]
        if not parts:
            raise ValueError("no text is selected")
        await console.launch(api.python.evaluate("\n".join(parts), view=view, console=True))

    @command(EVAL_BUFFER, label="eval buffer")
    async def eval_buffer(view: View) -> None:
        """Evaluate the whole Buffer in the Python Shell; it shows in the Console."""
        await console.launch(api.python.evaluate(str(view.buffer.text), view=view, console=True))

    @command(EVAL_LINE, label="eval line")
    async def eval_line(view: View) -> None:
        """Evaluate the cursor's line in the Python Shell; it shows in the Console."""
        line = view.buffer.text.line(view.selections.main.head.line)
        await console.launch(api.python.evaluate(line, view=view, console=True))

    @command(OPEN_CONSOLE, label="python console")
    def open_console(ctx: CommandContext) -> None:
        """Show the Python Console below the current View, the cursor at the end of its input."""
        b = console.open()
        tiled = ctx.layout.views()
        v = next((v for v in tiled if v.buffer.id == b.id), None)
        if v is None:
            beside = ctx.view if any(t.id == ctx.view.id for t in tiled) else None  # not a float or the prompt
            v = ctx.layout.open(b, beside=beside, side=Direction.DOWN)
        else:
            ctx.layout.focus(v)
        end = end_of(b.text)
        v.select(SelectionSet.cursor(end))
        v.reveal(end)

    @command(CONSOLE_SUBMIT, label="run input")
    async def console_submit(ctx: CommandContext) -> None:
        """Run the Console's input if it is complete Python; else start a new line, indented."""
        t = console.need()
        code = t.input_text()
        status, indent = api.python.check(code)
        if status == "incomplete":
            t.insert(ctx.view, "\n" + " " * indent)
            return
        if not code.strip():
            return
        await console.launch(api.python.evaluate(code, console=True))
        console.history_pos = -1
        t.set_input("")

    @command(CONSOLE_CANCEL, label="cancel evaluation")
    def console_cancel(ctx: CommandContext) -> None:
        """Cancel the running Evaluation, whoever started it."""
        waiting = console.unfinished()
        running = [e for e in waiting if e.status == "running"] or waiting
        if not running or running[0].number is None or not api.python.cancel(running[0].number):
            ctx.notify("No Evaluation is running")

    @command(CONSOLE_HISTORY, label="recall input")
    def console_history(ctx: CommandContext, delta: int) -> None:
        """Replace the input with an earlier (``delta`` -1) or later (+1) console input."""
        history = api.python.history()
        t = console.need()
        if console.history_pos == -1:
            console.draft = t.input_text()
        pos = max(-1, min(len(history) - 1, console.history_pos - delta))
        if pos == console.history_pos:
            return
        console.history_pos = pos
        t.set_input(console.draft if pos == -1 else history[pos], ctx.view)

    @command(CONSOLE_COMPLETE, label="complete")
    async def console_complete(ctx: CommandContext) -> None:
        """Complete the Python at the cursor from the Shell's live namespace."""
        t = console.need()
        code, at = t.input_text(), t.cursor(ctx.view)
        found = await api.python.complete(code, at)
        if not found.matches:
            ctx.notify("No completions")
            return
        cands = [Candidate(m.text, m.text, m.kind) for m in found.matches]
        picked = await ctx.prompt.pick("Complete: ", cands)
        if not picked.values or t.input_text() != code:
            return
        text = picked.values[0]
        t.set_input(code[: found.start] + text + code[found.end:], ctx.view, found.start + len(text))

    for fn in (eval_expression, eval_region, eval_buffer, eval_line, open_console,
               console_submit, console_cancel, console_history, console_complete):
        api.register_command(fn)
