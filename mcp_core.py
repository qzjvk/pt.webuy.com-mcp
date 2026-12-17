"""Minimal, dependency-free Model Context Protocol (MCP) server.

Implements just enough of the MCP stdio transport (NDJSON JSON-RPC 2.0) to
expose tools to MCP clients such as OpenCode, Claude Desktop, etc.

Supported methods:
  - initialize / notifications/initialized
  - ping
  - tools/list
  - tools/call
  - resources/list, prompts/list (empty)
  - notifications/cancelled (ignored)

Only the Python standard library is used, so the server runs anywhere
Python >= 3.8 is available.
"""

from __future__ import annotations

import json
import sys
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

JSONRPC_VERSION = "2.0"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INTERNAL_ERROR = -32603


def log(msg: str) -> None:
    """Diagnostics go to stderr; stdout is reserved for JSON-RPC."""
    sys.stderr.write(f"[pt-webuy-mcp] {msg}\n")
    sys.stderr.flush()


class Tool:
    """A single MCP tool definition."""

    def __init__(
        self,
        name: str,
        description: str,
        input_schema: Dict[str, Any],
        handler: Callable[[Dict[str, Any]], Any],
    ) -> None:
        self.name = name
        self.description = description
        self.input_schema = input_schema
        self.handler = handler

    def to_spec(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


class McpServer:
    def __init__(self, name: str, version: str, instructions: str = "") -> None:
        self.name = name
        self.version = version
        self.instructions = instructions
        self._tools: Dict[str, Tool] = {}
        self._initialized = False

    # -- registration -----------------------------------------------------
    def add_tool(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    # -- request handling ---------------------------------------------------
    def handle_message(self, msg: Any) -> Optional[Dict[str, Any]]:
        """Handle one decoded JSON-RPC message. Returns a response or None."""
        if not isinstance(msg, dict):
            return _error(None, INVALID_REQUEST, "Invalid request")

        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}
        is_request = "id" in msg and msg["id"] is not None

        try:
            if method == "initialize":
                result = self._on_initialize(params)
            elif method == "notifications/initialized" or method == "initialized":
                self._initialized = True
                return None
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [t.to_spec() for t in self._tools.values()]}
            elif method == "tools/call":
                result = self._on_tools_call(params)
            elif method in ("resources/list", "resources/templates/list"):
                result = {"resources": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            elif method.startswith("notifications/"):
                return None  # unknown notification: ignore
            elif is_request:
                return _error(msg_id, METHOD_NOT_FOUND, f"Unknown method: {method}")
            else:
                return None
        except Exception as exc:  # pragma: no cover - defensive
            log(f"error handling {method}: {exc}\n{traceback.format_exc()}")
            if is_request:
                return _error(msg_id, INTERNAL_ERROR, str(exc))
            return None

        if not is_request:
            return None
        return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": result}

    def _on_initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        client_version = params.get("protocolVersion")
        if client_version in PROTOCOL_VERSIONS:
            negotiated = client_version
        else:
            negotiated = DEFAULT_PROTOCOL_VERSION
        self._initialized = True
        result: Dict[str, Any] = {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.name, "version": self.version},
        }
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    def _on_tools_call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = self._tools.get(name)
        if tool is None:
            return _tool_error(f"Unknown tool: {name}")

        # Light validation of required fields.
        missing = [
            k
            for k in tool.input_schema.get("required", [])
            if k not in arguments or arguments[k] in (None, "")
        ]
        if missing:
            return _tool_error(f"Missing required argument(s): {', '.join(missing)}")

        try:
            value = tool.handler(arguments)
        except Exception as exc:
            log(f"tool {name} failed: {exc}")
            return _tool_error(f"{type(exc).__name__}: {exc}")

        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, indent=2)
        return {"content": [{"type": "text", "text": value}], "isError": False}

    # -- main loop ------------------------------------------------------------
    def serve_stdio(self) -> int:
        log(f"server up (name={self.name} version={self.version})")
        out = sys.stdout
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = _error(None, PARSE_ERROR, f"Parse error: {exc}")
                out.write(json.dumps(resp) + "\n")
                out.flush()
                continue

            messages = msg if isinstance(msg, list) else [msg]
            responses: List[Dict[str, Any]] = []
            for item in messages:
                try:
                    resp = self.handle_message(item)
                except Exception as exc:  # pragma: no cover
                    log(f"unhandled: {exc}")
                    resp = _error(
                        item.get("id") if isinstance(item, dict) else None,
                        INTERNAL_ERROR,
                        str(exc),
                    )
                if resp is not None:
                    responses.append(resp)
            if responses:
                payload = responses[0] if len(responses) == 1 else responses
                out.write(json.dumps(payload, ensure_ascii=False) + "\n")
                out.flush()
        log("stdin closed, exiting")
        return 0


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


def _tool_error(message: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def run_stdio_server(
    name: str, version: str, instructions: str, tools: List[Tool]
) -> int:
    server = McpServer(name, version, instructions)
    for tool in tools:
        server.add_tool(tool)
    return server.serve_stdio()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_stdio_server("mcp-core-demo", "0.0.0", "", []))
