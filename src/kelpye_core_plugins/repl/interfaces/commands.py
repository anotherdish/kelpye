"""The repl Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command


@abstract_command("repl-expression-eval", label="eval expression")
def repl_expression_eval(code: str = ASKED) -> str:
    """Evaluate ``code`` in the Python Shell and show its value or error in the Echo Area."""
    ...


@abstract_command("repl-region-eval", label="eval region")
def repl_region_eval() -> None:
    """Evaluate the selected text in the Python Shell; it shows in the Python Console."""


@abstract_command("repl-buffer-eval", label="eval buffer")
def repl_buffer_eval() -> None:
    """Evaluate the whole Buffer in the Python Shell; it shows in the Python Console."""


@abstract_command("repl-line-eval", label="eval line")
def repl_line_eval() -> None:
    """Evaluate the cursor's line in the Python Shell; it shows in the Python Console."""


@abstract_command("repl", label="python console")
def repl() -> None:
    """Go to the Python Console, typing at the end of its input. It opens in the main area, or in the
    bottom dock while the main area shows text."""


@abstract_command("repl-console-submit", label="run input")
def repl_console_submit() -> None:
    """Run the Python Console's input if it is complete Python; else start a new line, indented."""


@abstract_command("repl-eval-cancel", label="cancel evaluation")
def repl_eval_cancel() -> None:
    """Cancel the running Evaluation, whoever started it."""


@abstract_command("repl-console-history-move", label="recall input")
def repl_console_history_move(delta: int) -> None:
    """Replace the input with an earlier (``delta`` -1) or later (+1) console input."""


@abstract_command("repl-console-complete", label="complete")
def repl_console_complete() -> None:
    """Complete the Python at the cursor from the Shell's live namespace."""
