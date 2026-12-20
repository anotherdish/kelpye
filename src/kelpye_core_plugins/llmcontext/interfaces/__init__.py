"""The bundled ``llmcontext`` Plugin's contract: the LLM Context, the editor
state sent to an LLM with one question (CONTEXT.md).

Sources are Providers of ``models.LLMContextRequest``; each lives with the
Plugin that owns its data and imports only these interfaces, so it is idle
while ``llmcontext`` is off. ``service.LLMContextBuilder`` asks them along
the target View's Scope path, gates each Item by the asking Agent Session's
Permissions, redacts it (``redact.Redactor``), fits it to
``llmcontext.max_tokens`` and renders the result as ``parts``. A source is
turned off with ``providers.disabled`` (``{name = "trail", request =
"llm-context"}``).
"""

from __future__ import annotations

from collections.abc import Callable

from kelpye.interfaces.config.settings import Setting
from kelpye_core_plugins.agent.interfaces import GET_STATE

PLUGIN = "llmcontext"

SHOW = "show-llm-context"  # (context?) what was sent and why, newest first by default
DESCRIBE_SOURCES = "describe-llm-context-sources"  # the sources at the View, excluded ones with why
AGENT_GET = "agent-get-llm-context"  # the Agent Tool: an LLM Context built for the calling session

TITLE_PERMISSION = GET_STATE
"""Every Item shows at least its title; a session denied this gets nothing."""
MAX_TITLE = 120
MAX_KEPT = 20
"""Built LLM Contexts kept for ``show-llm-context``, newest first."""
ASK_SECONDS = 1.0
"""How long sources have to answer."""


def _bounded(lo: int, hi: int) -> Callable[[object], int]:
    def check(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise ValueError(f"expected an integer from {lo} to {hi}")
        return value

    return check


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value) > 8000:
        raise ValueError("expected text of at most 8000 characters")
    return value


def _ids(value: object) -> frozenset[str]:
    if isinstance(value, str) or not isinstance(value, (list, tuple, set, frozenset)) or len(value) > 256:
        raise ValueError("expected a list of at most 256 rule ids")
    if not all(isinstance(v, str) and 0 < len(v) <= 64 for v in value):
        raise ValueError("a rule id is 1-64 characters")
    return frozenset(value)


MAX_TOKENS: Setting[int] = Setting(
    f"{PLUGIN}.max_tokens", int, 8000,
    "The token budget of one LLM Context (estimated as UTF-8 bytes / 4). Required Items (the preamble, the "
    "selection) are always sent; others are linked, then left out, lowest priority first.",
    read_at="global", validate=_bounded(256, 1_000_000))
MAX_ITEM_LINES: Setting[int] = Setting(
    f"{PLUGIN}.max_item_lines", int, 400,
    "Lines of one Item's text sent before it is cut, with a marker saying how many were left out.",
    read_at="global", validate=_bounded(1, 100_000))
TRAIL_LENGTH: Setting[int] = Setting(
    f"{PLUGIN}.trail_length", int, 5,
    "Buffers you were in lately, newest first, sent as links; 0 sends none.",
    read_at="global", validate=_bounded(0, 50))
PREAMBLE: Setting[str] = Setting(
    f"{PLUGIN}.preamble", str, "",
    "Text sent first with every question, such as how this project is built; a trusted Workspace's "
    ".kelpye/settings.toml can set it.",
    read_at="directory", validate=_text)
REDACT_OFF: Setting[frozenset[str]] = Setting(
    f"{PLUGIN}.redact_off", frozenset, frozenset(),
    "Redaction rule ids (describe-llm-context-sources lists them) whose matches are sent as they are.",
    read_at="global", user_only=True, validate=_ids)
SETTINGS = (MAX_TOKENS, MAX_ITEM_LINES, TRAIL_LENGTH, PREAMBLE, REDACT_OFF)

__all__ = [
    "AGENT_GET", "ASK_SECONDS", "DESCRIBE_SOURCES", "MAX_ITEM_LINES", "MAX_KEPT", "MAX_TITLE", "MAX_TOKENS", "PLUGIN",
    "PREAMBLE", "REDACT_OFF", "SETTINGS", "SHOW", "TITLE_PERMISSION", "TRAIL_LENGTH",
]
