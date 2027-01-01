"""Continuous, same-face surface distances in mm, with polygonal bounds.

The only zero-cost sets are the two terminals. There are no floating-copper
shortcuts. A returned path witnesses the upper bound in the more restrictive
domain. Shapely inputs describe their actual piecewise-linear geometry.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import islice, pairwise, tee
from math import cos, dist, fsum, hypot, inf, isfinite, nextafter, pi, sin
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
_Box = tuple[float, float, float, float]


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


def _shortest_link(surface: Polygon, pairs: Iterable[Edge], *, limit: float = inf,
                   limit_ref: list[float] | None = None) -> _Route:
    # Bound memory even for the Cartesian product of two copper boundaries.
    best = _Route(limit, ())
    candidates = iter(pairs)
    while chunk := set(islice(candidates, 256)):
        batch = sorted((d, edge) for edge in chunk if (d := dist(*edge)) < best.length)
        if not batch:
            continue
        length, edge = batch[0]
        if not _visible(surface, *edge):
            if len(batch) == 1:
                continue
            remaining = batch[1:]
            visible = surface.covers(linestrings([e for _, e in remaining]))
            for (length, edge), ok in zip(remaining, visible):
                if ok:
                    break
            else:
                continue
        best = _Route(length, edge)
        if limit_ref is not None:
            limit_ref[0] = length
    return best if best.points else _NO_PATH


class _Part(NamedTuple):
    geom: BaseGeometry
    bbox: _Box
    points: tuple[XY, ...]
    edges: list[tuple[Edge, _Box]]


def _parts(geom: BaseGeometry) -> Iterator[_Part]:
    if geom.is_empty:
        return
    if isinstance(geom, (Point, LineString, Polygon)):
        edges = []
        for p, q in _edges(geom):
            bbox = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
            edges.append(((p, q), bbox))
        points = tuple(dict.fromkeys(p for edge, _ in edges for p in edge))
        yield _Part(geom, geom.bounds, points, edges)
    else:
        for part in geom.geoms:
            yield from _parts(part)


def _bboxes_dist(a: _Box, b: _Box) -> float:
    return hypot(max(0.0, a[0] - b[2], b[0] - a[2]), max(0.0, a[1] - b[3], b[1] - a[3]))


def _point_bbox_dist(p: XY, box: _Box) -> float:
    return hypot(max(0.0, box[0] - p[0], p[0] - box[2]), max(0.0, box[1] - p[1], p[1] - box[3]))


def _direct_candidates_bounded(parts_a: list[_Part], parts_b: list[_Part],
                               bound_ref: list[float]) -> Iterator[Edge]:
    # A straight optimum has an endpoint at a segment end or is a common
    # normal of parallel segments. Sliding the latter reaches a segment end
    # or a grazing reflex vertex (represented separately in the graph).
    limit = nextafter(bound_ref[0], inf)
    for a in parts_a:
        for b in parts_b:
            if _bboxes_dist(a.bbox, b.bbox) > limit or a.geom.distance(b.geom) > limit:
                continue
            for src, dst, reverse in ((a, b, False), (b, a, True)):
                for p in src.points:
                    if (_point_bbox_dist(p, dst.bbox) > limit
                            or dst.geom.distance(Point(p)) > limit):
                        continue
                    for edge, bbox in dst.edges:
                        if _point_bbox_dist(p, bbox) > limit:
                            continue
                        q = _foot(p, *edge)
                        if dist(p, q) <= limit:
                            yield (q, p) if reverse else (p, q)
                            # The consumer can tighten the bound only while suspended here.
                            limit = nextafter(bound_ref[0], inf)


def _shadow_limits(v: XY, tangents: Iterable[XY], edges: list[Edge]) -> Iterator[XY]:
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


def _contact(surface: Polygon, v: XY, edges: list[Edge], tangents: Iterable[XY], *,
             limit: float = inf) -> _Route:
    points = {_foot(v, *edge) for edge in edges}
    length, closest = min((dist(v, p), p) for p in points)
    if length > nextafter(limit, inf):
        return _NO_PATH
    if length < limit and _visible(surface, v, closest):
        return _Route(length, (v, closest))
    points.update(p for edge in edges for p in edge)
    points.update(_shadow_limits(v, tangents, edges))
    points.discard(closest)
    return _shortest_link(surface, ((v, p) for p in points), limit=limit)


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


def _bent_route(surface: Polygon, a: BaseGeometry, b: BaseGeometry,
                edges_a: list[Edge], edges_b: list[Edge]) -> _Route:
    vertices, walls = _corners(surface)
    graph = nx.Graph()
    graph.add_nodes_from(["A", "B", *vertices])
    if walls:
        for (u, v), ok in zip(walls, surface.covers(linestrings(walls))):
            if ok:
                graph.add_edge(u, v, weight=dist(u, v))

    dist_a, dist_b, estimates = {}, {}, {}
    for v in vertices:
        point = Point(v)
        dist_a[v], dist_b[v] = a.distance(point), b.distance(point)
        estimates[v] = dist_a[v] + dist_b[v]

    # Every route through v pays at least its two Euclidean distances. Only
    # a feasible route can lower the upper bound, never an estimate.
    bound = inf
    contacts = {}
    for v in sorted(vertices, key=estimates.get):
        ceiling = nextafter(bound, inf)
        if estimates[v] > ceiling:
            break
        # Both contacts can reuse the full set of grazing corners. Enumerate
        # them only if a nearest projection is blocked by the surface.
        tangents_a, tangents_b = tee(
            w for w, (u, z) in vertices.items()
            if w != v and _turn(v, w, u) * _turn(v, w, z) >= 0)
        # Bound each contact independently. Even a visible A link can be
        # longer than reaching v via another corner from a different A pad.
        link_a = _contact(surface, v, edges_a, tangents_a, limit=nextafter(ceiling - dist_b[v], inf))
        link_b = _contact(surface, v, edges_b, tangents_b, limit=nextafter(ceiling - dist_a[v], inf))
        contacts[v] = link_a, link_b
        if link_a.points and link_b.points:
            bound = min(bound, link_a.length + link_b.length)

    # Preserve ring order for Dijkstra's tie breaking, including symmetric cuts.
    for v in vertices:
        if v in contacts:
            for terminal, link in zip(("A", "B"), contacts[v]):
                if link.points:
                    graph.add_edge(terminal, v, weight=link.length, point=link.points[1])

    best = _dijkstra(graph)
    ceiling = nextafter(min(bound, best.length), inf)
    graph.remove_nodes_from(v for v in vertices if estimates[v] > ceiling)
    keep = [v for v in vertices if v in graph]
    for i, u in enumerate(keep):
        candidates = []
        for v in keep[i + 1:]:
            if graph.has_edge(u, v):
                continue
            length = dist(u, v)
            # A path using this segment must also reach its two ends in
            # one of the two orientations. Keep the full surface for covers.
            if (length <= ceiling
                    and min(dist_a[u] + dist_b[v], dist_a[v] + dist_b[u]) + length <= ceiling):
                candidates.append((u, v))
        if candidates:
            for (_, v), ok in zip(candidates, surface.covers(linestrings(candidates))):
                if ok:
                    graph.add_edge(u, v, weight=dist(u, v))
    return min(best, _dijkstra(graph))


def _geodesic(surface: Polygon, a: BaseGeometry, b: BaseGeometry) -> _Route:
    prepare(surface)
    p, q = nearest_points(a, b)
    start, end = p.coords[0], q.coords[0]
    if _visible(surface, start, end):
        # The Euclidean lower bound is attained.
        return _Route(dist(start, end), (start, end))

    parts_a, parts_b = list(_parts(a)), list(_parts(b))
    edges_a = [edge for part in parts_a for edge, _ in part.edges]
    edges_b = [edge for part in parts_b for edge, _ in part.edges]
    bent = _bent_route(surface, a, b, edges_a, edges_b)
    bound = [bent.length]
    direct = _shortest_link(surface, _direct_candidates_bounded(parts_a, parts_b, bound),
                            limit=bent.length, limit_ref=bound)
    return min(bent, direct)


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
