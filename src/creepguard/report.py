"""Offline C08 report. Geometry is solved in mm before conversion to integer µm."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
from dataclasses import replace

from shapely import union_all

from .creep import SlotInput, measure_pair_both_distances
from .fab import FabProfile, evaluate_slot_effectiveness
from .log import Document
from .model import BoardIR
from .plan import (
    PairTarget, Slot, _existing_cuts, document_keep_outs, slot_refusal_codes,
)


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


def _metric(m, req, path):
    # Round interval ends outwards. Never decide compliance on rounded values.
    return {"pair": [m.net_a, m.net_b],
            "L": math.floor(m.lower_mm * 1000) if math.isfinite(m.lower_mm) else None,
            "U": math.ceil(m.upper_mm * 1000) if math.isfinite(m.upper_mm) else None,
            "pathU": _points(path), "req": _um(req.required_mm),
            "state": m.state if req.state == "RESOLVED" else "UNMEASURED"}


def build_slider_payload(board: BoardIR, target: PairTarget, slot: Slot, *,
                         board_sha256: str = "", fab: FabProfile = FabProfile(),
                         document: Document | None = None, other_slots=()) -> dict:
    """Vary one slot on a board *without* that slot. Keep all other cuts fixed."""
    req = target.thresholds
    x = req.x_groove.required_mm
    if not req.write_allowed or target.layer_id not in (1, 2):
        raise ValueError("unresolved slider target")
    a, b = (union_all([c.geom for c in board.copper
                       if c.net_name == net and c.layer_id == target.layer_id])
            for net in (target.net_a, target.net_b))
    existing = _existing_cuts(board, fab, document)
    protected = document_keep_outs(document) if document else ()
    other_slots = tuple(other_slots)
    tol = fab.slot_width_tol_mm
    for i, item in enumerate(other_slots):
        existing.append(SlotInput(f"fixed-{i}", item.axis, item.width_mm, True, tol))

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
            board, (*other_slots, trial), fab=fab, keep_outs=protected))
        cut = SlotInput("slider", trial.axis, width, True, tol)
        air, nominal, worst = measure([*existing, cut])
        rows.append({"w": w, "nom": sample(width, nominal, air, codes),
                     "min": sample(max(0, check.worst_width_mm), worst, air, codes)})
    rule = {"creep": _um(req.creepage.required_mm), "air": _um(req.clearance.required_mm),
            "x": _um(x), "tol": _um(tol), "min": _um(fab.min_slot_width_mm),
            "layer": target.layer_id, "basis": req.creepage.source_ref,
            "pd": req.x_groove.source_entries[0].row if req.x_groove.source_entries else ""}
    shape = {"axis": _points([slot.start, slot.end]), "width": _um(slot.width_mm),
             "copper": [_rings(a), _rings(b)]}
    digest = board_sha256 or hashlib.sha256(
        json.dumps([shape, rule, base, rows], sort_keys=True).encode()).hexdigest()
    return {"v": 1, "hash": digest, "slot": shape, "rule": rule, "base": base, "rows": rows}


def _embedded(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            .replace("<", r"\u003c").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029"))


def render_html_report(payload: dict | None, *, title: str = "PCB", status: str | None = None,
                       evidence_kind: str = "LOCAL_GEOMETRY", native_code: str | None = None,
                       findings=(), codes=(), fixed: int = 0, refused: int = 0,
                       elapsed_ms: int | None = None, board_sha256: str = "") -> str:
    """Return one self-contained page. Only JSON data blocks carry untrusted strings."""
    if native_code is None:
        from . import native

        native_code = "NOT_RUN" if native.find_lceda_pro() else native.CLI_NOT_INSTALLED
    if not findings and payload:
        base = payload["base"]
        findings = [dict(creep=base["creep"], worst=base["creep"], air=base["air"],
                         layer=payload["rule"]["layer"])]
    states = [f[k]["state"] for f in findings for k in ("air", "creep", "worst")]
    if status is None:
        status = ("FAIL" if "FAIL" in states else "PASS" if states and set(states) == {"PASS"}
                  else "UNMEASURED")
    margins = [m["L"] - m["req"] for f in findings for m in (f["air"], f["creep"], f["worst"])
               if m["L"] is not None and m["U"] is not None and m["req"] is not None]
    meta = dict(title=title, status=status, evidence=evidence_kind, native=native_code,
                findings=findings, codes=codes, fixed=fixed, refused=refused, elapsed=elapsed_ms,
                violations=sum(any(f[k]["state"] == "FAIL" for k in ("air", "creep", "worst"))
                               for f in findings) if findings else None,
                margin=min(margins, default=None),
                hash=board_sha256 or (payload or {}).get("hash", ""))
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
*{box-sizing:border-box}body{margin:0;background:#f0f3f5;color:#172b39;font:15px/1.55 system-ui,sans-serif;
font-variant-numeric:tabular-nums}main,header>div{max-width:1220px;margin:auto;padding:24px 4%}
header{background:#102631;color:white;border-bottom:4px solid #24c6ad}
.row,.bar,.layers{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.row{justify-content:space-between}
.brand{letter-spacing:.12em;font-weight:800;color:#82e3d5}h1,h2,p{margin:0}h1{font-size:24px;overflow-wrap:anywhere}
h2{font-size:19px}#status{font:800 clamp(27px,4vw,45px)/1.3 monospace;padding:2px 16px;border-radius:8px}
.pass{color:#00785c}.fail{color:#bf303b}.warn{color:#996008}#status.pass{background:#b1f5df}
#status.fail{background:#ffc4c1}#status.warn{background:#ffe3ac}#evidence,#native{font:600 13px monospace;
padding:6px 9px;border:1px solid #6f8d97;border-radius:5px;overflow-wrap:anywhere}#native{color:#ffdb95}
.stats{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:17px}
.stats div{background:#203b47;border-radius:6px;padding:10px 14px;color:#b8cdd6}
.stats b{display:block;color:white;font-size:21px}section{background:white;border:1px solid #d8e1e6;
border-radius:12px;padding:20px;margin-bottom:18px}#lab{display:grid;grid-template-columns:1fr 310px;
gap:18px;margin-top:15px}#lab[hidden],[hidden]{display:none}button,label,input{cursor:pointer;font:inherit}
button{background:white;color:#183746;border:1px solid #c4d1d6;border-radius:6px;padding:6px 12px}
button[aria-pressed=true]{background:#123f4b;color:white;border-color:#123f4b}
button:hover{border-color:#008771}input{accent-color:#008475}.layers,.hint,small{color:#506a78;font-size:13px}
#view{display:block;width:100%;height:350px;touch-action:none;cursor:grab;background-color:#f5f8fa;
background-image:radial-gradient(#ced9df 1px,transparent 1px);background-size:18px 18px;border-radius:8px;margin:9px 0}
#view:active{cursor:grabbing}svg path,svg polyline{vector-effect:non-scaling-stroke;stroke-linejoin:round}
#nom{stroke:#5b6478;stroke-width:2;fill:#dbe2eb99}#min{stroke:#b07211;stroke-width:2;stroke-dasharray:5 4;fill:#fff9ed}
#creep,#air{fill:none;stroke-width:4;stroke-linecap:round}#air{stroke:#176bce;stroke-width:2.5;stroke-dasharray:8 7}
#width{width:100%;margin:12px 0 0}output{font:bold 23px monospace}#alert{background:#fff3d9;padding:12px;
border-radius:6px;margin:14px 0;overflow-wrap:anywhere}#alert.ok{background:#e2f5f2}
#ticks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:5px;margin:6px 0 12px}
#ticks button{font-size:13px;padding:6px 2px}#ticks button:first-child{grid-column:1/-1}
#rule,#tickHint{margin-top:12px}#proof{margin-top:14px;border-top:1px solid #dae2e7;padding-top:10px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:8px;margin-top:8px}
.metric{background:#f5f8fa;border-radius:6px;padding:10px}.metric p{font:600 15px/1.8 monospace}
.metric small{display:block}#sources{color:#176bce}
#pair,#sources,#codes,#hash,#basis,td{overflow-wrap:anywhere}#codes{margin-top:8px;color:#8b4b00}
table{width:100%;border-collapse:collapse;margin:10px 0;text-align:left;font-size:14px}
td,th{padding:9px;border-bottom:1px solid #e3e9ed;min-width:130px}th{color:#506a78}
#trace td,#trace th{min-width:0;font-size:13px;vertical-align:top;padding:8px 6px}
#trace th{white-space:nowrap}#trace td[rowspan]{min-width:105px;background:#f5f8fa}
#trace td.ref{min-width:180px}#trace td.kind{white-space:nowrap}
#trace tr.group{border-top:2px solid #b7ccd4}#trace small{display:block;margin-top:4px}
@media(max-width:850px){#lab{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}
#view{height:270px}section{padding:14px}.bar{gap:6px}}
</style></head><body>
<header><div>
<div class="row"><div><div class="brand">CREEPGUARD / 当前板 · 几何评估</div><h1 id="title"></h1></div>
<strong id="status"></strong></div>
<div class="bar"><span id="evidence"></span><span id="native"></span>
<details><summary>证据等级说明</summary>
REAL_OPENSOURCE 已核验来源 · SYNTHETIC(E1/E2) 合成 · LOCAL_GEOMETRY 本地来源未核验</details></div>
<div class="stats"><div>违例数 · 网络对<b id="violations"></b></div>
<div>最坏裕量 · mm<b id="margin"></b></div><div>已修槽数<b id="fixed"></b></div>
<div>拒改数<b id="refused"></b></div><div>耗时 · ms<b id="elapsed"></b></div></div>
</div></header>
<main><noscript>请启用本地 JavaScript 查看报告。</noscript>
<section><div class="row"><h2>槽宽与公差</h2><strong id="pair"></strong></div>
<p>开槽可延长 Creepage 沿面爬电路径。Clearance 空中电气间隙仍沿直线跨槽，两项独立判定。</p>
<p id="empty" hidden>没有可复算的候选槽或回执槽。请检查下方规则与拒改原因。</p>
<div id="lab"><div style="min-width:0"><div class="bar" id="modes">
<button data-mode="base">不开槽基线</button><button data-mode="nom">候选最优槽</button>
<button data-mode="min" id="worstMode">最坏加工公差 w−0.20</button></div>
<svg xmlns="http://www.w3.org/2000/svg" id="view" role="img" aria-label="导体、槽与两条测量路径">
<g id="scene"><g id="copper"><path id="left" fill="#d19450" fill-rule="evenodd"/>
<path id="right" fill="#64a7ab" fill-rule="evenodd"/></g>
<g id="cuts"><path id="nom"/><path id="min"/></g><polyline id="creep"/><polyline id="air"/></g></svg>
<div class="layers"><label><input type="checkbox" checked data-id="copper">铜面</label>
<label><input type="checkbox" checked data-id="cuts">槽轮廓 · 实线名义 / 虚线最坏</label>
<label><input type="checkbox" checked data-id="creep">沿面</label>
<label style="color:#176bce"><input type="checkbox" checked data-id="air">空气</label>
<button id="reset">复位视图</button></div><small>滚轮缩放，拖动平移。模拟仅改变所选槽，其他槽保留。顶部为当前板结果。</small>
<div id="proof"><div class="row"><h2>路径证明</h2><strong id="sources"></strong></div>
<div class="metrics">
<div class="metric">Creepage · 沿面 <b id="surfaceState"></b><p id="surfaceRange"></p>
<small id="surfaceUm"></small><small id="both"></small></div>
<div class="metric">Clearance · 空气 <b id="gapState"></b><p id="gapRange"></p><small id="gapUm"></small></div>
</div><small>距离区间 [L, U] / 要求值</small></div></div>
<div><div class="row"><label for="width">名义槽宽</label><output id="value" for="width"></output></div>
<input type="range" id="width" min="600" max="2400" step="50" value="1200" list="marks" aria-describedby="tickHint">
<datalist id="marks"><option value="950"></option><option value="1000"></option>
<option value="1200"></option><option value="1500"></option><option value="1700"></option></datalist>
<div class="row hint"><span>0.60 mm</span><span>37 档 · 0.05 mm</span><span>2.40 mm</span></div>
<p class="hint" id="tickHint">默认工艺参考刻度 · 点击跳到对应槽宽</p>
<div id="ticks">
<button data-width="950">0.95 mm 不可制造</button>
<button data-width="1000">1.00 mm PD2下限</button><button data-width="1200">1.20 mm PD2+±0.2</button>
<button data-width="1500">1.50 mm PD3下限</button><button data-width="1700">1.70 mm PD3+±0.2</button>
</div>
<button id="original">恢复候选宽度</button>
<p class="hint" id="rule"></p><p id="alert" role="status"></p>
<small id="basis"></small></div></div></section>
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
function cell(tr,text,style='',span=1){
  const td=document.createElement('td');
  td.textContent=text??'—';td.className=style;td.rowSpan=span;tr.append(td);
  return td;
}
for(const id of ['title','status','evidence','violations','fixed','refused','elapsed'])put(id,meta[id]);
el('status').className=tone(meta.status);
put('native','原生 DRC · UNMEASURED / '+meta.native);
put('margin',mm(meta.margin));put('codes',meta.codes.join(' · '));put('hash','SHA-256  '+meta.hash);
for(const f of meta.findings){
  const tr=document.createElement('tr'), pair=f.air.pair.join(' ↔ ')+' / L'+f.layer;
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
el('lab').hidden=!data;el('empty').hidden=!!data;
if(data){
  const {slot,rule,rows,base}=data, slider=el('width'), svg=el('view');
  const num=n=>{if(!Number.isFinite(n))throw Error('invalid geometry');return n};
  const pt=([x,y])=>num(x)+','+num(-num(y));
  const path=points=>points.length?'M'+points.map(pt).join('L')+'Z':'';
  slot.copper.forEach((rings,i)=>el(i?'right':'left').setAttribute('d',rings.map(path).join('')));
  let mode='nom', drag=null;
  const crop=[...base.air.pathU,...base.creep.pathU,...slot.axis,...rows[rows.length-1].nom.outline];
  for(const r of rows)for(const s of [r.nom,r.min])for(const p of s.creep.pathU)crop.push(p);
  const xs=crop.map(p=>num(p[0])),ys=crop.map(p=>num(-p[1]));
  const extent=a=>a.reduce(([lo,hi],v)=>[Math.min(lo,v),Math.max(hi,v)],[Infinity,-Infinity]);
  const [x0,x1]=extent(xs),[y0,y1]=extent(ys),pad=Math.max(800,(x1-x0+y1-y0)*.09);
  const home=[x0-pad,y0-pad,x1-x0+2*pad,y1-y0+2*pad];
  let box=home;
  function view(b){svg.setAttribute('viewBox',b.map(num).join(' '));box=b}
  view(home);el('reset').onclick=()=>view(home);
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
  for(const c of document.querySelectorAll('[data-id]'))c.onchange=()=>{el(c.dataset.id).style.display=c.checked?'':'none'};
  put('pair',base.air.pair.join(' ↔ ')+' / L'+rule.layer);
  const selected=meta.findings.find(f=>f.layer===rule.layer && f.air.pair.every((net,i)=>net===base.air.pair[i]));
  put('sources','最近空气路径 · '+sources(selected));
  put('rule','当前配置 · '+rule.pd+' 计槽门槛 '+mm(rule.x,2)+' mm · 工艺下限 '+mm(rule.min,2)+' mm');
  put('basis','沿面依据 '+rule.basis+' · 候选宽度 '+mm(slot.width,2)+' mm');
  put('worstMode','最坏加工公差 w−'+mm(rule.tol,2));
  function draw(){
    const r=rows.find(row=>row.w===slider.valueAsNumber), s=mode==='base'?base:r[mode];
    for(const b of document.querySelectorAll('[data-mode]'))b.setAttribute('aria-pressed',String(mode===b.dataset.mode));
    for(const b of document.querySelectorAll('[data-width]'))b.setAttribute('aria-pressed',String(mode!=='base'&&Number(b.dataset.width)===r.w));
    for(const k of ['nom','min'])el(k).setAttribute('d',mode==='base'?'':path(r[k].outline));
    for(const k of ['creep','air'])el(k).setAttribute('points',s[k].pathU.map(pt).join(' '));
    el('creep').setAttribute('stroke',s.creep.state==='PASS'?'#008161':s.creep.state==='FAIL'?'#d82c40':'#aa6c0a');
    put('value',mm(r.w,2)+' mm');
    const codes=[...new Set([...r.nom.codes,...r.min.codes])];
    const msg=codes.includes('SLOT_UNMANUFACTURABLE')?'不可制造':
      codes.includes('TOLERANCE_MARGIN_WARNING')?'公差告警，最坏宽度低于计槽门槛':
      r.min.width>=rule.x?'最坏宽度达到计槽门槛':'低于计槽门槛';
    put('alert','最坏 '+mm(r.min.width,2)+' mm · '+msg+(codes.length?' · '+codes.join(' / '):''));
    el('alert').className=!codes.length&&r.min.width>=rule.x?'ok':'';
    put('both','名义 '+r.nom.creep.state+' / 最坏 '+r.min.creep.state);
    for(const [key,m] of [['surface',s.creep],['gap',s.air]]){
      put(key+'State',m.state);el(key+'State').className=tone(m.state);
      put(key+'Range',range(m)+' mm');
      put(key+'Um','(['+(m.L??'—')+', '+(m.U??'—')+'] / '+(m.req??'—')+' µm)');
    }
  }
  el('original').onclick=()=>{slider.value=String(num(slot.width));mode='nom';draw()};
  slider.oninput=()=>{if(mode==='base')mode='nom';draw()};
  for(const b of document.querySelectorAll('[data-width]'))b.onclick=()=>{slider.value=b.dataset.width;slider.oninput()};
  for(const b of document.querySelectorAll('[data-mode]'))b.onclick=()=>{mode=b.dataset.mode;draw()};
  el('original').click();
}
</script></body></html>"""
