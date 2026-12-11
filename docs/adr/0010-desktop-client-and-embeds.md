# A desktop Client in its own process, with Embeds for rich content

The owner wanted pye to show more than text: plots, images, interactive HTML and live web pages. That pointed to a desktop application rather than a terminal, so the first Client is built with PySide6 and QtWebEngine and runs as its own process on the stream of ADR 0001. There is no terminal Client for now.

The wish to keep Python in charge of everything visible still held. The core owns Layout and computes every rectangle, in Cells of the Client's base font, and still sends Buffer text as styled lines, so tests and agents keep reading the screen as text. Rich content arrives as Embeds: content the Client draws inside a rectangle the core assigns, each with a required text alternative.

## Embeds

- **Image**: a raster image, drawn without a web engine.
- **Page**: HTML and assets in a sandboxed web view. Scripts stay off unless the owner turns them on, which gives the Page one message channel to its owner.
- **Browser**: the live web, for the user's own browsing.
- **Screencast**: a live picture of something running elsewhere, such as the Agent Browser (ADR 0009), optionally taking the user's input.

An Embed covers a whole View, whose Buffer stays as its text form, or sits in rows a Decoration Layer reserves between lines. Each View gets its own instance and state. No Plugin code runs in the Client, and Plugins can't show native widgets.

Opening and closing an Embed are their own messages and are never dropped, so Frames stay droppable snapshots that only place Embeds. Assets are pulled by hash in chunks, so the size limit of ADR 0001 applies per chunk and a Frame never waits behind a large asset. Page messages are JSON, limited in size and rate.

## Input

Keys go to the core first, so Keymaps resolve in one place and C-g always works. A Page, Browser or Screencast gets keys only in Pass-through, which the user enters by Command, and even then the Client checks each key against an escape set from the core, C-g included. Pointer input over web content goes straight to the engine, with presses reported so the View gains focus.

## Pages and the Browser

The intent was for a Page to be a safe place to show untrusted or agent-made content. It has no network access and loads only its own assets from the core. Each instance gets a random origin in a profile that keeps nothing. It can't navigate, open windows, download, request permissions or show dialogs, and clicked links go to its owner. Its messages are untrusted data for the owner's handler only, unable to run Commands, send keys, take focus or open a Prompt. Untrusted data reaches a Page as a JSON asset or message, never written into its HTML or script.

The Browser is the user's own. Its persistent profile is out of reach of Plugin channels and agents. The core draws its address, certificate state and profile name outside the page so a site can't fake them. Downloads ask first and never open themselves, and permissions such as camera and location stay denied until allowed per origin. Its traffic leaves from the Client's machine, and servers on a remote Host are reached through a Tunnel.

## Considered options

- **The Client owning text layout** with proportional fonts: wrapping and hit-testing would depend on metrics the core can't see.
- **Plugins showing native Qt widgets**: a second plugin system running in the Client, broken for a remote core and unreadable by agents.
- **Tauri or Electron**: permissively licensed, but the editor's own UI would share a web engine with untrusted HTML.
- **The GUI inside the core's process**: a web engine or GPU crash would take unsaved Buffers with it, and Qt's loop would share a thread with asyncio.
- **Images with pointer events routed to the figure's code** as the only interactive option: every plotting library's controls would need rewriting, while a Page with a channel handles matplotlib's web backend and client-side libraries alike.
- **Embed payloads inside Frames**: Frames are frequent and replace each other.

## Consequences

- PySide6 and QtWebEngine are LGPL, and only the Client package imports them.
- Text is a monospace grid with rich panels. Proportional text would reopen the question of who owns geometry.
- Terminal-specific parts of the Client contract go away. Every Embed keeps a text alternative, so a terminal Client can return later.
- Reserved rows make a View's scroll position a line plus a row offset.
- Each live Page or Browser costs a web engine process, so the number shown at once is capped and the rest fall back to text.
- Tunnels need the Host interface to open a byte stream to a TCP port.
- A few sandbox properties can't be taken on faith from the web engine's documentation, so automated tests cover them before any Page runs scripts: no route out (WebRTC and DNS prefetch included), the content-security header enforced on pye's own scheme, no keys reaching a page outside Pass-through, isolated storage between instances, and Floating Views drawn above web views.
