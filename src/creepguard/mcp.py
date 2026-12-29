"""Synchronous, UTF-8 newline-delimited JSON-RPC transport. No MCP SDK required."""

from __future__ import annotations

import json
import secrets
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from . import __version__, cli

_VERSIONS = ("2024-11-05", "2025-03-26")
_STRING = {"type": "string", "minLength": 1}
_BOOL = {"type": "boolean"}
_PROJECT = {"p": _STRING, "c": _STRING}


def _tool(name, description, properties, *required):
    return {"name": "cg_" + name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": list(required), "additionalProperties": False}}


_TOOLS = [
    _tool("doctor", "Probe Python, schema and the installed native client.", {}),
    _tool("inspect", "Read project geometry and rule findings.", _PROJECT, "p"),
    _tool("plan_fix", "Preview a slot batch without writing.", _PROJECT, "p"),
    _tool("apply_fix", "Apply a reviewed plan only with explicit user confirmation.",
          {"p": _STRING, "planId": _STRING, "confirm_write": _BOOL}, "p", "planId", "confirm_write"),
    _tool("verify", "Recheck geometry. Live DRC requires the session with the target PCB active.",
          {"p": _STRING, "b": _STRING, "native": _BOOL, "require_native_drc": _BOOL,
           "session": _STRING}, "p"),
    _tool("rollback", "Restore an unchanged edit only with explicit user confirmation.",
          {"p": _STRING, "receiptId": _STRING, "confirm_write": _BOOL},
          "p", "receiptId", "confirm_write"),
]
_SCHEMAS = {t["name"]: t["inputSchema"] for t in _TOOLS}


class _InvalidParams(ValueError):
    pass


def _arguments(name, args):
    if not isinstance(name, str) or name not in _SCHEMAS or not isinstance(args, dict):
        raise _InvalidParams("unknown tool or invalid arguments")
    schema = _SCHEMAS[name]
    props = schema["properties"]
    if set(schema["required"]) - args.keys() or args.keys() - props.keys():
        raise _InvalidParams("missing or unexpected argument")
    for k, v in args.items():
        if props[k]["type"] == "boolean":
            if type(v) is not bool:
                raise _InvalidParams(k + " must be boolean")
        elif not isinstance(v, str) or not v.strip() or "\x00" in v:
            raise _InvalidParams(k + " must be a non-empty string")


def _content(response, error=False):
    data = {k: v for k, v in response.items() if k not in ("codes", "geometry")}
    envelope = {k: response[k] for k in ("exit", "geometry", "codes")}
    envelope["data"] = data
    text = json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _rpc_error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


@dataclass(frozen=True)
class _Preview:
    project: Path
    project_sha256: str
    config: Path
    config_sha256: str | None
    serialized_plan: bytes


def _serialize(plan):
    return json.dumps(asdict(plan), sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


class MCPServer:
    """All handles belong to a single stdio session and are never accepted as paths."""

    def __init__(self, allowed_roots=None):
        roots = [Path.cwd()] if allowed_roots is None else allowed_roots
        self.roots = tuple(Path(r).resolve(strict=True) for r in roots)
        if not all(r.is_dir() for r in self.roots):
            raise ValueError("--allow-root must name a directory")
        self.version = None
        self._plans = {}
        self._receipts = {}

    def _path(self, value):
        raw = Path(value).absolute()
        if (".." in PureWindowsPath(value).parts
                or not any(raw.is_relative_to(root) for root in self.roots)):
            raise cli.OperationError("PATH_NOT_ALLOWED")
        path = raw.resolve()
        if not any(path.is_relative_to(root) for root in self.roots):
            raise cli.OperationError("PATH_NOT_ALLOWED")
        return path

    def _project(self, value, config=None):
        p = self._path(value)
        if not (p.is_dir() or (p.is_file() and p.suffix.lower() in (".eprj3", ".epro2"))):
            raise cli.OperationError("INVALID_PROJECT")
        self._path(cli.project_root(p))
        # Also guard the implicit TOML, which may itself be a link.
        self._path(cli.config_file(p, config))
        return p

    def _local(self, path):
        if self._path(path) != path:
            raise cli.OperationError("PATH_NOT_ALLOWED")

    def _plan(self, p, c):
        a = cli.assess(p, c)
        plan = a.plan()
        response = cli.preview(a, plan)
        response["planId"] = None
        if plan and plan.writable() and a.source is not None:
            # A new capability on every preview, even after a byte-identical rollback.
            token = secrets.token_hex(32)
            self._plans[token] = _Preview(p, a.project.sha256, a.config, a.config_sha,
                                           _serialize(plan))
            response["planId"] = token
        elif a.source is None:
            response.update(writable=False, message=cli._ARCHIVE_HINT)
        return response

    def _apply(self, p, token):
        from .reader import load_project

        cli._writable_project(p)
        saved = self._plans.get(token)
        if not saved or saved.project != p:
            raise cli.OperationError("INVALID_OR_REPLAYED_PLAN")
        del self._plans[token]
        self._path(saved.config)
        if (load_project(p).sha256 != saved.project_sha256 or not saved.config.is_file()
                or cli._digest(saved.config) != saved.config_sha256):
            raise cli.OperationError("STALE_FILE")
        a = cli.assess(p, saved.config)
        plan = a.plan()
        if (a.project.sha256 != saved.project_sha256 or a.config_sha != saved.config_sha256
                or not plan or not plan.writable() or _serialize(plan) != saved.serialized_plan):
            raise cli.OperationError("STALE_FILE")
        self._local(a.source)
        self._local(a.source.parent / ".creepguard_backup")
        receipt, response = cli.apply(a, plan)
        self._receipts[receipt.run_id] = (p, receipt)
        response["planId"] = token
        return response

    def _rollback(self, p, ident):
        from .receipt import read_receipt

        entry = self._receipts.get(ident)
        if not entry or p != entry[0]:
            raise cli.OperationError("INVALID_RECEIPT")
        receipt = entry[1]
        for path in (receipt.receipt_path, Path(receipt.source_path), Path(receipt.backup_path)):
            self._local(path)
        if read_receipt(receipt.receipt_path) != receipt:
            raise cli.OperationError("INVALID_RECEIPT")
        restored = cli.rollback(p, receipt.receipt_path)
        del self._receipts[ident]
        return restored

    def _call(self, name, args):
        if name == "cg_doctor":
            return cli.doctor()
        if name in ("cg_apply_fix", "cg_rollback") and args["confirm_write"] is not True:
            raise cli.OperationError("CONFIRM_WRITE_REQUIRED")
        c = self._path(args["c"]) if "c" in args else None
        p = self._project(args["p"], c)
        if name == "cg_inspect":
            return cli.assess(p, c).inspection()
        if name == "cg_plan_fix":
            return self._plan(p, c)
        if name == "cg_apply_fix":
            return self._apply(p, args["planId"])
        if name == "cg_rollback":
            return self._rollback(p, args["receiptId"])
        before = self._path(args["b"]) if "b" in args else None
        if before and (before.is_dir() or before.suffix.lower() != ".json"):
            self._project(before)
        return cli.verify(p, before=before, native_compare=args.get("native", False),
                          require_native_drc=args.get("require_native_drc", False),
                          session_id=args.get("session"))

    def _dispatch(self, method, params):
        if not isinstance(params, dict):
            raise _InvalidParams("params must be an object")
        params = params.copy()
        if not isinstance(params.pop("_meta", {}), dict):
            raise _InvalidParams("invalid _meta")
        if method == "initialize":
            version = params.get("protocolVersion")
            if (not isinstance(version, str) or not version
                    or not isinstance(params.get("capabilities", {}), dict)
                    or not isinstance(params.get("clientInfo", {}), dict)
                    or params.keys() - {"protocolVersion", "capabilities", "clientInfo"}):
                raise _InvalidParams("invalid initialization")
            self.version = version if version in _VERSIONS else _VERSIONS[-1]
            self._plans.clear()
            self._receipts.clear()
            return {"protocolVersion": self.version, "capabilities": {"tools": {}},
                    "serverInfo": {"name": "creepguard", "version": __version__}}
        if method == "ping" and not params:
            return {}
        if method == "tools/list" and not params:
            return {"tools": _TOOLS}
        if method != "tools/call" or params.keys() - {"name", "arguments"}:
            raise _InvalidParams("unexpected parameters")
        name, args = params.get("name"), params.get("arguments", {})
        _arguments(name, args)
        try:
            return _content(self._call(name, args))
        except Exception as exc:
            return _content(cli.failure(exc), error=True)

    def _one(self, request, *, batch=False):
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return _rpc_error(None, -32600, "Invalid Request")
        ident, method = request.get("id"), request.get("method")
        if not isinstance(method, str) or ("id" in request and type(ident) not in (int, str)):
            return _rpc_error(None, -32600, "Invalid Request")
        if "id" not in request:
            # Notifications never execute request-only methods, especially writes.
            return None
        if method not in ("initialize", "ping", "tools/list", "tools/call"):
            return _rpc_error(ident, -32601, "Method not found")
        if method == "initialize" and batch:
            return _rpc_error(ident, -32600, "initialize must be sent alone")
        if self.version is None and method not in ("initialize", "ping"):
            return _rpc_error(ident, -32002, "Not initialized")
        try:
            response = self._dispatch(method, request.get("params", {}))
        except _InvalidParams as exc:
            return _rpc_error(ident, -32602, str(exc))
        return {"jsonrpc": "2.0", "id": ident, "result": response}

    def handle(self, request):
        if not isinstance(request, list):
            return self._one(request)
        if not request or self.version != _VERSIONS[-1]:
            return _rpc_error(None, -32600, "Invalid batch")
        replies = [self._one(item, batch=True) for item in request]
        return [item for item in replies if item is not None] or None


def _invalid_number(value):
    raise ValueError("invalid JSON number")


def _unique_keys(pairs):
    # Contradictory duplicate arguments must never authorize a write.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def serve_stdio(allowed_roots=None, *, stdin=None, stdout=None):
    """Use binary streams to bypass the Windows console code page and CRLF handling."""
    server = MCPServer(allowed_roots)
    reader = sys.stdin.buffer if stdin is None else stdin
    writer = sys.stdout.buffer if stdout is None else stdout
    for line in reader:
        try:
            request = json.loads(line.decode("utf-8"), parse_constant=_invalid_number,
                                 object_pairs_hook=_unique_keys)
            response = server.handle(request)
        except (ValueError, RecursionError):
            response = _rpc_error(None, -32700, "Parse error")
        if response is not None:
            data = json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            writer.write(data.encode("utf-8", "backslashreplace") + b"\n")
            writer.flush()


if __name__ == "__main__":
    serve_stdio()
