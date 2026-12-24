"""findandpick's Settings and faces.

Search options (``hidden``, ``follow_symlinks``, ``max_results``, ``rg_args``,
``debounce``) are read at the search root, so a
trusted Workspace can set them for its files. Everything that changes what
runs or what gets read (``search_start``, ``rg_args``, ``keys``,
``preview_max_bytes``, ``preview_opens_buffers``) can only be set by the user.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kelpye.interfaces import core_settings
from kelpye.interfaces.config.settings import Setting, Settings
from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.findandpick.interfaces import FindOptions, KeyTable, SearchStart, check_keys
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.ui.style import Style
from kelpye_core_plugins.findandpick.implementations.search import check_rg_args

LAYOUTS = ("horizontal", "vertical", "bottom")


def _bounded(kind: type, low: float, high: float) -> Any:
    def check(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"must be a number from {low:g} to {high:g}")
        if kind is int and not isinstance(value, int):
            raise ValueError("must be an integer")
        return kind(value)

    return check


def _extent(value: Any) -> float:
    """A fraction of the screen in (0, 1]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
        raise ValueError("must be a fraction of the screen, above 0 and at most 1")
    return float(value)


def _layout(value: Any) -> str:
    if value not in LAYOUTS:
        raise ValueError(f"must be one of {LAYOUTS}")
    return str(value)


DEFAULT_KEYS: KeyTable = {
    GLOBAL: {
        "TAB": "mark",
        "C-q": "export",
        "C-v": "vsplit",
        "C-s": "split",
        "C-u": "preview-up",
        "C-d": "preview-down",
        "C-SPC": "refine",
        "C-n": "next",
        "C-p": "previous",
        "C-j": "next",
        "C-k": "previous",
    },
}

SEARCH_START: Setting[SearchStart] = Setting(
    "findandpick.search_start", SearchStart, SearchStart.CURRENT,
    "Where files, live-grep and grep-word start: 'current' (the Current Workspace, else home) or 'effective' "
    "(the Workspace of the Buffer they are opened from, else as 'current').",
    read_at="global", validate=SearchStart)
HIDDEN: Setting[bool] = Setting(
    "findandpick.hidden", bool, False, "Include hidden files and directories (names starting with '.').",
    read_at="directory")
FOLLOW_SYMLINKS: Setting[bool] = Setting(
    "findandpick.follow_symlinks", bool, False, "Follow symbolic links while listing and searching files.",
    read_at="directory")
MAX_RESULTS: Setting[int] = Setting(
    "findandpick.max_results", int, 10_000, "The most Entries one search collects.",
    read_at="directory", validate=_bounded(int, 1, 1_000_000))
DEBOUNCE: Setting[float] = Setting(
    "findandpick.debounce", float, 0.05,
    "Seconds to wait after typing before a live picker searches again, and before the preview loads.",
    read_at="directory", validate=_bounded(float, 0, 2))
PREVIEW_MAX_BYTES: Setting[int] = Setting(
    "findandpick.preview_max_bytes", int, 262_144, "The largest file the preview reads, in bytes.",
    read_at="global", validate=_bounded(int, 1024, 64 << 20))
LAYOUT: Setting[str] = Setting(
    "findandpick.layout", str, "horizontal",
    "Where the preview goes: 'horizontal' (right of the results), 'vertical' (below them) or 'bottom' "
    "(results along the bottom of the screen). A horizontal layout narrower than 100 columns puts it below.",
    read_at="view", workspace="always", validate=_layout)
WIDTH: Setting[float] = Setting(
    "findandpick.width", float, 0.8, "The picker's width, as a fraction of the screen.", read_at="view", workspace="always",
    validate=_extent)
HEIGHT: Setting[float] = Setting(
    "findandpick.height", float, 0.8, "The picker's height, as a fraction of the screen.", read_at="view", workspace="always",
    validate=_extent)
RG_ARGS: Setting[tuple[str, ...]] = Setting(
    "findandpick.rg_args", tuple, (),
    "Extra flags for rg, e.g. ['--glob=!*.min.js']. Flags that run programs or change rg's output are refused.",
    read_at="directory", workspace="never", validate=check_rg_args)
PREVIEW_OPENS_BUFFERS: Setting[bool] = Setting(
    "findandpick.preview_opens_buffers", bool, False,
    "Preview files by opening them as Buffers, with their modes and highlighting. Opening a Buffer runs the "
    "Plugins and Activation Rules that react to files, so previewing a file from an untrusted repository runs "
    "that code. Buffers opened only for a preview close with the picker.",
    read_at="global")
KEYS: Setting[KeyTable] = Setting(
    "findandpick.keys", Mapping, check_keys(DEFAULT_KEYS),
    "Keys every picker has while it is open, {type: {key: action}}; GLOBAL means in any View Type. Actions: "
    "next, previous, mark, preview-up, preview-down, export, refine, default, split, vsplit, or one of the "
    "picker's own.",
    read_at="global", validate=check_keys)

SETTINGS: tuple[Setting[Any], ...] = (
    SEARCH_START, HIDDEN, FOLLOW_SYMLINKS, MAX_RESULTS, DEBOUNCE, PREVIEW_MAX_BYTES, LAYOUT, WIDTH, HEIGHT,
    RG_ARGS, PREVIEW_OPENS_BUFFERS, KEYS,
)

FACES: tuple[Setting[Style], ...] = (
    core_settings.face("findandpick", Style(inherit=("surface",)), "The picker's results and preview."),
    core_settings.face("findandpick-selected", Style(inherit=("highlight",)), "The selected result."),
    core_settings.face("findandpick-marked", Style(inherit=("accent",), bold=True), "The mark beside a marked result."),
    core_settings.face("findandpick-match", Style(inherit=("match",)),
                       "The characters of a result that the query matched, and matches in the preview."),
    core_settings.face("findandpick-preview-line", Style(inherit=("highlight",)), "The previewed result's line."),
    core_settings.face("findandpick-status", Style(inherit=("muted",)), "The picker's status line."),
    core_settings.face("findandpick-root", Style(inherit=("muted",)), "The searched directory, above the results."),
)


def options(settings: Settings, at: Location, *, trusted: bool) -> FindOptions:
    """The search options at the search root ``at``."""
    return FindOptions(
        hidden=settings.get(HIDDEN, at),
        follow_symlinks=settings.get(FOLLOW_SYMLINKS, at),
        max_results=settings.get(MAX_RESULTS, at),
        rg_args=tuple(settings.get(RG_ARGS, at)),
        debounce=settings.get(DEBOUNCE, at),
        trusted=trusted,
    )
