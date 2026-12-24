"""The ``evil`` Plugin: vim's modal editing on top of the
``editing`` Plugin's commands, as View Types with their own Keymaps.

Views start in ``NORMAL`` (``ui.initial_view_types`` at GLOBAL) and prompts in
``INSERT`` (at ``PROMPT``), where typing inserts and ESC leaves for normal
state; there ESC or ``q`` cancels, ``j``/``k`` and ``gg``/``G`` move the
selection, RET accepts, and vim's motions and operators edit the input.
Keys that would reach beyond the prompt (``keymaps.PROMPT_BLOCKED``) run
``ignore``. Owned types (``SPECIAL``) start in none of its types, so evil
stays out of them unless config sets one at the type.

It offers each state's keys, its ``g`` and ``z`` keys in the core ``GOTO``
and ``VIEW`` groups, and emacs state's ``C-x`` keys in its own ``CTL_X``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, ClassVar

from kelpye.interfaces.core_defaults import GOTO, SEARCH, VIEW
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.evil.implementations import keymaps
from kelpye_core_plugins.evil.interfaces import CTL_X, EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL
from kelpye_core_plugins.evil.interfaces.commands import (
    evil__mouse,
    evil__normal_escape,
    evil_anchor_set,
    evil_argument_digit,
    evil_char_case_toggle,
    evil_char_replace,
    evil_ex,
    evil_insert,
    evil_jump,
    evil_line_cut,
    evil_line_open,
    evil_lines_join,
    evil_macro_execute,
    evil_macro_toggle,
    evil_mark_set,
    evil_marks_list,
    evil_move,
    evil_normal,
    evil_normal_once,
    evil_operator_apply,
    evil_operator_start,
    evil_region_cut,
    evil_register_use,
    evil_repeat,
    evil_search,
    evil_search_clear,
    evil_selection_search,
    evil_state_set,
    evil_to_indent_delete,
    evil_undo_boundary_set,
    evil_visual,
    evil_visual_exchange,
    evil_visual_insert,
    evil_visual_object_select,
    evil_visual_restore,
)

_TYPING = KeyDefault(text_insert)


class EvilPlugin(Plugin):
    name: ClassVar[str] = "evil"
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(None, *keymaps.binds(keymaps.normal()), scope=NORMAL),
        KeyOffer(None, *keymaps.binds(keymaps.visual()), scope=VISUAL),
        KeyOffer(None, *keymaps.binds(keymaps.operator_pending()), scope=OPERATOR_PENDING),
        KeyOffer(None, *keymaps.binds(keymaps.insert()), _TYPING, scope=INSERT),
        KeyOffer(None, *keymaps.binds(keymaps.emacs()), _TYPING, scope=EMACS),
        KeyOffer(None, *keymaps.binds(keymaps.prompt()), _TYPING, scope=PROMPT & INSERT),
        KeyOffer(None, *keymaps.binds(keymaps.prompt_normal()), scope=PROMPT & NORMAL),
        KeyOffer(GOTO, *keymaps.binds(keymaps.goto())),
        KeyOffer(VIEW, *keymaps.binds(keymaps.view())),
        KeyOffer(CTL_X, *keymaps.binds(keymaps.ctl_x())),
        KeyOffer(SEARCH, KeyBind("c", evil_search_clear)),
    )
    # Motions, operators, states, search, marks, macros. With clipboard="unnamedplus" yanks and
    # deletes also write your clipboard. Left to prompt: evil-paste, evil-register-insert (can
    # read your clipboard).
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(dict.fromkeys((
        evil_to_indent_delete, evil_argument_digit,
        evil_ex,                                 # each Command a line runs is checked itself
        evil_macro_execute,                      # replayed keys are checked as the agent's own
        evil_insert, evil_normal_once, evil_lines_join, evil_jump, evil_line_cut,
        evil_region_cut, evil_macro_toggle, evil_marks_list, evil__mouse, evil_move,
        evil__normal_escape, evil_normal, evil_line_open, evil_operator_apply, evil_operator_start,
        evil_repeat,                             # the repeated Command is checked itself
        evil_char_replace, evil_search, evil_search_clear, evil_selection_search, evil_anchor_set,
        evil_mark_set, evil_state_set, evil_char_case_toggle, evil_undo_boundary_set, evil_register_use,
        evil_visual, evil_visual_exchange, evil_visual_insert, evil_visual_object_select, evil_visual_restore,
    ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            CommandCompleted,
            CommandInvoked,
            KeyPending,
            ViewClosed,
            ViewTypesChanged,
        )
        from kelpye.interfaces.ui.style import Style
        from kelpye.interfaces.ui.view_type import INPUT
        from kelpye_core_plugins.evil.implementations import commands, excmd, search
        from kelpye_core_plugins.evil.implementations.service import EvilService
        from kelpye_core_plugins.evil.implementations.state import CURSOR_SHAPES, SETTINGS, EvilState
        from kelpye_core_plugins.evil.interfaces import VIEW_TYPES, Evil

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.declare_setting(core_settings.face("search-match", Style(fg="base-0", bg="yellow"), "Matches of the last search."))
        for view_type in VIEW_TYPES:
            api.register_view_type(view_type)
        ev = EvilState(api)
        api.provide(Evil, EvilService(ev))
        api.add_middleware(ev.middleware)
        commands.register(api, ev)
        search.register(api, ev)
        excmd.register(api, ev)
        api.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        api.in_scope(PROMPT).values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: INSERT})
        for view_type, shape in CURSOR_SHAPES.items():
            api.in_scope(view_type).values.set(core_settings.CURSOR_SHAPE, shape)

        def on_pending(r: Any) -> None:
            view = api.view(r.event.view)
            if view is None or OPERATOR_PENDING not in view.types:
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
                if NORMAL in view.types and (client is None or not client.keyboard.pending.args):
                    session.one_command = None
                    view.enter(INSERT)

        def on_types(r: Any) -> None:
            view = api.view(r.event.view)
            if view is not None and view.id in ev.sessions:
                ev.on_types(view)

        api.subscribe(ViewTypesChanged, on_types)
        api.subscribe(ViewClosed, lambda r: ev.forget_view(r.event.view))
        api.subscribe(BufferChanged, lambda r: ev.on_change(r.event.buffer, r.event.batches, r.event.version))
        api.subscribe(KeyPending, on_pending)
        api.subscribe(CommandCompleted, on_completed)
