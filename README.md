# pye

## Connecting an agent

An LLM agent reaches a running pye through the MCP Bridge, `pye-core mcp`,
which needs the `mcp` extra (`pip install 'pye[mcp]'`). The agent host
starts it over stdio. pye asks you to approve the agent, and its tools
appear to the agent once you do.

Claude Code:

```sh
claude mcp add pye -- pye-core mcp
```

Other MCP hosts:

```json
{
  "mcpServers": {
    "pye": { "command": "pye-core", "args": ["mcp"] }
  }
}
```

Add `--socket PATH` to the arguments if the core doesn't serve at the
default socket. If you refuse the attach, or don't answer within two
minutes, the bridge exits; reconnect the server in the host to ask again.
