"""Keymap binding and KeyResolver resolution (ui/keymap.py), and key presses
dispatched through them.
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.config.scope import GLOBAL, ScopeKind, ScopeRef
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.events import CommandInvoked, KeyPending
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.keymap import (
    MAX_BINDING_ARGS,
    MAX_KEY_NAME,
    MAX_KEY_TEXT,
    MAX_SEQUENCE,
    Bound,
    Key,
    KeyBind,
    KeyChoice,
    KeyChord,
    KeyPrefix,
    Prefix,
    Unbound,
    key_prefix,
    parse_keys,
)
from tests.unit.interfaces.harness import allow_agents, async_test, core, logged, view
from tests.unit.interfaces.ui.ui_helpers import agent, at_view, client, recorder
from kelpye.interfaces.ui.keymap import ANY_STATE, MAX_KEY_STATE, KeyState

INSERT = KeyState("insert")
NORMAL = KeyState("normal")


def resolve(api: UserApi, spec: str, at_view_=None, state=None):
    v = at_view_ or view(api)
    return api.keys.resolve(parse_keys(spec), v, state)


def command_of(resolution) -> str:
    assert isinstance(resolution, Bound), resolution
    return resolution.command


# --- Keymap.bind / unbind ---------------------------------------------------


@async_test
async def test_bound_sequence_resolves_to_command_name():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        assert command_of(resolve(api, "C-c a")) == "cmd-a"


@async_test
async def test_proper_prefix_of_a_binding_is_a_prefix():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        assert resolve(api, "C-c") == Prefix()


@async_test
async def test_unbound_sequence():
    async with core() as (api, _):
        assert resolve(api, "C-c z") == Unbound()


@async_test
async def test_bind_accepts_a_key_sequence():
    async with core() as (api, _):
        api.keymap.bind(KeyBind(parse_keys("C-c b"), "cmd-b"))
        assert command_of(resolve(api, "C-c b")) == "cmd-b"


@async_test
async def test_bind_under_a_full_binding_raises():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c", "cmd-c"))
        with pytest.raises(ValueError):
            api.keymap.bind(KeyBind("C-c a", "cmd-a"))


@async_test
async def test_bind_over_an_existing_prefix_raises():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        with pytest.raises(ValueError):
            api.keymap.bind(KeyBind("C-c", "cmd-c"))


@async_test
async def test_rebinding_same_keys_replaces_the_command():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "old"))
        api.keymap.bind(KeyBind("C-c a", "new"))
        assert command_of(resolve(api, "C-c a")) == "new"


@async_test
async def test_unbind_removes_the_binding():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        api.keymap.unbind("C-c a")
        assert resolve(api, "C-c a") == Unbound()


@async_test
async def test_bind_resolves_the_name_at_press_time():
    async with core() as (api, d):
        api.keymap.bind(KeyBind("C-c a", "late"))  # no such command yet
        runs = recorder(api, "late")
        await d.press("C-c a")
        assert len(runs) == 1


# --- KeyResolver.resolve ------------------------------------------------------


@async_test
async def test_more_specific_scope_wins():
    async with core() as (api, _):
        v = view(api)
        other = client(api).layout.split(v, focus=False)
        api.keymap.bind(KeyBind("C-c a", "user-cmd"))
        at_view(api, v).keymap.bind(KeyBind("C-c a", "view-cmd"))
        assert command_of(resolve(api, "C-c a", v)) == "view-cmd"
        assert command_of(resolve(api, "C-c a", other)) == "user-cmd"


@async_test
async def test_resolving_at_none_sees_global_keymaps_only():
    async with core() as (api, _):
        v = view(api)
        api.state_keymap(NORMAL).bind(KeyBind("C-c a", "global-cmd"))
        at_view(api, v).state_keymap(NORMAL).bind(KeyBind("C-c a", "view-cmd"))
        api.at(v.buffer).state_keymap(NORMAL).bind(KeyBind("C-c b", "buffer-cmd"))
        assert command_of(api.keys.resolve(parse_keys("C-c a"), None, NORMAL)) == "global-cmd"
        assert isinstance(api.keys.resolve(parse_keys("C-c b"), None, NORMAL), Unbound)


@async_test
async def test_more_specific_default_beats_less_specific_exact_binding():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("a", "user-a"))
        at_view(api, view(api)).keymap.set_default("view-insert")
        assert command_of(resolve(api, "a")) == "view-insert"


@async_test
async def test_newer_keymap_decides_at_one_scope_whether_exact_or_prefix():
    async with core() as (api, _):
        api.child("older").keymap.bind(KeyBind("C-c", "exact"))  # same Layer as its siblings
        api.child("newer").keymap.bind(KeyBind("C-c a", "longer"))
        assert resolve(api, "C-c") == Prefix()
        api.child("newest").keymap.bind(KeyBind("C-c", "newest"))
        assert command_of(resolve(api, "C-c")) == "newest"


@async_test
async def test_prefix_beats_default_at_one_scope():
    async with core() as (api, _):
        api.child("older").keymap.set_default("insert")
        api.child("newer").keymap.bind(KeyBind("a b", "ab"))
        assert resolve(api, "a") == Prefix()


@async_test
async def test_newer_keymap_wins_at_one_scope_and_older_returns_after_close():
    async with core() as (api, _):
        api.child("older").keymap.bind(KeyBind("C-c a", "old"))
        newer = api.child("newer")
        newer.keymap.bind(KeyBind("C-c a", "new"))
        assert command_of(resolve(api, "C-c a")) == "new"
        newer.close()
        assert command_of(resolve(api, "C-c a")) == "old"


@async_test
async def test_default_applies_only_to_single_printable_chords():
    async with core() as (api, _):
        api.keymap.set_default("insert")
        assert command_of(resolve(api, "a")) == "insert"
        assert command_of(resolve(api, "SPC")) == "insert"
        assert resolve(api, "C-a") == Unbound()
        assert resolve(api, "<f5>") == Unbound()
        assert resolve(api, "a b") == Unbound()


@async_test
async def test_set_default_none_removes_the_default():
    async with core() as (api, _):
        api.keymap.set_default("insert")
        api.keymap.set_default(None)
        assert resolve(api, "a") == Unbound()


@async_test
async def test_bound_carries_owner_scope_state_and_via():
    """``Bound.layer`` is pinned in config/test_layers.py."""
    async with core() as (api, _):
        v = view(api)
        at_view(api, v).keymap.bind(KeyBind("C-c a", "cmd-a"))
        b = resolve(api, "C-c a")
        assert (b.command, b.owner, b.scope, b.state, b.via) == (
            "cmd-a", api.owner, ScopeRef(ScopeKind.VIEW, v.id), None, "keymap")
        api.state_keymap(NORMAL).set_default("ignore")
        b = resolve(api, "x", state=NORMAL)
        assert (b.command, b.owner, b.scope, b.state, b.via) == ("ignore", api.owner, GLOBAL, NORMAL, "default")


@async_test
async def test_keymap_removed_with_its_owner():
    async with core() as (api, _):
        child = api.child("tmp")
        child.keymap.bind(KeyBind("C-c a", "cmd-a"))
        child.close()
        assert resolve(api, "C-c a") == Unbound()


@async_test
async def test_view_keymap_removed_when_view_closes():
    async with core() as (api, _):
        v = view(api)
        other = client(api).layout.split(v, focus=False)
        at_view(api, other).keymap.bind(KeyBind("C-c a", "cmd-a"))
        client(api).layout.close(other)
        assert resolve(api, "C-c a", v) == Unbound()


# --- Key States ------------------------------------------------------------


@async_test
async def test_a_state_keymap_beats_a_stateless_one_at_the_same_scope():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("x", "plain"))
        api.state_keymap(NORMAL).bind(KeyBind("x", "normal-x"))
        assert command_of(resolve(api, "x", state=NORMAL)) == "normal-x"
        assert command_of(resolve(api, "x", state=INSERT)) == "plain"
        assert command_of(resolve(api, "x")) == "plain"


@async_test
async def test_a_more_specific_scope_beats_a_state_keymap_at_a_less_specific_one():
    async with core() as (api, _):
        v = view(api)
        api.state_keymap(NORMAL).bind(KeyBind("x", "normal-x"))
        at_view(api, v).keymap.bind(KeyBind("x", "view-x"))
        assert command_of(resolve(api, "x", state=NORMAL)) == "view-x"


@async_test
async def test_a_state_default_beats_a_stateless_exact_binding_at_the_same_scope():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("x", "plain"))
        api.state_keymap(NORMAL).set_default("undefined")
        assert command_of(resolve(api, "x", state=NORMAL)) == "undefined"


@async_test
async def test_exact_and_prefix_beat_a_newer_keymaps_default_in_one_level():
    async with core() as (api, _):
        older = api.child("older")
        older.keymap.bind(KeyBind("a", "exact"))
        older.keymap.bind(KeyBind("b c", "bc"))
        api.child("newer").keymap.set_default("insert")
        assert command_of(resolve(api, "a")) == "exact"
        assert resolve(api, "b") == Prefix()
        assert command_of(resolve(api, "z")) == "insert"


@async_test
async def test_a_state_keymap_takes_a_key_state_value():
    async with core() as (api, _):
        with pytest.raises(TypeError):
            api.state_keymap("normal")  # type: ignore[arg-type]


@async_test
async def test_default_for_committed_text_follows_the_layers():
    async with core() as (api, _):
        v = view(api)
        assert api.keys.default(v) is None
        api.keymap.set_default("user-insert")
        api.state_keymap(INSERT).set_default("state-insert")
        assert api.keys.default(v).command == "user-insert"
        assert api.keys.default(v, INSERT).command == "state-insert"
        at_view(api, v).keymap.set_default("view-insert")
        assert api.keys.default(v, INSERT).command == "view-insert"


# --- binding checks -----------------------------------------------------------


@async_test
async def test_bind_with_args_gives_bound_args():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("w", "vi.operator", {"motion": "word", "count": 2, "linewise": False}))
        assert resolve(api, "w").args == (("motion", "word"), ("count", 2), ("linewise", False))


@async_test
async def test_bind_refuses_bad_args():
    async with core() as (api, _):
        for args in ({"x": 1.5}, {"x": [1]}, {"Bad": 1}, {"x": "y" * 257},
                     {f"a{i}": i for i in range(MAX_BINDING_ARGS + 1)}):
            with pytest.raises(ValueError):
                api.keymap.bind(KeyBind("w", "cmd", args))


@async_test
async def test_c_g_can_not_be_bound_anywhere_in_a_sequence():
    async with core() as (api, _):
        for spec in ("C-g", "C-x C-g", "C-g a"):
            with pytest.raises(ValueError):
                api.keymap.bind(KeyBind(spec, "cmd"))


@async_test
async def test_bind_refuses_long_sequences_and_mouse_keys_inside_sequences():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.keymap.bind(KeyBind(" ".join(["a"] * (MAX_SEQUENCE + 1)), "cmd"))
        api.keymap.bind(KeyBind(" ".join(["b"] * MAX_SEQUENCE), "cmd"))
        with pytest.raises(ValueError):
            api.keymap.bind(KeyBind("C-c <mouse-1>", "cmd"))
        api.keymap.bind(KeyBind("<mouse-1>", "cmd"))


def test_key_names_and_text_are_capped():
    KeyChord("x" * MAX_KEY_NAME)
    with pytest.raises(ValueError):
        KeyChord("x" * (MAX_KEY_NAME + 1))
    Key(KeyChord("a"), "a" * MAX_KEY_TEXT)
    for bad in ("a" * (MAX_KEY_TEXT + 1), "\x1b", ""):
        with pytest.raises(ValueError):
            Key(KeyChord("a"), bad)


def test_mouse_chords_are_recognised():
    assert all(parse_keys(s)[0].is_mouse for s in ("<mouse-1>", "<mouse-3-release>", "C-<mouse-2-drag>", "<wheel-up>"))
    assert not any(parse_keys(s)[0].is_mouse for s in ("a", "<return>", "<mouse>", "<wheel-in>"))


# --- Configuration check for Agent Sessions -------------------------------


@pytest.mark.security
@async_test
async def test_an_agent_session_can_not_change_keymaps():
    async with core() as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        api.keymap.bind(KeyBind("a", "cmd"))
        with session.acting():
            for change in (lambda: api.keymap.bind(KeyBind("b", "cmd")), lambda: api.keymap.unbind("a"),
                           lambda: api.keymap.set_default("cmd"), lambda: session.keymap.bind(KeyBind("c", "cmd"))):
                with pytest.raises(ConfigurationRefused):
                    change()
            nested = session.child("tool")
            with nested.acting(), pytest.raises(ConfigurationRefused):
                api.keymap.bind(KeyBind("d", "cmd"))
        assert command_of(resolve(api, "a")) == "cmd"
        assert resolve(api, "b") == Unbound()


@pytest.mark.security
@async_test
async def test_a_command_run_by_an_agent_session_can_not_bind_keys():
    async with core(allow_agents) as (api, _):
        errors: list[str] = []

        def binder() -> None:
            try:
                api.keymap.bind(KeyBind("z", "cmd"))
            except ConfigurationRefused:
                errors.append("refused")

        from tests.unit.interfaces.harness import register

        register(api, binder, "t-binder")
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            await api.commands.run("t-binder")
        await api.commands.run("t-binder")
        assert errors == ["refused"]
        assert command_of(resolve(api, "z")) == "cmd"


@async_test
async def test_a_labelled_owner_that_is_not_an_agent_session_may_bind():
    async with core() as (api, _):
        helper = agent(api)
        with helper.acting():
            helper.keymap.bind(KeyBind("C-c a", "agent-cmd"))
        assert command_of(resolve(api, "C-c a")) == "agent-cmd"


# --- describe / where_is ------------------------------------------------------


@async_test
async def test_describe_lists_next_chords_with_prefix_counts():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        api.keymap.bind(KeyBind("C-c b c", "cmd-bc"))
        api.keymap.bind(KeyBind("C-c b d", "cmd-bd"))
        api.keymap.bind(KeyBind("C-x a", "other"))
        choices = {c.chord: c for c in api.keys.describe(parse_keys("C-c"), view(api))}
        assert set(choices) == set(parse_keys("a b"))
        assert choices[parse_keys("a")[0]].bound.command == "cmd-a"
        assert choices[parse_keys("b")[0]] == KeyChoice(parse_keys("b")[0], None, 2)


@async_test
async def test_describe_reports_the_newest_prefix_label_of_the_deciding_layer():
    async with core() as (api, _):
        mine = api.child("mine")  # same Layer as its sibling
        mine.keymap.bind(KeyBind("C-c f f", "find"))
        mine.keymap.bind(KeyPrefix("C-c f", "+file"))
        other = api.child("other")
        other.keymap.bind(KeyPrefix("C-c f", "+files"))
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.label == "+files" and choice.under == 1
        other.keymap.unbind("C-c f")
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.label == "+file"
        with pytest.raises(ValueError):
            mine.keymap.bind(KeyPrefix("C-c f", "x" * 40))


@pytest.mark.security
@async_test
async def test_an_agent_session_can_not_label_keys():
    async with core() as (api, _):
        session = api.child("s", agent_session=True)
        with session.acting(), pytest.raises(ConfigurationRefused):
            session.keymap.bind(KeyPrefix("C-c", "+mine"))


@async_test
async def test_describe_leaves_out_what_is_shadowed():
    async with core() as (api, _):
        v = view(api)
        api.keymap.bind(KeyBind("C-c a", "user-cmd"))
        api.keymap.bind(KeyBind("C-c b", "user-b"))
        at_view(api.child("v1"), v).keymap.bind(KeyBind("C-c a", "view-cmd"))  # same Layer as v2's below
        choices = {c.chord: c.bound.command for c in api.keys.describe(parse_keys("C-c"), v)}
        assert choices == {parse_keys("a")[0]: "view-cmd", parse_keys("b")[0]: "user-b"}
        at_view(api.child("v2"), v).keymap.bind(KeyBind("C-c", "view-c"))
        assert api.keys.describe(parse_keys("C-c"), v) == ()


@async_test
async def test_describe_of_the_empty_prefix_honours_defaults_and_state():
    async with core() as (api, _):
        v = view(api)
        api.keymap.bind(KeyBind("x", "user-x"))
        api.keymap.bind(KeyBind("C-x", "user-c-x"))
        at_view(api, v).keymap.set_default("insert")
        api.state_keymap(NORMAL).bind(KeyBind("y", "normal-y"))
        chords = {c.chord for c in api.keys.describe((), v)}
        assert chords == {parse_keys("C-x")[0]}  # the View's default takes x
        assert {c.chord for c in api.keys.describe((), v, NORMAL)} == {parse_keys("C-x")[0]}


@async_test
async def test_where_is_honours_state_and_shadowing():
    async with core() as (api, _):
        v = view(api)
        api.keymap.bind(KeyBind("C-c a", "target"))
        api.keymap.bind(KeyBind("C-c b", "target"))
        at_view(api, v).keymap.bind(KeyBind("C-c b", "else"))
        api.state_keymap(NORMAL).bind(KeyBind("t", "target"))
        assert list(api.keys.where_is("target", v)) == [parse_keys("C-c a")]
        assert set(api.keys.where_is("target", v, NORMAL)) == {parse_keys("C-c a"), parse_keys("t")}


@async_test
async def test_the_prefix_index_follows_bind_unbind_and_rebind():
    async with core() as (api, _):
        km = api.keymap
        km.bind(KeyBind("C-c a b", "ab"))
        km.bind(KeyBind("C-c a c", "ac"))
        km.unbind("C-c a b")
        assert resolve(api, "C-c a") == Prefix()
        km.unbind("C-c a c")
        assert resolve(api, "C-c") == Unbound()
        km.bind(KeyBind("C-c", "now-exact"))  # no longer a prefix, so allowed
        assert command_of(resolve(api, "C-c")) == "now-exact"
        km.unbind("C-c")
        km.bind(KeyBind("C-c a", "x"))
        km.bind(KeyBind("C-c a", "y"))
        km.unbind("C-c a")
        assert resolve(api, "C-c") == Unbound()


# --- fallbacks --------------------------------------------------------------------


@async_test
async def test_kp_enter_runs_the_return_binding_only_when_unbound():
    async with core() as (api, d):
        ret = recorder(api, "t-ret")
        kp = recorder(api, "t-kp")
        api.keymap.bind(KeyBind("RET", "t-ret"))
        api.keymap.bind(KeyBind("C-<return>", "t-ret"))
        await d.press("<kp-enter>")
        await d.press("C-<kp-enter>")
        assert len(ret) == 2
        api.keymap.bind(KeyBind("<kp-enter>", "t-kp"))
        await d.press("<kp-enter>")
        assert (len(ret), len(kp)) == (2, 1)


# --- pressing keys ------------------------------------------------------------


@async_test
async def test_press_runs_bound_command_with_ctx_key():
    async with core() as (api, d):
        runs = recorder(api, "cmd-a")
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        await d.press("C-c a")
        assert len(runs) == 1
        assert runs[0].key is not None
        assert runs[0].key.chord == parse_keys("a")[0]


@async_test
async def test_key_run_has_user_source_and_the_binding():
    async with core() as (api, d):
        recorder(api, "cmd-a")
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        await d.press("C-c a")
        [rec] = logged(api, CommandInvoked)
        assert rec.source == "user"
        assert rec.event.keys == parse_keys("C-c a")
        assert rec.event.binding is not None and rec.event.binding.owner == api.owner


@async_test
async def test_prefix_publishes_key_pending():
    async with core() as (api, d):
        recorder(api, "cmd-a")
        api.keymap.bind(KeyBind("C-c a", "cmd-a"))
        await d.press("C-c")
        [rec] = logged(api, KeyPending)
        assert rec.event.keys == parse_keys("C-c")
        assert rec.event.view == view(api).id


@async_test
async def test_unbound_key_runs_nothing():
    async with core() as (api, d):
        await d.press("C-c z")
        assert logged(api, CommandInvoked) == []


@async_test
async def test_missing_command_is_reported_without_command_events():
    async with core() as (api, d):
        api.keymap.bind(KeyBind("C-c a", "no-such-command"))
        await d.press("C-c a")
        assert logged(api, CommandInvoked) == []
        assert "no-such-command" in d.echo()


# --- Owner Labels -----------------------------------------------------------------


@async_test
async def test_labelled_keymap_applies_like_any_other():
    """A label is provenance, not a limit."""
    async with core() as (api, _):
        agent(api).keymap.bind(KeyBind("C-c a", "agent-cmd"))
        assert command_of(resolve(api, "C-c a")) == "agent-cmd"




# --- KeyBind, KeyPrefix and labels from commands -----------------------------


def test_keybind_parses_and_checks_itself():
    from kelpye.interfaces.runtime.command import command

    @command()
    def toggle_thing() -> None:
        """Toggle the thing."""

    assert KeyBind("C-c a", "cmd").keys == parse_keys("C-c a")
    assert KeyBind(parse_keys("a")[0], "cmd").keys == parse_keys("a")
    assert KeyBind("w", "op", {"motion": "word"}).args == (("motion", "word"),)
    assert KeyBind("C-c t", toggle_thing).command == "toggle-thing"
    for bad in (("C-g", "x"), ("a <mouse-1>", "x"), (" ".join("a" * (MAX_SEQUENCE + 1)), "x"), ("a", "")):
        with pytest.raises(ValueError):
            KeyBind(*bad)
    with pytest.raises(ValueError):
        KeyBind("a", "x", {f"a{i}": i for i in range(MAX_BINDING_ARGS + 1)})
    for not_a_command in (lambda: None, 3):
        with pytest.raises(TypeError):
            KeyBind("a", not_a_command)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        KeyPrefix("C-c", "x" * 33)


@async_test
async def test_bind_is_all_or_nothing():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.keymap.bind(KeyBind("C-c a", "ok"), KeyBind("C-x", "x"), KeyBind("C-x f", "clash"))
        assert resolve(api, "C-c a") == Unbound() and resolve(api, "C-x") == Unbound()
        api.keymap.bind(KeyBind("C-c a", "first"))
        api.keymap.bind(KeyBind("C-c a", "second"))  # a later call replaces
        assert command_of(resolve(api, "C-c a")) == "second"
        with pytest.raises(TypeError):
            api.keymap.bind(KeyBind("C-c b", "ok"), ("C-c c", "x"))  # type: ignore[arg-type]
        assert resolve(api, "C-c b") == Unbound()


@async_test
async def test_a_prefix_name_is_not_a_binding_and_replaces_one():
    async with core() as (api, _):
        api.keymap.bind(KeyPrefix("C-c f", "file"))
        assert resolve(api, "C-c f") == Unbound() and resolve(api, "C-c") == Unbound()
        api.keymap.bind(KeyBind("C-c f", "cmd"))
        assert command_of(resolve(api, "C-c f")) == "cmd"
        api.keymap.bind(KeyPrefix("C-c f", "file"), KeyBind("C-c f f", "find"))  # the name replaces the binding
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.bound is None and choice.label == "file" and choice.under == 1


@async_test
async def test_bound_carries_the_commands_label_and_first_doc_line():
    from kelpye.interfaces.runtime.command import command

    @command("t-find", label="find")
    def t_find() -> None:
        """Find a thing.

        More words."""

    @command("t-plain")
    def t_plain() -> None:
        """Do the plain thing."""

    async with core() as (api, _):
        api.register_command(t_find)
        api.register_command(t_plain)
        api.keymap.bind(KeyBind("C-c f", t_find), KeyBind("C-c p", "t-plain"), KeyBind("C-c m", "t-missing"))
        f, p, m = (resolve(api, k) for k in ("C-c f", "C-c p", "C-c m"))
        assert isinstance(f, Bound) and (f.label, f.doc) == ("find", "Find a thing.")
        assert isinstance(p, Bound) and (p.label, p.doc) == (None, "Do the plain thing.")
        assert isinstance(m, Bound) and (m.label, m.doc) == (None, "")
        @command("t-find")
        def t_find2() -> None:
            """Find another way."""

        api.register_command(t_find2)  # shadows t-find: the label follows the command that would run now
        f = resolve(api, "C-c f")
        assert isinstance(f, Bound) and (f.label, f.doc) == (None, "Find another way.")


def test_a_command_label_is_checked():
    from kelpye.interfaces.runtime.command import command

    for bad in ("x" * 33, "a\nb", ""):
        with pytest.raises(ValueError):
            command("t", label=bad)


# --- owner order and shadowed bindings ------------------------------------------------------


def _binder(name: str, command: str):
    from kelpye.interfaces.runtime.plugin import Plugin, PluginApi

    class P(Plugin):
        def activate(self, api: PluginApi) -> None:
            api.keymap.bind(KeyBind("C-c o", command))

    P.name = name  # type: ignore[misc]
    return P


@pytest.mark.parametrize("user_first", [True, False])
@async_test
async def test_the_users_keymap_beats_a_plugins_whatever_was_bound_first(user_first: bool):
    async with core() as (api, _):
        if user_first:
            api.keymap.bind(KeyBind("C-c o", "t-user"))
        api.enable(_binder("plug", "t-plug"))
        if not user_first:
            api.keymap.bind(KeyBind("C-c o", "t-user"))
        assert command_of(resolve(api, "C-c o")) == "t-user"


@async_test
async def test_a_later_enabled_plugin_beats_an_earlier_one():
    async with core() as (api, _):
        first, second = _binder("first", "t-first"), _binder("second", "t-second")
        api.enable(first)
        api.enable(second)
        assert command_of(resolve(api, "C-c o")) == "t-second"
        api.disable(first)
        api.enable(first)  # enabled again: now the later one
        assert command_of(resolve(api, "C-c o")) == "t-first"


@async_test
async def test_bindings_lists_the_winner_then_what_it_shadows():
    async with core() as (api, _):
        api.enable(_binder("plug", "t-plug"))
        api.keymap.bind(KeyBind("C-c o", "t-user"))
        v = view(api)
        at_view(api, v).keymap.bind(KeyBind("C-c o", "t-view"))
        found = api.keys.bindings(parse_keys("C-c o"), v)
        assert [(b.command, b.owner) for b in found] == [("t-view", "user"), ("t-user", "user"), ("t-plug", "plug")]
        assert found[0].scope == v.scope[0] and found[1].scope == GLOBAL
        assert not api.keys.bindings(parse_keys("C-c z"), v)


@async_test
async def test_bindings_follow_the_key_state():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("x", "t-plain"))
        api.state_keymap(NORMAL).bind(KeyBind("x", "t-normal"))
        found = api.keys.bindings(parse_keys("x"), view(api), NORMAL)
        assert [b.command for b in found] == ["t-normal", "t-plain"] and found[0].state == NORMAL
        assert [b.command for b in api.keys.bindings(parse_keys("x"), view(api))] == ["t-plain"]


@async_test
async def test_bindings_first_entry_loses_to_an_earlier_levels_default():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("x", "t-plain"))
        api.state_keymap(NORMAL).set_default("t-normal-default")
        assert command_of(resolve(api, "x", state=NORMAL)) == "t-normal-default"
        assert [b.command for b in api.keys.bindings(parse_keys("x"), view(api), NORMAL)] == ["t-plain"]


# --- KeyState values ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "Normal", "op_pending", "-a", "x" * (MAX_KEY_STATE + 1), 3])
def test_key_state_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        KeyState(name)


def test_a_key_state_is_its_name_and_not_a_string():
    assert KeyState("normal") == NORMAL and hash(KeyState("normal")) == hash(NORMAL)
    assert NORMAL != "normal"


def test_key_states_and_any_state_print_short():
    assert repr(NORMAL) == "KeyState('normal')"
    assert repr(ANY_STATE) == "ANY_STATE"


# --- keymaps(): every Keymap at one Scope ----------------------------------------------------


@async_test
async def test_keymaps_lists_every_state_at_one_scope_stateless_first():
    from kelpye.interfaces.ui.keymap import KeymapInfo

    async with core() as (api, _):
        insert = KeyState("insert")
        api.state_keymap(NORMAL).bind(KeyBind("j", "down"))
        api.state_keymap(insert).set_default("text-insert")
        api.keymap.bind(KeyBind("M-x", "execute"), KeyPrefix("C-c f", "+file"), KeyBind("C-c f f", "find"))
        helper = api.child("helper")
        helper.keymap.bind(KeyBind("C-c h", "help"))
        at_view(api, view(api)).keymap.bind(KeyBind("x", "view-x"))
        infos = api.keys.keymaps(GLOBAL)
        assert all(isinstance(i, KeymapInfo) for i in infos)
        # Each group in stack order: the user's Layer before its child's ("plugin").
        assert [(i.owner, i.state) for i in infos] == [("user", None), (helper.owner, None), ("user", insert),
                                                       ("user", NORMAL)]
        mine = infos[0]
        assert {kb.keys for kb, _ in mine.bindings} == {parse_keys("M-x"), parse_keys("C-c f f")}
        assert [p.label for p in mine.prefixes] == ["+file"] and infos[2].default == "text-insert"
        assert not any(kb.command == "view-x" for i in infos for kb, _ in i.bindings)


@async_test
async def test_keymaps_at_a_type_include_what_waits_for_it():
    from kelpye.interfaces.text.buffer_type import TEXT, BufferType

    later = BufferType("later", "Later", parent=TEXT)
    async with core() as (api, _):
        api.at(later).keymap.bind(KeyBind("C-c l", "t-later"))
        [info] = api.keys.keymaps(later)
        assert info.owner == "user" and [kb.command for kb, _ in info.bindings] == ["t-later"]
        assert not api.keys.keymaps(BufferType("other", "Other", parent=TEXT))


@async_test
async def test_one_bind_refuses_keys_given_twice_differently():
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c a", "same"), KeyBind("C-c a", "same"))  # equal items are fine
        with pytest.raises(ValueError, match="twice"):
            api.keymap.bind(KeyBind("C-c b", "first"), KeyBind("C-c b", "second"))
        with pytest.raises(ValueError, match="twice"):
            api.keymap.bind(KeyBind("C-c d", "x"), KeyPrefix("C-c d", "d"))
        assert resolve(api, "C-c b") == Unbound() and resolve(api, "C-c d") == Unbound()


@async_test
async def test_a_prefix_name_given_again_must_agree():
    async with core() as (api, _):
        api.keymap.bind(KeyPrefix("C-c f", "file"), KeyPrefix("C-c f", "file"), KeyBind("C-c f f", "find"))
        api.keymap.bind(KeyPrefix("C-c f", "file"))  # the same name again, from another list
        with pytest.raises(ValueError, match="already named 'file'"):
            api.keymap.bind(KeyPrefix("C-c f", "files"))
        with pytest.raises(ValueError, match="already named"):
            api.keymap.bind(KeyPrefix("C-c g", "go"), KeyPrefix("C-c g", "goto"))
        api.keymap.unbind("C-c f")
        api.keymap.bind(KeyPrefix("C-c f", "files"))  # renamed after unbind
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.label == "files"


def test_key_prefix_prefixes_binds_and_names_keeping_args():
    entries = (KeyPrefix("b", "buffer"), KeyBind("b j", "pick", {"n": 1}))
    out = key_prefix("SPC", entries)
    assert out == (KeyPrefix("SPC b", "buffer"), KeyBind("SPC b j", "pick", {"n": 1}))
    assert key_prefix("C-c", key_prefix("x", [KeyBind("y", "c")])) == (KeyBind("C-c x y", "c"),)
    assert entries == (KeyPrefix("b", "buffer"), KeyBind("b j", "pick", {"n": 1}))  # unchanged


def test_key_prefix_checks_the_prefixed_keys():
    with pytest.raises(ValueError):
        key_prefix("SPC", [KeyBind("<mouse-1>", "click")])  # a mouse key is bound only on its own
    with pytest.raises(ValueError):
        key_prefix("a b c d e", [KeyBind("f g h i", "long")])  # past MAX_SEQUENCE
    with pytest.raises(TypeError):
        key_prefix("SPC", ["b j"])  # type: ignore[list-item]
