"""Routing limits in mm. Bridge and web minima are planning policies only.

Ordinary routing tolerance and recommended copper setback:
https://www.jlc.com/portal/server_guide_39801.html
The default auto setback includes extra tool margin. No stiffness is guaranteed.
"""

from dataclasses import dataclass, fields
from decimal import Decimal
from math import isfinite


def _mm(value: float) -> Decimal:
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("expected finite non-negative millimetres")
    # Compare decimal dimensions at the specified limits without an epsilon.
    return Decimal(str(value))


@dataclass(frozen=True, slots=True)
class FabProfile:
    name: str = "jlc_standard_routing"
    min_slot_width_mm: float = 1.0
    slot_width_tol_mm: float = 0.2
    min_copper_to_slot_mm: float = 0.2
    recommended_copper_to_slot_mm: float = 0.3
    default_copper_to_slot_mm: float = 0.4
    min_edge_bridge_mm: float = 1.5
    min_slot_web_mm: float = 1.0
    position_err_mm: float | None = 0.0

    def __post_init__(self) -> None:
        for f in fields(self):
            if f.name == "name" or (f.name == "position_err_mm" and self.position_err_mm is None):
                continue
            _mm(getattr(self, f.name))
        if not (0.2 <= self.min_copper_to_slot_mm <= self.recommended_copper_to_slot_mm
                <= self.default_copper_to_slot_mm) or not self.min_slot_width_mm:
            raise ValueError("invalid routing limits")


@dataclass(frozen=True, slots=True)
class SlotEval:
    nominal_effective: bool
    worst_effective: bool
    manufacturable: bool
    margin_warning: bool
    min_auto_slot_width_mm: float
    codes: tuple[str, ...]
    worst_width_mm: float | None = None

    @property
    def preferred_auto_slot_width_mm(self) -> float:
        return max(1.6, self.min_auto_slot_width_mm)

    @property
    def auto_allowed(self) -> bool:
        return self.manufacturable and self.worst_effective and "TOL_UNKNOWN" not in self.codes


def evaluate_slot_effectiveness(nominal_width_mm: float, x_groove_mm: float,
                                fab: FabProfile = FabProfile()) -> SlotEval:
    """Position error affects placement, independently of the width test."""
    width, x, tol = map(_mm, (nominal_width_mm, x_groove_mm, fab.slot_width_tol_mm))
    if x == 0:
        raise ValueError("X must be positive")
    worst = width - tol
    manufacturable = nominal_width_mm >= fab.min_slot_width_mm
    warning = width >= x > worst
    codes = []
    if not manufacturable:
        codes.append("SLOT_UNMANUFACTURABLE")
    if warning:
        codes.append("TOLERANCE_MARGIN_WARNING")
    if fab.position_err_mm is None:
        codes.append("TOL_UNKNOWN")
    return SlotEval(width >= x, worst >= x, manufacturable, warning,
                    max(fab.min_slot_width_mm, float(x + tol)), tuple(codes), float(worst))


@dataclass(frozen=True, slots=True)
class CopperMargin:
    hard_violation: bool
    auto_allowed: bool
    codes: tuple[str, ...]

    def __bool__(self) -> bool:
        return self.auto_allowed


def check_copper_to_slot_margin(dist_to_swept_mm: float,
                                fab: FabProfile = FabProfile()) -> CopperMargin:
    """Distance to the swept cutter boundary, before independent placement error."""
    distance = _mm(dist_to_swept_mm)
    codes = []
    if fab.position_err_mm is None:
        codes.append("TOL_UNKNOWN")
    else:
        distance -= _mm(fab.position_err_mm)
    hard = distance < _mm(fab.min_copper_to_slot_mm)
    if hard:
        codes.append("COPPER_HIT")
    elif distance < _mm(fab.recommended_copper_to_slot_mm):
        codes.append("BELOW_RECOMMENDED_MARGIN")
    if distance < _mm(fab.default_copper_to_slot_mm):
        codes.append("AUTO_SLOT_MARGIN")
    return CopperMargin(hard, not codes, tuple(codes))
