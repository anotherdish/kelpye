"""The picker of what the next message of the current Thread is sent with
(``AssistantThreads.context``): RET takes an Item out of that message, or
puts it back."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import ClassVar

from kelpye_core_plugins.assistant.interfaces import CONTEXT, AssistantThreads
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, Picker
from kelpye_core_plugins.llmcontext.interfaces.models import Entry as Item
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Why


class ContextPicker(Picker[Item]):
    name: ClassVar[str] = CONTEXT
    short: ClassVar[str] = "assistant-context"
    description: ClassVar[str] = "What your next message to the assistant is sent with; RET removes an item or puts it back"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Item]]:
        for e in await ctx.api.service(AssistantThreads).context(ctx.need_view()):
            mark = " " if e.inclusion is Inclusion.EXCLUDED else "x"
            size = f"{e.tokens} tokens" if e.inclusion is not Inclusion.EXCLUDED else e.why.value
            yield Entry(f"[{mark}] {e.title}", e, detail=f"{e.reason.value} · {e.inclusion.value} · {size}")

    async def act(self, action: str, entries: Sequence[Entry[Item]], ctx: FindContext) -> bool:
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        threads = ctx.api.service(AssistantThreads)
        for e in entries:
            await threads.leave_out(ctx.need_view(), e.value.ref, e.value.why is not Why.REMOVED)
        return True


__all__ = ["ContextPicker"]
