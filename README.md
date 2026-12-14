# kelpye

## Connecting an agent

An LLM agent reaches a running kelpye through the MCP Bridge, `kelpye-core mcp`,
which needs the `mcp` extra (`pip install 'kelpye[mcp]'`). The agent host
starts it over stdio. kelpye asks you to approve the agent, and its tools
appear to the agent once you do.

Claude Code:

```sh
claude mcp add kelpye -- kelpye-core mcp
```

Other MCP hosts:

```json
{
  "mcpServers": {
    "kelpye": { "command": "kelpye-core", "args": ["mcp"] }
  }
}
```

Add `--socket PATH` to the arguments if the core doesn't serve at the
default socket. If you refuse the attach, or don't answer within two
minutes, the bridge exits; reconnect the server in the host to ask again.
