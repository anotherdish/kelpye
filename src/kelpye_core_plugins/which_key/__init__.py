"""The ``which-key`` Plugin: after a pause in the middle of a
key sequence, a Floating View lists the keys that can follow and what each
runs: the command's label, else the first line of its doc, else its name,
and for a prefix that leads to a group its label (``KeyChoice.group``).
Works for every Plugin's keys.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import FOCUSABLE, WRAP
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi



def _positive(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 5:
        raise ValueError("must be from 0 to 5 seconds")
    return float(value)


DELAY: Setting[float] = Setting("which-key.delay", float, 0.4, "Seconds of pause in a key sequence before the "
                                "list of next keys appears.", read_at="global", validate=_positive)
MAX_HEIGHT: Setting[int] = Setting("which-key.max_height", int, 12, "The most rows the list shows.",
                                   read_at="global")


def render(choices: Any, max_rows: int) -> str:
    """``key  what`` columns: a bound key shows its command's label, doc line
    or name, then the binding's args; a prefix shows its name or how many
    keys are under it."""
    from kelpye.interfaces.ui.keymap import format_keys

    rows = []
    for c in sorted(choices, key=lambda c: format_keys((c.chord,))):
        key = format_keys((c.chord,))
        if c.bound is None:
            what = f"+{c.group.label}" if c.group is not None else f"+{c.under} keys"
        else:
            what = c.bound.label or c.bound.doc or c.bound.command
            if c.bound.args:
                what += " " + " ".join(f"{k}={v}" for k, v in c.bound.args)
        rows.append((key, what))
    if not rows:
        return ""
    width = max(len(k) for k, _ in rows)
    lines = [f"{k.ljust(width)}  {w}" for k, w in rows]
    if len(lines) > max_rows:
        more = len(lines) - (max_rows - 1)
        lines = lines[: max_rows - 1] + [f"… {more} more"]
    return "\n".join(lines)


class WhichKeyPlugin(Plugin):
    name: ClassVar[str] = "which-key"

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import (
            CommandInvoked,
            KeyPending,
            ViewTypesChanged,
            ViewClosed,
            ViewFocused,
        )
        from kelpye.interfaces.text.text import Position, Range, TextEdit
        from kelpye.interfaces.ui.style import Style
        from kelpye.interfaces.ui.view import AtCorner, Corner, Wrap

        api.declare_setting(DELAY)
        api.declare_setting(MAX_HEIGHT)
        api.declare_setting(core_settings.face("which-key", Style(inherit=("surface",)),
                                               "The which-key list."))
        state: dict[str, Any] = {"generation": 0, "buffer": None}

        def close() -> None:
            state["generation"] += 1
            b, state["buffer"] = state["buffer"], None
            if b is not None:
                api.buffers.close(b)  # closes its float too

        async def show_later(view_id: Any, generation: int) -> None:
            await asyncio.sleep(api.settings.get(DELAY))
            if generation != state["generation"]:
                return
            view = api.view(view_id)
            client = api.client_for(view) if view is not None else None
            if client is None or not client.keyboard.pending.keys:
                return
            with api.span("which-key.render") as span:
                desc = client.keyboard.describe()
                span.set("choices", len(desc.choices))
                rows = max(api.settings.get(MAX_HEIGHT), 2)
                body = render(desc.choices, rows)
            if not body:
                return
            b = state["buffer"]
            if b is None or api.buffers.get(b.id) is not b:
                b = api.buffers.create("*which-key*", text=body, listed=False, read_only=True)
                api.in_scope(b).values.set(FOCUSABLE, False)
                api.in_scope(b).values.set(WRAP, Wrap.OFF)  # a grid sized to fit
                state["buffer"] = b
            else:
                t = b.text
                last = t.line_count - 1
                b.apply([TextEdit(Range(Position(0, 0), Position(last, len(t.line(last)))), body)])
            client.layout.float(b, AtCorner(Corner.BOTTOM_LEFT), max_width=100, max_height=rows, face="which-key")

        def on_pending(r: Any) -> None:
            e = r.event
            close()
            if e.keys:
                api.spawn_task(show_later(e.view, state["generation"]), name="which-key")

        def on_other(r: Any) -> None:
            close()

        api.subscribe(KeyPending, on_pending)
        for event in (CommandInvoked, ViewFocused, ViewTypesChanged, ViewClosed):
            api.subscribe(event, on_other)
