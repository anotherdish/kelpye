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

Ordering was meant to follow from one rule rather than a list of priorities: the core sends everything in the order it was queued, except that a newer Frame takes the place of one not yet sent. Asset chunks, Screencast pictures and Tunnel bytes travel in a second queue behind that one, so bulk data never holds up a Frame.

A Client creates an instance the first time a Frame places it and fetches its assets then. Scrolling it out of sight only hides it, and a hidden Page is frozen so it costs no CPU. The core ends an instance as soon as nothing places it any more.

## Input

Keys go to the core first, so Keymaps resolve in one place and C-g always works. A Page, Browser or Screencast gets keys only in Pass-through, which the user enters by Command, and even then the Client checks each key against an escape set from the core, C-g included. Pointer input over web content goes straight to the engine, with presses reported so the View gains focus.

A Page the user has entered could draw something that looks like the editor and wait for a password. So the core draws a row on the View for as long as Pass-through lasts, outside the Embed, and the Client honours C-g whatever escape set it was given. A Client also sends its inputs ahead of anything a Page has queued, so a Page flooding its channel can't delay a key.

## Pages and the Browser

The intent was for a Page to be a safe place to show untrusted or agent-made content. It has no network access and loads only its own assets from the core. Each instance gets a random origin in a profile that keeps nothing. It can't navigate, open windows, download, request permissions or show dialogs, and clicked links go to its owner. Its messages are untrusted data for the owner's handler only, unable to run Commands, send keys, take focus or open a Prompt. Untrusted data reaches a Page as a JSON asset or message, never written into its HTML or script.

Any script in a Page can post a message or click a link, so neither counts as the user's consent; an owner that needs a decision asks for it outside the Page. For the same reason a labelled owner's label was wanted on screen whenever any part of its Embed is: on a block between lines it stays at the top of the visible part, and the gutter beside the block is marked.

Limits are checked on both sides. The core doesn't trust a Client's reports, and a Client checks asset sizes and paths itself and ends a Page that uses too much memory or queues too many messages, since a core may later run on another machine.

The Browser is the user's own. Its persistent profile is out of reach of Plugin channels and agents. The core draws its address, certificate state and profile name outside the page so a site can't fake them. Downloads ask first and never open themselves, and permissions such as camera and location stay denied until allowed per origin. Its traffic leaves from the Client's machine, and servers on a remote Host are reached through a Tunnel.

## Considered options

- **The Client owning text layout** with proportional fonts: wrapping and hit-testing would depend on metrics the core can't see.
- **Plugins showing native Qt widgets**: a second plugin system running in the Client, broken for a remote core and unreadable by agents.
- **Tauri or Electron**: permissively licensed, but the editor's own UI would share a web engine with untrusted HTML.
- **The GUI inside the core's process**: a web engine or GPU crash would take unsaved Buffers with it, and Qt's loop would share a thread with asyncio.
- **Images with pointer events routed to the figure's code** as the only interactive option: every plotting library's controls would need rewriting, while a Page with a channel handles matplotlib's web backend and client-side libraries alike.
- **Pages in a Client child process of their own**, so engine-wide switches such as a dead proxy could cut Pages off without touching the Browser: their web views would have to be drawn into the Client's window from another process, which on Wayland means shipping pixels and input across much like a Screencast. Pages stay in the Client's process unless the sandbox tests below show that "no route out" can't be met there.
- **Embed payloads inside Frames**: Frames are frequent and replace each other.
- **Sending lifecycle messages ahead of Frames by priority**: a close could overtake an older Frame that still placed the Embed, and a reload could overtake a message meant for the page before it.
- **Asset requests by offset and length, with a cap on how many are outstanding**: flow control the core can do in its own bulk queue.
- **One Embed handle and handler for every kind**: most methods applied to one kind and raised for the rest, so each kind has its own.

## Consequences

- PySide6 and QtWebEngine are LGPL, and only the Client package imports them.
- Text is a monospace grid with rich panels. Proportional text would reopen the question of who owns geometry.
- Terminal-specific parts of the Client contract go away. Every Embed keeps a text alternative, so a terminal Client can return later.
- Reserved rows make a View's scroll position a line plus a row offset.
- Each live Page or Browser costs a web engine process, so the number shown at once is capped and the rest fall back to text.
- Tunnels need the Host interface to open a byte stream to a TCP port.
- A few sandbox properties can't be taken on faith from the web engine's documentation, so automated tests cover them before any Page runs scripts: no route out (WebRTC and DNS prefetch included, since the engine has no per-page switch that turns WebRTC off), the content-security header enforced on pye's own scheme, no keys reaching a page outside Pass-through, isolated storage between instances, and Floating Views drawn above web views.
