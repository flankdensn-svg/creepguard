"""Read-only verification of JLCEDA outline and drill exports, in millimetres.

Only the routed contours and G85 slots are manufacturing evidence. Conductors,
rules and cuts outside the scope of the receipt still come from the assessment.
"""

from __future__ import annotations

import hashlib
import math
import re
import zlib
from collections import defaultdict
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import networkx as nx
from shapely import STRtree
from shapely.affinity import translate
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon

from .creep import SlotInput
from .model import XY
from .plan import Slot, _existing_cuts
from .reader import _member_name
from .report import _board_slots

_MEMBER_LIMIT = 16 * 1024**2
_PACKAGE_LIMIT = 64 * 1024**2
_SNAP = 0.01
_SAGITTA = 0.002
_EPS = 1e-10  # floating-point noise at inclusive comparison boundaries


def _load(path: Path, result: dict) -> tuple[bytes, dict[str, bytes]]:
    """Hash and parse a single bounded snapshot. Never extract to disk."""
    suffix = path.suffix.lower()
    if suffix not in (".zip", ".gko", ".gm1"):
        raise ValueError("expected .zip, .gko or .gm1")
    limit = _PACKAGE_LIMIT if suffix == ".zip" else _MEMBER_LIMIT
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("manufacturing file too large")
    result["fab_sha256"] = hashlib.sha256(raw).hexdigest()
    name, gko, drills = path.name, raw, {}
    if suffix == ".zip":
        with ZipFile(BytesIO(raw)) as archive:
            members = {}
            seen = set()
            total = 0
            if len(archive.infolist()) > 512:
                raise ValueError("too many zip members")
            for info in archive.infolist():
                key = _member_name(info)
                total += info.file_size
                if (key.casefold() in seen or info.flag_bits & 1
                        or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or info.file_size > _MEMBER_LIMIT or total > _PACKAGE_LIMIT
                        or info.file_size > info.compress_size * 200):
                    raise ValueError("unsafe, oversized or duplicate zip member")
                seen.add(key.casefold())
                if not info.is_dir():
                    members[key] = info
            choices = ([n for n in members if Path(n).name.lower() == "gerber_boardoutlinelayer.gko"]
                       or [n for n in members if n.lower().endswith(".gko")]
                       or [n for n in members if n.lower().endswith(".gm1")])
            if len(choices) != 1:
                raise ValueError("missing or ambiguous outline layer")
            name, = choices
            gko = archive.read(members[name])
            drills = {n: archive.read(members[n]) for n in sorted(members)
                      if n.lower().endswith(".drl")}
    result.update(gko_file=name, gko_sha256=hashlib.sha256(gko).hexdigest())
    return gko, drills


def _text(data: str | bytes) -> str:
    return data.decode("utf-8-sig") if isinstance(data, bytes) else data


def _fixed(value: str, digits: tuple[int, int], trailing: bool, scale: float) -> float:
    whole, places = digits
    raw = value.lstrip("+-")
    if len(raw) > whole + places:
        raise ValueError("coordinate exceeds declared format")
    if trailing:
        raw = raw.ljust(whole + places, "0")
    return (-1 if value.startswith("-") else 1) * int(raw) * scale / 10**places


@dataclass(frozen=True)
class _Edge:
    start: XY
    end: XY
    center: XY | None = None
    sweep: float = 0.0

    def reverse(self):
        return _Edge(self.end, self.start, self.center, -self.sweep)

    def points(self):
        """Include the endpoint, reserving part of the chord error for rounding."""
        if self.center is not None:
            cx, cy = self.center
            r = math.dist(self.start, self.center)
            error = _SAGITTA - abs(r - math.dist(self.end, self.center))
            if error <= 0:
                raise ValueError("inconsistent arc radii")
            step = min(math.pi / 2, 4 * math.asin(math.sqrt(min(1, error / (2 * r)))))
            # Multiples of four retain the extrema of axis-aligned half/full circles.
            count = 4 * math.ceil(abs(self.sweep) / (4 * step))
            first = math.atan2(self.start[1] - cy, self.start[0] - cx)
            for i in range(1, count):
                angle = first + self.sweep * i / count
                yield cx + r * math.cos(angle), cy + r * math.sin(angle)
        yield self.end


def _arc(start, end, offset, mode, grid):
    cx, cy = center = (start[0] + offset[0], start[1] + offset[1])
    r = math.dist(start, center)
    if not r or abs(r - math.dist(end, center)) > 2 * grid + _EPS:
        raise ValueError("invalid arc center or radius")
    first = math.atan2(start[1] - cy, start[0] - cx)
    last = math.atan2(end[1] - cy, end[0] - cx)
    sign = -1 if mode == 2 else 1
    sweep = math.tau if start == end else (sign * (last - first)) % math.tau
    if not sweep:
        raise ValueError("degenerate arc")
    return _Edge(start, end, center, sign * sweep)


_BLOCK = re.compile(r"\s*(?:%([^%*]+)\*\s*%|([^%*]+)\*)")
_DRAW = re.compile(r"(?:G0?([123]))?(?:X([+-]?[0-9]+))?(?:Y([+-]?[0-9]+))?"
                   r"(?:I([+-]?[0-9]+))?(?:J([+-]?[0-9]+))?(?:D0?([12]))?")


def _gerber_edges(text: str) -> tuple[list[_Edge], float]:
    edges = []
    scale = digits = current = operation = None
    multi = trailing = ended = False
    mode = 1
    pos = 0
    text = text.strip()
    while pos < len(text):
        block = _BLOCK.match(text, pos)
        if not block or ended:
            raise ValueError("malformed or trailing Gerber block")
        pos = block.end()
        parameter, command = block.groups()
        if parameter is not None:
            p = parameter.strip()
            fs = re.fullmatch(r"FS([LT])AX([0-9])([0-9])Y([0-9])([0-9])", p)
            if fs and digits is None:
                trailing = fs[1] == "T"
                digits = ((int(fs[2]), int(fs[3])), (int(fs[4]), int(fs[5])))
                if any(not sum(pair) for pair in digits):
                    raise ValueError("empty coordinate format")
            elif p in ("MOMM", "MOIN") and scale is None:
                scale = 1.0 if p == "MOMM" else 25.4
            elif not re.fullmatch(r"ADD[0-9]+[A-Za-z_.$][^%*]*|LP[DC]|T[FADO][^%*]*", p):
                raise ValueError("unsupported Gerber parameter")
            continue
        cmd = command.strip()
        if re.fullmatch(r"G0?4(?![0-9]).*", cmd, re.S) or re.fullmatch(
                r"G54|(?:G54)?D0*[1-9][0-9]+", cmd):
            continue
        if cmd == "M02":
            ended = True
            continue
        if cmd == "G75":
            multi = True
            continue
        draw = _DRAW.fullmatch(cmd)
        if not draw or not cmd:
            raise ValueError("unsupported Gerber operation")
        g, x, y, i, j, d = draw.groups()
        if g:
            mode = int(g)
        if d:
            operation = int(d)
        if not any((x, y, i, j)):
            continue
        if not digits or not scale or not operation:
            raise ValueError("missing FS, MO or D operation")
        grid = scale * math.hypot(*(10**-places for _, places in digits))
        if current is None and (operation != 2 or not x or not y):
            raise ValueError("missing initial absolute move")
        end = tuple(_fixed(v, digits[k], trailing, scale) if v else current[k]
                    for k, v in enumerate((x, y)))
        if operation == 1 and mode in (2, 3):
            if not multi or not (i or j):
                raise ValueError("expected G75 with I/J offset")
            offset = tuple(_fixed(v, digits[k], trailing, scale) if v else 0
                           for k, v in enumerate((i, j)))
            edges.append(_arc(current, end, offset, mode, grid))
        elif i or j:
            raise ValueError("unexpected I/J offset")
        elif operation == 1 and current != end:
            edges.append(_Edge(current, end))
        current = end
        if len(edges) > 50_000:
            raise ValueError("too many outline segments")
    if not ended or not edges:
        raise ValueError("missing Gerber outline or M02")
    return edges, grid


def _rings(edges: list[_Edge]):
    """Join exact endpoints first. Only dangling ends may snap to a neighbour."""
    incident = defaultdict(list)
    for index, edge in enumerate(edges):
        incident[edge.start].append((index, edge))
        incident[edge.end].append((index, edge.reverse()))
    if any(len(v) > 2 for v in incident.values()):
        raise ValueError("branched contour")
    loose = [p for p, v in incident.items() if len(v) == 1]
    if loose:
        tree = STRtree([Point(p) for p in loose])
        for i, p in enumerate(loose):
            nearby = tree.query(Point(p), predicate="dwithin", distance=_SNAP + _EPS)
            if len(nearby) != 2:
                raise ValueError("open or ambiguous contour")
            other = next(j for j in nearby if j != i)
            incident[p].append(incident[loose[other]][0])
    used = set()
    for index, edge in enumerate(edges):
        if index in used:
            continue
        ring = []
        while index not in used:
            used.add(index)
            ring.append(edge)
            a, b = incident[edge.end]
            index, edge = b if a[0] == index else a
        if math.dist(ring[-1].end, ring[0].start) > _SNAP + _EPS:
            raise ValueError("open contour")
        yield ring


def _capsule(ring: list[_Edge], grid: float) -> Slot | None:
    """Recover the actual cutter from the two I/J radii and tangent lines."""
    if len(ring) != 4:
        return None
    if ring[0].center is None:
        ring = ring[1:] + ring[:1]
    a, u, b, v = ring
    if u.center or v.center or a.sweep * b.sweep <= 0:
        return None
    length = math.dist(a.center, b.center)
    if not length:
        return None
    r = math.dist(a.start, a.center)
    s = math.dist(b.start, b.center)
    width = round(r + s, 12)
    sign = 1 if a.sweep > 0 else -1
    nx = sign * (a.center[1] - b.center[1]) / length
    ny = sign * (b.center[0] - a.center[0]) / length
    tol = min(_SNAP, 4 * grid + _EPS)
    if abs(r - s) > tol:
        return None
    for arc, line, side in ((a, u, 1), (b, v, -1)):
        cx, cy = arc.center
        dx, dy = nx * side * width / 2, ny * side * width / 2
        if (math.dist(arc.start, (cx + dx, cy + dy)) > tol
                or math.dist(arc.end, (cx - dx, cy - dy)) > tol
                or math.dist(arc.end, line.start) > tol
                or math.dist(line.end, b.start if side == 1 else a.start) > tol):
            return None
    # A rounded I/J vector can put a nominal micron-sized cutter just below
    # the X + tolerance boundary. Only remove noise within one grid diagonal.
    micron = round(width, 3)
    if micron and abs(micron - width) <= min(grid, 0.0005):
        width = micron
    return Slot(a.center, b.center, width)


class Contour(NamedTuple):
    polygon: Polygon
    slot: Slot | None


class GkoContours(NamedTuple):
    outline: Polygon
    cutouts: list[Contour]


def parse_gko_contours(data: str | bytes) -> GkoContours:
    edges, grid = _gerber_edges(_text(data))
    contours = []
    remaining = 100_000
    for ring in _rings(edges):
        vertices = []
        for edge in ring:
            for point in edge.points():
                remaining -= 1
                if remaining < 0:
                    raise ValueError("too many contour vertices")
                vertices.append(point)
        polygon = Polygon(vertices)
        if not polygon.is_valid or polygon.area <= 0:
            raise ValueError("invalid outline contour")
        contours.append(Contour(polygon, _capsule(ring, grid)))
    outer = max(contours, key=lambda c: c.polygon.area)
    cuts = [c for c in contours if c is not outer]
    if any(not outer.polygon.contains(c.polygon) for c in cuts):
        raise ValueError("multiple board outlines")
    return GkoContours(outer.polygon, cuts)


class DrillSlots(NamedTuple):
    plated_slots: list[Slot]
    non_plated_slots: list[Slot]


_NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_DRILL_POINT = re.compile(rf"(?:X([+-]?{_NUMBER}))?(?:Y([+-]?{_NUMBER}))?")


def parse_excellon_slots(data: str | bytes, filename: str = "") -> DrillSlots:
    """Read absolute Excellon hits (modal X/Y) and straight G85 cutter axes."""
    name = Path(filename).name.upper()
    plated = "PTH" in name and "NPTH" not in name
    scale = digits = current = tool = header = None
    trailing = ended = False
    diameters = {}
    slots = []

    def position(words, previous):
        match = _DRILL_POINT.fullmatch(words)
        if not match or not scale:
            raise ValueError("invalid drill coordinate or missing unit")
        point = []
        for k, word in enumerate(match.groups()):
            if word is None:
                if previous is None:
                    raise ValueError("missing drill coordinate")
                point.append(previous[k])
            elif "." in word:
                point.append(float(word) * scale)
            else:
                point.append(_fixed(word, digits, trailing, scale))
        return tuple(point)

    for raw in _text(data).splitlines():
        line, _, comment = raw.upper().partition(";")
        line = line.strip()
        comment = comment.strip().replace(" ", "")
        if comment.startswith("TYPE="):
            if (comment not in ("TYPE=PLATED", "TYPE=NON_PLATED")
                    or header and comment != header):
                raise ValueError("unclear drill plating")
            header = comment
            plated = header == "TYPE=PLATED"
        if not line:
            continue
        if ended or len(line) > 256:
            raise ValueError("invalid drill block")
        if line in ("M48", "%", "M95", "G90", "G05", "ICI,OFF"):
            continue
        if line == "M30":
            ended = True
            continue
        unit = re.fullmatch(r"(METRIC|INCH)(?:,(LZ|TZ))?(?:,(0+)\.(0+))?", line)
        if unit and scale is None:
            metric = unit[1] == "METRIC"
            scale = 1.0 if metric else 25.4
            trailing = unit[2] == "TZ"
            digits = ((len(unit[3]), len(unit[4])) if unit[3]
                      else (3, 3) if metric else (2, 4))
            continue
        if line in ("M71", "M72") and scale == (1.0 if line == "M71" else 25.4):
            continue
        selection = re.fullmatch(rf"T([0-9]+)(?:C({_NUMBER}))?", line)
        if selection:
            tool = int(selection[1])
            if selection[2]:
                if not scale or tool in diameters or not tool:
                    raise ValueError("invalid drill tool definition")
                diameters[tool] = float(selection[2]) * scale
            continue
        start, g85, end = line.partition("G85")
        current = position(start, current)
        if g85:
            if tool not in diameters or not end:
                raise ValueError("missing G85 tool or endpoint")
            target = position(end, current)
            slots.append(Slot(current, target, diameters[tool]))
            current = target
    if not scale:
        raise ValueError("missing drill units")
    return DrillSlots(slots, []) if plated else DrillSlots([], slots)


class Registration(NamedTuple):
    origin_offset_mm: XY
    outline_hausdorff_mm: float
    outline_relative_area_diff: float


def register_outline(board: Polygon, outline: Polygon) -> Registration:
    dx, dy = (b - g for b, g in zip(board.bounds[:2], outline.bounds[:2]))
    aligned = translate(outline, dx, dy)
    return Registration((dx, dy), board.hausdorff_distance(aligned),
                        abs(board.area - aligned.area) / board.area)


@dataclass(frozen=True)
class _Actual:
    source: str
    axis: LineString | Point
    width_mm: float
    polygon: Polygon | None = None

    @classmethod
    def round_slot(cls, source, slot, offset):
        return cls(source, translate(slot.axis, *offset), slot.width_mm)

    @classmethod
    def cutout(cls, source, contour, offset):
        if contour.slot:
            return cls.round_slot(source, contour.slot, offset)
        # The oriented envelope estimates the axis and width for comparison.
        # Keep the actual contour, including any deformation, for subtraction.
        poly = translate(contour.polygon, *offset)
        box = poly.minimum_rotated_rectangle
        a, b, c = list(box.exterior.coords)[:3]
        long, short = sorted((a, c), key=lambda p: math.dist(b, p), reverse=True)
        length, width = math.dist(b, long), math.dist(b, short)
        x, y = box.centroid.coords[0]
        scale = (length - width) / (2 * length)
        dx, dy = (long[0] - b[0]) * scale, (long[1] - b[1]) * scale
        axis = (LineString([(x - dx, y - dy), (x + dx, y + dy)])
                if length - width > _EPS else Point(x, y))
        return cls(source, axis, width, poly)

    def gap(self, slot):
        if self.polygon is not None:
            return max(0.0, self.polygon.distance(slot.axis) - slot.width_mm / 2)
        return max(0.0, self.axis.distance(slot.axis) - (self.width_mm + slot.width_mm) / 2)

    def geometry(self):
        return dict(start=self.axis.coords[0], end=self.axis.coords[-1], width_mm=self.width_mm,
                    kind="polygon" if self.polygon is not None else "capsule")

    def cut(self, sid, tol, *, position_err_mm=0.0):
        geom = self.axis if self.polygon is None else self.polygon
        return SlotInput(sid, geom, self.width_mm, self.polygon is None, tol,
                         position_err_mm=position_err_mm)


def _compare(slot: Slot, actual: _Actual) -> dict:
    width = actual.width_mm - slot.width_mm
    length = actual.axis.length - slot.axis.length
    axis = actual.axis.hausdorff_distance(slot.axis)
    shape = None
    if actual.polygon is not None:
        # A rectangular notch or constriction can preserve all box dimensions.
        ideal = slot.axis.buffer(slot.width_mm / 2, quad_segs=32)
        shape = actual.polygon.exterior.hausdorff_distance(ideal.exterior)
    codes = []
    if abs(width) > 0.02 + _EPS:
        codes.append("FAB_SLOT_WIDTH_MISMATCH")
    if max(axis, abs(length), shape or 0) > 0.05 + _EPS:
        codes.append("FAB_SLOT_GEOMETRY_MISMATCH")
    return dict(source=actual.source, expected=asdict(slot), actual=actual.geometry(),
                width_delta_mm=width, length_delta_mm=length, axis_hausdorff_mm=axis,
                contour_hausdorff_mm=shape, codes=codes, status="FAIL" if codes else "PASS")


def _match(expected: dict[str, Slot], actual: list[_Actual]):
    """Maximize the number of nearby one-to-one pairs, then minimize total error."""
    graph = nx.Graph()
    for sid, slot in sorted(expected.items()):
        for index, cut in enumerate(actual):
            if cut.gap(slot) > 0.10 + _EPS:
                continue
            row = _compare(slot, cut)
            cost = (row["axis_hausdorff_mm"] + abs(row["length_delta_mm"])
                    + abs(row["width_delta_mm"]) + (row["contour_hausdorff_mm"] or 0))
            # Stable insertion order and integer weights avoid float tie-breaking.
            graph.add_edge(sid, index, weight=-round(cost * 1e9), row=row)
    pairs = nx.max_weight_matching(graph, maxcardinality=True)
    matched = {a: b for u, v in pairs for a, b in ((u, v), (v, u)) if a in expected}
    return {sid: (actual[matched[sid]], graph[sid][matched[sid]]["row"])
            for sid in expected if sid in matched}


def verify_fab_slots(a, fab, *, receipt=None) -> dict:
    """Compare with the CLI-validated receipt or all recognized layer-12 slots."""
    from .cli import _measure, _state, _without

    codes = []
    result = dict(status="UNMEASURED", codes=codes, fab_sha256=None, gko_sha256=None,
                  gko_file=None, drill_files=[], matches=[], missing_slots=[],
                  plated_conflicts=[], fab_findings=[], units="um")
    try:
        gko, drills = _load(Path(fab), result)
        result["drill_files"] = list(drills)
        outline, contours = parse_gko_contours(gko)
        if a.board.outline is None:
            codes.append("MISSING_OUTLINE")
            return result
        reg = register_outline(a.board.outline, outline)
        result.update(reg._asdict())
        if (reg.outline_hausdorff_mm > 0.10 + _EPS
                or reg.outline_relative_area_diff > 0.01 + _EPS):
            codes.append("FAB_OUTLINE_MISMATCH")
            result["status"] = "FAIL"
            return result
        offset = reg.origin_offset_mm
        actual = [_Actual.cutout(result["gko_file"], c, offset) for c in contours]
        plated = []
        for name, data in drills.items():
            pth, npth = parse_excellon_slots(data, name)
            plated.extend(_Actual.round_slot(name, s, offset) for s in pth)
            actual.extend(_Actual.round_slot(name, s, offset) for s in npth)
    except (ValueError, OSError, BadZipFile, EOFError, NotImplementedError, zlib.error,
            GEOSException, OverflowError) as exc:
        codes.append("FAB_FORMAT_UNSUPPORTED")
        result["message"] = str(exc)
        return result

    if receipt is not None:
        expected = {row["outer"]["id"]: Slot(**slot) for row, slot in zip(
            receipt.added_records, receipt.geometry["slots"], strict=True)}
    else:
        expected = _board_slots(a.board, a.fab, a.doc)
    result.update(expected_slot_count=len(expected), actual_slot_count=len(actual),
                  plated_slot_count=len(plated))
    if not expected:
        codes.append("NO_EXPECTED_SLOTS")
        return result
    for hole in plated:
        for sid, slot in expected.items():
            gap = hole.gap(slot)
            if gap <= 0.10 + _EPS:
                result["plated_conflicts"].append(dict(slot_id=sid, source=hole.source,
                                                       gap_mm=gap, actual=hole.geometry()))
    if result["plated_conflicts"]:
        codes.append("FAB_PLATED_SLOT")

    matched = _match(expected, actual)
    # Even a missing cut must disappear from the board used by the solver.
    cuts = _existing_cuts(_without(a.board, expected), a.fab, a.doc)
    for sid in expected:
        if sid not in matched:
            result["missing_slots"].append(sid)
            codes.append("FAB_SLOT_MISSING")
            continue
        cut, row = matched[sid]
        result["matches"].append(dict(slot_id=sid, **row))
        codes.extend(row["codes"])
        cuts.append(cut.cut(sid, a.fab.slot_width_tol_mm, position_err_mm=a.fab.position_err_mm or 0.0))

    findings, _ = _measure(a.board, a.targets, a.doc, a.fab, [], cuts=cuts)
    result["fab_findings"] = findings
    measured = _state(f["state"] for f in findings)
    if measured == "FAIL":
        codes.append("FAB_CREEPAGE_FAIL")
    result["status"] = "FAIL" if codes else measured
    if not findings:
        codes.append("NO_TARGETS")
    result["codes"] = list(dict.fromkeys(codes))
    return result
