"""``FollowUps`` for annotations a Thread placed: asked in that Thread,
resuming it if it ended, with the annotation as the question's ``about``."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_threads import ThreadId
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp, FollowUps
from kelpye_core_plugins.annotations.interfaces.service import Origin
from kelpye_core_plugins.assistant.implementations import asking
from kelpye_core_plugins.assistant.implementations.buffer import Assistant
from kelpye_core_plugins.llmcontext.interfaces.models import Question


class ThreadFollowUps(FollowUps):
    def __init__(self, api: PluginApi, assistant: Assistant) -> None:
        self.api = api
        self.assistant = assistant

    def handles(self, origin: Origin) -> bool:
        return origin.thread is not None and any(i.id == origin.thread for i in self.api.agent_threads.threads())

    async def ask(self, follow_up: FollowUp) -> None:
        origin = follow_up.origin
        if origin.thread is None or not self.handles(origin):
            raise ValueError(NO_ASSISTANT)
        id = ThreadId(origin.thread)
        with self.api.span("assistant.follow-up"):
            if follow_up.client is not None:
                asking.show(self.api, self.assistant, follow_up.client, id, focus=False)
            question = Question(follow_up.question, follow_up.view, follow_up.client, follow_up.about,
                                follow_up.cause)
            await asking.submit(self.api, self.assistant, id, question)
