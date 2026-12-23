"""The active preset: its values, written at GLOBAL by a preset owner
(``PluginApi.preset``) named after it, and the session's choice
(prettyview/interfaces)."""

from __future__ import annotations

from typing import Annotated

from kelpye.interfaces.runtime.command import Ask, CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.events import EventRecord, SettingChanged
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.prompt import Candidate
from kelpye_core_plugins.prettyview.interfaces import PRESET, PRESETS, PresetName
from kelpye_core_plugins.prettyview.interfaces import commands as declared


class Presets:
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._active: ChildRegistrar | None = None
        self._name: PresetName | None = None
        self._chosen = False  # prettyview-preset-set chose since this load

    def apply(self, name: PresetName) -> None:
        """Write ``name``'s values through a new preset owner, then close the
        old one, so a refused or failed write leaves the old preset in place."""
        if name == self._name:
            return
        new = self._api.preset(name)
        try:
            # Writes even for a preset with no values, so an Agent Session's run is refused.
            new.values.unset(PRESET)
            for setting, value in PRESETS[name].items():
                new.values.set(setting, value)
        except BaseException:
            new.close()
            raise
        if self._active is not None:
            self._active.close()
        self._active, self._name = new, name

    def configured(self, r: EventRecord[SettingChanged]) -> None:
        if r.event.setting.name == PRESET.name and not self._chosen:
            self.apply(self._api.settings.get(PRESET))

    def register(self) -> None:
        async def ask(ctx: CommandContext, label: str) -> str:
            return await ctx.prompt.choose(label, [Candidate(n, n) for n in PRESETS])

        @implements(declared.prettyview_preset_set)
        def choose(name: Annotated[str, Ask("View preset: ", using=ask)]) -> None:
            if name not in PRESETS:
                raise ValueError(f"no preset {name!r:.40}; one of {', '.join(PRESETS)}")
            self.apply(name)  # type: ignore[arg-type]
            self._chosen = True

        self._api.register_command(choose)
