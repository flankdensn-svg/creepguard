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
                return self.net_to_domain.get(net) in names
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

    def barrier(self, ref: str, kind: str, groups: list[tuple[str, ...]], evidence: str) -> None:
        state = "COUPLED" if kind in ("TRANSFORMER", "X_CAP", "Y_CAP") else "DECLARED"
        if len(groups) < 2 or not all(groups):
            self.diagnostics.append(Diagnostic("PIN_GROUPS_UNRESOLVED", kind, ref))
        # A floating contact group must not hide a short on a different pole.
        for other in groups[1:]:
            if groups[0] and other:
                self.edges.append(IsolationEdge(ref, kind, groups[0], other, state, evidence))

    def check_bypasses(self) -> list[IsolationEdge]:
        failed = []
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
                failed.append(failure)
                self.diagnostics.append(Diagnostic("BYPASS_SHORT", reason, edge.component_ref))
        return failed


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


def _device(part: SchPart) -> str:
    ref = part.ref.upper()
    values = [part.model, part.name, part.attributes.get("Value"),
              part.attributes.get("DeviceName"), part.attributes.get("Resistance")]
    tokens = " ".join(str(v).strip().upper() for v in values if v is not None)
    if re.search(r"\b(?:PC817|EL817|TLP|MOC)", ref + " " + tokens):
        return "OPTOCOUPLER"
    if re.search(r"\b(?:ISO77|ISO15|ISO16|ADUM|SI86|UCC21)", ref + " " + tokens):
        return "DIGITAL_ISOLATOR"
    if re.match(r"BR|MB|KBP|GBJ|DB", ref) or re.search(r"\b(?:MB\d|KBP|GBJ|DB\d|BRIDGE)", tokens):
        return "BRIDGE"
    if ref.startswith(("K", "RLY", "G5V", "SRD", "HF3")) or re.search(r"\b(?:G5V|SRD|HF3)", tokens):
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


def _pin_groups(kind: str, part: SchPart, override: dict) -> tuple[list[list[int]], str]:
    """Return pin indices per physical group. Signal direction is irrelevant."""
    pins = part.pins
    if "pin_groups" in override:
        numbers = [set(map(str, group)) for group in override["pin_groups"]]
        groups = [[i for i, p in enumerate(pins) if str(p.number) in group] for group in numbers]
        if sorted(i for group in groups for i in group) != list(range(len(pins))):
            raise ValueError("pin_groups must partition the component pins")
        if kind != "RELAY" and len(groups) != 2:
            raise ValueError("expected two physical sides")
        return groups, "configured pin_groups"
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
    if kind in ("OPTOCOUPLER", "DIGITAL_ISOLATOR"):
        # Dual-inline packages count pins along one side and back along the other.
        # Partial pin lists need an unambiguous package size or explicit grouping.
        if pins and all(str(p.number).isdecimal() for p in pins):
            numbers = [int(p.number) for p in pins]
            package = re.search(r"(?:DIP|SOIC|SOP)[-_ ]?(\d+)\b", part.footprint, re.I)
            size = int(override.get("pin_count", package[1] if package else max(numbers)))
            if (size in (4, 6, 8, 10, 12, 14, 16, 18, 20) and len(set(numbers)) == len(pins)
                    and (len(pins) == size or package or "pin_count" in override)
                    and all(1 <= n <= size for n in numbers)):
                half = size // 2
                return [[i for i, n in enumerate(numbers) if (n <= half) == left]
                        for left in (True, False)], f"package pins 1..{half} / {half+1}..{size}"
    return [], ""


def _add_part(part: SchPart, nodes: dict, graph: _Relations, override: dict) -> None:
    nets = [p.net_name or nodes.get(_point(p.x, p.y), "") for p in part.pins]
    graph.nets.update(n for n in nets if n)
    kind = override.get("device_type", _device(part))
    if not kind:
        return
    if kind in ("FUSE", "INDUCTOR", "WIRE", "ZERO_OHM"):
        if len(nets) == 2 and all(nets):
            graph.link(nets[0], nets[1], kind)
        return
    groups, evidence = _pin_groups(kind, part, override)
    sides = [tuple(dict.fromkeys(nets[i] for i in group if nets[i])) for group in groups]
    if kind == "BRIDGE":
        if len(sides) != 2 or not all(sides):
            graph.diagnostics.append(Diagnostic("PIN_GROUPS_UNRESOLVED", kind, part.ref))
            return
        for ac in sides[0]:
            graph.rectify[ac].update(sides[1])
        return
    graph.barrier(part.ref, kind, sides, evidence)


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

    bypasses = graph.check_bypasses()
    mapping = _assign_domains(graph, cfg)
    unknown = {net for net, name in mapping.items() if name == UNKNOWN_DOMAIN}
    for rule in cfg.pairs:
        for endpoint in (rule.a, rule.b):
            kind, names = _endpoint(endpoint)
            missing = set(names).difference(mapping.values() if kind == "domain" else mapping)
            if missing:
                graph.diagnostics.append(Diagnostic("PAIR_ENDPOINT_UNRESOLVED", endpoint, rule.source))
    model = DomainModel(mapping, cfg.domains, graph.edges, list(cfg.pairs), unknown,
                        bypasses, graph.diagnostics)
    model._aliases = {net: graph.wire_root(net) for net in graph.aliases}
    return model
