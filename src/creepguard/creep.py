"""Continuous, same-face surface distances in mm, with polygonal bounds.

The only zero-cost sets are the two terminals. There are no floating-copper
shortcuts. A returned path witnesses the upper bound in the more restrictive
domain. Shapely inputs describe their actual piecewise-linear geometry.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import islice, pairwise
from math import cos, dist, fsum, inf, isfinite, nextafter, pi, sin
from typing import Literal, NamedTuple

import networkx as nx
from shapely import linestrings, prepare, union_all
from shapely.geometry import LineString, MultiPoint, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from .air import (
    AirMeasurement, Capsule, Circle, Geometry, LayerId, _DrilledCircle, _NetCopper,
    _check_mm, _cross_layer, _verdict, compute_clearance,
)
from .fab import FabProfile, evaluate_slot_effectiveness
from .log import Diagnostic
from .model import XY

Mode = Literal["nominal", "worst_case"]
Edge = tuple[XY, XY]


@dataclass(frozen=True, slots=True)
class SlotInput:
    """A filled hole. A round slot may also be supplied as a point or straight axis."""

    slot_id: str
    geom: Geometry
    nominal_width_mm: float
    is_round_slot: bool = False
    width_tol_mm: float = 0.2
    position_err_mm: float = 0.0

    def shape(self) -> Geometry:
        if self.is_round_slot:
            if isinstance(self.geom, Point):
                return Circle(self.geom.coords[0], self.nominal_width_mm / 2)
            if isinstance(self.geom, LineString) and len(self.geom.coords) == 2:
                return Capsule(*self.geom.coords, self.nominal_width_mm / 2)
        return self.geom


@dataclass(frozen=True, slots=True)
class CreepMeasurement:
    layer_id: LayerId
    net_a: str
    net_b: str
    mode: Mode
    lower_mm: float
    upper_mm: float
    path_points_mm: tuple[XY, ...]
    crossed_slot_ids: tuple[str, ...]
    bridged_slot_ids: tuple[str, ...]
    effective_slot_ids: tuple[str, ...]
    state: str
    diagnostics: tuple[Diagnostic, ...]
    detoured_slot_ids: tuple[str, ...] = ()


class _Route(NamedTuple):
    length: float
    points: tuple[XY, ...]


_NO_PATH = _Route(inf, ())


def _edges(geom: BaseGeometry) -> Iterator[Edge]:
    """Include hole rings, open tracks, point terminals and multipart copper."""
    if isinstance(geom, Point):
        yield geom.coords[0], geom.coords[0]
    elif isinstance(geom, LineString):
        yield from pairwise(geom.coords)
    elif isinstance(geom, Polygon):
        yield from _edges(geom.exterior)
        for ring in geom.interiors:
            yield from _edges(ring)
    else:
        for part in geom.geoms:
            if not part.is_empty:
                yield from _edges(part)


def _sweep(axis: BaseGeometry, radius: float, n: int, outer: bool) -> Polygon:
    # Minkowski sum of a segment and a regular n-gon. Its circumradius
    # (inner) or apothem (outer) equals the analytic disk radius.
    if outer:
        radius /= cos(pi / n)
    phase = pi / n if outer else 0.0
    angles = (phase + 2 * pi * i / n for i in range(n))
    disk = [(radius * cos(t), radius * sin(t)) for t in angles]
    return MultiPoint([(x + dx, y + dy) for x, y in axis.coords for dx, dy in disk]).convex_hull


def _bounds(geom: Geometry, n: int, shrink: float = 0.0) -> tuple[BaseGeometry, BaseGeometry]:
    """Inner then outer set. Erode the analytic radii before polygonization."""
    if isinstance(geom, _NetCopper):
        if not geom.circles:
            return geom.polygonal, geom.polygonal
        # Union preserves inclusion. Never use the display polygons as outer bounds.
        inner, outer = zip(*(_bounds(disk, n) for disk in geom.circles))
        return union_all([geom.polygonal, *inner]), union_all([geom.polygonal, *outer])
    if isinstance(geom, (Circle, Capsule)):
        radius = geom.radius_mm - shrink
        if radius <= 0:
            core = Polygon() if shrink else geom.axis
            return core, core
        axis = geom.axis
        inner, outer = _sweep(axis, radius, n, False), _sweep(axis, radius, n, True)
        if isinstance(geom, _DrilledCircle):
            # Subtraction reverses the inclusion order for the drill.
            drill_i, drill_o = _bounds(geom.drill, n)
            return inner.difference(drill_o), outer.difference(drill_i)
        return inner, outer
    if not shrink:
        return geom, geom
    if isinstance(geom, Polygon) and geom.equals(geom.convex_hull):
        # Convex erosion consists of parallel straight offsets only.
        core = geom.buffer(-shrink)
        return core, core

    # At concave corners erosion creates arcs. Subtract outer/inner sweeps
    # of the entire boundary (including holes) to bound those arcs as well.
    def eroded(outer: bool) -> BaseGeometry:
        strips = [_sweep(LineString(edge), shrink, n, outer) for edge in _edges(geom)]
        return geom.difference(union_all(strips))

    # An empty inner approximation alone cannot rule out a small surviving core.
    outer = eroded(False)
    if outer.is_empty:
        empty = Polygon()
        return empty, empty
    return eroded(True), outer


def _turn(a: XY, b: XY, c: XY) -> float:
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])


def _corners(surface: Polygon) -> tuple[dict[XY, Edge], list[Edge]]:
    """Reflex turns of the final free domain, including cuts clipped to the board."""
    vertices = {}
    walls = []
    for index, ring in enumerate((surface.exterior, *surface.interiors)):
        points = list(dict.fromkeys(ring.coords))
        # Orient every ring so the walking surface is on the left.
        if ring.is_ccw != (index == 0):
            points.reverse()
        for i, v in enumerate(points):
            u, w = points[i - 1], points[(i + 1) % len(points)]
            if _turn(u, v, w) < 0:
                vertices[v] = (u, w)
            walls.append((u, v))
    return vertices, [(u, v) for u, v in walls if u in vertices and v in vertices]


def _foot(p: XY, a: XY, b: XY) -> XY:
    dx, dy = b[0] - a[0], b[1] - a[1]
    dot = (p[0] - a[0]) * dx + (p[1] - a[1]) * dy
    if dot <= 0:
        return a
    norm = dx * dx + dy * dy
    if dot >= norm:
        return b
    return a[0] + dx * (dot / norm), a[1] + dy * (dot / norm)


def _visible(surface: Polygon, a: XY, b: XY) -> bool:
    return surface.covers(Point(a) if a == b else LineString([a, b]))


def _shortest_link(surface: Polygon, pairs: Iterable[Edge]) -> _Route:
    # Bound memory even for the Cartesian product of two copper boundaries.
    best = _NO_PATH
    candidates = iter(pairs)
    while chunk := set(islice(candidates, 256)):
        batch = sorted((edge for edge in chunk if dist(*edge) < best.length),
                       key=lambda edge: (dist(*edge), edge))
        if not batch:
            continue
        if _visible(surface, *batch[0]):
            best = _Route(dist(*batch[0]), batch[0])
            continue
        if len(batch) == 1:
            continue
        remaining = batch[1:]
        for edge, ok in zip(remaining, surface.covers(linestrings(remaining))):
            if ok:
                best = _Route(dist(*edge), edge)
                break
    return best


def _direct_candidates(a: list[Edge], b: list[Edge]) -> Iterator[Edge]:
    # A straight optimum has an endpoint at a segment end or is a common
    # normal of parallel segments. Sliding the latter reaches a segment end
    # or a grazing reflex vertex (represented separately in the graph).
    for p in dict.fromkeys(p for edge in a for p in edge):
        for edge in b:
            yield p, _foot(p, *edge)
    for q in dict.fromkeys(q for edge in b for q in edge):
        for edge in a:
            yield _foot(q, *edge), q


def _shadow_limits(v: XY, tangents: list[XY], edges: list[Edge]) -> Iterator[XY]:
    # On a partially visible edge a visibility interval may end inside the
    # edge. Intersect it with the ray from v through each grazing corner w.
    for w in tangents:
        dx, dy = w[0] - v[0], w[1] - v[1]
        for a, b in edges:
            sx, sy = b[0] - a[0], b[1] - a[1]
            det = dx * sy - dy * sx
            if det == 0:
                continue
            ax, ay = a[0] - v[0], a[1] - v[1]
            t = (ax * sy - ay * sx) / det
            u = (ax * dy - ay * dx) / det
            if t >= 1 and 0 < u < 1:
                yield a[0] + u * sx, a[1] + u * sy


def _contact(surface: Polygon, v: XY, edges: list[Edge], tangents: list[XY]) -> _Route:
    points = {_foot(v, *edge) for edge in edges}
    closest = min(points, key=lambda p: (dist(v, p), p))
    if _visible(surface, v, closest):
        return _Route(dist(v, closest), (v, closest))
    points.update(p for edge in edges for p in edge)
    points.update(_shadow_limits(v, tangents, edges))
    points.discard(closest)
    return _shortest_link(surface, ((v, p) for p in points))


def _dijkstra(graph: nx.Graph) -> _Route:
    try:
        _, nodes = nx.single_source_dijkstra(graph, "A", "B")
    except nx.NetworkXNoPath:
        return _NO_PATH
    start = graph["A"][nodes[1]]["point"]
    end = graph[nodes[-2]]["B"]["point"]
    points = [start]
    for v in nodes[1:-1]:
        if v != points[-1]:
            points.append(v)
    if end != points[-1] or len(points) == 1:
        points.append(end)
    return _Route(fsum(dist(u, v) for u, v in pairwise(points)), tuple(points))


def _geodesic(surface: Polygon, a: BaseGeometry, b: BaseGeometry) -> _Route:
    prepare(surface)
    p, q = nearest_points(a, b)
    start, end = p.coords[0], q.coords[0]
    if _visible(surface, start, end):
        # The Euclidean lower bound is attained.
        return _Route(dist(start, end), (start, end))

    edges_a, edges_b = list(_edges(a)), list(_edges(b))
    direct = _shortest_link(surface, _direct_candidates(edges_a, edges_b))
    vertices, walls = _corners(surface)
    graph = nx.Graph()
    graph.add_nodes_from(["A", "B", *vertices])
    estimates = {}
    for v in vertices:
        point = Point(v)
        estimates[v] = a.distance(point) + b.distance(point)
        if estimates[v] > nextafter(direct.length, inf):
            continue
        # A grazing line has both incident walls on the same side. The full
        # covers test still applies to every candidate, including tangencies.
        tangents = [w for w, (u, z) in vertices.items()
                    if w != v and _turn(v, w, u) * _turn(v, w, z) >= 0]
        for terminal, edges in (("A", edges_a), ("B", edges_b)):
            link = _contact(surface, v, edges, tangents)
            if link.points:
                graph.add_edge(terminal, v, weight=link.length, point=link.points[1])

    # Cheap feasible paths around individual walls give a first upper bound.
    # Keep the full surface for every covers predicate, even after pruning.
    for u, v in walls:
        if _visible(surface, u, v):
            graph.add_edge(u, v, weight=dist(u, v))
    best = min(direct, _dijkstra(graph))
    graph.remove_nodes_from(v for v in vertices if estimates[v] > nextafter(best.length, inf))
    keep = [v for v in vertices if v in graph]
    for i, u in enumerate(keep):
        others = [v for v in keep[i + 1:] if not graph.has_edge(u, v)]
        if others:
            # Vectorized S_valid.covers(LineString([u, v])) for each pair.
            visible = surface.covers(linestrings([(u, v) for v in others]))
            for v, ok in zip(others, visible):
                if ok:
                    graph.add_edge(u, v, weight=dist(u, v))
    return min(best, _dijkstra(graph))


def _solve(outline: BaseGeometry, a: BaseGeometry, b: BaseGeometry,
           holes: list[BaseGeometry]) -> _Route | None:
    """None means missing contact. Infinity means two separate board pieces."""
    holes = [hole for hole in holes if not hole.is_empty]
    surface = outline.difference(union_all(holes)) if holes else outline
    if not surface.intersects(a) or not surface.intersects(b):
        return None
    pieces = [surface] if isinstance(surface, Polygon) else surface.geoms
    best = _NO_PATH
    for piece in pieces:
        if not piece.intersects(a) or not piece.intersects(b):
            continue
        ga = a if piece.covers(a) else piece.intersection(a)
        gb = b if piece.covers(b) else piece.intersection(b)
        route = _geodesic(piece, ga, gb)
        if not route.points:
            # A graph failure on one connected polygon cannot certify a cut.
            return None
        best = min(best, route)
    return best


def _envelope(a: Geometry, b: Geometry, outline: Geometry, cuts: list[tuple[Geometry, float]],
              max_interval_mm: float, max_segments: int,
              notes: list[Diagnostic], *, required_mm: float | None, adaptive_refine: bool,
              refine_interval_mm: float, refine_max_segments: int) -> tuple[float, _Route, list[BaseGeometry]]:
    lower, best = 0.0, _NO_PATH
    best_holes = []
    n = 32
    refined = False
    failure = None
    target_interval, limit = max_interval_mm, max_segments
    can_refine = adaptive_refine and (refine_interval_mm < max_interval_mm or refine_max_segments > max_segments)
    while True:
        ai, ao = _bounds(a, n)
        bi, bo = _bounds(b, n)
        board_i, board_o = _bounds(outline, n)
        holes = [_bounds(shape, n, shrink) for shape, shrink in cuts]
        # The relaxed problem contains every true path. Every path in the
        # restrictive problem is feasible on the true board.
        relaxed = _solve(board_o, ao, bo, [inner for inner, _ in holes])
        if relaxed is None:
            notes.append(Diagnostic("NO_SURFACE_PATH", "missing terminal contact or unresolved path"))
            failure = 0.0
            break
        if not relaxed.points:
            notes.append(Diagnostic("DISCONNECTED_BOARD", "terminals on separate board pieces"))
            failure = inf
            break
        outer_holes = [outer for _, outer in holes]
        exact = ai is ao and bi is bo and board_i is board_o and all(i is o for i, o in holes)
        strict = relaxed if exact else _solve(board_i, ai, bi, outer_holes)
        previous = lower, best.length
        lower = max(lower, relaxed.length)
        if strict is not None and strict < best:
            # The winning witness may come from an earlier refinement.
            best, best_holes = strict, outer_holes
        if lower > best.length:
            notes.append(Diagnostic("INCONSISTENT_BOUNDS", "polygonal bounds inverted"))
            failure = 0.0
            break
        borderline = required_mm is not None and bool(best.points) and lower < required_mm <= best.length
        stagnant = best.points and previous == (lower, best.length)
        if refined and not borderline:
            break
        if best.length - lower < target_interval or n >= limit or stagnant:
            # Continue from the last resolution, preserving both certified bounds.
            if refined or not can_refine or not borderline or n >= refine_max_segments:
                break
            refined = True
            target_interval, limit = refine_interval_mm, refine_max_segments
        n = min(2 * n, limit)
    if refined:
        notes.append(Diagnostic("ADAPTIVE_REFINED", f"refined boundary interval at {n} segments: "
                                f"[{lower:.6f}, {best.length:.6f}] mm vs {required_mm:.6f} mm"))
    if failure is not None:
        return failure, _NO_PATH, []
    if best.length - lower >= target_interval:
        notes.append(Diagnostic("INTERVAL_NOT_CONVERGED", f"interval still wide at {n} segments"))
    return lower, best, best_holes


def _detoured(path: _Route, effective: list[str], holes: list[BaseGeometry]) -> tuple[str, ...]:
    """Attribute bends on the actual restrictive walls, excluding straight tangencies."""
    points = path.points
    turns = [b for a, b, c in zip(points, points[1:], points[2:]) if _turn(a, b, c)]
    if not turns:
        return ()
    bends = MultiPoint(turns)
    return tuple(sid for sid, hole in zip(effective, holes, strict=True)
                 if not hole.is_empty and hole.boundary.intersects(bends))


def _crossed(path: _Route, slots: Iterable[SlotInput]) -> tuple[str, ...]:
    """Nominal slot interiors traversed by the witness, excluding mere wall contact."""
    if not path.points or not path.length:
        return ()
    line = LineString(path.points)
    ids = []
    for slot in slots:
        geom = slot.shape()
        if isinstance(geom, (Circle, Capsule)):
            crossed = line.distance(geom.axis) < geom.radius_mm
        else:
            crossed = line.relate_pattern(geom, "T********")
        if crossed:
            ids.append(slot.slot_id)
    return tuple(ids)


def _validate(geom: Geometry, *, area: bool = False) -> None:
    if isinstance(geom, _NetCopper):
        if area:
            raise ValueError("net copper is only valid as a terminal")
        geom = geom.geom
    if isinstance(geom, (Circle, Capsule)):
        if area and not geom.radius_mm:
            raise ValueError("an outline or cut must have positive area")
        return
    if geom.is_empty or not geom.is_valid or geom.has_z:
        raise ValueError("expected valid non-empty planar geometry")
    if area and not isinstance(geom, (Polygon, MultiPolygon)):
        raise ValueError("expected a polygonal outline or cut")


def evaluate_creepage_envelope(
    geom_a: Geometry, geom_b: Geometry, outline: Geometry, slots: Iterable[SlotInput] = (),
    x_groove_mm: float = 1.0, required_mm: float | None = None, *, mode: Mode = "nominal",
    layer_id: LayerId = 1, net_a: str = "", net_b: str = "",
    max_interval_mm: float = 0.05, max_segments: int = 256,
    adaptive_refine: bool = True, refine_interval_mm: float = 0.008,
    refine_max_segments: int | None = None,
) -> CreepMeasurement:
    """Measure between conductors in a board outline before slot subtraction.

    The default X is 1 mm (PD2). Supply the resolved groove and creepage
    requirements for other rules. A layer pair denotes the two terminal layers.
    Only a threshold inside the first interval can trigger a second pass.
    In worst_case, the bounds describe the guaranteed core of each active cut.
    """
    if mode not in ("nominal", "worst_case"):
        raise ValueError("expected nominal or worst_case")
    if _cross_layer(layer_id):
        note = Diagnostic("CROSS_LAYER_UNSUPPORTED", f"no 3D surface path for {layer_id}")
        return CreepMeasurement(layer_id, net_a, net_b, mode, 0.0, inf, (), (), (), (),
                                "UNMEASURED", (note,))
    if required_mm is not None:
        _check_mm(required_mm)
    for mm in (x_groove_mm, max_interval_mm, refine_interval_mm):
        if type(mm) not in (int, float) or not isfinite(mm) or mm <= 0:
            raise ValueError("expected positive finite X and interval in mm")
    if type(max_segments) is not int or max_segments < 32:
        raise ValueError("max_segments must be at least 32")
    if refine_max_segments is not None and (type(refine_max_segments) is not int or refine_max_segments < 32):
        raise ValueError("refine_max_segments must be None or an integer of at least 32")
    if refine_max_segments is None:
        refine_max_segments = max(max_segments, 1024) if max_segments >= 256 else max_segments
    _validate(geom_a)
    _validate(geom_b)
    _validate(outline, area=True)
    notes = []
    effective, bridged, cuts, traversable = [], [], [], []
    worst = mode == "worst_case"
    for slot in slots:
        if (type(slot.position_err_mm) not in (int, float) or not isfinite(slot.position_err_mm)
                or slot.position_err_mm < 0):
            raise ValueError("position_err_mm must be finite and non-negative")
        shape = slot.shape()
        _validate(shape, area=True)
        fab = FabProfile(slot_width_tol_mm=slot.width_tol_mm)
        check = evaluate_slot_effectiveness(slot.nominal_width_mm, x_groove_mm, fab)
        if check.margin_warning:
            notes.append(Diagnostic("TOLERANCE_MARGIN_WARNING",
                                    f"{slot.slot_id} falls below X at minimum width", slot.slot_id))
        active = check.worst_effective if worst else check.nominal_effective
        if active:
            effective.append(slot.slot_id)
            # Only the core removed under every allowed translation earns credit.
            shrink = slot.width_tol_mm / 2 if worst else 0.0
            if worst and slot.position_err_mm:
                # At exact collapse, 0.1 + 0.7 in binary leaves a spurious thin wall.
                shrink = float(Decimal(str(shrink)) + Decimal(str(slot.position_err_mm)))
            cuts.append((shape, shrink))
        else:
            bridged.append(slot.slot_id)
        if not active or (worst and (slot.width_tol_mm or slot.position_err_mm)):
            traversable.append(slot)

    lower, upper, holes = _envelope(
        geom_a, geom_b, outline, cuts, max_interval_mm, max_segments, notes,
        required_mm=required_mm, adaptive_refine=adaptive_refine,
        refine_interval_mm=min(max_interval_mm, refine_interval_mm), refine_max_segments=refine_max_segments)
    state = _verdict(lower, upper.length, required_mm) if upper.points else "UNMEASURED"
    return CreepMeasurement(
        layer_id, net_a, net_b, mode, lower, upper.length, upper.points,
        _crossed(upper, traversable), tuple(bridged), tuple(effective), state, tuple(notes),
        detoured_slot_ids=_detoured(upper, effective, holes),
    )


def _measure_creepage_modes(
    geom_a: Geometry, geom_b: Geometry, outline: Geometry, slots: Iterable[SlotInput],
    x_groove_mm: float, *,
    required_creepage_mm: float | None = None, layer_id: LayerId = 1,
    net_a: str = "", net_b: str = "", max_interval_mm: float = 0.05, max_segments: int = 256,
    adaptive_refine: bool = True, refine_interval_mm: float = 0.008,
    refine_max_segments: int | None = None,
) -> tuple[CreepMeasurement, CreepMeasurement]:
    slots = tuple(slots)

    def measure(mode: Mode) -> CreepMeasurement:
        return evaluate_creepage_envelope(
            geom_a, geom_b, outline, slots, x_groove_mm, required_creepage_mm, mode=mode,
            layer_id=layer_id, net_a=net_a, net_b=net_b,
            max_interval_mm=max_interval_mm, max_segments=max_segments,
            adaptive_refine=adaptive_refine, refine_interval_mm=refine_interval_mm,
            refine_max_segments=refine_max_segments,
        )

    return measure("nominal"), measure("worst_case")


def measure_pair_both_distances(
    geom_a: Geometry, geom_b: Geometry, outline: Geometry, slots: Iterable[SlotInput] = (),
    x_groove_mm: float = 1.0, *, required_clearance_mm: float | None = None,
    required_creepage_mm: float | None = None, layer_id: LayerId = 1,
    net_a: str = "", net_b: str = "", source_a: str = "", source_b: str = "",
    tol_mm: float = 0.0, max_interval_mm: float = 0.05, max_segments: int = 256,
    adaptive_refine: bool = True, refine_interval_mm: float = 0.008,
    refine_max_segments: int | None = None,
) -> tuple[AirMeasurement, CreepMeasurement, CreepMeasurement]:
    """Return independent clearance, nominal creepage and worst-case creepage."""
    air = compute_clearance(geom_a, geom_b, required_clearance_mm, layer_id=layer_id,
                            net_a=net_a, net_b=net_b, source_a=source_a, source_b=source_b,
                            tol_mm=tol_mm)
    nominal, worst = _measure_creepage_modes(
        geom_a, geom_b, outline, slots, x_groove_mm, required_creepage_mm=required_creepage_mm,
        layer_id=layer_id, net_a=net_a, net_b=net_b,
        max_interval_mm=max_interval_mm, max_segments=max_segments, adaptive_refine=adaptive_refine,
        refine_interval_mm=refine_interval_mm, refine_max_segments=refine_max_segments)
    return air, nominal, worst
