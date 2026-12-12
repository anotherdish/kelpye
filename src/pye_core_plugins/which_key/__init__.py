"""The ``which-key`` Plugin (ADR 0016): after a pause in the middle of a
key sequence, a Floating View lists the keys that can follow and what each
runs: the command's label, else the first line of its doc, else its name
(ADR 0019), and prefix names from ``KeyPrefix``. Works for every Plugin's keys.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

from pye.interfaces.config.scope import DEFAULT, USER
from pye.interfaces.config.settings import Setting
from pye.interfaces.runtime.plugin import Plugin, PluginApi

GLOBAL = (USER, DEFAULT)


def _positive(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 5:
        raise ValueError("must be from 0 to 5 seconds")
    return float(value)


DELAY: Setting[float] = Setting("which-key.delay", float, 0.4, "Seconds of pause in a key sequence before the "
                                "list of next keys appears.", workspace="always", validate=_positive)
MAX_HEIGHT: Setting[int] = Setting("which-key.max_height", int, 12, "The most rows the list shows.",
                                   workspace="always")


def render(choices: Any, max_rows: int) -> str:
    """``key  what`` columns: a bound key shows its command's label, doc line
    or name, then the binding's args; a prefix shows its name or how many
    keys are under it."""
    from pye.interfaces.ui.keymap import format_keys

    rows = []
    for c in sorted(choices, key=lambda c: format_keys((c.chord,))):
        key = format_keys((c.chord,))
        if c.bound is None:
            what = f"+{c.label}" if c.label else f"+{c.under} keys"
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
        from pye.interfaces import core_settings
        from pye.interfaces.runtime.events import (
            CommandInvoked,
            KeyPending,
            KeyStateChanged,
            ViewClosed,
            ViewFocused,
        )
        from pye.interfaces.text.text import Position, Range, TextEdit
        from pye.interfaces.ui.style import Style
        from pye.interfaces.ui.view import AtCorner, Corner

        api.declare_setting(DELAY)
        api.declare_setting(MAX_HEIGHT)
        api.declare_setting(core_settings.face("which-key", Style(fg="#d4d4d4", bg="#2d2d30"),
                                               "The which-key list."))
        state: dict[str, Any] = {"generation": 0, "float": None, "buffer": None}

        def close() -> None:
            state["generation"] += 1
            f = state["float"]
            state["float"] = None
            if f is not None:
                client = api.client_for(f)
                if client is not None and any(v is f for v in client.layout.floats()):
                    client.layout.close(f)

        async def show_later(view_id: Any, generation: int) -> None:
            await asyncio.sleep(api.settings.get(DELAY, GLOBAL))
            if generation != state["generation"]:
                return
            view = api.view(view_id)
            client = api.client_for(view) if view is not None else None
            if client is None or not client.keyboard.pending.keys:
                return
            with api.span("which-key.render") as span:
                desc = client.keyboard.describe()
                span.set("choices", len(desc.choices))
                rows = max(api.settings.get(MAX_HEIGHT, GLOBAL), 2)
                body = render(desc.choices, rows)
            if not body:
                return
            b = state["buffer"]
            if b is None or api.buffers.get(b.id) is not b:
                b = api.buffers.create("*which-key*", text=body, listed=False, read_only=True)
                state["buffer"] = b
            else:
                t = b.text
                last = t.line_count - 1
                b.apply([TextEdit(Range(Position(0, 0), Position(last, len(t.line(last)))), body)])
            if state["float"] is None:
                state["float"] = client.layout.float(b, AtCorner(Corner.BOTTOM_LEFT), max_width=100,
                                                     max_height=rows, face="which-key")

        def on_pending(r: Any) -> None:
            e = r.event
            close()
            if e.keys:
                api.spawn_task(show_later(e.view, state["generation"]), name="which-key")

        def on_other(r: Any) -> None:
            close()

        api.subscribe(KeyPending, on_pending)
        for event in (CommandInvoked, ViewFocused, KeyStateChanged, ViewClosed):
            api.subscribe(event, on_other)
