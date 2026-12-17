"""
End-to-end test harness for OpenCode MCP Server.

Flat unconditional execution. Every test runs every time, uses only MCP tools,
and prints a Markdown report to stdout.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from typing import Any, Optional

import httpx
from toon_mcp import toon_to_json


MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "6090")
API_KEY = os.environ.get("API_KEY", "")
MCP_URL = os.environ.get(
    "MCP_URL", f"http://localhost:{MCP_SERVER_PORT}/mcp"
)

MCP_HEADERS = {"Authorization": f"Bearer {API_KEY}"}

rid = uuid.uuid4().hex[:8]

results: list[dict[str, Any]] = []
store: dict[str, Any] = {}
created: dict[str, str] = {}


class MCPSession:
    """MCP Streamable HTTP client using JSON-RPC over HTTP POST."""

    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {
            **headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.session_headers = dict(self.base_headers)
        self.client = httpx.AsyncClient(timeout=120.0)
        self._request_id = 0
        self._session_id: str | None = None

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        messages: list[dict] = []
        data_buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                data_buf.append(line[6:])
            elif line.startswith("data:"):
                data_buf.append(line[5:])
            elif line == "" and data_buf:
                try:
                    messages.append(json.loads("".join(data_buf)))
                except json.JSONDecodeError:
                    pass
                data_buf = []
        if data_buf:
            try:
                messages.append(json.loads("".join(data_buf)))
            except json.JSONDecodeError:
                pass
        return messages

    async def _send_notification(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(
            self.url, headers=self.session_headers, json=payload
        )
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(
            self.url, headers=self.session_headers, json=payload
        )
        if response.status_code == 202:
            return {}
        response.raise_for_status()

        sid = response.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
            self.session_headers = {**self.base_headers, "mcp-session-id": sid}

        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()

        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "opencode-test-runner", "version": "1.0"},
            },
        )
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        params: dict[str, Any] = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def is_error(result: dict[str, Any]) -> Optional[str]:
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err))
    if result.get("isError"):
        content = result.get("content", [])
        for c in content:
            if c.get("type") == "text":
                txt = c["text"]
                if txt.startswith("Error calling tool"):
                    return txt.split(":", 1)[1].strip() if ":" in txt else txt
                try:
                    data = json.loads(txt)
                except json.JSONDecodeError:
                    return txt
                if isinstance(data, dict):
                    return data.get("error", txt)
    return None


def extract_content(result: dict[str, Any]) -> Any:
    if result.get("isError"):
        return {}
    content = result.get("content", [])
    for c in content:
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return c["text"]
    return result.get("_meta", {})


async def run_test(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] = None,
) -> bool:
    if params is None:
        params = {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err:
        results.append(
            {"label": label, "tool": tool, "status": "FAILED", "reason": err}
        )
        log(f"  FAIL {label}: {err}")
        return False
    data = extract_content(result)
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": data})
    log(f"  PASS {label}")
    return True


async def run_test_with_store(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] = None,
    store_key: str = None,
) -> bool:
    ok = await run_test(session, label, tool, params)
    if ok and store_key:
        for r in results:
            if r["label"] == label and r["status"] == "PASSED":
                store[store_key] = r.get("data")
                break
    return ok


async def run_test_expect_error(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] = None,
    expected_substring: str = "",
) -> bool:
    if params is None:
        params = {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err and (
        not expected_substring or expected_substring.lower() in err.lower()
    ):
        results.append(
            {
                "label": label,
                "tool": tool,
                "status": "PASSED",
                "data": {"expected_error": err},
            }
        )
        log(f"  PASS {label} (expected error)")
        return True
    reason = err if err else "Expected an error but call succeeded"
    results.append(
        {"label": label, "tool": tool, "status": "FAILED", "reason": reason}
    )
    log(f"  FAIL {label}: {reason}")
    return False


def pick_id(key: str) -> Optional[str]:
    entry = store.get(key, {})
    if isinstance(entry, dict):
        return entry.get("id")
    return None


def make_name(base: str) -> str:
    return f"t{rid}-{base}"


def get_list_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        for key in ("items", "results", "rows"):
            if key in data:
                val = data[key]
                if isinstance(val, list):
                    return val
                if isinstance(val, str):
                    try:
                        parsed = toon_to_json(val)
                        if isinstance(parsed, list):
                            return parsed
                        if isinstance(parsed, dict):
                            for inner in ("data", "sessions"):
                                if inner in parsed and isinstance(parsed[inner], list):
                                    return parsed[inner]
                    except Exception:
                        pass
        return []
    if isinstance(data, list):
        return data
    return []


async def run_verify_delete(
    session: MCPSession,
    label: str,
    get_tool: str,
    params: dict[str, Any] = None,
) -> bool:
    if params is None:
        params = {}
    result = await session.call_tool(get_tool, params)
    err = is_error(result)
    if err:
        if "not found" in err.lower():
            results.append(
                {
                    "label": label,
                    "tool": get_tool,
                    "status": "PASSED",
                    "data": {"verified": "deleted"},
                }
            )
            log(f"  PASS {label} (confirmed deleted)")
            return True
        results.append(
            {"label": label, "tool": get_tool, "status": "FAILED", "reason": err}
        )
        log(f"  FAIL {label}: {err}")
        return False
    results.append(
        {
            "label": label,
            "tool": get_tool,
            "status": "FAILED",
            "reason": "Record still exists after delete",
        }
    )
    log(f"  FAIL {label}: record still exists")
    return False


def _is_test_artifact(name: str) -> bool:
    if not name or not isinstance(name, str):
        return False
    name = name.strip()
    if not name.startswith("t"):
        return False
    dash_pos = name.find("-", 1)
    if dash_pos < 2 or dash_pos > 9:
        return False
    prefix = name[1:dash_pos]
    return bool(prefix) and all(c in "0123456789abcdef" for c in prefix)


async def _run_leak_detection(session: MCPSession) -> None:
    result = await session.call_tool("list_sessions", {"search": f"t{rid}-"})
    err = is_error(result)
    if err:
        results.append(
            {
                "label": "LEAK scan",
                "tool": "leak_detection",
                "status": "FAILED",
                "reason": err,
            }
        )
        log(f"  FAIL LEAK scan: {err}")
        return
    data = extract_content(result)
    items = get_list_items(data)
    total_leaks = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "") or "")
        if not _is_test_artifact(title):
            continue
        session_id = item.get("id")
        if session_id is None:
            continue
        total_leaks += 1
        label = f"LEAK session id={session_id} title={title[:40]}"
        results.append(
            {
                "label": label,
                "tool": "delete_session",
                "status": "FAILED",
                "reason": "Leaked session found after test run",
            }
        )
        log(f"  FAIL {label}")
        await session.call_tool("delete_session", {"sessionID": session_id})
        log(f"       => cleaned up session {session_id}")

    if total_leaks == 0:
        results.append(
            {
                "label": "LEAK no_leaks",
                "tool": "leak_detection",
                "status": "PASSED",
                "data": {"leaks": 0},
            }
        )
        log("  PASS LEAK: no test artifacts found")


async def main():
    print("# Test Report — OpenCode MCP Server")
    print(f"\n**Date**: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}")
    print()

    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        log("\n=== Phase 0: Session Init & Tool Discovery ===")
        tools_list = await session.list_tools()
        tool_names = [t["name"] for t in tools_list]
        print(f"**Discovered**: {len(tool_names)} tools")
        log(f"Tools: {', '.join(sorted(tool_names))}")

        log("\n=== Phase 1: Read-Only Discovery ===")
        await run_test_with_store(
            session, "A1 list_sessions", "list_sessions", {}, "list_sessions"
        )
        await run_test(session, "A2 list_active_sessions", "list_active_sessions")
        await run_test(session, "A3 list_agents", "list_agents")
        await run_test(session, "A4 list_models", "list_models")

        log("\n=== Phase 2: Session CRUD and Domain Tools ===")
        title = make_name("session")
        ok = await run_test_with_store(
            session,
            "C1 create_session",
            "create_session",
            {"title": title},
            "create_session",
        )
        cid = pick_id("create_session") if ok else None
        if cid:
            created["create_session"] = cid

        await run_test_with_store(
            session,
            "C2 get_session",
            "get_session",
            {"sessionID": cid} if cid else {"sessionID": "ses_missing"},
            "get_session",
        )
        gid = pick_id("get_session") or cid

        await run_test(
            session,
            "B1 search_sessions",
            "list_sessions",
            {"search": title},
        )
        await run_test(
            session,
            "C3 list_session_permissions",
            "list_session_permissions",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )
        await run_test(
            session,
            "C4 send_session_prompt",
            "send_session_prompt",
            {
                "sessionID": gid if gid else "ses_missing",
                "text": make_name("queued-prompt"),
                "delivery": "queue",
                "resume": False,
            },
        )
        await run_test(
            session,
            "C5 get_session_messages",
            "get_session_messages",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )
        await run_test(
            session,
            "C6 get_last_assistant_response",
            "get_last_assistant_response",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )
        await run_test(
            session,
            "C7 interrupt_session",
            "interrupt_session",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )
        await run_test_expect_error(
            session,
            "C8 reply_session_permission_missing",
            "reply_session_permission",
            {
                "sessionID": gid if gid else "ses_missing",
                "requestID": "per_00000000000000000000000000",
                "decision": "reject",
                "message": "missing request test",
            },
            expected_substring="",
        )
        await run_test(
            session,
            "C9 delete_session",
            "delete_session",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )
        await run_verify_delete(
            session,
            "C10 verify_delete_session",
            "get_session",
            {"sessionID": gid} if gid else {"sessionID": "ses_missing"},
        )

        log("\n=== Phase 3: Leak Detection ===")
        await _run_leak_detection(session)

        passed = sum(1 for r in results if r["status"] == "PASSED")
        failed = sum(1 for r in results if r["status"] == "FAILED")

        print("\n## Summary\n")
        print("| Status | Count |")
        print("|--------|-------|")
        print(f"| PASSED | {passed} |")
        print(f"| FAILED | {failed} |")

        if passed:
            print(f"\n## PASSED ({passed})\n")
            for r in results:
                if r["status"] == "PASSED":
                    print(f"- `{r['tool']}` — {r['label']}")

        if failed:
            print(f"\n## FAILED ({failed})\n")
            for r in results:
                if r["status"] == "FAILED":
                    print(f"### {r['label']}")
                    print(f"- **Error**: {r['reason']}")
                    print()

        print("\n## Iteration History\n")
        print("| Iteration | Passed | Failed | Fixes Applied |")
        print("|-----------|--------|--------|---------------|")
        print(f"| 1 | {passed} | {failed} | Initial run |")

        total = len(results)
        print("\n---")
        print(
            f"**Total tests:** {total} | **PASSED:** {passed} | **FAILED:** {failed}"
        )

        if failed == 0:
            print("\n**ALL TESTS PASS**")
        else:
            print("\n**TESTS FAILING** — see above for details")


if __name__ == "__main__":
    asyncio.run(main())
