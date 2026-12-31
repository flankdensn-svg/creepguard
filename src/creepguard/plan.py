"""Bounded, same-face synthesis. All geometry here is in mm.

Pass the SHA-256 of the individual .epcb2 source (LoadedProject.source_hashes)
and the complete set of affected net pairs. Pass the parsed PCB document
for REGION records and any additional courtyard polygons via keep_outs.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from itertools import pairwise

from shapely import STRtree, union_all
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from .air import AirMeasurement, _NetCopper, _attribute_clearance, _net_copper, compute_clearance
from .creep import CreepMeasurement, SlotInput, _measure_creepage_modes
from .domain import UNKNOWN_DOMAIN
from .fab import FabProfile, evaluate_slot_effectiveness
from .log import Diagnostic, Document
from .model import BoardIR, CopperFeature, XY, parse_pcb_path
from .rules import RULE_UNVERIFIED, SPEC_UNCONFIRMED, PairThresholds, trace_pair_thresholds
from .selector import UNRESOLVED, resolve_creepage
from .units import pcb_mm

CLEARANCE_FAIL = "CLEARANCE_FAIL"
COPPER_HIT = "COPPER_HIT"
WEB_FAIL = "WEB_FAIL"
KEEP_OUT = "KEEP_OUT"
REPOUR_REQUIRED = "REPOUR_REQUIRED"
SEARCH_LIMIT = "SEARCH_LIMIT"
TOL_UNKNOWN = "TOL_UNKNOWN"
MISSING_POURED_CACHE = "MISSING_POURED_CACHE"
UNVERIFIED_PLANE = "UNVERIFIED_PLANE"

BEAM_WIDTH = 4
MAX_SLOTS = 3
_TOP_PLANS = 3


@dataclass(frozen=True, slots=True, order=True)
class Slot:
    """Centres of the two round ends, and the nominal cutter diameter."""

    start: XY
    end: XY
    width_mm: float

    def __post_init__(self) -> None:
        if (len(self.start) != 2 or len(self.end) != 2
                or any(type(v) not in (float, int) or not math.isfinite(v)
                       for v in (*self.start, *self.end, self.width_mm)) or self.width_mm <= 0):
            raise ValueError("invalid slot geometry")
        a, b = sorted(tuple(float(v) if v else 0.0 for v in p) for p in (self.start, self.end))
        if a == b:
            raise ValueError("slot axis has zero length")
        object.__setattr__(self, "start", a)
        object.__setattr__(self, "end", b)
        object.__setattr__(self, "width_mm", float(self.width_mm))

    @property
    def axis(self) -> LineString:
        return LineString([self.start, self.end])

    @property
    def area_mm2(self) -> float:
        return self.width_mm * math.dist(self.start, self.end) + math.pi * (self.width_mm / 2)**2

    def sweep_radius(self, fab: FabProfile) -> float:
        if fab.position_err_mm is None:
            raise ValueError(TOL_UNKNOWN)
        return (self.width_mm + fab.slot_width_tol_mm) / 2 + fab.position_err_mm

    @classmethod
    def from_fill_path(cls, path: list) -> Slot | None:
        """Recognize the two tangent lines and positive semicircles written by M5."""
        if not isinstance(path, list) or len(path) != 1 or not isinstance(path[0], list):
            return None
        p = path[0]
        if (len(p) != 16 or p[2] != "L" or p[9] != "L" or p[5:7] != ["ARC", 180]
                or p[12:14] != ["ARC", 180] or p[:2] != p[-2:]):
            return None
        a, b, c, d = [(pcb_mm(p[i]), pcb_mm(p[i+1])) for i in (0, 3, 7, 10)]
        length = math.dist(a, b)
        width = math.dist(a, d)
        if not length or not width:
            return None
        nx, ny = (a[1] - b[1]) / length, (b[0] - a[0]) / length
        if any(math.dist((x + width * nx, y + width * ny), opposite) > 1e-10
               for (x, y), opposite in ((a, d), (b, c))):
            return None
        # Remove conversion noise at exact width boundaries such as 1.2 mm.
        start = ((a[0]+d[0])/2, (a[1]+d[1])/2)
        end = ((b[0]+c[0])/2, (b[1]+c[1])/2)
        return cls(start, end, round(width, 12))


@dataclass(frozen=True, slots=True)
class PairTarget:
    net_a: str
    net_b: str
    thresholds: PairThresholds
    layer_id: int = 1
    air_tol_mm: float = 0.0


@dataclass(frozen=True, slots=True)
class PairCheck:
    clearance: AirMeasurement
    creepage: CreepMeasurement | None

    @property
    def passed(self) -> bool:
        return (self.clearance.state == "PASS" and self.creepage is not None
                and self.creepage.state == "PASS")


@dataclass(frozen=True, slots=True)
class ShiftSuggestion:
    net_a: str
    net_b: str
    direction: XY | None  # move B away from A, or retreat A along the opposite normal
    min_shift_mm: float


@dataclass(frozen=True, slots=True)
class Counterfactual:
    omitted_slot: Slot
    without_nominal: tuple[PairCheck, ...]
    without_worst: tuple[PairCheck, ...]


def compute_plan_id(board_sha256: str, board_uuid: str, slots: tuple[Slot, ...], rules: dict) -> str:
    payload = [board_sha256, board_uuid, [asdict(s) for s in sorted(slots)], rules]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class FixPlan:
    plan_id: str
    board_sha256: str
    status: str
    slots: tuple[Slot, ...]
    before: tuple[PairCheck, ...]
    after_nominal: tuple[PairCheck, ...]
    after_worst: tuple[PairCheck, ...]
    counterfactuals: tuple[Counterfactual, ...]
    refusal_codes: tuple[str, ...]
    shift_suggestions: tuple[ShiftSuggestion, ...]
    diagnostics: tuple[Diagnostic, ...]
    board_uuid: str = ""
    rules_snapshot: dict = field(default_factory=dict)
    before_nominal: tuple[PairCheck, ...] = ()
    alternatives: tuple[dict, ...] = ()

    def writable(self) -> bool:
        targets = self.rules_snapshot.get("targets", [])
        return (self.status == "PLANNED" and 0 < len(self.slots) <= MAX_SLOTS
                and not self.refusal_codes and bool(targets)
                and len(self.after_nominal) == len(self.after_worst) == len(targets)
                and all(t["thresholds"]["write_allowed"] is True for t in targets)
                and all(p.passed for p in (*self.after_nominal, *self.after_worst))
                and self.plan_id == compute_plan_id(self.board_sha256, self.board_uuid,
                                                    self.slots, self.rules_snapshot))


def _board_blocks(board: BoardIR, fab: FabProfile) -> set[str]:
    codes = set()
    if board.has_missing_poured:
        codes.add(MISSING_POURED_CACHE)
    if board.has_unverified_plane:
        codes.add(UNVERIFIED_PLANE)
    if fab.position_err_mm is None:
        codes.add(TOL_UNKNOWN)
    if not isinstance(board.outline, Polygon) or board.outline.is_empty or not board.outline.is_valid:
        codes.add("INVALID_OUTLINE")
    for note in board.diagnostics:
        if note.code.startswith(("INVALID_", "DEGENERATE_")) or note.code in (
            "MISSING_FOOTPRINT", "UNSUPPORTED_BEZIER", "ORPHAN_POURED", "UNKNOWN_VIA_SPAN",
            "REPAIRED_POURED_PATH", "POURED_OUT_OF_PARENT",
        ):
            codes.add(note.code)
    return codes


def document_keep_outs(doc: Document) -> list[BaseGeometry]:
    """BoardIR does not retain board-level PROHIBIT records. Protect their full extent."""
    result = []
    for row in doc.of_type("REGION", "KEEP_OUT", "KEEPOUT"):
        if row.type == "REGION" and row.data.get("regionType") == "CONSTRAINT":
            continue
        path = row.data.get("path")
        if not isinstance(path, list) or not path:
            raise ValueError(KEEP_OUT)
        for ring in path if isinstance(path[0], list) else [path]:
            polygon = parse_pcb_path(ring, [])
            if polygon is None:
                raise ValueError(KEEP_OUT)
            result.append(polygon)
    return result


def _distance(index: STRtree, axis: LineString) -> float:
    return axis.distance(index.geometries[index.nearest(axis)]) if len(index) else math.inf


def _web_fails(axis: LineString, other: BaseGeometry, limit: float, *, distance=None) -> bool:
    # Near equality, compare the decimal contact coordinates (e.g. 4.8 - 3).
    # The refinement threshold never serves as a tolerance on the web itself.
    if distance is None:
        distance = axis.distance(other)
    if not math.isclose(distance, limit, rel_tol=1e-12):
        return distance < limit
    a, b = nearest_points(axis, other)
    squared = sum((Decimal(str(x)) - Decimal(str(y))) ** 2
                  for x, y in zip(a.coords[0], b.coords[0]))
    return squared < Decimal(str(limit)) ** 2


@dataclass(frozen=True, slots=True)
class _Rejection(Diagnostic):
    """One witnessed contact per obstacle, in PCB millimetres."""

    locations: tuple[dict, ...] = ()


class _Obstacles:
    """Keep exact capsule distances for all limits, even at rounded tips."""

    def __init__(self, board: BoardIR, fab: FabProfile, keep_outs: Iterable[BaseGeometry],
                 existing: Iterable[SlotInput] = (), isolation_refs: Iterable[str] = ()):
        self.fab = fab
        self.outline = board.outline
        # Index axes by radius so a slot near a disk cannot slip through a chord.
        groups = defaultdict(list)
        for feature in board.copper:
            groups[feature.circle.radius_mm if feature.circle else 0.0].append(feature)
        self.copper = [(radius, STRtree([f.circle.axis if f.circle else f.geom for f in features]),
                        features) for radius, features in groups.items()]
        self.holes = board.holes
        # Only document-matched round slots have exact axes. Never substitute
        # the inscribed disk used for creepage credit for an actual hole.
        self.round_slots = {s.slot_id: s for s in existing if isinstance(s.geom, LineString)}
        self.blocked_by = defaultdict(dict)
        self.blocks = _board_blocks(board, fab)
        iso_refs = frozenset(isolation_refs)
        protected = list(keep_outs)
        self.protected_sources = [f"keep_out:{i}" for i in range(len(protected))]
        parts = defaultdict(list)
        for part in board.components:
            if part.ref not in iso_refs:
                parts[part.ref].append(Point(part.x, part.y))
        for feature in (*board.copper, *board.holes):
            if feature.component_ref:
                if feature.component_ref in iso_refs:
                    protected.append(feature.geom)
                    self.protected_sources.append(f"component:{feature.component_ref}")
                else:
                    parts[feature.component_ref].append(feature.geom)
        for ref, shapes in parts.items():
            protected.append(union_all(shapes).convex_hull)
            self.protected_sources.append(f"component:{ref}")
        self.protected = STRtree(protected)
        pours = []
        self.pour_ids = []
        for pour in board.pours:
            path = pour.path
            for ring in path if path and isinstance(path[0], list) else [path]:
                polygon = parse_pcb_path(ring, [])
                if polygon is None:
                    self.blocks.add(REPOUR_REQUIRED)
                else:
                    pours.append(polygon)
                    self.pour_ids.append(pour.source_id)
        self.pours = STRtree(pours)

    def _nearest_copper(self, axis: LineString) -> tuple[float, CopperFeature | None]:
        distance, nearest = math.inf, None
        for radius, index, features in self.copper:
            i = index.nearest(axis)
            gap = max(0.0, axis.distance(index.geometries[i]) - radius)
            if gap < distance:
                distance, nearest = gap, features[i]
        return distance, nearest

    def copper_margin(self, axis: LineString, radius: float) -> float:
        distance, _ = self._nearest_copper(axis)
        return distance - (radius + self.fab.default_copper_to_slot_mm)

    def check(self, slots: tuple[Slot, ...]) -> set[str]:
        if self.blocks:
            return set(self.blocks)
        fab = self.fab
        codes = set()

        def reject(code, source, obstacle=None):
            codes.add(code)
            self.blocked_by[code].setdefault(source, (axis, obstacle) if obstacle is not None else None)

        axes = []
        for slot in slots:
            if slot.width_mm < fab.min_slot_width_mm:
                codes.add("SLOT_UNMANUFACTURABLE")
            axis = slot.axis
            extra = fab.slot_width_tol_mm / 2 + fab.position_err_mm
            radius = slot.sweep_radius(fab)
            distance, feature = self._nearest_copper(axis)
            if distance < radius + fab.default_copper_to_slot_mm:
                reject(COPPER_HIT, f"copper:L{feature.layer_id}:{feature.source_id} ({feature.net_name})",
                       feature.geom)
            if _distance(self.pours, axis) <= radius:
                i = self.pours.nearest(axis)
                reject(REPOUR_REQUIRED, f"pour:{self.pour_ids[i]}", self.pours.geometries[i])
            if _distance(self.protected, axis) <= radius:
                i = self.protected.nearest(axis)
                reject(KEEP_OUT, self.protected_sources[i], self.protected.geometries[i])
            if (not self.outline.covers(axis)
                    or axis.distance(self.outline.exterior) < radius + fab.min_edge_bridge_mm):
                reject(WEB_FAIL, "board edge:exterior", self.outline.exterior)
            for hole in self.holes:
                cut = self.round_slots.get(hole.source_id)
                # Both cutters can move towards the web. Compare the full
                # threshold once, without subtractive rounding at equality.
                if cut is not None and not hole.component_ref:
                    other = cut.geom
                    other_radius = cut.nominal_width_mm / 2 + extra
                else:
                    other = hole.geom
                    other_radius = extra
                distance = axis.distance(other)
                source = f"hole:{hole.source_type}:{hole.source_id}"
                if distance <= radius + other_radius:
                    reject(KEEP_OUT, source, hole.geom)
                limit = math.fsum((radius, other_radius, fab.min_slot_web_mm))
                if _web_fails(axis, other, limit, distance=distance):
                    reject(WEB_FAIL, source, hole.geom)
            for i, ring in enumerate(self.outline.interiors, 1):
                if _web_fails(axis, ring, radius + fab.min_slot_web_mm):
                    reject(WEB_FAIL, f"board edge:interior-{i}", ring)
            for i, (other, r) in enumerate(axes, 1):
                limit = math.fsum((radius, r, fab.min_slot_web_mm))
                if _web_fails(axis, other, limit):
                    reject(WEB_FAIL, f"new-{i}/new-{len(axes) + 1}", other)
            axes.append((axis, radius))
        if not codes:
            # Circumscribe the rounded caps so polygonization cannot hide a severed web.
            cuts = [axis.buffer(r / math.cos(math.pi / 128), quad_segs=32) for axis, r in axes]
            remaining = self.outline.difference(union_all([h.geom for h in self.holes] + cuts))
            if remaining.is_empty or not isinstance(remaining, Polygon) or not remaining.is_valid:
                reject(WEB_FAIL, "board connectivity")
        return codes


def slot_refusal_codes(board: BoardIR, slots: Iterable[Slot], *, fab: FabProfile = FabProfile(),
                       keep_outs: Iterable[BaseGeometry] = (),
                       isolation_refs: Iterable[str] = ()) -> tuple[str, ...]:
    """Check an entire proposed batch, including mutual webs."""
    obstacles = _Obstacles(board, fab, keep_outs, isolation_refs=isolation_refs)
    return tuple(sorted(obstacles.check(tuple(slots))))


def _existing_cuts(board: BoardIR, fab: FabProfile, doc: Document | None) -> list[SlotInput]:
    # An arbitrary cutout carries no nominal cutter size in BoardIR. Only
    # credit a disk known to fit, never its (possibly much wider) bounding box.
    result = []
    for hole in board.holes:
        if doc and hole.source_type == "FILL" and not hole.component_ref:
            row = doc.records.get(hole.source_id)
            if row and row.type == "FILL" and row.data.get("layerId") == 12:
                path = row.data.get("path")
                slot = Slot.from_fill_path(path)
                if slot and hole.geom.equals_exact(parse_pcb_path(path[0], []), 0):
                    result.append(SlotInput(hole.source_id, slot.axis, slot.width_mm, True,
                                            fab.slot_width_tol_mm))
                    continue
        center = hole.geom.representative_point()
        width = 2 * center.distance(hole.geom.boundary)
        if width > 0:
            result.append(SlotInput(hole.source_id, center, width, True, fab.slot_width_tol_mm))
    return result


@dataclass(frozen=True, slots=True)
class _Pair:
    target: PairTarget
    a: _NetCopper
    b: _NetCopper
    air: AirMeasurement

    def suggestion(self) -> ShiftSuggestion:
        air = self.air
        a, b = air.point_a, air.point_b
        if a == b:
            a, b = self.a.geom.centroid.coords[0], self.b.geom.centroid.coords[0]
        d = math.dist(a, b)
        direction = ((b[0] - a[0]) / d, (b[1] - a[1]) / d) if d else None
        return ShiftSuggestion(air.net_a, air.net_b, direction,
                               self.target.thresholds.clearance.required_mm - air.lower_mm)


@dataclass(frozen=True, slots=True)
class _Batch:
    slots: tuple[Slot, ...]
    nominal: tuple[PairCheck, ...]
    worst: tuple[PairCheck, ...]
    margins: tuple[float, ...]

    @property
    def passed(self) -> bool:
        return all(p.passed for p in (*self.nominal, *self.worst))

    @staticmethod
    def rank_key(slots: tuple[Slot, ...], margin: float) -> tuple:
        return (-margin, len(slots), sum(s.area_mm2 for s in slots), slots)

    def rank(self) -> tuple:
        return self.rank_key(self.slots, min(self.margins))

    def beam_rank(self) -> tuple:
        # Equal bottlenecks are common on repeated channels. Prefer progress
        # on the next-worst pair before breaking a partial tie on area.
        return (tuple(-m for m in sorted(self.margins)), *self.rank()[1:])

    def summary(self, rank: int, obstacles: _Obstacles) -> dict:
        return dict(rank=rank, selected=rank == 1, slot_count=len(self.slots),
                    slots=[asdict(s) for s in self.slots],
                    total_area_mm2=sum(s.area_mm2 for s in self.slots),
                    min_worst_margin_mm=min(self.margins),
                    min_copper_margin_mm=min(
                        obstacles.copper_margin(s.axis, s.sweep_radius(obstacles.fab))
                        for s in self.slots))


def _measure(board: BoardIR, pairs: list[_Pair], existing: list[SlotInput],
             fab: FabProfile, slots: tuple[Slot, ...]) -> _Batch:
    cuts = existing + [SlotInput(f"new-{i}", s.axis, s.width_mm, True, fab.slot_width_tol_mm)
                       for i, s in enumerate(slots, 1)]
    nominal, worst, margins = [], [], []
    for pair in pairs:
        req = pair.target.thresholds
        air = pair.air
        n, w = _measure_creepage_modes(
            pair.a, pair.b, board.outline, cuts, req.x_groove.required_mm,
            required_creepage_mm=req.creepage.required_mm, layer_id=air.layer_id,
            net_a=air.net_a, net_b=air.net_b)
        nominal.append(PairCheck(air, n))
        worst.append(PairCheck(air, w))
        margins.append(min(air.lower_mm - req.clearance.required_mm,
                           min(n.lower_mm, w.lower_mm) - req.creepage.required_mm))
    return _Batch(slots, tuple(nominal), tuple(worst), tuple(margins))


def _candidates(pair: _Pair, path: tuple[XY, ...], widths: tuple[float, ...]) -> Iterator[Slot]:
    """Try the segment normal, offsets and oblique cuts in a deterministic order."""
    req = pair.target.thresholds.creepage.required_mm
    for a, b in sorted(pairwise(path), key=lambda edge: -math.dist(*edge)):
        d = math.dist(a, b)
        if not d:
            continue
        x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        u, v = (b[0] - a[0]) / d, (b[1] - a[1]) / d
        # A shortest path between parallel pads often starts at one corner.
        # Include the symmetric cut about the pads' projected centres.
        shapes = pair.a.geom, pair.b.geom
        centres = [g.centroid.coords[0] for g in shapes]
        offset = sum((cy - y) * u - (cx - x) * v for cx, cy in centres) / 2
        span = max(abs(v) * (g.bounds[2] - g.bounds[0]) +
                   abs(u) * (g.bounds[3] - g.bounds[1]) for g in shapes)
        reach = math.sqrt(max(0.0, req**2 - d**2))
        lengths = dict.fromkeys((max(0.5, span + reach), max(0.5, span), req, max(0.5, req / 2), 1.0))
        variants = [(0, 0, 0), (0.25, 0, 0), (-0.25, 0, 0), (0, 0, 15), (0, 0, -15)]
        if abs(offset) > 1e-6:
            variants.insert(1, (0, offset, 0))
        for width in widths:
            for length in lengths:
                for along, normal, degrees in variants:
                    cx, cy = x + along*u - normal*v, y + along*v + normal*u
                    angle = math.radians(degrees)
                    dx = (-v*math.cos(angle) - u*math.sin(angle)) * length / 2
                    dy = (u*math.cos(angle) - v*math.sin(angle)) * length / 2
                    yield Slot((cx - dx, cy - dy), (cx + dx, cy + dy), width)


def _check_native_creepage(board: BoardIR, target: PairTarget, notes: list[Diagnostic]) -> str | None:
    """Check the signed target against the board without changing its provenance."""
    pair = (target.net_a, target.net_b)
    rule = resolve_creepage(board.rules, board.rule_selectors, notes, net_names=pair)
    if rule is None:
        return UNRESOLVED
    try:
        native = rule.creepage_mm
    except ValueError:
        native = None
    required = target.thresholds.creepage.required_mm
    label = f"{pair[0]} / {pair[1]} (CREEPAGE {rule.rule_name})"
    if native is None or native < 0:
        notes.append(Diagnostic(UNRESOLVED, f"{label}: missing or invalid creepageDistance"))
        return UNRESOLVED
    if required is None or required < native:
        notes.append(Diagnostic("RULE_MISMATCH", f"{label}: target {required} mm below native {native} mm"))
        return "RULE_MISMATCH"
    if native == 0:
        notes.append(Diagnostic("NATIVE_CREEPAGE_ZERO", f"{label}: retaining signed {required} mm"))
    return None


def plan_fix(board: BoardIR, targets: PairTarget | Iterable[PairTarget], *, board_sha256: str,
             fab: FabProfile = FabProfile(), keep_outs: Iterable[BaseGeometry] = (),
             document: Document | None = None, isolation_refs: Iterable[str] = ()) -> FixPlan:
    """Return a preview or a validated plan, never modify the board or the source."""
    targets = (targets,) if isinstance(targets, PairTarget) else tuple(targets)
    rules = {"fab": asdict(fab), "targets": [
        dict(net_a=t.net_a, net_b=t.net_b, layer_id=t.layer_id, air_tol_mm=t.air_tol_mm,
             thresholds=trace_pair_thresholds(t.thresholds)) for t in targets]}
    notes = []
    before = _Batch((), (), (), ())

    def result(status: str, codes=(), *, chosen=None, suggestions=(), comparisons=(),
               alternatives=()) -> FixPlan:
        slots = chosen.slots if chosen else ()
        return FixPlan(compute_plan_id(board_sha256, board.board_uuid, slots, rules), board_sha256,
                       status, slots, before.worst, chosen.nominal if chosen else (),
                       chosen.worst if chosen else (), tuple(comparisons), tuple(dict.fromkeys(codes)),
                       tuple(suggestions), tuple(notes), board.board_uuid, rules, before.nominal,
                       alternatives=alternatives)

    # Malformed records can be dropped during parsing, before per-pair selection.
    notes.extend(d for d in board.diagnostics if d.code == UNRESOLVED)
    reasons = [d.code for d in notes]
    has_native = (any(r.rule_type == "CREEPAGE" for r in board.rules)
                  or any("CREEPAGE" in s.rule_key_value for s in board.rule_selectors))
    for t in targets:
        thresholds = t.thresholds
        if thresholds.write_allowed is not True:
            reasons.extend(thresholds.refusal_reasons)
            for req in (thresholds.creepage, thresholds.clearance, thresholds.x_groove):
                notes.extend(req.diagnostics)
                reasons.extend(n.code for n in req.diagnostics
                               if n.code in (SPEC_UNCONFIRMED, UNKNOWN_DOMAIN))
            reasons.append(RULE_UNVERIFIED)
        elif has_native:
            code = _check_native_creepage(board, t, notes)
            if code:
                reasons.append(code)
    if reasons:
        return result("REFUSED", reasons)
    blocks = _board_blocks(board, fab)
    if blocks:
        return result("REFUSED", sorted(blocks))
    if not targets:
        return result("REFUSED", [UNKNOWN_DOMAIN])

    pairs, air_checks, shifts = [], [], []
    for t in targets:
        if t.layer_id not in (1, 2):
            return result("REFUSED", ["UNSUPPORTED_LAYER"])
        if not t.net_a or not t.net_b or t.net_a == t.net_b or UNKNOWN_DOMAIN in (t.net_a, t.net_b):
            return result("REFUSED", [UNKNOWN_DOMAIN])
        a, b = (_net_copper(board.copper, net, t.layer_id) for net in (t.net_a, t.net_b))
        if a.geom.is_empty or b.geom.is_empty:
            return result("REFUSED", ["MISSING_CONDUCTOR"])
        required = t.thresholds.clearance.required_mm
        # Cuts never alter the copper. Resolve the contacts once for the entire search.
        air = compute_clearance(a, b, required, net_a=t.net_a, net_b=t.net_b,
                                layer_id=t.layer_id, tol_mm=t.air_tol_mm)
        air = _attribute_clearance(air, board.copper)
        pair = _Pair(t, a, b, air)
        pairs.append(pair)
        air_checks.append(PairCheck(air, None))
        if air.lower_mm < required or air.upper_mm < required:
            shifts.append(pair.suggestion())
    if shifts:
        before = _Batch((), tuple(air_checks), tuple(air_checks), ())
        return result("REFUSED", [CLEARANCE_FAIL], suggestions=shifts)

    if document is not None:
        if document.doc_type != "PCB" or document.doc_uuid != board.board_uuid:
            return result("REFUSED", ["INVALID_TARGET_DOCUMENT"])
        try:
            keep_outs = (*keep_outs, *document_keep_outs(document))
        except ValueError:
            return result("REFUSED", [KEEP_OUT])
    existing = _existing_cuts(board, fab, document)
    obstacles = _Obstacles(board, fab, keep_outs, existing, isolation_refs)
    if obstacles.blocks:
        return result("REFUSED", sorted(obstacles.blocks))
    before = _measure(board, pairs, existing, fab, ())
    if before.passed:
        return result("NO_CHANGE", chosen=before)
    if any(not p.creepage.path_points_mm for p in (*before.nominal, *before.worst)):
        return result("REFUSED", ["NO_SURFACE_PATH"])
    x = max(t.thresholds.x_groove.required_mm for t in targets)
    tool = evaluate_slot_effectiveness(1.6, x, fab)
    widths = tuple(dict.fromkeys((tool.preferred_auto_slot_width_mm, max(1.2, tool.min_auto_slot_width_mm))))
    air_bound = min(p.clearance.lower_mm - t.thresholds.clearance.required_mm
                    for p, t in zip(before.worst, targets))
    rejected = Counter()
    seen = set()
    beam = [before]
    finalists = []
    for _ in range(MAX_SLOTS):
        children = []
        for batch in beam:
            index = min((i for i, check in enumerate(batch.worst)
                         if not check.passed or not batch.nominal[i].passed), key=batch.margins.__getitem__)
            path = batch.worst[index].creepage.path_points_mm
            for slot in _candidates(pairs[index], path, widths):
                slots = tuple(sorted((*batch.slots, slot)))
                if slots in seen:
                    continue
                seen.add(slots)
                codes = obstacles.check(slots)
                # The projected span of a whole net can reach a distant component
                # hull even when the witness crosses a clear corridor. Try one
                # shorter, concentric cut if it still spans the required length.
                required = pairs[index].target.thresholds.creepage.required_mm
                if codes == {KEEP_OUT} and slot.axis.length >= 2 * required:
                    rejected.update(codes)
                    axis = slot.axis
                    shorter = Slot(axis.interpolate(0.25, normalized=True).coords[0],
                                   axis.interpolate(0.75, normalized=True).coords[0], slot.width_mm)
                    slots = tuple(sorted((*batch.slots, shorter)))
                    if slots in seen:
                        continue
                    seen.add(slots)
                    codes = obstacles.check(slots)
                if codes:
                    rejected.update(codes)
                    continue
                # Air cannot improve. Rank the actual candidate, including any
                # shortening, before pruning against the third passing batch.
                if len(finalists) == _TOP_PLANS:
                    bound = _Batch.rank_key(slots, air_bound)
                    if bound >= finalists[-1].rank():
                        continue
                # Every accepted expansion sees the entire board and both
                # states, including targets that were already compliant.
                trial = _measure(board, pairs, existing, fab, slots)
                if any(not p.creepage.path_points_mm or p.clearance.state != "PASS"
                       for p in (*trial.worst, *trial.nominal)):
                    rejected["UNMEASURED"] += 1
                    continue
                if trial.passed:
                    finalists.append(trial)
                    finalists.sort(key=_Batch.rank)
                    del finalists[_TOP_PLANS:]
                else:
                    children.append(trial)
        # At equal margin, all deeper batches lose on slot count.
        if not children or (len(finalists) == _TOP_PLANS and min(finalists[-1].margins) >= air_bound):
            break
        beam = sorted(children, key=_Batch.beam_rank)[:BEAM_WIDTH]
    for code, count in sorted(rejected.items()):
        blockers = obstacles.blocked_by[code]
        sources = ", ".join(sorted(blockers))
        detail = f"  blocked_by={sources}" if sources else ""
        message = f"{count} rejected batches{detail}"
        if blockers and not finalists:
            locations = []
            for source, geometries in sorted(blockers.items()):
                location = dict(source=source)
                if geometries:
                    location["point_mm"] = list(nearest_points(*geometries)[1].coords[0])
                locations.append(location)
            notes.append(_Rejection(code, message, sources, locations=tuple(locations)))
        else:
            notes.append(Diagnostic(code, message, sources))
    if not finalists:
        notes.append(Diagnostic(SEARCH_LIMIT, "bounded search exhausted, feasibility unknown"))
        return result("REFUSED", [SEARCH_LIMIT, *sorted(rejected)])
    best = finalists[0]
    comparisons = []
    for i, slot in enumerate(best.slots):
        remaining = best.slots[:i] + best.slots[i+1:]
        alt = _measure(board, pairs, existing, fab, remaining) if remaining else before
        comparisons.append(Counterfactual(slot, alt.nominal, alt.worst))
    alternatives = tuple(batch.summary(i, obstacles) for i, batch in enumerate(finalists, 1))
    return result("PLANNED", chosen=best, comparisons=comparisons, alternatives=alternatives)
