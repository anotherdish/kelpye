# Headless core, with Clients attached through a protobuf message stream

The core has no UI. Clients attach through a single two-way stream, `Attach(stream ClientMsg) ↔ stream ServerMsg`, defined in `proto/pye/v1/`. The core pushes immutable Frames. A Frame is a complete snapshot: a table of resolved styles, and for every View, Floating View and the Echo Area, its screen rectangle and its visible lines as styled text. The core computes all geometry and resolves all Faces, so a Client only draws and holds no editor logic. Clients send input events whose `KeyEvent` format is our own. We use plain protobuf messages with varint length prefixes over stdio or a user-only (`0600`) Unix socket in `$XDG_RUNTIME_DIR`, plus a transport that passes message objects through in-process queues for tests. We don't use an RPC framework.

This keeps a GUI, a remote core (`ssh host pye-core --stdio`) and agent Clients possible without changing the core. Closing the UI doesn't lose Buffers, which gives Emacs-daemon behaviour for free.

## Considered Options

- **grpc.aio**: has no in-process mode, and brings HTTP/2, deadlines and metadata that a single long-lived duplex session doesn't use. The `.proto` still declares a gRPC `service`, so adding it later doesn't change any messages.
- **connectrpc and grpclib + betterproto2**: pre-1.0 or thinly maintained as of 2026-12.
- **Frames as grids of styled cells**: rejected because agents couldn't read the state. Frames keep each View's lines as text.
- **Frames that name prompts, candidates, Layout trees and Faces, drawn natively by each Client**: rejected because how they look would then be decided in the Client, out of reach of Python, and every new Client would have to reimplement it.

## Consequences

- The framing layer must enforce a hard maximum frame size and a `Hello`/`Welcome` version handshake.
- Protobuf types are used only at the boundary. They are converted from core dataclasses, and a Frame is never changed after it's sent.
- Frames replace each other, so only the latest queued one counts. Input events are queued in order.
- A network-facing transport would need authentication and TLS first. The MVP has no TCP listener.
- Text sent to a Client can come from untrusted files, file names and remote hosts. Every string in every outgoing message is made safe in one place, where it leaves the core: control characters become caret notation (`^[`), lone surrogates become U+FFFD, and bidirectional-override and zero-width characters are shown as `<U+202E>` so code can't be displayed differently from what it is. Clipboard text is the one exception, and Clients must pass it to the terminal encoded.
- The core keeps its own messages under the size limit by sending only visible columns and truncating if needed, so a Client never has to drop a session over a large Frame.
