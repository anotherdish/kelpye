"""The ``evil`` Plugin: vim's modal editing on top of the
``editing`` Plugin's commands, as Key States with their own Keymaps.

Views start in ``NORMAL`` (``keys.initial_state`` at GLOBAL) and prompts in
``INSERT`` (at ``PROMPT``), where typing inserts and ESC leaves for normal
state; there ESC or ``q`` cancels, ``j``/``k`` and ``gg``/``G`` move the
selection, RET accepts, and vim's motions and operators edit the input.
Keys that would reach beyond the prompt (``keymaps.PROMPT_BLOCKED``) run
``ignore``. Owned types (``SPECIAL``) start with no Key State, so evil
stays out of them unless config sets a state at the type.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar

from kelpye_core_plugins.editing import EditingPlugin
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix


class EvilPlugin(Plugin):
    name: ClassVar[str] = "evil"
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("s", "search"),
        KeyBind("s c", "evil-search-clear"),
    )
    # Motions, operators, states, search, marks, macros. With clipboard="unnamedplus" yanks and
    # deletes also write your clipboard. Left to prompt: evil-paste, evil-register-insert (can
    # read your clipboard).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys((
        "evil-to-indent-delete", "evil-argument-digit", "evil--escape-key",
        "evil-ex",                               # each Command a line runs is checked itself
        "evil-macro-execute",                    # replayed keys are checked as the agent's own
        "evil-insert", "evil-normal-once", "evil-lines-join", "evil-jump", "evil-line-cut",
        "evil-region-cut", "evil-macro-toggle", "evil-marks-list", "evil--mouse", "evil-move",
        "evil--normal-escape", "evil-normal", "evil-line-open", "evil-operator-apply", "evil-operator-start",
        "evil-repeat",                           # the repeated Command is checked itself
        "evil-char-replace", "evil-search", "evil-search-clear", "evil-selection-search", "evil-anchor-set",
        "evil-mark-set", "evil-state-set", "evil-char-case-toggle", "evil-undo-boundary-set", "evil-register-use",
        "evil-visual", "evil-visual-exchange", "evil-visual-insert", "evil-visual-object-select", "evil-visual-restore",
    ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.evil.implementations import commands, excmd, keymaps, search
        from kelpye_core_plugins.evil.implementations.service import EvilService
        from kelpye_core_plugins.evil.implementations.state import CURSOR_SHAPES, ESCAPE_KEYS, SETTINGS, EvilState
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.evil.interfaces import EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL, Evil
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            CommandCompleted,
            CommandInvoked,
            KeyPending,
            KeyStateChanged,
            SettingChanged,
            ViewClosed,
        )
        from kelpye.interfaces.text.buffer_type import PROMPT
        from kelpye.interfaces.ui.style import Style

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.declare_setting(core_settings.face("search-match", Style(fg="base-0", bg="yellow"), "Matches of the last search."))
        ev = EvilState(api)
        api.provide(Evil, EvilService(ev))
        api.add_middleware(ev.middleware)
        commands.register(api, ev)
        search.register(api, ev)
        excmd.register(api, ev)

        tables = {NORMAL: keymaps.normal(), VISUAL: keymaps.visual(),
                  OPERATOR_PENDING: keymaps.operator_pending(), EMACS: keymaps.emacs()}
        for state, table in tables.items():
            api.state_keymap(state).bind(*keymaps.binds(table))
        api.state_keymap(EMACS).set_default("text-insert")
        insert = api.state_keymap(INSERT)
        insert.set_default("text-insert")
        bound_escape: list[str] = []

        def bind_insert() -> None:
            escape = api.settings.get(ESCAPE_KEYS)
            for keys in bound_escape:
                insert.unbind(keys)
            bound_escape.clear()
            table = keymaps.insert(escape)
            insert.bind(*keymaps.binds(table))
            bound_escape.extend(keys for keys, (cmd, _) in table.items() if cmd == "evil--escape-key")

        bind_insert()
        api.keymap.bind(KeyBind("M-x", "command-execute"))
        api.values.set(core_settings.INITIAL_KEY_STATE, NORMAL)
        prompt = api.at(PROMPT)
        prompt.values.set(core_settings.INITIAL_KEY_STATE, INSERT)
        prompt.state_keymap(INSERT).bind(*keymaps.binds(keymaps.prompt()))
        prompt.state_keymap(INSERT).set_default("text-insert")
        prompt.state_keymap(NORMAL).bind(*keymaps.binds(keymaps.prompt_normal()))
        api.values.update(core_settings.CURSOR_SHAPE_BY_STATE, CURSOR_SHAPES)

        def on_pending(r: Any) -> None:
            view = api.view(r.event.view)
            if view is None or view.key_state != OPERATOR_PENDING:
                return
            client = api.client_for(view)
            if client is None:
                return
            pending = client.keyboard.pending
            if not any(k == "operator" for k, _ in pending.args):
                ev.set_state(view, NORMAL)

        def on_completed(r: Any) -> None:
            for session in list(ev.sessions.values()):
                if session.one_command is None or r.event.invocation == session.one_command:
                    continue
                invoked = api.events.get(r.event.invocation)
                if invoked is None or not isinstance(invoked.event, CommandInvoked) or not invoked.event.keys:
                    continue
                view = session.view
                client = api.client_for(view)
                if view.key_state == NORMAL and (client is None or not client.keyboard.pending.args):
                    session.one_command = None
                    view.set_key_state(INSERT)

        def on_setting(r: Any) -> None:
            if r.event.setting is ESCAPE_KEYS:
                bind_insert()

        def on_key_state(r: Any) -> None:
            view = api.view(r.event.view)
            if view is not None and view.id in ev.sessions:
                ev.on_key_state(view)

        api.subscribe(KeyStateChanged, on_key_state)
        api.subscribe(ViewClosed, lambda r: ev.forget_view(r.event.view))
        api.subscribe(BufferChanged, lambda r: ev.on_change(r.event.buffer, r.event.batches, r.event.version))
        api.subscribe(KeyPending, on_pending)
        api.subscribe(CommandCompleted, on_completed)
        api.subscribe(SettingChanged, on_setting)
