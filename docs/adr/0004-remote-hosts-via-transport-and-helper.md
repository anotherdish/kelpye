# Remote Hosts: a Host Protocol over a Transport, starting with system ssh and a stdlib Helper

All file and process access, including local access, goes through the `Host` interface. A Location is a typed `(host, path)` pair, so remote paths can't be mistaken for local ones. A remote Host is `HostProtocol(Transport)`, chosen per Host in config.

The MVP pairs the system `ssh` binary with a Helper. ssh runs with ControlMaster, and its password prompts go to the Prompt through `SSH_ASKPASS`. The Helper is a single Python file that uses only the standard library; it's sent at connect time with `python3 -c`, pinned by hash to pye's version, and needs nothing installed. The Helper speaks JSON-RPC with Content-Length framing over stdio.

We rejected the TRAMP approach of running shell commands and parsing their output as the main protocol. Shell dialects differ between hosts, binary data needs extra encoding, watching files is weak, and paths get pasted into shell strings. We chose the system `ssh` over asyncssh (EPL/GPL) and paramiko (LGPL, synchronous) because it uses the user's real `~/.ssh/config`, agent, known_hosts and hardware keys, and adds no crypto dependencies. The Helper uses JSON rather than protobuf because a protobuf runtime would have to be installed on every remote.

## Consequences

- The remote needs `python3`. If it's missing, connecting fails with a clear error. An agentless shell Host Protocol can be added later as a fallback.
- Host-key checking is never disabled. Paths and arguments travel only as protocol fields, never inside shell strings. Messages from the Helper are size-capped and validated.
- When the connection drops, a fresh Helper is started on reconnect. Remote processes don't survive a disconnect in the MVP.
- Every save checks the file's mtime, size and hash first, so pye never silently overwrites a change made elsewhere.
