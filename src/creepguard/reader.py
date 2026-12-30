"""Read local projects and in-memory snapshots of exported EasyEDA archives."""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PureWindowsPath
from zipfile import ZipFile, ZipInfo

from .log import Diagnostic, Document, DocumentSegment, merge_segments, parse_segments


@dataclass(slots=True)
class LoadedProject:
    project_kind: str
    source_path: Path
    sha256: str
    documents: dict[str, Document]
    raw_sources: dict[str, bytes]
    diagnostics: list[Diagnostic]
    segments: list[DocumentSegment] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    @property
    def source_hashes(self) -> dict[str, str]:
        return {name: hashlib.sha256(data).hexdigest() for name, data in self.raw_sources.items()}


def _local_sources(root: Path) -> dict[str, bytes]:
    files = {}
    for pattern in ("*.eprj3", "sch/*/*.esch2", "pcb/*.epcb2", "*.ecfg", "*.evar"):
        for path in sorted(root.glob(pattern)):
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"source outside project: {path}")
            if path.is_file():
                files[path.relative_to(root).as_posix()] = path.read_bytes()
    if not any(name.lower().endswith(".eprj3") for name in files):
        raise ValueError(f"No .eprj3 project file in {root}")
    return files


def _tree_hash(sources: dict[str, bytes]) -> str:
    """Hash relative UTF-8 names and contents with explicit byte lengths."""
    digest = hashlib.sha256()
    for name, data in sorted(sources.items()):
        for block in (name.encode(), data):
            digest.update(len(block).to_bytes(8, "big"))
            digest.update(block)
    return digest.hexdigest()


def _member_name(info: ZipInfo) -> str:
    name = info.orig_filename.replace("\\", "/")
    path = PureWindowsPath(name)
    if (path.anchor or ":" in name or ".." in path.parts or "\0" in name
            or stat.S_ISLNK(info.external_attr >> 16)):
        raise ValueError(f"unsafe zip member: {name!r}")
    return path.as_posix()


def _archive_sources(snapshot: bytes) -> dict[str, bytes]:
    files = {}
    seen = set()
    with ZipFile(BytesIO(snapshot), "r") as archive:
        for entry in archive.infolist():
            name = _member_name(entry)
            if entry.is_dir():
                continue
            if name.casefold() in seen:
                raise ValueError(f"duplicate zip member: {name!r}")
            seen.add(name.casefold())
            if name.lower().endswith(".epru") or Path(name).name.lower() == "project2.json":
                files[name] = archive.read(entry)
    if not any(name.lower().endswith(".epru") for name in files):
        raise ValueError("archive has no .epru")
    return files


def load_project(path: str | Path) -> LoadedProject:
    source = Path(path)
    if source.is_file() and source.suffix.lower() == ".epro2":
        kind = "epro2"
        snapshot = source.read_bytes()
        sha256 = hashlib.sha256(snapshot).hexdigest()
        sources = _archive_sources(snapshot)
    elif source.is_dir() or (source.is_file() and source.suffix.lower() == ".eprj3"):
        kind = "eprj3"
        sources = _local_sources(source if source.is_dir() else source.parent)
        sha256 = _tree_hash(sources)
    else:
        raise ValueError(f"expected .eprj3 project or .epro2 archive: {source}")

    segments = []
    diagnostics = []
    metadata = {}
    for name, data in sources.items():
        suffix = Path(name).suffix.lower()
        if suffix in (".json", ".eprj3", ".ecfg", ".evar") and (
                suffix == ".json" or data.lstrip().startswith(b"{") or b"||" not in data):
            try:
                value = json.loads(data)
            except (ValueError, RecursionError) as exc:
                if suffix == ".json" or b"||" not in data:
                    diagnostics.append(Diagnostic("INVALID_METADATA", str(exc), name))
                    continue
            else:
                if suffix in (".json", ".eprj3") and isinstance(value, dict):
                    metadata.update(value)
                continue
        segments.extend(parse_segments(data, name, diagnostics))
    if kind == "epro2" and not any(name.lower().endswith(".json") for name in sources):
        diagnostics.append(Diagnostic("MISSING_PROJECT_METADATA", "project2.json"))
    documents = merge_segments(segments, diagnostics)
    return LoadedProject(kind, source, sha256, documents, sources, diagnostics, segments, metadata)
