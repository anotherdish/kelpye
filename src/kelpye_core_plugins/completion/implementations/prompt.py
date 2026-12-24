"""The candidate list under a prompt: a Floating View of the active
prompt's ranked candidates, following every ``PromptChanged``."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.runtime.events import EventRecord, PromptChanged
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import AtCorner, Corner
from kelpye_core_plugins.completion.implementations.rows import paint, render
from kelpye_core_plugins.completion.interfaces import MAX_ROWS, PROMPT_LIST, SHOW


def register(api: PluginApi) -> None:
    shown: list[Buffer] = []

    def close() -> None:
        while shown:
            api.buffers.close(shown.pop())  # closes its float too

    def on_prompt(r: EventRecord[PromptChanged]) -> None:
        prompt_view = api.view(r.event.view)
        client = api.client_for(prompt_view) if prompt_view is not None else None
        active = client.prompt.active if client is not None else None
        if client is None or active is None or not active.candidates or not api.settings.get(SHOW, active.view):
            close()
            return
        body, row, start = render([c.label for c in active.candidates], [c.detail for c in active.candidates],
                                  active.selected, MAX_ROWS)
        b = shown[0] if shown and api.buffers.get(shown[0].id) is shown[0] else None
        if b is None:
            close()
            b = api.buffers.create(PROMPT_LIST, text="", listed=False, read_only=True)
            api.in_scope(b).values.set(FOCUSABLE, False)
            shown.append(b)
        window: list[Any] = list(active.candidates[start:start + MAX_ROWS])
        paint(api, b, body, row, [(i, c.positions) for i, c in enumerate(window)])
        client.layout.float(b, AtCorner(Corner.BOTTOM_LEFT), max_width=100, max_height=MAX_ROWS, face="completion")

    api.subscribe(PromptChanged, on_prompt)
