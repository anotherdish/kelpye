"""The pure helpers behind ``config-reload`` (implementations/core/reload.py)."""

from __future__ import annotations

import os
import types
from pathlib import Path

from kelpye.implementations.core.reload import (
    EXTENSION_SUFFIXES,
    Fingerprints,
    InitReport,
    ModuleSnapshot,
    PurgeRule,
    changed_files,
    matching_files,
    sha256_files,
    survivors,
    weak_refs,
)


def module(name: str, file: str | None = None) -> types.ModuleType:
    m = types.ModuleType(name)
    if file is not None:
        m.__file__ = file
    return m


CONFIG = Path("/home/u/.config/kelpye")
RULE = PurgeRule(frozenset({"plug", "kelpye"}), CONFIG)


def test_purge_rule_takes_plugin_packages_and_config_modules_only() -> None:
    assert RULE.matches("plug", module("plug"))
    assert RULE.matches("plug.sub.deep", module("plug.sub.deep", "/site/plug/sub/deep.py"))
    assert RULE.matches("mine", module("mine", f"{CONFIG}/mine.py"))
    assert not RULE.matches("plugin", module("plugin", "/site/plugin.py"))  # a prefix isn't the package
    assert not RULE.matches("other", module("other", "/home/u/.config/kelpye-other/x.py"))
    # Never kelpye itself, even as a Plugin package, the standard library or __main__.
    assert not RULE.matches("kelpye", module("kelpye", "/site/kelpye/__init__.py"))
    assert not RULE.matches("kelpye.interfaces", module("kelpye.interfaces"))
    assert not RULE.matches("json", module("json", f"{CONFIG}/json.py"))
    assert not RULE.matches("__main__", module("__main__", f"{CONFIG}/run.py"))


def test_snapshot_purges_and_restores_with_parent_attributes() -> None:
    parent = module("plug", "/site/plug/__init__.py")
    child = module("plug.sub", "/site/plug/sub.py")
    parent.sub = child  # type: ignore[attr-defined]
    ext = module("plug._fast", f"/site/plug/_fast{EXTENSION_SUFFIXES[0]}")
    keep = module("json")
    modules: dict[str, types.ModuleType | None] = {"plug": parent, "plug.sub": child, "plug._fast": ext, "json": keep}

    snapshot = ModuleSnapshot.take(RULE, modules)
    assert snapshot.not_reloaded == ("plug._fast",)
    snapshot.purge()
    assert set(modules) == {"plug._fast", "json"}  # extensions can't be imported twice

    new_parent = module("plug", "/site/plug/__init__.py")
    modules["plug"] = new_parent
    modules["plug.extra"] = module("plug.extra", "/site/plug/extra.py")
    new_parent.sub = module("plug.sub")  # type: ignore[attr-defined]
    snapshot.restore()
    assert modules == {"plug": parent, "plug.sub": child, "plug._fast": ext, "json": keep}
    assert parent.sub is child  # type: ignore[attr-defined]


def test_changed_files_compares_what_both_loads_read(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_text("1")
    b.write_text("1")
    before = sha256_files([a, b, tmp_path / "missing.py"])
    assert set(before) == {a, b}
    b.write_text("22")
    after = sha256_files([b, tmp_path / "new.py"])
    assert changed_files(before, after) == (b,)


def test_matching_files_skips_extensions_and_fileless_modules() -> None:
    modules = {
        "plug": module("plug"),
        "plug.a": module("plug.a", "/site/plug/a.py"),
        "plug._f": module("plug._f", f"/site/plug/_f{EXTENSION_SUFFIXES[0]}"),
        "lib": module("lib", "/site/lib.py"),
    }
    assert matching_files(RULE, modules) == [Path("/site/plug/a.py")]


def test_fingerprints_report_changed_library_files_not_touched_ones(tmp_path: Path) -> None:
    lib, touched, plug = tmp_path / "lib.py", tmp_path / "touched.py", tmp_path / "plug.py"
    for p in (lib, touched, plug):
        p.write_text("x = 1\n")
    modules = {
        "lib": module("lib", str(lib)),
        "touched": module("touched", str(touched)),
        "plug": module("plug", str(plug)),
        "json": module("json", str(lib)),
    }
    prints = Fingerprints()
    prints.track(RULE, modules)
    assert prints.stale() == ()  # the first check takes each file's hash

    lib.write_text("x = 22\n")
    st = touched.stat()
    os.utime(touched, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    plug.write_text("x = 333\n")  # a Plugin's file: reloaded, not tracked
    assert prints.stale() == (lib,)


def test_survivors_names_what_is_still_alive() -> None:
    kept = module("kept")

    class Gone:
        pass

    refs = weak_refs([kept, Gone])
    del Gone
    assert survivors(refs) == ("module kept",)


def test_report_renders_every_section() -> None:
    report = InitReport(
        "reload",
        "rolled back",
        plugins=("p",),
        asked_by="user:agent",
        approved_by="user",
        changed=(Path("/c/init.py"),),
        error="Traceback\nValueError: x\n",
        leaks=("module m",),
        restart=(Path("/site/lib.py"),),
        not_reloaded=("p._fast",),
    )
    text = report.render()
    assert not report.ok
    for part in (
        "kelpye reload: failed; rolled back",
        "Asked by user:agent, approved by user",
        "Plugins enabled: p",
        "/c/init.py",
        "ValueError: x",
        "run config-reload",
        "may be harmless",
        "module m",
        "/site/lib.py",
        "p._fast",
    ):
        assert part in text, part
    ok = InitReport("startup", "ok").render()
    assert "Error" not in ok and "Asked by" not in ok and "Plugins enabled: none" in ok
