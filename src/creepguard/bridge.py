"""Token-protected, read-only HTTP access to one local CreepGuard board."""

from __future__ import annotations

import hmac
import json
import math
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, cli
from .plan import PLAN_PROFILES, analyze_slot_position_sensitivity
from .report import PACKAGE_BOUNDARY

_METHODS = {
    "/api/health": "GET",
    "/api/inspect": "POST",
    "/api/inspect-pair": "POST",
    "/api/prepare": "POST",
    "/api/plan-preview": "POST",
}
_MAX_BODY = 64 * 1024
_TOKEN_HEADER = "X-CreepGuard-Token"


class _Bridge(ThreadingHTTPServer):
    def __init__(self, address, project, config, board, token):
        self.project = Path(project).resolve()
        self.config = Path(config).resolve() if config is not None else None
        initial = cli.assess(self.project, self.config, board)
        # Resolve a title (or an implicit selection) only once. Never follow a
        # different PCB that happens to acquire the same title after startup.
        self.board_uuid = initial.board.board_uuid
        self.health = dict(ok=True, version=__version__, read_only=True, write_allowed=False,
                           board_uuid=self.board_uuid, title=initial.board.title,
                           project_kind=initial.project.project_kind)
        self.token = token
        super().__init__(address, _Handler)
        self.url = "http://%s:%d" % self.server_address

    def evaluate(self, route, body):
        if route == "/api/health":
            return self.health
        quick = route == "/api/inspect-pair"
        options = {}
        if quick:
            options = dict(quick_pairs=[(body["net_a"], body["net_b"])], quick_pd=body.get("pd"))
        a = cli.assess(self.project, self.config, self.board_uuid, **options)
        if a.board.board_uuid != self.board_uuid:
            raise cli.OperationError("BOARD_MISMATCH")
        if route == "/api/prepare":
            payload = cli._readiness(a)
        elif route == "/api/plan-preview":
            profile = body.get("profile") or "max_margin"
            plan = a.plan(profile=profile)
            if body.get("offset_stress") is not None and plan and plan.slots:
                sensitivity = analyze_slot_position_sensitivity(
                    a.board, a.targets, plan.slots, fab=a.fab, offset_mm=float(body["offset_stress"]),
                    document=a.doc, isolation_refs=a.isolation_refs)
                payload = cli.preview(a, plan, sensitivity=sensitivity)
            else:
                payload = cli.preview(a, plan)
        else:
            payload = a.inspection()
            payload.update(display_findings=a.display_findings, package_boundary=PACKAGE_BOUNDARY)
        if quick:
            # This ad-hoc pair has no signed domain/requirement, even when a
            # configured assessment of the same board would have one.
            if "UNKNOWN_DOMAIN" not in payload["codes"]:
                payload["codes"].append("UNKNOWN_DOMAIN")
            payload["quick_pair"] = True
        return dict(payload, read_only=True, write_allowed=False)


def _valid_body(route, body):
    if not isinstance(body, dict):
        return False
    if route == "/api/plan-preview":
        profile, offset = body.get("profile"), body.get("offset_stress")
        # Bound integers before conversion to float, even for very large JSON numbers.
        return (body.keys() <= {"profile", "offset_stress"}
                and (profile is None or profile in PLAN_PROFILES)
                and (offset is None or (type(offset) in (int, float)
                                        and 0 < offset <= 5.0 and math.isfinite(offset))))
    if route != "/api/inspect-pair":
        return not body
    a, b = body.get("net_a"), body.get("net_b")
    return (body.keys() <= {"net_a", "net_b", "pd"}
            and all(isinstance(n, str) and n.strip() for n in (a, b)) and a != b
            and body.get("pd") in (None, "PD1", "PD2", "PD3"))


class _Handler(BaseHTTPRequestHandler):
    server: _Bridge
    timeout = 15

    def log_message(self, format, *args):
        # Do not log request targets or data supplied by the caller.
        pass

    def _reply(self, status, payload=None):
        data = b"" if payload is None else json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", f"{_TOKEN_HEADER}, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        if status == 204 and self.headers.get("Access-Control-Request-Private-Network") == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")
        if status == 405:
            self.send_header("Allow", f"{_METHODS[self.path]}, OPTIONS")
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)

    def _dispatch(self):
        if self.path.startswith("/api/") and self.command != "OPTIONS":
            tokens = self.headers.get_all(_TOKEN_HEADER, [])
            if (len(tokens) != 1 or not tokens[0].isascii()
                    or not hmac.compare_digest(tokens[0], self.server.token)):
                return self._reply(401, {"error": "UNAUTHORIZED"})
        # Exact path matching also rejects query strings, including file names.
        if self.path not in _METHODS:
            return self._reply(404, {"error": "NOT_FOUND"})
        if self.command not in ("OPTIONS", _METHODS[self.path]):
            return self._reply(405, {"error": "METHOD_NOT_ALLOWED"})
        sizes = self.headers.get_all("Content-Length", ["0"])
        if ("Transfer-Encoding" in self.headers or len(sizes) != 1
                or not sizes[0].isascii() or not sizes[0].isdigit()):
            return self._reply(400, {"error": "INVALID_LENGTH"})
        digits = sizes[0].lstrip("0") or "0"
        if len(digits) > len(str(_MAX_BODY)) or int(digits) > _MAX_BODY:
            return self._reply(413, {"error": "PAYLOAD_TOO_LARGE"})
        if self.command == "OPTIONS":
            return self._reply(204)
        size = int(digits)
        try:
            raw = self.rfile.read(size)
            body = json.loads(raw.decode("utf-8")) if raw or self.path == "/api/prepare" else {}
            if len(raw) != size or not _valid_body(self.path, body):
                raise ValueError
        except (ValueError, RecursionError):
            return self._reply(400, {"error": "INVALID_REQUEST"})
        try:
            payload = self.server.evaluate(self.path, body)
        except cli.OperationError as exc:
            return self._reply(409, {"error": exc.code})
        except (OSError, ValueError):
            return self._reply(422, {"error": "PROJECT_UNAVAILABLE"})
        except Exception:
            # The HTTP boundary must not disclose local paths or tracebacks.
            return self._reply(500, {"error": "ASSESSMENT_FAILED"})
        self._reply(200, payload)

    # BaseHTTPRequestHandler normally emits HTML/501 for unknown verbs. Route
    # every verb through the same authentication and method allowlist.
    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)


def validate_token(token):
    if (not isinstance(token, str) or not token or not token.isascii()
            or not token.isprintable() or token.strip() != token):
        raise ValueError("Expected a non-empty ASCII token without surrounding spaces")
    return token


def create_server(project, *, config=None, board=None, host="127.0.0.1", port=0, token=None):
    """Bind a server without starting its loop. Port 0 asks the OS for a free port."""
    if host != "127.0.0.1":
        raise ValueError("Only 127.0.0.1 is allowed")
    token = secrets.token_hex(16) if token is None else validate_token(token)
    return _Bridge((host, port), project, config, board, token)
