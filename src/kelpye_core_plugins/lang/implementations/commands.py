"""lang's commands: hover, navigation, diagnostics, rename, code actions,
format, and one command per Picker, named after it."""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.command import CommandContext, PendingArg
from kelpye.interfaces.runtime.declaration import AbstractCommand, implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.findandpick.interfaces import Picker, Pickers, go_to
from kelpye_core_plugins.lang.implementations import diagnostics as diag
from kelpye_core_plugins.lang.implementations import edit_commands, navigation
from kelpye_core_plugins.lang.implementations.diagnostics import DiagnosticsController
from kelpye_core_plugins.lang.implementations.hover import HoverUI
from kelpye_core_plugins.lang.implementations.pickers import (
    PICKERS,
    LocationsPicker,
)
from kelpye_core_plugins.lang.implementations.why import NothingFound
from kelpye_core_plugins.lang.interfaces import commands as declared
from kelpye_core_plugins.lang.interfaces import provider_tag
from kelpye_core_plugins.lang.interfaces.requests import (
    Declaration,
    Definition,
    Implementation,
    Navigation,
    Severity,
    TypeDefinition,
)

NAVIGATION: tuple[tuple[AbstractCommand[[], Any], type[Navigation]], ...] = (
    (declared.lang_definition_goto, Definition), (declared.lang_declaration_goto, Declaration), (declared.lang_type_definition_goto, TypeDefinition),
    (declared.lang_implementation_goto, Implementation),
)
SEVERITIES = {"error": Severity.ERROR, "warning": Severity.WARNING, "info": Severity.INFORMATION,
              "hint": Severity.HINT, "": Severity.HINT}


def picker_for(kind: type[Navigation]) -> type[LocationsPicker]:
    return next(p for p in PICKERS if issubclass(p, LocationsPicker) and p.request is kind)


def register(api: PluginApi, shown: DiagnosticsController, hover: HoverUI) -> None:
    @implements(declared.lang_hover_show)
    async def lang_hover(ctx: CommandContext) -> Any:
        return await hover.hover(ctx)

    @implements(declared.lang_hover_close)
    def lang_hover_close() -> None:
        hover.close()

    def navigate(command: AbstractCommand[[], Any], kind: type[Navigation]) -> Any:
        picker = picker_for(kind)

        @implements(command)
        async def run(ctx: CommandContext) -> Any:
            return await navigation.go(api, ctx, kind, lambda c: api.service(Pickers).run(c, picker))

        return run

    def stepper(command: AbstractCommand[..., None], forward: bool) -> Any:
        @implements(command)
        def run(ctx: CommandContext, count: Annotated[int, PendingArg()], severity: str) -> None:
            if severity not in SEVERITIES:
                raise ValueError(f"severity is one of error, warning, info, hint, not {severity!r:.20}")
            view = ctx.view
            target = diag.step(shown.current(view.buffer), view.selections.main.head, count, forward=forward,
                               worst=SEVERITIES[severity])
            if target is None:
                ctx.notify("No diagnostics")
                return
            d = target.diagnostic
            go_to(view, d.range.start.line, d.range.start.col)
            ctx.notify(f"{diag.SEVERITY_NAME[d.severity]}: {diag.first_line(d.message)} {provider_tag(target.provider)}")

        return run

    @implements(declared.lang_rename)
    async def lang_rename(ctx: CommandContext, new_name: str) -> Any:
        return await edit_commands.rename(api, ctx, new_name)

    @implements(declared.lang_action_pick)
    async def lang_action(ctx: CommandContext, title: str, kind: str) -> Any:
        return await edit_commands.code_action(api, ctx, title, kind)

    @implements(declared.lang_format)
    async def lang_format(ctx: CommandContext) -> Any:
        return await edit_commands.format_command(api, ctx)

    def picker_command(cls: type[Picker[Any]]) -> Any:
        assert cls.command is not None

        @implements(cls.command)
        async def run(ctx: CommandContext, query: str, cwd: str, limit: int) -> Any:
            try:
                return await api.service(Pickers).run(ctx, cls, query=query, cwd=cwd, limit=limit)
            except NothingFound as e:  # unattended: the picker shows it itself
                return e.why.row()

        return run

    for fn in (lang_hover, lang_hover_close, lang_rename, lang_action, lang_format,
               *(navigate(n, k) for n, k in NAVIGATION),
               stepper(declared.lang_diagnostic_next, True), stepper(declared.lang_diagnostic_previous, False),
               *map(picker_command, PICKERS)):
        api.register_command(fn)

