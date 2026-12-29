"""Closed M3 rule set. All dimensional outputs are millimetres.

Only the C04 groove rows have public verification. The remaining rows are
secondary-source examples for E1/E2, even with reference_mode=True. They
cannot establish compliance or authorize write-back. The IEC data cover
only PD2, explicitly specified/assumed IIIa, and 250..320 V RMS at <=30 kHz.
IPC conductor spacing is a separate metric, with no slot credit.
PROJECT_SPEC_VERIFIED records the project's explicit sign-off reference.
It makes no claim about verification of the original standard.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import astuple, dataclass, replace
from decimal import ROUND_CEILING, Decimal
from math import isfinite
from unicodedata import normalize

from .domain import UNKNOWN_DOMAIN, PairRule
from .log import Diagnostic

VERIFIED_PUBLIC = "VERIFIED_PUBLIC"
PROJECT_SPEC_VERIFIED = "PROJECT_SPEC_VERIFIED"
RULE_UNVERIFIED = "RULE_UNVERIFIED"
SPEC_UNCONFIRMED = "SPEC_UNCONFIRMED"
_BLOCKED_STATES = (UNKNOWN_DOMAIN, "FAIL", "UNMEASURED")
_60664 = "IEC 60664-1"
_62368 = "IEC 62368-1"
_IPC = "IPC-2221B"
_EDITIONS = {_60664: "2020", _62368: "2023", _IPC: "2012"}
_SOURCES = {
    _60664: "https://citationregulator.vofoxsolutions.com/iec/100",
    _62368: "https://citationregulator.vofoxsolutions.com/iec/120",
    _IPC: "https://www.atlaspcb.com/tools/conductor-spacing-calculator/",
}

# C04, IEC 60664-1:2020 §6.8 Table 1. Edition identification:
# https://webstore.iec.ch/en/publication/59671
_PUBLIC_ROWS = tuple(
    (_60664, "2020", "6.8", "Table 1", f"PD{pd}", "X", ("C04",),
     "X_GROOVE", width, "mm", "pollution degree", "none", _SOURCES[_60664], VERIFIED_PUBLIC)
    for pd, width in ((1, 0.25), (2, 1.0), (3, 1.5))
)


@dataclass(frozen=True, slots=True)
class RuleEntry:
    standard_id: str
    edition: str
    clause: str
    table_ref: str
    row: str
    column: str
    conditions: tuple[str, ...]
    metric: str
    value: float
    unit: str
    lookup: str
    rounding: str
    source_url: str
    verified_status: str

    def __post_init__(self) -> None:
        if type(self.value) not in (int, float) or not isfinite(self.value) or self.value <= 0:
            raise ValueError("rule value must be a positive finite number")
        if self.verified_status == VERIFIED_PUBLIC:
            if astuple(self) not in _PUBLIC_ROWS:
                raise ValueError("only the C04 public rows are verified")
        elif self.verified_status != RULE_UNVERIFIED:
            raise ValueError("invalid verification status")


@dataclass(frozen=True, slots=True)
class RuleRequirement:
    metric: str
    required_mm: float | None
    x_groove_mm: float | None
    verified_status: str
    state: str
    source_entries: tuple[RuleEntry, ...]
    diagnostics: tuple[Diagnostic, ...]
    source_kind: str = "RULE_TABLE"
    source_ref: str = ""


@dataclass(frozen=True, slots=True)
class PairThresholds:
    """Threshold eligibility only. Geometry and fabrication checks remain mandatory."""

    creepage: RuleRequirement
    clearance: RuleRequirement
    x_groove: RuleRequirement
    write_allowed: bool
    refusal_reasons: tuple[str, ...]


GROOVE_RULES = tuple(RuleEntry(*row) for row in _PUBLIC_ROWS)

# Actual endpoint rows only. 300 V is never labelled as a printed table row.
_IEC_ROWS = tuple(
    RuleEntry(standard, _EDITIONS[standard], clause, table, f"{volts} V RMS", "PD2 IIIa",
              ("APPROX_SECONDARY_SOURCE", "175 <= CTI < 400", "<=30 kHz", "basic"),
              "CREEPAGE", value, "mm", "linear RMS, reinforced x2", rounding,
              _SOURCES[standard], RULE_UNVERIFIED)
    for standard, clause, table, rounding in (
        (_60664, "5.3.5", "Table F.5", "0.1 mm (reference)"),
        (_62368, "5.4.3", "Table 17", "ceil 0.1 mm after insulation factor"),
    )
    for volts, value in ((250, 2.5), (320, 3.2))
)

# Upper inclusive bounds, followed by the incremental slope above 500 V.
_IPC_ROWS = tuple(
    RuleEntry(_IPC, "2012", "6.3", "Table 6-1", row, column,
              ("APPROX_SECONDARY_SOURCE", "DC or AC peak", condition),
              "CONDUCTOR_SPACING", value, "mm/V" if row == ">500" else "mm",
              "d500 + k*(V-500)" if row == ">500" else "upper inclusive", "none",
              _SOURCES[_IPC], RULE_UNVERIFIED)
    for row, values in (
        ("0-15", (0.05, 0.10, 0.05)),
        ("16-30", (0.05, 0.10, 0.05)),
        ("31-50", (0.10, 0.60, 0.13)),
        ("51-100", (0.10, 0.60, 0.13)),
        ("101-150", (0.20, 0.60, 0.40)),
        ("151-170", (0.20, 1.25, 0.40)),
        ("171-250", (0.20, 1.25, 0.40)),
        ("251-300", (0.20, 1.25, 0.40)),
        ("301-500", (0.25, 2.50, 0.80)),
        (">500", (0.0025, 0.005, 0.00305)),
    )
    for (column, condition), value in zip((
        ("B1", "internal"), ("B2", "external uncoated <=3050 m"),
        ("B4", "external permanent polymer coating"),
    ), values)
)


def _positive(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value) and value > 0


def _groove(pd: int | str, allow_clearance_reduction: bool,
            clearance_mm: float | None) -> tuple[RuleEntry, float]:
    row = str(pd).upper().removeprefix("PD")
    if row not in ("1", "2", "3"):
        raise ValueError("expected PD1, PD2 or PD3")
    entry = GROOVE_RULES[int(row) - 1]
    x = entry.value
    if allow_clearance_reduction is True:
        if not _positive(clearance_mm):
            raise ValueError("reduction requires a positive clearance requirement in mm")
        if clearance_mm < 3:
            x = min(x, clearance_mm / 3)
    return entry, x


def groove_width_mm(pollution_degree: int | str, *, allow_clearance_reduction: bool = False,
                    clearance_mm: float | None = None) -> float:
    """C is the required clearance, never a measured or native creepage distance."""
    return _groove(pollution_degree, allow_clearance_reduction, clearance_mm)[1]


def _standard(cfg: Mapping) -> str:
    raw = cfg.get("standard_id", cfg.get("id", cfg.get("name", _60664)))
    ident, _, suffix = str(raw).partition(":")
    for name, version in _EDITIONS.items():
        if ident.upper().replace(" ", "") == name.replace(" ", ""):
            if (suffix and suffix != version) or str(cfg.get("edition", version)) != version:
                break
            return name
    raise ValueError(f"unsupported standard or edition {raw!r}")


def _iec(pair: PairRule, cfg: Mapping, standard: str, pd: int | str,
         notes: list[Diagnostic]) -> tuple[float, tuple[RuleEntry, ...]]:
    if (str(pd).upper() not in ("2", "PD2")
            or pair.insulation not in ("BASIC", "SUPPLEMENTARY", "REINFORCED")):
        raise ValueError("no reference row for pollution degree or insulation")
    frequency = cfg.get("frequency_hz", 50)
    if not _positive(frequency) or frequency > 30_000:
        raise ValueError("unsupported working frequency")
    group = cfg.get("material_group", cfg.get("assume_material_group"))
    if group is not None and str(group).upper() != "IIIA":
        raise ValueError("only material group IIIa is tabulated")
    cti = cfg.get("cti")
    if cti is not None:
        if not _positive(cti) or not 175 <= cti < 400:
            raise ValueError("CTI outside material group IIIa")
    elif group is not None:
        notes.append(Diagnostic("MATERIAL_GROUP_ASSUMED", "IIIa specified without CTI"))
    else:
        notes.append(Diagnostic("CTI_REQUIRED", "specify CTI or explicitly assume IIIa"))
        raise ValueError("material group unknown")
    if pair.rms_v is None or not 250 <= pair.rms_v <= 320:
        raise ValueError("expected pair working voltage in 250..320 V RMS")

    low, high = (r for r in _IEC_ROWS if r.standard_id == standard)
    volts = Decimal(str(pair.rms_v))
    lo, hi = Decimal(str(low.value)), Decimal(str(high.value))
    factor = 2 if pair.insulation == "REINFORCED" else 1
    # Multiply the original interpolant before any rounding (IEC 62368-1).
    raw = (lo + (hi - lo) * (volts - 250) / 70) * factor
    required = raw.quantize(Decimal("0.1"), rounding=ROUND_CEILING)
    sources = (low,) if volts == 250 else (high,) if volts == 320 else (low, high)
    return float(required), sources


def _ipc(pair: PairRule, cfg: Mapping) -> tuple[float, tuple[RuleEntry, ...]]:
    column = cfg.get("ipc_category", cfg.get("column", cfg.get("category")))
    rows = [r for r in _IPC_ROWS if r.column == column]
    if not rows:
        raise ValueError("specify B1, B2 or B4")
    if column == "B2":
        altitude = cfg.get("altitude_m", 0)
        if type(altitude) not in (int, float) or not 0 <= altitude <= 3050:
            raise ValueError("B2 altitude out of range")
    voltages = [v for v in (pair.dc_v, pair.peak_v) if v is not None]
    if not voltages:
        raise ValueError("IPC requires DC or AC peak, cannot substitute RMS")
    volts = max(voltages)
    for entry in rows[:-1]:
        if volts <= int(entry.row.split("-")[1]):
            return entry.value, (entry,)
    base, slope = rows[-2:]
    distance = Decimal(str(base.value)) + Decimal(str(slope.value)) * (Decimal(str(volts)) - 500)
    return float(distance), (base, slope)


def _spec_ref(basis: str) -> str:
    ref = basis.strip() if isinstance(basis, str) else ""
    key = "".join(normalize("NFKC", ref).casefold().split())
    if not any(c.isalnum() for c in key) or any(word in key for word in (
        "explicit", "unknown", "unverified", "unconfirmed", "待确认", "待定", "未确认",
        "待核实", "未核验", "tbd", "todo", "pending", "none", "n/a", "null", "placeholder",
    )):
        return ""
    return ref


def _table_ref(rows: tuple[RuleEntry, ...]) -> str:
    first = rows[0]
    labels = ", ".join(row.row for row in rows)
    return f"{first.standard_id}:{first.edition} §{first.clause} {first.table_ref} {labels} {first.column}"


def _resolve_metric(pair_rule: PairRule, cfg: Mapping, metric: str,
                    reference_mode: bool) -> RuleRequirement:
    entries = ()
    notes = []
    x = None
    required = None
    table_ref = ""
    try:
        standard = _standard(cfg) if not metric else None
        metric = metric or ("CONDUCTOR_SPACING" if standard == _IPC else "CREEPAGE")
        if pair_rule.state in _BLOCKED_STATES:
            if pair_rule.basis == UNKNOWN_DOMAIN or pair_rule.state == UNKNOWN_DOMAIN:
                notes.append(Diagnostic(UNKNOWN_DOMAIN, "unresolved pair endpoint"))
            raise ValueError(f"blocked pair {pair_rule.state}")

        if metric in ("CREEPAGE", "CLEARANCE"):
            if metric == "CLEARANCE":
                spec = pair_rule.required_clearance_mm
                # A specific sign-off supersedes the shared one, even if invalid.
                basis = pair_rule.basis if pair_rule.clearance_basis == "" else pair_rule.clearance_basis
            else:
                spec, basis = pair_rule.required_creepage_mm, pair_rule.basis
            ref = _spec_ref(basis)
            if pair_rule.spec_confirmed is True and _positive(spec) and ref:
                return RuleRequirement(metric, spec, None, PROJECT_SPEC_VERIFIED, "RESOLVED",
                                       (), (), source_kind="PROJECT_SPEC", source_ref=ref)
            notes.append(Diagnostic(SPEC_UNCONFIRMED, f"{metric} requires a confirmed value and basis"))
            if spec is not None and not ref:
                notes.append(Diagnostic("INVALID_SPEC_BASIS", f"missing or invalid {metric} sign-off"))
            if metric == "CLEARANCE":
                raise ValueError("CLEARANCE requires a signed required_clearance_mm")

        standard = standard or _standard(cfg)
        pd = cfg.get("pollution_degree", cfg.get("pd"))
        if standard == _60664 and metric in ("X_GROOVE", "CREEPAGE"):
            clearance = cfg.get("clearance_mm")
            # A smaller configured C cannot relax X below the pair's clearance requirement.
            if _positive(clearance) and pair_rule.required_clearance_mm is not None:
                clearance = max(clearance, pair_rule.required_clearance_mm)
            row, x = _groove(pd, cfg.get("allow_clearance_reduction", False), clearance)
            entries = (row,)
            if x < row.value:
                notes.append(Diagnostic("X_REDUCED", "explicit C < 3 mm exception, X = C/3"))
            if metric == "X_GROOVE":
                return RuleRequirement(metric, x, x, VERIFIED_PUBLIC, "RESOLVED", entries,
                                       tuple(notes), source_ref=_table_ref(entries))
        if standard == _IPC and metric == "CONDUCTOR_SPACING":
            value, rows = _ipc(pair_rule, cfg)
        elif standard in (_60664, _62368) and metric == "CREEPAGE":
            value, rows = _iec(pair_rule, cfg, standard, pd, notes)
        else:
            raise ValueError(f"unsupported metric {metric} for {standard}")
        table_ref = _table_ref(rows)
        entries = rows + entries
        notes.append(Diagnostic(RULE_UNVERIFIED, "reference rows lack original-edition verification"))
        if reference_mode is True:
            required = value
            notes.append(Diagnostic("APPROX_SECONDARY_SOURCE", "E1/E2 reference only", rows[0].source_url))
    except ValueError as exc:
        notes.append(Diagnostic(RULE_UNVERIFIED, str(exc)))

    return RuleRequirement(metric or "CREEPAGE", required, x, RULE_UNVERIFIED, "UNMEASURED",
                           entries, tuple(notes), source_ref=table_ref)


def resolve_requirement(pair_rule: PairRule, standard_cfg: Mapping,
                        native_creepage_mm: float | None = None, *,
                        reference_mode: bool | None = None, metric: str | None = None) -> RuleRequirement:
    """An explicit metric overrides the configured metric without changing the config.

    Native values come from RuleRecord.creepage_mm. They may tighten a resolved
    project requirement or an E1/E2 example, never supply missing sign-off.
    """
    if reference_mode is None:
        reference_mode = standard_cfg.get("reference_mode", standard_cfg.get("allow_reference_rules", False))
    if metric is None:
        metric = str(standard_cfg.get("metric", ""))
    result = _resolve_metric(pair_rule, standard_cfg, metric.upper(), reference_mode)
    if result.metric != "CREEPAGE" or native_creepage_mm is None:
        return result

    native = native_creepage_mm
    if type(native) not in (float, int) or not isfinite(native) or native < 0:
        note = Diagnostic("INVALID_NATIVE_CREEPAGE", "invalid CREEPAGE distance")
        return replace(result, required_mm=None, state="UNMEASURED", verified_status=RULE_UNVERIFIED,
                       diagnostics=(*result.diagnostics, note))
    required = result.required_mm
    if native == 0:
        note = Diagnostic("NATIVE_CREEPAGE_ZERO", "explicit zero cannot waive creepage")
    else:
        detail = f"independent lower bound {native} mm"
        if required is not None:
            detail = f"max({required} mm, native {native} mm)"
            required = max(required, native)
        note = Diagnostic("NATIVE_CREEPAGE", detail)
    return replace(result, required_mm=required, diagnostics=(*result.diagnostics, note))


def _usable(requirement: RuleRequirement) -> bool:
    return (requirement.state == "RESOLVED"
            and requirement.verified_status in (VERIFIED_PUBLIC, PROJECT_SPEC_VERIFIED)
            and _positive(requirement.required_mm))


def resolve_pair_thresholds(pair_rule: PairRule, standard_cfg: Mapping,
                            native_creepage_mm: float | None = None, *,
                            reference_mode: bool | None = None) -> PairThresholds:
    """Gate M5 on three independently sourced thresholds, without assessing geometry."""
    creepage = resolve_requirement(pair_rule, standard_cfg, native_creepage_mm,
                                   metric="CREEPAGE", reference_mode=reference_mode)
    clearance = resolve_requirement(pair_rule, standard_cfg, metric="CLEARANCE")
    groove = resolve_requirement(pair_rule, standard_cfg, metric="X_GROOVE")
    reasons = []
    if pair_rule.state in _BLOCKED_STATES:
        reasons.append(f"PAIR_STATE={pair_rule.state}")
    for req in (creepage, clearance, groove):
        if not _usable(req):
            reason = f"{req.metric} {req.state} {req.verified_status}"
            for note in req.diagnostics:
                if note.code in (RULE_UNVERIFIED, SPEC_UNCONFIRMED, "INVALID_SPEC_BASIS", "INVALID_NATIVE_CREEPAGE"):
                    reason += f" ({note.code} {note.message})"
                    break
            reasons.append(reason)
    return PairThresholds(creepage, clearance, groove, not reasons, tuple(reasons))


def trace_pair_thresholds(thresholds: PairThresholds) -> dict:
    """Compact, JSON-ready provenance for a threshold decision."""
    def describe(req: RuleRequirement) -> dict:
        return {
            "metric": req.metric, "required_mm": req.required_mm, "state": req.state,
            "verified_status": req.verified_status, "usable": _usable(req),
            "source_kind": req.source_kind, "source_ref": req.source_ref,
            "diagnostics": [{"code": d.code, "message": d.message} for d in req.diagnostics],
        }

    return {
        "creepage": describe(thresholds.creepage),
        "clearance": describe(thresholds.clearance),
        "x_groove": describe(thresholds.x_groove),
        "write_allowed": thresholds.write_allowed,
        "refusal_reasons": list(thresholds.refusal_reasons),
    }
