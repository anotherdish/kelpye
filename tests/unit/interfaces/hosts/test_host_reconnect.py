"""Interface contract for a lost Host (hosts/host.py ``closed``,
``RECONNECT_DELAYS``; runtime/events.py ``HostConnected`` /
``HostDisconnected``): the core says it was lost, refuses it meanwhile, and
reconnects through its HostFactory until it connects, leaves the ``hosts``
Setting, or the core stops.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from kelpye.interfaces.core_settings import HOSTS
from kelpye.interfaces.hosts import host as host_api
from kelpye.interfaces.hosts.host import Host, HostUnavailable
from kelpye.interfaces.hosts.location import HostId
from kelpye.interfaces.runtime.events import HostConnected, HostDisconnected
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.notification import AckReason, Level
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.harness import async_test, core, logged
from tests.unit.interfaces.ui.ui_helpers import until

REMOTE = HostId("remote")
DELAYS = (0.02, 0.04, 0.08)


@pytest.fixture(autouse=True)
def fast_reconnects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_api, "RECONNECT_DELAYS", DELAYS)


class RemoteHost(FakeHost):
    @property
    def id(self) -> HostId:
        return REMOTE


class Factory:
    """Gives a new RemoteHost per connect; the next ``failures`` connects
    raise. ``attempts`` records each connect's loop time."""

    def __init__(self) -> None:
        self.hosts: list[RemoteHost] = []
        self.failures = 0
        self.attempts: list[float] = []

    async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
        self.attempts.append(asyncio.get_running_loop().time())
        if self.failures:
            self.failures -= 1
            raise ConnectionRefusedError("refused")
        self.hosts.append(RemoteHost({"/": None}))
        return self.hosts[-1]


def setup(factory: Factory) -> Any:
    def init(api: UserApi) -> None:
        api.provide_hosts("t-remote", factory)
        api.values.set(HOSTS, {REMOTE: {"type": "t-remote"}})

    return init


def lost(api: UserApi) -> list[HostDisconnected]:
    return [r.event for r in logged(api, HostDisconnected)]


def connected(api: UserApi) -> list[HostConnected]:
    return [r.event for r in logged(api, HostConnected)]


@async_test
async def test_lost_host_published_once_with_reason_and_refused_meanwhile() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        first = await api.host(REMOTE)
        factory.failures = 10**6
        factory.hosts[0].drop("network down")
        await until(lambda: bool(lost(api)))
        await asyncio.sleep(DELAYS[0] * 3)
        assert [(e.host, e.reason) for e in lost(api)] == [(REMOTE, "network down")]
        with pytest.raises(HostUnavailable):
            await api.host(REMOTE)
        assert first is factory.hosts[0]


@async_test
async def test_reconnects_with_backoff_to_a_new_host() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        old = await api.host(REMOTE)
        start = asyncio.get_running_loop().time()
        factory.failures = 3
        factory.hosts[0].drop()
        await until(lambda: len(connected(api)) == 2)
        new = await api.host(REMOTE)
        assert new is factory.hosts[1] and new is not old
        times = [start, *factory.attempts[1:]]
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        assert len(gaps) == 4  # three failures, then the connect
        for gap, delay in zip(gaps, (*DELAYS, DELAYS[-1]), strict=True):  # the last delay repeats
            assert gap >= delay * 0.9
        new_host = factory.hosts[1]
        new_host.drop("again")  # a reconnected Host is watched too
        await until(lambda: len(connected(api)) == 3)
        assert [e.reason for e in lost(api)] == ["connection lost", "again"]


@async_test
async def test_removed_from_hosts_setting_stops_reconnecting() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        await api.host(REMOTE)
        factory.failures = 10**6
        factory.hosts[0].drop()
        await until(lambda: len(factory.attempts) >= 2)
        api.values.set(HOSTS, {})
        await asyncio.sleep(DELAYS[-1] * 2)
        tried = len(factory.attempts)
        await asyncio.sleep(DELAYS[-1] * 3)
        assert len(factory.attempts) == tried
        with pytest.raises(HostUnavailable, match="isn't configured"):
            await api.host(REMOTE)


@async_test
async def test_closed_by_the_core_is_not_lost() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        await api.host(REMOTE)
    host = factory.hosts[0]
    assert host.closed_by_core
    await asyncio.sleep(DELAYS[-1] * 2)
    assert lost(api) == [] and len(factory.attempts) == 1


@async_test
async def test_lost_then_reconnected_notifications_replace_each_other() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        await api.host(REMOTE)
        factory.failures = 1
        factory.hosts[0].drop("network down")
        await until(lambda: len(connected(api)) == 2)
        mine = [n for n in api.notifications.history() if n.source == "core" and n.key == f"host:{REMOTE}"]
        assert [n.level for n in mine] == [Level.WARNING, Level.INFO]
        assert "network down" in mine[0].text and str(REMOTE) in mine[1].text
        assert mine[0].acknowledged is AckReason.REPLACED and mine[1].acknowledged is None


@async_test
async def test_connect_attempts_have_spans() -> None:
    factory = Factory()
    async with core(setup(factory), attach=False) as (api, _):
        api.profile.start()
        await api.host(REMOTE)
        factory.failures = 1
        factory.hosts[0].drop()
        await until(lambda: len(connected(api)) == 2)
        spans = sorted((r for root in api.profile.turns(limit=10**9) for r in api.profile.tree(root.id)
                        if r.name == "host.connect"), key=lambda r: r.start_ns)
        assert [(dict(r.attrs).get("attempt"), dict(r.attrs).get("kelpye.host"), r.failed) for r in spans] == [
            (0, str(REMOTE), False), (1, str(REMOTE), True), (2, str(REMOTE), False)]

