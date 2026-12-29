"""Native rule metadata and selection. This module never decides compliance."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from math import isfinite

from .log import Diagnostic, Document, LogRecord, normalize_id
from .units import RuleLength, rule_mm

UNRESOLVED = "RULE_SELECTOR_UNRESOLVED"


@dataclass(frozen=True, slots=True)
class RuleRecord:
    rule_type: str
    rule_name: str
    rule_state: str
    rule_context: dict

    @property
    def creepage_raw(self) -> float | None:
        if self.rule_type != "CREEPAGE":
            return None
        return self.rule_context.get("creepageDistance")

    @property
    def creepage_mm(self) -> float | None:
        raw = self.creepage_raw
        return None if raw is None else rule_mm(RuleLength(raw))

    @property
    def is_explicit_zero(self) -> bool:
        """An explicit zero is metadata, never a passing result."""
        return self.creepage_raw == 0

    @property
    def display_unit(self) -> str | None:
        return self.rule_context.get("unit")

    @property
    def ignore_layer(self) -> bool | None:
        """Native comparison scope only. PairRule, clearance and copper stay unchanged."""
        return self.rule_context.get("ignoreLayer")


@dataclass(frozen=True, slots=True)
class RuleSelector:
    source_id: str
    rule_select: list | str | None
    rule_order: float
    rule_key_value: dict
    creepage_rule: RuleRecord | None


def parse_rule(record: LogRecord) -> RuleRecord:
    key = record.key
    if (record.type != "RULE" or len(key) != 3 or key[0] != "RULE"
            or not all(isinstance(s, str) for s in key[1:])):
        raise ValueError("invalid RULE id")
    data = record.data
    context = data.get("ruleContext", {})
    if not isinstance(context, dict):
        raise ValueError("invalid ruleContext")
    rule = RuleRecord(key[1], key[2], data.get("ruleState", ""), context)
    if rule.creepage_raw is not None:
        RuleLength(rule.creepage_raw)  # validate before linking any selector
    return rule


def parse_rules(doc: Document, diagnostics: list[Diagnostic]) -> tuple[list[RuleRecord], list[RuleSelector]]:
    rules = []
    selectors = []
    for record in doc.of_type("RULE"):
        try:
            rules.append(parse_rule(record))
        except ValueError as exc:
            diagnostics.append(record.diagnostic("INVALID_RULE", str(exc)))

    by_name = {rule.rule_name: rule for rule in rules if rule.rule_type == "CREEPAGE"}
    targets = {}
    for record in doc.of_type("RULE_SELECTOR"):
        key, data = record.key, record.data
        scope = key[1] if len(key) == 2 and key[0] == "RULE_SELECTOR" else data.get("ruleSelect")
        order, values = data.get("ruleOrder"), data.get("ruleKeyValue")
        if (not isinstance(values, dict) or type(order) not in (int, float)
                or order < 0 or not isfinite(order)):
            diagnostics.append(record.diagnostic(UNRESOLVED, "invalid ruleOrder or ruleKeyValue"))
            continue
        linked = None
        if "CREEPAGE" in values:
            name = values["CREEPAGE"]
            linked = by_name.get(name) if isinstance(name, str) else None
            if linked is None:
                diagnostics.append(record.diagnostic(UNRESOLVED, f"unknown CREEPAGE {name!r}"))
            target = (normalize_id([scope]), order)
            if target in targets and targets[target] != name:
                diagnostics.append(record.diagnostic(UNRESOLVED, "conflicting CREEPAGE selectors"))
            targets[target] = name
        selectors.append(RuleSelector(record.normalized_id, scope, order, values, linked))
    selectors.sort(key=lambda s: s.rule_order)
    return rules, selectors


def resolve_creepage(
    rules: Iterable[RuleRecord],
    selectors: Iterable[RuleSelector],
    diagnostics: list[Diagnostic],
    *,
    net_names: Iterable[str] = (),
    matches: Callable[[RuleSelector], bool] | None = None,
) -> RuleRecord | None:
    """Resolve native metadata for one query. A caller may supply richer scope matching."""
    nets = set(net_names)

    def applies(selector: RuleSelector) -> bool | None:
        """Only a well-formed, nonmatching scope can be ruled out."""
        if matches is not None:
            return matches(selector)
        scope = selector.rule_select
        if scope is None:
            return True
        if isinstance(scope, list):
            if len(scope) == 2 and scope[0] == "NET":
                name = scope[1]
                return name in nets if isinstance(name, str) and name.strip() else None
            if len(scope) != 1:
                return None
            scope = scope[0]
        return True if scope in ("ALL", "GLOBAL", "DEFAULT") else None

    candidates = []
    unknown = None
    for selector in selectors:
        if "CREEPAGE" not in selector.rule_key_value:
            continue
        match = applies(selector)
        if match:
            candidates.append(selector)
        elif match is None and (unknown is None or selector.rule_order < unknown.rule_order):
            unknown = selector

    priority = min((s.rule_order for s in candidates), default=None)
    if unknown is not None and (priority is None or unknown.rule_order <= priority):
        reason = f"{unknown.source_id}: unresolved CREEPAGE scope at ruleOrder {unknown.rule_order}"
    elif candidates:
        best = [s for s in candidates if s.rule_order == priority]
        rule = best[0].creepage_rule
        if (rule is not None and rule.rule_type == "CREEPAGE" and rule in rules
                and all(s.creepage_rule == rule and s.rule_key_value["CREEPAGE"] == rule.rule_name
                        for s in best)):
            return rule
        reason = f"broken or conflicting CREEPAGE links at ruleOrder {priority}"
    else:
        defaults = [r for r in rules if r.rule_type == "CREEPAGE" and r.rule_state == "DEFAULT"]
        if len(defaults) == 1:
            return defaults[0]
        reason = f"expected one default CREEPAGE, found {len(defaults)}"
    diagnostics.append(Diagnostic(UNRESOLVED, reason))
    return None
