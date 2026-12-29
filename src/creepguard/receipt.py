"""Portable evidence for one transaction. Receipt paths never alias a later run."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .schema import validate_slot_fill_record


@dataclass(frozen=True, slots=True)
class Receipt:
    run_id: str
    timestamp: str
    tool_versions: dict
    before_sha256: str
    after_sha256: str
    backup_path: str
    plan_id: str
    rules_snapshot: dict
    geometry: dict
    schema: dict
    cli: dict
    session_cleanup: dict
    commands: list
    drc: dict
    status: str
    exit_code: int
    reasons: list[str]
    evidence_kind: str
    added_records: list[dict]
    source_path: str

    @property
    def receipt_path(self) -> Path:
        return Path(self.backup_path).parent / self.run_id / "receipt.json"


def validate_receipt(receipt: Receipt) -> None:
    for field in ("before_sha256", "after_sha256", "plan_id"):
        value = getattr(receipt, field)
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError(f"invalid {field}")
    if not isinstance(receipt.run_id, str) or not re.fullmatch("[A-Za-z0-9_-]+", receipt.run_id):
        raise ValueError("invalid run_id")
    for field in ("timestamp", "evidence_kind", "source_path", "backup_path"):
        if not isinstance(getattr(receipt, field), str) or not getattr(receipt, field).strip():
            raise ValueError(f"invalid {field}")
    if datetime.fromisoformat(receipt.timestamp).tzinfo is None:
        raise ValueError("timestamp needs a timezone")
    if (type(receipt.exit_code) is not int
            or {"PASS": 0, "FAIL": 1, "UNMEASURED": 2}.get(receipt.status) != receipt.exit_code):
        raise ValueError("inconsistent receipt status")
    for field in ("tool_versions", "rules_snapshot", "geometry", "schema", "cli", "session_cleanup", "drc"):
        if not isinstance(getattr(receipt, field), dict):
            raise ValueError(f"invalid {field}")
    if not all(isinstance(v, list) for v in (receipt.commands, receipt.reasons, receipt.added_records)):
        raise ValueError("expected receipt arrays")
    ids = set()
    previous = None
    for row in receipt.added_records:
        if not isinstance(row, dict):
            raise ValueError("invalid added record")
        validate_slot_fill_record(row.get("outer"), row.get("inner"))
        ticket = row["outer"]["ticket"]
        ident = row["outer"]["id"]
        if ident in ids or (previous is not None and ticket != previous + 1):
            raise ValueError("duplicate id or nonconsecutive ticket")
        ids.add(ident)
        previous = ticket
    if ids and receipt.before_sha256 == receipt.after_sha256:
        raise ValueError("unchanged source with added records")
    json.dumps(asdict(receipt), allow_nan=False)


def _same_receipt(actual: Receipt, expected: Receipt) -> bool:
    # Compare every JSON field, including distinctions such as false vs 0.
    return (json.dumps(asdict(actual), sort_keys=True, allow_nan=False)
            == json.dumps(asdict(expected), sort_keys=True, allow_nan=False))


def write_receipt(path: str | Path, receipt: Receipt) -> None:
    _write_receipt(path, receipt, exclusive=False)


def _write_receipt(path: str | Path, receipt: Receipt, *, exclusive: bool) -> None:
    validate_receipt(receipt)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(asdict(receipt), stream, allow_nan=False, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if tmp.is_symlink() or not _same_receipt(read_receipt(tmp), receipt):
            raise ValueError("receipt verification failed")
        if exclusive:
            # A competing creator must win even if it arrived after CLI preflight.
            try:
                os.link(tmp, path)
            except (AttributeError, NotImplementedError) as exc:
                raise OSError("exclusive receipt copy requires hard link support") from exc
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_receipt(path: str | Path) -> Receipt:
    data = json.loads(Path(path).read_bytes())
    try:
        receipt = Receipt(**data)
        validate_receipt(receipt)
    except TypeError as exc:
        raise ValueError("malformed receipt") from exc
    return receipt
