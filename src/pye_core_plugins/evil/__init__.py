"""The ``evil`` Plugin (ADR 0016): vim's modal editing on top of the
``editing`` Plugin's commands, as Key States with their own Keymaps.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from pye.interfaces.config.scope import ScopeKind
from pye.interfaces.runtime.extension import ActivationRule, Extension, Registrar, ScopeTarget
from pye_core_plugins.editing import EditingPlugin
from pye.interfaces.runtime.plugin import Plugin, PluginApi
from pye.interfaces.ui.keymap import KeyBind


@dataclass(frozen=True)
class _NoConfig:
    pass


class EvilPrompt(Extension):
    """vim states in each prompt View. The prompt opens in insert state
    (``core_settings.PROMPT_KEY_STATE``), where typing inserts and ESC
    leaves for normal state; there ESC or ``q`` cancels, ``j``/``k`` and
    ``gg``/``G`` move the selection, RET accepts, and vim's motions and
    operators edit the input. Keys that would reach beyond the prompt
    (``keymaps.PROMPT_BLOCKED``) run ``ignore``. Without evil the prompt View
    has no Key State."""

    name = "evil-prompt"
    Config = _NoConfig

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        from pye_core_plugins.evil.implementations import keymaps
        from pye.interfaces import core_settings

        at.values.set(core_settings.PROMPT_KEY_STATE, "insert")
        for state, table in (("insert", keymaps.prompt()), ("normal", keymaps.prompt_normal())):
            at.state_keymap(state).bind(*keymaps.binds(table))
        at.state_keymap("insert").set_default("insert-text")


class EvilPlugin(Plugin):
    name: ClassVar[str] = "evil"
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)

    def activate(self, api: PluginApi) -> None:
        from pye_core_plugins.evil.implementations import commands, excmd, keymaps, search
        from pye_core_plugins.evil.implementations.service import EvilService
        from pye_core_plugins.evil.implementations.state import (
            CURSOR_SHAPES,
            GLOBAL,
            ESCAPE_KEYS,
            INITIAL_STATE,
            SETTINGS,
            EvilState,
        )
        from pye.interfaces import core_settings
        from pye.interfaces.plugins.evil import Evil
        from pye.interfaces.runtime.events import (
            BufferChanged,
            CommandCompleted,
            CommandInvoked,
            KeyPending,
            SettingChanged,
            ViewClosed,
            ViewCreated,
        )
        from pye.interfaces.ui.style import Style

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.declare_setting(core_settings.face("search-match", Style(bg="#5c4b00"), "Matches of the last search."))
        ev = EvilState(api)
        api.provide(Evil, EvilService(ev))
        api.add_middleware(ev.middleware)
        commands.register(api, ev)
        search.register(api, ev)
        excmd.register(api, ev)

        tables = {"normal": keymaps.normal(), "visual": keymaps.visual(),
                  "operator-pending": keymaps.operator_pending(), "emacs": keymaps.emacs()}
        for state, table in tables.items():
            api.state_keymap(state).bind(*keymaps.binds(table))
        api.state_keymap("emacs").set_default("insert-text")
        insert = api.state_keymap("insert")
        insert.set_default("insert-text")
        bound_escape: list[str] = []

        def bind_insert() -> None:
            escape = api.settings.get(ESCAPE_KEYS, GLOBAL)
            for keys in bound_escape:
                insert.unbind(keys)
            bound_escape.clear()
            table = keymaps.insert(escape)
            insert.bind(*keymaps.binds(table))
            bound_escape.extend(keys for keys, (cmd, _) in table.items() if cmd == "evil-escape-key")

        bind_insert()
        api.keymap.bind(KeyBind("M-x", "execute-command"))
        api.register_extension(EvilPrompt)
        api.add_rule(ActivationRule("evil-prompt", EvilPrompt, ScopeKind.VIEW, lambda v: bool(getattr(v, "prompt", False))))
        shapes = dict(api.settings.get(core_settings.CURSOR_SHAPE_BY_STATE, GLOBAL))
        api.values.set(core_settings.CURSOR_SHAPE_BY_STATE, {**CURSOR_SHAPES, **shapes})

        def initial(view: Any) -> None:
            if view is None or view.prompt or view.key_state is not None:
                return
            client = api.client_for(view)
            if client is not None and any(f is view for f in client.layout.floats()):
                return
            state = api.settings.get(INITIAL_STATE, view.scope)
            if state == "insert":
                ev.start_session(view)
            elif state:
                ev.set_state(view, state)

        def on_view(r: Any) -> None:
            initial(api.view(r.event.view))

        def on_pending(r: Any) -> None:
            view = api.view(r.event.view)
            if view is None or view.key_state != "operator-pending":
                return
            client = api.client_for(view)
            if client is None:
                return
            pending = client.keyboard.pending
            if not any(k == "operator" for k, _ in pending.args):
                ev.set_state(view, "normal")

        def on_completed(r: Any) -> None:
            for session in list(ev.sessions.values()):
                if session.one_command is None or r.event.invocation == session.one_command:
                    continue
                invoked = api.events.get(r.event.invocation)
                if invoked is None or not isinstance(invoked.event, CommandInvoked) or not invoked.event.keys:
                    continue
                view = session.view
                client = api.client_for(view)
                if view.key_state == "normal" and (client is None or not client.keyboard.pending.args):
                    session.one_command = None
                    view.set_key_state("insert")

        def on_setting(r: Any) -> None:
            if r.event.setting is ESCAPE_KEYS:
                bind_insert()

        api.subscribe(ViewCreated, on_view)
        api.subscribe(ViewClosed, lambda r: ev.forget_view(r.event.view))
        api.subscribe(BufferChanged, lambda r: ev.on_change(r.event.buffer, r.event.batches, r.event.version))
        api.subscribe(KeyPending, on_pending)
        api.subscribe(CommandCompleted, on_completed)
        api.subscribe(SettingChanged, on_setting)
        client = api.active_client()
        if client is not None:
            for view in client.layout.views():
                initial(view)
