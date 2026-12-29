"""Same-layer clearance in mm. Only the two conductors enter this calculation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import dist, isfinite, inf
from typing import TypeAlias

from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from .log import Diagnostic
from .model import CopperFeature, XY

Layer: TypeAlias = int | str
LayerId: TypeAlias = Layer | tuple[Layer, Layer]


def _check_mm(value: float) -> None:
    if type(value) not in (float, int) or not isfinite(value) or value < 0:
        raise ValueError("expected finite non-negative millimetres")


def _check_xy(point: XY) -> None:
    if len(point) != 2 or not all(map(isfinite, point)):
        raise ValueError("expected finite planar coordinates")


@dataclass(frozen=True, slots=True)
class Circle:
    center: XY
    radius_mm: float

    def __post_init__(self) -> None:
        _check_xy(self.center)
        _check_mm(self.radius_mm)

    @property
    def axis(self) -> Point:
        return Point(self.center)


@dataclass(frozen=True, slots=True)
class Capsule:
    """The segment from start to end swept by a disk of radius_mm."""

    start: XY
    end: XY
    radius_mm: float

    def __post_init__(self) -> None:
        _check_xy(self.start)
        _check_xy(self.end)
        _check_mm(self.radius_mm)

    @property
    def axis(self) -> Point | LineString:
        if self.start == self.end:
            return Point(self.start)
        return LineString([self.start, self.end])


Geometry: TypeAlias = BaseGeometry | Circle | Capsule


@dataclass(frozen=True, slots=True)
class AirMeasurement:
    layer_id: LayerId
    net_a: str
    net_b: str
    lower_mm: float
    upper_mm: float
    point_a: XY | None
    point_b: XY | None
    source_a: str
    source_b: str
    state: str
    diagnostics: tuple[Diagnostic, ...]


def _attribute_clearance(air: AirMeasurement, copper: Sequence[CopperFeature]) -> AirMeasurement:
    """Resolve union contact points against the original, unrounded copper on each net."""
    def source(net: str, xy: XY | None) -> str:
        if xy is None:
            return ""
        point = Point(xy)
        candidates = (c for c in copper if c.layer_id == air.layer_id and c.net_name == net
                      and not c.geom.is_empty)
        # Several features may share the contact. Prefer a traceable component on ties.
        feature = min(candidates, default=None, key=lambda c: (
            c.geom.distance(point), not c.source_id, not c.component_ref,
            c.component_ref or "", c.source_type, c.source_id))
        if feature and feature.source_id:
            if feature.component_ref:
                # Footprint primitives already carry the instance ID, e.g. J1:pad1.
                local = feature.source_id.removeprefix(feature.component_ref + ":")
                return f"{feature.component_ref}.{local}"
            if feature.source_type:
                return f"{feature.source_type}:{feature.source_id}"
            return feature.source_id
        return f"L{air.layer_id}@({xy[0]:.3f}, {xy[1]:.3f}) mm"

    return replace(air, source_a=source(air.net_a, air.point_a),
                   source_b=source(air.net_b, air.point_b))


def _cross_layer(layer_id: LayerId) -> bool:
    return isinstance(layer_id, tuple) and layer_id[0] != layer_id[1]


def _verdict(lower: float, upper: float, required_mm: float | None) -> str:
    """Compare a supplied geometric threshold. Rule eligibility belongs to M3."""
    if required_mm is None:
        return "MEASURED"
    _check_mm(required_mm)
    if lower >= required_mm:
        return "PASS"
    if upper < required_mm:
        return "FAIL"
    return "UNMEASURED"


def _axis_radius(geom: Geometry) -> tuple[BaseGeometry, float]:
    if isinstance(geom, (Circle, Capsule)):
        return geom.axis, geom.radius_mm
    return geom, 0.0


def compute_clearance(geom_a: Geometry, geom_b: Geometry, required_mm: float | None = None, *,
                      layer_id: LayerId = 1, net_a: str = "", net_b: str = "",
                      source_a: str = "", source_b: str = "", tol_mm: float = 0.0) -> AirMeasurement:
    """Use a layer pair such as (1, 2) for a cross-layer request.

    tol_mm is the absolute uncertainty on the resulting distance. Contact
    points always refer to the nominal geometry. Missing thresholds give a
    measurement without a compliance decision.
    """
    _check_mm(tol_mm)
    if _cross_layer(layer_id):
        note = Diagnostic("CROSS_LAYER_UNSUPPORTED", f"no 3D clearance for {layer_id}")
        return AirMeasurement(layer_id, net_a, net_b, 0.0, inf, None, None,
                              source_a, source_b, "UNMEASURED", (note,))

    a, ra = _axis_radius(geom_a)
    b, rb = _axis_radius(geom_b)
    if any(g.is_empty or not g.is_valid or g.has_z for g in (a, b)):
        raise ValueError("expected valid non-empty planar conductors")
    pa, pb = nearest_points(a, b)
    p, q = pa.coords[0], pb.coords[0]
    length = dist(p, q)
    gap = max(0.0, length - (ra + rb))
    if length and (ra or rb):
        # In an overlap, exhibit a single common point on the axis connector.
        dx, dy = (q[0] - p[0]) / length, (q[1] - p[1]) / length
        p = q if ra >= length else (p[0] + ra * dx, p[1] + ra * dy)
        q = p if not gap else (q[0] - rb * dx, q[1] - rb * dy)

    lower, upper = max(0.0, gap - tol_mm), gap + tol_mm
    return AirMeasurement(layer_id, net_a, net_b, lower, upper, p, q, source_a, source_b,
                          _verdict(lower, upper, required_mm), ())
