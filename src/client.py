import datetime as dt
import os
import re
from typing import Any, Optional
from urllib.parse import quote

import httpx


ISO_8601_HINT = "ISO 8601 (YYYY-MM-DDTHH:MM:SS+HH:MM, e.g. 2026-06-22T15:00:00-04:00)"

EPOCH_MS_MIN = 946684800000  # 2000-01-01T00:00:00Z
EPOCH_MS_MAX = 4102444800000  # 2100-01-01T00:00:00Z


COMMON_FIELDS: dict[str, set[str]] = {
    "session": {"id", "title", "agent", "model", "outcome", "time"},
    "active_session": {"type"},
    "message": {"id", "type", "text", "content", "finish"},
    "permission": {"id", "sessionID", "action", "resources"},
    "agent": {"id", "name", "mode", "hidden"},
    "model": {"id", "name", "providerID", "modelID", "type", "status", "enabled"},
}


def _filter_fields(data: Any, common_set: set[str]) -> Any:
    """Filter a dict or list of dicts to only the common field set."""
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k in common_set}
    if isinstance(data, list):
        return [_filter_fields(item, common_set) for item in data]
    return data


def _normalize_datetime(value: str) -> str:
    """Validate an ISO 8601 value with an explicit UTC offset."""
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", value):
        parsed = dt.datetime.fromisoformat(value)
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value):
        raise ValueError(
            f"Invalid datetime: {value}. Timezone offset is required. "
            f"Use {ISO_8601_HINT}."
        )
    return value


def _denormalize_datetime(value: str) -> str:
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", value):
        parsed = dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return value


def _denormalize_timestamp(value: Any) -> Any:
    """Convert epoch-millisecond numbers to ISO 8601 UTC strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and EPOCH_MS_MIN <= value < EPOCH_MS_MAX:
        parsed = dt.datetime.fromtimestamp(value / 1000, tz=dt.timezone.utc)
        return parsed.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return value


def _denormalize_response(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: _denormalize_response(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_denormalize_response(item) for item in data]
    if isinstance(data, str):
        return _denormalize_datetime(data)
    return _denormalize_timestamp(data)


class OpenCodeClient:
    """Authenticated client for the OpenCode HTTP API."""

    def __init__(self, base_url: Optional[str] = None):
        self.base_url = (base_url or os.getenv("OPENCODE_BASE_URL", "")).rstrip("/")
        if not self.base_url:
            raise ValueError(
                "OpenCode URL required. Set OPENCODE_BASE_URL env var or pass base_url."
            )

    def _get_headers(self, api_key: Optional[str] = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Basic {api_key}"
        return headers

    async def request(
        self,
        method: str,
        path: str,
        api_key: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._get_headers(api_key)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                detail = response.text
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        detail = body.get("message") or body.get("error") or detail
                except ValueError:
                    pass
                raise RuntimeError(
                    f"OpenCode API error {response.status_code}: {detail}"
                )
            if response.status_code == 204:
                return {}
            content_type = response.headers.get("content-type", "")
            if content_type.startswith("application/json") and response.text:
                return response.json()
            return {"text": response.text}

    async def get(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("GET", path, api_key, **kwargs)

    async def post(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("POST", path, api_key, **kwargs)

    async def delete(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, api_key, **kwargs)

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    async def list_sessions(
        self,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
        search: str = "",
        limit: int = 10,
        order: str = "desc",
        cursor: str = "",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": str(limit), "order": order}
        if search:
            params["search"] = search
        if cursor:
            params["cursor"] = cursor
        response = await self.get("/api/session", api_key, params=params)
        items = response.get("data", []) if isinstance(response, dict) else []
        if not include_all_fields:
            items = _filter_fields(items, COMMON_FIELDS["session"])
        return _denormalize_response(
            {
                "data": items,
                "cursor": response.get("cursor", {}) if isinstance(response, dict) else {},
            }
        )

    async def list_active_sessions(
        self,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> list[dict[str, Any]]:
        response = await self.get("/api/session/active", api_key)
        raw = response.get("data", {}) if isinstance(response, dict) else {}
        items: list[dict[str, Any]] = []
        if isinstance(raw, dict):
            for session_id, info in raw.items():
                if not include_all_fields and isinstance(info, dict):
                    info = _filter_fields(info, COMMON_FIELDS["active_session"])
                item: dict[str, Any] = {"sessionID": session_id}
                if isinstance(info, dict):
                    item.update(info)
                else:
                    item["type"] = str(info)
                items.append(item)
        elif isinstance(raw, list):
            items = raw
        return _denormalize_response(items)

    async def get_session(
        self,
        session_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> dict[str, Any]:
        response = await self.get(
            f"/api/session/{quote(session_id, safe='')}", api_key
        )
        data = response.get("data", {}) if isinstance(response, dict) else {}
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["session"])
        return _denormalize_response(data)

    async def get_session_messages(
        self,
        session_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
        limit: int = 10,
        order: str = "desc",
        cursor: str = "",
        message_type: str = "",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": str(limit)}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = order
        if message_type:
            params["type"] = message_type
        response = await self.get(
            f"/api/session/{quote(session_id, safe='')}/message",
            api_key,
            params=params,
        )
        items = response.get("data", []) if isinstance(response, dict) else []
        if not include_all_fields:
            items = _filter_fields(items, COMMON_FIELDS["message"])
        return _denormalize_response(
            {
                "data": items,
                "cursor": response.get("cursor", {}) if isinstance(response, dict) else {},
            }
        )

    @staticmethod
    def _final_assistant_text(message: dict[str, Any]) -> Optional[str]:
        if message.get("type") != "assistant":
            return None
        finish = message.get("finish")
        if finish in (None, "tool-calls"):
            return None
        text_parts: list[str] = []
        for part in message.get("content", []) or []:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
                and part["text"]
            ):
                text_parts.append(part["text"])
        if not text_parts:
            return None
        return "\n".join(text_parts)

    async def get_last_assistant_response(
        self,
        session_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> dict[str, Any]:
        cursor = ""
        for _ in range(10):
            page = await self.get_session_messages(
                session_id,
                api_key,
                include_all_fields=True,
                limit=20,
                order="desc",
                cursor=cursor,
                message_type="assistant",
            )
            for message in page.get("data", []):
                if not isinstance(message, dict):
                    continue
                text = self._final_assistant_text(message)
                if text is None:
                    continue
                if include_all_fields:
                    return _denormalize_response(message)
                return _denormalize_response(
                    {
                        "sessionID": session_id,
                        "found": True,
                        "messageID": message.get("id", ""),
                        "text": text,
                        "finish": message.get("finish", ""),
                        "time": message.get("time", {}),
                    }
                )
            next_cursor = (page.get("cursor") or {}).get("next", "")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return {
            "sessionID": session_id,
            "found": False,
            "messageID": "",
            "text": "",
            "finish": "",
            "time": {},
        }

    async def list_session_permissions(
        self,
        session_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> list[dict[str, Any]]:
        response = await self.get(
            f"/api/session/{quote(session_id, safe='')}/permission", api_key
        )
        items = response.get("data", []) if isinstance(response, dict) else []
        if not include_all_fields:
            items = _filter_fields(items, COMMON_FIELDS["permission"])
        return _denormalize_response(items)

    async def list_agents(
        self,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> list[dict[str, Any]]:
        response = await self.get("/api/agent", api_key)
        items = response.get("data", []) if isinstance(response, dict) else []
        if not include_all_fields:
            items = _filter_fields(items, COMMON_FIELDS["agent"])
        return _denormalize_response(items)

    async def list_models(
        self,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> list[dict[str, Any]]:
        response = await self.get("/api/model", api_key)
        items = response.get("data", []) if isinstance(response, dict) else []
        if not include_all_fields:
            items = _filter_fields(items, COMMON_FIELDS["model"])
        return _denormalize_response(items)

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    async def create_session(
        self,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> dict[str, Any]:
        response = await self.post("/api/session", api_key, json=payload)
        data = response.get("data", {}) if isinstance(response, dict) else {}
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["session"])
        return _denormalize_response(data)

    async def send_session_prompt(
        self,
        session_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
    ) -> Any:
        response = await self.post(
            f"/api/session/{quote(session_id, safe='')}/prompt",
            api_key,
            json=payload,
        )
        if isinstance(response, dict) and "data" in response:
            return _denormalize_response(response["data"])
        return _denormalize_response(response)

    async def interrupt_session(
        self,
        session_id: str,
        api_key: Optional[str] = None,
        resume: bool = False,
    ) -> Any:
        response = await self.post(
            f"/api/session/{quote(session_id, safe='')}/interrupt",
            api_key,
            params={"resume": "true" if resume else "false"},
        )
        if isinstance(response, dict) and "data" in response:
            return _denormalize_response(response["data"])
        return _denormalize_response(response)

    async def reply_session_permission(
        self,
        session_id: str,
        request_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
    ) -> Any:
        response = await self.post(
            f"/api/session/{quote(session_id, safe='')}/permission/"
            f"{quote(request_id, safe='')}/reply",
            api_key,
            json=payload,
        )
        if isinstance(response, dict) and "data" in response:
            return _denormalize_response(response["data"])
        return _denormalize_response(response)

    async def delete_session(
        self,
        session_id: str,
        api_key: Optional[str] = None,
    ) -> Any:
        response = await self.delete(
            f"/api/session/{quote(session_id, safe='')}", api_key
        )
        return _denormalize_response(response)
