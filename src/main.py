import os
import sys
from contextvars import ContextVar
from typing import Any, Literal, Optional

from fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from toon_mcp import json_to_toon

from .client import OpenCodeClient


_current_user_token: ContextVar[Optional[str]] = ContextVar(
    "current_user_token", default=None
)


class AuthMiddleware:
    """ASGI middleware that extracts the incoming credential into a ContextVar."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            token: Optional[str] = None
            if auth_header.lower().startswith("bearer "):
                token = auth_header[7:].strip()
            elif auth_header.lower().startswith("basic "):
                token = auth_header[6:].strip()
            _current_user_token.set(token or None)
        await self.app(scope, receive, send)


mcp = FastMCP("OpenCode-mcp-server")

_client: Optional[OpenCodeClient] = None

ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in (
    "true",
    "1",
    "yes",
)
IS_STATEFUL = os.getenv("IS_STATEFUL", "false").lower() in ("true", "1", "yes")


def get_client() -> OpenCodeClient:
    global _client
    if _client is None:
        _client = OpenCodeClient()
    return _client


def get_user_token() -> Optional[str]:
    return _current_user_token.get()


# =============================================================================
# Pydantic Contract Models
# =============================================================================


class ListSessionsParam(BaseModel):
    search: str = Field("", description="Case-insensitive session title filter.")
    limit: int = Field(50, ge=1, le=200, description="Maximum sessions to return.")
    order: Literal["asc", "desc"] = Field("desc", description="Session sort order.")
    cursor: str = Field("", description="Opaque pagination cursor.")


class GetMessagesParam(BaseModel):
    limit: int = Field(50, ge=1, le=200, description="Maximum messages to return.")
    order: Literal["asc", "desc"] = Field("desc", description="Message sort order.")
    cursor: str = Field("", description="Opaque pagination cursor.")


class ModelRefInput(BaseModel):
    id: str = Field(..., min_length=1, description="Model ID.")
    providerID: str = Field(..., min_length=1, description="Provider ID.")
    variant: str = Field("", description="Optional model variant.")


class CreateSessionParam(BaseModel):
    title: str = Field(..., min_length=1, description="Session title.")
    agent: Optional[str] = Field(None, min_length=1, description="Agent ID.")
    model: Optional[ModelRefInput] = Field(None, description="Model reference.")


class SendPromptParam(BaseModel):
    id: Optional[str] = Field(None, min_length=1, description="Optional message ID.")
    text: str = Field(..., min_length=1, description="Prompt text.")
    delivery: Literal["steer", "queue"] = Field(
        "steer", description="How the queued prompt is delivered."
    )
    resume: bool = Field(True, description="Whether to start the agent.")


class ReplyPermissionParam(BaseModel):
    decision: Literal["once", "always", "reject"] = Field(
        ..., description="Permission decision."
    )
    message: Optional[str] = Field(None, description="Optional reply message.")


# =============================================================================
# Session Read Tools
# =============================================================================


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="List Sessions", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_sessions(
    search: str = "",
    limit: int = 50,
    order: str = "desc",
    cursor: str = "",
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List or search sessions.

    Args:
        search: Case-insensitive text matched against session titles.
        limit: Maximum number of sessions to return. Defaults to 50.
        order: Sort order, either asc or desc. Defaults to desc.
        cursor: Opaque pagination cursor from a previous result.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    params = ListSessionsParam(
        search=search, limit=limit, order=order, cursor=cursor
    )
    result = await get_client().list_sessions(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        search=params.search,
        limit=params.limit,
        order=params.order,
        cursor=params.cursor,
    )
    return {
        "items": json_to_toon(result["data"]),
        "cursor": result.get("cursor", {}),
    }


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="List Active Sessions", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_active_sessions(
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List sessions whose agent is currently running.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    items = await get_client().list_active_sessions(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(items)}


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="Get Session", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session(
    sessionID: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a session by its ID.

    Args:
        sessionID: The session ID.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_session(
        sessionID,
        get_user_token(),
        include_all_fields=include_all_fields,
    )


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="Get Session Messages", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_session_messages(
    sessionID: str,
    limit: int = 50,
    order: str = "desc",
    cursor: str = "",
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List messages for a session.

    Args:
        sessionID: The session ID.
        limit: Maximum number of messages to return. Defaults to 50.
        order: Sort order, either asc or desc. Defaults to desc.
        cursor: Opaque pagination cursor from a previous result.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    params = GetMessagesParam(limit=limit, order=order, cursor=cursor)
    result = await get_client().get_session_messages(
        sessionID,
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        limit=params.limit,
        order=params.order,
        cursor=params.cursor,
    )
    return {
        "items": json_to_toon(result["data"]),
        "cursor": result.get("cursor", {}),
    }


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="Get Last Assistant Response", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def get_last_assistant_response(
    sessionID: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get the most recent completed assistant text response for a session.

    Args:
        sessionID: The session ID.
        include_all_fields: Default False (concise response text only). Set True for the full message object.
    """
    return await get_client().get_last_assistant_response(
        sessionID,
        get_user_token(),
        include_all_fields=include_all_fields,
    )


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="List Session Permissions", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_session_permissions(
    sessionID: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List pending permission requests for a session.

    Args:
        sessionID: The session ID.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    items = await get_client().list_session_permissions(
        sessionID,
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(items)}


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="List Agents", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_agents(
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List available agents.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    items = await get_client().list_agents(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(items)}


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="List Models", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def list_models(
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List available models.

    Args:
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    items = await get_client().list_models(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(items)}


# =============================================================================
# Session Write Tools
# =============================================================================


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="Create Session", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def create_session(
    title: str,
    agent: str = "",
    model: ModelRefInput = None,
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a new session.

    Args:
        title: Title for the new session.
        agent: Optional agent ID to use for the session.
        model: Optional model reference with id, providerID, and optional variant.
    """
    params = CreateSessionParam(
        title=title,
        agent=agent or None,
        model=model,
    )
    payload = params.model_dump(exclude_none=True, exclude_defaults=True)
    return await get_client().create_session(
        payload,
        get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(tags={"basic", "opencode"}, annotations=ToolAnnotations(title="Send Session Prompt", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def send_session_prompt(
    sessionID: str,
    text: str,
    id: str = "",
    delivery: str = "steer",
    resume: bool = True,
    ctx: Context = None,
) -> dict[str, Any]:
    """Queue a prompt for a session and start the agent asynchronously.

    Args:
        sessionID: The target session ID.
        text: Prompt text to send.
        id: Optional message ID for idempotent retries.
        delivery: Delivery mode, either steer or queue. Defaults to steer.
        resume: Whether to start the agent. Defaults to True.
    """
    params = SendPromptParam(
        id=id or None,
        text=text,
        delivery=delivery,
        resume=resume,
    )
    payload = params.model_dump(exclude_none=True)
    return await get_client().send_session_prompt(
        sessionID,
        payload,
        get_user_token(),
    )


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="Interrupt Session", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
async def interrupt_session(
    sessionID: str,
    resume: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Interrupt a running session.

    Args:
        sessionID: The session ID to interrupt.
        resume: Whether to resume the session after interruption. Defaults to False.
    """
    return await get_client().interrupt_session(
        sessionID,
        get_user_token(),
        resume=resume,
    )


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="Reply Session Permission", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
async def reply_session_permission(
    sessionID: str,
    requestID: str,
    decision: str,
    message: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Reply to a pending session permission request.

    Args:
        sessionID: The session ID.
        requestID: The permission request ID.
        decision: Decision to apply: once, always, or reject.
        message: Optional message to include with the reply.
    """
    params = ReplyPermissionParam(decision=decision, message=message or None)
    payload = params.model_dump(exclude_none=True)
    return await get_client().reply_session_permission(
        sessionID,
        requestID,
        payload,
        get_user_token(),
    )


@mcp.tool(tags={"primary", "opencode"}, annotations=ToolAnnotations(title="Delete Session", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
async def delete_session(
    sessionID: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a session by its ID.

    Args:
        sessionID: The session ID to delete.
    """
    await get_client().delete_session(sessionID, get_user_token())
    return {"deleted": True, "sessionID": sessionID}


# =============================================================================
# Entry Point
# =============================================================================


def main():
    """Run the MCP server."""
    if not os.getenv("OPENCODE_BASE_URL"):
        print(
            "ERROR: OPENCODE_BASE_URL environment variable is required",
            file=sys.stderr,
        )
        print(
            "Example: export OPENCODE_BASE_URL=http://opencode-app:4096",
            file=sys.stderr,
        )
        sys.exit(1)

    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print(
            "ERROR: MCP_SERVER_PORT environment variable is required",
            file=sys.stderr,
        )
        print("Example: export MCP_SERVER_PORT=6090", file=sys.stderr)
        sys.exit(1)

    host = "0.0.0.0"
    port = int(port_env)
    path = "/mcp"
    if IS_STATEFUL:
        app = mcp.http_app(path=path)
    else:
        app = mcp.http_app(path=path, stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting OpenCode MCP server on http://{host}:{port}{path}")
    import uvicorn

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
