# Headless core, with Clients attached through a protobuf message stream

The editor was wanted without any UI in its core, so that closing a window never loses work, a core on a remote machine stays possible, and Clients are interchangeable. The idea was for the core to decide everything visible (geometry, styles, what each View shows) and push complete, immutable Frames, leaving a Client only to draw and send input. Agents and tests were meant to read those same Frames, so each View's lines stay as styled text rather than pixels or cells.

For the wire, plain protobuf messages on a single two-way stream felt like the right weight: one long-lived session over stdio or a user-only Unix socket, and over in-process queues in tests. The first Client is the desktop application of ADR 0010.

## Considered options

- **gRPC (grpc.aio)**: no in-process mode, and HTTP/2, deadlines and metadata go unused by one duplex session. The schema still declares a service, so moving to it later leaves the messages untouched.
- **connectrpc, grpclib + betterproto2**: pre-1.0 or thinly maintained as of 2026-12.
- **Frames as grids of styled cells**: agents couldn't read them.
- **Frames that describe prompts, candidates and layout for each Client to draw natively**: appearance would move out of Python's reach, and every new Client would reimplement it.

## Consequences

- Size limits and a version handshake sit at the framing layer. The core trims its own Frames to visible columns, so a large Buffer never ends a session.
- A Frame replaces the one before it, so only the latest queued Frame matters, while input stays strictly ordered.
- Text on screen can come from untrusted files, file names and remote hosts. The wish was that nothing could display as something other than what it is, so control, bidirectional-override and zero-width characters are made visible at the one place strings leave the core. Clipboard text is the exception.
- There is no TCP listener. A network transport would bring authentication and TLS with it.
