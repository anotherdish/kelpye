"""Shared setup for the assistant tests: ``own_init`` with the fake harness
(``fakes/harness.py``) as ``fake``, and ``m.py`` of the Current Workspace shown."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo
from kelpye.interfaces.runtime.harness import Harness
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.terminal import LiveTerminal
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.interfaces import HARNESSES
from kelpye_core_plugins.assistant.interfaces.commands import assistant_new
from tests.unit.interfaces.harness import Driver, isolate_home, isolate_state
from tests.unit.interfaces.harness import permissions as rules_of
from tests.unit.interfaces.runtime.harness_helpers import Adapter, Linked, fake, noted, serving
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations import helpers as annotating


@dataclass
class Env:
    api: UserApi
    d: Driver
    root: Path
    code: View  # the View questions are asked from
    notes: Path

    async def run(self, name: str, view: View | None = None, **args: Any) -> Any:
        return await self.api.commands.run(name, view=view or client(self.api).layout.active, **args)

    async def new(self, **args: Any) -> tuple[AgentSessionInfo, LiveTerminal]:
        """``assistant-new`` from the code View, once the harness runs."""
        starts = len(self.starts())
        id = await self.run(assistant_new.name, self.code, **args)
        await until(lambda: len(self.starts()) > starts)
        info, terminal = self.api.agent_sessions.get(id), self.api.agent_sessions.terminal(id)
        assert info is not None and terminal is not None
        return info, terminal

    def starts(self) -> list[dict[str, Any]]:
        return [n for n in noted(self.notes) if "argv" in n]

    def typed(self) -> str:
        """All that every harness read."""
        return "".join(n["typed"] for n in noted(self.notes) if "typed" in n)

    def at(self, line: int, col: int) -> None:
        self.code.select(SelectionSet.cursor(Position(line, col)))


@asynccontextmanager
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, permissions: Mapping[str, Policy] | None = None,
              harnesses: Mapping[str, Harness] | None = None, linked: bool = False,
              then: Callable[[UserApi], None] | None = None) -> AsyncIterator[Env]:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)
    notes = tmp_path / "notes"

    def setup(api: UserApi) -> None:
        api.values.set(HARNESSES, {"fake": fake(notes, Linked if linked else Adapter)} if harnesses is None else harnesses)
        api.values.update(AGENT_PERMISSIONS, rules_of({"agent-attach": "allow", **(permissions or {})}))
        if then is not None:
            then(api)

    async with annotating.env(tmp_path, setup) as e:
        serving(e.api, tmp_path)
        yield Env(e.api, e.d, e.root, e.view, notes)
