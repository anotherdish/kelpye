# Plugins and scoped Extensions replace major and minor modes

Emacs's modes mix several unrelated mechanisms, and their combined behaviour depends on the order hooks happen to run in. The wish was for a direct answer to "why is this key bound here?". That led to Plugins, loaded once, that register Commands, Settings, Event types and Extension classes, and to Extension instances attached to a Scope by Activation Rules. An attached instance contributes keymaps, Subscriptions, Decoration Layers and Setting values. A narrower Scope can replace or reconfigure it, and detaching it removes everything it added. The answer to the question becomes: an instance, at a Scope, attached by a rule.

## Consequences

- Language behaviour, such as highlighting and indentation, attaches at buffer Scope. Presentation, such as a review keymap, attaches at view Scope.
- Workspace config can only supply constructor arguments for registered Extension classes, never code (ADR 0005).
