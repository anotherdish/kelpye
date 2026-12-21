"""lang's commands: hover, navigation, diagnostics, rename, code actions,
format, and one command per Picker, named after it."""

from __future__ import annotations

from typing import Annotated, Any

from kelpye.interfaces.runtime.command import CommandContext, PendingArg, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, Picker, Pickers, go_to
from kelpye_core_plugins.lang.implementations import diagnostics as diag
from kelpye_core_plugins.lang.implementations import edit_commands, navigation
from kelpye_core_plugins.lang.implementations.diagnostics import DiagnosticsController
from kelpye_core_plugins.lang.implementations.hover import HoverUI
from kelpye_core_plugins.lang.implementations.pickers import (
    PICKERS,
    LocationsPicker,
    WorkspaceDiagnosticsPicker,
    WorkspaceSymbolsPicker,
)
from kelpye_core_plugins.lang.implementations.why import NothingFound
from kelpye_core_plugins.lang.interfaces import (
    ACTION,
    DECLARATION,
    DEFINITION,
    FORMAT,
    HOVER,
    HOVER_CLOSE,
    IMPLEMENTATION,
    NEXT_DIAGNOSTIC,
    PREVIOUS_DIAGNOSTIC,
    RENAME,
    TYPE_DEFINITION,
    provider_tag,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    Declaration,
    Definition,
    Implementation,
    Navigation,
    Severity,
    TypeDefinition,
)

NAVIGATION: tuple[tuple[str, type[Navigation]], ...] = (
    (DEFINITION, Definition), (DECLARATION, Declaration), (TYPE_DEFINITION, TypeDefinition),
    (IMPLEMENTATION, Implementation),
)
_WORKSPACE: frozenset[type[Picker[Any]]] = frozenset({WorkspaceSymbolsPicker, WorkspaceDiagnosticsPicker})
SEVERITIES = {"error": Severity.ERROR, "warning": Severity.WARNING, "info": Severity.INFORMATION,
              "hint": Severity.HINT, "": Severity.HINT}


def picker_for(kind: type[Navigation]) -> type[LocationsPicker]:
    return next(p for p in PICKERS if issubclass(p, LocationsPicker) and p.request is kind)


def register(api: PluginApi, shown: DiagnosticsController, hover: HoverUI) -> None:
    @command(HOVER, applies_to=TEXT, label="hover")
    async def lang_hover(ctx: CommandContext) -> Any:
        """Show every Provider's hover for what is at the cursor, and the diagnostics there, in a float.
        Again (K) focuses the float; q there, or any other key here, closes it. Unattended, returns
        [{provider, label, text}], or {found: [], why, asked, missed, gaps} when nothing answers."""
        return await hover.hover(ctx)

    @command(HOVER_CLOSE, label="close hover")
    def lang_hover_close() -> None:
        """Close the hover float."""
        hover.close()

    def navigate(name: str, kind: type[Navigation]) -> Any:
        what = kind.name.replace("-", " ")
        picker = picker_for(kind)

        @command(name, applies_to=TEXT, jump=True, label=what[:32],
                 doc=f"Go to the {what} of what is at the cursor: one is jumped to, several are picked from; "
                     "none says why. Unattended, returns the locations as findandpick does, ``detail`` naming "
                     "the Provider, or {found: [], why, asked, missed, gaps} when there are none.")
        async def run(ctx: CommandContext) -> Any:
            return await navigation.go(api, ctx, kind, lambda c: api.service(Pickers).run(c, picker))

        return run

    def stepper(name: str, forward: bool) -> Any:
        @command(name, applies_to=TEXT, label=f"{'next' if forward else 'previous'} diagnostic",
                 doc=f"Move to the {'next' if forward else 'previous'} shown diagnostic, ``count`` times, "
                     "wrapping; ``severity`` (error, warning, info, hint) skips less severe ones.")
        def run(ctx: CommandContext, count: Annotated[int, PendingArg()] = 1, severity: str = "") -> None:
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

    @command(RENAME, applies_to=TEXT, label="rename",
             consequence="Rename a symbol across files, saving files that weren't open")
    async def lang_rename(ctx: CommandContext, new_name: str = "") -> Any:
        """Rename what is at the cursor everywhere, as a Provider works it out; without ``new_name``,
        asks for it, starting from the current name. Returns the edit's outcome; with no edit, says why
        (unattended: {found: [], why, asked, missed, gaps})."""
        return await edit_commands.rename(api, ctx, new_name)

    @command(ACTION, applies_to=TEXT, label="code action",
             consequence="Run a code action, which may edit files and run a command")
    async def lang_action(ctx: CommandContext, title: str = "", kind: str = "") -> Any:
        """Choose a code action for the selection and run it; ``title`` or ``kind`` (e.g.
        quickfix, source.organizeImports) matching one action runs it without asking. None offered says why
        (unattended: {found: [], why, asked, missed, gaps})."""
        return await edit_commands.code_action(api, ctx, title, kind)

    @command(FORMAT, applies_to=TEXT, label="format")
    async def lang_format(ctx: CommandContext) -> Any:
        """Format the selection (visual), else the whole Buffer, with the first Format Provider. None
        formatting it says why (unattended: {found: [], why, asked, missed, gaps})."""
        return await edit_commands.format_command(api, ctx)

    def picker_command(cls: type[Picker[Any]]) -> Any:
        in_buffer = cls not in _WORKSPACE

        @command(cls.name, label=f"find {cls.short}"[:32], jump=in_buffer, applies_to=TEXT if in_buffer else (),
                 doc=f"{cls.description}.\n\nThe {cls.short} picker: see ``findandpick``. Unattended and "
                     "finding nothing, returns {found: [], why, asked, missed, gaps}.")
        async def run(ctx: CommandContext, query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
            try:
                return await api.service(Pickers).run(ctx, cls, query=query, cwd=cwd, limit=limit)
            except NothingFound as e:  # unattended: the picker shows it itself
                return e.why.row()

        return run

    for fn in (lang_hover, lang_hover_close, lang_rename, lang_action, lang_format,
               *(navigate(n, k) for n, k in NAVIGATION),
               stepper(NEXT_DIAGNOSTIC, True), stepper(PREVIOUS_DIAGNOSTIC, False),
               *map(picker_command, PICKERS)):
        api.register_command(fn)

