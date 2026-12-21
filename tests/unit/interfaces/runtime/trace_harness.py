"""The trace tests' helpers, built on the shared ``harness``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.trace import SpanId, SpanRecord
from kelpye.interfaces.ui.client import Session
from tests.unit.interfaces.harness import HELLO, Setup, run
from tests.unit.interfaces.harness import core as _core

__all__ = ["HELLO", "Setup", "run", "core", "settle", "press", "records", "ancestors", "named"]

_drivers: dict[int, object] = {}


@asynccontextmanager
async def core(setup: Setup | None = None) -> AsyncIterator[tuple[UserApi, Session]]:
    """A core whose ``user`` Plugin is ``setup``, with one Client attached."""
    async with _core(setup) as (api, driver):
        assert driver is not None
        _drivers[id(driver.session)] = driver
        try:
            yield api, driver.session
        finally:
            _drivers.pop(id(driver.session), None)


async def settle(session: Session, seq: int) -> None:
    """Wait until every input up to ``seq`` has been fully handled."""
    await _drivers[id(session)].settle(seq)  # type: ignore[attr-defined]


async def press(session: Session, spec: str) -> int:
    """Send each chord of ``spec`` (Emacs notation) and wait until handled."""
    return await _drivers[id(session)].press(spec)  # type: ignore[attr-defined]


def records(api: UserApi) -> list[SpanRecord]:
    """Every record still held, via the public Profile questions only."""
    return [r for root in api.profile.turns(limit=10**9) for r in api.profile.tree(root.id)]


def ancestors(api: UserApi, record: SpanRecord) -> list[SpanRecord]:
    by_id: dict[SpanId, SpanRecord] = {r.id: r for r in records(api)}
    out: list[SpanRecord] = []
    parent = record.parent
    while parent is not None and parent in by_id:
        out.append(by_id[parent])
        parent = by_id[parent].parent
    return out


def named(api: UserApi, name: str) -> list[SpanRecord]:
    """The records named ``name``, oldest first (``turns`` orders by duration)."""
    return sorted((r for r in records(api) if r.name == name), key=lambda r: r.start_ns)
