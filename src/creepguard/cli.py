"""CLI and shared, transport-independent CreepGuard operations."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import stat
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from importlib import import_module, resources
from itertools import combinations
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, NoReturn

from . import native
from .schema import KNOWN_OFFICIAL_SCHEMA_CONFLICT

if TYPE_CHECKING:
    from .domain import DomainModel
    from .fab import FabProfile
    from .log import Document
    from .model import BoardIR
    from .plan import FixPlan, PairTarget, PlanProfile
    from .reader import LoadedProject
    from .receipt import Receipt

_EXIT = {"FAIL": 1, "UNMEASURED": 2, "PASS": 0}
_ARCHIVE_HINT = "只读 .epro2 归档。请先导出到独立的 .eprj3 工程副本，再对含 pcb/*.epcb2 的目录执行修复。"


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(64)


class OperationError(RuntimeError):
    def __init__(self, code, message=""):
        self.code = code
        super().__init__(message or code)


def _state(states):
    states = set(states)
    return next((s for s in _EXIT if s in states), "UNMEASURED")


def result(geometry, codes=(), *, status=None, exit_code=None, **fields):
    return {"exit": _EXIT[geometry] if exit_code is None else exit_code, "geometry": geometry,
            "codes": list(dict.fromkeys(codes)), "status": status or geometry, **fields}


def failure(exc):
    return result("UNMEASURED", [getattr(exc, "code", "OPERATION_ERROR")],
                  status="REFUSED", message=str(exc))


def doctor():
    checks = {"python": sys.version.split()[0], "schema": KNOWN_OFFICIAL_SCHEMA_CONFLICT}
    codes = []
    for name, major in (("shapely", 2), ("networkx", 3)):
        try:
            version = import_module(name).__version__
            checks[name] = version
            if int(version.split(".")[0]) < major:
                codes.append("UNSUPPORTED_" + name.upper())
        except ImportError:
            checks[name] = None
            codes.append("MISSING_" + name.upper())
    probe = native.probe_doctor()
    checks["lceda-pro"] = probe
    if probe["status"] != "PASS":
        codes.append(probe["code"])
    state = "UNMEASURED" if codes else "PASS"
    return result("UNMEASURED", codes, checks=checks, status=state, exit_code=_EXIT[state])


def project_root(path: Path) -> Path:
    return path if path.is_dir() else path.parent


def config_file(path: Path, config=None) -> Path:
    return Path(config) if config else project_root(path) / "creepguard.toml"


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _writable_project(path):
    if path.is_file() and path.suffix.lower() == ".epro2":
        raise OperationError("READ_ONLY_ARCHIVE", _ARCHIVE_HINT)


@dataclass
class Assessment:
    project: LoadedProject
    board: BoardIR
    doc: Document
    source: Path | None
    sha: str
    config: Path
    config_sha: str | None
    fab: FabProfile
    targets: list[PairTarget]
    findings: list[dict]
    blocks: list[str]
    geometry: str
    codes: list[str]
    domains: DomainModel | None = None
    underbody_policy: dict[str, str] = field(default_factory=dict)
    barrier_scope: dict = field(default_factory=dict)
    display_findings: list[dict] = field(default_factory=list, init=False, repr=False, compare=False)

    @property
    def isolation_refs(self) -> tuple[str, ...]:
        from .domain import UNDERBODY_VERIFIED

        return tuple(sorted(ref for ref, policy in self.underbody_policy.items()
                            if policy == UNDERBODY_VERIFIED))

    def inspection(self):
        from .remediation import build_remediation

        return result(self.geometry, self.codes, findings=self.findings, units="um",
                      remediation=build_remediation(self), underbody_policy=self.underbody_policy,
                      barrier_scope=self.barrier_scope,
                      board_uuid=self.board.board_uuid, title=self.board.title,
                      project_sha256=self.project.sha256, board_sha256=self.sha,
                      project_kind=self.project.project_kind, config_sha256=self.config_sha)

    def plan(self, *, profile: PlanProfile = "max_margin",
             progress: Callable[[str], None] | None = None) -> FixPlan | None:
        from .plan import plan_fix

        if self.blocks:
            return None
        return plan_fix(self.board, self.targets, board_sha256=self.sha,
                        fab=self.fab, document=self.doc,
                        isolation_refs=self.isolation_refs, profile=profile, progress=progress)

    def check_snapshot(self):
        from .reader import _local_sources, _tree_hash

        # Hash the same source set as load_project, including added/removed files.
        # Do not parse potentially half-written input during the commit check.
        path = self.project.source_path
        try:
            project_sha = (_tree_hash(_local_sources(project_root(path)))
                           if self.project.project_kind == "eprj3" else _digest(path))
            config_sha = _digest(self.config) if self.config.exists() else None
        except (OSError, ValueError, RuntimeError) as exc:
            raise OperationError("STALE_FILE") from exc
        if project_sha != self.project.sha256 or config_sha != self.config_sha:
            raise OperationError("STALE_FILE")


def _targets(board, domains, cfg, blocks):
    """Expand each configured operating state on both supported outer faces."""
    from .plan import PairTarget
    from .rules import resolve_pair_thresholds
    from .selector import UNRESOLVED, resolve_creepage

    layers = {}
    for c in board.copper:
        if c.net_name:
            layers.setdefault(c.net_name, set()).add(c.layer_id)
    targets, matched = [], set()
    if not cfg.pairs:
        blocks.append("UNKNOWN_DOMAIN" if domains.unknown_nets else "NO_PAIR_RULE")
        return targets
    has_native = (any(r.rule_type == "CREEPAGE" for r in board.rules)
                  or any("CREEPAGE" in s.rule_key_value for s in board.rule_selectors))
    for a, b in combinations(sorted(layers), 2):
        rules = domains.rules_for(a, b)
        if not rules:
            continue
        native_mm = None
        if has_native:
            notes = []
            record = resolve_creepage(board.rules, board.rule_selectors, notes, net_names=(a, b))
            native_mm = record.creepage_mm if record else None
            if native_mm is None:
                blocks.append(UNRESOLVED)
        faces = layers[a] & layers[b] & {1, 2}
        if not faces:
            blocks.append("CROSS_LAYER_UNSUPPORTED")
        for rule in rules:
            # An unresolved category changes the rule's state and basis in
            # rules_for(), but does not mean the conductors were absent.
            matched.add((rule.a, rule.b))
            threshold = resolve_pair_thresholds(rule, cfg.standard, native_mm)
            for layer in sorted(faces):
                targets.append((PairTarget(a, b, threshold, layer), rule.spec_confirmed))
    if any((rule.a, rule.b) not in matched for rule in cfg.pairs):
        blocks.append("MISSING_CONDUCTOR")
    return targets


def _quick_targets(board, domains, cfg, blocks, pairs, pd):
    """Measure the requested conductors without inheriting signed pair requirements."""
    from .domain import UNKNOWN_DOMAIN, PairRule
    from .plan import PairTarget
    from .rules import RULE_UNVERIFIED, PairThresholds, resolve_requirement

    layers = {}
    for c in board.copper:
        if c.net_name and c.layer_id in (1, 2):
            layers.setdefault(c.net_name, set()).add(c.layer_id)
    quick_standard = dict(cfg.standard)
    quick_standard.update(standard_id="IEC 60664-1", edition="2020",
                          pollution_degree=pd, allow_clearance_reduction=False)
    blocks.append(RULE_UNVERIFIED)
    targets = []
    for pair in pairs:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(isinstance(n, str) and n.strip() for n in pair) or pair[0] == pair[1]):
            raise OperationError("INVALID_PAIR", "请指定两个非空且不同的网络名")
        a, b = pair
        if any(domains.net_to_domain.get(n, UNKNOWN_DOMAIN) == UNKNOWN_DOMAIN for n in pair):
            blocks.append(UNKNOWN_DOMAIN)
        if a not in layers or b not in layers:
            blocks.append("MISSING_CONDUCTOR")
            continue
        faces = layers[a] & layers[b]
        if not faces:
            blocks.append("CROSS_LAYER_UNSUPPORTED")
            continue
        rule = PairRule(f"net:{a}", f"net:{b}", "BASIC", state="UNMEASURED",
                        basis="QUICK_PAIR_AUDIT", source="cli:--pair", spec_confirmed=False)
        # Only X may use the public groove row. M3 still rejects both distance
        # requirements, including when the project's normal rules are signed.
        thresholds = PairThresholds(
            resolve_requirement(rule, {}, metric="CREEPAGE"),
            resolve_requirement(rule, {}, metric="CLEARANCE"),
            resolve_requirement(replace(rule, state="NORMAL"), quick_standard, metric="X_GROOVE"),
            write_allowed=False, refusal_reasons=("PAIR_STATE=UNMEASURED", RULE_UNVERIFIED))
        targets.extend((PairTarget(a, b, thresholds, layer), False) for layer in sorted(faces))
    return targets


def _barrier_scope(board, domains, targets):
    """Coverage of cross-side net pairs present on this PCB, independent of verdict."""
    present = {c.net_name for c in board.copper} | {p.net_name for p in board.pours}
    tested = {frozenset((t.net_a, t.net_b)) for t in targets}
    uncovered = []
    for edge in domains.edges:
        left = sorted(present.intersection(edge.side_a_nets))
        right = sorted(present.intersection(edge.side_b_nets))
        missing = [[a, b] for a in left for b in right if frozenset((a, b)) not in tested]
        if missing:
            uncovered.append(dict(component_ref=edge.component_ref, device_type=edge.device_type,
                                  side_a_nets=left, side_b_nets=right, uncovered_pairs=missing))
    scope = dict(uncovered_edges=uncovered)
    if uncovered:
        scope.update(code="PARTIAL_BARRIER_SCOPE", warning="局部网络对通过不代表完整隔离带通过")
    return scope


def _measure(board, targets, doc, fab, codes, *, cuts=None):
    from .air import _attribute_clearance, _net_copper, compute_clearance
    from .creep import measure_pair_both_distances
    from .plan import _existing_cuts
    from .report import _metric
    from .rules import trace_pair_thresholds

    if cuts is None:
        cuts = _existing_cuts(board, fab, doc)
    findings, details = [], []
    for t in targets:
        req = t.thresholds
        a, b = (_net_copper(board.copper, net, t.layer_id) for net in (t.net_a, t.net_b))
        labels = dict(net_a=t.net_a, net_b=t.net_b, layer_id=t.layer_id, tol_mm=t.air_tol_mm)
        for r in (req.creepage, req.clearance, req.x_groove):
            codes.extend(d.code for d in r.diagnostics)
        if not req.write_allowed:
            codes.append("RULE_UNVERIFIED")
        detours, bridges = {}, {}
        if board.outline is not None and req.x_groove.state == "RESOLVED":
            air, n, w = measure_pair_both_distances(
                a, b, board.outline, cuts, req.x_groove.required_mm,
                required_clearance_mm=req.clearance.required_mm,
                required_creepage_mm=req.creepage.required_mm, **labels)
            nom = _metric(n, req.creepage, n.path_points_mm)
            worst = _metric(w, req.creepage, w.path_points_mm)
            for key, m in (("creep", n), ("worst", w)):
                detours[key] = m.detoured_slot_ids
                # Only mark narrow slots actually traversed by this witness.
                bridges[key] = [sid for sid in m.crossed_slot_ids if sid in m.bridged_slot_ids]
                codes.extend(d.code for d in m.diagnostics)
        else:
            air = compute_clearance(a, b, req.clearance.required_mm, **labels)
            nom = worst = dict(pair=[t.net_a, t.net_b], L=None, U=None, pathU=[],
                               req=None, state="UNMEASURED")
        air = _attribute_clearance(air, board.copper)
        details.append(dict(source_a=air.source_a, source_b=air.source_b, detours=detours,
                            bridges=bridges))
        gap = _metric(air, req.clearance, [air.point_a, air.point_b])
        if gap["state"] == "FAIL":
            codes.append("CLEARANCE_FAIL")
            details[-1]["contact"] = dict(lower_mm=air.lower_mm, point_a=air.point_a,
                                           point_b=air.point_b)
        if "FAIL" in (nom["state"], worst["state"]):
            codes.append("CREEPAGE_FAIL")
        findings.append(dict(layer=t.layer_id, air=gap, creep=nom, worst=worst,
                             thresholds=trace_pair_thresholds(req),
                             state=_state([m["state"] for m in (gap, nom, worst)])))
    return findings, details


def _load_board(path: Path, board: str | None) -> tuple[LoadedProject, BoardIR]:
    from .model import build_boards
    from .reader import load_project

    loaded = load_project(path)
    boards = build_boards(loaded)
    if board is not None:
        boards = [b for b in boards if b.board_uuid == board or b.title == board]
    if len(boards) != 1:
        raise OperationError("AMBIGUOUS_BOARD" if boards else "BOARD_NOT_FOUND",
                             "请用 --board 指定唯一 PCB 的 UUID 或标题")
    return loaded, boards[0]


def _draft_groups(domains: DomainModel, nets: set[str]):
    """Join overlapping sides before naming domains or deduplicating pairs."""
    from networkx.utils import UnionFind

    sides = UnionFind()
    barriers = []
    for edge in domains.edges:
        a = [n for n in edge.side_a_nets if n.strip()]
        b = [n for n in edge.side_b_nets if n.strip()]
        if a and b:
            sides.union(*a)
            sides.union(*b)
            barriers.append((edge, a[0], b[0]))

    names, groups, pairs = {}, {}, {}
    for i, (edge, a, b) in enumerate(barriers, 1):
        ref = re.sub(r"[^a-z0-9_]+", "_", edge.component_ref.lower()).strip("_")
        for side, root in (("a", sides[a]), ("b", sides[b])):
            if root in names:
                continue
            name = f"{ref}_side_{side}"
            if not ref or name in groups:
                name = f"side_{side}_{i}"
            names[root] = name
            groups[name] = []
        left, right = names[sides[a]], names[sides[b]]
        if left != right:
            key = (right, left) if (right, left) in pairs else (left, right)
            pairs.setdefault(key, []).append(edge)

    if not groups:
        groups = {"primary": [], "secondary": []}
    for net in sorted(nets):
        if net.strip():
            name = names.get(sides[net], "other_nets")
            groups.setdefault(name, []).append(net)
    return groups, pairs


def _draft_toml(domains: DomainModel, nets: set[str]) -> tuple[str, int]:
    from .domain import _config

    def quote(value):
        # JSON basic strings are also TOML strings after escaping ASCII DEL.
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")

    groups, pairs = _draft_groups(domains, nets)
    lines = [
        "# CreepGuard 配置草稿，尚未签核。请逐项核对隔离两侧的网络、工作电压和适用安规标准。",
        "# 请填写爬电距离、电气间隙和签核依据。确认无误后再将各对的 spec_confirmed 改为 true，",
        "# 先运行 creepguard fix --dry-run 检查方案，再决定是否执行 creepguard fix --apply。",
        "",
        "[standard]",
        "pollution_degree = 2",
        '# edition = "2020"  # 请按项目采用的标准版本核对',
        "",
        "[fab]",
        "slot_width_tol_mm = 0.2",
        "# position_err_mm = 0.0  # 请向板厂确认槽位偏差上限（mm）",
        "",
        "# 按器件引脚分组，未推断电压类别。请核对每个域并将 UNKNOWN 改为 SELV、MAINS_HV、HIGH_DC 或 PE。",
    ]
    if not domains.edges:
        lines.append("# 未识别到隔离器件。请手动划分 primary 和 secondary，并补充 [[pairs]]。")
    for name, members in groups.items():
        if name == "other_nets":
            lines.append("# 以下网络尚未分组。请逐个移入合适的域，必要时新建域，避免重复。")
        lines.extend([f"[domains.{name}]", 'category = "UNKNOWN"'])
        row = f"nets = {quote(members)}"
        if len(row) <= 96:
            lines.append(row)
        else:
            lines.append("nets = [")
            lines.extend(f"    {quote(net)}," for net in members)
            lines.append("]")
        lines.append("")
    for (a, b), edges in pairs.items():
        for edge in edges:
            lines.append(f"# component_ref = {quote(edge.component_ref)}  device_type = {edge.device_type}"
                         f"  underbody_policy = {edge.underbody_slot}")
        lines.extend([
            "[[pairs]]",
            f'a = "domain:{a}"',
            f'b = "domain:{b}"',
            'insulation = "BASIC"  # 按需改为 FUNCTIONAL / SUPPLEMENTARY / REINFORCED',
            "spec_confirmed = false",
            'basis = "DRAFT_FROM_INIT: 请依据适用安规标准核对电压与距离要求后再将 spec_confirmed 改为 true"',
            "# rms_v = ...  # 按实际工况填写 rms_v、peak_v、dc_v 或 impulse_v",
            "# required_creepage_mm = ...",
            "# required_clearance_mm = ...",
            '# clearance_basis = "..."',
            "",
        ])
    text = "\n".join(lines)
    config = _config(tomllib.loads(text))
    if len(config.pairs) != len(pairs) or any(p.spec_confirmed is not False for p in config.pairs):
        raise OperationError("INVALID_DRAFT")
    return text, len(pairs)


def _init(args):
    from .domain import CreepGuardConfig, build_domain_model
    from .model import build_schematics

    loaded, pcb = _load_board(args.project.absolute(), args.board)
    domains = build_domain_model(build_schematics(loaded), CreepGuardConfig(), board=pcb)
    nets = set(domains.net_to_domain)
    # Include declared PCB nets with no copper yet on this board.
    for row in loaded.documents[pcb.board_uuid].records.values():
        net = row.data.get("netName")
        if row.type == "NET":
            key = row.key
            net = key[1] if len(key) > 1 else row.data.get("netName", row.normalized_id)
        elif row.type == "PAD_NET":
            net = row.data.get("padNet")
        elif row.type == "FOOTPRINT_NET":
            net = row.data.get("net", net)
        if isinstance(net, str) and net:
            nets.add(net)
    text, count = _draft_toml(domains, nets)
    out = args.out
    if out is not None:
        _output_path(out, args.project, draft=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            with out.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
        except FileExistsError as exc:
            raise OperationError("CONFIG_EXISTS", f"配置文件已存在，未覆盖 {out}") from exc
    return result("UNMEASURED", ["DRAFT_CONFIG_UNCONFIRMED"], status="DRAFT", exit_code=0,
                  board_uuid=pcb.board_uuid, title=pcb.title, out=str(out) if out else None,
                  edge_count=len(domains.edges), pair_count=count,
                  underbody_policy=dict(sorted(domains.underbody_policy.items())), config_toml=text)


def assess(project, config=None, board=None, *, quick_pairs=None, quick_pd=None) -> Assessment:
    from .domain import CreepGuardConfig, build_domain_model, load_creepguard_config
    from .fab import FabProfile
    from .model import build_schematics
    from .plan import _board_blocks

    path = Path(project).absolute()
    loaded, pcb = _load_board(path, board)
    doc = loaded.documents[pcb.board_uuid]
    name = doc.segments[-1].source
    source = project_root(path) / name if loaded.project_kind == "eprj3" else None
    cfg_path = config_file(path, config).absolute()
    if config or cfg_path.exists():
        cfg_sha = _digest(cfg_path)
        cfg = load_creepguard_config(cfg_path)
        if _digest(cfg_path) != cfg_sha:
            raise OperationError("STALE_FILE")
    else:
        cfg_sha, cfg = None, CreepGuardConfig()
    fab = FabProfile(**cfg.fab)
    pages = build_schematics(loaded)
    domains = build_domain_model(pages, cfg, board=pcb)
    blocks = sorted(_board_blocks(pcb, fab))
    if len({s.source for s in doc.segments}) != 1:
        blocks.append("MULTIPLE_PCB_SOURCES")
    notes = [*loaded.diagnostics, *pcb.diagnostics, *domains.diagnostics,
             *(d for page in pages for d in page.diagnostics)]
    blocks.extend(d.code for d in notes if d.code not in ("DOMAIN_HINT", "DUPLICATE_RECORD"))
    codes = []
    if quick_pairs is None:
        configured = _targets(pcb, domains, cfg, blocks)
    else:
        degree = quick_pd or cfg.standard.get("pollution_degree")
        if degree is None:
            codes.append("QUICK_AUDIT_DEFAULT_PD2")
            degree = "PD2"
        configured = _quick_targets(pcb, domains, cfg, blocks, quick_pairs, degree)
    targets = [target for target, _ in configured]
    codes.extend(blocks)
    findings, details = _measure(pcb, targets, doc, fab, codes)
    states = [f["state"] for f in findings]
    if blocks or not findings:
        states.append("UNMEASURED")
    if domains.bypass_shorts:
        states.append("FAIL")
    scope = _barrier_scope(pcb, domains, targets)
    if scope["uncovered_edges"]:
        codes.append(scope["code"])
    assessment = Assessment(loaded, pcb, doc, source, loaded.source_hashes[name], cfg_path,
                            cfg_sha, fab, targets, findings, list(dict.fromkeys(blocks)),
                            _state(states), list(dict.fromkeys(codes)), domains=domains,
                            underbody_policy=dict(sorted(domains.underbody_policy.items())),
                            barrier_scope=scope)
    # Keep presentation fields out of configured findings, rule snapshots and plan IDs.
    # Match by target order: multiple operating states can share a pair and layer.
    assessment.display_findings = [
        dict(f, **detail, spec_confirmed=confirmed)
        for f, detail, (_, confirmed) in zip(findings, details, configured, strict=True)]
    if quick_pairs is not None:
        assessment.findings = assessment.display_findings
    return assessment


def _finite(value):
    """An unbounded path in a refused M5 plan has no finite JSON upper bound."""
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def preview(a: Assessment, plan: FixPlan | None, *, sensitivity=None):
    from .remediation import build_remediation
    from .report import PACKAGE_BOUNDARY

    status = plan.status if plan else "REFUSED"
    reasons = list(plan.refusal_codes) if plan else a.blocks
    diff = _finite(asdict(plan)) if plan else {"slots": [], "findings": a.findings}
    state = "PASS" if status in ("PLANNED", "NO_CHANGE") else a.geometry
    if status == "REFUSED" and state == "PASS":
        state = "UNMEASURED"
    response = result(state, reasons, status=status, geometry_before=a.geometry,
                      project_sha256=a.project.sha256, planId=plan.plan_id if plan else None,
                      board_uuid=a.board.board_uuid, title=a.board.title, board_sha256=a.sha,
                      display_findings=a.display_findings, units="um", package_boundary=PACKAGE_BOUNDARY,
                      diff=diff, refusal_codes=reasons, remediation=build_remediation(a, plan),
                      underbody_policy=a.underbody_policy, barrier_scope=a.barrier_scope)
    if sensitivity is not None:
        response["sensitivity"] = sensitivity
    return response


def apply(a: Assessment, plan: FixPlan, *, out_dir=None):
    from .write import _apply_fix_plan

    _writable_project(a.project.source_path)
    if a.source is None or a.source.suffix.lower() != ".epcb2" or not plan.writable():
        raise OperationError("PLAN_NOT_WRITABLE")
    if a.source.resolve().parent != project_root(a.project.source_path).resolve() / "pcb":
        raise OperationError("INVALID_SOURCE")
    a.check_snapshot()
    receipt = _apply_fix_plan(a.source, plan, backup_dir=out_dir,
                              doc_end_offset=a.doc.end_offset, max_ticket=a.doc.max_ticket,
                              check_snapshot=a.check_snapshot)
    return receipt, result("PASS", status="APPLIED", receiptId=receipt.run_id,
                           receipt=str(receipt.receipt_path), planId=plan.plan_id,
                           before_sha256=receipt.before_sha256, after_sha256=receipt.after_sha256)


def _receipt_source(project, receipt):
    path = Path(project)
    _writable_project(path)
    root = project_root(path).resolve()
    source = Path(receipt.source_path)
    if (not (path.is_dir() or (path.is_file() and path.suffix.lower() == ".eprj3"))
            or not any(root.glob("*.eprj3")) or source.parent != root / "pcb"
            or source.resolve() != source or source.suffix.lower() != ".epcb2"):
        raise OperationError("RECEIPT_PROJECT_MISMATCH")
    return source


def rollback(project, receipt_path):
    from .receipt import read_receipt

    return _rollback(project, receipt_path, expected_receipt=read_receipt(receipt_path))


def _rollback(project, receipt_path, *, expected_receipt: Receipt):
    from .write import _rollback_from_receipt

    source = _receipt_source(project, expected_receipt)
    restored = _rollback_from_receipt(source, receipt_path, expected_receipt=expected_receipt)
    if restored["status"] != "RESTORED":
        raise OperationError(restored["code"])
    return result("UNMEASURED", exit_code=0, receiptId=expected_receipt.run_id, **restored)


def _check_receipt(a: Assessment, receipt: Receipt):
    from .plan import Slot, compute_plan_id

    if (a.source is None or a.source.resolve() != _receipt_source(a.project.source_path, receipt)
            or receipt.geometry.get("board_uuid") != a.board.board_uuid
            or receipt.after_sha256 != a.sha):
        raise OperationError("STALE_FILE")
    slots = tuple(Slot(**s) for s in receipt.geometry.get("slots", []))
    if (not slots or len(slots) != len(receipt.added_records)
            or compute_plan_id(receipt.before_sha256, a.board.board_uuid, slots,
                               receipt.rules_snapshot) != receipt.plan_id):
        raise OperationError("INVALID_RECEIPT")
    for slot, record in zip(slots, receipt.added_records):
        current = a.doc.records.get(record["outer"]["id"])
        if not current or current.outer != record["outer"] or current.data != record["inner"]:
            raise OperationError("INVALID_RECEIPT")
        actual = Slot.from_fill_path(current.data["path"])
        if (actual is None or abs(actual.width_mm - slot.width_mm) > 1e-9
                or actual.axis.hausdorff_distance(slot.axis) > 1e-9):
            raise OperationError("INVALID_RECEIPT")
    targets = [dict(net_a=t.net_a, net_b=t.net_b, layer_id=t.layer_id, air_tol_mm=t.air_tol_mm,
                    thresholds=f["thresholds"]) for t, f in zip(a.targets, a.findings, strict=True)]
    expected = {"targets": targets, "fab": asdict(a.fab)}
    if (profile := receipt.rules_snapshot.get("profile")) in ("min_cut", "balanced"):
        expected["profile"] = profile
    if receipt.rules_snapshot != expected:
        a.blocks.append("RULE_SNAPSHOT_MISMATCH")
        a.codes.append("RULE_SNAPSHOT_MISMATCH")
        a.geometry = _state([a.geometry, "UNMEASURED"])


def _without(board, ids):
    return replace(board, holes=[h for h in board.holes if h.component_ref or h.source_id not in ids])


def _baseline(a, before, config, receipt):
    """Accept a project, inspect JSON or checkDetailed JSON baseline."""
    old_hash = receipt.before_sha256 if receipt else ""
    old = None
    items = None
    if before:
        path = Path(before)
        if path.is_file() and path.suffix.lower() == ".json":
            raw = json.loads(path.read_bytes())
            if isinstance(raw, dict) and "findings" in raw:
                if (raw.get("board_uuid") != a.board.board_uuid or raw.get("units") != "um"
                        or not isinstance(raw["findings"], list) or not raw.get("board_sha256")
                        or (old_hash and old_hash != raw["board_sha256"])):
                    raise OperationError("BASELINE_MISMATCH")
                old_hash, old = raw["board_sha256"], raw["findings"]
            else:
                items = raw.get("drc", raw) if isinstance(raw, dict) else raw
                if not isinstance(items, (list, dict)):
                    raise OperationError("INVALID_BASELINE")
        else:
            original = assess(path, a.config if a.config_sha else config, a.board.board_uuid)
            if old_hash and old_hash != original.sha:
                raise OperationError("BASELINE_MISMATCH")
            old_hash, old = original.sha, original.findings
    if receipt and old is None:
        # The M5 transaction added only these cuts. Re-evaluate the same targets
        # in the same units instead of mixing raw mm receipt rows with C08 µm.
        board = _without(a.board, {r["outer"]["id"] for r in receipt.added_records})
        old, _ = _measure(board, a.targets, a.doc, a.fab, [])
    return old_hash, old, items


def _native_project_path(project: LoadedProject) -> str | None:
    """Desktop sessions identify a folder project by its .eprj3 file."""
    path = project.source_path
    if path.is_dir():
        markers = [name for name in project.raw_sources if name.lower().endswith(".eprj3")]
        if len(markers) != 1:
            return None
        path = path / markers[0]
    return str(path.resolve())


def _readiness(a: Assessment):
    from .remediation import _pour_location, build_remediation

    codes = [c for c in a.codes if c in ("MISSING_POURED_CACHE", "MISSING_OUTLINE", "INVALID_OUTLINE")]
    missing = [_pour_location(p) for p in a.board.pours if p.source_id not in a.board.poured_ids]
    outline = a.board.outline
    valid = (outline is not None and not outline.is_empty and outline.is_valid
             and "MISSING_OUTLINE" not in codes and "INVALID_OUTLINE" not in codes)
    ready = valid and not missing and not codes
    return result(a.geometry, codes, status="READY" if ready else "UNMEASURED",
                  exit_code=0 if ready else 2, ready=ready, outline_valid=valid,
                  missing_pours=missing, remediation=build_remediation(a), board_uuid=a.board.board_uuid,
                  title=a.board.title, board_sha256=a.sha)


def _prepare_destination(project, out_dir):
    _writable_project(project)
    root = project_root(project).resolve()
    if out_dir is not None and not out_dir.is_symlink():
        dest = out_dir.resolve()
        if not dest.exists() and not dest.is_relative_to(root) and not root.is_relative_to(dest):
            return root, dest
    raise OperationError("UNSAFE_OUTPUT", "--out-dir 必须是源工程目录以外的全新目录。")


def _reject_copy_links(directory, names):
    # copytree follows links by default, including Windows directory junctions.
    for name in names:
        entry = Path(directory) / name
        info = entry.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OperationError("UNSAFE_OUTPUT", f"工程包含链接或重解析点，拒绝复制 {entry}")
    return []


def _prepare(args):
    if not args.rebuild_pours:
        return _readiness(assess(args.project, args.config, args.board))

    root, dest = _prepare_destination(args.project, args.out_dir)
    a = assess(args.project, args.config, args.board)
    before = _readiness(a)

    marker = _native_project_path(a.project)
    if (not marker or a.source is None or a.source.suffix.lower() != ".epcb2"
            or a.source.resolve().parent != root / "pcb" or "MULTIPLE_PCB_SOURCES" in a.blocks):
        raise OperationError("INVALID_SOURCE", "需要唯一的 .eprj3 工程和所选板的 pcb/*.epcb2 源文件。")
    copy_project = dest / Path(marker).name
    copy_board = dest / "pcb" / a.source.name
    try:
        shutil.copytree(root, dest, ignore=_reject_copy_links)
    except FileExistsError as exc:
        raise OperationError("UNSAFE_OUTPUT") from exc
    a.check_snapshot()
    if _digest(copy_board) != a.sha:
        raise OperationError("STALE_FILE")
    evidence = dict(original_project_path=str(args.project.resolve()), copy_project_path=str(copy_project),
                    original_board_sha256=a.sha, missing_pours_before=len(before["missing_pours"]),
                    board_uuid=a.board.board_uuid)

    def unmeasured(code, **fields):
        return {**before, **evidence, "status": "UNMEASURED", "exit": 2, "codes": [code], **fields}

    if not args.session or not args.session.strip():
        return unmeasured("SESSION_REQUIRED", message=(
            f"请在嘉立创 EDA 专业版 V4.1.103+ 打开副本 {copy_project} 并激活目标 PCB。"
            "重建需传入该副本的 --session <id>，已有 --out-dir 不可覆盖。"))
    live = native.rebuild_pours_live(copy_project, board_uuid=a.board.board_uuid, session_id=args.session)
    evidence.update(rebuilt_count=live.get("rebuilt_count"), saved=live.get("saved"), identity=live.get("identity"))
    if live["status"] != "PASS":
        return unmeasured(live["code"])

    # A successful save() only acknowledges the request. Read the exact selected PCB again.
    try:
        after = assess(copy_project, args.config, a.board.board_uuid)
        digest = _digest(copy_board)
    except (OSError, ValueError, OperationError) as exc:
        return unmeasured("DISK_SAVE_UNCONFIRMED", message=str(exc))
    if (dest.resolve() != dest or after.source != copy_board or after.board.board_uuid != a.board.board_uuid
            or after.sha != digest or "MULTIPLE_PCB_SOURCES" in after.blocks):
        return unmeasured("DISK_SAVE_UNCONFIRMED")
    # A truncated file can still parse as the same PCB with zero missing caches.
    if {p.source_id for p in a.board.pours} - {p.source_id for p in after.board.pours}:
        return unmeasured("DISK_SAVE_UNCONFIRMED", after_board_sha256=digest,
                          message="副本缺少原有的 POUR 记录，无法确认重建结果。")
    summary = _readiness(after)
    remaining = len(summary["missing_pours"])
    codes = []
    if evidence["missing_pours_before"] and digest == a.sha:
        codes.append("DISK_SAVE_UNCONFIRMED")
    elif remaining:
        codes.append("MISSING_POURED_CACHE")
    receipt = dest / "prepare_receipt.json"
    proof = result(after.geometry, codes, status="UNMEASURED" if codes else "PREPARED",
                   exit_code=2 if codes else 0, after_board_sha256=digest,
                   missing_pours_after=remaining, **evidence)
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump(proof, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")
    return {**summary, **proof, "receipt": str(receipt)}


def verify(project, config=None, before=None, *, require_native_drc=False,
           native_compare=False, manifest=None, receipt=None, session_id=None, fab=None):
    response, _ = _verify(project, config, before, require_native_drc=require_native_drc,
                          native_compare=native_compare, manifest=manifest, receipt=receipt,
                          session_id=session_id, fab=fab)
    return response


def _verify(project, config, before, *, require_native_drc, native_compare, manifest, receipt,
            session_id, fab=None):
    from .receipt import read_receipt

    proof = read_receipt(receipt) if receipt else None
    a = assess(project, config, proof.geometry.get("board_uuid") if proof else None)
    if proof:
        _check_receipt(a, proof)
    old_hash, old, items = _baseline(a, before, config, proof)
    evidence = json.loads(Path(manifest).read_bytes()) if manifest else {}
    if not isinstance(evidence, dict):
        raise OperationError("INVALID_MANIFEST")
    # The manifest can supply comparison evidence, never a verdict or executable.
    expected = {"board_uuid": a.board.board_uuid, "after_sha256": a.sha}
    if old_hash:
        expected["before_sha256"] = old_hash
    if any(key in evidence and evidence[key] != value for key, value in expected.items()):
        raise OperationError("MANIFEST_MISMATCH")
    fab_result = None
    if fab is not None:
        from .fab_verify import verify_fab_slots

        fab_result = verify_fab_slots(a, fab, receipt=proof)
        if native_compare:
            hashes = {k: fab_result[k] for k in ("gko_sha256", "fab_sha256") if fab_result[k]}
            if hashes:
                evidence.setdefault("manufacturing_hashes", hashes)
            if fab_result["status"] == "FAIL":
                evidence["manufacturing_slots_verified"] = False
            elif fab_result["status"] == "PASS":
                evidence.setdefault("manufacturing_slots_verified", True)
    if items is None and native_compare:
        items = evidence.get("before_items")
    after_items = evidence.get("after_items")
    live = comparison = None
    if require_native_drc or (native_compare and items is not None and after_items is None):
        live = native.verify_with_native_policy(
            a.geometry, require_native_drc=True, session_id=session_id,
            expected_project_path=_native_project_path(a.project), expected_board_uuid=a.board.board_uuid)
        if not native_compare or after_items is None:
            after_items = live.get("drc")
    if native_compare:
        # A baseline or receipt cannot supply a missing binding on the manifest's behalf.
        bound = bool(old_hash) and expected.keys() <= evidence.keys()
        comparison = native.native_compare_contract(
            a.geometry, board_uuid=a.board.board_uuid,
            conductor_pairs=[[t.net_a, t.net_b] for t in a.targets],
            before_sha256=old_hash or evidence.get("before_sha256", ""), after_sha256=a.sha,
            geometry_rules=[f["thresholds"] for f in a.findings],
            native_rules=evidence.get("native_rules"), before_distances=old,
            after_distances=a.findings, slots_retained=evidence.get("slots_retained"),
            manufacturing_hashes=evidence.get("manufacturing_hashes"),
            manufacturing_slots_verified=evidence.get("manufacturing_slots_verified"),
            before_items=items, after_items=after_items,
            evidence_kind=evidence.get("evidence_kind", "UNMEASURED") if bound else "UNMEASURED")
    policies = [p for p in (live, comparison) if p]
    if not policies:
        policies.append(native.verify_with_native_policy(a.geometry))
    policy = policies[0]
    reasons = [p["code"] for p in policies if p["code"]]
    status = ("UNMEASURED" if native.UNBOUND_NATIVE.intersection(reasons) else
              _state(p["status"] for p in policies))
    drc = {"status": policy["native_status"], "code": policy["code"]}
    if live:
        drc["scope"] = "ACTIVE_PCB"
        drc["identity"] = live["identity"]
    elif comparison:
        drc["scope"] = "SUPPLIED_EVIDENCE"
    diff = {"before_sha256": old_hash, "after_sha256": a.sha, "units": "um",
            "before": old, "after": a.findings, "drc": comparison["drc"] if comparison else None}
    if items is not None and diff["drc"] is None:
        if live and after_items is not None:
            diff["drc"] = native.diff_drc_violations(items, after_items)
            if diff["drc"]["status"] != "PASS":
                reasons.append("DRC_REGRESSION" if diff["drc"]["complete"] else "DRC_INCOMPLETE")
                status = _state([status, diff["drc"]["status"]])
        else:
            diff["drc"] = {"status": "UNMEASURED", "code": "DRC_INCOMPLETE"}
    extra = {}
    if fab_result is not None:
        extra["fab"] = fab_result
        reasons.extend(fab_result["codes"])
        status = _state([status, fab_result["status"]])
    return result(a.geometry, [*a.codes, *reasons], status=status, exit_code=_EXIT[status],
                  geometry_status=a.geometry, native_status=drc["status"], drc=drc, diff=diff,
                  comparison=comparison, board_uuid=a.board.board_uuid, **extra), a


def _slider(a, plan, proof, index, existing):
    from .plan import Slot
    from .report import _slot_outline, build_slider_payload

    board = a.board
    slots = plan.slots if plan else ()
    removed = []
    if proof:
        removed = [r["outer"]["id"] for r in proof.added_records]
        slots = tuple(Slot.from_fill_path(r["inner"]["path"]) for r in proof.added_records)
        if not all(slots):
            raise OperationError("INVALID_RECEIPT")
    elif not slots:
        # Reopen existing M5 cuts even when the caller no longer has a receipt.
        removed = list(existing)
        slots = tuple(existing.values())
    if index >= len(slots) and (index or slots):
        raise OperationError("INVALID_SLOT_INDEX")
    if not slots or not a.targets or a.blocks or not all(t.thresholds.write_allowed for t in a.targets):
        return None, None
    slot_id = removed[index] if removed else None
    if removed:
        board = _without(board, set(removed))
    # Choose a channel that actually depends on this slot in a multi-slot batch.
    checks = ()
    if plan and plan.slots:
        checks = plan.counterfactuals[index].without_worst
    elif proof:
        comparisons = proof.geometry.get("counterfactuals", [])
        if index < len(comparisons):
            checks = comparisons[index]["without_worst"]
    target_index = 0
    if slot_id and not checks:
        target_index = next((i for i, f in enumerate(a.display_findings)
                             if any(slot_id in ids for key in ("detours", "bridges")
                                    for ids in f[key].values())), 0)
    for i, check in enumerate(checks):
        m = check["creepage"] if isinstance(check, dict) else asdict(check.creepage)
        if m["state"] != "PASS":
            target_index = i
            break
    others = slots[:index] + slots[index+1:]
    payload = build_slider_payload(board, a.targets[target_index], slots[index], board_sha256=a.sha,
                                   document=a.doc, fab=a.fab, other_slots=others,
                                   isolation_refs=a.isolation_refs)
    # Reopened cuts already appear in the board layer. Only draw additional
    # planned cuts in simulations, including the selected-slot omission.
    fixed = [] if removed else [_slot_outline(s) for s in others]
    return payload, {"finding": target_index, "slot_id": slot_id, "fixed_outlines": fixed}


def _output_path(path, project, config=None, receipt=None, *, draft=False):
    out = Path(path)
    protected = [Path(project)]
    forbidden = {".epro2", ".eprj3", ".epcb2", ".esch2", ".evar", ".ecfg", ".bak"}
    if draft:
        forbidden.add(".epro")
        if ":" in out.name or out.name.endswith((".", " ")) or any(p.is_symlink() for p in out.parents):
            raise OperationError("UNSAFE_OUTPUT")
    else:
        forbidden.add(".toml")
        protected.append(config_file(Path(project), config))
    if receipt:
        protected.append(Path(receipt))
    if (out.is_symlink() or out.resolve() in {p.resolve() for p in protected}
            or out.suffix.lower() in forbidden or out.is_dir()
            or (out.exists() and out.stat().st_nlink > 1)):
        raise OperationError("UNSAFE_OUTPUT")
    return out


def _save(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _real_project_manifest():
    src = Path(__file__).resolve().parent.parent
    manifest = src.parent / "benchmarks/real_projects/MANIFEST.json"
    if src.name != "src" or not manifest.is_file():
        manifest = resources.files("creepguard").joinpath("data", "MANIFEST.json")
    return json.loads(manifest.read_bytes()) if manifest.is_file() else {}


def _evidence_kind(a):
    """Only a matching, repository-pinned project entry can attest open-source origin."""
    if ("synthetic" in a.project.source_path.parts
            or a.project.metadata.get("evidence_kind") in ("SYNTHETIC", "SYNTHETIC(E1/E2)")):
        return "SYNTHETIC(E1/E2)"
    data = _real_project_manifest()
    entries = data.get("projects", []) if isinstance(data, dict) else data
    for item in entries:
        if (isinstance(item, dict) and item.get("sha256") == a.project.sha256
                and item.get("board_uuid") == a.board.board_uuid
                and all(item.get(k) for k in ("url", "commit", "license"))):
            return "REAL_OPENSOURCE"
    if isinstance(data, dict):
        for item in data.get("goal4_real_isolated_eprj3", []):
            if (isinstance(item, dict) and item.get("board_uuid") == a.board.board_uuid
                    and all(isinstance(item.get(k), str) and item[k].strip()
                            for k in ("repository", "commit", "license", "original_sha256"))):
                return "REAL_OPENSOURCE"
    return "LOCAL_GEOMETRY"


def _bound_native_summary(a, path):
    """Bind the supplied post-check to these exact PCB bytes, never to geometry status."""
    if not path:
        return None
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("board_uuid") != a.board.board_uuid:
        return None
    hashes = [data[k] for k in ("after_sha256", "board_sha256") if k in data]
    if not hashes or any(value != a.sha for value in hashes):
        return None
    drc = data.get("after_items", data.get("drc", data.get("native_drc", data)))
    if isinstance(drc, list):
        rows, complete = native._items(drc)
        if not complete:
            return None
        count, state = len(rows), "FAIL" if rows else "PASS"
    elif isinstance(drc, dict):
        # Accept a full checkDetailed result or a counted DRC summary. Reject
        # incomplete detail lists, failed checks and contradictory summaries.
        count = drc.get("totalCount", drc.get("violation_count"))
        if "state" in drc and drc["state"] not in ("passed", "failed"):
            return None
        if type(drc.get("violations")) is int and "state" not in drc and "items" not in drc:
            if count is not None and count != drc["violations"]:
                return None
            count = drc["violations"]
        elif "items" in drc or "violations" in drc:
            _, complete = native._items(drc)
            if not complete:
                return None
        failed = drc.get("failedItems", None if "state" in drc else 0)
        if type(failed) is not int or failed or type(count) is not int or count < 0:
            return None
        state = {"passed": "PASS", "failed": "FAIL"}.get(drc.get("state"))
        if state is None:
            state = drc.get("native_status", drc.get("status") if drc is not data else None)
            state = state or data.get("native_status")
    else:
        return None
    if (state not in ("PASS", "FAIL") or (state == "PASS" and count)
            or data.get("native_status", state) != state):
        return None
    same, diffs = native._compare_pair_rules(
        [(t.net_a, t.net_b) for t in a.targets], [f["thresholds"] for f in a.findings],
        data.get("native_rules"))
    comparison = "COMPARABLE" if same else "NATIVE_RULES_NOT_COMPARABLE"
    if any(d["reason"] == "RULE_MISMATCH" for d in diffs):
        comparison = "RULE_MISMATCH"
    return dict(status=state, totalCount=count, rule_comparison=comparison)


def _report(args):
    from .receipt import read_receipt
    from .remediation import build_remediation
    from .report import _board_layers, _board_slots, _render_page

    start = perf_counter()
    out = _output_path(args.out, args.project, args.config, args.receipt)
    if args.native_manifest and out.resolve() == args.native_manifest.resolve():
        raise OperationError("UNSAFE_OUTPUT")
    proof = read_receipt(args.receipt) if args.receipt else None
    selected = args.board or (proof.geometry.get("board_uuid") if proof else None)
    a = assess(args.project, args.config, selected)
    native_summary = _bound_native_summary(a, args.native_manifest)
    if proof:
        _check_receipt(a, proof)
    plan = None if proof else a.plan()
    existing = _board_slots(a.board, a.fab, a.doc)
    payload, simulation = _slider(a, plan, proof, args.slot_index, existing)
    refused = bool(a.blocks or (plan and plan.status == "REFUSED"))
    codes = list(dict.fromkeys([*a.codes, *(plan.refusal_codes if plan else ())]))
    native_code = "NOT_RUN" if native.find_lceda_pro() else native.CLI_NOT_INSTALLED
    html = _render_page(
        payload, title=a.board.title, status=a.geometry, evidence_kind=_evidence_kind(a),
        board_uuid=a.board.board_uuid, candidate_slots=[asdict(s) for s in plan.slots] if plan else [],
        native_code=native_code, findings=a.display_findings, codes=codes,
        native_summary=native_summary, remediation=build_remediation(a, plan),
        underbody_policy=a.underbody_policy, barrier_scope=a.barrier_scope,
        show_package_boundary=bool(a.domains.edges or (plan and plan.status != "NO_CHANGE")),
        simulation=simulation, layers=_board_layers(a.board, a.targets, existing, a.fab),
        shift_suggestions=[asdict(s) for s in plan.shift_suggestions] if plan else [],
        fixed=len(proof.added_records) if proof else 0, refused=int(refused),
        elapsed_ms=round((perf_counter()-start)*1000), board_sha256=a.sha)
    _save(out, html)
    return result(a.geometry, codes, out=str(args.out), rows=len(payload["rows"]) if payload else 0)


def _fix(args):
    from .plan import analyze_slot_position_sensitivity
    from .receipt import _write_receipt

    if args.apply:
        _writable_project(args.project)
    a = assess(args.project, args.config, args.board)
    progress = None
    if args.format == "text" and sys.stderr.isatty():
        progress = lambda msg: print(f"[CreepGuard] {msg}", file=sys.stderr, flush=True)
    plan = a.plan(profile=args.profile, progress=progress)
    sensitivity = None
    if args.offset_stress is not None and plan and plan.slots:
        if progress is not None:
            progress("正在进行槽位偏移压力测试")
        sensitivity = analyze_slot_position_sensitivity(
            a.board, a.targets, plan.slots, fab=a.fab, offset_mm=args.offset_stress,
            document=a.doc, isolation_refs=a.isolation_refs)
    if not args.apply or not plan or not plan.writable():
        if sensitivity is not None:
            return preview(a, plan, sensitivity=sensitivity), a, plan
        return preview(a, plan), a, plan
    if args.receipt:
        out = _output_path(args.receipt, args.project, args.config)
        if out.exists():
            raise OperationError("RECEIPT_EXISTS")
        out.parent.mkdir(parents=True, exist_ok=True)
    receipt, response = apply(a, plan, out_dir=args.out_dir)
    if sensitivity is not None:
        response["sensitivity"] = sensitivity
    if args.receipt:
        # M5 has already persisted its unique, rollback-capable receipt.
        try:
            _write_receipt(out, receipt, exclusive=True)
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            response.update(exit=2, codes=["RECEIPT_COPY_FAILED"], message=str(exc))
        else:
            response["receipt"] = str(out)
    return response, a, plan


_DISTANCES = (("creep", "creepage nominal"), ("worst", "creepage worst"), ("air", "clearance"))


def _mm(um):
    return "—" if um is None else f"{um / 1000:.3f}"


def _interval(m):
    return f"[{_mm(m['L'])}, {_mm(m['U'])}]"


def _pair_label(f):
    return f"{' ↔ '.join(f['air']['pair'])}  L{f['layer']}  {f['source_a']} ↔ {f['source_b']}"


def _inspection_lines(findings):
    states = [f["state"] for f in findings]
    yield "summary: " + " / ".join(f"{states.count(s)} {s}" for s in ("FAIL", "PASS", "UNMEASURED"))
    priority = tuple(_EXIT)
    for f in sorted(findings, key=lambda f: priority.index(f["state"])):
        yield f"{f['state']}  {_pair_label(f)}"
        for key, label in _DISTANCES:
            m = f[key]
            line = f"  {label:<17} {m['state']}  {_interval(m)} / {_mm(m['req'])} mm"
            if m["state"] == "FAIL":
                line += f"  margin={_mm(m['L'] - m['req'])} mm"
            if ids := f["detours"].get(key):
                line += "  绕槽=" + ", ".join(ids)
            yield line


def _sensitivity_lines(sensitivity):
    def status(passed):
        return "PASS" if passed else "FAIL"

    def endpoint(value, rounding):
        return "—" if value is None else _mm(rounding(value * 1000))

    collapsed = ", ".join(sensitivity["collapsed_directions"]) or "无"
    yield (f"槽位偏移压力测试  偏移={sensitivity['offset_mm']:.3f} mm  "
           f"基线={status(sensitivity['baseline_passed'])}  四向测试={status(sensitivity['all_probes_passed'])}  "
           f"失效方向={collapsed}")
    for p in sensitivity["probes"]:
        codes = ", ".join(p["obstacle_codes"]) or "无"
        lower = endpoint(p["worst_creepage_lower_mm"], math.floor)
        upper = endpoint(p["worst_creepage_upper_mm"], math.ceil)
        yield f"  {p['direction']}  {status(p['passed'])}  最坏爬电=[{lower}, {upper}] mm  障碍={codes}"
    yield sensitivity["disclaimer"]


def _fix_lines(a, plan, *, sensitivity=None):
    from .report import _metric

    def xy(p):
        return f"({p[0]:.3f}, {p[1]:.3f})"

    def reading(m):
        value = _mm(m["L"]) if m["L"] == m["U"] else _interval(m)
        return f"{value} mm {m['state']}"

    if plan:
        profile = plan.rules_snapshot.get("profile", "max_margin")
        if profile != "max_margin":
            yield "注：min_cut / balanced 仅优化铣槽长度与切削面积，不代表板件机械刚度认证。"
        for i, slot in enumerate(plan.slots, 1):
            yield (f"slot {i}  start={xy(slot.start)} mm  end={xy(slot.end)} mm  "
                   f"width={slot.width_mm:.3f} mm")
        if plan.alternatives:
            air_limit = min(check.clearance.lower_mm - target.thresholds.clearance.required_mm
                            for check, target in zip(plan.after_worst, a.targets, strict=True))
            if profile == "min_cut":
                yield "alternatives:  min_cut 按槽数、总长度、总面积升序，再按最小裕量降序"
            elif profile == "balanced":
                floor = min(0.25, max(0.0, air_limit))
                yield f"alternatives:  balanced 优先保留 {floor:.3f} mm 裕量，再按槽数、总面积、总长度升序"
            else:
                yield (f"alternatives:  最小裕量降序（受空气间隙约束，最高 {air_limit:.3f} mm），"
                       "槽数、总面积升序，同分按槽坐标排序")
            for option in plan.alternatives:
                label = " selected" if option["selected"] else ""
                cuts = " / ".join(f"{s['width_mm']:.3f} mm {xy(s['start'])}→{xy(s['end'])}"
                                  for s in option["slots"])
                yield (f"  #{option['rank']}{label}  margin={option['min_worst_margin_mm']:.3f} mm  "
                       f"slots={option['slot_count']}  length={option['total_length_mm']:.3f} mm  "
                       f"area={option['total_area_mm2']:.3f} mm²  "
                       f"copper_margin={option['min_copper_margin_mm']:.3f} mm  {cuts}")
        if plan.status == "REFUSED":
            for note in plan.diagnostics:
                if note.code in plan.refusal_codes and note.source:
                    yield f"  {note.code}  {note.message}"
    if sensitivity is not None:
        yield from _sensitivity_lines(sensitivity)
    # A clearance refusal short-circuits planning. The assessment still has both
    # creepage measurements, and there is no hypothetical after-state to claim.
    for i, f in enumerate(a.display_findings):
        after = {}
        detours = f["detours"]
        if plan and plan.after_nominal:
            n, w = plan.after_nominal[i], plan.after_worst[i]
            detours = {"creep": n.creepage.detoured_slot_ids, "worst": w.creepage.detoured_slot_ids}
            req = a.targets[i].thresholds
            after = {"creep": _metric(n.creepage, req.creepage, ()),
                     "worst": _metric(w.creepage, req.creepage, ()),
                     "air": _metric(n.clearance, req.clearance, ())}
        if f["state"] != "FAIL" and not any(
                m[k] != f[key][k] for key, m in after.items() for k in ("L", "U", "state")):
            continue
        yield _pair_label(f) + ("  before → after (计划值)" if after else "  before")
        for key, label in _DISTANCES:
            change = f" → {reading(after[key])}" if after else ""
            if key == "air":
                label += " nominal/worst"
            if ids := detours.get(key):
                change += "  绕槽=" + ", ".join(ids)
            yield f"  {label:<23} {reading(f[key])}{change}"
    if plan:
        for shift in plan.shift_suggestions:
            direction = xy(shift.direction) if shift.direction else "待定"
            yield (f"移件建议  {shift.net_a} ↔ {shift.net_b}  {shift.net_b} 沿 {direction} "
                   f"至少移动 {shift.min_shift_mm:.3f} mm")


def _fab_lines(fab):
    yield f"制造验槽 fab={fab['status']}  GKO={fab['gko_file'] or '—'}"
    yield f"  输入 SHA-256={fab['fab_sha256'] or '—'}  GKO SHA-256={fab['gko_sha256'] or '—'}"
    if "message" in fab:
        yield f"  {fab['message']}"
    if "origin_offset_mm" in fab:
        dx, dy = fab["origin_offset_mm"]
        yield (f"  原点偏移=({dx:+.5f}, {dy:+.5f}) mm  "
               f"板框 Hausdorff={fab['outline_hausdorff_mm']:.5f} mm  "
               f"面积差={fab['outline_relative_area_diff']:.3%}")
    for row in fab["matches"]:
        yield (f"  {row['status']}  {row['slot_id']}  槽宽差={row['width_delta_mm']:+.5f} mm  "
               f"轴长差={row['length_delta_mm']:+.5f} mm  "
               f"轴线 Hausdorff={row['axis_hausdorff_mm']:.5f} mm  {row['source']}")
    if fab["missing_slots"]:
        yield "  缺槽=" + ", ".join(fab["missing_slots"])
    if "plated_slot_count" in fab:
        scope = f"{len(fab['drill_files'])} 个 DRL" if fab["drill_files"] else "无 DRL，未核验镀层"
        yield f"  金属化槽冲突={len(fab['plated_conflicts'])}  ({scope})"
    rows = fab["fab_findings"]
    yield f"  制造槽双距复算={_state(f['state'] for f in rows)}  {len(rows)} 个目标"
    for row in rows:
        distances = "  ".join(f"{label}={_interval(row[k])}" for k, label in _DISTANCES)
        yield f"  {row['state']}  L{row['layer']}  {' ↔ '.join(row['air']['pair'])}  {distances} mm"


def _format_text(response, command, assessment=None, plan=None):
    lines = []
    status = response["status"]
    if command == "init" and status == "DRAFT":
        if response["out"] is None:
            return response["config_toml"].rstrip("\n")
        return (f"已写入草稿 {response['out']}，识别到 {response['edge_count']} 条隔离边，"
                f"生成 {response['pair_count']} 对规则，尚未签核（spec_confirmed = false）。")
    if assessment is not None and command in ("inspect", "verify"):
        lines.extend(_inspection_lines(assessment.display_findings))
        status = f"status={status}"
    if "native_status" in response:
        status += f"  geometry={response['geometry']}  native_status={response['native_status']}"
    if "geometry_before" in response:
        status += f"  geometry_before={response['geometry_before']}"
    lines.append(status + "  " + " ".join(response["codes"]))
    if command == "prepare" and "ready" in response:
        from .remediation import _location_lines

        lines.append(f"几何输入{'已就绪' if response['ready'] else '未就绪'}  "
                     f"板框{'有效' if response['outline_valid'] else '无效或缺失'}  "
                     f"缺少 POURED 缓存的覆铜共 {len(response['missing_pours'])} 个")
        for pour in response["missing_pours"]:
            lines.extend("  " + line for line in _location_lines(pour))
        if "copy_project_path" in response:
            lines.append(f"工程副本  {response['copy_project_path']}")
        if "missing_pours_after" in response:
            lines.append(f"缺缓存覆铜  {response['missing_pours_before']} → {response['missing_pours_after']}")
    if "fab" in response:
        lines.extend(_fab_lines(response["fab"]))
    if assessment is not None and command == "fix":
        lines.extend(_fix_lines(assessment, plan, sensitivity=response.get("sensitivity")))
    if assessment is not None:
        from .report import PACKAGE_BOUNDARY

        scope = assessment.barrier_scope
        if scope.get("uncovered_edges"):
            lines.append(f"{scope['code']}  {scope['warning']}")
            for edge in scope["uncovered_edges"]:
                missing = edge["uncovered_pairs"]
                pairs = ", ".join(" / ".join(p) for p in missing[:4])
                suffix = " …" if len(missing) > 4 else ""
                lines.append(f"  {edge['component_ref']}  未覆盖 {len(missing)} 对  {pairs}{suffix}")
        if assessment.underbody_policy:
            lines.append("体下开槽  " + "  ".join(f"{ref}={value}" for ref, value
                                                  in assessment.underbody_policy.items()))
        if (assessment.underbody_policy or (assessment.domains and assessment.domains.edges) or plan
                or any(h.source_type == "FILL" for h in assessment.board.holes)):
            lines.append(PACKAGE_BOUNDARY)
    if command in ("inspect", "fix") and response.get("remediation"):
        from .remediation import format_remediation_lines

        lines.append("可执行修复清单")
        lines.extend(format_remediation_lines(response["remediation"]))
    if "receipt" in response:
        lines.append(f"receipt={response['receipt']}")
    for name, value in response.get("checks", {}).items():
        lines.append(f"{name}  {value}")
    if "message" in response:
        lines.append(response["message"])
    return "\n".join(lines)


def _parser():
    parser = ArgumentParser(prog="creepguard", description="PCB 爬电距离与电气间隙检查",
                            allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("doctor", "检查运行环境和原生客户端"),
        ("init", "只读识别隔离器件，生成待核对的 creepguard.toml 草稿"),
        ("prepare", "只读检查板框和覆铜缓存，可在全新工程副本中重建覆铜"),
        ("inspect", "只读检查隔离距离"),
        ("fix", "规划开槽修复，默认只预演"),
        ("verify", "复验几何结果和原生 DRC 证据"),
        ("rollback", "根据回执回滚修改"),
        ("report", "生成离线 HTML 报告"),
        ("serve", "为单个 PCB 启动本机只读服务"),
        ("mcp", "启动 MCP 标准输入输出服务"),
    ):
        sub = commands.add_parser(name, help=description, description=description, allow_abbrev=False)
        if name not in ("doctor", "mcp"):
            sub.add_argument("project", type=Path)
        if name in ("prepare", "inspect", "fix", "verify", "report", "serve"):
            sub.add_argument("--config", type=Path)
        if name in ("init", "prepare", "inspect", "fix", "verify"):
            sub.add_argument("--format", choices=("json", "text"), default="json")
        if name in ("init", "prepare", "inspect", "fix", "report", "serve"):
            sub.add_argument("--board")
        if name in ("fix", "verify", "rollback", "report"):
            sub.add_argument("--receipt", type=Path, required=name == "rollback")
        if name == "doctor":
            sub.add_argument("--json", action="store_true")
        elif name == "init":
            sub.add_argument("--out", type=Path, help="新配置文件路径，已有文件不会被覆盖")
        elif name == "prepare":
            sub.add_argument("--out-dir", type=Path, help="源工程外尚不存在的副本目录")
            sub.add_argument("--rebuild-pours", action="store_true",
                             help="在副本中重建全部覆铜并核对落盘结果，需嘉立创 EDA 专业版 V4.1.103+")
            sub.add_argument("--session", help="已打开工程副本并激活目标 PCB 的会话 ID")
        elif name == "inspect":
            sub.add_argument("--out", type=Path)
            sub.add_argument("--pair", nargs=2, action="append", metavar=("NET_A", "NET_B"),
                             help="可重复的只读网络对快检，无需签核配置")
            sub.add_argument("--pd", choices=("PD1", "PD2", "PD3"), default=None,
                             help="仅用于 --pair 的计槽门槛，未配置时默认 PD2")
        elif name == "fix":
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument("--dry-run", action="store_true")
            mode.add_argument("--apply", action="store_true")
            # Keep parser construction independent of geometry imports for doctor.
            sub.add_argument("--profile", choices=("max_margin", "min_cut", "balanced"), default="max_margin",
                             help="按最大裕量、最短铣槽或保留裕量后减小切削面积选槽")
            sub.add_argument("--offset-stress", type=float, default=None, metavar="MM",
                             help="对候选槽做离散四向偏移压力测试，不等同于连续全方向最坏证明")
            sub.add_argument("--out-dir", type=Path, help="写回时存放备份和回执")
        elif name == "verify":
            sub.add_argument("--before", type=Path)
            sub.add_argument("--fab", type=Path,
                             help="生产包 (.zip) 或边框层 (.GKO/.GM1)，反向核验隔离槽几何并重算爬电距离")
            sub.add_argument("--session", help="原生 DRC 目标会话 ID，需已打开并激活目标 PCB")
            sub.add_argument("--require-native-drc", action="store_true",
                             help="实机同板复验需嘉立创 EDA 专业版 V4.1.93+。"
                                  "V4.1.70+ 仅保证内置 CLI，V4.1.79+ 提供就绪接口，"
                                  "V4.1.93+ 提供 checkDetailed。")
            sub.add_argument("--native-compare", action="store_true")
            sub.add_argument("--manifest", type=Path)
        elif name == "report":
            sub.add_argument("--native-manifest", type=Path, help="与当前板 UUID、SHA-256 绑定的原生 DRC 记录")
            sub.add_argument("--out", required=True, type=Path)
            sub.add_argument("--slot-index", type=int, default=0, help="槽序号，从 0 开始")
        elif name == "serve":
            sub.add_argument("--port", type=int, default=18765, help="仅监听 127.0.0.1，默认 18765")
            sub.add_argument("--token", help="测试用固定令牌，默认每次启动随机生成")
        elif name == "mcp":
            sub.add_argument("--allow-root", type=Path, action="append")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Redirected Windows streams can default to GBK, including argparse's error stream.
    for stream in (sys.stdout, sys.stderr):
        if reconfigure := getattr(stream, "reconfigure", None):
            reconfigure(encoding="utf-8", errors="replace")
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "serve" and not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.command == "mcp":
        from .mcp import serve_stdio

        try:
            serve_stdio(allowed_roots=args.allow_root)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if args.command == "report" and args.slot_index < 0:
        parser.error("--slot-index must be non-negative")
    if args.command == "inspect" and args.pd and not args.pair:
        parser.error("--pd requires --pair")
    if (args.command == "fix" and args.offset_stress is not None
            and (not math.isfinite(args.offset_stress) or args.offset_stress <= 0)):
        parser.error("--offset-stress must be positive and finite")
    as_text = getattr(args, "format", None) == "text"
    assessment = plan = None
    try:
        if args.command == "serve":
            from .bridge import create_server, validate_token

            if args.token is not None:
                try:
                    validate_token(args.token)
                except ValueError as exc:
                    parser.error(str(exc))
            with create_server(args.project, config=args.config, board=args.board,
                               port=args.port, token=args.token) as server:
                print(json.dumps(dict(url=server.url, token=server.token,
                                      board_uuid=server.board_uuid, read_only=True)), flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return 0
        if args.command == "doctor":
            response = doctor()
        elif args.command == "init":
            response = _init(args)
        elif args.command == "prepare":
            response = _prepare(args)
        elif args.command == "inspect":
            assessment = assess(args.project, args.config, args.board,
                                quick_pairs=args.pair, quick_pd=args.pd)
            response = assessment.inspection()
        elif args.command == "fix":
            response, assessment, plan = _fix(args)
        elif args.command == "verify":
            response, assessment = _verify(
                args.project, args.config, args.before, receipt=args.receipt,
                require_native_drc=args.require_native_drc, session_id=args.session,
                native_compare=args.native_compare, manifest=args.manifest, fab=args.fab)
        elif args.command == "rollback":
            response = rollback(args.project, args.receipt)
        else:
            response = _report(args)
        text = (_format_text(response, args.command, assessment, plan)
                if as_text or (args.command == "doctor" and not args.json)
                else json.dumps(response, ensure_ascii=False, allow_nan=False))
        if args.command == "inspect" and args.out:
            _save(_output_path(args.out, args.project, args.config), text + "\n")
            return response["exit"]
    except Exception as exc:
        response = failure(exc)
        if args.command == "prepare":
            response["status"] = "UNMEASURED"
        text = _format_text(response, args.command) if as_text else json.dumps(response, ensure_ascii=False)
    print(text)
    return response["exit"]


if __name__ == "__main__":
    sys.exit(main())
