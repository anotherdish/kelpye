"""kelpye's content to ACP content blocks, and ACP updates to entries (acp/convert.py)."""

from __future__ import annotations

from acp import schema

from kelpye.implementations.acp.convert import blocks, options, tool_patch
from kelpye.implementations.conversations.backend import MODE_OPTION, ToolPatch
from kelpye.interfaces.runtime.agent_sessions import BridgeServer, ToolKind, ToolLocation, ToolStatus
from kelpye.interfaces.runtime.content import Capabilities, LinkPart, ResourcePart, TextPart

PARTS = (ResourcePart("file:///m.py", "text/x-python", "x = ```1```", 0.5),
         LinkPart("file:///old.py", "old.py", "Old", "an old file", 12), TextPart("why?"))


def test_with_embedded_context_resources_are_embedded() -> None:
    resource, link, text = blocks(PARTS, Capabilities(embedded_context=True))
    assert isinstance(resource, schema.EmbeddedResourceContentBlock)
    assert isinstance(resource.resource, schema.TextResourceContents)
    assert (resource.resource.uri, resource.resource.mime_type, resource.resource.text) == (
        "file:///m.py", "text/x-python", "x = ```1```")
    assert resource.annotations is not None and resource.annotations.priority == 0.5
    assert isinstance(link, schema.ResourceContentBlock)
    assert (link.uri, link.name, link.title, link.description, link.size) == (
        "file:///old.py", "old.py", "Old", "an old file", 12)
    assert isinstance(text, schema.TextContentBlock) and text.text == "why?"


def test_without_it_resources_are_fenced_text_and_links_stay_links() -> None:
    resource, link, _ = blocks(PARTS, Capabilities())
    assert isinstance(resource, schema.TextContentBlock)
    assert resource.text == "file:///m.py\n````\nx = ```1```\n````"
    assert isinstance(link, schema.ResourceContentBlock)


def test_a_v1_tool_call_update_carries_only_the_fields_sent() -> None:
    start = schema.ToolCallStart(session_update="tool_call", tool_call_id="c1", title="Read", kind="read",
                                 status="pending", locations=[schema.ToolCallLocation(path="/m.py", line=2)])
    assert tool_patch(start) == ToolPatch("c1", ToolKind.READ, "Read", ToolStatus.PENDING,
                                          (ToolLocation("/m.py", 2),))
    update = schema.ToolCallProgress(session_update="tool_call_update", tool_call_id="c1", status="completed")
    assert tool_patch(update) == ToolPatch("c1", status=ToolStatus.COMPLETED)
    unknown = schema.ToolCallProgress.model_validate({"sessionUpdate": "tool_call_update", "toolCallId": "c1",
                                                      "kind": "teleport"})
    assert tool_patch(unknown) == ToolPatch("c1")  # the SDK drops what it can't read


def test_modes_become_one_option_unless_the_agent_gives_config_options() -> None:
    modes = schema.SessionModeState(current_mode_id="ask", available_modes=[
        schema.SessionMode(id="ask", name="Ask"), schema.SessionMode(id="code", name="Code")])
    [mode] = options(modes, None)
    assert mode.id == MODE_OPTION and mode.value == "ask" and [c.name for c in mode.choices] == ["Ask", "Code"]
    config = [schema.SessionConfigOptionSelect(id="model", name="Model", current_value="m1", type="select",
                                               options=[schema.SessionConfigSelectOption(value="m1", name="M1")]),
              schema.SessionConfigOptionBoolean(id="fast", name="Fast", current_value=True, type="boolean")]
    model, fast = options(modes, config)
    assert (model.id, model.value, [c.value for c in model.choices]) == ("model", "m1", ["m1"])
    assert (fast.id, fast.value, fast.choices) == ("fast", True, ())


def test_the_bridge_entry_is_a_stdio_server_with_the_token_in_env() -> None:
    from kelpye.implementations.acp.convert import mcp_server

    entry = mcp_server(BridgeServer("kelpye", "/usr/bin/python3", ("-m", "kelpye", "mcp"), {"KELPYE_AGENT_TOKEN": "ab"}))
    assert entry == schema.McpServerStdio(name="kelpye", command="/usr/bin/python3", args=["-m", "kelpye", "mcp"],
                                          env=[schema.EnvVariable(name="KELPYE_AGENT_TOKEN", value="ab")])
