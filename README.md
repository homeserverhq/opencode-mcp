# OpenCode MCP Multitenant Proxy Server

This repository contains a Model Context Protocol (MCP) server that acts
as a secure proxy between an AI Assistant and the OpenCode backend API,
forwarding credentials per request. It exposes **13 MCP tools** covering
**4 resource domains** with asynchronous prompting, session management,
message retrieval, and permission handling.

## ✨ Features

- **🔑 Identity Passthrough** — Extracts the `Authorization: Bearer <base64>`
  header from incoming HTTP requests, converts it to Basic auth, and forwards
  it to the OpenCode API without server-side authentication.
- **👥 Multi-Tenancy** — Uses Python `contextvars` to isolate credentials
  per request; OpenCode itself authenticates all callers against one
  server-wide identity and does not provide per-user permissions.
- **📊 Full OpenCode Coverage** — 13 tools mapped to OpenCode
  API endpoints across 4 resource domains.
- **⚡ TOON Optimization** — Bulk list responses are automatically compressed
  using TOON (Token-Optimized Object Notation) to reduce token consumption
  and maximize context window efficiency.
- **🚀 Efficient Gets** — GET responses return only commonly used fields by
  default. Full objects are available via an `include_all_fields` flag.
- **🧪 Comprehensive Testing** — 16 automated tests covering all tool domains,
  run via the test runner pipeline.
- **🏷️ Tool Annotations** — All tools expose standard MCP ToolAnnotations hints
  (readOnlyHint, destructiveHint, idempotentHint, openWorldHint). The tags field carries
  grouping metadata (basic/primary/advanced + opencode).

## 🔧 Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `OPENCODE_BASE_URL` | Yes | Docker-internal URL of the OpenCode API (e.g. `http://opencode-app:4096`) |
| `MCP_SERVER_PORT` | Yes | Port number the MCP server listens on |
| `ALLOW_ALL_AGGREGATE` | No | When `true`, aggregate listing tools honor the `include_all_fields` parameter. When `false` (default), the parameter is silently forced to `False` for aggregate list operations. |
| `IS_STATEFUL` | No | When `true`, uses stateful Streamable HTTP with session tracking. When `false` (default), uses stateless mode. |

## 📦 Installation & Local Development

1. Ensure you have Python 3.12+ installed.
2. Install dependencies:
   ```bash
   pip install fastmcp httpx pydantic uvicorn toon-mcp-server
   ```
3. Run the server:
   ```bash
   export OPENCODE_BASE_URL=http://opencode-app:4096
   export MCP_SERVER_PORT=80
   python -m src.main
   ```

## 🐳 Docker Deployment

Build and run the server using Docker:

```bash
docker build -t opencode-mcp:latest .
docker run -d --name opencode-mcp \
    -e OPENCODE_BASE_URL="http://opencode-app:4096" \
    -e MCP_SERVER_PORT=80 \
    opencode-mcp:latest
```

The MCP server serves at `http://opencode-mcp:80/mcp` (Streamable HTTP).

## ⚠️ Important Notes

- **📋 `include_all_fields`** — The `include_all_fields` parameter (available on all `get_*` and `list_*` tools) controls whether all available fields are included in responses. Defaults to `False` for performance; set to `True` only when additional fields are needed.
- **🔒 `ALLOW_ALL_AGGREGATE`** — Controls whether aggregate listing tools respect the `include_all_fields` parameter. When set to `false` (default), all aggregate list operations silently return only default fields regardless of the caller's request.
- **⚡ TOON Compression** — All bulk list responses are automatically compressed using TOON (Token-Optimized Object Notation) to reduce token consumption by 30-60%.
- **📝 Required Fields & Defaults** — Each `create_*` tool requires specific key fields (e.g. `title` for sessions). All other fields default to empty strings or reasonable values.

## 🛠️ API Tool Mapping

The server implements 13 MCP tools organized into the following categories:

### 🗂️ Session Management (6 tools)
- `list_sessions` — List or search sessions
- `list_active_sessions` — List currently running sessions
- `get_session` — Get a session by ID
- `create_session` — Create a new session
- `interrupt_session` — Interrupt a running session
- `delete_session` — Delete a session by ID

### 💬 Prompting & Responses (3 tools)
- `send_session_prompt` — Queue a prompt and start the agent asynchronously
- `get_session_messages` — List messages for a session
- `get_last_assistant_response` — Get the latest completed assistant text response

### 🔐 Permissions (2 tools)
- `list_session_permissions` — List pending permission requests for a session
- `reply_session_permission` — Reply to a pending permission request

### 🧭 Discovery (2 tools)
- `list_agents` — List available agents
- `list_models` — List available models
