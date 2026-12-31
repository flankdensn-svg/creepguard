"""Read-only, evidence-based repair instructions for inspect, preview and HTML."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from itertools import product

from .model import _OUTLINE_SNAP_MM, _layer_id, parse_pcb_path
from .units import pcb_mm


def _quote(value):
    """Single-quoted PowerShell argument, including literal $ and embedded quotes."""
    return "'" + str(value).replace("'", "''") + "'"


def _command(a, *, pair=None, dry_run=False):
    mode = "fix" if dry_run else "inspect"
    cmd = f"python -m creepguard.cli {mode}"
    if pair:
        cmd += " --pair " + " ".join(map(_quote, pair))
    cmd += f" {_quote(a.project.source_path)} --board {_quote(a.board.board_uuid)}"
    if a.config_sha:
        cmd += " --config " + _quote(a.config)
    if dry_run:
        cmd += " --dry-run"
    return cmd + " --format text"


def _rings(path):
    if not isinstance(path, list) or not path:
        return []
    return path if isinstance(path[0], list) else [path]


def _pour_location(pour):
    result = dict(source_id=pour.source_id, layer_id=pour.layer_id, net_name=pour.net_name)
    rings = [parse_pcb_path(path, []) for path in _rings(pour.path)]
    if rings and all(g is not None for g in rings):
        bounds = zip(*(g.bounds for g in rings))
        result["bounds_mm"] = [fn(axis) for fn, axis in zip((min, min, max, max), bounds)]
    return result


def _outline_segments(row):
    """Keep raw command endpoints. Arc tessellation must not add graph vertices."""
    data = row.data
    if row.type in ("LINE", "ARC") and "startX" in data:
        yield ((pcb_mm(data["startX"]), pcb_mm(data["startY"])),
               (pcb_mm(data["endX"]), pcb_mm(data["endY"])))
        return
    for path in _rings(data.get("path")):
        if path[0] in ("R", "CIRCLE"):
            # A closed primitive is one contour and has no loose endpoints.
            if parse_pcb_path(path, []) is not None:
                yield ()
            continue
        start = pcb_mm(path[0]), pcb_mm(path[1])
        pos = 2
        while pos < len(path):
            op = path[pos]
            pos += 1
            if op in ("ARC", "CARC"):
                pos += 1
            elif op != "L":
                raise ValueError("unsupported outline command")
            while True:
                end = pcb_mm(path[pos]), pcb_mm(path[pos + 1])
                yield start, end
                start, pos = end, pos + 2
                if op != "L" or pos == len(path) or isinstance(path[pos], str):
                    break


def _outline_location(doc):
    degree, sources, buckets = Counter(), defaultdict(set), defaultdict(list)
    records, invalid = [], []
    count = 0
    tol = _OUTLINE_SNAP_MM
    for row in doc.of_type("LINE", "ARC", "POLY", "REGION", "FILL", "BOARD"):
        if (row.type != "BOARD" and row.data.get("layerId") not in (11, "11", "BOARD_OUTLINE")
                and "BOARD_OUTLINE" not in (row.data.get("polyType"), row.data.get("layerType"),
                                            row.data.get("regionType"))):
            continue
        records.append(row.normalized_id)
        try:
            segments = list(_outline_segments(row))
        except (IndexError, TypeError, ValueError, KeyError, OverflowError):
            segments = []
        if not segments:
            invalid.append(row.normalized_id)
        for segment in segments:
            count += 1
            for xy in segment:
                # Search adjacent cells too: close endpoints may straddle a grid line.
                i, j = (math.floor(v / tol) for v in xy)
                near = ((math.dist(xy, p), p) for dx, dy in product((-1, 0, 1), repeat=2)
                        for p in buckets.get((i + dx, j + dy), ()))
                distance, node = min(near, default=(math.inf, xy))
                if distance > tol:
                    node = xy
                    buckets[i, j].append(node)
                degree[node] += 1
                sources[node].add(row.normalized_id)
    endpoints = [dict(x_mm=x, y_mm=y, degree=n, source_ids=sorted(sources[x, y]))
                 for (x, y), n in sorted(degree.items()) if n != 2]
    return dict(layer_id=11, segment_count=count, source_ids=records, invalid_ids=invalid,
                snap_mm=tol, open_endpoints=endpoints)


def _clearances(a):
    for f, target in zip(a.display_findings, a.targets, strict=True):
        if f["air"]["state"] != "FAIL":
            continue
        contact = f["contact"]
        start, end = contact["point_a"], contact["point_b"]
        distance = math.dist(start, end)
        normal = [(y - x) / distance for x, y in zip(start, end)] if distance else None
        required = target.thresholds.clearance.required_mm
        yield dict(net_a=target.net_a, net_b=target.net_b, layer_id=target.layer_id,
                   source_a=f["source_a"], source_b=f["source_b"], required_mm=required,
                   direction=normal, min_shift_mm=required - contact["lower_mm"], **contact)


def _domain_evidence(a):
    unknown = sorted(a.domains.unknown_nets)
    edges = [dict(component_ref=e.component_ref, device_type=e.device_type, evidence=e.evidence,
                  side_a_nets=list(e.side_a_nets), side_b_nets=list(e.side_b_nets))
             for e in a.domains.edges]
    location = dict(unknown_count=len(unknown), unknown_examples=unknown[:10], isolation_edges=edges)
    # Prefer an actual target, then a same-face pair on a detected barrier.
    faces = {layer: {c.net_name for c in a.board.copper if c.layer_id == layer and c.net_name}
             for layer in (1, 2)}
    pair = next(((t.net_a, t.net_b) for t in a.targets), None)
    if not pair:
        pair = next(((x, y) for e in a.domains.edges for x in e.side_a_nets for y in e.side_b_nets
                     if x != y and any({x, y} <= nets for nets in faces.values())), None)
    if not pair:
        pair = next((sorted(nets)[:2] for nets in faces.values() if len(nets) >= 2), ("NET_A", "NET_B"))
    return location, _command(a, pair=pair)


_OBSTACLES = {
    "COPPER_HIT": ("槽刀扫掠范围与铜皮冲突", "避开标记铜面或移线，复核刀径、位置误差及铜到槽间距。"),
    "WEB_FAIL": ("板边或槽间连接不足", "缩短槽或向板内移动，保留槽间桥宽并检查整板连通性。"),
    "KEEP_OUT": ("禁布区、器件或孔阻断开槽", "在副本中避开保护区，按器件手册复核体下空间和机械限制。"),
    "REPOUR_REQUIRED": ("槽涉及覆铜边界", "调整覆铜避让区，在 EDA 中重建覆铜并保存重开。"),
    "SEARCH_LIMIT": ("有限搜索未找到可行解", "按失败路径调整布局或手工试槽后复测。搜索耗尽不能证明无解。"),
    "POURED_OUT_OF_PARENT": ("覆铜缓存超出所属区域", "核对父 POUR 和板框边界，重建覆铜并保存重开。"),
    "REPAIRED_POURED_PATH": ("覆铜缓存路径仅在内存中修复", "检查自交和重复顶点，在 EDA 中修正并重建覆铜。"),
    "UNVERIFIED_PLANE": ("内电层极性或铜面未核实", "核对层叠和正负片，导出可验证的实际铜面后再检查。"),
}


def _blockers(a, plan, code):
    notes = [d for d in a.board.diagnostics if d.code == code]
    records = {(r.source, r.line_no): r for r in a.doc.records.values()} if notes else {}
    for note in notes:
        location = dict(source=note.source, line_no=note.line_no, message=note.message)
        row = records.get((note.source, note.line_no))
        if row:
            location["source_id"] = row.normalized_id
            if row.type == "POURED":
                key = row.key
                parent = key[1] if len(key) > 1 and key[0] == "POURED" else row.data.get("pourId")
                pour = next((p for p in a.board.pours if p.source_id == parent), None)
                if pour:
                    location.update(parent_id=parent, layer_id=pour.layer_id, net_name=pour.net_name)
            else:
                try:
                    location["layer_id"] = _layer_id(row)
                except (ValueError, TypeError, OverflowError):
                    pass
        yield location
    for note in plan.diagnostics if plan else ():
        if note.code == code:
            if getattr(note, "locations", ()):
                yield from note.locations
            else:
                yield dict(source=note.source, message=note.message)
    if code == "KEEP_OUT":
        for row in a.doc.of_type("REGION", "KEEP_OUT", "KEEPOUT"):
            if row.type == "REGION" and row.data.get("regionType") == "CONSTRAINT":
                continue
            rings = _rings(row.data.get("path"))
            if not rings or any(parse_pcb_path(ring, []) is None for ring in rings):
                yield dict(source_id=row.normalized_id, source=row.source, line_no=row.line_no,
                           message=f"{row.normalized_id} 禁区边界无法解析")
    if code == "REPOUR_REQUIRED":
        for pour in a.board.pours:
            location = _pour_location(pour)
            if "bounds_mm" not in location:
                yield location
    if code == "SEARCH_LIMIT":
        for f in a.display_findings:
            if f["state"] != "PASS":
                yield dict(layer_id=f["layer"], source_a=f["source_a"], source_b=f["source_b"],
                           pair=f["air"]["pair"], path_um=f["worst"]["pathU"])


def build_remediation(assessment, plan=None) -> list[dict]:
    """Explain active blockers only. Rejected alternatives of a valid plan are not defects."""
    a = assessment
    codes = set(a.codes) | set(a.blocks) | {d.code for d in a.board.diagnostics}
    if plan and plan.status == "REFUSED":
        codes.update(plan.refusal_codes)
        codes.update(d.code for d in plan.diagnostics)
    items = []

    def add(code, summary, locations, steps, *, severity="BLOCK", dry_run=False):
        items.append(dict(code=code, severity=severity, summary=summary, locations=locations,
                          steps=steps, recheck_cmd=_command(a, dry_run=dry_run)))

    if "MISSING_POURED_CACHE" in codes:
        missing = [_pour_location(p) for p in a.board.pours if p.source_id not in a.board.poured_ids]
        add("MISSING_POURED_CACHE", f"{len(missing)} 个覆铜区域缺少 POURED 缓存", missing, [
            "在嘉立创 EDA 专业版 V4.1.103+ 打开工程副本，核对所列网络和层。",
            "重建全部覆铜（rebuildAllCopperRegions()），保存并重新打开副本，再运行 inspect。"])
    outline_codes = ("MISSING_OUTLINE", "INVALID_OUTLINE")
    if codes.intersection(outline_codes):
        info = _outline_location(a.doc)
        for code in outline_codes:
            if code in codes:
                add(code, f"板框缺失或无效，共 {info['segment_count']} 段，"
                    f"{len(info['open_endpoints'])} 个异常端点", [info], [
                        "在嘉立创 EDA 工程副本检查第 11 层 BOARD_OUTLINE，按坐标连接未闭合端点。",
                        "清理分叉、重叠及自交，确认外框闭合，保存重开后复跑 inspect。"])
    if "CLEARANCE_FAIL" in codes:
        add("CLEARANCE_FAIL", "空气间隙不足，开槽无法增大空气间隙", list(_clearances(a)), [
            "按最近端点方向移开第二个导体或反向移动第一个导体，重排相关走线。",
            "最小移动距离仅为当前下界的缺口，重叠时需先分离。重新测量全部相关网络对。"], severity="FAIL")
    for code, summary in (("UNKNOWN_DOMAIN", "网络未归类"), ("NO_PAIR_RULE", "缺少网络对规则"),
                          ("RULE_UNVERIFIED", "距离规则未核实"), ("SPEC_UNCONFIRMED", "项目规格未签核")):
        if code in codes:
            location, quick = _domain_evidence(a)
            add(code, summary, [location], [
                "只读快检（必要时替换网络名） " + quick,
                "在 creepguard.toml 中核对 [domains] 与 [[pairs]] 两侧网络，填写污染等级、"
                "required_creepage_mm、required_clearance_mm 和可追溯的 basis。",
                "由责任人核验规格后才可设置 spec_confirmed = true，去掉 --pair 重新检查。"])
    for code, (summary, step) in _OBSTACLES.items():
        if code in codes:
            add(code, summary, list(_blockers(a, plan, code)), [step],
                dry_run=bool(plan and code in plan.refusal_codes))
    return items


def _location_lines(loc):
    if "segment_count" in loc:
        yield f"第 11 层，按 {loc['snap_mm']} mm 吸附，列出度数不等于 2 的端点"
        for p in loc["open_endpoints"]:
            yield (f"({p['x_mm']:.4f}, {p['y_mm']:.4f}) mm  度数 {p['degree']}  "
                   + ", ".join(p["source_ids"]))
        if loc["invalid_ids"]:
            yield "无法解析的段 " + ", ".join(loc["invalid_ids"])
    elif "min_shift_mm" in loc:
        direction = loc["direction"]
        vector = f"沿 ({direction[0]:.3f}, {direction[1]:.3f}) " if direction else "方向待定，"
        yield (f"{loc['net_a']} ↔ {loc['net_b']}  L{loc['layer_id']}  {loc['source_a']} ↔ {loc['source_b']}  "
               f"下界 {loc['lower_mm']:.3f} / 要求 {loc['required_mm']:.3f} mm")
        p, q = loc["point_a"], loc["point_b"]
        yield (f"({p[0]:.3f}, {p[1]:.3f}) → ({q[0]:.3f}, {q[1]:.3f}) mm，"
               f"{loc['net_b']} {vector}至少移动 {loc['min_shift_mm']:.3f} mm")
    elif "unknown_count" in loc:
        yield f"未归类网络 {loc['unknown_count']} 个  " + ", ".join(loc["unknown_examples"])
        for e in loc["isolation_edges"]:
            yield f"{e['component_ref']}  {e['device_type']}  {e['evidence']}"
    elif "message" in loc:
        yield "  ".join(str(loc[k]) for k in ("source", "line_no", "message") if loc.get(k))
    elif "pair" in loc:
        yield f"L{loc['layer_id']}  {' / '.join(loc['pair'])}  {loc['source_a']} / {loc['source_b']}"
    elif "source" in loc:
        point = loc.get("point_mm")
        yield loc["source"] + (f"  ({point[0]:.3f}, {point[1]:.3f}) mm" if point else "")
    else:
        bounds = ", ".join(f"{v:.3f}" for v in loc.get("bounds_mm", ()))
        yield (f"{loc['source_id']}  L{loc['layer_id']}  {loc['net_name']}"
               + (f"  包围盒 [{bounds}] mm" if bounds else ""))


def format_remediation_lines(items) -> list[str]:
    lines = []
    for item in items:
        lines.append(f"[{item['severity']}] {item['code']}  {item['summary']}")
        for loc in item["locations"]:
            lines.extend("  " + line for line in _location_lines(loc))
        lines.extend(f"  {i}. {step}" for i, step in enumerate(item["steps"], 1))
        lines.append("  复验  " + item["recheck_cmd"])
    return lines
