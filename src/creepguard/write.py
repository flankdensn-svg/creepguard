"""Exclusive, incremental .epcb2 edits and compare-before-restore rollback."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import secrets
import stat
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import shapely

from . import __version__
from .fab import FabProfile
from .log import Document, parse_log
from .plan import KEEP_OUT, FixPlan, Slot, compute_plan_id, document_keep_outs
from .receipt import Receipt, _same_receipt, read_receipt, validate_receipt, write_receipt
from .schema import KNOWN_OFFICIAL_SCHEMA_CONFLICT, run_official_validator, validate_slot_fill_record
from .units import mm_to_pcb

STALE_FILE = "STALE_FILE"


class WriteRefused(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def build_slot_fill_line(slot: Slot, ticket: int, record_id: str) -> str:
    """Two tangent lines and two positive semicircles in PCB mil."""
    (x, y), (u, v) = slot.start, slot.end
    scale = slot.width_mm / (2 * math.dist(slot.start, slot.end))
    dx, dy = (v - y) * scale, (x - u) * scale

    def point(a, b, sign):
        return [mm_to_pcb(a + sign * dx), mm_to_pcb(b + sign * dy)]

    start = point(x, y, 1)
    ring = [*start, "L", *point(u, v, 1), "ARC", 180, *point(u, v, -1),
            "L", *point(x, y, -1), "ARC", 180, *start]
    outer = {"type": "FILL", "id": record_id, "ticket": ticket}
    inner = {"groupId": 0, "layerId": 12, "fillStyle": "SOLID", "zIndex": -1, "locked": False,
             "netName": "", "width": 0, "path": [ring], "isBridgingCopper": False,
             "networkList": [], "refs": []}
    validate_slot_fill_record(outer, inner)
    return "||".join(json.dumps(obj, separators=(",", ":"), allow_nan=False)
                     for obj in (outer, inner)) + "|\n"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unchanged(path: Path, digest: str) -> bool:
    try:
        return not path.is_symlink() and _sha(path.read_bytes()) == digest
    except OSError:
        return False


@contextmanager
def _locked(path: Path):
    if path.suffix.lower() != ".epcb2" or path.is_symlink():
        raise WriteRefused("INVALID_SOURCE")
    lock = path.with_name(path.name + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise WriteRefused("LOCKED") from exc
    try:
        yield
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)


def _sync(stream, data: bytes) -> None:
    stream.write(data)
    stream.flush()
    os.fsync(stream.fileno())


@contextmanager
def _staged(path: Path, data: bytes):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            _sync(stream, data)
        os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        if tmp.read_bytes() != data:
            raise WriteRefused("TEMP_VERIFY_FAILED")
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def _replace_verified(tmp: Path, path: Path, digest: str) -> None:
    """Check the staged bytes again after all potentially slow preconditions."""
    if not _unchanged(tmp, digest):
        raise WriteRefused("TEMP_VERIFY_FAILED")
    os.replace(tmp, path)


def _target(data: bytes, uuid: str) -> Document:
    parsed = parse_log(data)
    if any(d.code != "DUPLICATE_RECORD" for d in parsed.diagnostics):
        raise WriteRefused("INVALID_LOG")
    doc = parsed.documents.get(uuid)
    if doc is None or doc.doc_type != "PCB":
        raise WriteRefused("INVALID_TARGET_DOCUMENT")
    return doc


def _new_lines(doc: Document, slots: tuple[Slot, ...], ticket: int) -> list[str]:
    # Even a tombstoned ID must not be resurrected by a new cut.
    used = {r.normalized_id for segment in doc.segments for r in segment.records}
    lines = []
    for i, slot in enumerate(slots, 1):
        ident = secrets.token_hex(8)
        if ident in used:
            raise WriteRefused("ID_COLLISION")
        used.add(ident)
        lines.append(build_slot_fill_line(slot, ticket + i, ident))
    return lines


def _insert(data: bytes, offset: int, lines: list[str]) -> bytes:
    prefix = data[:offset]
    separator = b"" if prefix.endswith(b"\n") else b"\n"
    return prefix + separator + "".join(lines).encode() + data[offset:]


def _verify_receipt_edit(receipt: Receipt, original: bytes) -> None:
    """Only undo a replayable slot insertion, even if both supplied hashes match."""
    uuid = receipt.geometry.get("board_uuid")
    doc = _target(original, uuid)
    slots = tuple(Slot(**s) for s in receipt.geometry.get("slots", []))
    if (not slots or len(slots) != len(receipt.added_records)
            or compute_plan_id(receipt.before_sha256, uuid, slots, receipt.rules_snapshot) != receipt.plan_id):
        raise WriteRefused("INVALID_RECEIPT")
    lines = []
    for slot, row in zip(slots, receipt.added_records):
        outer = row["outer"]
        line = build_slot_fill_line(slot, outer["ticket"], outer["id"])
        if list(map(json.loads, line[:-2].split("||"))) != [outer, row["inner"]]:
            raise WriteRefused("INVALID_RECEIPT")
        lines.append(line)
    if _sha(_insert(original, doc.end_offset, lines)) != receipt.after_sha256:
        raise WriteRefused("INVALID_RECEIPT")


def _verify_insertion(tmp: Path, original: bytes, doc: Document, lines: list[str],
                      ticket: int, slots: tuple[Slot, ...]) -> list[dict]:
    data = tmp.read_bytes()
    updated = _target(data, doc.doc_uuid)
    offset = doc.end_offset
    if data[:offset] != original[:offset] or data[updated.end_offset:] != original[offset:]:
        raise WriteRefused("SOURCE_BYTES_CHANGED")
    added = [r for r in updated.segments[-1].records if r.byte_offset >= offset]
    if [r.raw_line for r in added] != lines:
        raise WriteRefused("RECORD_VERIFY_FAILED")
    for i, (row, expected) in enumerate(zip(added, slots, strict=True), 1):
        validate_slot_fill_record(row.outer, row.payload)
        actual = Slot.from_fill_path(row.data["path"])
        if (actual is None or abs(actual.width_mm - expected.width_mm) > 1e-9
                or actual.axis.hausdorff_distance(expected.axis) > 1e-9):
            raise WriteRefused("SLOT_GEOMETRY_CHANGED")
        if row.ticket != ticket + i or updated.records.get(row.normalized_id) is not row:
            raise WriteRefused("RECORD_VERIFY_FAILED")
    return [{"outer": r.outer, "inner": r.payload} for r in added]


def _receipt(path: Path, plan: FixPlan, backup: Path, run: str, now: datetime,
             digest: str, records: list[dict], official: list[dict]) -> Receipt:
    geometry = {"board_uuid": plan.board_uuid, "slots": [asdict(s) for s in plan.slots]}
    for key in ("before", "before_nominal", "after_nominal", "after_worst", "counterfactuals",
                "shift_suggestions", "diagnostics"):
        geometry[key] = [asdict(item) for item in getattr(plan, key)]
    return Receipt(
        run_id=run, timestamp=now.isoformat(), source_path=str(path.resolve()),
        tool_versions={"creepguard": __version__, "python": platform.python_version(),
                       "shapely": shapely.__version__},
        before_sha256=plan.board_sha256, after_sha256=digest, backup_path=str(backup.resolve()),
        plan_id=plan.plan_id, rules_snapshot=plan.rules_snapshot,
        geometry=json.loads(json.dumps(geometry, allow_nan=False)),
        schema={"local": "PASS", "official": official, "known_conflict": KNOWN_OFFICIAL_SCHEMA_CONFLICT},
        cli={"status": "UNMEASURED", "code": "NOT_RUN"}, session_cleanup={"status": "NO_SESSION"},
        commands=[{"operation": "apply_fix_plan", "source": str(path.resolve())}],
        drc={"status": "UNMEASURED", "code": "NOT_RUN"},
        status="PASS", exit_code=0, reasons=[], evidence_kind="LOCAL_GEOMETRY",
        added_records=records,
    )


def apply_fix_plan(epcb2_path: str | Path, plan: FixPlan, *, backup_dir: str | Path | None = None,
                   doc_end_offset: int | None = None, max_ticket: int | None = None) -> Receipt:
    """Only call after authorization. The returned receipt has a unique receipt_path."""
    return _apply_fix_plan(epcb2_path, plan, backup_dir=backup_dir,
                           doc_end_offset=doc_end_offset, max_ticket=max_ticket, check_snapshot=None)


def _apply_fix_plan(epcb2_path: str | Path, plan: FixPlan, *, backup_dir: str | Path | None,
                    doc_end_offset: int | None, max_ticket: int | None,
                    check_snapshot: Callable[[], None] | None) -> Receipt:
    if not plan.writable():
        raise WriteRefused("PLAN_NOT_WRITABLE")
    path = Path(epcb2_path)
    with _locked(path):
        original = path.read_bytes()
        if _sha(original) != plan.board_sha256:
            raise WriteRefused(STALE_FILE)
        doc = _target(original, plan.board_uuid)
        # Always recheck the physical document, even for callers that had
        # only the reduced BoardIR when planning.
        try:
            regions = document_keep_outs(doc)
        except ValueError as exc:
            raise WriteRefused(KEEP_OUT) from exc
        fab = FabProfile(**plan.rules_snapshot["fab"])
        if any(s.axis.distance(g) <= s.sweep_radius(fab) for g in regions for s in plan.slots):
            raise WriteRefused(KEEP_OUT)
        offset = doc.end_offset
        if doc_end_offset is not None and (type(doc_end_offset) is not int or doc_end_offset != offset):
            raise WriteRefused("INVALID_DOC_OFFSET")
        ticket = doc.max_ticket if max_ticket is None else max_ticket
        if type(ticket) is not int or ticket < doc.max_ticket:
            raise WriteRefused("INVALID_TICKET")
        folder = Path(backup_dir) if backup_dir is not None else path.parent / ".creepguard_backup"
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        run = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + secrets.token_hex(4)
        backup = folder / f"{path.name}.{run}.bak"
        with backup.open("xb") as stream:
            _sync(stream, original)
        if not _unchanged(backup, plan.board_sha256):
            raise WriteRefused("BACKUP_VERIFY_FAILED")
        lines = _new_lines(doc, plan.slots, ticket)
        updated = _insert(original, offset, lines)
        after = _sha(updated)
        with _staged(path, updated) as tmp:
            records = _verify_insertion(tmp, original, doc, lines, ticket, plan.slots)
            official = [run_official_validator(line) for line in lines]
            receipt = _receipt(path, plan, backup, run, now, after, records, official)
            validate_receipt(receipt)
            if not _unchanged(backup, plan.board_sha256):
                raise WriteRefused(STALE_FILE)
            # Validation can take seconds. Recheck the project under the PCB lock.
            if check_snapshot is not None:
                check_snapshot()
            if not _unchanged(path, plan.board_sha256):
                raise WriteRefused(STALE_FILE)
            _replace_verified(tmp, path, after)
            try:
                if not _unchanged(path, after):
                    raise WriteRefused(STALE_FILE)
                write_receipt(receipt.receipt_path, receipt)
            except Exception:
                # A failed receipt must not leave an untraceable edit. Never
                # undo a third party's concurrent change, even on this path.
                with _staged(path, original) as restore:
                    if _unchanged(path, after):
                        _replace_verified(restore, path, plan.board_sha256)
                raise
            return receipt


def rollback_from_receipt(epcb2_path: str | Path, receipt_path: str | Path) -> dict:
    return _rollback_from_receipt(epcb2_path, receipt_path, expected_receipt=None)


def _rollback_from_receipt(epcb2_path: str | Path, receipt_path: str | Path, *,
                           expected_receipt: Receipt | None) -> dict:
    path = Path(epcb2_path)
    stale = {"status": "REFUSED", "code": STALE_FILE}
    with _locked(path):
        try:
            receipt = read_receipt(receipt_path)
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            if expected_receipt is None:
                raise
            raise WriteRefused("INVALID_RECEIPT") from exc
        if expected_receipt is not None and not _same_receipt(receipt, expected_receipt):
            raise WriteRefused("INVALID_RECEIPT")
        backup = Path(receipt.backup_path)
        if (path.resolve() != Path(receipt.source_path) or not _unchanged(path, receipt.after_sha256)
                or not _unchanged(backup, receipt.before_sha256)):
            return stale
        original = backup.read_bytes()
        if _sha(original) != receipt.before_sha256:
            return stale
        _verify_receipt_edit(receipt, original)
        with _staged(path, original) as tmp:
            if not _unchanged(backup, receipt.before_sha256) or not _unchanged(path, receipt.after_sha256):
                return stale
            _replace_verified(tmp, path, receipt.before_sha256)
        if not _unchanged(path, receipt.before_sha256):
            raise WriteRefused("RESTORE_VERIFY_FAILED")
        return {"status": "RESTORED", "sha256": receipt.before_sha256}
