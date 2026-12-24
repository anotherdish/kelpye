"""The core keyboard's ``key.dispatch`` spans: which layer decided
each key and what it did, with names and numbers but never a chord or text.
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

from typing import Any

from kelpye.interfaces.ui.client import TextInput
from tests.unit.interfaces.harness import NORMAL, register_types
from tests.unit.interfaces.harness import async_test, core, register


def dispatches(api: Any) -> list[dict[str, Any]]:
    """The ``key.dispatch`` spans' attributes, oldest first."""
    found = [
        r for root in api.profile.turns(limit=10**9) for r in api.profile.tree(root.id) if r.name == "key.dispatch"
    ]
    return [dict(r.attrs) for r in sorted(found, key=lambda r: r.start_ns)]


@async_test
async def test_each_layer_and_result_is_recorded() -> None:
    async with core() as (api, d):
        assert d is not None
        t_noop = register(api, lambda: None, "t-noop")
        api.keymap.bind(KeyBind("C-c a", t_noop))
        api.keymap.set_default(t_noop)
        register_types(api)
        api.in_scope(NORMAL).keymap.bind(KeyBind("j", t_noop))
        api.profile.start()
        await d.press("C-c a")
        await d.press("x")
        await d.press("C-x")
        await d.send(TextInput("日本"))
        client = api.active_client()
        assert client is not None
        client.view.enter(NORMAL)
        await d.press("j")
        client.keyboard.transient(KeyBind("t", t_noop))
        await d.press("t")
        await d.press("C-g")
        got = dispatches(api)
        seen = [(a["kelpye.key.layer"], a["kelpye.key.result"]) for a in got]
        assert seen == [
            ("keymap", "prefix"),
            ("keymap", "run"),
            ("default", "run"),
            ("keymap", "unbound"),
            ("text-default", "run"),
            ("keymap", "run"),
            ("transient", "run"),
            ("quit", "consumed"),
        ]
        assert got[1]["kelpye.key.length"] == 2 and got[1]["kelpye.key.owner"] == "user"
        assert got[1]["kelpye.key.scope"] == "global" and got[5]["kelpye.key.view_type"] == "normal"
        assert not any(a["kelpye.key.fed"] for a in got)


@async_test
async def test_dispatch_spans_hold_no_keys_or_text() -> None:
    async with core() as (api, d):
        assert d is not None
        t_noop = register(api, lambda: None, "t-noop")
        api.keymap.set_default(t_noop)
        api.profile.start()
        await d.press("q")
        await d.send(TextInput("secretword"))
        for attrs in dispatches(api):
            assert not any(isinstance(v, str) and ("q" == v or "secretword" in v) for v in attrs.values())
