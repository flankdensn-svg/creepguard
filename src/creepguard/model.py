"""Millimetre geometry and schematic views over live document records."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from shapely import affinity, make_valid, prepare, union_all
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from .air import Circle, XY, _DrilledCircle
from .log import Diagnostic, Document, LogRecord
from .reader import LoadedProject
from .selector import RuleRecord, RuleSelector, parse_rules
from .units import pcb_mm, poured_mm, sch_mm

Exposure = Literal["EXPOSED", "COVERED", "UNKNOWN"]


@dataclass(slots=True)
class LayerInfo:
    layer_id: int
    layer_type: str
    z_index: float
    name: str
    physical: dict


@dataclass(slots=True)
class HoleFeature:
    geom: BaseGeometry
    source_id: str
    source_type: str
    component_ref: str | None = None


@dataclass(slots=True)
class CopperFeature:
    layer_id: int
    net_name: str
    geom: BaseGeometry
    exposure: Exposure
    source_id: str
    source_type: str
    component_ref: str | None = None
    circle: Circle | None = field(default=None, init=False, repr=False, compare=False)


@dataclass(slots=True)
class PcbComponent:
    source_id: str
    ref: str
    footprint_uuid: str
    layer_id: int
    x: float
    y: float
    angle: float
    attributes: dict

    def place(self, geom: BaseGeometry) -> BaseGeometry:
        # Bottom footprints reflect about their local X axis before rotation.
        if self.layer_id == 2:
            geom = affinity.scale(geom, yfact=-1, origin=(0, 0))
        if self.angle:
            geom = affinity.rotate(geom, self.angle, origin=(0, 0))
        return affinity.translate(geom, self.x, self.y)


@dataclass(slots=True)
class PourInfo:
    source_id: str
    layer_id: int
    net_name: str
    path: list


@dataclass(slots=True)
class BoardIR:
    board_uuid: str
    title: str
    max_ticket: int
    doc_end_offset: int
    outline: Polygon | None = None
    holes: list[HoleFeature] = field(default_factory=list)
    stack: list[LayerInfo] = field(default_factory=list)
    copper: list[CopperFeature] = field(default_factory=list)
    components: list[PcbComponent] = field(default_factory=list)
    pours: list[PourInfo] = field(default_factory=list)
    poured_ids: set[str] = field(default_factory=set)
    has_missing_poured: bool = False
    has_unverified_plane: bool = False
    rules: list[RuleRecord] = field(default_factory=list)
    rule_selectors: list[RuleSelector] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _rotate(shape: BaseGeometry, angle: float, origin: XY = (0, 0)) -> BaseGeometry:
    return affinity.rotate(shape, angle, origin=origin) if angle else shape


def _rect(w: float, h: float, radius: float) -> Polygon:
    """Rounded rectangle centred on the origin, including the capsule limit."""
    if w <= 0 or h <= 0 or radius < 0:
        raise ValueError("invalid rectangle size")
    x, y = w / 2, h / 2
    r = min(radius, x, y)
    if r == 0:
        return box(-x, -y, x, y)
    x, y = x - r, y - r
    if x and y:
        inner = box(-x, -y, x, y)
    elif x or y:
        inner = LineString([(-x, -y), (x, y)])
    else:
        inner = Point(0, 0)
    return inner.buffer(r)


def _arc(start: XY, end: XY, angle: float) -> list[XY]:
    """Sample a signed sweep, preserving both endpoints and major arcs."""
    if not 0 < abs(angle) < 360 or start == end:
        raise ValueError("degenerate arc")
    x, y = start
    dx, dy = end[0] - x, end[1] - y
    sweep = math.radians(angle)
    k = 0.5 / math.tan(sweep / 2)
    cx, cy = x + dx / 2 - dy * k, y + dy / 2 + dx * k
    radius = math.hypot(cx - x, cy - y)
    first = math.atan2(y - cy, x - cx)
    # Limit sagitta to 0.002 mm on ordinary board-scale arcs.
    step = min(math.pi / 32, math.sqrt(0.016 / radius))
    n = min(16384, max(2, math.ceil(abs(sweep) / step)))
    points = [start]
    for i in range(1, n):
        a = first + sweep * i / n
        points.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    points.append(end)
    return points


def _paths(path: list) -> list[list]:
    if not isinstance(path, list) or not path:
        raise ValueError("empty path")
    return path if isinstance(path[0], list) else [path]


def _path(path: list, filled: bool, *, mm: Callable[[float], float] = pcb_mm) -> BaseGeometry:
    """Convert lengths before sampling arcs. Rotations and sweeps are in degrees."""
    if path[0] == "R":
        _, x, y, w, h, angle, r = path
        x, y, w, h, r = map(mm, (x, y, w, h, r))
        rect = affinity.translate(_rect(w, h, r), x + w / 2, y - h / 2)
        shape = _rotate(rect, angle, (x, y))
        return shape if filled else shape.exterior
    if path[0] == "CIRCLE":
        _, x, y, r = path
        if r <= 0:
            raise ValueError("invalid radius")
        shape = Point(mm(x), mm(y)).buffer(mm(r))
        return shape if filled else shape.exterior

    points = [(mm(path[0]), mm(path[1]))]
    pos = 2
    while pos < len(path):
        op = path[pos]
        pos += 1
        if op == "L":
            if pos == len(path) or isinstance(path[pos], str):
                raise ValueError("missing line endpoint")
            while pos < len(path) and not isinstance(path[pos], str):
                points.append((mm(path[pos]), mm(path[pos + 1])))
                pos += 2
        elif op in ("ARC", "CARC"):
            angle, x, y = path[pos:pos + 3]
            points.extend(_arc(points[-1], (mm(x), mm(y)), angle)[1:])
            pos += 3
        elif op == "C":
            raise NotImplementedError("cubic Bezier path")
        else:
            raise ValueError(f"unsupported path command {op!r}")
    return Polygon(points) if filled else LineString(points)


_GEOMETRY_ERRORS = (ValueError, TypeError, IndexError, KeyError, AttributeError,
                    ArithmeticError, GEOSException)
_POURED_TOL_MM = 0.01


def _ownership_limit(region: BaseGeometry) -> BaseGeometry:
    limit = region.buffer(_POURED_TOL_MM)
    prepare(limit)
    return limit


def parse_pcb_path(path: list, diagnostics: list[Diagnostic], *, filled: bool = True,
                   record: LogRecord | None = None) -> BaseGeometry | None:
    def warn(code: str, message: str) -> None:
        diagnostics.append(record.diagnostic(code, message) if record else Diagnostic(code, message))

    try:
        is_poured = record is not None and record.type == "POURED"
        geom = _path(path, filled, mm=poured_mm if is_poured else pcb_mm)
        # Real pour caches can have self-touching rings. Keep the polygonal
        # components and flag the approximation. Never repair an outline or slot.
        if is_poured and filled and not geom.is_valid:
            repaired = make_valid(geom)
            if repaired.geom_type == "GeometryCollection":
                repaired = union_all([g for g in repaired.geoms if g.area > 0])
            if repaired.area > 0 and repaired.is_valid:
                warn("REPAIRED_POURED_PATH", "invalid ring reconstructed in memory")
                return repaired
        if geom.is_empty or not geom.is_valid:
            warn("INVALID_PATH", "empty or invalid geometry")
            return None
        return geom
    except NotImplementedError as exc:
        warn("UNSUPPORTED_BEZIER", str(exc))
    except _GEOMETRY_ERRORS as exc:
        warn("INVALID_PATH", str(exc))
    return None


def _pad_shape(spec: dict) -> tuple[BaseGeometry, Circle | None]:
    kind = spec.get("padType", spec.get("holeType", spec.get("shape", "ROUND")))
    if kind == "POLYGON":
        path = spec["path"]
        geom = _path(path, True)
        if path[0] == "CIRCLE":
            return geom, Circle((pcb_mm(path[1]), pcb_mm(path[2])), pcb_mm(path[3]))
        return geom, None
    w, h = pcb_mm(spec["width"]), pcb_mm(spec["height"])
    if w <= 0 or h <= 0:
        raise ValueError("invalid pad dimensions")
    if kind in ("ROUND", "ELLIPSE"):
        geom = affinity.scale(Point(0, 0).buffer(1), w / 2, h / 2, origin=(0, 0))
    elif kind in ("OVAL", "SLOT", "RECT"):
        radius = pcb_mm(spec.get("radius", 0)) if kind == "RECT" else min(w, h) / 2
        geom = _rect(w, h, radius)
        if radius < w / 2:
            return geom, None
    else:
        raise ValueError(f"unsupported pad {kind!r}")
    return geom, Circle((0, 0), w / 2) if spec["width"] == spec["height"] else None


def _place_circle(circle: Circle, place: Callable[[BaseGeometry], BaseGeometry]) -> Circle:
    center = place(circle.axis).coords[0]
    if isinstance(circle, _DrilledCircle):
        drill = circle.drill
        bore = _place_circle(drill, place) if isinstance(drill, Circle) else place(drill)
        return _DrilledCircle(center, circle.radius_mm, bore)
    return Circle(center, circle.radius_mm)


def _center(data: dict) -> XY:
    return pcb_mm(data.get("centerX", data.get("x", 0))), pcb_mm(data.get("centerY", data.get("y", 0)))


def _pad(data: dict) -> tuple[BaseGeometry | None, BaseGeometry | None, Circle | None]:
    """Return copper, any non-plated cutout and an intact circular rim if present."""
    x, y = _center(data)
    angle = data.get("padAngle", data.get("angle", 0))

    def place(geom: BaseGeometry) -> BaseGeometry:
        return affinity.translate(_rotate(geom, angle), x, y)

    def place_drill(geom: BaseGeometry) -> BaseGeometry:
        local = _rotate(geom, data.get("relativeAngle", 0))
        return place(affinity.translate(local, pcb_mm(data.get("padOffsetX", 0)),
                                        pcb_mm(data.get("padOffsetY", 0))))

    spec = data.get("hole")
    drill = bore = None
    if spec and (spec.get("width") or spec.get("height")):
        shape, disk = _pad_shape(spec)
        drill = place_drill(shape)
        bore = _place_circle(disk, place_drill) if disk else drill
    pad = data.get("defaultPad")
    copper = None
    circle = None
    if pad and (pad.get("padType") == "POLYGON" or pad.get("width") or pad.get("height")):
        shape, disk = _pad_shape(pad)
        copper = place(shape)
        if disk:
            circle = _place_circle(disk, place)
        if drill is not None:
            if circle:
                inside = (math.dist(circle.center, bore.center) + bore.radius_mm < circle.radius_mm
                          if isinstance(bore, Circle) else copper.contains_properly(drill))
                # A drill breaking the rim leaves a noncircular conductor.
                circle = _DrilledCircle(circle.center, circle.radius_mm, bore) if inside else None
            copper = copper.difference(drill)
    return copper, drill if data.get("plated") is False else None, circle


def _attributes(doc: Document) -> dict[str, dict]:
    result = defaultdict(dict)
    for row in doc.of_type("ATTR"):
        data = row.data
        if data.get("key"):
            result[data.get("parentId", "")][data["key"]] = data.get("value")
    return result


def _component_attrs(row: LogRecord, attrs: dict, documents: dict[str, Document]) -> dict:
    explicit = {**(row.data.get("attrs") or {}), **attrs.get(row.normalized_id, {})}
    device = documents.get(explicit.get("Device"))
    combined = dict(device.meta.get("attributes") or {}) if device else {}
    if device:
        combined.setdefault("DeviceName", device.meta.get("title"))
    for key, value in explicit.items():
        if value is not None or key not in combined:
            combined[key] = value
    return combined


def _layer_id(row: LogRecord) -> int:
    key = row.key
    return int(row.data.get("layerId", key[1] if len(key) > 1 else None))


# Only discard known artwork. An incomplete stack is not evidence that a
# FILL is non-conductive. Use the standard IDs when the layer type is absent.
_ARTWORK_TYPES = {
    "TOP_SILK", "BOT_SILK", "TOP_SOLDER_MASK", "BOT_SOLDER_MASK",
    "TOP_PASTE_MASK", "BOT_PASTE_MASK", "TOP_ASSEMBLY", "BOT_ASSEMBLY",
    "OUTLINE", "DOCUMENT", "MECHANICAL", "COMPONENT_SHAPE", "COMPONENT_MARKING",
    "PIN_SOLDERING", "PIN_FLOATING", "COMPONENT_MODEL",
}
_ARTWORK_IDS = {3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14, 48, 49, 50, 51, 52}


def _layer_types(doc: Document) -> dict[int, str]:
    types = {}
    for row in doc.of_type("LAYER", "LAYER_PHYS"):
        if not (kind := row.data.get("layerType")):
            continue
        try:
            layer = _layer_id(row)
        except (TypeError, ValueError, IndexError):
            continue  # _stack reports invalid PCB layer records.
        if row.type == "LAYER" or layer not in types:
            types[layer] = kind
    return types


def _stack(doc: Document, board: BoardIR) -> list[int]:
    layers = {}
    planes = {}
    for row in doc.of_type("LAYER", "LAYER_PHYS", "LAYER_FILL", "PLANE", "FILL"):
        data = row.data
        is_plane = (row.type in ("PLANE", "LAYER_FILL") or data.get("layerType") == "PLANE"
                    or data.get("fillStyle") == "PLANE")
        if row.type == "LAYER" and data.get("use") is False:
            # Unused template inner PLANE layers on a 2-layer board carry no copper.
            is_plane = False
        try:
            layer = _layer_id(row)
            if row.type == "LAYER":
                layers[layer] = data
            if is_plane and (data.get("polarity") != "POSITIVE" or data.get("negative")):
                planes[layer] = row
        except (TypeError, ValueError, IndexError):
            if is_plane:
                planes[row.normalized_id] = row
            board.diagnostics.append(row.diagnostic("INVALID_LAYER", "missing layer number"))
    for row in planes.values():
        board.diagnostics.append(row.diagnostic("UNVERIFIED_PLANE", "negative or unknown polarity"))
    board.has_unverified_plane = bool(planes)
    for row in doc.of_type("LAYER_PHYS"):
        try:
            layer = _layer_id(row)
            info = layers.get(layer, {})
            kind = info.get("layerType", row.data.get("layerType", ""))
            board.stack.append(LayerInfo(layer, kind, float(row.data["zIndex"]),
                                         info.get("name", ""), row.data))
        except (KeyError, TypeError, ValueError):
            board.diagnostics.append(row.diagnostic("INVALID_LAYER", "invalid physical layer"))
    board.stack.sort(key=lambda layer: layer.z_index)
    copper = [s.layer_id for s in board.stack if s.layer_type in ("TOP", "BOTTOM", "SIGNAL", "PLANE")
              or not s.layer_type and (s.layer_id in (1, 2) or 15 <= s.layer_id <= 46)]
    if not copper:
        copper = [i for i, layer in layers.items() if layer.get("layerType") in ("SIGNAL", "PLANE")]
    if 1 not in copper:
        copper.insert(0, 1)
    if 2 not in copper:
        copper.append(2)
    return copper


def _exposure(data: dict, layer: int) -> Exposure:
    if isinstance(layer, int) and 15 <= layer <= 46:
        return "COVERED"
    if data.get("exposure") in ("EXPOSED", "COVERED", "UNKNOWN"):
        return data["exposure"]
    if layer not in (1, 2):
        return "UNKNOWN"
    expansion = data.get("topSolderExpansion" if layer == 1 else "bottomSolderExpansion")
    if isinstance(expansion, (int, float)) and expansion >= 0:
        return "EXPOSED"
    return "UNKNOWN"


class _BoardBuilder:
    def __init__(self, doc: Document, documents: dict[str, Document]):
        self.doc = doc
        self.documents = documents
        self.board = BoardIR(doc.doc_uuid, doc.meta.get("title", doc.doc_uuid),
                             doc.max_ticket, doc.end_offset)
        self.warnings = self.board.diagnostics
        self.board.rules, self.board.rule_selectors = parse_rules(doc, self.warnings)
        self.layers = _stack(doc, self.board)
        self.layer_types = {doc.doc_uuid: _layer_types(doc)}
        self.pad_nets = {}
        self.primitive_nets = {}
        self.blinds = {}
        for rule in self.board.rules:
            if rule.rule_type == "BLIND":
                for item in (rule.rule_context.get("blinds") or {}).get("content", []):
                    self.blinds[item.get("name")] = item
        for row in doc.of_type("PAD_NET", "FOOTPRINT_NET"):
            key = row.key
            if row.type == "PAD_NET" and len(key) == 4:
                self.pad_nets[key[1], str(key[2]), key[3]] = row.data.get("padNet") or ""
            elif row.type == "FOOTPRINT_NET" and len(key) == 3:
                self.primitive_nets[key[1], key[2]] = row.data.get("net", row.data.get("netName", ""))
            else:
                self.warnings.append(row.diagnostic("INVALID_NET_MAPPING", "invalid composite key"))

    def _net(self, row: LogRecord, component: PcbComponent | None) -> str:
        net = row.data.get("netName") or ""
        if component is None:
            return net
        instance, local = component.source_id, row.normalized_id
        net = self.primitive_nets.get((instance, local), net)
        if row.type == "PAD":
            num = str(row.data.get("num", ""))
            for ident in (local, ""):
                if (instance, num, ident) in self.pad_nets:
                    return self.pad_nets[instance, num, ident]
        return net

    def _via_layers(self, row: LogRecord) -> list[int]:
        data = row.data
        rule = self.blinds.get(data.get("ruleName"), {})
        first = data.get("startLayerId", data.get("staLayerId", rule.get("staLayerId", 1)))
        last = data.get("endLayerId", rule.get("endLayerId", 2))
        if first not in self.layers or last not in self.layers:
            self.warnings.append(row.diagnostic("UNKNOWN_VIA_SPAN", f"{first} to {last}"))
            return list(dict.fromkeys([first, *self.layers, last]))
        a, b = sorted((self.layers.index(first), self.layers.index(last)))
        return self.layers[a:b + 1]

    def _primitive(self, row: LogRecord, component: PcbComponent | None = None) -> None:
        data = row.data
        layer = data.get("layerId", 1)
        source_id = row.normalized_id
        ref = None
        if component:
            source_id = f"{component.source_id}:{source_id}"
            ref = component.ref

        def place(geom: BaseGeometry) -> BaseGeometry:
            return component.place(geom) if component else geom

        def copper(geom: BaseGeometry, layers: list[int], circle: Circle | None = None) -> None:
            if geom.is_empty:
                return
            placed = place(geom)
            if circle and component:
                circle = _place_circle(circle, place)
            net = self._net(row, component)
            for local in layers:
                if local in (data.get("unusedInnerLayers") or []):
                    continue
                absolute = local
                if component and component.layer_id == 2 and local in self.layers:
                    absolute = self.layers[-1 - self.layers.index(local)]
                feature = CopperFeature(
                    absolute, net, placed, _exposure(data, local), source_id, row.type, ref)
                feature.circle = circle
                self.board.copper.append(feature)

        def hole(geom: BaseGeometry) -> None:
            self.board.holes.append(HoleFeature(place(geom), source_id, row.type, ref))

        if row.type == "PAD":
            metal, cut, circle = _pad(data)
            if cut is not None:
                hole(cut)
            if metal is not None:
                copper(metal, self.layers if layer == 12 else [layer], circle)
        elif row.type == "VIA":
            diameter = pcb_mm(data["viaDiameter"])
            if diameter <= 0:
                raise ValueError("nonpositive via diameter")
            circle = Circle(_center(data), diameter / 2)
            copper(circle.axis.buffer(circle.radius_mm), self._via_layers(row), circle)
        elif row.type == "FILL" and layer == 12:
            if data.get("fillStyle") != "SOLID":
                self.warnings.append(row.diagnostic("INVALID_SLOT", "non-solid layer 12 fill"))
                return
            for path in _paths(data["path"]):
                shape = parse_pcb_path(path, self.warnings, record=row)
                if shape is not None:
                    hole(shape)
        elif row.type != "FILL" and layer not in self.layers and not (15 <= layer <= 46):
            # Exclude decorative strokes. FILL is filtered in its source document.
            return
        elif row.type in ("LINE", "ARC"):
            width = pcb_mm(data["width"])
            start = pcb_mm(data["startX"]), pcb_mm(data["startY"])
            end = pcb_mm(data["endX"]), pcb_mm(data["endY"])
            length = math.dist(start, end)
            short = length < pcb_mm(0.1) and not math.isclose(length, pcb_mm(0.1), rel_tol=1e-12)
            if width <= 0 or (row.type == "LINE" and short):
                self.warnings.append(row.diagnostic("DEGENERATE_" + row.type, "short or zero width"))
                return
            points = _arc(start, end, data["angle"]) if row.type == "ARC" else [start, end]
            copper(LineString(points).buffer(width / 2, cap_style="round"), [layer])
        elif row.type in ("POLY", "FILL"):
            for path in _paths(data["path"]):
                filled = row.type == "FILL" or data.get("fill") is True
                shape = parse_pcb_path(path, self.warnings, filled=filled, record=row)
                if shape is None:
                    continue
                circle = None
                if not filled:
                    width = pcb_mm(data["width"])
                    if width <= 0:
                        raise ValueError("nonpositive stroke width")
                    shape = shape.buffer(width / 2)
                elif path[0] == "CIRCLE":
                    circle = Circle((pcb_mm(path[1]), pcb_mm(path[2])), pcb_mm(path[3]))
                copper(shape, [layer], circle)

    def _primitives(self, doc: Document, component: PcbComponent | None = None) -> None:
        # Resolve a footprint's local declarations once across all its instances.
        if doc.doc_uuid not in self.layer_types:
            self.layer_types[doc.doc_uuid] = _layer_types(doc)
        local_types = self.layer_types[doc.doc_uuid]
        board_types = self.layer_types[self.doc.doc_uuid]
        for row in doc.of_type("PAD", "VIA", "LINE", "ARC", "POLY", "FILL"):
            if row.type == "POLY" and _is_outline(row):
                continue
            try:
                if row.type == "FILL" and (layer := row.data.get("layerId")) != 12:
                    kind = local_types.get(layer) or board_types.get(layer) or row.data.get("layerType")
                    if kind in _ARTWORK_TYPES or (not kind and layer in _ARTWORK_IDS):
                        continue
                self._primitive(row, component)
            except NotImplementedError as exc:
                self.warnings.append(row.diagnostic("UNSUPPORTED_BEZIER", str(exc)))
            except _GEOMETRY_ERRORS as exc:
                self.warnings.append(row.diagnostic("INVALID_GEOMETRY", str(exc)))

    def _components(self) -> None:
        attrs = _attributes(self.doc)
        for row in self.doc.of_type("COMPONENT"):
            data = row.data
            props = _component_attrs(row, attrs, self.documents)
            footprint = props.get("Footprint") or data.get("footprintUuid") or data.get("footprint") or ""
            try:
                part = PcbComponent(row.normalized_id, props.get("Designator") or row.normalized_id,
                                    footprint, data["layerId"], pcb_mm(data["x"]), pcb_mm(data["y"]),
                                    data.get("angle", 0), props)
            except (ValueError, KeyError) as exc:
                self.warnings.append(row.diagnostic("INVALID_COMPONENT", str(exc)))
                continue
            self.board.components.append(part)
            library = self.documents.get(footprint)
            if library is None or library.doc_type != "FOOTPRINT":
                self.warnings.append(row.diagnostic("MISSING_FOOTPRINT", str(footprint)))
                continue
            self._primitives(library, part)

    def _pour_limit(self, row: LogRecord) -> BaseGeometry | None:
        # Parse the parent in PCB mil, never in its child's cache units.
        try:
            rings = []
            for path in _paths(row.data["path"]):
                ring = parse_pcb_path(path, self.warnings, record=row)
                if ring is None:
                    return None  # parse_pcb_path already emitted a blocking diagnostic.
                rings.append(ring.exterior)
            region = Polygon(rings[0], rings[1:])
            if not region.is_valid:
                raise ValueError("invalid POUR contour or holes")
            return _ownership_limit(region)
        except _GEOMETRY_ERRORS as exc:
            self.warnings.append(row.diagnostic("INVALID_PATH", f"POUR contour: {exc}"))
            return None

    def _pours(self) -> None:
        pours = {}
        for row in self.doc.of_type("POUR"):
            data = row.data
            pour = PourInfo(row.normalized_id, data.get("layerId"), data.get("netName", ""),
                            data.get("path", []))
            pours[pour.source_id] = pour
            self.board.pours.append(pour)
        outline = self.board.outline
        board_limit = _ownership_limit(outline) if pours and outline is not None else None
        limits = {}
        for row in self.doc.of_type("POURED"):
            key = row.key
            parent = key[1] if len(key) > 1 and key[0] == "POURED" else row.data.get("pourId")
            if not isinstance(parent, str) or parent not in pours:
                self.warnings.append(row.diagnostic("ORPHAN_POURED", "missing parent POUR"))
                continue
            fills = row.data.get("pourFill")
            if not isinstance(fills, list):
                self.warnings.append(row.diagnostic("INVALID_POURED", "missing pourFill"))
                continue
            self.board.poured_ids.add(parent)
            pour = pours[parent]
            if parent not in limits:
                limits[parent] = self._pour_limit(self.doc.records[parent])
            checks = (("POUR contour", limits[parent]), ("BOARD outline", board_limit))
            for item in fills:
                try:
                    width = poured_mm(item.get("strokeWidth", 0))
                    fill = item.get("fill", True)
                    for path in _paths(item["path"]):
                        shape = parse_pcb_path(path, self.warnings, filled=fill, record=row)
                        if shape is None:
                            continue
                        if width > 0:
                            shape = shape.buffer(width / 2)
                        elif not fill:
                            raise ValueError("empty stroke")
                        outside = [name for name, limit in checks
                                   if limit is not None and not limit.covers(shape)]
                        if outside:
                            bounds = ", ".join(f"{v:.6f}" for v in shape.bounds)
                            self.warnings.append(row.diagnostic(
                                "POURED_OUT_OF_PARENT",
                                f"parent POUR {parent!r}, outside {', '.join(outside)} "
                                f"(tolerance {_POURED_TOL_MM} mm), POURED bounds_mm=({bounds})"))
                        feature = CopperFeature(
                            pour.layer_id, pour.net_name, shape, _exposure(item, pour.layer_id),
                            row.normalized_id, "POURED")
                        if fill and path[0] == "CIRCLE":
                            feature.circle = Circle((poured_mm(path[1]), poured_mm(path[2])),
                                                    poured_mm(path[3]) + max(0, width) / 2)
                        self.board.copper.append(feature)
                except _GEOMETRY_ERRORS as exc:
                    self.warnings.append(row.diagnostic("INVALID_POURED", str(exc)))
        for missing in sorted(pours.keys() - self.board.poured_ids):
            self.board.has_missing_poured = True
            self.warnings.append(self.doc.records[missing].diagnostic(
                "MISSING_POURED_CACHE", "no corresponding POURED result"))

    def build(self) -> BoardIR:
        outlines = [*self.doc.of_type("BOARD"),
                    *(row for row in self.doc.of_type("POLY") if _is_outline(row))]
        self.board.outline, cutouts = _assemble_outlines(outlines, self.warnings)
        self.board.holes.extend(cutouts)
        if self.board.outline is None:
            self.warnings.append(Diagnostic("MISSING_OUTLINE", self.doc.doc_uuid))
        self._primitives(self.doc)
        self._components()
        self._pours()
        return self.board


_OUTLINE_SNAP_MM = 0.01


def _close_outline_ring(row: LogRecord, coords: list[XY],
                        warnings: list[Diagnostic]) -> Polygon | None:
    if len(coords) < 3:
        return None
    ring = list(coords)
    if ring[0] != ring[-1]:
        ring[-1] = ring[0]
    if len(ring) < 4:
        return None
    try:
        poly = Polygon(ring)
        if poly.is_valid and poly.area > 0:
            return poly
        warnings.append(row.diagnostic("INVALID_OUTLINE", "empty or invalid outline ring"))
    except _GEOMETRY_ERRORS as exc:
        warnings.append(row.diagnostic("INVALID_OUTLINE", str(exc)))
    return None


def _assemble_outlines(outlines: list[LogRecord],
                       warnings: list[Diagnostic]) -> tuple[Polygon | None, list[HoleFeature]]:
    """Assemble closed BOARD_OUTLINE polygons from single or split POLY segments.

    Segments are stitched only when endpoints meet within ``_OUTLINE_SNAP_MM``
    (0.01 mm). Gaps larger than that are never bridged artificially.
    """
    closed_polys: list[tuple[LogRecord, Polygon]] = []
    open_chains: list[tuple[LogRecord, list[XY]]] = []
    for row in outlines:
        try:
            for path in _paths(row.data["path"]):
                if path[0] in ("R", "CIRCLE"):
                    shape = parse_pcb_path(path, warnings, filled=True, record=row)
                    if isinstance(shape, Polygon) and shape.area > 0:
                        closed_polys.append((row, shape))
                    continue
                geom = parse_pcb_path(path, warnings, filled=False, record=row)
                if geom is None or geom.geom_type != "LineString":
                    continue
                coords = list(geom.coords)
                if len(coords) < 2:
                    continue
                if len(coords) >= 3 and math.dist(coords[0], coords[-1]) <= _OUTLINE_SNAP_MM:
                    poly = _close_outline_ring(row, coords, warnings)
                    if poly is not None:
                        closed_polys.append((row, poly))
                else:
                    open_chains.append((row, coords))
        except _GEOMETRY_ERRORS as exc:
            warnings.append(row.diagnostic("INVALID_OUTLINE", str(exc)))

    unused = list(open_chains)
    while unused:
        seed_row, working = unused.pop(0)
        working = list(working)
        while True:
            best = None
            head, tail = working[0], working[-1]
            for idx, (_, chain) in enumerate(unused):
                start, end = chain[0], chain[-1]
                for side, rev, dist in (
                    ("tail", False, math.dist(tail, start)),
                    ("tail", True, math.dist(tail, end)),
                    ("head", False, math.dist(head, end)),
                    ("head", True, math.dist(head, start)),
                ):
                    if dist <= _OUTLINE_SNAP_MM and (best is None or dist < best[0]):
                        best = (dist, idx, side, rev)
            if best is None:
                break
            _, idx, side, rev = best
            _, seg = unused.pop(idx)
            seg = list(reversed(seg)) if rev else list(seg)
            if side == "tail":
                working.extend(seg[1:])
            else:
                working = seg[:-1] + working
        if len(working) >= 3 and math.dist(working[0], working[-1]) <= _OUTLINE_SNAP_MM:
            poly = _close_outline_ring(seed_row, working, warnings)
            if poly is not None:
                closed_polys.append((seed_row, poly))

    if not closed_polys:
        return None, []
    outer_idx = max(range(len(closed_polys)), key=lambda i: closed_polys[i][1].area)
    outline = closed_polys[outer_idx][1]
    cutouts = [
        HoleFeature(poly, row.normalized_id, "BOARD_OUTLINE")
        for i, (row, poly) in enumerate(closed_polys)
        if i != outer_idx and outline.contains(poly)
    ]
    return outline, cutouts


def _is_outline(row: LogRecord) -> bool:
    return row.data.get("polyType") == "BOARD_OUTLINE" or row.data.get("layerId") == 11


def build_board(doc: Document, documents: dict[str, Document] | None = None) -> BoardIR:
    if doc.doc_type != "PCB":
        raise ValueError("expected PCB document")
    return _BoardBuilder(doc, documents or {}).build()


def build_boards(loaded: LoadedProject) -> list[BoardIR]:
    return [build_board(doc, loaded.documents) for doc in loaded.documents.values()
            if doc.doc_type == "PCB"]


@dataclass(slots=True)
class SchPin:
    number: str
    name: str
    x: float
    y: float
    net_name: str = ""


@dataclass(slots=True)
class SchPart:
    source_id: str
    ref: str
    name: str
    model: str
    footprint: str
    pins: list[SchPin]
    attributes: dict
    x: float
    y: float


@dataclass(slots=True)
class SchWire:
    source_id: str
    net_name: str
    segments: list[tuple[XY, XY]] = field(default_factory=list)


@dataclass(slots=True)
class SchLabel:
    source_id: str
    name: str
    x: float | None
    y: float | None


@dataclass(slots=True)
class SchematicIR:
    """One schematic page. All coordinates use millimetres and positive Y up."""

    doc_uuid: str
    title: str
    parts: list[SchPart] = field(default_factory=list)
    wires: list[SchWire] = field(default_factory=list)
    net_labels: list[SchLabel] = field(default_factory=list)
    ports: list[SchLabel] = field(default_factory=list)
    nets: set[str] = field(default_factory=set)
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _sch_xy(data: dict, prefix: str = "", direction: str = "down") -> XY:
    x = data[prefix + "X" if prefix else "x"]
    y = data[prefix + "Y" if prefix else "y"]
    sign = 1 if data.get("yAxisDirection", direction) == "up" else -1
    return sch_mm(x), sign * sch_mm(y)


def _direction(doc: Document) -> str:
    canvas = next(doc.of_type("CANVAS"), None)
    default = doc.segments[-1].header.data.get("yAxisDirection", "down")
    return (canvas.data if canvas else {}).get("yAxisDirection", doc.meta.get("yAxisDirection", default))


def _pins(symbol: Document | None, component: LogRecord, origin: XY) -> list[SchPin]:
    data = component.data
    attrs = _attributes(symbol) if symbol else {}
    pins = []
    angle = math.radians(data.get("rotation") or 0)
    c, s = math.cos(angle), math.sin(angle)
    if symbol:
        direction = _direction(symbol)
        items = [(r.normalized_id, r.data) for r in symbol.of_type("PIN")]
        if len(list(symbol.of_type("PART"))) > 1:
            items = [(key, p) for key, p in items if p.get("partId") == data.get("partId")]
    else:
        direction = data.get("yAxisDirection", "down")
        items = [(p.get("id", ""), p) for p in data.get("pins", [])]
    for ident, pin in items:
        properties = attrs.get(ident, {})
        x, y = _sch_xy(pin, direction=direction)
        if data.get("isMirror"):
            x = -x
        pins.append(SchPin(str(properties.get("Pin Number") or pin.get("number", "")),
                           properties.get("Pin Name") or pin.get("name", ""),
                           origin[0] + c * x - s * y, origin[1] + s * x + c * y,
                           pin.get("netName", "")))
    return pins


def build_schematic(doc: Document, documents: dict[str, Document] | None = None) -> SchematicIR:
    documents = documents or {}
    page = SchematicIR(doc.doc_uuid, doc.meta.get("title", doc.doc_uuid))
    attrs = _attributes(doc)
    direction = _direction(doc)
    wires = {}
    for row in doc.of_type("WIRE"):
        name = attrs.get(row.normalized_id, {}).get("NET") or row.data.get("netName", "")
        wires[row.normalized_id] = SchWire(row.normalized_id, name)

    for row in doc.of_type("LINE", "WIRE", "COMPONENT", "NET", "ATTR", "NET_LABEL", "NET_PORT", "PORT"):
        data, ident = row.data, row.normalized_id
        try:
            if row.type in ("LINE", "WIRE"):
                group = data.get("lineGroup") or ident
                if row.type == "LINE" and not data.get("lineGroup"):
                    continue
                wire = wires.setdefault(group, SchWire(group, attrs.get(group, {}).get("NET", "")))
                if "startX" in data:
                    wire.segments.append((_sch_xy(data, "start", direction), _sch_xy(data, "end", direction)))
                elif data.get("points"):
                    points = [_sch_xy(p, direction=direction) for p in data["points"]]
                    wire.segments.extend(zip(points, points[1:]))
            elif row.type == "NET":
                page.nets.add(row.key[1] if len(row.key) > 1 else data.get("netName", ident))
            elif row.type == "COMPONENT":
                props = _component_attrs(row, attrs, documents)
                symbol = documents.get(props.get("Symbol"))
                kind = symbol.meta.get("docType") if symbol else data.get("componentType")
                x, y = _sch_xy(data, direction=direction)
                if kind in (18, 19, "NETFLAG", "NETPORT"):
                    name = props.get("Global Net Name") or props.get("NET") or props.get("Name") or ""
                    labels = page.ports if kind in (19, "NETPORT") else page.net_labels
                    labels.append(SchLabel(ident, name, x, y))
                elif kind not in (20, 21):
                    page.parts.append(SchPart(
                        ident, props.get("Designator") or ident,
                        props.get("Name") or props.get("DeviceName") or props.get("Value") or "",
                        props.get("Manufacturer Part") or props.get("Value") or "",
                        props.get("Footprint") or "", _pins(symbol, row, (x, y)), props, x, y))
            else:
                if row.type == "ATTR" and data.get("key") != "NET":
                    continue
                name = data.get("value") or data.get("netName") or data.get("name")
                if not name:
                    continue
                page.nets.add(name)
                if row.type == "ATTR" and not data.get("valueVisible"):
                    continue
                labels = page.ports if row.type in ("PORT", "NET_PORT") else page.net_labels
                pos = (None, None)
                if data.get("x") is not None and data.get("y") is not None:
                    pos = _sch_xy(data, direction=direction)
                labels.append(SchLabel(ident, name, *pos))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            page.diagnostics.append(row.diagnostic("INVALID_SCHEMATIC", str(exc)))
    page.wires = list(wires.values())
    page.nets.update(wire.net_name for wire in page.wires)
    page.nets.update(label.name for label in page.net_labels + page.ports)
    page.nets.update(pin.net_name for part in page.parts for pin in part.pins)
    page.nets.discard("")
    page.nets.discard(None)
    return page


def build_schematics(loaded: LoadedProject) -> list[SchematicIR]:
    return [build_schematic(doc, loaded.documents) for doc in loaded.documents.values()
            if doc.doc_type == "SCH_PAGE" or (doc.doc_type == "SCH" and
                                             any(doc.of_type("COMPONENT", "WIRE", "NET")))]


def inspect_real_archive_summary(loaded: LoadedProject, *, boards: list[BoardIR] | None = None) -> dict:
    """Summarize observed geometry and labels. Hints do not assign isolation domains."""
    if boards is None:
        boards = build_boards(loaded)
    pages = build_schematics(loaded)
    diagnostics = Counter(d.code for d in loaded.diagnostics)
    entries = []
    for board in boards:
        diagnostics.update(d.code for d in board.diagnostics)
        entries.append({
            "uuid": board.board_uuid, "title": board.title,
            "edit_version": loaded.documents[board.board_uuid].edit_version,
            "components": len(board.components), "copper": len(board.copper),
            "holes": len(board.holes),
            "fill_slots": sum(h.source_type == "FILL" for h in board.holes),
            "embedded_holes": sum(h.component_ref is not None for h in board.holes),
            "creepage": {r.rule_name: r.creepage_mm for r in board.rules if r.rule_type == "CREEPAGE"},
            "has_missing_poured": board.has_missing_poured,
            "has_unverified_plane": board.has_unverified_plane,
            "diagnostics": dict(Counter(d.code for d in board.diagnostics)),
        })
    for page in pages:
        diagnostics.update(d.code for d in page.diagnostics)
    names = {f.net_name for b in boards for f in b.copper if f.net_name}
    names.update(net for page in pages for net in page.nets)
    names.update(p.model for page in pages for p in page.parts if p.model)
    hint = re.compile(r"隔离|光耦|^(?:l|n)$|(?:^|[_+-])(?:iso|opto|pc817|el817|tlp\d|adum|"
                      r"(?:ac|hv|lv|pe|gnd|vin|vout)(?:$|[_+0-9-]))", re.I)
    return {
        "board_count": len(boards), "boards": entries,
        "components": sum(b["components"] for b in entries),
        "holes": sum(b["holes"] for b in entries),
        "fill_slots": sum(b["fill_slots"] for b in entries),
        "schematic_pages": len(pages), "parts": sum(len(p.parts) for p in pages),
        "isolation_hints": sorted(n for n in names if hint.search(n)),
        "diagnostic_count": sum(diagnostics.values()), "diagnostics": dict(diagnostics),
    }
