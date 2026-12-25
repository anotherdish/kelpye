"""``session/request_permission``: the agent asks before it uses one of its
own tools. kelpye decides through the sink (the ``acp-<kind>`` Permission,
``conversations/manager.py``) and answers with one of the agent's options:
``allow_once`` to allow, ``reject_once`` to refuse. It never picks an
``*_always`` option, so the agent never remembers a decision kelpye can't
see; with no matching option, or a cancelled turn, the answer is
``cancelled``.

A call to kelpye's own tools through the MCP Bridge is recognised by the
MCP naming agents use (``mcp__kelpye__<tool>``, or a title ending
``(kelpye MCP Server)``) in its name, title or ``_meta``. That is the
agent's word, so it is only a convenience: the call is checked as an Agent
Tool when it reaches kelpye whatever was answered here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from acp import schema

from kelpye.implementations.acp.convert import tool_patch
from kelpye.implementations.conversations.backend import BackendSink
from kelpye.interfaces.runtime.agent_sessions import PermissionOutcome

ALLOWING = frozenset({PermissionOutcome.POLICY_ALLOWED, PermissionOutcome.ALLOWED_ONCE,
                      PermissionOutcome.ALLOWED_SESSION, PermissionOutcome.HELD, PermissionOutcome.KELPYE_TOOL})
REFUSING = frozenset({PermissionOutcome.POLICY_DENIED, PermissionOutcome.REFUSED, PermissionOutcome.NOT_ASKED})
MAX_META_DEPTH = 4


def _kelpye_names(server: str) -> re.Pattern[str]:
    name = re.escape(server)
    return re.compile(rf"^mcp__{name}__|\({name} MCP Server\)$")


def _strings(value: Any, depth: int = 0) -> list[str]:
    if isinstance(value, str):
        return [value]
    if depth >= MAX_META_DEPTH:
        return []
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v, depth + 1)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v, depth + 1)]
    return []


def is_kelpye_tool(tool_call: schema.ToolCallUpdate, server: str = "kelpye") -> bool:
    names = _kelpye_names(server)
    candidates = [tool_call.title, tool_call.name, *_strings(tool_call.field_meta)]
    return any(isinstance(c, str) and names.search(c) for c in candidates)


def response(outcome: PermissionOutcome, options: Sequence[schema.PermissionOption]) -> schema.RequestPermissionResponse:
    wanted = "allow_once" if outcome in ALLOWING else "reject_once" if outcome in REFUSING else None
    option = next((o for o in options if o.kind == wanted), None)
    if option is None:
        return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome="cancelled"))
    return schema.RequestPermissionResponse(outcome=schema.AllowedOutcome(outcome="selected",
                                                                          option_id=option.option_id))


async def answer(sink: BackendSink, tool_call: schema.ToolCallUpdate,
                 options: Sequence[schema.PermissionOption], *, server: str = "kelpye") -> schema.RequestPermissionResponse:
    sink.tool(tool_patch(tool_call))
    args = {"input": tool_call.raw_input} if tool_call.raw_input is not None else {}
    outcome = await sink.ask(tool_call.tool_call_id, args, kelpye_tool=is_kelpye_tool(tool_call, server))
    return response(outcome, options)
