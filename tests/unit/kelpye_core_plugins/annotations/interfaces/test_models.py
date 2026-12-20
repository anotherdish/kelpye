"""The models agents send and Walkthrough files hold: validation, round
trips, the checked-in schema, the tool schemas the core's gate accepts, and
loading files."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from kelpye.interfaces.ui.agent import check_args, check_schema
from kelpye_core_plugins.annotations.interfaces import models
from kelpye_core_plugins.annotations.interfaces.models import (
    MAX_BODY,
    MAX_FILE_BYTES,
    MAX_FOLLOW_UPS,
    MAX_LABEL,
    MAX_STEPS,
    Annotation,
    QuoteSelector,
    RangeSelector,
    SelectorKind,
    SymbolSelector,
    Walkthrough,
    WalkthroughDraft,
    WalkthroughFileError,
    describe,
    load_walkthrough,
    tool_schema,
    walkthrough_schema,
)

GOLDEN = Path(models.__file__).with_name("walkthrough.schema.json")
QUOTE = {"kind": "quote", "exact": "return x", "path": "m.py"}


def note(selector: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"selector": selector, "body": "a note", **kw}


def draft(*steps: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"title": "Tour", "steps": list(steps or [note(QUOTE)]), **kw}


def invalid(model: type[BaseModel], value: Any) -> str:
    with pytest.raises(ValidationError) as e:
        model.model_validate(value)
    return describe(e.value)


# --- validation -----------------------------------------------------------------------


def test_selectors_are_a_union_on_a_required_kind() -> None:
    a = Annotation.model_validate(note({"kind": "symbol", "symbol": "A.f", "buffer": "m.py"}))
    assert isinstance(a.selector, SymbolSelector) and a.selector.kind is SelectorKind.SYMBOL
    assert "kind" in invalid(Annotation, note({"symbol": "A.f", "path": "m.py"}))
    assert "kind must be one of" in invalid(Annotation, note({"kind": "glob", "path": "m.py"}))


@pytest.mark.parametrize("selector", [
    {"kind": "quote", "exact": "x"},
    {"kind": "quote", "exact": "x", "path": "a", "buffer": "b"},
    {"kind": "range", "start_line": 1},
])
def test_a_target_selector_names_exactly_one_of_path_and_buffer(selector: dict[str, Any]) -> None:
    assert "exactly one of path and buffer" in invalid(Annotation, note(selector))


@pytest.mark.parametrize("selector, why", [
    ({"kind": "range", "start_line": 0, "path": "a"}, "greater than or equal to 1"),
    ({"kind": "range", "start_line": 3, "end_line": 2, "path": "a"}, "end_line is before start_line"),
    ({"kind": "range", "start_line": 2, "start_col": 5, "end_col": 4, "path": "a"}, "end_col is before start_col"),
    ({"kind": "symbol", "symbol": "A..f", "path": "a"}, "dotted name"),
    ({"kind": "symbol", "symbol": "A\nf", "path": "a"}, "single line"),
    ({"kind": "quote", "exact": "", "path": "a"}, "selector.quote.exact: Value should have at least 1"),
    ({"kind": "quote", "exact": "x\x00", "path": "a"}, "control characters"),
    ({"kind": "file", "path": "a\nb"}, "single line"),
    ({"kind": "terminal-command", "command": 0}, "greater than or equal to 1"),
    ({"kind": "directory", "path": "a", "extra": 1}, "Extra inputs"),
])
def test_selector_rules(selector: dict[str, Any], why: str) -> None:
    assert why in invalid(Annotation, note(selector))


def test_annotation_limits() -> None:
    assert "at most 8000" in invalid(Annotation, note(QUOTE, body="x" * (MAX_BODY + 1)))
    assert "at most 60" in invalid(Annotation, note(QUOTE, label="x" * (MAX_LABEL + 1)))
    assert "single line" in invalid(Annotation, note(QUOTE, label="a\nb"))
    assert "at most 5" in invalid(Annotation, note(QUOTE, follow_ups=["q?"] * (MAX_FOLLOW_UPS + 1)))
    assert "single line" in invalid(Annotation, note(QUOTE, follow_ups=["one\ntwo"]))
    assert "body" in invalid(Annotation, {"selector": QUOTE})
    assert Annotation.model_validate(note(QUOTE, body="multi\nline **markdown**")).body.count("\n") == 1


def test_draft_limits() -> None:
    assert "at least 1 item" in invalid(WalkthroughDraft, {"title": "t", "steps": []})
    assert "at most 50" in invalid(WalkthroughDraft, draft(*[note(QUOTE)] * (MAX_STEPS + 1)))
    assert "single line" in invalid(WalkthroughDraft, draft(title="a\nb"))
    assert "id" in invalid(Annotation, note(QUOTE, id="a1"))  # kelpye assigns ids


def test_errors_name_where_but_never_quote_the_input() -> None:
    secret = "hunter2-secret-text"
    text = invalid(Annotation, note({"kind": secret, "exact": secret, "path": secret}, label=secret * 10))
    assert secret not in text and "selector" in text


def test_models_are_frozen() -> None:
    a = Annotation.model_validate(note(QUOTE))
    with pytest.raises(ValidationError):
        a.body = "changed"  # type: ignore[misc]


def test_a_walkthrough_round_trips_as_a_file() -> None:
    d = WalkthroughDraft.model_validate(draft(note(QUOTE, label="ret", follow_ups=["Why?"]), summary="s"))
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5)))
    w = Walkthrough.of(d, "agent:claude#3", created)
    assert w.created == created and w.created.tzinfo is UTC
    raw = json.loads(w.dump())
    assert next(iter(raw)) == "$schema" and raw["$schema"] == "./walkthrough.schema.json"
    assert raw["schema_version"] == 1 and raw["agent"] == "agent:claude#3"
    assert "question" not in raw  # None is left out
    back = load_walkthrough(w.dump())
    assert back == w and back.draft() == d


def test_created_must_carry_a_time_zone() -> None:
    w = Walkthrough.of(WalkthroughDraft.model_validate(draft()), "agent:a#1")
    raw = json.loads(w.dump())
    raw["created"] = "2026-01-01T00:00:00"
    with pytest.raises(WalkthroughFileError, match="created"):
        load_walkthrough(json.dumps(raw).encode())


# --- loading ------------------------------------------------------------------------------


def file_bytes(**changes: Any) -> bytes:
    raw = json.loads(Walkthrough.of(WalkthroughDraft.model_validate(draft()), "agent:a#1").dump())
    raw.update(changes)
    return json.dumps(raw).encode()


@pytest.mark.parametrize("data, why", [
    (b"x" * (MAX_FILE_BYTES + 1), "larger than"),
    (b"{not json", "isn't JSON"),
    (file_bytes(schema_version=2), "version 2"),
    (file_bytes(schema_version=0), "invalid Walkthrough: schema_version"),
    (file_bytes(steps=[]), "invalid Walkthrough: steps"),
    (file_bytes(agent=None), "invalid Walkthrough: agent"),
    (b"[]", "invalid Walkthrough"),
])
def test_load_refuses_with_one_line(data: bytes, why: str) -> None:
    with pytest.raises(WalkthroughFileError) as e:
        load_walkthrough(data)
    assert why in str(e.value) and "\n" not in str(e.value)


# --- schemas ------------------------------------------------------------------------------


def test_the_checked_in_schema_is_the_models() -> None:
    golden = json.loads(GOLDEN.read_text())
    assert golden == walkthrough_schema()
    assert golden["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert golden["$id"] == "urn:kelpye:walkthrough:1" and "$defs" in golden
    assert {"$schema", "schema_version", "created", "agent"} <= set(golden["properties"])


def tool_models() -> list[type[BaseModel]]:
    from kelpye_core_plugins.annotations.implementations.tools import AddArgs, ClearArgs

    return [AddArgs, ClearArgs, WalkthroughDraft]


@pytest.mark.parametrize("model", tool_models(), ids=lambda m: m.__name__)
def test_tool_schemas_pass_the_core_gate(model: type[BaseModel]) -> None:
    schema = tool_schema(model)
    assert check_schema(schema) is schema
    assert not keys(schema) & {"$ref", "$defs", "title", "discriminator", "default", "anyOf"}
    assert '"null"' not in json.dumps(schema)


def keys(schema: Any) -> set[str]:
    """Every schema keyword used in ``schema`` (property names aren't keywords)."""
    if isinstance(schema, list):
        return set().union(*map(keys, schema))
    if not isinstance(schema, dict):
        return set()
    found = set(schema) - {"properties"}
    for k, v in schema.items():
        found |= set().union(*map(keys, v.values())) if k == "properties" else keys(v)
    return found


def test_every_registered_tool_schema_passes_the_gate() -> None:
    from kelpye.interfaces.runtime.agent import tool_spec
    from kelpye_core_plugins.annotations.implementations.tools import TOOLS

    for tool in TOOLS:
        assert tool_spec(tool).name == tool.name


def test_the_draft_schema_leaves_out_what_kelpye_fills_in() -> None:
    props = tool_schema(WalkthroughDraft)["properties"]
    assert set(props) == {"title", "summary", "question", "steps"}
    assert tool_schema(WalkthroughDraft)["required"] == ["title", "steps"]


def gate_accepts(model: type[BaseModel], value: BaseModel) -> None:
    check_args(tool_schema(model), value.model_dump(mode="json", exclude_none=True))


@pytest.mark.parametrize("value", [
    draft(note(QUOTE)),
    draft(note({"kind": "symbol", "symbol": "A.f", "buffer": "x"}, label="l", follow_ups=["why?"]),
          note({"kind": "range", "start_line": 1, "end_line": 2, "start_col": 1, "end_col": 3, "path": "p"}),
          note({"kind": "file", "path": "f"}), note({"kind": "directory", "path": "d"}),
          note({"kind": "terminal-command", "command": 3, "terminal": "*terminal*"}),
          summary="s", question="q"),
])
def test_valid_dumps_pass_the_gate(value: dict[str, Any]) -> None:
    gate_accepts(WalkthroughDraft, WalkthroughDraft.model_validate(value))


lines = st.text(st.characters(blacklist_categories=("Cc", "Zl", "Zp", "Cs")), min_size=1, max_size=20)
targets = st.one_of(st.fixed_dictionaries({"path": lines}), st.fixed_dictionaries({"buffer": lines}))
selectors = st.one_of(
    st.builds(lambda t, s: {"kind": "symbol", "symbol": s, **t}, targets, st.from_regex(r"[A-Za-z_]{1,8}(\.[a-z]{1,8}){0,2}", fullmatch=True)),
    st.builds(lambda t, e, p: {"kind": "quote", "exact": e, "prefix": p, **t}, targets, lines,
              st.text(st.characters(blacklist_categories=("Cc", "Cs")), max_size=5)),
    st.builds(lambda t, a, n: {"kind": "range", "start_line": a, "end_line": a + n, **t}, targets,
              st.integers(1, 10**6), st.integers(0, 100)),
    st.builds(lambda p: {"kind": "file", "path": p}, lines),
    st.builds(lambda p: {"kind": "directory", "path": p}, lines),
    st.builds(lambda c: {"kind": "terminal-command", "command": c}, st.integers(1, 10**9)),
)
annotations = st.builds(lambda s, b, lab, f: note(s, body=b, label=lab, follow_ups=f), selectors, lines,
                        st.one_of(st.none(), lines), st.lists(lines, max_size=MAX_FOLLOW_UPS))


@settings(max_examples=60, deadline=None)
@given(st.lists(annotations, min_size=1, max_size=4))
def test_the_gate_is_never_stricter_than_the_models(items: list[dict[str, Any]]) -> None:
    from kelpye_core_plugins.annotations.implementations.tools import AddArgs

    items = [{k: v for k, v in a.items() if v is not None} for a in items]
    gate_accepts(AddArgs, AddArgs.model_validate({"annotations": items}))


def test_a_selector_with_both_targets_passes_the_gate_but_not_the_model() -> None:
    """The gate is looser than the models where JSON Schema's subset can't say it."""
    from kelpye_core_plugins.annotations.implementations.tools import AddArgs

    args = {"annotations": [note({"kind": "quote", "exact": "x", "path": "a", "buffer": "b"})]}
    check_args(tool_schema(AddArgs), args)
    assert "exactly one" in invalid(AddArgs, args)


def test_a_range_is_inclusive_and_one_based() -> None:
    r = Annotation.model_validate(note({"kind": "range", "start_line": 2, "buffer": "b"})).selector
    assert isinstance(r, RangeSelector) and r.end_line is None
    q = Annotation.model_validate(note({**QUOTE, "prefix": "    ", "suffix": "\n"})).selector
    assert isinstance(q, QuoteSelector) and q.prefix == "    "
