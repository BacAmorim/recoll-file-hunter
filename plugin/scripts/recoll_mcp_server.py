#!/usr/bin/python3
"""Zero-dependency pure-stdlib Stdio MCP server wrapping recoll_search."""

import json
import os
import sys
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import recoll_search as rs  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = {"2025-06-18", "2025-03-26", "2024-11-05"}
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "recoll_batch_search",
        "description": (
            "Run 1-8 Recoll queries fused via Reciprocal Rank Fusion (RRF), "
            "extracting .lyx document titles, companion_pdf paths, parent folders, "
            "and snippets while collapsing duplicate file copies. Supports optional "
            "title_hint boosting and sort_by for single-query sorted lookups."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "description": "List of query strings or objects {query, ext, stemlang, field, weight, filters}.",
                    "items": {
                        "anyOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "query": {"type": "string"},
                                    "weight": {"type": "number", "default": 1.0},
                                    "stemlang": {"type": "string", "default": "english"},
                                    "field": {
                                        "type": "string",
                                        "enum": ["any", "title", "body", "body_only", "filename"],
                                        "default": "any",
                                    },
                                    "ext": {
                                        "anyOf": [
                                            {"type": "string"},
                                            {"type": "array", "items": {"type": "string"}},
                                        ]
                                    },
                                    "filters": {"type": "object"},
                                },
                                "required": ["query"],
                            },
                        ]
                    },
                },
                "filters": {
                    "type": "object",
                    "description": "Shared filters: ext (list), mime, dir, author, date_from, date_to.",
                    "properties": {
                        "ext": {
                            "anyOf": [
                                {"type": "string"},
                                {"type": "array", "items": {"type": "string"}},
                            ]
                        },
                        "mime": {
                            "anyOf": [
                                {"type": "string"},
                                {"type": "array", "items": {"type": "string"}},
                            ]
                        },
                        "dir": {"type": "string"},
                        "author": {"type": "string"},
                        "date_from": {"type": "string"},
                        "date_to": {"type": "string"},
                    },
                },
                "title_hint": {
                    "type": "string",
                    "description": "Optional fuzzy boost against extracted document titles.",
                },
                "sort_by": {
                    "type": "string",
                    "enum": ["relevancyrating", "mtime", "title", "fbytes"],
                    "default": "relevancyrating",
                },
                "sort_desc": {"type": "boolean", "default": True},
                "per_query": {"type": "integer", "default": 25},
                "top_k": {"type": "integer", "default": 20},
                "snippets": {"type": "integer", "default": 3},
                "ctx_words": {"type": "integer", "default": 20},
                "collapse_dups": {"type": "boolean", "default": True},
                "confdir": {"type": "string"},
            },
            "required": ["queries"],
        },
    },
    {
        "name": "recoll_excerpt",
        "description": (
            "Extract bounded plain-text windows from 1-5 Recoll document UDIs. "
            "Use only when filename, folder, title, and search snippets leave relevance ambiguous."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "udis": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 5,
                    "description": "List of Recoll document UDIs.",
                },
                "udi": {"type": "string", "description": "Single Recoll document UDI."},
                "terms": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": "Terms to center excerpt windows around.",
                },
                "offset": {"type": "integer", "default": 0},
                "max_chars": {"type": "integer", "default": 2500},
                "confdir": {"type": "string"},
            },
        },
    },
    {
        "name": "recoll_open",
        "description": (
            "Open local file(s) in their native desktop app (xdg-open), open a .lyx "
            "document's companion .pdf (pdf=true), or reveal/select the file in Dolphin (folder=true)."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "path": {"type": "string"},
                "udis": {"type": "array", "items": {"type": "string"}},
                "udi": {"type": "string"},
                "folder": {"type": "boolean", "default": False},
                "pdf": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "confdir": {"type": "string"},
            },
        },
    },
    {
        "name": "recoll_info",
        "description": (
            "Inspect Recoll index location, version, document count, date span, "
            "topdirs, and installed stemming languages."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "confdir": {"type": "string"},
            },
        },
    },
]


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _dispatch_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "recoll_info":
        return rs.run_info(confdir=arguments.get("confdir"))

    if name == "recoll_batch_search":
        payload = {k: v for k, v in arguments.items() if k != "confdir"}
        return rs.run_batch_search(payload, confdir=arguments.get("confdir"))

    if name == "recoll_excerpt":
        udis = list(arguments.get("udis") or [])
        if arguments.get("udi"):
            udis.append(str(arguments["udi"]))
        return rs.run_excerpt(
            udis=udis,
            terms=arguments.get("terms"),
            offset=int(arguments.get("offset", 0)),
            max_chars=int(arguments.get("max_chars", 2500)),
            confdir=arguments.get("confdir"),
        )

    if name == "recoll_open":
        paths = list(arguments.get("paths") or [])
        if arguments.get("path"):
            paths.append(str(arguments["path"]))
        udis = list(arguments.get("udis") or [])
        if arguments.get("udi"):
            udis.append(str(arguments["udi"]))
        return rs.run_open(
            paths=paths,
            udis=udis,
            folder=bool(arguments.get("folder", False)),
            pdf=bool(arguments.get("pdf", False)),
            dry_run=bool(arguments.get("dry_run", False)),
            confdir=arguments.get("confdir"),
        )

    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc_message(msg: Any) -> dict[str, Any] | None:
    """Handle one parsed JSON-RPC 2.0 request or notification."""
    if not isinstance(msg, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request")

    has_id = "id" in msg and msg["id"] is not None
    req_id = msg.get("id")
    method = msg.get("method")

    # Notifications (no id) must not receive a JSON-RPC response.
    if not has_id:
        return None

    if not isinstance(method, str) or not method:
        return _jsonrpc_error(req_id, -32600, "Invalid Request")

    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, -32602, "Invalid params")

    if method == "initialize":
        client_ver = params.get("protocolVersion")
        ver = (
            client_ver
            if isinstance(client_ver, str) and client_ver in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "recoll_search", "version": "1.0.0"},
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOLS})

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid tools/call parameters")
        try:
            result = _dispatch_tool(tool_name, arguments)
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                    ],
                    "isError": False,
                },
            )
        except Exception as exc:
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"error": str(exc)}, ensure_ascii=False),
                        }
                    ],
                    "isError": True,
                },
            )

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def serve_stdio(stdin: Any = None, stdout: Any = None) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP loop over stdin/stdout."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = _jsonrpc_error(None, -32700, "Parse error")
            out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue

        response = handle_jsonrpc_message(msg)
        if response is not None:
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()

    return 0


if __name__ == "__main__":
    sys.exit(serve_stdio())
