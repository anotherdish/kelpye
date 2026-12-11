# Scope chain order and the core/plugin boundary

Settings, keymaps and Extension contributions are looked up through one Scope chain: `view > buffer > workspace > host > user > default`. A View is more specific than the Buffer it shows. A Workspace sits under the Host its root is on.

The core holds only the models and services that Plugins build on: text storage, Buffer, Undo Tree, Selection Set, View, Layout, Host and Location (with the local Host), Workspace, Settings, Extensions and Activation Rules, Commands and Command Middleware, Keymaps, the event bus, Decoration Layers, Prompt, the Client contract and the plugin loader. Everything else is a bundled Plugin: editing commands (including self-insert, which is the editing Keymap's default for printable keys), kill ring, Emacs keys, mode line (through the code-only `ui.mode_line` Setting), completion, isearch, describe commands, auto-revert, and remote Hosts. If pye's own editing commands can't be written as a Plugin, the API is missing something.

Clients, including the Textual TUI, aren't Plugins. They're launchers that attach to the core through `Core.attach`, the same contract as ADR 0001, so the plugin API never exposes `Core`.

Imports are checked by import-linter:
- `pye.plugins` may import only `pye.interfaces`, which is grouped into `text`, `ui`, `hosts`, `config` and `runtime`, plus `core_settings`.
- Core-internal seams, such as the text storage you can edit, the undo history you can write, and the event bus that can publish as any source, live in `pye.implementations.core.interfaces`, outside what Plugins may import.

These rules lint the bundled Plugins and tell third-party authors what is stable. They aren't a security boundary: an enabled Plugin is trusted Python and could reach anything (ADR 0005).

The user's own `init.py` (the `user` Plugin) is exempt from the import rule, because the goal is that the user's code can drive every part of the editor. It receives the core object itself and a `patch` helper whose changes are undone on reload and listed by describe commands. To make that work, the core keeps its services as plain attributes of one object and looks them up each time it uses them, so replacing one takes effect everywhere. Registering a Command under an existing name replaces it, which is how a built-in Command is redefined. `init.py` already runs with the user's full authority, so this adds no trust boundary. The cost is that core internals carry no stability promise, and config that reaches into them can break on any refactor.

How things look is also decided in the core. Each Face is a Setting resolved through the Scope chain, and the core sends Clients finished styles. Plugins reach the screen through Decoration Layers and view decorators (styled ranges, Virtual Text, gutter marks) and through Floating Views. A Prompt is built from the same parts: its input is a View in the Echo Area, and a Plugin draws its candidates. Clients contain no logic to script, so a Client can be rewritten in another language without losing any control from Python.
