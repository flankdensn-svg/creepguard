"""Local policy for new routed FILLs only. Existing legacy IDs are outside this policy."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

KNOWN_OFFICIAL_SCHEMA_CONFLICT = (
    "t-pcb-fill.json: groupId schema declares string, field description requires numeric 0"
)


def _number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _closed_path(path: list) -> None:
    if not isinstance(path, list) or len(path) < 5 or not all(map(_number, path[:2])):
        raise ValueError("path must start with two coordinates")
    if "C" in path:
        raise ValueError("cubic C commands are prohibited")
    i = 2
    count = 0
    while i < len(path):
        op = path[i]
        i += 1
        if op == "L":
            start = i
            while i < len(path) and _number(path[i]):
                i += 1
            if i == start or (i - start) % 2:
                raise ValueError("missing line endpoint in path")
            count += (i - start) // 2
        elif op in ("ARC", "CARC"):
            if (i + 3 > len(path) or not all(map(_number, path[i:i+3]))
                    or not 0 < abs(path[i]) < 360):
                raise ValueError("invalid arc in path")
            i += 3
            count += 1
        else:
            raise ValueError(f"unsupported path command {op!r}")
    # Decimal input coordinates at the 0.1 mil boundary must compare exactly.
    delta2 = sum((Decimal(str(a)) - Decimal(str(b)))**2 for a, b in zip(path[:2], path[-2:]))
    if count < 2 or delta2 > Decimal("0.01"):
        raise ValueError("path must close within 0.1 mil")


def validate_slot_fill_record(outer: dict, inner: dict) -> None:
    """Raise ValueError on any policy violation. Booleans are never integers here."""
    if not isinstance(outer, dict) or outer.get("type") != "FILL" or not isinstance(inner, dict):
        raise ValueError("expected a FILL record")
    ident = outer.get("id")
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{16}", ident):
        raise ValueError("invalid FILL id")
    if type(outer.get("ticket")) is not int or outer["ticket"] < 1:
        raise ValueError("expected a positive integer ticket")
    for key, value in (("layerId", 12), ("groupId", 0), ("zIndex", -1)):
        if type(inner.get(key)) is not int or inner[key] != value:
            raise ValueError(f"expected integer {key}={value}")
    if inner.get("fillStyle") != "SOLID" or inner.get("locked") is not False:
        raise ValueError("expected an unlocked SOLID fill")
    if not isinstance(inner.get("netName"), str):
        raise ValueError("expected netName string")
    if not _number(inner.get("width")) or inner["width"] < 0:
        raise ValueError("invalid width")
    path = inner.get("path")
    if not isinstance(path, list) or not path:
        raise ValueError("missing path")
    for ring in path if isinstance(path[0], list) else [path]:
        _closed_path(ring)


def run_official_validator(record_line: str) -> dict:
    """Optional cross-check against an installed EasyEDA format skill, with no downloads."""
    node = shutil.which("node")
    script = os.environ.get("LCEDA_VALIDATE_JS") or os.environ.get("CREEPGUARD_VALIDATE_JS")
    if not node or not script or not Path(script).is_file():
        return {"status": "UNMEASURED", "code": "OFFICIAL_VALIDATOR_UNAVAILABLE"}
    outer, pos = json.JSONDecoder().raw_decode(record_line)
    tail = record_line[pos:].rstrip()
    if not tail.startswith("||") or not tail.endswith("|"):
        raise ValueError("invalid FILL framing")
    inner = json.loads(tail[2:-1])
    validate_slot_fill_record(outer, inner)
    try:
        result = subprocess.run([node, script, "--doc", "PCB", "FILL", json.dumps(inner)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "UNMEASURED", "code": "OFFICIAL_VALIDATOR_ERROR", "detail": str(exc)}
    return {"status": "PASS" if result.returncode == 0 else "FAIL", "exit_code": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr}
