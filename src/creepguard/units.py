"""Lengths on the wire. Millimetres are the only common representation."""

from dataclasses import dataclass
from math import isfinite


def _number(x: float) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise ValueError("expected a finite number")
    try:
        if isfinite(x):
            return float(x)
    except OverflowError:
        pass
    raise ValueError("non-finite length")


@dataclass(frozen=True, slots=True)
class _Length:
    value: float

    def __post_init__(self) -> None:
        _number(self.value)


class RuleLength(_Length):
    """TRuleContext length in 10 mil increments."""

    __slots__ = ()


class PcbLength(_Length):
    """PCB length in mil."""

    __slots__ = ()


class SchLength(_Length):
    """Schematic length in 10 mil increments."""

    __slots__ = ()


def rule_mm(x: float | RuleLength) -> float:
    return 0.254 * (x.value if isinstance(x, RuleLength) else _number(x))


def pcb_mm(x: float | PcbLength) -> float:
    return 0.0254 * (x.value if isinstance(x, PcbLength) else _number(x))


def poured_mm(x: float) -> float:
    """POURED.pourFill lengths in 10 mil increments, including strokeWidth.

    Observed in .epro2 editVersion 3.2.91 and 4.1.140. Other versions
    remain unverified. Parent POUR contours still use ordinary PCB mil.
    """
    return 0.254 * _number(x)


def mm_to_pcb(mm: float) -> float:
    return _number(mm) / 0.0254


def sch_mm(x: float | SchLength) -> float:
    return 0.254 * (x.value if isinstance(x, SchLength) else _number(x))
