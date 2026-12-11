# Agent access is declarative, tiered and labelled

An LLM will drive pye through an MCP server, built as a Plugin after the MVP. Whatever an LLM reads can carry a prompt injection, including the files open in the editor, so the server must stay safe when the LLM is acting against the user. It therefore exposes only declarative tools, in four tiers the user enables separately:

1. **Read** (on by default): open Buffers, Selections, visible lines, describe output, recent Events. Only Buffers the user has opened; no arbitrary paths.
2. **Draw** (on by default): panels as Floating Views, Decorations, Echo Area messages.
3. **Edit** (asked once per session): edits to a Buffer, one undoable Edit Group per call. Never saves.
4. **Act** (off; empty allowlist): running Commands named on an allowlist, checked by Command Middleware against the run's `source`.

There is no tool that runs Python, spawns a process, reaches a Host directly, writes Settings, trusts a Workspace, enables a Plugin, reads the clipboard or opens a secret Prompt. The Settings that configure the tiers are closed to Workspace config.

The core supplies three things for this, none specific to MCP:

- **Sub-owners** (`Registrar.child`). Each agent session is its own owner, so its Views, Buffers, edits, Events and Command runs are attributed to it and one call removes them all.
- **Labelled Owners.** The core draws a label, in a face nothing else can use, on every View such an owner opens. A Labelled Owner can't take focus or prompt, so an LLM can't draw a convincing "Trust this workspace?" box or collect a password.
- **Unattended Command runs.** A Command that would ask the user for something fails instead.

The server listens on its own user-only Unix socket with a stdio bridge for LLM clients. There is no TCP listener.

## Considered options

- **A "run this Python" tool.** It would make every feature available at once, and it would turn any prompt injection into code execution on every connected Host. Rejected.
- **Agents as ordinary Clients on the frame stream.** A Client can read Frames and send keys, but can't draw, and its keys would be indistinguishable from the user's. Rejected.
