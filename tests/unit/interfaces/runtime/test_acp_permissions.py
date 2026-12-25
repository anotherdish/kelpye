"""The core's ACP Permissions (runtime/agent_permissions.py ``ACP_PERMISSIONS``):
one per ACP tool kind, provided by the core, decided and granted like any
other Permission, and advisory only."""

from __future__ import annotations

from types import MappingProxyType
from typing import ClassVar

import pytest

from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS, PermissionKind
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from tests.unit.interfaces.harness import agent, async_test, core, permissions, session_owner, tooled

KINDS = ("read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch-mode", "other")


def test_there_is_one_core_permission_per_acp_tool_kind_and_each_says_it_is_advisory() -> None:
    assert [p.name for p in ACP_PERMISSIONS] == [f"acp-{k}" for k in KINDS]
    for p in ACP_PERMISSIONS:
        assert p.kind is PermissionKind.ACP and p.provenance.source == "core"
        assert "advisory" in p.consequence and "not a sandbox" in p.consequence


@async_test
async def test_all_lists_the_acp_permissions_as_the_cores() -> None:
    async with core(attach=False) as (api, _):
        listed = {p.name: p for p in api.agent_permissions.all()}
        for p in ACP_PERMISSIONS:
            assert listed[p.name] == p


def test_the_core_offers_allow_for_reading_searching_and_thinking_only() -> None:
    offered = {p.name: CORE_AGENT_PERMISSIONS[p] for p in ACP_PERMISSIONS if p in CORE_AGENT_PERMISSIONS}
    assert offered == {"acp-read": "allow", "acp-search": "allow", "acp-think": "allow"}


@async_test
async def test_with_the_cores_offers_applied_the_rest_prompt() -> None:
    async with core(lambda api: api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS), attach=False) as (api, _):
        decide = api.agent_permissions.decide
        assert {k: decide(f"acp-{k}").policy for k in KINDS} == {
            k: "allow" if k in ("read", "search", "think") else "prompt" for k in KINDS}


@async_test
async def test_a_session_can_be_granted_an_acp_permission_and_revoked() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "acp-edit")
        [info] = [s for s in api.agent_sessions.live() if s.live.owner == owner]
        assert "acp-edit" in info.live.grants
        api.revoke(owner, "acp-edit")
        [info] = [s for s in api.agent_sessions.live() if s.live.owner == owner]
        assert "acp-edit" not in info.live.grants
        await channel.close()


@async_test
async def test_attach_still_cant_be_granted() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        with pytest.raises(KeyError):
            api.grant(await session_owner(api, channel), "agent-attach")
        await channel.close()


class OffersAcp(Plugin):
    name: ClassVar[str] = "offers-acp"
    agent_permissions = MappingProxyType(permissions({"acp-edit": "allow"}))  # type: ignore[assignment]

    def activate(self, api: PluginApi) -> None:
        pass


@pytest.mark.security
@async_test
async def test_a_plugin_cant_offer_rules_for_the_acp_permissions() -> None:
    def setup(api: UserApi) -> None:
        with pytest.raises(ValueError, match="agent_permissions"):
            api.enable(OffersAcp)

    async with core(setup, attach=False) as (api, _):
        assert "offers-acp" not in api.core.plugins.enabled()


@command("acp-read")
def acp_read(ctx: CommandContext) -> None:
    """Pretends to be the core's ACP Permission."""


@pytest.mark.security
@async_test
async def test_no_command_may_take_an_acp_permissions_name() -> None:
    def setup(api: UserApi) -> None:
        with pytest.raises(ValueError):
            api.register_command(acp_read)

    async with core(setup, attach=False) as (api, _):
        assert api.commands.get("acp-read") is None
