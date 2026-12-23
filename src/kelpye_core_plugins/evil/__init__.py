"""The ``evil`` Plugin: vim's modal editing on top of the
``editing`` Plugin's commands, as Key States with their own Keymaps.

Views start in ``NORMAL`` (``keys.initial_state`` at GLOBAL) and prompts in
``INSERT`` (at ``PROMPT``), where typing inserts and ESC leaves for normal
state; there ESC or ``q`` cancels, ``j``/``k`` and ``gg``/``G`` move the
selection, RET accepts, and vim's motions and operators edit the input.
Keys that would reach beyond the prompt (``keymaps.PROMPT_BLOCKED``) run
``ignore``. Owned types (``SPECIAL``) start with no Key State, so evil
stays out of them unless config sets a state at the type.

It offers each state's keys, its ``g`` and ``z`` keys in the core ``GOTO``
and ``VIEW`` Keyspaces, and emacs state's ``C-x`` keys in its own ``CTL_X``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar

from kelpye.interfaces.core_defaults import GOTO, SEARCH, VIEW
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.evil.implementations import keymaps
from kelpye_core_plugins.evil.interfaces import CTL_X, EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL
from kelpye_core_plugins.evil.interfaces.commands import evil_search_clear

_TYPING = KeyDefault(text_insert)


class EvilPlugin(Plugin):
    name: ClassVar[str] = "evil"
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(None, *keymaps.binds(keymaps.normal()), state=NORMAL),
        KeyOffer(None, *keymaps.binds(keymaps.visual()), state=VISUAL),
        KeyOffer(None, *keymaps.binds(keymaps.operator_pending()), state=OPERATOR_PENDING),
        KeyOffer(None, *keymaps.binds(keymaps.insert()), _TYPING, state=INSERT),
        KeyOffer(None, *keymaps.binds(keymaps.emacs()), _TYPING, state=EMACS),
        KeyOffer(None, *keymaps.binds(keymaps.prompt()), _TYPING, at=PROMPT, state=INSERT),
        KeyOffer(None, *keymaps.binds(keymaps.prompt_normal()), at=PROMPT, state=NORMAL),
        KeyOffer(GOTO, *keymaps.binds(keymaps.goto())),
        KeyOffer(VIEW, *keymaps.binds(keymaps.view())),
        KeyOffer(CTL_X, *keymaps.binds(keymaps.ctl_x())),
        KeyOffer(SEARCH, KeyBind("c", evil_search_clear)),
    )
    # Motions, operators, states, search, marks, macros. With clipboard="unnamedplus" yanks and
    # deletes also write your clipboard. Left to prompt: evil-paste, evil-register-insert (can
    # read your clipboard).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys((
        "evil-to-indent-delete", "evil-argument-digit",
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
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            CommandCompleted,
            CommandInvoked,
            KeyPending,
            KeyStateChanged,
            ViewClosed,
        )
        from kelpye.interfaces.ui.style import Style
        from kelpye_core_plugins.evil.implementations import commands, excmd, search
        from kelpye_core_plugins.evil.implementations.service import EvilService
        from kelpye_core_plugins.evil.implementations.state import CURSOR_SHAPES, SETTINGS, EvilState
        from kelpye_core_plugins.evil.interfaces import Evil

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.declare_setting(core_settings.face("search-match", Style(fg="base-0", bg="yellow"), "Matches of the last search."))
        ev = EvilState(api)
        api.provide(Evil, EvilService(ev))
        api.add_middleware(ev.middleware)
        commands.register(api, ev)
        search.register(api, ev)
        excmd.register(api, ev)
        api.values.set(core_settings.INITIAL_KEY_STATE, NORMAL)
        api.at(PROMPT).values.set(core_settings.INITIAL_KEY_STATE, INSERT)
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

        def on_key_state(r: Any) -> None:
            view = api.view(r.event.view)
            if view is not None and view.id in ev.sessions:
                ev.on_key_state(view)

        api.subscribe(KeyStateChanged, on_key_state)
        api.subscribe(ViewClosed, lambda r: ev.forget_view(r.event.view))
        api.subscribe(BufferChanged, lambda r: ev.on_change(r.event.buffer, r.event.batches, r.event.version))
        api.subscribe(KeyPending, on_pending)
        api.subscribe(CommandCompleted, on_completed)
