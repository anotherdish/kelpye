# Scope chain order and the core/plugin boundary

Two wishes shaped this: one predictable place to look up any configured behaviour, and a core small enough that pye's own features prove the plugin API is complete.

Settings, keymaps and Extension contributions resolve through one Scope chain: `view > buffer > workspace > host > user > default`. A View is more specific than its Buffer, and a Workspace sits under the Host its root lives on.

The core keeps only what Plugins build on: text storage, Buffers, undo, selections, Views and Layout, Hosts and Locations, Workspaces, Settings, Extensions, Commands and Middleware, Keymaps, the event bus, Decoration Layers, Prompt, the Client contract and the plugin loader. Everything else ships as bundled Plugins, from editing commands down to self-insert, through kill ring, Emacs keys, mode line, completion, isearch, describe commands, auto-revert and remote Hosts. If pye's own editing commands can't be written as a Plugin, the API is missing something.

Import rules, checked by import-linter, keep bundled Plugins on `pye.interfaces` and keep core-internal seams (writable text storage and undo, an event bus that can publish as anyone) out of their reach. The rules describe what is stable for third-party authors; they aren't a security boundary (ADR 0005). Clients aren't Plugins. They attach through the contract of ADR 0001, so the plugin API never exposes the core.

The user's own `init.py` is the exception. The intent was for the user's code to drive and replace any part of the editor, so it receives the core object and a `patch` helper whose changes reverse on reload and show up in describe commands. Core services are plain attributes looked up on each use, so replacing one takes effect everywhere, and registering a Command under an existing name redefines it. `init.py` already runs with the user's full authority, so no trust boundary moves. The cost is that config reaching into internals can break on any refactor.

Appearance stays in the core too. Faces are Settings resolved through the Scope chain, and Clients receive finished styles. Plugins reach the screen only through Decoration Layers, view decorators, Floating Views and Embeds, and a Prompt is built from those same parts. With no logic in the Client, a Client can be rewritten in another language without losing any control from Python.
