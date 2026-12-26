"""A fake npm registry: ``npm`` and ``node`` programs in a directory for PATH,
so tests drive the real commands without a network.

``npm`` answers the two commands the core runs (resolving to a lockfile, and
``ci``) from ``registry.json``, and appends each call's arguments and
environment to ``calls.jsonl``. ``node`` prints the installed file it is given
and its arguments, or with ``hold`` waits until its stdin closes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_NPM = """#!{python} -I
import json, os, sys, time
from pathlib import Path
home = Path({home!r})
with open(home / "calls.jsonl", "a") as f:
    f.write(json.dumps({{"args": sys.argv[1:], "env": dict(os.environ)}}) + "\\n")
while (home / "blocked").exists():
    time.sleep(0.01)
if (home / "down").exists():
    sys.exit("npm error network")
registry = json.loads((home / "registry.json").read_text())
if sys.argv[1] == "ci":
    if (home / "broken").exists():
        sys.exit("npm error EINTEGRITY")
    lock = json.loads(Path("package-lock.json").read_text())
    for path, entry in lock["packages"].items():
        if path:
            Path(path).mkdir(parents=True, exist_ok=True)
            for file in entry.get("bin", {{}}).values():
                (Path(path) / file).write_text(entry["version"])
else:
    before = next((a.partition("=")[2] for a in sys.argv if a.startswith("--before=")), None)
    name = sys.argv[-1].removesuffix("@latest")
    found = [v for v in registry.get(name, []) if before is None or v["published"] <= before]
    if not found:
        sys.exit("npm error E404")
    new = found[-1]
    root = {{"name": "kelpye-package", "version": "0.0.0", "dependencies": {{name: new["version"]}}}}
    Path("package.json").write_text(json.dumps(root))
    Path("package-lock.json").write_text(json.dumps({{
        "name": "kelpye-package", "version": "0.0.0", "lockfileVersion": 3, "requires": True,
        "packages": {{"": root, **new["packages"]}}}}))
"""

_NODE = """#!{python} -I
import sys
from pathlib import Path
print(Path(sys.argv[1]).read_text(), *sys.argv[2:], flush=True)
if "hold" in sys.argv[2:]:
    sys.stdin.read()
"""


class FakeNpm:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.bin = home / "bin"
        self.bin.mkdir(parents=True)
        self._registry: dict[str, list[dict[str, Any]]] = {}
        self._save()
        for name, source in (("npm", _NPM), ("node", _NODE)):
            program = self.bin / name
            program.write_text(source.format(python=sys.executable, home=str(home)))
            program.chmod(0o755)

    def _save(self) -> None:
        (self.home / "registry.json").write_text(json.dumps(self._registry))

    def publish(self, name: str, version: str, *, published: str = "2020-01-01T00:00:00.000Z",
                **entry: Any) -> None:
        """Make ``version`` the latest of ``name``; ``entry`` overrides its lockfile fields."""
        short = name.rpartition("/")[2]
        packages = {f"node_modules/{name}": {
            "version": version,
            "resolved": f"https://registry.npmjs.org/{name}/-/{short}-{version}.tgz",
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(f"{name}@{version}".encode()).digest()).decode(),
            "bin": {"tool": "cli.js"}, **entry}}
        self._registry.setdefault(name, []).append({"version": version, "published": published, "packages": packages})
        self._save()

    def switch(self, name: str, on: bool = True) -> None:
        """``down``: every call fails; ``broken``: installs fail; ``blocked``: calls wait."""
        path = self.home / name
        path.touch() if on else path.unlink(missing_ok=True)

    def calls(self) -> list[dict[str, Any]]:
        log = self.home / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def installs(self) -> int:
        return sum(c["args"][0] == "ci" for c in self.calls())
