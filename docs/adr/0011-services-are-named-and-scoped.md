# Plugins call each other through named Services resolved along the Scope chain

A Plugin often needs a typed answer from another Plugin. A call-graph Plugin asks the language-server Plugin who calls a symbol, and the MCP and notebook Plugins need the same from others. Commands return nothing useful, Events go one way, and importing another Plugin's module skips ownership and leaves stale objects after a reload. The wish was for a way to ask for a capability by contract, answered by whichever provider is closest to where the question is asked.

An owner provides a Service through its Registrar under a Service Key: a name plus the type the provider implements. A consumer looks the key up along a Scope path and gets the closest provider, the same way Settings and keymaps resolve. A language-server Extension attached to a Buffer answers for that Buffer, and a Plugin at user Scope is the fallback.

- **Keys match by name, not by class.** A consumer can declare its own Protocol and key without importing the provider, and keys still match after the provider reloads. The trade-off is that nothing checks at run time that the provider implements the type.
- **Lookup returns the provider itself, at each use.** A proxy that re-resolves on every call would never go stale, but it misleads `isinstance` and the reader. `Plugin.requires` remains the way to state a hard dependency and activation order.
- **A Service call is a plain call and runs as the caller.** Ownership, the Event `source` and a Labelled Owner's limits stay the caller's, so an Agent Session gains nothing by going through a trusted Plugin's Service.
- **A Labelled Owner can't provide a Service**, so an agent can't plant answers that other Plugins trust.

## Considered options

- **Exports per Plugin** (`api.plugin("lsp").exports`, as in VS Code): ties the consumer to one Plugin rather than a contract, and can't answer per Buffer.
- **Hook broadcast** (pluggy): built for calling every implementation, not for asking one provider. A `providers()` lookup could come later if a real case appears.
- **The Protocol class as the key**: stops matching when the provider's module reloads, and type checkers reject a Protocol where a concrete type is expected.

## Consequences

- Service calls bypass Command Middleware, where Access Levels are enforced (ADR 0009). State changes meant to be reachable by agents belong in Commands, and the MCP Plugin exposes Services to agents one at a time.
- Plugins share one process and could still import each other. Keeping to Services is a convention, not a boundary (ADR 0005).
