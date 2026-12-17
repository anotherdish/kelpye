"""The bundled ``repl`` Plugin's contract: the Console, the eval Commands
and the ``agent-python-*`` Agent Tools. All of them are frontends on the core's
Python Shell (``runtime/python.py``); ``repl`` holds no Python state, so
a Reload rebuilds the Console from ``PythonShell.watch``.

Console (``CONSOLE``, a Buffer the Plugin owns):

- A transcript of every Evaluation, whoever ran it, in order: ``In [n]:``
  and the code, then its outputs, with a ``Result`` as ``Out[n]: `` and its
  first line, further lines below.
  An agent's Evaluation shows its Owner Label after ``In [n]``. A queued
  one shows ``(queued)`` until it runs.
- Below it, an editable input region; only that region can be edited,
  and opening the Console puts the cursor at its end. Its first line is
  drawn after an ``In [n]: `` prompt, ``n`` the number after the newest
  Evaluation's, and each further line after ``...: `` aligned under it,
  in the ``repl-prompt`` face. The prompt isn't Buffer text. The Console is a
  ``REPL`` Buffer, and ``keys.initial_state`` at ``REPL`` is ``IPYTHON``,
  the Console's own input scheme, shown in the mode line; no other Plugin
  binds it, so evil's Keymaps don't apply there. ``CONSOLE_KEYS`` are bound for ``IPYTHON`` at
  ``REPL``; keys bound with no Key State at GLOBAL (``M-x``) still reach it. History recall replaces the region.
  ``console-submit`` runs it with ``console=True`` when
  ``PythonShell.check`` says it is complete, else inserts a newline and
  the indent ``check`` gives; ``invalid`` runs it too, to show the error.
- Outputs are drawn from their bundles in this order: an image of
  ``ui.embed.IMAGE_TYPES`` as an Image Embed in rows below; ``text/html`` as a Page Embed
  with ``scripts=True`` and no handler, so its scripts can't reach the
  Shell; otherwise ``text/plain``. Every Embed's text alternative is the
  bundle's ``text/plain``.
- ``AgentPermissionChanged`` for an ``agent-python-*`` Permission appears as a note line.

Commands: ``eval-expression`` asks for code in a Prompt and shows the
result's ``text/plain`` (or the error) in the Echo Area; ``eval-region``,
``eval-buffer`` and ``eval-line`` run that text of the View's Buffer. All
evaluate with ``console=True`` and ``view`` set, so they appear in the
Console too, as does everything they print. ``console-complete`` opens a
Prompt with ``PythonShell.complete``'s matches at the cursor and replaces
the completed text with the pick.

Agent Tools, each its own Agent Permission (``runtime/agent_permissions.py``):

- ``agent-python-eval`` (``code``; targets): JSON ``{"number", "status",
  "output", "result", "error", "cut", "result_cut"}``: ``output`` is the Streams in
  order and the ``text/plain`` of each ``Display``; ``result`` is the
  ``Result``'s ``text/plain`` or null; ``error`` is ``{"ename", "evalue",
  "traceback"}`` or null. Images of ``ui.embed.IMAGE_TYPES`` follow as
  image content. ``output`` past ``max_output`` characters is cut from
  the front, keeping the end, and ``cut`` says how many characters went;
  ``result`` past ``max_output`` is cut from the end, keeping the start,
  and ``result_cut`` says how many went. Images that would make the result
  too large for the Agent Tool channel are left out, with a note at the
  end of ``output``.
- ``agent-python-complete`` (``code``, ``cursor``): ``start``, ``end`` and
  ``matches`` as ``[text, kind]`` pairs.

``repl`` binds no keys outside the Console; ``system-init.py`` binds
``BINDINGS``.
"""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.keymap import KeyState

PLUGIN = "repl"
CONSOLE = "*python*"
REPL = BufferType("repl", "IPython", parent=SPECIAL, doc="The Python Console: a transcript and an input region.")
IPYTHON = KeyState("ipython")

EVAL_EXPRESSION = "eval-expression"
EVAL_REGION = "eval-region"
EVAL_BUFFER = "eval-buffer"
EVAL_LINE = "eval-line"
OPEN_CONSOLE = "open-python-console"
CONSOLE_SUBMIT = "console-submit"
CONSOLE_CANCEL = "console-cancel"  # the running Evaluation, whoever started it
CONSOLE_HISTORY = "console-history"  # (delta: int) -1 older, +1 newer
CONSOLE_COMPLETE = "console-complete"

BINDINGS = {  # system-init.py, under the SPC leader
    "SPC e e": EVAL_EXPRESSION,
    "SPC e r": EVAL_REGION,
    "SPC e b": EVAL_BUFFER,
    "SPC e l": EVAL_LINE,
    "SPC o p": OPEN_CONSOLE,
}
CONSOLE_KEYS = {  # bound for IPYTHON at REPL; typed text inserts (the Keymap's default)
    "RET": CONSOLE_SUBMIT,
    "C-c C-c": CONSOLE_CANCEL,
    "TAB": CONSOLE_COMPLETE,
    "<up>": (CONSOLE_HISTORY, {"delta": -1}), "C-p": (CONSOLE_HISTORY, {"delta": -1}),
    "M-p": (CONSOLE_HISTORY, {"delta": -1}),
    "<down>": (CONSOLE_HISTORY, {"delta": 1}), "C-n": (CONSOLE_HISTORY, {"delta": 1}),
    "M-n": (CONSOLE_HISTORY, {"delta": 1}),
    # IPython's line editing, through the editing Plugin's commands
    "<left>": ("move", {"unit": "char", "count": -1}), "C-b": ("move", {"unit": "char", "count": -1}),
    "<right>": ("move", {"unit": "char"}), "C-f": ("move", {"unit": "char"}),
    "M-b": ("move", {"unit": "word-start", "count": -1}), "M-f": ("move", {"unit": "word-end"}),
    "<home>": ("move", {"unit": "line-start"}), "C-a": ("move", {"unit": "line-start"}),
    "<end>": ("move", {"unit": "line-end"}), "C-e": ("move", {"unit": "line-end"}),
    "DEL": ("delete", {"unit": "char", "count": -1}), "C-h": ("delete", {"unit": "char", "count": -1}),
    "<delete>": ("delete", {"unit": "char"}), "C-d": ("delete", {"unit": "char"}),
    "C-w": ("delete", {"unit": "word-start", "count": -1}), "M-DEL": ("delete", {"unit": "word-start", "count": -1}),
    "M-d": ("delete", {"unit": "word-end"}),
    "C-k": ("delete", {"unit": "line-end"}), "C-u": ("delete", {"unit": "line-start"}),
    "C-/": "undo", "C-_": "undo",
}


@dataclass(frozen=True)
class ReplConfig:
    """``repl.<field>`` Settings."""

    max_output: int = 20_000  # characters agent-python-eval keeps of output, and of result


__all__ = [
    "BINDINGS", "CONSOLE", "CONSOLE_CANCEL", "CONSOLE_COMPLETE", "CONSOLE_HISTORY", "CONSOLE_KEYS",
    "CONSOLE_SUBMIT", "EVAL_BUFFER", "EVAL_EXPRESSION", "EVAL_LINE", "EVAL_REGION", "IPYTHON",
    "OPEN_CONSOLE", "PLUGIN", "REPL", "ReplConfig",
]
