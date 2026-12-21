"""Saving and loading Walkthrough files through the Workspace's Host: a
file is ``<root>/.kelpye/walkthroughs/<name>.json`` and names
``./walkthrough.schema.json``, written beside it each time.
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileTooLarge
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.interfaces import SCHEMA_FILE, WALKTHROUGHS_DIR
from kelpye_core_plugins.annotations.interfaces.models import (
    MAX_FILE_BYTES,
    Walkthrough,
    WalkthroughFileError,
    load_walkthrough,
    walkthrough_schema,
)

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")
"""A saved Walkthrough's name, which also names its Origin (``walkthrough:<name>``)."""


def check_name(name: str) -> str:
    name = name.removesuffix(".json")
    if not NAME.fullmatch(name) or ".." in name:
        raise ValueError("a Walkthrough's name is 1-48 of A-Z a-z 0-9 . _ -, starting with a letter or digit")
    return name


def root_of(view: View) -> Location:
    workspace = view.buffer.containing_workspace
    if workspace is None:
        raise ValueError("this View's Buffer has no Workspace")
    return workspace.root


def schema_bytes() -> bytes:
    return (json.dumps(walkthrough_schema(), indent=2) + "\n").encode()


async def save(api: PluginApi, root: Location, name: str, walkthrough: Walkthrough) -> Location:
    """Write ``walkthrough`` as ``name`` under ``root`` and refresh the schema beside it."""
    name = check_name(name)
    host = await api.host(root.host)
    directory = root.path / WALKTHROUGHS_DIR
    with api.span("annotations.walkthrough.save"):
        await host.mkdir(directory, mode=0o755)
        await host.write(directory / f"{name}.json", walkthrough.dump(), expect=None)
        await host.write(directory / SCHEMA_FILE, schema_bytes(), expect=None)
    return Location(root.host, directory / f"{name}.json")


def location_of(view: View, text: str) -> Location:
    """A saved Walkthrough's name, or a path relative to the Workspace root or absolute."""
    if "/" not in text:
        return Location((root := root_of(view)).host, root.path / WALKTHROUGHS_DIR / f"{check_name(text)}.json")
    path = PurePosixPath(text)
    if ".." in path.parts:
        raise ValueError("paths may not contain '..'")
    if path.is_absolute():
        workspace = view.buffer.containing_workspace
        return Location(workspace.root.host if workspace is not None else view.buffer.directory.host, path)
    root = root_of(view)
    return Location(root.host, root.path / path)


async def load(api: PluginApi, location: Location) -> Walkthrough:
    """Raises WalkthroughFileError for a file that isn't a valid Walkthrough,
    and OSError when it can't be read."""
    host = await api.host(location.host)
    with api.span("annotations.walkthrough.load"):
        try:
            data, _ = await host.read(location.path, max_bytes=MAX_FILE_BYTES)
        except FileTooLarge:
            raise WalkthroughFileError(f"the file is larger than {MAX_FILE_BYTES} bytes") from None
        return load_walkthrough(data)


def origin_name(location: Location) -> str:
    """The name a replayed file's Origin goes by: its file name, made safe."""
    stem = re.sub(r"[^A-Za-z0-9._-]", "-", location.path.name.removesuffix(".json")).lstrip("._-")
    return stem[:48] or "file"
