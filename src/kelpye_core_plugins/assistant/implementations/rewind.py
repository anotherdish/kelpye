"""The picker of the messages you sent on the current branch, the latest
first: RET goes back to before one (``assistant-turn-goto``) and puts it back
in the input to edit. What followed stays, as a branch."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import ClassVar

from kelpye.interfaces.runtime.agent_sessions import Turn, clean_title, path_to
from kelpye_core_plugins.assistant.implementations.branches import MAX_LABEL, said, when
from kelpye_core_plugins.assistant.interfaces import AssistantSessions
from kelpye_core_plugins.assistant.interfaces.commands import assistant_rewind_pick, assistant_turn_goto
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, Picker


class RewindPicker(Picker[Turn]):
    command = assistant_rewind_pick
    short: ClassVar[str] = "assistant-rewind"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Turn]]:
        sessions = ctx.api.agent_sessions
        id = await ctx.api.service(AssistantSessions).current(ctx.need_view())
        got = sessions.read(id) if id is not None else None
        if got is None or id is None:
            raise ValueError("no Agent Session here")
        turns = {t.id: t for t in got.turns}
        asked = said(got.entries)
        for turn_id in reversed(path_to(turns, got.info.need_conversation().head)):
            turn = turns[turn_id]
            if turn_id in asked:
                note = "" if sessions.can_go(id, turn.parent) else f" · {got.info.name} can't go back here"
                yield Entry(clean_title(asked[turn_id].text, MAX_LABEL), turn, detail=when(turn.started) + note)

    async def act(self, action: str, entries: Sequence[Entry[Turn]], ctx: FindContext) -> bool:
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        await ctx.api.commands.run(assistant_turn_goto.with_args(turn=entries[0].value.id, before=True), view=ctx.need_view())
        return False


__all__ = ["RewindPicker"]
