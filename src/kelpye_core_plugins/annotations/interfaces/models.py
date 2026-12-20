"""What agents send and Walkthrough files hold: Annotations, their Selectors
and Walkthroughs, as pydantic models.

Agents send ``Annotation`` and ``WalkthroughDraft`` through the Agent Tools,
whose input schemas are ``tool_schema`` of these models. A saved file is a
``Walkthrough``: the draft plus what kelpye fills in (``schema_version``,
``created``, ``agent``), so an agent can't forge where a file came from.

A target Selector (symbol, quote, range) names exactly one of ``path``
(relative to the target View's Workspace root, or absolute inside it) and
``buffer`` (an open Buffer's name). Lines and columns are 1-based; columns
count code points.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

MAX_BODY = 8000
MAX_LABEL = 60
MAX_FOLLOW_UPS = 5
MAX_FOLLOW_UP = 200
MAX_QUOTE = 2000
MAX_AFFIX = 200
MAX_SYMBOL = 256
MAX_PATH = 1024
MAX_TITLE = 120
MAX_SUMMARY = 4000
MAX_STEPS = 50
MAX_PER_CALL = 50
MAX_AGENT = 64
MAX_FILE_BYTES = 1024 * 1024
SCHEMA_VERSION = 1
SCHEMA_ID = "urn:kelpye:walkthrough:1"
SCHEMA_REF = "./walkthrough.schema.json"
DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"


def _single_line(value: str) -> str:
    if any(c in value for c in "\n\r\x0b\x0c\x85\u2028\u2029"):
        raise ValueError("must be a single line")
    return value


def _clean(value: str) -> str:
    """No NUL or other C0 control characters but tab and newline."""
    if any(ord(c) < 0x20 and c not in "\t\n" for c in value):
        raise ValueError("must not contain control characters")
    return value


def _symbol(value: str) -> str:
    if not all(part and not part.isspace() and " " not in part for part in value.split(".")):
        raise ValueError("must be a dotted name such as Class.method")
    return value


Line = Annotated[str, AfterValidator(_single_line), AfterValidator(_clean)]
Text = Annotated[str, AfterValidator(_clean)]
PathText = Annotated[str, Field(min_length=1, max_length=MAX_PATH), AfterValidator(_single_line),
                     AfterValidator(_clean)]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SelectorKind(StrEnum):
    SYMBOL = "symbol"
    QUOTE = "quote"
    RANGE = "range"
    FILE = "file"
    DIRECTORY = "directory"
    TERMINAL_COMMAND = "terminal-command"


class _Target(_Model):
    path: PathText | None = Field(None, description="A file, relative to the Workspace root or absolute inside it.")
    buffer: PathText | None = Field(None, description="An open Buffer's name, instead of path.")

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.path is None) == (self.buffer is None):
            raise ValueError("give exactly one of path and buffer")
        return self


class SymbolSelector(_Target):
    """A symbol by its dotted name, as the language servers report it."""

    kind: Literal[SelectorKind.SYMBOL]
    symbol: Annotated[Line, Field(min_length=1, max_length=MAX_SYMBOL,
                                  description="Dotted, e.g. Class.method."), AfterValidator(_symbol)]


class QuoteSelector(_Target):
    """Text quoted exactly, with optional text just before and after it to
    tell apart places where it appears more than once."""

    kind: Literal[SelectorKind.QUOTE]
    exact: Annotated[Text, Field(min_length=1, max_length=MAX_QUOTE)]
    prefix: Annotated[Text, Field(max_length=MAX_AFFIX)] = ""
    suffix: Annotated[Text, Field(max_length=MAX_AFFIX)] = ""


class RangeSelector(_Target):
    """Lines (and columns), 1-based and inclusive; columns count code points."""

    kind: Literal[SelectorKind.RANGE]
    start_line: int = Field(ge=1)
    end_line: int | None = Field(None, ge=1)
    start_col: int | None = Field(None, ge=1)
    end_col: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        end = self.end_line if self.end_line is not None else self.start_line
        if end < self.start_line:
            raise ValueError("end_line is before start_line")
        if (end == self.start_line and self.start_col is not None and self.end_col is not None
                and self.end_col < self.start_col):
            raise ValueError("end_col is before start_col")
        return self


class FileSelector(_Model):
    """A whole file."""

    kind: Literal[SelectorKind.FILE]
    path: PathText


class DirectorySelector(_Model):
    """A directory."""

    kind: Literal[SelectorKind.DIRECTORY]
    path: PathText


class TerminalCommandSelector(_Model):
    """A command's output in a terminal, by its agent-terminal-history-get id."""

    kind: Literal[SelectorKind.TERMINAL_COMMAND]
    command: int = Field(ge=1)
    terminal: PathText | None = Field(None, description="A terminal Buffer's name; default: the target View's.")


type TargetSelector = SymbolSelector | QuoteSelector | RangeSelector
Selector = Annotated[
    SymbolSelector | QuoteSelector | RangeSelector | FileSelector | DirectorySelector | TerminalCommandSelector,
    Field(discriminator="kind"),
]


class Annotation(_Model):
    """A Markdown note anchored by its selector. ``follow_ups`` are questions
    the user may ask next, shown as text and never run."""

    selector: Selector
    body: Annotated[Text, Field(min_length=1, max_length=MAX_BODY, description=(
        "Markdown, shown under the label as its heading: don't repeat the label."))]
    label: Annotated[Line, Field(min_length=1, max_length=MAX_LABEL, description=(
        "A short title, shown as the popup's heading and at the end of the line. Not numbered: a "
        "Walkthrough's outline numbers its steps."))] | None = None
    follow_ups: tuple[Annotated[Line, Field(min_length=1, max_length=MAX_FOLLOW_UP)], ...] = Field(
        (), max_length=MAX_FOLLOW_UPS, description="Questions the user might ask next.")


class WalkthroughDraft(_Model):
    """A guided tour: ordered Annotations the user steps through."""

    title: Annotated[Line, Field(min_length=1, max_length=MAX_TITLE)]
    summary: Annotated[Text, Field(max_length=MAX_SUMMARY, description="Markdown.")] = ""
    question: Annotated[Text, Field(min_length=1, max_length=MAX_SUMMARY,
                                    description="What the user asked that this answers.")] | None = None
    steps: tuple[Annotation, ...] = Field(min_length=1, max_length=MAX_STEPS)


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


class Walkthrough(WalkthroughDraft):
    """A saved Walkthrough file. ``agent`` is the Owner Label of the session
    that made it, as the file says: self-reported once the file has left
    kelpye."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_by_name=True, validate_by_alias=True)

    schema_ref: Annotated[Line, Field(alias="$schema", max_length=MAX_PATH)] = SCHEMA_REF
    schema_version: Literal[1]
    created: Annotated[AwareDatetime, AfterValidator(_utc)]
    agent: Annotated[Line, Field(min_length=1, max_length=MAX_AGENT)]

    @classmethod
    def of(cls, draft: WalkthroughDraft, agent: str, created: datetime | None = None) -> Walkthrough:
        """``draft`` as a file made now by ``agent``."""
        return cls(title=draft.title, summary=draft.summary, question=draft.question, steps=draft.steps,
                   schema_version=SCHEMA_VERSION, created=created or datetime.now(UTC), agent=agent)

    def dump(self) -> bytes:
        """The file's bytes: JSON with ``$schema`` first."""
        raw = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        raw = {"$schema": raw.pop("$schema"), **raw}
        return (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode()

    def draft(self) -> WalkthroughDraft:
        return WalkthroughDraft(title=self.title, summary=self.summary, question=self.question, steps=self.steps)


# --- errors --------------------------------------------------------------------------


def describe(error: ValidationError) -> str:
    """``loc: msg`` for each error, ``; ``-joined, never quoting an input."""
    out: list[str] = []
    for e in error.errors(include_url=False, include_input=False):
        loc = ".".join(str(p)[:40] for p in e["loc"]) or "value"
        msg = e["msg"]
        if e["type"] == "union_tag_invalid":
            msg = f"kind must be one of {e.get('ctx', {}).get('expected_tags', '')}"
        elif e["type"] == "value_error":
            msg = msg.removeprefix("Value error, ")
        out.append(f"{loc}: {msg}")
    return "; ".join(out)


class WalkthroughFileError(ValueError):
    """A Walkthrough file that can't be loaded; the message is one line."""


def load_walkthrough(data: bytes) -> Walkthrough:
    """Parse a saved file. Raises WalkthroughFileError when it is larger than
    ``MAX_FILE_BYTES``, from a newer kelpye, or not a valid Walkthrough."""
    if len(data) > MAX_FILE_BYTES:
        raise WalkthroughFileError(f"the file is larger than {MAX_FILE_BYTES} bytes")
    try:
        raw = json.loads(data)
    except ValueError as e:  # UnicodeDecodeError too
        line = f" at line {e.lineno}" if isinstance(e, json.JSONDecodeError) else ""
        raise WalkthroughFileError(f"the file isn't JSON{line}") from None
    version = raw.get("schema_version") if isinstance(raw, Mapping) else None
    if isinstance(version, int) and not isinstance(version, bool) and version > SCHEMA_VERSION:
        raise WalkthroughFileError(f"the file is version {version}; this kelpye reads version {SCHEMA_VERSION}")
    try:
        return Walkthrough.model_validate(raw)
    except ValidationError as e:
        raise WalkthroughFileError(f"invalid Walkthrough: {describe(e)}") from None


# --- schemas -------------------------------------------------------------------------


def walkthrough_schema() -> dict[str, Any]:
    """The JSON Schema (2020-12) of a Walkthrough file, as checked in at
    ``walkthrough.schema.json`` and written beside saved files."""
    schema = Walkthrough.model_json_schema(by_alias=True)
    return {"$schema": DRAFT_2020_12, "$id": SCHEMA_ID, **schema}


class _ToolSchema(GenerateJsonSchema):
    """Optional fields by omission: no ``default``, and ``X | None = None``
    as plain ``X``; no field titles."""

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        inner = schema["schema"]
        if inner["type"] == "nullable" and schema.get("default", ...) is None:
            inner = inner["schema"]
        return self.generate_inner(inner)

    def field_title_should_be_set(self, schema: Any) -> bool:
        return False


_DROPPED = frozenset({"title", "discriminator", "default", "$defs"})


def _inline(node: Any, defs: Mapping[str, Any]) -> Any:
    """``node`` with every ``$ref`` replaced by its definition and the keys
    the agent schema subset lacks dropped; every object closed, every
    ``const`` a string."""
    if isinstance(node, list):
        return [_inline(item, defs) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target = defs[node["$ref"].removeprefix("#/$defs/")]
        return _inline({**target, **{k: v for k, v in node.items() if k != "$ref"}}, defs)
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED:
            continue
        if key == "properties":
            out[key] = {name: _inline(prop, defs) for name, prop in value.items()}
        else:
            out[key] = _inline(value, defs)
    if out.get("type") == "object":
        out["additionalProperties"] = False
    if "const" in out:
        out["type"] = "string"
    return out


def tool_schema(model: type[BaseModel]) -> dict[str, Any]:
    """``model``'s JSON Schema in the subset ``ui.agent.check_schema``
    accepts, for an Agent Tool's ``input_schema``."""
    schema = model.model_json_schema(schema_generator=_ToolSchema)
    inlined = _inline(schema, schema.get("$defs", {}))
    return {k: inlined[k] for k in ("type", "properties", "required", "additionalProperties") if k in inlined}


__all__ = [
    "MAX_AFFIX", "MAX_BODY", "MAX_FILE_BYTES", "MAX_FOLLOW_UP", "MAX_FOLLOW_UPS", "MAX_LABEL", "MAX_PATH",
    "MAX_PER_CALL", "MAX_QUOTE", "MAX_STEPS", "MAX_SUMMARY", "MAX_SYMBOL", "MAX_TITLE",
    "Annotation", "DirectorySelector", "FileSelector", "QuoteSelector", "RangeSelector", "Selector",
    "SelectorKind", "SymbolSelector", "TargetSelector", "TerminalCommandSelector", "Walkthrough",
    "WalkthroughDraft", "WalkthroughFileError", "describe", "load_walkthrough", "tool_schema",
    "walkthrough_schema",
]
