"""The ``assistant`` Plugin: the coding agents you already use
(``assistant.harnesses``: Claude Code, Codex, any other command), in kelpye.

``SPC a n`` opens one in the right dock, ``SPC a o`` goes to the one working
here, ``SPC a s`` picks among those running or resumes an earlier conversation,
``SPC a q`` asks about where you are, and ``SPC a e`` asks for an explanation of
the selection or word at point, placed there as an annotation. A question waits
in the agent's input until you press Enter, unless it is linked (below). Closing the terminal of a running
agent asks first and ends it; hiding the dock leaves it running.

Claude Code is linked to kelpye: questions go straight into its queue, the mode
line shows when it works or needs you, and each prompt you type in it says which
file and lines you are at (off with ``agent-prompt-context.enabled = False``).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import AGENTS
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.annotations import AnnotationsPlugin
from kelpye_core_plugins.assistant.interfaces import PLUGIN, PROMPT_CONTEXT
from kelpye_core_plugins.assistant.interfaces import commands as declared
from kelpye_core_plugins.console import ConsolePlugin
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.findandpick import FindAndPickPlugin
from kelpye_core_plugins.llmcontext import LLMContextPlugin
from kelpye_core_plugins.terminal import TerminalPlugin


class AssistantPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (
        EvilPlugin, ConsolePlugin, TerminalPlugin, AnnotationsPlugin, LLMContextPlugin, FindAndPickPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(AGENTS, KeyBind("n", declared.assistant_new), KeyBind("o", declared.assistant),
                 KeyBind("s", declared.assistant_sessions_pick), KeyBind("q", declared.assistant_ask),
                 KeyBind("e", declared.assistant_explain_at_point)),
    )
    # Listing sessions changes nothing. Starting one stays with the user: AgentSessions.launch refuses agents anyway.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        {declared.assistant_sessions_pick: "allow", Tool(PROMPT_CONTEXT): "allow"})

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.text.buffer_type import HARNESS
        from kelpye.interfaces.ui.view import Region
        from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUps
        from kelpye_core_plugins.assistant.implementations import commands
        from kelpye_core_plugins.assistant.implementations.follow_ups import SessionFollowUps
        from kelpye_core_plugins.assistant.implementations.notices import Notices
        from kelpye_core_plugins.assistant.implementations.picker import SessionsPicker
        from kelpye_core_plugins.assistant.implementations.prompt_context import PromptContext
        from kelpye_core_plugins.assistant.implementations.sessions import Harnesses
        from kelpye_core_plugins.assistant.interfaces import SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.in_scope(HARNESS).values.set(core_settings.REGION, Region.RIGHT)
        harnesses = Harnesses(api)
        api.provide(FollowUps, SessionFollowUps(api, harnesses))
        commands.register(api, harnesses)
        Notices(api)
        api.register_extension(SessionsPicker)
        api.register_extension(PromptContext)


__all__ = ["AssistantPlugin"]
