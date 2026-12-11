# Agent access: Access Levels, a few fixed invariants, and attribution

The owner wanted agents to be genuinely capable in pye: drawing interactive Pages, running Commands, driving a browser and, when allowed, running code. Anything an LLM reads can carry a prompt injection, including the files and pages open in the editor, so the question was how to stay safe without fencing agents into uselessness. An earlier design allowed only declarative tools in four fixed tiers, with no code, questions or interactive drawing. It held up against a hostile LLM but ruled out most of what was wanted, and this decision replaces it.

The balance chosen rests on three things: a short list of invariants no agent can cross, actions that are attributed and undoable, and a per-session Access Level the user picks. An LLM connects through an MCP server built as a Plugin.

## Invariants

At every Access Level, an Agent Session:

- can't change its own Access Level or Grants, write Settings, trust a Workspace, enable a Plugin or edit `init.py`. Below `full` no tool exists for these; at `full` the code it runs could reach them, which is why `full` is never a default.
- can't pass for the editor. It is a Labelled Owner: its label is drawn on everything it shows, it can't take focus, and it can't open a secret Prompt.
- can't send keys as the user, read the clipboard, or touch the user's Browser or its profile.
- renders Pages with no network access.
- is reachable through no TCP listener and no browser debugging port.
- is the `source` of everything it does, so one user action stops it and removes everything it made.

## Access Levels

- **observe**: read open Buffers, Selections, visible lines, describe output and recent Events; draw Images, Pages, Decorations and messages.
- **assist** (the default): also scripted Pages, edits as one undoable Edit Group per call without saving, unattended Command runs, questions to the user in a labelled View, and the Agent Browser on allowed origins.
- **full**: also saving, running Python in the core, starting processes on a Host, and the Agent Browser on any origin.

The user is asked only when a session wants a higher level or a new origin, and the answer can be remembered as a Grant for that agent in that Workspace. Workspace config can't touch these Settings. An optional Setting, off by default, lets an `assist` session ask to run one piece of code, shown for approval. Prompting on every call was avoided on purpose, since it trains people to approve without reading; undo and not saving carry that weight instead.

## Reaching the agent

A `pye mcp` bridge on stdio attaches to the core's user-only socket, and one bridge connection is one Agent Session. A model reliably sees only its own tool results, so anything that happens later (a message or click from its Page, a Takeover) lands in the session's Inbox, read with a long-polling tool. Every tool result reports how many entries are waiting. An agent's Page uses the same sandbox as a Plugin's (ADR 0010), with its message channel leading only to the Inbox.

## The Agent Browser

Agents browse with a separate automated browser on the core's machine, driven by Playwright over a pipe with its own profile, which the user watches through a Screencast Embed. In a Takeover the agent pauses and the user's input goes to that browser; handing back leaves an Inbox entry. Navigation runs freely to loopback, Tunnels and the Workspace's allowed origins, and asks once per session for anything else.

## Considered options

- **Declarative tools in fixed tiers**: the previous design, too restrictive for the intended use.
- **A prompt on every tool call**: teaches click-through.
- **Agents as ordinary Clients on the frame stream**: they could read Frames and send keys but not draw, and their keys would look like the user's.
- **A network transport for MCP**: needs a listener, authorization and rebinding defences, and nothing needs it until an agent runs on a different machine from the bridge.
- **Driving the Browser Embed over the Chrome DevTools Protocol**: QtWebEngine's debugging port covers the whole Client process, exposing the user's logged-in profile and every Page to any local process.
- **pye's own automation tools on the Browser Embed**: a lower-fidelity rebuild of Playwright.

## Consequences

- Data can still leak at `assist`: a session that reads private code and untrusted content could put that code into a form on an allowed origin. Sensitive Workspaces suit `observe`.
- Approving one injected piece of code, or granting `full`, gives control of every connected Host.
- A login made during a Takeover lands in the Agent Browser's profile and so belongs to the agent. The user is warned when a Takeover starts.
- The Agent Browser needs Chromium on the core's machine, remote cores included.
- Grants can outlive intent, so they expire and a describe command lists them.
- Command Middleware checks each run's `source` (ADR 0003), so levels apply on every route into a Command, not only through MCP tools.
