"""Lossless V3/V4 framing and document-scoped last-writer-wins reduction."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from io import BytesIO
from typing import Iterable, Iterator


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    source: str = ""
    line_no: int | None = None


def normalize_id(value: object) -> str:
    """Canonicalize keyed IDs only. Plain string IDs remain opaque."""
    if isinstance(value, str) and value:
        if not value.lstrip().startswith("["):
            return value
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(value, list) and value:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    raise ValueError("missing or invalid record id")


@dataclass(slots=True)
class LogRecord:
    doc_uuid: str
    type: str
    normalized_id: str
    ticket: int
    client: str
    payload: object
    outer: dict
    source: str
    line_no: int
    byte_offset: int
    raw: bytes

    @property
    def raw_line(self) -> str:
        return self.raw.decode("utf-8")

    @property
    def end_offset(self) -> int:
        return self.byte_offset + len(self.raw)

    @property
    def key(self) -> list:
        if self.normalized_id.startswith("["):
            try:
                return json.loads(self.normalized_id)
            except json.JSONDecodeError:
                pass
        return []

    @property
    def data(self) -> dict:
        return self.payload if isinstance(self.payload, dict) else {}

    @property
    def rank(self) -> tuple[int, str]:
        return self.ticket, self.client

    @property
    def deleted(self) -> bool:
        return self.payload == ""

    def diagnostic(self, code: str, message: str) -> Diagnostic:
        return Diagnostic(code, f"{self.normalized_id}: {message}", self.source, self.line_no)


@dataclass(slots=True)
class DocumentSegment:
    header: LogRecord
    doc_type: str
    edit_version: str
    end_offset: int
    records: list[LogRecord] = field(default_factory=list)

    @property
    def doc_uuid(self) -> str:
        return self.header.doc_uuid

    @property
    def client(self) -> str:
        return self.header.client

    @property
    def start_offset(self) -> int:
        return self.header.byte_offset

    @property
    def source(self) -> str:
        return self.header.source


@dataclass(slots=True)
class Document:
    doc_uuid: str
    doc_type: str
    client: str
    edit_version: str
    segments: list[DocumentSegment]
    records: dict[str, LogRecord]
    max_ticket: int

    @property
    def end_offset(self) -> int:
        """Exclusive byte offset in the last physical segment's source."""
        return self.segments[-1].end_offset

    def of_type(self, *types: str) -> Iterator[LogRecord]:
        return (r for r in self.records.values() if r.type in types)

    @property
    def meta(self) -> dict:
        record = self.records.get("META") or next(self.of_type("META"), None)
        return record.data if record else {}


@dataclass(slots=True)
class ParsedLog:
    segments: list[DocumentSegment]
    documents: dict[str, Document]
    diagnostics: list[Diagnostic]


def _split(raw: bytes) -> tuple[dict, str]:
    # The delimiter may also occur inside a JSON string, even in the outer ID.
    line = raw.decode("utf-8-sig").strip()
    outer, pos = json.JSONDecoder().raw_decode(line)
    tail = line[pos:].lstrip()
    if not isinstance(outer, dict) or not tail.startswith("||"):
        raise ValueError("expected object followed by ||")
    return outer, tail[2:].strip().removesuffix("|").strip()


def parse_segments(data: bytes, source: str, diagnostics: list[Diagnostic]) -> list[DocumentSegment]:
    segments = []
    current = None
    stream = BytesIO(data)
    for line_no, raw in enumerate(stream, 1):
        start = stream.tell() - len(raw)
        if not raw.strip():
            continue
        try:
            outer, body = _split(raw)
            kind = outer["type"]
            if not isinstance(kind, str) or not kind:
                raise ValueError("invalid type")
            if kind == "DOCHEAD":
                if current:
                    current.end_offset = start
                current = None
            payload = json.loads(body) if body else ""
            if kind == "DOCHEAD":
                if not isinstance(payload, dict):
                    raise ValueError("invalid DOCHEAD")
                uuid, doc_type = payload["uuid"], payload["docType"]
                if not all(isinstance(v, str) and v for v in (uuid, doc_type)):
                    raise ValueError("invalid DOCHEAD uuid or docType")
                client = payload.get("client", outer.get("client", ""))
                ticket = outer.get("ticket", payload.get("ticket", 0))
                ident = "DOCHEAD"
            else:
                if current is None:
                    diagnostics.append(Diagnostic("MISSING_DOCHEAD", kind, source, line_no))
                    continue
                uuid = current.doc_uuid
                client = outer.get("client", current.client)
                ticket = outer.get("ticket", 0)
                ident = normalize_id(outer.get("id", kind if kind == "DELETE_DOC" else None))
            if type(ticket) is not int or ticket < 0 or not isinstance(client, str):
                raise ValueError("invalid ticket or client")
            record = LogRecord(uuid, kind, ident, ticket, client, payload, outer,
                               source, line_no, start, raw)
            if kind == "DOCHEAD":
                current = DocumentSegment(record, doc_type, str(payload.get("editVersion", "")), len(data))
                segments.append(current)
            else:
                current.records.append(record)
        except (ValueError, KeyError, RecursionError) as exc:
            diagnostics.append(Diagnostic("DAMAGED_LINE", f"byte {start}: {exc}", source, line_no))
    return segments


def merge_segments(segments: Iterable[DocumentSegment], diagnostics: list[Diagnostic]) -> dict[str, Document]:
    by_uuid = defaultdict(list)
    for segment in segments:
        by_uuid[segment.doc_uuid].append(segment)

    documents = {}
    for uuid, parts in by_uuid.items():
        winners: dict[str, LogRecord] = {}
        max_ticket = 0
        for part in parts:
            max_ticket = max(max_ticket, part.header.ticket)
            for row in part.records:
                max_ticket = max(max_ticket, row.ticket)
                # type is deliberately absent from the key, including tombstones.
                old = winners.get(row.normalized_id)
                if old is not None:
                    if old.type == row.type and old.payload == row.payload:
                        diagnostics.append(row.diagnostic("DUPLICATE_RECORD", "unchanged payload"))
                    elif old.rank == row.rank:
                        diagnostics.append(row.diagnostic("CONFLICTING_RECORD", "same ticket and client"))
                    if (row.rank, row.raw) <= (old.rank, old.raw):
                        continue
                winners[row.normalized_id] = row

        # DELETE_DOC is reversible. A restored document keeps its other live IDs.
        # A header clock alone is not evidence of a new edit.
        marker = max((r for r in winners.values() if r.type == "DELETE_DOC"),
                     key=lambda r: r.rank, default=None)
        live = {k: r for k, r in winners.items() if not r.deleted and r.type != "DELETE_DOC"}
        if marker and (marker.payload is True or
                       isinstance(marker.payload, dict) and marker.data.get("isDelete", True)):
            if not any(r.rank > marker.rank for r in live.values()):
                continue
        last = parts[-1]
        documents[uuid] = Document(uuid, last.doc_type, last.client, last.edit_version,
                                   parts, live, max_ticket)
    return documents


def parse_log(data: bytes | str, source: str = "") -> ParsedLog:
    diagnostics = []
    segments = parse_segments(data.encode() if isinstance(data, str) else data, source, diagnostics)
    return ParsedLog(segments, merge_segments(segments, diagnostics), diagnostics)
