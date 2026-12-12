"""The ``completion`` Plugin (ADR 0016): while a prompt offers candidates,
a Floating View lists them vertically, narrowing as you type; C-n / C-p
(or the arrows) move the selection and RET takes it.

Candidates are narrowed by the core's ranker (``prompt.rank``); this Plugin
sets it to a fuzzy matcher (``implementations/fuzzy.py``: fzy scoring with
fzf's extended syntax, e.g. ``foo 'bar ^src py$ !test``), and draws the
matched characters of each listed candidate with the face
``completion-match``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

from pye.interfaces.config.settings import Setting
from pye.interfaces.runtime.plugin import Plugin, PluginApi
from pye_core_plugins.completion.implementations.fuzzy import Ranker

MAX_ROWS = 10

SHOW: Setting[bool] = Setting(
    "completion.show", bool, True,
    "Whether the candidate list appears under a prompt. A Plugin that draws its own list, such as "
    "findandpick, sets it to False at the prompt View while it is up.",
    workspace="always")


def render(labels: Sequence[str], details: Sequence[str], selected: int | None,
           rows: int) -> tuple[str, int | None, int]:
    """The visible window of candidates around ``selected``: its text, the
    selected row's index in it, and the index of its first candidate."""
    if not labels:
        return "", None, 0
    start = 0
    if selected is not None and selected >= rows:
        start = selected - rows + 1
    shown = range(start, min(start + rows, len(labels)))
    width = max(len(labels[i]) for i in shown)
    lines = [f"{labels[i].ljust(width)}  {details[i]}".rstrip() for i in shown]
    return "\n".join(lines), (selected - start) if selected is not None else None, start


def runs(positions: Sequence[int]) -> list[tuple[int, int]]:
    """Ascending ``positions`` as ``(start, end)`` runs of adjacent ones."""
    out: list[tuple[int, int]] = []
    for p in positions:
        if out and out[-1][1] == p:
            out[-1] = (out[-1][0], p + 1)
        else:
            out.append((p, p + 1))
    return out


class CompletionPlugin(Plugin):
    name: ClassVar[str] = "completion"

    def activate(self, api: PluginApi) -> None:
        from pye.interfaces import core_settings
        from pye.interfaces.runtime.events import PromptChanged
        from pye.interfaces.text.text import Position, Range, TextEdit
        from pye.interfaces.ui.decoration import Span
        from pye.interfaces.ui.style import Style
        from pye.interfaces.ui.view import AtCorner, Corner

        api.declare_setting(core_settings.face("completion", Style(fg="#d4d4d4", bg="#252526"),
                                               "The candidate list."))
        api.declare_setting(core_settings.face("completion-selected", Style(reverse=True),
                                               "The selected candidate."))
        api.declare_setting(core_settings.face("completion-match", Style(fg="#18a3ff", bold=True),
                                               "The characters of a candidate that the input matched."))
        api.declare_setting(SHOW)
        api.values.set(core_settings.PROMPT_RANK, Ranker())
        state: dict[str, Any] = {"float": None, "buffer": None}

        def close() -> None:
            f = state["float"]
            state["float"] = None
            if f is not None:
                client = api.client_for(f)
                if client is not None and any(v is f for v in client.layout.floats()):
                    client.layout.close(f)

        def on_prompt(r: Any) -> None:
            prompt_view = api.view(r.event.view)
            client = api.client_for(prompt_view) if prompt_view is not None else None
            active = client.prompt.active if client is not None else None
            if active is None or not active.candidates or not api.settings.get(SHOW, active.view.scope):
                close()
                return
            labels = [c.label for c in active.candidates]
            details = [c.detail for c in active.candidates]
            body, row, start = render(labels, details, active.selected, MAX_ROWS)
            b = state["buffer"]
            if b is None or api.buffers.get(b.id) is not b:
                b = api.buffers.create("*completions*", text=body, listed=False, read_only=True)
                state["buffer"] = b
            else:
                t = b.text
                last = t.line_count - 1
                b.apply([TextEdit(Range(Position(0, 0), Position(last, len(t.line(last)))), body)])
            layer = api.decoration_layer(b, "completion-selected")
            spans = []
            if row is not None:
                spans.append(Span(Range(Position(row, 0), Position(row, len(b.text.line(row)))), "completion-selected"))
            layer.replace(spans, version=b.version)
            matches = [Span(Range(Position(r, a), Position(r, z)), "completion-match")
                       for r, c in enumerate(active.candidates[start:start + MAX_ROWS])
                       for a, z in runs(c.positions)]
            api.decoration_layer(b, "completion-match", priority=1).replace(matches, version=b.version)
            if state["float"] is None:
                state["float"] = client.layout.float(b, AtCorner(Corner.BOTTOM_LEFT), max_width=100,  # type: ignore[union-attr]
                                                     max_height=MAX_ROWS, face="completion")

        api.subscribe(PromptChanged, on_prompt)
