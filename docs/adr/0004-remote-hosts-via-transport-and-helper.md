# Remote Hosts: a Host Protocol over a Transport, starting with system ssh and a stdlib Helper

Remote editing was meant to feel the same as local, with nothing to install on the remote and no separate, weaker code path. All file and process access, local included, goes through one Host interface, and a Location is a `(host, path)` pair so remote and local paths can't be confused. A remote Host is a Host Protocol over a Transport, chosen per Host.

The first pairing is the system `ssh` binary with a small Helper: one standard-library Python file sent at connect time, pinned by hash to pye's version, speaking JSON-RPC over stdio. System ssh was preferred to asyncssh (EPL/GPL) and paramiko (LGPL, synchronous) because it brings the user's real ssh config, agent, known hosts and hardware keys, with no new crypto dependencies. JSON was preferred to protobuf so the remote needs no extra runtime.

## Considered options

- **TRAMP-style shell commands with parsed output**: shell dialects differ, binary data needs encoding, file watching is weak, and paths end up inside shell strings.

## Consequences

- The remote needs `python3`; without it, connecting fails with a clear error. An agentless shell protocol could come later as a fallback.
- Host-key checking stays on, paths travel only as protocol fields, and Helper messages are size-capped and validated.
- Remote processes don't survive a disconnect for now. A fresh Helper starts on reconnect.
- Each save first checks the file's mtime, size and hash, so a change made elsewhere is never silently overwritten.
