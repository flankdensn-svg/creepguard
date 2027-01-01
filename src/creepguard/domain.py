"""Independent domain labels, physical barriers and pair-specific voltages.

[domains.NAME] uses exact nets and case-sensitive shell patterns. [overrides]
maps individual nets to domain names (also accepted under [overrides.nets]).
[overrides.components.REF] may give pin_groups = [["1","2"],["3","4"]]
in package order, coil first for a relay or AC first for a bridge. [[pairs]]
supplies working voltages across endpoints. A domain voltage alone never
establishes a potential difference.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

from .log import Diagnostic

if TYPE_CHECKING:
    from .model import BoardIR, SchematicIR, SchPart

UNKNOWN_DOMAIN = "UNKNOWN_DOMAIN"
UNDERBODY_VERIFIED = "UNDERBODY_VERIFIED"
UNDERBODY_REVIEW_REQUIRED = "UNDERBODY_REVIEW_REQUIRED"
UNDERBODY_FORBIDDEN = "UNDERBODY_FORBIDDEN"
_POLICIES = (UNDERBODY_VERIFIED, UNDERBODY_REVIEW_REQUIRED, UNDERBODY_FORBIDDEN)
_FORBIDDEN_KINDS = {"TRANSFORMER", "RELAY", "ISOLATED_POWER", "ISOLATED_SENSOR", "X_CAP", "Y_CAP"}
_CATEGORIES = {"MAINS_HV", "HIGH_DC", "SELV", "PE", "UNKNOWN"}
_INSULATION = {"FUNCTIONAL", "BASIC", "SUPPLEMENTARY", "REINFORCED"}


def _names(values: Iterable[str]) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ValueError("expected an array of names")
    if any(not isinstance(x, str) or not x.strip() for x in values):
        raise ValueError("expected non-empty names")
    return tuple(values)


def _voltages(*values: float | None) -> None:
    for v in values:
        if v is not None and (type(v) not in (int, float) or not isfinite(v) or v < 0):
            raise ValueError("voltage must be a finite non-negative magnitude")


@dataclass(frozen=True, slots=True)
class DomainDef:
    name: str
    category: str = "UNKNOWN"
    nets: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    voltage_rms_v: float | None = None
    voltage_peak_v: float | None = None
    dc_v: float | None = None
    impulse_v: float | None = None
    source: str = "explicit"

    def __post_init__(self) -> None:
        if not self.name or self.name == UNKNOWN_DOMAIN or self.category not in _CATEGORIES:
            raise ValueError(f"invalid domain {self.name!r} or category {self.category!r}")
        object.__setattr__(self, "nets", _names(self.nets))
        object.__setattr__(self, "patterns", _names(self.patterns))
        _voltages(self.voltage_rms_v, self.voltage_peak_v, self.dc_v, self.impulse_v)


@dataclass(frozen=True, slots=True)
class IsolationEdge:
    component_ref: str
    device_type: str
    side_a_nets: tuple[str, ...]
    side_b_nets: tuple[str, ...]
    state: str
    evidence: str
    underbody_slot: str = UNDERBODY_REVIEW_REQUIRED


def _underbody_override(override: Mapping) -> str | None:
    if "underbody_slot" not in override:
        return None
    value = override["underbody_slot"]
    if isinstance(value, str):
        policy = "UNDERBODY_" + value.removeprefix("UNDERBODY_")
        if policy in _POLICIES:
            return policy
    raise ValueError(f"invalid underbody_slot {value!r}")


def _endpoint(value: str) -> tuple[str, tuple[str, ...]]:
    kind, _, body = value.partition(":")
    if kind in ("net", "domain") and body.strip():
        return kind, (body,)
    if kind == "nets" and body.startswith("[") and body.endswith("]"):
        try:
            names = json.loads(body)
        except json.JSONDecodeError:
            # Also accept nets:[L,N]. Use a JSON array for quoted/special names.
            if '"' in body or "'" in body:
                raise ValueError(f"invalid endpoint {value!r}") from None
            names = [s.strip() for s in body[1:-1].split(",")]
        if names:
            return kind, _names(names)
    raise ValueError(f"invalid endpoint {value!r}")


@dataclass(frozen=True, slots=True)
class PairRule:
    a: str
    b: str
    insulation: str
    state: str = "NORMAL"
    rms_v: float | None = None
    peak_v: float | None = None
    dc_v: float | None = None
    impulse_v: float | None = None
    basis: str = "explicit"
    source: str = "explicit"
    required_creepage_mm: float | None = None
    required_clearance_mm: float | None = None
    clearance_basis: str = ""
    spec_confirmed: bool = False

    def __post_init__(self) -> None:
        if type(self.spec_confirmed) is not bool:
            raise ValueError("spec_confirmed must be a boolean")
        for key in ("a", "b"):
            value = getattr(self, key)
            if isinstance(value, (list, tuple)):
                value = "nets:" + json.dumps(_names(value), ensure_ascii=False)
                object.__setattr__(self, key, value)
            _endpoint(value)
        if self.insulation not in _INSULATION:
            raise ValueError(f"invalid insulation {self.insulation!r}")
        _voltages(self.rms_v, self.peak_v, self.dc_v, self.impulse_v)
        for key in ("required_creepage_mm", "required_clearance_mm"):
            value = getattr(self, key)
            if value is not None and (type(value) not in (int, float) or not isfinite(value) or value <= 0):
                raise ValueError(f"{key} must be a positive finite number")


@dataclass(slots=True)
class CreepGuardConfig:
    domains: dict[str, DomainDef] = field(default_factory=dict)
    pairs: list[PairRule] = field(default_factory=list)
    standard: dict = field(default_factory=dict)
    fab: dict = field(default_factory=dict)
    overrides: dict = field(default_factory=dict)


def _config(data: Mapping, source: str = "explicit") -> CreepGuardConfig:
    for override in data.get("overrides", {}).get("components", {}).values():
        _underbody_override(override)
    domains = {}
    for name, row in data.get("domains", {}).items():
        domains[name] = row if isinstance(row, DomainDef) else DomainDef(
            name, **{"source": source, **row})
        if domains[name].name != name:
            raise ValueError("domain name mismatch")
    pairs = [row if isinstance(row, PairRule) else PairRule(**{"source": source, **row})
             for row in data.get("pairs", [])]
    return CreepGuardConfig(domains, pairs, **{
        key: dict(data.get(key, {})) for key in ("standard", "fab", "overrides")})


def load_creepguard_config(path: str | Path) -> CreepGuardConfig:
    with Path(path).open("rb") as stream:
        return _config(tomllib.load(stream), str(path))


@dataclass(slots=True)
class DomainModel:
    net_to_domain: dict[str, str]
    domains: dict[str, DomainDef]
    edges: list[IsolationEdge]
    pair_rules: list[PairRule]
    unknown_nets: set[str]
    bypass_shorts: list[IsolationEdge]
    diagnostics: list[Diagnostic]
    underbody_policy: dict[str, str] = field(default_factory=dict)
    _aliases: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def same_node(self, a: str, b: str) -> bool:
        """Only identical net names or aliases joined by actual wire are one node."""
        return bool(a and b) and self._aliases.get(a, a) == self._aliases.get(b, b)

    @property
    def state(self) -> str:
        """Readiness of the domain model alone, independent of geometry."""
        if self.bypass_shorts:
            return "FAIL"
        if self.unknown_nets or any(d.code in ("DOMAIN_CONFLICT", "PIN_GROUPS_UNRESOLVED",
                                               "PAIR_ENDPOINT_UNRESOLVED") for d in self.diagnostics):
            return "UNMEASURED"
        return "RESOLVED"

    def rules_for(self, a: str, b: str) -> list[PairRule]:
        """Match both orientations. Preserve overlapping rules and operating states."""
        def matches(endpoint: str, net: str) -> bool:
            kind, names = _endpoint(endpoint)
            if kind == "domain":
                assigned = self.net_to_domain.get(net)
                if assigned in names:
                    return True
                if assigned == UNKNOWN_DOMAIN and not rule.spec_confirmed:
                    # Exact draft membership can identify a pair for inspection.
                    # Its voltage category stays unresolved and blocked below.
                    group = self.domains.get(names[0])
                    return group is not None and group.category == "UNKNOWN" and net in group.nets
                return False
            return any(self.same_node(net, name) for name in names)

        if self.same_node(a, b):
            return []
        blocked = any(self.net_to_domain.get(n, UNKNOWN_DOMAIN) == UNKNOWN_DOMAIN for n in (a, b))
        result = []
        for rule in self.pair_rules:
            if ((matches(rule.a, a) and matches(rule.b, b))
                    or (matches(rule.a, b) and matches(rule.b, a))):
                result.append(replace(rule, state="UNMEASURED", basis=UNKNOWN_DOMAIN)
                              if blocked else rule)
        return result


class _Relations:
    """Only wires and zero-ohm links are traversable when checking a bypass."""

    def __init__(self) -> None:
        self.nets: set[str] = set()
        self.aliases: dict[str, str] = {}
        self.shorts: dict[str, set[str]] = defaultdict(set)
        self.propagate: dict[str, set[str]] = defaultdict(set)
        self.rectify: dict[str, set[str]] = defaultdict(set)
        self.edges: list[IsolationEdge] = []
        self.underbody_policy: dict[str, str] = {}
        self.diagnostics: list[Diagnostic] = []

    def wire_root(self, name: str) -> str:
        while name in self.aliases:
            name = self.aliases[name]
        return name

    def link(self, a: str, b: str, kind: str) -> None:
        self.propagate[a].add(b)
        self.propagate[b].add(a)
        if kind == "WIRE":
            first, second = sorted((self.wire_root(a), self.wire_root(b)))
            if first != second:
                self.aliases[second] = first
        if kind in ("WIRE", "ZERO_OHM"):
            self.shorts[a].add(b)
            self.shorts[b].add(a)

    def barrier(self, ref: str, kind: str, groups: list[tuple[str, ...]], evidence: str,
                *, partial: bool = False, concrete_package: bool = False) -> None:
        state = "COUPLED" if kind in ("TRANSFORMER", "X_CAP", "Y_CAP") else "DECLARED"
        if partial:
            state = "UNMEASURED"
        unresolved = partial or len(groups) < 2 or not all(groups)
        if unresolved:
            self.diagnostics.append(Diagnostic("PIN_GROUPS_UNRESOLVED", f"{kind} {evidence}", ref))
        policy = UNDERBODY_REVIEW_REQUIRED
        if kind in _FORBIDDEN_KINDS:
            policy = UNDERBODY_FORBIDDEN
        elif (kind in ("DIGITAL_ISOLATOR", "OPTOCOUPLER") and state == "DECLARED"
              and concrete_package and not unresolved):
            policy = UNDERBODY_VERIFIED
        # Partial symbols stay protected even when they cannot establish an edge.
        # Multiple symbols with the same reference share the most restrictive policy.
        if ref:
            previous = self.underbody_policy.get(ref, policy)
            self.underbody_policy[ref] = max(previous, policy, key=_POLICIES.index)
        # A floating contact group must not hide a short on a different pole.
        for other in groups[1:]:
            if groups[0] and other:
                self.edges.append(IsolationEdge(ref, kind, groups[0], other, state, evidence))

    def check_bypasses(self, devices: Mapping) -> list[IsolationEdge]:
        for index, edge in enumerate(self.edges):
            if edge.device_type in ("X_CAP", "Y_CAP"):
                continue
            reached = set(edge.side_a_nets)
            pending = list(reached)
            while pending:
                for other in self.shorts.get(pending.pop(), ()):
                    if other not in reached:
                        reached.add(other)
                        pending.append(other)
            bypass = reached.intersection(edge.side_b_nets)
            if bypass:
                reason = f"{edge.evidence}, short to {sorted(bypass)!r}"
                failure = replace(edge, state="FAIL", evidence=reason)
                self.edges[index] = failure
                if self.underbody_policy.get(edge.component_ref) == UNDERBODY_VERIFIED:
                    self.underbody_policy[edge.component_ref] = UNDERBODY_REVIEW_REQUIRED
                self.diagnostics.append(Diagnostic("BYPASS_SHORT", reason, edge.component_ref))
        # Known terminals can prove a bypass, never a complete barrier on a partial symbol.
        for ref, override in devices.items():
            policy = _underbody_override(override)
            if policy and ref in self.underbody_policy:
                self.underbody_policy[ref] = policy
        self.edges = [replace(e, underbody_slot=self.underbody_policy.get(
            e.component_ref, UNDERBODY_REVIEW_REQUIRED)) for e in self.edges if e.state != "UNMEASURED"]
        return [e for e in self.edges if e.state == "FAIL"]


def _point(x: float, y: float) -> tuple[float, float]:
    # M2 rotates symbol pins with sin/cos. Normalize the residual at 90/180°.
    return round(x, 9), round(y, 9)


def _wire_nodes(page: SchematicIR, graph: _Relations) -> dict[tuple[float, float], str]:
    """Join named aliases on a wire, including T junctions, never plain crossings."""
    points = defaultdict(set)
    for wire in page.wires:
        if wire.net_name:
            graph.nets.add(wire.net_name)
        for start, end in wire.segments:
            points[_point(*start)].add(wire.net_name)
            points[_point(*end)].add(wire.net_name)
    if not points:
        return {}
    for part in page.parts:
        for pin in part.pins:
            points[_point(pin.x, pin.y)].add(pin.net_name)
    for label in page.net_labels + page.ports:
        if label.x is not None and label.y is not None:
            points[_point(label.x, label.y)].add(label.name)

    # Index the usual horizontal/vertical wires by their fixed coordinate.
    by_x, by_y = defaultdict(list), defaultdict(list)
    for x, y in points:
        by_x[x].append((x, y))
        by_y[y].append((x, y))
    attached = {}
    for wire in page.wires:
        contacts = set()
        for start, end in wire.segments:
            (x, y), (u, v) = _point(*start), _point(*end)
            candidates = by_x[x] if x == u else by_y[y] if y == v else points
            for i, j in candidates:
                if (min(x, u) <= i <= max(x, u) and min(y, v) <= j <= max(y, v)
                        and abs((i - x) * (v - y) - (j - y) * (u - x)) < 1e-9):
                    contacts.add((i, j))
        if not contacts:
            continue
        names = {n for point in contacts for n in points[point] if n}
        node = wire.net_name or min(names, default=f"@{page.doc_uuid}:{wire.source_id}")
        graph.nets.add(node)
        for name in names - {node}:
            graph.link(node, name, "WIRE")
        for point in contacts:
            points[point].add(node)
            attached[point] = node
    return attached


_LEGACY_SIZES = (4, 6, 8, 10, 12, 14, 16, 18, 20)
_PACKAGE_MODELS = (
    (r"PC817|EL817|LTV-?817|TLP291|TLP521", "OPTOCOUPLER", (4,)),
    (r"MOC3021|MOC3063", "OPTOCOUPLER", (6,)),
    (r"ISO1540|ADuM1201|NSI8221", "DIGITAL_ISOLATOR", (8,)),
    (r"ISO1640|ISO7721", "DIGITAL_ISOLATOR", (8, 16)),
    (r"ISO7731|ISO7741|ADuM1401|CA-?IS374[012]", "DIGITAL_ISOLATOR", (16,)),
    # Keep the existing DIGITAL_ISOLATOR edge type for isolated gate drivers.
    (r"UCC21520|Si8233|NSI6602", "DIGITAL_ISOLATOR", (16,)),
    (r"B0505S|B1205S|HLK-?PM01", "ISOLATED_POWER", (4,)),
    (r"NSM201[56]|ACS712|ACS724|TMCS1100", "ISOLATED_SENSOR", (8, 16)),
    # Preserve family recognition for parts without a more specific entry.
    (r"(?:PC817|EL817|TLP|MOC)\d*", "OPTOCOUPLER", _LEGACY_SIZES),
    (r"(?:ISO77|ISO15|ISO16|ADuM|SI86|UCC21)\d*", "DIGITAL_ISOLATOR", _LEGACY_SIZES),
)
_PACKAGE_KINDS = {kind for _, kind, _ in _PACKAGE_MODELS}


def _device(part: SchPart) -> tuple[str, str, tuple[int, ...]]:
    values = [part.model, part.name, part.attributes.get("Value"), part.attributes.get("DeviceName"),
              part.attributes.get("Manufacturer Part"), part.attributes.get("Resistance")]
    tokens = " ".join(str(v).strip() for v in values if v is not None)
    identity = tokens + " " + part.ref
    for pattern, kind, sizes in _PACKAGE_MODELS:
        match = re.search(rf"(?<![A-Z0-9])(?:{pattern})(?!\d)[A-Z0-9-]*", identity, re.I)
        if match:
            return kind, match[0], sizes
    kind = _other_device(part.ref.upper(), tokens.upper(), values, len(part.pins))
    return kind, part.model or part.name or part.ref, ()


def _other_device(ref: str, tokens: str, values: list, pin_count: int = 0) -> str:
    if re.match(r"BR|MB|KBP|GBJ|DB", ref) or re.search(r"\b(?:MB\d|KBP|GBJ|DB\d|BRIDGE)", tokens):
        return "BRIDGE"
    if (ref.startswith(("RLY", "G5V", "SRD", "HF3"))
            or re.search(r"\b(?:RLY|RELAY|G5V|SRD|HF3)", tokens)
            or (ref.startswith("K") and pin_count >= 3)):
        return "RELAY"
    if ref.startswith(("T", "EE")) or re.search(r"\b(?:EE\d|TRANSFORMER)", tokens):
        return "TRANSFORMER"
    for letter in ("X", "Y"):
        if (ref.startswith("C" + letter) or re.search(rf"\b{letter}(?:[1-4]|[-_ ]?CAP)\b", tokens)
                or ref.startswith("C") and letter in tokens.split()):
            return letter + "_CAP"
    if ref.startswith("F"):
        return "FUSE"
    if ref.startswith("L") and not ref.startswith("LED"):
        return "INDUCTOR"
    if re.fullmatch(r"W\d+", ref) or re.search(r"\bWIRE\b", tokens):
        return "WIRE"
    if any(re.fullmatch(r"R0+|0+(?:\.0+)?\s*(?:R0*|Ω|OHMS?)?", str(v).strip(), re.I)
           for v in values if v is not None and (ref.startswith("R") or not str(v).isdigit())):
        return "ZERO_OHM"
    return ""


def _package_groups(part: SchPart, sizes: tuple[int, ...],
                    override: dict) -> tuple[list[list[int]], str, bool]:
    """Group numbered terminals. Partial evidence is usable only to prove a short."""
    pins = part.pins
    if not pins or not all(re.fullmatch(r"[0-9]{1,3}", str(p.number)) for p in pins):
        return [], "missing or non-numeric pin numbers", False
    numbers = [int(p.number) for p in pins]
    if min(numbers) < 1 or len(set(numbers)) != len(pins):
        return [], "zero or duplicate pin numbers", False

    package = re.search(r"(?:DIP|SOIC|SOP|SOW|SIP)[-_ ]?(\d+)", part.footprint, re.I)
    size = int(override.get("pin_count", package[1] if package else len(pins)))
    if size not in sizes or max(numbers) > size:
        # Reduced symbols can explicitly identify the LED and transistor terminals.
        # These labels support a short check only, never an inferred IC pinout.
        if not package and "pin_count" not in override and sorted(numbers) == [1, 2, 3, 4]:
            labels = {(p.name or "").strip().upper(): i for i, p in enumerate(pins)}
            if labels.keys() == {"A", "K", "E", "C"}:
                groups = [[labels["A"], labels["K"]], [labels["E"], labels["C"]]]
                sides = [[numbers[i] for i in group] for group in groups]
                return groups, f"partial symbol pins A,K {sides[0]} / E,C {sides[1]}", True
        return [], f"incomplete or unsupported pin numbering, expected {sizes} pins", False

    half = size // 2
    groups = [[i for i, n in enumerate(numbers) if (n <= half) == left] for left in (True, False)]
    basis = "configured pin_count" if "pin_count" in override else package[0] if package else "complete"
    partial = len(pins) != size
    evidence = f"{basis} package pins 1..{half} / {half+1}..{size}"
    if partial:
        evidence += f", incomplete pin list {sorted(numbers)}"
    return groups, evidence, partial


def _pin_groups(kind: str, part: SchPart, override: dict) -> tuple[list[list[int]], str]:
    """Return pin indices per physical group. Signal direction is irrelevant."""
    pins = part.pins
    if "pin_groups" in override:
        numbers = [set(map(str, group)) for group in override["pin_groups"]]
        if kind in _PACKAGE_KINDS:
            present = {str(p.number) for p in pins}
            if (len(present) != len(pins) or any(not n.strip() for n in present)
                    or set().union(*numbers) != present):
                return [], "missing, duplicate or unmatched pin numbers for configured pin_groups"
        groups = [[i for i, p in enumerate(pins) if str(p.number) in group] for group in numbers]
        if sorted(i for group in groups for i in group) != list(range(len(pins))):
            raise ValueError("pin_groups must partition the component pins")
        if kind != "RELAY" and len(groups) != 2:
            raise ValueError("expected two physical sides")
        return groups, f"configured pin_groups {override['pin_groups']}"
    if kind == "BRIDGE" and len(pins) == 4:
        ac, dc = [], []
        for i, pin in enumerate(pins):
            name = pin.name.strip().upper()
            if "~" in name or name.startswith("AC"):
                ac.append(i)
            elif "+" in name or "-" in name or name in ("POS", "NEG"):
                dc.append(i)
        if max(len(ac), len(dc)) == 2:
            inputs = ac if len(ac) == 2 else [i for i in range(4) if i not in dc]
            return [inputs, [i for i in range(4) if i not in inputs]], "AC/DC pin labels"
    if kind in ("X_CAP", "Y_CAP") and len(pins) == 2:
        return [[0], [1]], "coupling only"
    if kind in ("RELAY", "TRANSFORMER"):
        primary, others = [], defaultdict(list)
        for i, pin in enumerate(pins):
            name = re.sub(r"[\s_()+-]", "", (pin.name or str(pin.number)).upper())
            if kind == "RELAY":
                if re.fullmatch(r"COIL\d*|A[12]|COIL[AB]", name):
                    primary.append(i)
                elif match := re.fullmatch(r"([A-Z0-9]*?)(?:COM|NO|NC|C)([A-Z0-9]*)", name):
                    others["".join(match.groups())].append(i)
                elif match := re.fullmatch(r"(\d+)[124]", name):
                    others[match[1]].append(i)
                else:
                    return [], ""
            elif re.match(r"^(?:PRI|P(?:\d|$))", name):
                primary.append(i)
            elif re.match(r"^(?:SEC|S(?:\d|$))", name):
                others["secondary"].append(i)
            else:
                return [], ""
        return [primary, *others.values()], "winding/contact labels"
    return [], ""


def _add_part(part: SchPart, nodes: dict, graph: _Relations, override: dict) -> None:
    nets = [p.net_name or nodes.get(_point(p.x, p.y), "") for p in part.pins]
    graph.nets.update(n for n in nets if n)
    detected, model, sizes = _device(part)
    kind = override.get("device_type", detected)
    if not kind:
        return
    if kind in ("FUSE", "INDUCTOR", "WIRE", "ZERO_OHM"):
        if len(nets) == 2 and all(nets):
            graph.link(nets[0], nets[1], kind)
        return
    partial = False
    if kind in _PACKAGE_KINDS and "pin_groups" not in override:
        groups, evidence, partial = _package_groups(part, sizes or _LEGACY_SIZES, override)
    else:
        groups, evidence = _pin_groups(kind, part, override)
    sides = [tuple(dict.fromkeys(nets[i] for i in group if nets[i])) for group in groups]
    if kind == "BRIDGE":
        if len(sides) != 2 or not all(sides):
            graph.diagnostics.append(Diagnostic("PIN_GROUPS_UNRESOLVED", kind, part.ref))
            return
        for ac in sides[0]:
            graph.rectify[ac].update(sides[1])
        return
    concrete = (kind == detected and bool(sizes) and sizes != _LEGACY_SIZES
                and "pin_groups" not in override)
    graph.barrier(part.ref, kind, sides, f"{model}, {evidence}", partial=partial,
                  concrete_package=concrete)


_HINTS = (
    (r"AC_[LN]|MAINS|HV|220V", "MAINS_HV"),
    (r"PE|EARTH", "PE"),
    (r"3V3|5V|GND", "SELV"),
)


def _assign_domains(graph: _Relations, cfg: CreepGuardConfig) -> dict[str, str]:
    overrides = {k: v for k, v in cfg.overrides.items() if k not in ("components", "nets")}
    overrides.update(cfg.overrides.get("nets", {}))
    for name in overrides.values():
        if name not in cfg.domains and name != UNKNOWN_DOMAIN:
            raise ValueError(f"undefined override domain {name!r}")

    exact, inferred = defaultdict(set), defaultdict(set)
    for name, domain in cfg.domains.items():
        for net in domain.nets:
            exact[net].add(name)

    # Seed all explicit labels before traversing any device. Conflicts must not
    # depend on component ordering, nor can a guessed label replace a fixed one.
    fixed = {}
    for net in sorted(graph.nets):
        matches = exact.get(net) or {name for name, d in cfg.domains.items()
                                     if any(fnmatchcase(net, p) for p in d.patterns)}
        if net in overrides:
            fixed[net] = overrides[net]
        elif len(matches) == 1:
            fixed[net] = next(iter(matches))
        elif matches:
            fixed[net] = UNKNOWN_DOMAIN
            graph.diagnostics.append(Diagnostic("DOMAIN_CONFLICT", str(sorted(matches)), net))

    pending = deque(fixed.items())
    while pending:
        net, name = pending.popleft()
        if name == UNKNOWN_DOMAIN or cfg.domains[name].category == "UNKNOWN":
            continue
        targets = graph.propagate.get(net, set())
        if cfg.domains[name].category in ("MAINS_HV", "HIGH_DC"):
            targets = targets | graph.rectify.get(net, set())
        for target in sorted(targets):
            if target in fixed:
                if name != fixed[target]:
                    graph.diagnostics.append(Diagnostic("DOMAIN_CONFLICT", f"{net} -> {target}", target))
            elif name not in inferred[target]:
                inferred[target].add(name)
                pending.append((target, name))

    result = {}
    for net in sorted(graph.nets):
        choices = inferred.get(net, set())
        if len(choices) > 1:
            graph.diagnostics.append(Diagnostic("DOMAIN_CONFLICT", str(sorted(choices)), net))
        name = fixed.get(net, next(iter(choices)) if len(choices) == 1 else UNKNOWN_DOMAIN)
        if name == UNKNOWN_DOMAIN or cfg.domains[name].category == "UNKNOWN":
            name = UNKNOWN_DOMAIN
            graph.diagnostics.append(Diagnostic(UNKNOWN_DOMAIN, f"unresolved net {net!r}", net))
            for pattern, category in _HINTS:
                if re.search(rf"(?:^|[^A-Z0-9])(?:{pattern})(?:$|[^A-Z0-9])", net, re.I):
                    graph.diagnostics.append(Diagnostic("DOMAIN_HINT", f"check {category}", net))
        result[net] = name
    return result


def build_domain_model(schematics: SchematicIR | Iterable[SchematicIR] = (),
                       config: CreepGuardConfig | Mapping | None = None, *,
                       board: BoardIR | None = None, nets: Iterable[str] = ()) -> DomainModel:
    """Construct relations from M2 pages and optional PCB net names, without editing the IR."""
    cfg = config if isinstance(config, CreepGuardConfig) else _config(config or {})
    graph = _Relations()
    graph.nets.update(n for n in nets if n)
    if board is not None:
        graph.nets.update(f.net_name for f in board.copper if f.net_name)
        graph.nets.update(p.net_name for p in board.pours if p.net_name)
    devices = cfg.overrides.get("components", {})
    for page in [schematics] if hasattr(schematics, "parts") else schematics:
        graph.nets.update(n for n in page.nets if n)
        graph.nets.update(label.name for label in page.net_labels + page.ports if label.name)
        nodes = _wire_nodes(page, graph)
        for part in page.parts:
            _add_part(part, nodes, graph, devices.get(part.ref, {}))

    bypasses = graph.check_bypasses(devices)
    mapping = _assign_domains(graph, cfg)
    unknown = {net for net, name in mapping.items() if name == UNKNOWN_DOMAIN}
    for rule in cfg.pairs:
        for endpoint in (rule.a, rule.b):
            kind, names = _endpoint(endpoint)
            missing = set(names).difference(mapping.values() if kind == "domain" else mapping)
            if missing:
                graph.diagnostics.append(Diagnostic("PAIR_ENDPOINT_UNRESOLVED", endpoint, rule.source))
    model = DomainModel(mapping, cfg.domains, graph.edges, list(cfg.pairs), unknown,
                        bypasses, graph.diagnostics, graph.underbody_policy)
    model._aliases = {net: graph.wire_root(net) for net in graph.aliases}
    return model
