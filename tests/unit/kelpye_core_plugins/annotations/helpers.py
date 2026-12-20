"""Shared setup for the annotations tests: a core running the starter (which
includes ``AnnotationsPlugin``), a Workspace with a small Python file shown in
the active View, and shorthands for building annotations."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import starter
from kelpye_core_plugins.annotations.interfaces.models import Annotation, WalkthroughDraft
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Origin, Placed, Walkthroughs
from tests.unit.interfaces.harness import Driver, core, file, view, workspace

CODE = "def f(x):\n    return x\n\n\nclass A:\n    def g(self):\n        return 1\n"
OTHER = "one\ntwo\nthree\n"
ORIGIN = Origin("t-agent", "agent:t#1")
OTHER_ORIGIN = Origin("t-agent-2", "agent:u#2")


@dataclass
class Env:
    api: UserApi
    d: Driver
    root: Path
    buffer: Buffer
    view: View

    @property
    def annotations(self) -> Annotations:
        return self.api.service(Annotations)

    @property
    def walkthroughs(self) -> Walkthroughs:
        return self.api.service(Walkthroughs)

    async def add(self, *items: Annotation, origin: Origin = ORIGIN) -> tuple[Placed, ...]:
        return await self.annotations.add(origin, items or (note(),), view=self.view)

    async def settle(self) -> None:
        """Let redraws and re-resolves run, and a Frame arrive."""
        await asyncio.sleep(0.15)
        await self.d.press("<escape>")


def note(selector: dict[str, Any] | None = None, body: str = "a note", **kw: Any) -> Annotation:
    return Annotation.model_validate({"selector": selector or quote("return x"), "body": body, **kw})


def quote(exact: str, path: str = "m.py", **kw: Any) -> dict[str, Any]:
    return {"kind": "quote", "exact": exact, "path": path, **kw}


def draft(*steps: Annotation, title: str = "Tour") -> WalkthroughDraft:
    return WalkthroughDraft(title=title, steps=steps or (note(quote("def f")), note(quote("class A"))))


@asynccontextmanager
async def env(tmp_path: Path, then: Callable[[UserApi], None] | None = None,
              settings_toml: str = "") -> AsyncIterator[Env]:
    root = workspace(tmp_path, settings_toml)
    location = file(root, "m.py", CODE)
    file(root, "other.txt", OTHER)
    (root / "pkg").mkdir()

    def setup(api: UserApi) -> None:
        starter.activate(api)
        if then is not None:
            then(api)

    async with core(setup) as (api, d):
        assert d is not None
        b = await api.buffers.open(location)
        v = view(api)
        v.show(b)
        yield Env(api, d, root, b, v)
