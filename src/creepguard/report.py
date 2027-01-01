"""Offline C08 report. Geometry is solved in mm before conversion to integer µm."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
from dataclasses import replace

from shapely.geometry import LineString

from .air import _net_copper
from .creep import SlotInput, measure_pair_both_distances
from .fab import FabProfile, evaluate_slot_effectiveness
from .log import Document
from .model import BoardIR
from .plan import (
    PairTarget, Slot, _existing_cuts, document_keep_outs, slot_refusal_codes,
)
from .remediation import format_remediation_lines

PACKAGE_BOUNDARY = ("PCB 开槽仅延长板面沿面路径，无法增大隔离器件封装本体外侧爬电/电气间隙"
                    "（须按器件手册单独核验，例如 CA-IS374x 为 8 mm）")


def _um(mm):
    return round(mm * 1000) if mm is not None and math.isfinite(mm) else None


def _points(coords):
    result = []
    for x, y in coords:
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("non-finite SVG coordinate")
        result.append([round(x * 1000), round(y * 1000)])
    return result


def _rings(shape):
    if shape.geom_type == "Polygon":
        return [_points(r.coords) for r in (shape.exterior, *shape.interiors)]
    return [ring for part in getattr(shape, "geoms", ()) for ring in _rings(part)]


def _board_slots(board, fab, document):
    # Only matching round-ended FILLs have a known axis and cutter diameter.
    # The solver's inscribed disks for other holes are not physical slot widths.
    return {cut.slot_id: Slot(*cut.geom.coords, cut.nominal_width_mm)
            for cut in _existing_cuts(board, fab, document) if isinstance(cut.geom, LineString)}


def _slot_outline(slot):
    return _points(slot.axis.buffer(slot.width_mm / 2).exterior.coords)


def _board_layers(board, targets, existing, fab):
    """Keep shared drawing geometry out of the versioned slider and inspection data."""
    copper = {}
    for t in targets:
        layer = copper.setdefault(t.layer_id, {})
        for net in (t.net_a, t.net_b):
            if net not in layer:
                layer[net] = _rings(_net_copper(board.copper, net, t.layer_id).geom)
    slots = [dict(id=sid, width=_um(s.width_mm),
                  minimum=_um(max(0, s.width_mm - fab.slot_width_tol_mm)),
                  outline=_slot_outline(s))
             for sid, s in existing.items()]
    return dict(copper=copper, slots=slots)


def _metric(m, req, path):
    # Round interval ends outwards. Never decide compliance on rounded values.
    return {"pair": [m.net_a, m.net_b],
            "L": math.floor(m.lower_mm * 1000) if math.isfinite(m.lower_mm) else None,
            "U": math.ceil(m.upper_mm * 1000) if math.isfinite(m.upper_mm) else None,
            "pathU": _points(path), "req": _um(req.required_mm),
            "state": m.state if req.state == "RESOLVED" else "UNMEASURED"}


def build_slider_payload(board: BoardIR, target: PairTarget, slot: Slot, *,
                         board_sha256: str = "", fab: FabProfile = FabProfile(),
                         document: Document | None = None, other_slots=(), isolation_refs=()) -> dict:
    """Vary one slot on a board *without* that slot. Keep all other cuts fixed."""
    req = target.thresholds
    x = req.x_groove.required_mm
    if not req.write_allowed or target.layer_id not in (1, 2):
        raise ValueError("unresolved slider target")
    a, b = (_net_copper(board.copper, net, target.layer_id)
            for net in (target.net_a, target.net_b))
    existing = _existing_cuts(board, fab, document)
    protected = document_keep_outs(document) if document else ()
    other_slots = tuple(other_slots)
    tol = fab.slot_width_tol_mm
    position_err = fab.position_err_mm or 0.0
    for i, item in enumerate(other_slots):
        existing.append(SlotInput(f"fixed-{i}", item.axis, item.width_mm, True, tol,
                                  position_err_mm=position_err))

    def measure(cuts):
        return measure_pair_both_distances(
            a, b, board.outline, cuts, x, required_creepage_mm=req.creepage.required_mm,
            required_clearance_mm=req.clearance.required_mm, net_a=target.net_a,
            net_b=target.net_b, layer_id=target.layer_id, tol_mm=target.air_tol_mm)

    def sample(width, surface, air, codes):
        outline = slot.axis.buffer(width / 2).exterior.coords if width > 0 else ()
        return {"width": _um(width), "outline": _points(outline),
                "creep": _metric(surface, req.creepage, surface.path_points_mm),
                "air": _metric(air, req.clearance, [air.point_a, air.point_b]),
                "codes": sorted(set(codes).union(d.code for d in surface.diagnostics))}

    base_air, base_creep, _ = measure(existing)
    base = sample(0, base_creep, base_air, ())
    rows = []
    for w in range(600, 2401, 50):
        width = w / 1000
        trial = replace(slot, width_mm=width)
        check = evaluate_slot_effectiveness(width, x, fab)
        codes = (*check.codes, *slot_refusal_codes(
            board, (*other_slots, trial), fab=fab, keep_outs=protected, isolation_refs=isolation_refs))
        cut = SlotInput("slider", trial.axis, width, True, tol, position_err_mm=position_err)
        air, nominal, worst = measure([*existing, cut])
        rows.append({"w": w, "nom": sample(width, nominal, air, codes),
                     "min": sample(max(0, check.worst_width_mm), worst, air, codes)})
    rule = {"creep": _um(req.creepage.required_mm), "air": _um(req.clearance.required_mm),
            "x": _um(x), "tol": _um(tol), "min": _um(fab.min_slot_width_mm),
            "layer": target.layer_id, "basis": req.creepage.source_ref,
            "pd": req.x_groove.source_entries[0].row if req.x_groove.source_entries else ""}
    shape = {"axis": _points([slot.start, slot.end]), "width": _um(slot.width_mm),
             "copper": [_rings(a.geom), _rings(b.geom)]}
    digest = board_sha256 or hashlib.sha256(
        json.dumps([shape, rule, base, rows], sort_keys=True).encode()).hexdigest()
    return {"v": 1, "hash": digest, "slot": shape, "rule": rule, "base": base, "rows": rows}


def _embedded(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            .replace("<", r"\u003c").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029"))


def render_html_report(payload: dict | None, *, title: str = "PCB", status: str | None = None,
                       evidence_kind: str = "LOCAL_GEOMETRY", native_code: str | None = None,
                       findings=(), codes=(), fixed: int = 0, refused: int = 0,
                       native_summary: dict | None = None, remediation=(), underbody_policy=None,
                       barrier_scope=None,
                       elapsed_ms: int | None = None, board_sha256: str = "") -> str:
    """Return a self-contained page. A pre-bound native_summary supplies status,
    totalCount and an optional rule_comparison. Only JSON carries untrusted text.
    """
    if native_code is None:
        from . import native

        native_code = "NOT_RUN" if native.find_lceda_pro() else native.CLI_NOT_INSTALLED
    if not findings and payload:
        base = payload["base"]
        findings = [dict(creep=base["creep"], worst=base["creep"], air=base["air"],
                         layer=payload["rule"]["layer"])]
    return _render_page(payload, title=title, status=status, evidence_kind=evidence_kind,
                        native_code=native_code, findings=findings, codes=codes, fixed=fixed,
                        native_summary=native_summary, remediation=remediation,
                        underbody_policy=underbody_policy, barrier_scope=barrier_scope,
                        refused=refused, elapsed_ms=elapsed_ms, board_sha256=board_sha256)


def _render_page(payload, *, title, status, evidence_kind, native_code, findings, codes,
                 fixed, refused, elapsed_ms, board_sha256, native_summary: dict | None = None,
                 remediation=(), underbody_policy=None, barrier_scope=None,
                 show_package_boundary=False, **extra):
    # Stable finding indices distinguish multiple rules for the same pair and face.
    rows = []
    for f in findings:
        metrics = (f["air"], f["creep"], f["worst"])
        states = {m["state"] for m in metrics}
        state = "FAIL" if "FAIL" in states else "PASS" if states == {"PASS"} else "UNMEASURED"
        margin = min((m["L"] - m["req"] for m in metrics
                      if None not in (m["L"], m["U"], m["req"])), default=None)
        rows.append(dict(f, state=state, margin=margin))
    states = [f["state"] for f in rows]
    if status is None:
        status = ("FAIL" if "FAIL" in states else "PASS" if states and set(states) == {"PASS"}
                  else "UNMEASURED")
    badge = f"原生 DRC · UNMEASURED / {native_code}"
    if native_summary:
        count = native_summary.get("totalCount", native_summary.get("violations"))
        state = native_summary.get("status")
        if (type(count) is int and count >= 0 and state in ("PASS", "FAIL")
                and (state == "FAIL" or count == 0)):
            comparison = native_summary.get("rule_comparison", "NATIVE_RULES_NOT_COMPARABLE")
            badge = f"原生 DRC · {state} ({count} 违例) · 规则对照 {comparison}"
        else:
            native_summary = None
    boundary = (show_package_boundary or underbody_policy or payload or fixed
                or extra.get("layers", {}).get("slots"))
    meta = dict(title=title, status=status, evidence=evidence_kind, native=native_code,
                native_summary=native_summary, native_badge=badge, remediation=remediation,
                repair_lines=[format_remediation_lines([item]) for item in remediation],
                underbody_policy=underbody_policy or {}, barrier_scope=barrier_scope or {},
                package_boundary=PACKAGE_BOUNDARY if boundary else "",
                findings=rows, codes=codes, fixed=fixed, refused=refused, elapsed=elapsed_ms,
                violations=states.count("FAIL") if rows else None,
                margin=min((f["margin"] for f in rows if f["margin"] is not None), default=None),
                hash=board_sha256 or (payload or {}).get("hash", ""), **extra)
    # Substitute trusted template fields before inserting either data block.
    nonce = secrets.token_hex(16)
    first, last = _PAGE.replace("@NONCE@", nonce).split("@DATA@")
    return (first + '<script id="slider-data" type="application/json">' + _embedded(payload)
            + '</script><script id="summary-data" type="application/json">' + _embedded(meta)
            + '</script>' + last)


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-@NONCE@'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CreepGuard · PCB 隔离距离</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#eff3f5;color:#172b39;font:15px/1.55 system-ui,sans-serif;
font-variant-numeric:tabular-nums}main,header>div{max-width:1280px;margin:auto;padding:20px 4%}
header{background:#102631;color:white;border-bottom:4px solid #24c6ad}
.row,.bar,.layers{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.row{justify-content:space-between}
.brand{letter-spacing:.12em;font-weight:800;color:#82e3d5;font-size:13px}h1,h2,p{margin:0}h1{font-size:24px;overflow-wrap:anywhere}
h2{font-size:18px}#status{font:800 clamp(27px,4vw,40px)/1.3 monospace;padding:2px 16px;border-radius:8px}
.pass{color:#00694f}.fail{color:#ae2436}.warn{color:#885200}#status.pass,.badge.pass{background:#c5f5e4}
#status.fail,.badge.fail{background:#ffd3d3}#status.warn,.badge.warn{background:#ffe3ac}
#badges{margin-top:12px;gap:7px}.badge{font:700 13px/1.4 monospace;padding:4px 8px;border-radius:5px;
overflow-wrap:anywhere}#evidence{background:#b0f2ea;color:#064d50}
#scope,#repairs{overflow-wrap:anywhere}#scope .warn{font-weight:700}
#scope details,#repairs details{margin-top:8px;padding:8px 12px;background:#f5f8fa;border-radius:6px}
#scope summary,#repairs summary{font-weight:700;font-size:14px}#repairs p{margin-top:6px}
#repairs code{display:block;white-space:pre-wrap;color:#195795;margin-top:8px;user-select:all}
summary{cursor:pointer;font-size:13px}#export{background:#82e3d5;color:#103e42;border:none;font-weight:700}
.stats{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:14px}
.stats div{background:#203b47;border-radius:6px;padding:8px 14px;color:#b8cdd6;font-size:13px}
.stats b{display:block;color:white;font-size:20px}section{background:white;border:1px solid #d8e1e6;
border-radius:12px;padding:18px;margin-bottom:18px}#lab{display:grid;grid-template-columns:minmax(250px,27%) minmax(0,1fr);
gap:20px}[hidden]{display:none!important}button,label,input{cursor:pointer;font:inherit}
button{background:white;color:#183746;border:1px solid #c4d1d6;border-radius:6px;padding:6px 10px}
button[aria-pressed=true]{background:#123f4b;color:white;border-color:#123f4b}
button:hover{border-color:#008771}button:disabled{cursor:default;opacity:.55}
:focus-visible{outline:3px solid #149a97;outline-offset:2px}input{accent-color:#008475}
.layers,.hint,small{color:#506a78;font-size:13px}
nav{min-width:0}#filter,#modes,#simulate{font-size:13px;gap:5px}#filter{margin:10px 0}
#pairList{display:grid;gap:6px;max-height:560px;overflow:auto;padding:4px}
.choice{text-align:left;min-width:0;overflow-wrap:anywhere;padding:9px 10px;border-color:#dae3e7}
.choice .row{gap:4px}.choice .badge{font-size:12px;padding:2px 6px}
.choice[aria-pressed=true]{background:#e3f6f3;color:#073f43;border-color:#007971;box-shadow:inset 3px 0 #007971}
.choice small{display:block;margin-top:3px}.choice strong{font-size:14px}
#pair{font-size:19px}#sources{font-size:14px;color:#195795}#modes{margin:10px 0}
#plot{position:relative;margin:9px 0}#view{display:block;width:100%;height:clamp(270px,36vh,400px);
touch-action:none;cursor:grab;background:#f3f7fa;border:1px solid #dce6eb;border-radius:8px}
#view:active{cursor:grabbing}svg path,svg polyline{vector-effect:non-scaling-stroke;stroke-linejoin:round}
#grid{fill:none;stroke:#d2dfe6;stroke-width:1}#scale{position:absolute;bottom:10px;left:10px;
background:#fffffff2;padding:4px 10px 7px;border-radius:5px;text-align:center;pointer-events:none;font:600 12px monospace}
#scaleBar{border:solid #163745;border-width:0 2px 2px;height:6px;margin:auto}
#nom,#existing{stroke:#5b6478;stroke-width:2;fill:#dbe2eb99}#min{stroke:#b07211;stroke-width:2;stroke-dasharray:5 4;fill:#fff9ed}
#bridged{fill:#ffdb8e80;stroke:#ad6700;stroke-width:2;stroke-dasharray:4 3}
#creep,#air{fill:none;stroke-width:5;stroke-linecap:round}#air{stroke:#176bce;stroke-width:2.5;stroke-dasharray:8 7}
.layers{gap:7px 12px}.layers label{display:flex;align-items:center;gap:3px}.layers button{margin-left:auto}
#widthBox{background:#eff6f7;padding:8px 12px;border-radius:6px;font-size:14px}
#width{flex:1;min-width:110px}output{font:bold 18px monospace}
#alert,#advice{background:#fff3d9;padding:10px 12px;border-radius:6px;margin:10px 0;overflow-wrap:anywhere}
#advice{margin:0 0 16px;border-left:4px solid #bf303b}#alert.ok{background:#e2f5f2}
#ticks{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:5px;margin:6px 0}
#ticks button{font-size:13px;padding:5px 2px}#tickHint{margin-top:12px}
#proof{margin-top:12px;border-top:1px solid #dae2e7;padding-top:10px}
#slotNote{color:#885200;font-size:14px;overflow-wrap:anywhere}#empty{margin-top:8px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:8px;margin-top:8px}
.metric{background:#f5f8fa;border-radius:6px;padding:10px}.metric p{font:600 15px/1.8 monospace}
.metric small{display:block}
#pair,#sources,#codes,#hash,#basis,td{overflow-wrap:anywhere}#codes{margin-top:8px;color:#8b4b00}
table{width:100%;border-collapse:collapse;margin:10px 0;text-align:left;font-size:14px}
td,th{padding:9px;border-bottom:1px solid #e3e9ed;min-width:130px}th{color:#506a78}
#trace td,#trace th{min-width:0;font-size:13px;vertical-align:top;padding:8px 6px}
#trace th{white-space:nowrap}#trace td[rowspan]{min-width:105px;background:#f5f8fa}
#trace td.ref{min-width:180px}#trace td.kind{white-space:nowrap}
#trace tr.group{border-top:2px solid #b7ccd4}#trace small{display:block;margin-top:4px}
@media(max-width:850px){#lab{grid-template-columns:minmax(0,1fr)}.stats{grid-template-columns:repeat(2,1fr)}
#pairList{max-height:210px}#ticks{grid-template-columns:repeat(2,minmax(0,1fr))}#ticks button:first-child{grid-column:1/-1}
#view{height:270px}section{padding:14px}.bar{gap:6px}}
</style></head><body>
<header><div>
<div class="row"><div><div class="brand">CREEPGUARD / 当前板 · 几何评估</div><h1 id="title"></h1></div>
<div class="bar"><strong id="status"></strong><button id="export">导出 JSON 证明摘要</button></div></div>
<div id="badges" class="bar"><span class="badge" id="evidence"></span><span class="badge" id="native"></span>
<div id="warnings" class="bar"></div>
<details><summary>证据等级说明</summary>
REAL_OPENSOURCE 已核验来源 · SYNTHETIC(E1/E2) 合成 · LOCAL_GEOMETRY 本地来源未核验</details></div>
<div class="stats"><div>违例数 · 网络对<b id="violations"></b></div>
<div>最坏裕量 · mm<b id="margin"></b></div><div>已修槽数<b id="fixed"></b></div>
<div>拒改数<b id="refused"></b></div><div>耗时 · ms<b id="elapsed"></b></div></div>
</div></header>
<main><noscript>请启用本地 JavaScript 查看报告。</noscript>
<section id="scope" hidden><h2>隔离带覆盖范围与体下开槽</h2></section>
<section id="repairs" hidden><h2>可执行修复清单</h2></section>
<section>
<div id="advice" hidden></div>
<div id="lab">
<nav aria-label="受检网络对与违例导航"><h2>受检网络对</h2>
<div class="bar" id="filter"><button id="all">全部</button><button id="fails">仅违例</button></div>
<div id="pairList"></div></nav>
<div id="detail">
<div class="row"><h2 id="pair"></h2><strong id="sources"></strong></div>
<div class="bar" id="modes">
<button data-mode="creep">当前板 · 名义</button><button data-mode="worst">当前板 · 最坏</button>
<div class="bar" id="simulate"><button data-mode="base">不开槽基线</button>
<button data-mode="nom" id="nomMode">候选槽模拟</button>
<button data-mode="min" id="worstMode">最坏加工公差 w−0.20</button></div></div>
<div class="bar" id="widthBox"><label for="width">模拟名义槽宽</label><output id="value" for="width"></output>
<input type="range" id="width" min="600" max="2400" step="50" value="1200" list="marks" aria-describedby="tickHint">
<datalist id="marks"><option value="950"></option><option value="1000"></option>
<option value="1200"></option><option value="1500"></option><option value="1700"></option></datalist>
<button id="original">恢复候选宽度</button></div>
<div id="plot">
<svg id="view" role="img" aria-label="当前网络对的铜面、槽和沿面与空气路径">
<path id="grid" style="display:none"/>
<g id="scene"><g id="copper"><path id="left" fill="#d19450" fill-rule="evenodd"/>
<path id="right" fill="#64a7ab" fill-rule="evenodd"/></g>
<g id="cuts"><path id="existing"/><path id="bridged"/><path id="nom"/><path id="min"/></g>
<polyline id="creep"/><polyline id="air"/></g></svg>
<div id="scale" aria-label="毫米比例尺"><span id="scaleLabel"></span><div id="scaleBar"></div></div></div>
<div class="layers"><label><input type="checkbox" checked data-id="copper">铜面</label>
<label><input type="checkbox" checked data-id="cuts">槽轮廓</label>
<label><input type="checkbox" checked data-id="creep">沿面 · 实线</label>
<label style="color:#176bce"><input type="checkbox" checked data-id="air">空气 · 虚线</label>
<label><input type="checkbox" data-id="grid">毫米网格 <span id="gridStep"></span></label>
<button id="reset">复位视图</button></div>
<small>滚轮缩放，拖动平移。开槽可延长沿面路径，空气间隙仍沿直线跨槽，两项独立判定。</small>
<div id="proof" aria-live="polite"><div class="row"><h2>路径证明</h2><strong id="reading"></strong></div>
<p id="slotNote"></p><div class="metrics">
<div class="metric">Creepage · 沿面 <b id="surfaceState"></b><p id="surfaceRange"></p>
<small id="surfaceUm"></small><small id="both"></small></div>
<div class="metric">Clearance · 空气 <b id="gapState"></b><p id="gapRange"></p><small id="gapUm"></small></div>
</div><small>距离区间 [L, U] / 要求值。顶部和导航始终显示当前板结果。</small></div>
<div id="presets"><p id="alert" role="status"></p>
<p class="hint" id="tickHint">槽宽与公差 · 0.60 至 2.40 mm · 37 档 · 步长 0.05 mm。点击参考刻度模拟，其他槽保留。</p>
<div id="ticks">
<button data-width="950">0.95 mm 不可制造</button>
<button data-width="1000">1.00 mm PD2下限</button><button data-width="1200">1.20 mm PD2+±0.2</button>
<button data-width="1500">1.50 mm PD3下限</button><button data-width="1700">1.70 mm PD3+±0.2</button>
</div>
<p class="hint" id="rule"></p><small id="basis"></small></div>
</div></div>
<p id="empty" class="hint" hidden>本报告未启用槽宽模拟。下方列出当前板的测量结果和诊断代码。</p>
</section>
<section><h2>当前板测量明细</h2><p class="hint">距离区间 [L, U] 与要求值，单位 mm。裕量取各项下界减要求值的最小值。</p>
<div style="overflow:auto"><table><thead><tr><th>网络对 / 层</th><th>沿面 · 名义</th><th>沿面 · 最坏</th>
<th>空气间隙</th></tr></thead><tbody id="list"></tbody></table></div>
<p id="codes"></p><small id="hash"></small></section>
<section><h2>规则溯源表</h2>
<p class="hint">每组列出沿面、空气和计槽门槛。签核值来自网络对配置，导体标识对应同层最近空气路径的两个端点。</p>
<div style="overflow:auto"><table id="trace"><thead><tr>
<th>网络对 / 层</th><th>指标</th><th>required_mm</th><th>source_kind</th><th>source_ref</th>
<th>verified_status</th><th>spec_confirmed</th><th>source_a ↔ source_b</th>
</tr></thead><tbody id="rules"></tbody></table></div></section>
</main>@DATA@
<script nonce="@NONCE@">
'use strict';
const el=id=>document.getElementById(id), put=(id,t)=>{el(id).textContent=t??'—'};
const data=JSON.parse(el('slider-data').textContent), meta=JSON.parse(el('summary-data').textContent);
const mm=(u,d=3)=>Number.isFinite(u)?(u/1000).toFixed(d):'—';
const tone=s=>s==='PASS'?'pass':s==='FAIL'?'fail':'warn';
const range=m=>'['+mm(m.L)+', '+mm(m.U)+'] / '+mm(m.req);
const sources=f=>f?.source_a && f.source_b ? f.source_a+' ↔ '+f.source_b : '—';
const pairName=f=>f.air.pair.join(' ↔ ')+' / L'+f.layer;
function element(tag,text,style=''){
  const node=document.createElement(tag);
  node.textContent=text;node.className=style;
  return node;
}
function cell(tr,text,style='',span=1){
  const td=element('td',text??'—',style);
  td.rowSpan=span;tr.append(td);
  return td;
}
for(const id of ['title','status','evidence','violations','fixed','refused','elapsed'])put(id,meta[id]);
el('status').className=tone(meta.status);
put('native',meta.native_badge);
el('native').className='badge '+tone(meta.native_summary?.status);
const scope=el('scope'), policy=Object.entries(meta.underbody_policy);
if(meta.barrier_scope.warning){
  scope.append(element('p',meta.barrier_scope.code+' · '+meta.barrier_scope.warning,'warn'));
  for(const edge of meta.barrier_scope.uncovered_edges){
    const group=element('details','');
    group.append(element('summary',edge.component_ref+' · 未覆盖 '+edge.uncovered_pairs.length+' 对'),
      element('p',edge.uncovered_pairs.map(p=>p.join(' ↔ ')).join('，')));
    scope.append(group);
  }
}
if(policy.length)scope.append(element('p',policy.map(([ref,value])=>ref+' · '+value).join('　')));
if(meta.package_boundary)scope.append(element('p',meta.package_boundary,'hint'));
scope.hidden=scope.childElementCount===1;
for(const [i,[title,...lines]] of meta.repair_lines.entries()){
  const group=element('details',''), item=meta.remediation[i];
  group.open=i===0;
  group.append(element('summary',title,item.severity==='FAIL'?'fail':'warn'));
  for(const line of lines.slice(0,-1))group.append(element('p',line));
  group.append(element('code',item.recheck_cmd));
  el('repairs').hidden=false;el('repairs').append(group);
}
put('margin',mm(meta.margin));put('codes',meta.codes.join(' · '));put('hash','SHA-256  '+meta.hash);
for(const code of ['UNKNOWN_DOMAIN','TOLERANCE_MARGIN_WARNING','CLEARANCE_FAIL']){
  if(meta.codes.includes(code))el('warnings').append(element('span',code,'badge '+(code==='CLEARANCE_FAIL'?'fail':'warn')));
}
for(const s of meta.shift_suggestions??[]){
  const direction=s.direction?'沿 ('+s.direction.map(v=>v.toFixed(3)).join(', ')+') ':'方向待定，';
  el('advice').hidden=false;
  el('advice').append(element('p','CLEARANCE_FAIL · 拒绝开新槽。移件建议 · '+s.net_a+' ↔ '+s.net_b+
    '，将 '+s.net_b+' '+direction+'至少移动 '+s.min_shift_mm.toFixed(3)+' mm，再复验空气间隙。'));
}
for(const f of meta.findings){
  const tr=document.createElement('tr'), pair=pairName(f);
  cell(tr,pair);
  for(const m of [f.creep,f.worst,f.air])cell(tr,m.state+' '+range(m),tone(m.state));
  el('list').append(tr);
  if(!f.thresholds)continue;
  for(const key of ['creepage','clearance','x_groove']){
    const rule=f.thresholds[key], row=document.createElement('tr'), first=key==='creepage';
    if(first){row.className='group';cell(row,pair,'',3)}
    cell(row,rule.metric,'kind');
    cell(row,Number.isFinite(rule.required_mm)?rule.required_mm.toFixed(3):'—');
    cell(row,rule.source_kind);
    const ref=cell(row,rule.source_ref||'—','ref');
    for(const d of rule.diagnostics){
      if(d.code!=='NATIVE_CREEPAGE')continue;
      const note=document.createElement('small');note.textContent=d.code+' · '+d.message;ref.append(note);
    }
    cell(row,rule.verified_status,rule.usable?'pass':'warn');
    if(first){cell(row,f.spec_confirmed,'',3);cell(row,sources(f),'',3)}
    el('rules').append(row);
  }
}
const svg=el('view'), slider=el('width'), slots=meta.layers?.slots??[];
const num=n=>{if(!Number.isFinite(n))throw Error('invalid geometry');return n};
const pt=([x,y])=>num(x)+','+num(-num(y));
const path=points=>points.length?'M'+points.map(pt).join('L')+'Z':'';
const modes=document.querySelectorAll('[data-mode]'), ticks=document.querySelectorAll('[data-width]');
const target=data?(meta.simulation?.finding??meta.findings.findIndex(f=>
  f.layer===data.rule.layer && f.air.pair.every((net,i)=>net===data.base.air.pair[i]))):-1;
let selected=-1, mode='creep', home, box, drag=null;

// One SVG unit is one µm. Use the actual uniform screen scale, including viewBox padding.
function tick(length){
  const unit=10**Math.floor(Math.log10(length));
  return [5,2,1].find(k=>k*unit<=length)*unit;
}
function ruler(){
  if(!box||!svg.clientWidth)return;
  const scale=svg.getScreenCTM().a;
  if(!(scale>0))return;
  const length=tick(Math.min(125,svg.clientWidth*.4)/scale);
  el('scaleBar').style.width=length*scale+'px';
  put('scaleLabel',Number((length/1000).toPrecision(4))+' mm');
  if(el('grid').style.display==='none')return;
  const step=Math.max(1000,tick(24/scale)), [x,y,w,h]=box;
  const dx=svg.clientWidth/scale, dy=svg.clientHeight/scale;
  const left=x+(w-dx)/2, top=y+(h-dy)/2, lines=[];
  const x0=Math.ceil(left/step), y0=Math.ceil(top/step);
  for(let i=0;i<=dx/step;i++)lines.push('M'+(x0+i)*step+','+top+'v'+dy);
  for(let i=0;i<=dy/step;i++)lines.push('M'+left+','+(y0+i)*step+'h'+dx);
  el('grid').setAttribute('d',lines.join(''));
  put('gridStep','('+step/1000+' mm)');
}
function view(b){
  box=b;svg.setAttribute('viewBox',b.map(num).join(' '));ruler();
}
function fit(f){
  const crop=[...f.air.pathU,...f.creep.pathU,...f.worst.pathU];
  for(const s of slots){
    if(['creep','worst'].some(k=>f.detours?.[k]?.includes(s.id)||f.bridges?.[k]?.includes(s.id)))
      crop.push(...s.outline);
  }
  if(selected===target){
    crop.push(...data.base.creep.pathU,...data.slot.axis,...data.rows.at(-1).nom.outline);
    for(const r of data.rows)for(const s of [r.nom,r.min])for(const p of s.creep.pathU)crop.push(p);
  }
  if(!crop.length)crop.push([0,0]);
  let x0=Infinity,x1=-Infinity,y0=Infinity,y1=-Infinity;
  for(const [x,y] of crop){
    x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,-y);y1=Math.max(y1,-y);
  }
  const pad=Math.max(800,(x1-x0+y1-y0)*.09);
  home=[x0-pad,y0-pad,x1-x0+2*pad,y1-y0+2*pad];
  view(home);
}
el('reset').onclick=()=>view(home);
if(typeof ResizeObserver!=='undefined')new ResizeObserver(ruler).observe(svg);
else window.addEventListener('resize',ruler);
svg.addEventListener('wheel',e=>{
  e.preventDefault();
  const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
  const [x,y,w,h]=box, k=e.deltaY>0?1.18:1/1.18;
  if(w*k>home[2]*8||w*k<home[2]/100)return;
  view([p.x+(x-p.x)*k,p.y+(y-p.y)*k,w*k,h*k]);
},{passive:false});
svg.onpointerdown=e=>{svg.setPointerCapture(e.pointerId);drag=[e.clientX,e.clientY,box]};
svg.onpointermove=e=>{
  if(!drag)return;
  const [u,v,[x,y,w,h]]=drag, scale=svg.getScreenCTM().a;
  view([x+(u-e.clientX)/scale,y+(v-e.clientY)/scale,w,h]);
};
svg.onlostpointercapture=svg.onpointercancel=svg.onpointerup=()=>{drag=null};
for(const c of document.querySelectorAll('[data-id]'))c.onchange=()=>{
  el(c.dataset.id).style.display=c.checked?'':'none';ruler();
};

function showTrial(r,active){
  put('value',mm(r.w,2)+' mm');
  for(const b of ticks)b.setAttribute('aria-pressed',String(active && Number(b.dataset.width)===r.w));
  el('alert').hidden=!active;
  if(!active)return;
  const codes=[...new Set([...r.nom.codes,...r.min.codes])];
  const msg=codes.includes('SLOT_UNMANUFACTURABLE')?'不可制造':
    codes.includes('TOLERANCE_MARGIN_WARNING')?'公差告警，最坏宽度低于计槽门槛':
    r.min.width>=data.rule.x?'最坏宽度达到计槽门槛':'低于计槽门槛';
  put('alert','模拟 · 最坏 '+mm(r.min.width,2)+' mm · '+msg+(codes.length?' · '+codes.join(' / '):''));
  el('alert').className=!codes.length&&r.min.width>=data.rule.x?'ok':'';
}
function drawCuts(f,trial,r){
  const regular=[], bridged=[], notes=[];
  if(trial)for(const outline of meta.simulation?.fixed_outlines??[])regular.push(path(outline));
  for(const s of slots){
    if(trial && s.id===meta.simulation?.slot_id)continue;
    const bridge=!trial && f.bridges?.[mode]?.includes(s.id);
    (bridge?bridged:regular).push(path(s.outline));
    if(bridge||(!trial && f.detours?.[mode]?.includes(s.id))){
      notes.push((bridge?'窄槽桥接':'沿面绕槽')+' · 既有槽 '+mm(s.width,2)+' mm，最坏 '+mm(s.minimum,2)+' mm');
    }
  }
  const threshold=f.thresholds?.x_groove.required_mm;
  if(notes.length && Number.isFinite(threshold))notes.push('计槽门槛 '+threshold.toFixed(3)+' mm');
  el('existing').setAttribute('d',regular.join(''));
  el('bridged').setAttribute('d',bridged.join(''));
  const show=trial && mode!=='base';
  for(const k of ['nom','min'])el(k).setAttribute('d',show?path(r[k].outline):'');
  if(show)notes.push('模拟槽轮廓 · 实线名义 '+mm(r.nom.width,2)+' mm / 虚线最坏 '+mm(r.min.width,2)+' mm');
  put('slotNote',notes.join(' · '));
}
let selection=null;
function draw(){
  const f=meta.findings[selected], trial=mode==='base'||mode==='nom'||mode==='min';
  const r=selected===target?data.rows.find(row=>row.w===slider.valueAsNumber):null;
  const s=trial?(mode==='base'?data.base:r[mode]):{creep:f[mode],air:f.air};
  for(const b of modes){
    const active=mode===b.dataset.mode;
    b.setAttribute('aria-pressed',String(active));
    if(active)put('reading',b.textContent);
  }
  const compare=trial&&mode!=='base';
  if(r)showTrial(r,compare);
  drawCuts(f,trial,r);
  for(const k of ['creep','air'])el(k).setAttribute('points',s[k].pathU.map(pt).join(' '));
  el('creep').setAttribute('stroke',s.creep.state==='PASS'?'#008161':s.creep.state==='FAIL'?'#d82c40':'#aa6c0a');
  put('both',mode==='base'?'移除所选槽后的基线':
    '名义 '+(compare?r.nom.creep:f.creep).state+' / 最坏 '+(compare?r.min.creep:f.worst).state);
  for(const [key,m] of [['surface',s.creep],['gap',s.air]]){
    put(key+'State',m.state);el(key+'State').className=tone(m.state);
    put(key+'Range',range(m)+' mm');
    put(key+'Um','(['+(m.L??'—')+', '+(m.U??'—')+'] / '+(m.req??'—')+' µm)');
  }
  selection={finding:selected,mode};
  if(trial)selection.simulation={nominal:mode==='base'?0:r.w,sample:s,rule:data.rule};
}

const priority=['FAIL','UNMEASURED','PASS'];
const order=meta.findings.map((f,i)=>({f,i})).sort((a,b)=>priority.indexOf(a.f.state)-priority.indexOf(b.f.state));
const buttons=[];
function selectPair(i){
  selected=i;
  const f=meta.findings[i], canSlide=i===target;
  for(const {i:index} of order)buttons[index].setAttribute('aria-pressed',String(index===i));
  for(const id of ['simulate','widthBox','presets'])el(id).hidden=!canSlide;
  put('pair',pairName(f));put('sources','最近空气路径 · '+sources(f));
  const layer=meta.layers?.copper[f.layer];
  f.air.pair.forEach((net,j)=>{
    const rings=layer?.[net]??(canSlide?data.slot.copper[j]:[]);
    el(j?'right':'left').setAttribute('d',rings.map(path).join(''));
  });
  mode=f.worst.state==='FAIL'&&f.creep.state!=='FAIL'?'worst':'creep';
  draw();fit(f);
}
function filter(failOnly){
  el('all').setAttribute('aria-pressed',String(!failOnly));
  el('fails').setAttribute('aria-pressed',String(failOnly));
  for(const {f,i} of order)buttons[i].hidden=failOnly && f.state!=='FAIL';
  if(buttons[selected]?.hidden)selectPair(order[0].i);
}
for(const {f,i} of order){
  const button=element('button','','choice'), line=element('span','','row');
  line.append(element('strong',pairName(f)),element('span',f.state,'badge '+tone(f.state)));
  button.append(line,element('small',sources(f)),element('small','最坏裕量 '+mm(f.margin)+' mm'));
  button.setAttribute('aria-controls','detail');
  button.onclick=()=>selectPair(i);
  buttons[i]=button;el('pairList').append(button);
}
put('all','全部 '+order.length);put('fails','仅违例 '+(meta.violations??0));
el('fails').disabled=!meta.violations;
el('all').onclick=()=>filter(false);el('fails').onclick=()=>filter(true);
el('lab').hidden=!order.length;el('empty').hidden=!!data;
if(data){
  const {rule,slot}=data, kind=meta.simulation?.slot_id?'既有':'候选';
  put('nomMode',kind+'槽模拟');put('original','恢复'+kind+'宽度');
  put('rule','当前配置 · '+rule.pd+' 计槽门槛 '+mm(rule.x,2)+' mm · 工艺下限 '+mm(rule.min,2)+' mm');
  put('basis','沿面依据 '+rule.basis+' · '+kind+'宽度 '+mm(slot.width,2)+' mm');
  put('worstMode','模拟 · 最坏加工公差 w−'+mm(rule.tol,2));
  slider.value=String(num(slot.width));
  el('original').onclick=()=>{slider.value=String(slot.width);mode='nom';draw()};
  slider.oninput=()=>{if(mode!=='min')mode='nom';draw()};
  for(const b of ticks)b.onclick=()=>{slider.value=b.dataset.width;slider.oninput()};
}
for(const b of modes)b.onclick=()=>{mode=b.dataset.mode;draw()};
filter(false);
if(order.length)selectPair(target>=0?target:order[0].i);
el('export').onclick=()=>{
  const {layers,repair_lines,...summary}=meta;
  summary.units='um';
  summary.slots=slots.map(({id,width,minimum})=>({id,width,minimum}));
  summary.selection=selection;
  const blob=new Blob([JSON.stringify(summary,null,2)],{type:'application/json'});
  const url=URL.createObjectURL(blob), link=document.createElement('a');
  link.href=url;link.download='creepguard-evidence.json';
  document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
</script></body></html>"""
