# mcp

The `mcp` command group resolves a project's **Model Context Protocol (MCP) endpoint** so an external agent can connect to it without a hand-pasted URL.

Every Machina project exposes an MCP server at its Client-API base (the `api` claim in the project token) plus a fixed path. `mcp url` derives that endpoint for you.

::: tip Wiring an external agent? Use `connect`
`mcp url` returns just the raw endpoint (URL, transport, auth header). To get a ready-to-register connection **with the auth token paired in** (and optionally a durable minted key), use [`machina connect`](/commands/connect) instead.
:::

## `url` — resolve the MCP endpoint

```text
machina mcp url [project_id] [--json] [--probe] [--timeout <s>]
```

| Arg / flag | Purpose |
|------------|---------|
| `project_id` | Project to resolve (defaults to the selected project). |
| `--json`, `-j` | Machine-readable output (schema `machina.mcp.connection/v1`). |
| `--probe` | Connect and verify readiness: MCP handshake → `tools/list` (all pages) → the harmless `health_check` tool. |
| `--timeout` | Probe timeout in seconds (default 15). |

```bash
machina mcp url                    # selected project, unverified
machina mcp url <project-id> --probe --json
```

### Transport resolution

The CLI only ever connects to the project's Client-API base (the project token's `api` claim — never another host):

1. **Streamable HTTP** at `<base>/mcp`.
2. **Legacy SSE** at `<base>/mcp/sse` — only when (1) answers `404`/`405` (the deployment has no streamable endpoint). Never after a `401`/`403`: an auth denial is reported, not silently downgraded.

Without `--probe` nothing is negotiated: the payload reports the streamable HTTP endpoint (`<base>/mcp`) with `"verified": false`. It used to report `<base>/mcp/sse`, but the public SSE routes were closed in the 2026-12 incident containment and `/mcp` is the path tenants expose. With `--probe`, `url`/`transport` are the ones the handshake actually succeeded on, plus the negotiated `protocol_version`, `server`, `tool_count` and `health_check`. An HTTP 200 or an open stream alone is never reported as ready.

Auth header: `X-Api-Token` (or `X-Session-Token`; `X-Project-Token` is **not** required). The probe refuses to connect without a credential.

Servers that enforce inbound auth (`MCP_REQUIRE_AUTH=1`) answer `tools/list` to a session token but refuse every tool call (`access_denied`). Connect an agent with a project API key: `machina connect <project> --mint`. Creating the key is admin-only; once `sportsclaw-<project>` exists, `--mint` reuses it for anyone who can read the project's keys.

### Errors

Failures exit `1` with a typed envelope — `{"schema", "error", "error_code", "hint", ...}`:

| `error_code` | Meaning |
|--------------|---------|
| `missing_credentials` | Not logged in / no API key. |
| `expired_credentials` | The server rejected the credential (401). |
| `wrong_project` | No project selected, or the project session can't be resolved. |
| `access_denied` | Valid credential without access to this project (403). |
| `endpoint_unavailable` | Connection refused, timeout, 5xx, or no MCP endpoint at all. |
| `incompatible_protocol` | The server's MCP reply isn't a compatible protocol (or lacks `health_check`). |
| `health_check_failed` | Server is up but the `health_check` read failed. |

Credentials never appear in output, errors or logs.

## `tools` — discover the project's capabilities

```text
machina mcp tools [project_id] [--search <q>] [--describe <name>] [--json] [--timeout <s>]
```

Read-only: connects with the same transport resolution and credentials as `url --probe`, walks the server's **full `tools/list` cursor pagination**, and never calls a tool.

| Flag | Purpose |
|------|---------|
| `--search`, `-s` | Case-insensitive match on tool name/title/description (applied after the full walk). |
| `--describe`, `-d` | One tool exactly as served: name, title, description, `inputSchema`, `outputSchema`, annotations. |
| `--json`, `-j` | Schema `machina.mcp.tools/v1`: `{project_id, url, transport, protocol_version, search, total, count, tools: [{name, title, summary, required}]}`; with `--describe`, `{..., tool: {...as served}}`. |

```bash
machina mcp tools --search skill
machina mcp tools --describe execute_skill --json
```

The compact list carries only what the server supplies (`required` is read from the tool's `inputSchema`); the CLI does not infer "executable" or prerequisite flags. An unknown `--describe` name fails with `error_code: tool_not_found`.

## Related

- [`connect`](/commands/connect) — resolve the endpoint **and** pair the auth token for an external agent (e.g. sportsclaw), with `--mint` for a durable dedicated key.
