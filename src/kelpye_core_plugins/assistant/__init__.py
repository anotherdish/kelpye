"""The ``assistant`` Plugin: talk to launched agents (``agent.servers``) in
assistant Buffers, one per Thread (``assistant/interfaces``).

``SPC a n`` starts a Thread (in the right dock), ``SPC a q`` asks the
current Thread with the LLM Context of the View you ask from, ``SPC a e``
asks it to explain the selection or word at point (the answer is placed as
an annotation there), ``SPC a o``
shows its Buffer, ``SPC a s`` picks among Threads (live, kept, and the
agent's own sessions), ``SPC a k`` cancels the running turn (the starter
places ``AGENTS`` at ``SPC a``). In an assistant Buffer you type as in a
shell (``TYPING_KEYS``): ``RET`` sends, ``S-RET`` or ``C-j`` starts a line,
``<up>`` recalls, ``C-v`` pastes. ``ESC`` browses the transcript with vim's
keys (``BROWSE_KEYS``): ``RET`` opens an entry, ``TAB`` folds it, ``i`` types
again and ``p`` does with a register pasted. In both, ``C-c C-c`` sends and
``C-c C-k`` cancels the turn. ``@`` names a file of the Workspace and ``/`` one of the agent's commands, with
completion. While a turn runs ``RET`` queues; ``M-RET`` (``C-c C-n``)
doesn't wait. ``SPC a c`` shows and trims what the next message is sent with.
``SPC a r`` goes back to before a message you pick, to edit it, and ``SPC a b``
shows the Thread's branches: ``RET`` continues from one, ``TAB`` reads it,
``d`` shows what it changed in the files and ``u`` undoes the last restore of them.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import AGENTS, CTL_C, LOCAL
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye_core_plugins.annotations import AnnotationsPlugin
from kelpye_core_plugins.assistant.interfaces import (
    ASSISTANT,
    BRANCHES,
    PLUGIN,
)
from kelpye_core_plugins.assistant.interfaces import commands as declared
from kelpye_core_plugins.assistant.interfaces.keys import BRANCHES_KEYS, BROWSE_KEYS, TYPING_KEYS
from kelpye_core_plugins.completion import CompletionPlugin
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.editing.interfaces.keys import LINE_KEYS
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.file_sync import FileSyncPlugin
from kelpye_core_plugins.findandpick import FindAndPickPlugin
from kelpye_core_plugins.llmcontext import LLMContextPlugin


class AssistantPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (
        EditingPlugin, EvilPlugin, CompletionPlugin, AnnotationsPlugin, LLMContextPlugin, FindAndPickPlugin,
        FileSyncPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(AGENTS, KeyBind("n", declared.assistant_new), KeyBind("q", declared.assistant_ask), KeyBind("s", declared.assistant_threads_pick), KeyBind("o", declared.assistant),
                 KeyBind("k", declared.assistant_cancel), KeyBind("e", declared.assistant_explain_at_point), KeyBind("c", declared.assistant_context_pick),
                 KeyBind("r", declared.assistant_rewind_pick), KeyBind("b", declared.assistant_branches_show)),
        KeyOffer(LOCAL, KeyBind("c", declared.assistant_submit), KeyBind("n", declared.assistant_submit_now), KeyBind("k", declared.assistant_cancel), scope=ASSISTANT),
        KeyOffer(CTL_C, KeyBind("C-c", declared.assistant_submit), KeyBind("C-n", declared.assistant_submit_now), KeyBind("C-k", declared.assistant_cancel), scope=ASSISTANT),
        KeyOffer(None, *TYPING_KEYS, *LINE_KEYS, KeyDefault(text_insert), scope=ASSISTANT & LIVE_INPUT),
        KeyOffer(None, *BROWSE_KEYS, scope=ASSISTANT & NORMAL),
        KeyOffer(None, *BRANCHES_KEYS, scope=BRANCHES),
    )
    # Listing Threads, their Turns and what those changed, and opening what an entry points at change nothing. Prompting, cancelling and
    # managing Threads stay with the user: AgentThreads refuses those calls from agents anyway. Going to
    # another Turn can be undone, files included, so an agent may ask to.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        dict.fromkeys((
            declared.assistant_threads_pick, declared.assistant_turns_list, declared.assistant_turn_diff,
            declared.assistant_entry_open,
        ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            BufferClosed,
            SelectionChanged,
            ViewCreated,
            ViewSwitched,
            ViewTypesChanged,
        )
        from kelpye.interfaces.ui.view import Region, Wrap
        from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUps
        from kelpye_core_plugins.assistant.implementations import commands, mentions, slash
        from kelpye_core_plugins.assistant.implementations.buffer import Assistant
        from kelpye_core_plugins.assistant.implementations.context import ContextPicker
        from kelpye_core_plugins.assistant.implementations.follow_ups import ThreadFollowUps
        from kelpye_core_plugins.assistant.implementations.modeline import mode_line
        from kelpye_core_plugins.assistant.implementations.picker import ThreadsPicker
        from kelpye_core_plugins.assistant.implementations.rewind import RewindPicker
        from kelpye_core_plugins.assistant.interfaces import FACES, SETTINGS, AssistantThreads
        from kelpye_core_plugins.completion.interfaces import MENU, MIN_PREFIX, MenuAction

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(ASSISTANT)
        api.register_buffer_type(BRANCHES)
        tree = api.in_scope(BRANCHES)
        tree.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        tree.values.set(core_settings.REGION, Region.RIGHT)
        assistant = Assistant(api)
        scoped = api.in_scope(ASSISTANT)
        scoped.values.set(core_settings.MODE_LINE, mode_line(assistant))
        scoped.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        api.in_scope(ASSISTANT & LIVE_INPUT).values.set(core_settings.CURSOR_SHAPE, "bar")
        scoped.values.set(core_settings.WRAP, Wrap.WORD)  # agents write long paragraphs
        scoped.values.set(core_settings.REGION, Region.RIGHT)
        scoped.values.set(MIN_PREFIX, 1)
        menu_keys = api.settings.find(f"{MENU}.keys")
        assert menu_keys is not None
        scoped.values.set(menu_keys, {
            "RET": MenuAction.ENTER, "TAB": MenuAction.ACCEPT, "ESC": MenuAction.DISMISS,
            "<down>": MenuAction.NEXT, "C-n": MenuAction.NEXT, "<up>": MenuAction.PREVIOUS, "C-p": MenuAction.PREVIOUS})
        scoped.view_decorator(assistant.decorate)
        api.provide(AssistantThreads, assistant)
        api.provide(FollowUps, ThreadFollowUps(api, assistant))
        api.subscribe(BufferClosed, assistant.on_closed)
        for shown in (ViewTypesChanged, ViewCreated, ViewSwitched):
            scoped.subscribe(shown, lambda r: assistant.on_state(r.event.view))
        scoped.subscribe(BufferChanged, lambda r: assistant.on_changed(r.event.buffer))
        scoped.subscribe(SelectionChanged, lambda r: assistant.keep_in_input(r.event.view))
        api.spawn_task(assistant.follow(), name="assistant threads")
        commands.register(api, assistant)
        mentions.register(api, assistant)
        slash.register(api, assistant)
        api.register_extension(ThreadsPicker)
        api.register_extension(ContextPicker)
        api.register_extension(RewindPicker)


__all__ = ["AssistantPlugin"]
