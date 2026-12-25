"""``FollowUps`` for annotations placed by a session with a conversation: asked
there, resuming it if it was stopped, with the annotation as the question's ``about``."""

from __future__ import annotations

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp, FollowUps
from kelpye_core_plugins.annotations.interfaces.service import Origin
from kelpye_core_plugins.assistant.implementations import asking
from kelpye_core_plugins.assistant.implementations.buffer import Assistant
from kelpye_core_plugins.llmcontext.interfaces.models import Question


class SessionFollowUps(FollowUps):
    def __init__(self, api: PluginApi, assistant: Assistant) -> None:
        self.api = api
        self.assistant = assistant

    def handles(self, origin: Origin) -> bool:
        info = self.api.agent_sessions.get(origin.session) if origin.session is not None else None
        return info is not None and info.conversation is not None

    async def ask(self, follow_up: FollowUp) -> None:
        origin = follow_up.origin
        if origin.session is None or not self.handles(origin):
            raise ValueError(NO_ASSISTANT)
        id = origin.session
        with self.api.span("assistant.follow-up"):
            if follow_up.client is not None:
                asking.show(self.assistant, follow_up.client, id, focus=False)
            question = Question(follow_up.question, follow_up.view, follow_up.client, follow_up.about,
                                follow_up.cause)
            await asking.submit(self.api, self.assistant, id, question)
