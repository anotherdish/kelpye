"""The llmcontext Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("llmcontext-show", label="show LLM context")
def llmcontext_show(context: str | None = None) -> str:
    """Show what an LLM Context sent and why: each Item's target, reason, inclusion, the deciding
    Permission, redactions and size, and the sources that gave nothing. Default: the newest, of the
    session you choose when there are several."""
    ...


@abstract_command("llmcontext-sources-show", label="LLM context sources")
def llmcontext_sources_show() -> str:
    """Show the sources of the LLM Context at this View, in rank order, the excluded ones with why, and
    the redaction rules applied."""
    ...
