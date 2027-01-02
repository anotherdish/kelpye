"""The bundled ``syntax`` Plugin (kelpye_core_plugins/syntax/interfaces):
Grammars installed only as ``syntax.install`` allows, verified before any
load, listed with their provenance, and never fetched by these tests: every
test here works offline (tests/integration/kelpye_core_plugins/syntax
downloads).
"""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_permissions import Tool
from kelpye_core_plugins import starter

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye import _native
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.agent import AgentTool
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye_core_plugins.syntax.interfaces import (
    AGENT_LIST,
    BUFFER_NAME,
    CACHE_DIR,
    ENABLED,
    EVENTS,
    SyntaxParsed,
    INSTALL,
    INSTALL_FROM,
    LANGUAGES,
    MAX_LANGUAGES,
    PLUGIN,
    SETTINGS,
    GrammarError,
    GrammarInstallEnded,
    GrammarInstallStarted,
    Grammars,
    GrammarsCleaned,
    Inventory,
    LanguageEntry,
)
from kelpye_core_plugins.syntax.interfaces.commands import (
    syntax_grammars_clean,
    syntax_grammars_install,
    syntax_grammars_show,
)
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core, editing, logged, prompted

STARTER_LANGUAGES = ("python", "rust", "javascript", "typescript", "json", "toml", "yaml", "markdown", "bash", "c",
                     "proto")
"""``syntax.languages``' default, which the starter installs without asking (``syntax.install = "auto"``)."""

PLATFORMS = ("linux-x86_64", "linux-aarch64", "macos-arm64", "macos-x86_64", "windows-x86_64", "windows-aarch64")


def private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


@pytest.fixture
def grammar_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The pack's default cache root, moved under ``tmp_path`` so no test reads
    or writes the user's own; no manifest override in the environment."""
    root = private(tmp_path / "pack-root")
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(root))
    monkeypatch.delenv("TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL", raising=False)
    return root


def syntax_plugin() -> type[Any]:
    from kelpye_core_plugins.syntax import SyntaxPlugin

    return SyntaxPlugin


def enable(**config: Any) -> Callable[[UserApi], None]:
    def step(api: UserApi) -> None:
        api.enable(syntax_plugin(), **config)
        allow_agents(api, Tool(AGENT_LIST))

    return step


def grammars(api: UserApi) -> Grammars:
    return api.service(Grammars)


def forged_release(dir: Path, version: str) -> Path:
    """A local release whose bundle matches its own manifest but isn't the
    one the pack's built-in digests name."""
    private(dir)
    bundle = b"forged bundle bytes"
    (dir / "parsers.tar.zst").write_bytes(bundle)
    platform = {"url": "https://example.invalid/parsers.tar.zst", "sha256": hashlib.sha256(bundle).hexdigest(),
                "size": len(bundle)}
    manifest = {"version": version, "platforms": dict.fromkeys(PLATFORMS, platform),
                "languages": {"python": {"group": "all", "size": 1}}, "groups": {"all": ["python"]}}
    (dir / "parsers.json").write_text(json.dumps(manifest))
    return dir


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def files_under(dir: Path) -> set[Path]:
    return {p for p in dir.rglob("*") if p.is_file() and p.name != ".download.lock"}


# --- declarations -------------------------------------------------------------------------------


def test_names() -> None:
    assert (PLUGIN, syntax_grammars_install.name, syntax_grammars_show.name, syntax_grammars_clean.name, AGENT_LIST, BUFFER_NAME) == (
        "syntax", "syntax-grammars-install", "syntax-grammars-show", "syntax-grammars-clean", "agent-syntax-grammars-list",
        "*grammars*")
    assert EVENTS == (GrammarInstallStarted, GrammarInstallEnded, GrammarsCleaned, SyntaxParsed)


@pytest.mark.security
def test_install_settings_are_global_and_only_the_users_config_sets_them() -> None:
    assert SETTINGS == (ENABLED, LANGUAGES, INSTALL, INSTALL_FROM, CACHE_DIR)
    for setting in (INSTALL, INSTALL_FROM, CACHE_DIR):
        assert (setting.read_at, setting.user_only, setting.workspace) == ("global", True, None), setting.name
    assert (LANGUAGES.read_at, LANGUAGES.user_only) == ("global", False)
    assert (ENABLED.read_at, ENABLED.workspace) == ("buffer", None)  # an untrusted Workspace can't turn it on
    assert (ENABLED.default, LANGUAGES.default, INSTALL.default, INSTALL_FROM.default, CACHE_DIR.default) == (
        True, tuple(LanguageEntry(n) for n in STARTER_LANGUAGES), "ask", None, None)


@pytest.mark.parametrize(("value", "expected"), [
    ([], ()),
    (["python", "rust"], (LanguageEntry("python"), LanguageEntry("rust"))),
    (("c_sharp",), (LanguageEntry("c_sharp"),)),
    ([{"name": "tsx", "files": ["*.tsx", "*.jsx"]}], (LanguageEntry("tsx", ("*.tsx", "*.jsx")),)),
    ([{"name": "python"}], (LanguageEntry("python"),)),
    ([LanguageEntry("go")], (LanguageEntry("go"),)),
])
def test_languages_are_names_or_tables(value: Any, expected: tuple[LanguageEntry, ...]) -> None:
    assert LANGUAGES.validate is not None
    assert LANGUAGES.validate(value) == expected


def test_a_files_table_replaces_the_packs_detection() -> None:
    assert LanguageEntry("javascript").matches("app.js", "javascript")
    assert not LanguageEntry("javascript").matches("README", None)
    custom = LanguageEntry("javascript", ("*.jsx", "Jakefile"))
    assert custom.matches("view.jsx", None) and custom.matches("Jakefile", None)
    assert not custom.matches("app.js", "javascript")  # replaced, not added to


@pytest.mark.security
@pytest.mark.parametrize("value", [
    "python",                                 # a string, not a list
    ["../python"], ["py/thon"], ["Python"], [""], ["a" * 33], ["py\0"],
    [{"name": "tsx", "url": "https://evil.example"}],
    [{"files": ["*.x"]}],
    [{"name": "tsx", "files": "*.tsx"}],
    [{"name": "tsx", "files": []}],
    [{"name": "tsx", "files": ["*.tsx\n"]}],
    ["python", {"name": "python"}],
    [3],
    ["c"] * (MAX_LANGUAGES + 1),
])
def test_languages_refuse_what_could_name_a_path_or_is_ambiguous(value: Any) -> None:
    assert LANGUAGES.validate is not None
    with pytest.raises(ValueError):
        LANGUAGES.validate(value)


def test_install_policies() -> None:
    assert INSTALL.validate is not None
    for value in ("auto", "ask", "never"):
        assert INSTALL.validate(value) == value
    for bad in ("yes", "", None, True):
        with pytest.raises(ValueError):
            INSTALL.validate(bad)


@pytest.mark.security
def test_sources_are_https_mirrors_or_absolute_directories() -> None:
    assert INSTALL_FROM.validate is not None and CACHE_DIR.validate is not None
    for good in (None, "https://mirror.example/tslp/v2.2.0/", "/srv/grammars"):
        assert INSTALL_FROM.validate(good) == good
    for bad in ("http://mirror.example/", "file:///srv/grammars", "ftp://x/", "relative/dir", "~/grammars",
                "https://x/\n", 3):
        with pytest.raises(ValueError):
            INSTALL_FROM.validate(bad)
    assert CACHE_DIR.validate(None) is None and CACHE_DIR.validate("/var/cache/me") == "/var/cache/me"
    for bad in ("cache", "~/cache", "https://x/", "/a\nb"):
        with pytest.raises(ValueError):
            CACHE_DIR.validate(bad)


@pytest.mark.security
def test_the_service_other_plugins_get_only_loads() -> None:
    assert Grammars.__abstractmethods__ == {"loader", "inventory"}
    assert {"load", "inventory"} <= set(vars(_native.GrammarLoader))
    assert not {"install", "clean", "loader"} & set(vars(_native.GrammarLoader))


def test_grammar_error_says_its_kind() -> None:
    e = GrammarError("integrity", "the bundle doesn't match the digest built into kelpye")
    assert (e.kind, str(e)) == ("integrity", "integrity: the bundle doesn't match the digest built into kelpye")


@async_test
async def test_its_offered_rules_let_agents_list_grammars_but_asks_before_installing_or_cleaning() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        rules = api.settings.get(AGENT_PERMISSIONS)
        offered = {syntax_grammars_show: "allow", Tool(AGENT_LIST): "allow", syntax_grammars_install: "prompt",
                   syntax_grammars_clean: "prompt"}
        assert {k: rules[k] for k in offered} == offered


# --- the Plugin ---------------------------------------------------------------------------------


@async_test
async def test_enabling_registers_commands_the_tool_and_the_service(grammar_root: Path) -> None:
    async with core(enable(), attach=False) as (api, _):
        for name in (syntax_grammars_install.name, syntax_grammars_show.name, syntax_grammars_clean.name):
            assert api.commands.get(name) is not None, name
        tools = {t.name: t for t in api.extension_types(AgentTool)}
        assert tools[AGENT_LIST].read_only
        inv = grammars(api).inventory()
        assert inv.trust == "embedded" and inv.cache_dir.is_relative_to(grammar_root)
        assert all(not g.installed for g in inv.grammars)


@async_test
async def test_the_starter_installs_the_default_languages_without_asking(grammar_root: Path) -> None:
    async with core(starter.activate, attach=False) as (api, _):
        # The declared default stays "ask"; the starter opts in to installing.
        assert INSTALL.default == "ask"
        assert api.settings.get(INSTALL) == "auto"
        assert api.settings.get(LANGUAGES) == tuple(LanguageEntry(n) for n in STARTER_LANGUAGES)


def rows(text: str) -> list[str]:
    """The Grammars a listing shows, by name."""
    return [line.split(":", 1)[0] for line in text.split("\n\n", 1)[1].splitlines() if not line.startswith(" ")]


@async_test
async def test_listing_shows_trust_cache_and_each_wanted_grammar(grammar_root: Path) -> None:
    async with core(enable(languages=["python"], install="never"), attach=False) as (api, _):
        text = await api.commands.run(syntax_grammars_show)
        inv = grammars(api).inventory()
        assert "embedded" in text and str(inv.cache_dir) in text and inv.pack_version in text
        assert rows(text) == ["python"] and "python: not installed, wanted" in text  # rust: neither wanted nor installed
        assert {"python", "rust"} <= set(rows(await api.commands.run(syntax_grammars_show.with_args(all=True))))
        shown = [b for b in api.buffers.all() if b.name == BUFFER_NAME]
        assert len(shown) == 1 and shown[0].read_only
        python = next(g for g in inv.grammars if g.name == "python")
        assert (python.wanted, python.installed, python.origin) == (True, False, None)


@async_test
async def test_the_agent_tool_returns_the_inventory_as_json(grammar_root: Path) -> None:
    def setup(api: UserApi) -> None:
        enable(languages=["python"], install="never")(api)
        editing(api)  # so the agent-attach prompt can be answered

    async with core(setup) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        got = payload(await channel.call(AGENT_LIST, {"all": False}))
        inv: Inventory = grammars(api).inventory()
        assert (got["trust"], got["cache_dir"], got["pack_version"]) == (
            inv.trust, str(inv.cache_dir), inv.pack_version)
        assert [g["name"] for g in got["grammars"]] == ["python"]
        assert got["grammars"][0]["library_sha256"] is None and got["grammars"][0]["origin"] is None


# --- policy: nothing is installed unless allowed ------------------------------------------------


@pytest.mark.security
@async_test
async def test_never_installs_nothing_when_a_load_ends(grammar_root: Path) -> None:
    async with core(enable(languages=["python"], install="never")) as (api, _):
        assert logged(api, GrammarInstallStarted) == []
        assert not next(g for g in grammars(api).inventory().grammars if g.name == "python").installed


@pytest.mark.security
@async_test
async def test_ask_installs_nothing_when_the_user_says_no(grammar_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KELPYE_OFFLINE")  # asked, the user says no: nothing is fetched
    async with core(enable(languages=["python"], install="ask")) as (api, d):
        assert d is not None
        await prompted(api)
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        await d.press("C-g")
        assert client.prompt.active is None and logged(api, GrammarInstallStarted) == []
        assert "python" in (await api.commands.run(syntax_grammars_show)).split("declined", 1)[1]  # until the next load


@pytest.mark.security
@async_test
async def test_ask_with_no_client_installs_nothing(grammar_root: Path) -> None:
    async with core(enable(languages=["python"], install="ask"), attach=False) as (api, _):
        assert logged(api, GrammarInstallStarted) == []
        assert not next(g for g in grammars(api).inventory().grammars if g.name == "python").installed


@async_test
async def test_disabled_syntax_installs_nothing_when_a_load_ends(grammar_root: Path) -> None:
    async with core(enable(languages=["python"], install="auto", enabled=False)) as (api, _):
        assert logged(api, GrammarInstallStarted) == []
        assert not next(g for g in grammars(api).inventory().grammars if g.name == "python").installed


# --- KELPYE_OFFLINE (set for every test by tests/conftest.py) --------------------------------


@pytest.mark.security
@pytest.mark.parametrize("policy", ["auto", "ask"])
@async_test
async def test_offline_declines_installs_from_the_network_when_a_load_ends(grammar_root: Path, policy: str) -> None:
    async with core(enable(languages=["python"], install=policy)) as (api, _):
        client = api.active_client()
        assert client is not None and client.prompt.active is None  # nothing asked
        assert logged(api, GrammarInstallStarted) == []
        assert "python (KELPYE_OFFLINE is set)" in await api.commands.run(syntax_grammars_show)


@pytest.mark.security
@async_test
async def test_offline_refuses_the_command_from_the_network_but_not_from_a_local_release(
    grammar_root: Path, tmp_path: Path
) -> None:
    async with core(enable(install="never"), attach=False) as (api, _):
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert raised.value.kind == "network" and "KELPYE_OFFLINE is set" in raised.value.reason
        assert logged(api, GrammarInstallStarted) == []
    release = tmp_path / "release"
    async with core(enable(install="never", install_from=str(release)), attach=False) as (api, _):
        forged_release(release, grammars(api).inventory().pack_version)
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert raised.value.kind == "integrity"  # it ran, and refused the forged bundle


# --- installing ---------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_never_blocks_only_automatic_installs_and_the_command_still_installs(
    grammar_root: Path, tmp_path: Path
) -> None:
    release = tmp_path / "release"
    async with core(enable(languages=["python"], install="never", install_from=str(release)), attach=False) as (
        api, _):
        assert logged(api, GrammarInstallStarted) == []  # the load ended without installing
        forged_release(release, grammars(api).inventory().pack_version)
        with pytest.raises(GrammarError):  # the install ran, and verification refused the forged bundle
            await api.commands.run(syntax_grammars_install)
        [started] = logged(api, GrammarInstallStarted)
        assert (started.event.names, started.event.reason) == (("python",), "command")


@pytest.mark.security
@pytest.mark.parametrize(("names", "kind"), [(("../python",), "invalid-name"), (("Python",), "invalid-name"),
                                             (("not_a_grammar_xyz",), "unknown")])
@async_test
async def test_bad_names_fail_before_anything_happens(grammar_root: Path, names: tuple[str, ...], kind: str) -> None:
    async with core(enable(install="never"), attach=False) as (api, _):
        before = files_under(grammar_root)
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=names))
        assert raised.value.kind == kind
        assert logged(api, GrammarInstallStarted) == [] and files_under(grammar_root) == before


@pytest.mark.security
@async_test
async def test_a_forged_local_release_is_refused_and_leaves_the_cache_as_it_was(
    grammar_root: Path, tmp_path: Path
) -> None:
    release = tmp_path / "release"
    async with core(enable(install_from=str(release), install="never"), attach=False) as (api, _):
        forged_release(release, grammars(api).inventory().pack_version)
        before = files_under(grammar_root)
        with pytest.raises(GrammarError) as raised:
            await api.commands.run(syntax_grammars_install.with_args(names=("python",)))
        assert raised.value.kind == "integrity"
        [started] = logged(api, GrammarInstallStarted)
        [ended] = logged(api, GrammarInstallEnded)
        assert (started.event.names, started.event.source, started.event.trust, started.event.reason) == (
            ("python",), str(release), "embedded", "command")
        assert (ended.event.install, ended.event.installed, ended.event.failure, ended.event.trust) == (
            started.event.install, (), "integrity", "embedded")
        assert ended.cause is not None
        assert files_under(grammar_root) == before
        assert not next(g for g in grammars(api).inventory().grammars if g.name == "python").installed


@pytest.mark.security
@async_test
async def test_a_cache_others_can_write_is_refused(grammar_root: Path, tmp_path: Path) -> None:
    base = private(tmp_path / "cache")
    async with core(enable(cache_dir=str(base)), attach=False) as (api, _):
        cache = grammars(api).inventory().cache_dir
        cache.mkdir(parents=True, exist_ok=True)
        os.chmod(cache, 0o777)
        for run in (lambda: api.commands.run(syntax_grammars_show), lambda: api.commands.run(syntax_grammars_install.with_args(names=("python",)))):
            with pytest.raises(GrammarError) as raised:
                await run()
            assert raised.value.kind == "cache"
        assert logged(api, GrammarInstallStarted) == []


@pytest.mark.security
def test_a_cache_under_a_directory_everyone_can_write_is_refused_unless_it_is_sticky(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    base = private(shared / "cache")
    shared.chmod(0o777)
    with pytest.raises(GrammarError) as raised:
        _native.GrammarStore(str(base))
    assert raised.value.kind == "cache" and str(shared) in raised.value.reason and "chmod o-w" in raised.value.reason
    shared.chmod(0o1777)  # like /tmp: no one else can move what is yours
    _native.GrammarStore(str(base)).inventory()
    shared.chmod(0o700)


@pytest.mark.security
@async_test
async def test_no_grammar_loads_while_the_packs_unverified_directory_holds_a_library(
    grammar_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tree-sitter-language-pack loads a library from
    TREE_SITTER_LANGUAGE_PACK_LIBS_DIR before its verified cache, unchecked."""
    libs = private(tmp_path / "libs")
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_LIBS_DIR", str(libs))
    async with core(enable(languages=["python"], install="never"), attach=False) as (api, _):
        await api.commands.run(syntax_grammars_show)  # empty: nothing to refuse
        (libs / "libtree_sitter_python.so").write_bytes(b"planted")
        with pytest.raises(GrammarError) as listed:
            await api.commands.run(syntax_grammars_show)
        with pytest.raises(GrammarError) as loaded:
            grammars(api).loader.load("python")
        for raised in (listed, loaded):
            assert raised.value.kind == "integrity" and str(libs) in raised.value.reason
            assert "TREE_SITTER_LANGUAGE_PACK_LIBS_DIR" in raised.value.reason


# --- cleaning -----------------------------------------------------------------------------------


@async_test
async def test_clean_reports_what_it_removed_and_touches_nothing_else(grammar_root: Path, tmp_path: Path) -> None:
    base = private(tmp_path / "cache")
    keep = base / "keep.txt"
    keep.write_text("mine")
    async with core(enable(cache_dir=str(base)), attach=False) as (api, _):
        assert await api.commands.run(syntax_grammars_clean) == ()
        [cleaned] = logged(api, GrammarsCleaned)
        assert cleaned.event.removed == () and cleaned.event.cache_dir == grammars(api).inventory().cache_dir
        assert keep.read_text() == "mine"
