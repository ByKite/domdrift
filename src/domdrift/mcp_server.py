"""MCP 2024-11-05 over line-delimited JSON or Content-Length frames."""

import json
import sys

from . import __version__, check_contract, diff_snapshots, format_repair_bundle, infer_contract
from .redact import redact_text
from .report import compact, validate_budget
from .source import MAX_BYTES, fetch_url

_STRING = {"type": "string"}
_DOC = {"type": "string", "enum": ["auto", "html", "json"]}
_BUDGET = {"type": "integer", "minimum": 256, "default": 2048}
_SOURCE = {"content": {"type": "string", "description": "Literal HTML or JSON snapshot."},
           "url": {"type": "string", "format": "uri", "description": "Public HTTP(S) URL."}}


def _tool(name, description, properties, required=(), *, source=False):
    schema = {"type": "object", "properties": properties, "required": list(required),
              "additionalProperties": False}
    if source:
        schema["oneOf"] = [{"required": [k]} for k in _SOURCE]
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    _tool("domdrift_init", "Infer a version 1 contract from a known-good response.",
          {**_SOURCE, "format": _DOC, "selects": {"type": "object", "additionalProperties": _STRING,
           "description": "Rule names mapped to CSS selectors or JSON paths."}}, source=True),
    _tool("domdrift_check", "Check one response. Code 2 means drift; on code 3 keep existing selectors.",
          {**_SOURCE, "contract": {"type": "object"}, "max_bytes": _BUDGET}, ["contract"], source=True),
    _tool("domdrift_diff", "Compare two snapshots and return a byte-limited structural diff.",
          {"old_content": _STRING, "new_content": _STRING, "format": _DOC, "max_bytes": _BUDGET},
          ["old_content", "new_content"]),
]
_FRAME_LIMIT = 12 * MAX_BYTES + 65536  # Two snapshots with JSON-escaped control characters.


class _RPCError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _arguments(tool, args):
    schema = tool["inputSchema"]
    props = schema["properties"]
    if not isinstance(args, dict) or args.keys() - props.keys() or set(schema["required"]) - args.keys():
        raise _RPCError(-32602, "Missing or unknown tool argument")
    if "oneOf" in schema and len(args.keys() & _SOURCE.keys()) != 1:
        raise _RPCError(-32602, "Supply exactly one of content or url")
    for key, value in args.items():
        spec = props[key]
        expected = {"object": dict, "string": str, "integer": int}[spec["type"]]
        if type(value) is not expected or ("enum" in spec and value not in spec["enum"]):
            raise _RPCError(-32602, f"Invalid {key}")
        if key.endswith("content") and len(value.encode()) > MAX_BYTES:
            raise ValueError("Content exceeds 10 MiB")


def _call(name, args):
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if not tool:
        raise _RPCError(-32602, "Unknown tool")
    _arguments(tool, args)
    budget = args.get("max_bytes", 2048)
    validate_budget(budget)
    if name == "domdrift_diff":
        result = diff_snapshots(args["old_content"], args["new_content"],
                                fmt=args.get("format", "auto"), max_bytes=budget)
        report = result.report
    else:
        raw = fetch_url(args["url"]) if "url" in args else args["content"]
        if name == "domdrift_init":
            return infer_contract(raw, args.get("format", "auto"), args.get("selects"))
        result = check_contract(args["contract"], raw)
        report = format_repair_bundle(result, budget) if result.exit_code else ""
    payload = {"status": result.status, "exit_code": result.exit_code, "report": report}
    while len(compact(payload).encode()) > budget:
        payload["report"] = payload["report"].rpartition("\n")[0]
    return payload


def _reply(message):
    id_ = None
    try:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            raise _RPCError(-32600, "Invalid JSON-RPC request")
        if "id" not in message:
            return None
        id_ = message["id"]
        if type(id_) not in (int, str):
            id_ = None
            raise _RPCError(-32600, "Invalid request id")
        method, params = message["method"], message.get("params", {})
        if not isinstance(params, dict):
            raise _RPCError(-32602, "Expected object params")
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "domdrift", "version": __version__}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                value = _call(params.get("name"), params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": compact(value)}]}
            except _RPCError:
                raise
            except (ValueError, OSError, RecursionError, OverflowError) as exc:
                result = {"content": [{"type": "text", "text": redact_text(str(exc))}], "isError": True}
        else:
            raise _RPCError(-32601, "Method not found")
        return {"jsonrpc": "2.0", "id": id_, "result": result}
    except _RPCError as exc:
        return {"jsonrpc": "2.0", "id": id_, "error": {"code": exc.code, "message": str(exc)}}


def _body(stream, first):
    length = first.partition(b":")[2].strip()
    if not length.isdigit() or len(length) > 10 or int(length) > _FRAME_LIMIT:
        raise ValueError("Invalid Content-Length")
    for _ in range(32):
        line = stream.readline(8193)
        if line in {b"\r\n", b"\n"}:
            break
        if not line or len(line) > 8192 or b":" not in line:
            raise ValueError("Invalid frame header")
    else:
        raise ValueError("Too many frame headers")
    body = stream.read(int(length))
    if len(body) != int(length):
        raise ValueError("Incomplete Content-Length frame")
    return body


def serve() -> int:
    stream, output = sys.stdin.buffer, sys.stdout.buffer
    while line := stream.readline(_FRAME_LIMIT + 1):
        framed = line.lower().startswith(b"content-length:")
        if len(line) > _FRAME_LIMIT:
            raise ValueError("MCP message exceeds frame size limit")
        if not line.strip():
            continue
        data = _body(stream, line) if framed else line
        try:
            message = json.loads(data)
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = _reply(message)
        if response is not None:
            wire = json.dumps(response, separators=(",", ":")).encode()
            if framed:
                output.write(f"Content-Length: {len(wire)}\r\n\r\n".encode() + wire)
            else:
                output.write(wire + b"\n")
            output.flush()
    return 0
