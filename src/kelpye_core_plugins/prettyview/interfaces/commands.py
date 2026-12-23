"""The prettyview Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command


@abstract_command("prettyview-preset-set", label="view preset")
def prettyview_preset_set(name: str = ASKED) -> None:
    """Choose the look of View chrome until the next load; prettyview.preset sets it for good."""
