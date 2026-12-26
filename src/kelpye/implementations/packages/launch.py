"""``python launch.py <packages dir> <package> <bin> <node> [args...]``:
become the installed package's command.

Run as a script by ``Requirements.command``'s argv, with the standard
library only. It holds a shared lock on the tree's lease (store.py), in a
descriptor node inherits, so the tree stays until that process ends.
"""

import fcntl
import json
import os
import sys


def main() -> None:
    packages, name, bin, node, *args = sys.argv[1:]
    while True:
        with open(os.path.join(packages, "packages.json"), encoding="utf-8") as f:
            current = json.load(f)["packages"].get(name, {}).get("current")
        if current is None or bin not in current["bins"]:
            sys.exit(f"kelpye: {name} isn't installed")
        leases = os.path.join(packages, "leases")
        os.makedirs(leases, mode=0o700, exist_ok=True)
        lease = os.open(os.path.join(leases, current["digest"]), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lease, fcntl.LOCK_SH)
        tree = os.path.join(packages, "trees", current["digest"])
        with open(os.path.join(packages, "packages.json"), encoding="utf-8") as f:
            still = json.load(f)["packages"].get(name, {}).get("current")
        if still == current:
            break
        os.close(lease)  # replaced meanwhile, so it may be gone
    os.set_inheritable(lease, True)
    entry = os.path.join(tree, "node_modules", *name.split("/"), *current["bins"][bin].split("/"))
    os.execv(node, [node, entry, *args])


if __name__ == "__main__":
    main()
