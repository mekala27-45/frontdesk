# TypeScript Model Context Protocol client

This example launches the frontdesk demo server over standard input and output, lists tools, resources, resource templates, and prompts, reads the clinic catalog, renders the booking prompt, checks availability, books the first slot after demo confirmation, replays the same idempotency key, then lists bookings.

```sh
npm ci
npm run typecheck
npm run demo
```

The default command is `uv run python -m scripts.mcp_stdio_demo` from the repository root. Set `FRONTDESK_MCP_COMMAND` and `FRONTDESK_MCP_ARGS_JSON` to launch the Postgres-backed `frontdesk-mcp` server instead. Principal environment variables pass through only when set in the client process environment. The demo script sets `FRONTDESK_MCP_DEMO_CONFIRM=1` so the example client accepts elicitation for fictional data. Without that flag, the example declines every write confirmation.
