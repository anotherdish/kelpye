"""The starter's keys: every offer placed without conflict, and the keys a
user types reaching the same bindings through each mount (SPC, M-SPC, C-h,
C-w, C-\\ in a terminal), with prompts and raw terminals kept apart."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.core_defaults import FILE, TOGGLE_VIEW_WRAP
from kelpye.interfaces.text.buffer_type import PROMPT, TEXT
from kelpye.interfaces.ui.keymap import Bound, KeyBind, Prefix, parse_keys
from kelpye_core_plugins import starter
from kelpye_core_plugins.assistant.interfaces import ASSISTANT, SUBMIT
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL, VISUAL
from kelpye_core_plugins.repl.interfaces import CONSOLE_CANCEL, IPYTHON, REPL
from kelpye_core_plugins.terminal.interfaces import TERMINAL, TERMINAL_RESTART, TERMINAL_SEND_KEY, TERMINAL_TYPE
from tests.unit.interfaces.harness import async_test, core


def command(api: Any, keys: str, at: object = None, state: object = NORMAL) -> str | None:
    got = api.keys.resolve(parse_keys(keys), at, state)
    return got.command if isinstance(got, Bound) else None


@async_test
async def test_every_offer_is_placed_without_conflict() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert not api.core.keys.unplaced()
        assert api.core.plugins.report is not None and api.core.plugins.report.warnings == ()
        assert api.bind_keys(*starter.PLUGINS) == []


@async_test
async def test_the_leader_is_reached_by_spc_and_m_spc() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for keys, at, state in (("SPC f f", None, NORMAL), ("SPC f f", None, VISUAL), ("M-SPC f f", None, NORMAL),
                                ("M-SPC f f", TEXT, None), ("M-SPC f f", None, INSERT),
                                ("M-SPC f f", TERMINAL_TYPE, TERMINAL)):
            assert command(api, keys, at, state) == "findandpick-files", (keys, at, state)


@async_test
async def test_an_override_in_a_keyspace_applies_under_every_mount() -> None:
    def setup(api: Any) -> None:
        starter.activate(api)
        api.keyspace(FILE).bind(KeyBind("f", "buffer-save"))

    async with core(setup, attach=False) as (api, _):
        assert command(api, "SPC f f") == command(api, "M-SPC f f", None, INSERT) == "buffer-save"


@async_test
async def test_help_is_c_h_everywhere_but_a_raw_terminal() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for at, state in ((None, NORMAL), (None, INSERT), (None, VISUAL), (TEXT, None), (PROMPT, INSERT),
                          (PROMPT, NORMAL), (TERMINAL_TYPE, NORMAL)):
            assert command(api, "C-h k", at, state) == "key-describe", (at, state)
        assert command(api, "C-h", TERMINAL_TYPE, TERMINAL) == "terminal--input"  # to the program


@async_test
async def test_the_leader_is_blocked_in_prompts() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for keys, state in (("SPC", NORMAL), ("M-SPC", INSERT), ("M-SPC", NORMAL)):
            assert not isinstance(api.keys.resolve(parse_keys(keys), PROMPT, state), Prefix), (keys, state)


@async_test
async def test_the_terminal_escape_sends_what_kelpye_would_take() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        got = api.keys.resolve(parse_keys("C-\\ M-SPC"), TERMINAL_TYPE, TERMINAL)
        assert isinstance(got, Bound) and (got.command, got.args) == (TERMINAL_SEND_KEY, (("keys", "M-SPC"),))
        assert command(api, "C-\\ C-q", TERMINAL_TYPE, TERMINAL) == "terminal-key-quote"


@async_test
async def test_c_w_and_spc_w_reach_the_same_window_binding() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        a = api.keys.resolve(parse_keys("C-w v"), None, NORMAL)
        b = api.keys.resolve(parse_keys("SPC w v"), None, NORMAL)
        assert isinstance(a, Bound) and isinstance(b, Bound)
        assert (a.command, a.args, a.file, a.line) == (b.command, b.args, b.file, b.line)
        assert [s.keyspace.name for s in b.path] == ["leader", "window"]


@async_test
async def test_the_window_keyspace_resizes_like_vim() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for keys, args in (("C-w >", {"axis": "width", "by": 1}), ("C-w <", {"axis": "width", "by": -1}),
                           ("C-w +", {"axis": "height", "by": 1}), ("C-w -", {"axis": "height", "by": -1})):
            got = api.keys.resolve(parse_keys(keys), None, NORMAL)
            assert isinstance(got, Bound) and (got.command, dict(got.args)) == ("view-resize", args), keys
        assert command(api, "C-w =") == "view-balance"


@async_test
async def test_local_keys_differ_per_buffer_type() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert command(api, "SPC m c", ASSISTANT, NORMAL) == SUBMIT
        assert command(api, "M-SPC m k", REPL, IPYTHON) == CONSOLE_CANCEL
        assert command(api, "SPC m r", TERMINAL_TYPE, NORMAL) == TERMINAL_RESTART
        assert command(api, "SPC m c", TEXT, NORMAL) is None


@async_test
async def test_spc_t_w_toggles_wrap() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert command(api, "SPC t w") == command(api, "M-SPC t w", None, INSERT) == TOGGLE_VIEW_WRAP


@async_test
async def test_c_n_completes_in_insert_state() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert command(api, "C-n", None, INSERT) == "completion"


@async_test
async def test_c_h_after_a_prefix_lists_the_keys_under_it() -> None:
    async with core(starter.activate) as (api, d):
        assert d is not None
        await d.press("SPC f C-h")
        keys = api.buffers.named("*keys*")
        assert keys is not None
        text = str(keys.text)
        assert text.startswith("Keys after SPC f") and "SPC f f" in text and "findandpick -> FILE" in text


@async_test
async def test_project_keys_are_spc_p_and_c_x_p_and_keys_show_lists_them() -> None:
    from kelpye.interfaces.core_defaults import PROJECT, SHOW_KEYS
    from kelpye_core_plugins.evil.interfaces import EMACS
    from tests.unit.interfaces.harness import view

    project = {"p": "workspace-list", "f": "workspace-favorite-list", "o": "workspace-open", "s": "workspace-select",
               ".": "workspace-current-from-buffer", "t": "workspace-trust", "T": "workspace-untrust",
               "i": "workspaces-show", "w": "buffer-workspace-set", "d": "buffer-workspace-describe"}
    async with core(starter.activate) as (api, _):
        for key, name in project.items():
            assert command(api, f"SPC p {key}") == command(api, f"C-x p {key}", None, EMACS) == name, key
        got = api.keys.resolve(parse_keys("SPC p o"), None, NORMAL)
        assert isinstance(got, Bound) and got.keyspace == PROJECT
        listing = await api.commands.run(SHOW_KEYS, view=view(api), prefix="SPC p")
        for key, name in project.items():  # each key with its command's label and the mounts it crossed
            spec = api.commands.get(name)
            assert spec is not None and f"SPC p {key:<6} {spec.label}  " in listing, key
        assert "-> PROJECT" in listing and "<- p in LEADER" in listing
        assert "+project (project Keyspace)" in await api.commands.run(SHOW_KEYS, view=view(api), prefix="SPC")
