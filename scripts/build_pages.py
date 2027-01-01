"""Build the offline MIT showcase from the checked-in synthetic fixtures only."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import secrets
import shutil
import sys
from contextlib import redirect_stdout
from html import escape
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from shapely.geometry import box

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC = ROOT / "benchmarks/synthetic"
GITHUB = "https://github.com/flankdensn-svg/creepguard"

sys.path.insert(0, str(ROOT / "src"))
try:
    from creepguard import cli, report, write
    from creepguard.air import Circle
    from creepguard.creep import SlotInput, measure_pair_both_distances
    from creepguard.domain import PairRule
    from creepguard.fab import FabProfile
    from creepguard.model import BoardIR, CopperFeature
    from creepguard.plan import PairTarget, Slot, analyze_slot_position_sensitivity, plan_fix
    from creepguard.remediation import format_remediation_lines
    from creepguard.rules import resolve_pair_thresholds, trace_pair_thresholds
finally:
    sys.path.pop(0)


def _fixture(name: str) -> Path:
    """Reject substituted boards before any copy or CLI write."""
    root = SYNTHETIC / name
    meta = json.loads((root / "BENCHMARK_META.json").read_bytes())
    marker = root / f"{name}.eprj3"
    project = json.loads(marker.read_bytes())
    board = root / "pcb/main.epcb2"
    if (meta["name"] != name or meta["evidence_level"] != "E1/E2 SYNTHETIC"
            or meta["counts_toward_goal4_real_isolated_eprj3"] is not False
            or project["evidence_kind"] != "SYNTHETIC(E1/E2)"
            or project["board_uuid"] != meta["board_uuid"]
            or marker.resolve() != marker or list(root.glob("*.eprj3")) != [marker]
            or board.resolve() != board or list(board.parent.glob("*.epcb2")) != [board]
            or hashlib.sha256(board.read_bytes()).hexdigest() != meta["board_sha256"]):
        raise ValueError(f"Unexpected synthetic input: {name}")
    return root


def _copy_relay(relay: Path, work: Path) -> Path:
    """Copy only the published fixture files, never adjacent exports or backups."""
    copy = work / relay.name
    for name in (f"{relay.name}.eprj3", "pcb/main.epcb2", "sch/main/1.esch2",
                 "creepguard.toml", "BENCHMARK_META.json"):
        source = relay / name
        if source.resolve() != source:
            raise ValueError(f"Unexpected link in synthetic fixture: {name}")
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy / name)
    return copy


def _run(*args, expected: int, required: str | None = None) -> dict:
    with redirect_stdout(io.StringIO()) as output:
        code = cli.main(list(map(str, args)))
    result = json.loads(output.getvalue())
    # A known failing pair takes precedence over an unmeasured domain in cli._state.
    known_failure = (required == "UNKNOWN_DOMAIN" and code == 1
                     and result["geometry"] == "FAIL" and "CREEPAGE_FAIL" in result["codes"])
    if (code != result["exit"] or (code != expected and not known_failure)
            or (required and required not in result["codes"])):
        raise RuntimeError(f"Unexpected {args[0]} result: {result}")
    return result


def _relay_token(size: int) -> str:
    # One reproducible FILL ID keeps the actual post-write PCB hash in the report.
    # Leave the private backup run ID random. Never patch the shared secrets module.
    if size == 8:
        return hashlib.sha256(b"CreepGuard/relay_220v_control/slot/0").hexdigest()[:16]
    return secrets.token_hex(size)


def _cli_report(work: Path, project: Path, *, receipt: Path | None = None,
                expected: int = 0, required: str | None = None) -> str:
    path = work / f"{project.name}.html"
    options = ["--receipt", receipt, "--slot-index", "0"] if receipt else []
    result = _run("report", project, *options, "--out", path, expected=expected, required=required)
    if receipt and (result["geometry"] != "PASS" or result["rows"] != 37):
        raise ValueError("Expected the repaired relay and its 37-width simulation")
    page = path.read_text(encoding="utf-8")
    head, tail = page.split('<script id="summary-data" type="application/json">')
    raw, rest = tail.split("</script>", 1)
    meta = json.loads(raw)
    if (meta["evidence"] != "SYNTHETIC(E1/E2)" or meta["native_summary"] is not None
            or meta["refused"] != int(bool(required))
            or (required and required not in {item["code"] for item in meta["remediation"]})):
        raise ValueError(f"Unexpected report evidence for {project.name}")

    # A published example has no meaningful machine timing or local client probe.
    meta.update(elapsed=None, native="NOT_RUN", native_badge="原生 DRC · UNMEASURED / NOT_RUN")
    # Keep public demos view-only. A visitor's copy can share the fixture UUID
    # while having different geometry (notably the relay before the cut).
    meta.pop("board_uuid", None)
    meta.pop("candidate_slots", None)
    local = str(project).replace("'", "''")

    def portable(command):
        return command.replace(local, f"benchmarks/synthetic/{project.name}").replace("\\", "/")

    for item in meta["remediation"]:
        item["recheck_cmd"] = portable(item["recheck_cmd"])
        item["steps"] = [portable(step) for step in item["steps"]]
    meta["repair_lines"] = [format_remediation_lines([item]) for item in meta["remediation"]]
    return (head + '<script id="summary-data" type="application/json">'
            + report._embedded(meta) + "</script>" + rest)


def _target(creepage: float, clearance: float, basis: str) -> PairTarget:
    pair = PairRule(a="net:HV", b="net:LV", insulation="REINFORCED", basis=basis,
                    source="scripts/build_pages.py", required_creepage_mm=creepage,
                    required_clearance_mm=clearance, clearance_basis=basis, spec_confirmed=True)
    standard = {"standard": "IEC 60664-1", "pollution_degree": "PD2"}
    return PairTarget("HV", "LV", resolve_pair_thresholds(pair, standard), layer_id=1)


def _tolerance_report() -> tuple[str, dict]:
    title = "解析公差塌缩演示：1.05 mm → 0.85 mm"
    board = BoardIR("analytic-pads", title, 0, 0, outline=box(-10, -10, 10, 10))
    for name, x in (("HV", -4.0), ("LV", 4.0)):
        circle = Circle((x, 0.0), 1.0)
        pad = CopperFeature(1, name, circle.axis.buffer(circle.radius_mm),
                            "EXPOSED", f"{name}.pad1", "PAD")
        pad.circle = circle
        board.copper.append(pad)
    target = _target(8.0, 4.0, "ANALYTICAL_TOLERANCE_BENCHMARK")
    slot = Slot((0.0, -2.50), (0.0, 2.50), 1.05)
    data = report.build_slider_payload(board, target, slot, fab=FabProfile())
    sample = next(row for row in data["rows"] if row["w"] == 1050)
    nominal, worst = sample["nom"]["creep"], sample["min"]["creep"]
    if not (data["rule"]["x"] == 1000 and data["rule"]["tol"] == 200
            and sample["min"]["width"] == 850
            and nominal["state"] == "PASS" and nominal["L"] >= 8000
            and worst["state"] == "FAIL" and worst["U"] <= 6050
            and "TOLERANCE_MARGIN_WARNING" in sample["min"]["codes"]
            and all(s["air"]["L"] == s["air"]["U"] == 6000
                    for row in data["rows"] for s in (row["nom"], row["min"]))):
        raise ValueError("The 1.05 mm tolerance benchmark no longer matches the exhibit")
    base = data["base"]
    finding = dict(layer=1, air=base["air"], creep=base["creep"], worst=base["creep"],
                   source_a="HV.pad1", source_b="LV.pad1", spec_confirmed=True,
                   thresholds=trace_pair_thresholds(target.thresholds))
    page = report.render_html_report(data, title=title, evidence_kind="SYNTHETIC(E1/E2)",
                                     native_code="NOT_RUN", findings=[finding])
    return page, sample


def _profile_comparison() -> list[dict]:
    """A separate pair of 1 mm square pads with 4.20 mm edge-to-edge clearance."""
    board = BoardIR("square-pads", "合成方焊盘", 0, 0, outline=box(-12, -15, 12, 15))
    for name, x in (("HV", -3.1), ("LV", 2.1)):
        board.copper.append(CopperFeature(1, name, box(x, -0.5, x + 1, 0.5), "EXPOSED", name, "PAD"))
    digest = hashlib.sha256(board.outline.wkb + b"".join(p.geom.wkb for p in board.copper)).hexdigest()
    target = _target(6.35, 3.80, "SYNTHETIC_PROFILE_COMPARISON")
    profiles = []
    for profile in ("max_margin", "balanced", "min_cut"):
        plan = plan_fix(board, target, board_sha256=digest, profile=profile)
        if not plan.writable() or not plan.alternatives:
            raise ValueError(f"Missing synthetic plan for {profile}")
        choice = plan.alternatives[0]
        stress = analyze_slot_position_sensitivity(board, target, plan.slots, offset_mm=0.20)
        if not stress["baseline_passed"] or len(stress["probes"]) != 4:
            raise ValueError(f"Incomplete synthetic stress test for {profile}")
        profiles.append(dict(profile=profile, total_length_mm=choice["total_length_mm"],
                             total_area_mm2=choice["total_area_mm2"],
                             min_worst_margin_mm=choice["min_worst_margin_mm"],
                             collapsed_directions=stress["collapsed_directions"]))
    return profiles


def _offset_data() -> dict:
    """Precompute exact solver states. Keep unrounded interval endpoints in µm for display."""
    left, right = Circle((-4, 0), 1), Circle((4, 0), 1)
    outline = box(-10, -10, 10, 10)
    req = _target(8.0, 4.0, "SYNTHETIC_AXIAL_OFFSET").thresholds
    slot = Slot((0, -2.40), (0, 2.40), 1.60)
    fab = FabProfile()

    def measure(offset_um, position_err_mm=0.0):
        off = offset_um / 1000
        shifted = Slot((0, slot.start[1] + off), (0, slot.end[1] + off), slot.width_mm)
        cut = SlotInput("slot", shifted.axis, shifted.width_mm, True,
                        width_tol_mm=fab.slot_width_tol_mm, position_err_mm=position_err_mm)
        return measure_pair_both_distances(
            left, right, outline, [cut], req.x_groove.required_mm,
            required_creepage_mm=req.creepage.required_mm, required_clearance_mm=req.clearance.required_mm,
            net_a="HV", net_b="LV")

    def path(m):
        return dict(L=m.lower_mm * 1000, U=m.upper_mm * 1000, state=m.state,
                    pathU=report._points(m.path_points_mm))

    rows = []
    for offset in range(-300, 301, 50):
        air, nominal, worst = measure(offset)
        if air.lower_mm != 6 or air.upper_mm != 6 or air.state != "PASS":
            raise ValueError("Offset must leave the 6 mm air clearance unchanged")
        rows.append(dict(offset_um=offset, nom=path(nominal), worst=path(worst)))
    error_um = 200
    air, _, core = measure(0, position_err_mm=error_um / 1000)
    width, tol = report._um(slot.width_mm), report._um(fab.slot_width_tol_mm)
    return dict(rows=rows, slot=dict(axis=report._points([slot.start, slot.end]), width=width, minimum=width - tol),
                rule=dict(pd="PD2", x=report._um(req.x_groove.required_mm), tol=tol,
                          creep=report._um(req.creepage.required_mm), air=report._um(req.clearance.required_mm)),
                air=report._metric(air, req.clearance, [air.point_a, air.point_b]),
                core=dict(path(core), position_err_um=error_um, width=width - tol - 2 * error_um),
                profiles=_profile_comparison())


def _script_hash(script: str) -> str:
    return base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")


def _offset_report() -> str:
    data = _offset_data()
    summary = dict(evidence="SYNTHETIC(E1/E2)", native="NOT_RUN", native_summary=None)
    table = []
    for p in data["profiles"]:
        collapsed = p["collapsed_directions"]
        table.append(f'<tr><th scope="row"><code>{p["profile"]}</code></th>'
                     f'<td>{p["total_length_mm"]:.6f}</td><td>{p["total_area_mm2"]:.6f}</td>'
                     f'<td>{p["min_worst_margin_mm"]:.6f}</td>'
                     f'<td>{len(collapsed)} / 4<small>{escape("、".join(collapsed))}</small></td></tr>')
    core = data["core"]
    return _OFFSET_PAGE.substitute(
        digest=_script_hash(_OFFSET_SCRIPT), script=_OFFSET_SCRIPT, summary=report._embedded(summary),
        data=report._embedded(data), table="\n".join(table), core_state=core["state"],
        core_low=f'{core["L"]/1000:.3f}', core_high=f'{core["U"]/1000:.3f}')


def _offline_page(page: str, title: str, hint: str) -> str:
    """Bind CSP to the unmodified report script instead of publishing a fixed nonce."""
    script = re.search(r'<script nonce="([0-9a-f]+)">(.*?)</script>', page, re.S)
    if not script or page.count("<script") != 3:
        raise ValueError("Unexpected report template")
    digest = _script_hash(script[2])
    page = page.replace(f"'nonce-{script[1]}'", f"'sha256-{digest}'")
    page = page.replace(f'<script nonce="{script[1]}">', "<script>")
    page = page.replace("<title>CreepGuard · PCB 隔离距离</title>",
                        f"<title>{escape(title)} · CreepGuard</title>")
    guide = ('<aside style="margin-bottom:16px;line-height:1.7">'
             '<a style="color:#006961;font-weight:700" href="../index.html">← 返回交互展台</a>'
             f'　{escape(hint)}</aside>')
    return page.replace("<main>", "<main>" + guide, 1)


def _midpoint_mm(metric: dict) -> str:
    return f'{(metric["L"] + metric["U"]) / 2000:.3f}'


def _index(sample: dict) -> str:
    # The only values copied from the external-project manifest are original file digests.
    manifest = json.loads((ROOT / "benchmarks/real_projects/MANIFEST.json").read_bytes())
    digests = {row["converted_project"]: row["original_sha256"]
               for row in manifest["goal4_real_isolated_eprj3"]}
    if not all(re.fullmatch("[a-f0-9]{64}", value) for value in digests.values()):
        raise ValueError("Invalid source SHA-256")
    nom = sample["nom"]["creep"]
    worst = sample["min"]["creep"]
    return _INDEX.substitute(
        github=GITHUB, xds=digests["XDS110_高速隔离版.eprj3"],
        bridge=digests["IPT60R028G7半桥模块.eprj3"], aux=digests["辅助电源.eprj3"],
        low=f'{nom["L"]/1000:.3f}', high=f'{nom["U"]/1000:.3f}',
        midpoint=_midpoint_mm(nom), collapsed=f'{worst["U"]/1000:.3f}',
        detour=" ".join(f"{x},{-y}" for x, y in nom["pathU"]),
        direct=" ".join(f"{x},{-y}" for x, y in worst["pathU"]),
    )


def build_site(out_dir: Path) -> None:
    """Build only the public artifacts, leaving other documentation untouched."""
    relay = _fixture("relay_220v_control")
    flyback = _fixture("acdc_flyback_psu")
    poe = _fixture("poe_bms_driver")
    with TemporaryDirectory(prefix="creepguard-pages-") as tmp:
        work = Path(tmp)
        copy = _copy_relay(relay, work)
        receipt = work / "receipt.json"
        with patch.object(write, "secrets", SimpleNamespace(token_hex=_relay_token)):
            _run("fix", copy, "--apply", "--receipt", receipt, expected=0)
        repaired = _cli_report(work, copy, receipt=receipt)
        refusal = _cli_report(work, flyback, expected=1, required="CLEARANCE_FAIL")
        unknown = _cli_report(work, poe, expected=2, required="UNKNOWN_DOMAIN")

    tolerance, sample = _tolerance_report()
    pages = {
        "relay_220v_after.html": _offline_page(
            repaired, "220 V 继电器 · 开槽后复验",
            "这是修复后的副本。点“不开槽基线”，再切换到“模拟 · 最坏加工公差”复核沿面距离。"),
        "acdc_flyback_refusal.html": _offline_page(
            refusal, "反激电源 · 空气间隙不足",
            "选择 PRI_RET ↔ SEC_RET，核对 CY1 两端的空气间隙和清单里的移件建议。"),
        "poe_bms_quick_audit.html": _offline_page(
            unknown, "PoE / BMS · 网络域待确认",
            "先在清单中定位 AUX_SENSE，再查看 0.95 mm 窄槽。未确认网络域前拒绝改板。"),
        "tolerance_collapse.html": _offline_page(
            tolerance, "解析公差塌缩演示：1.05 mm → 0.85 mm",
            "顶部 FAIL 是开槽前基线。拖动滑杆到 1.05 mm 或点“候选槽模拟”，"
            f'名义沿面区间中点为 {_midpoint_mm(sample["nom"]["creep"])} mm。'
            "再点“模拟 · 最坏加工公差”，槽宽降至 0.85 mm，低于 1.00 mm 计槽门槛。"),
        "offset_sensitivity.html": _offset_report(),
    }
    index = _index(sample)
    demo = out_dir / "demo"
    demo.mkdir(parents=True, exist_ok=True)
    for filename, page in pages.items():
        (demo / filename).write_bytes(page.encode("utf-8"))
    (out_dir / "index.html").write_bytes(index.encode("utf-8"))
    (out_dir / ".nojekyll").write_bytes(b"")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs")
    args = parser.parse_args()
    build_site(args.out)
    print(f"Built {args.out / 'index.html'} and 5 offline demos")


_OFFSET_SCRIPT = """
(() => {
    "use strict";
    const $ = id => document.getElementById(id);
    const data = JSON.parse($("slider-data").textContent);
    const slider = $("offset");
    const mm = value => (value / 1000).toFixed(3);
    function show(id, metric) {
        const badge = $(id + "-state");
        badge.textContent = badge.className = metric.state;
        $(id + "-value").textContent = "[" + mm(metric.L) + ", " + mm(metric.U) + "] mm";
        $(id + "-path").setAttribute("points", metric.pathU.map(p => p.join(",")).join(" "));
    }
    function update() {
        const offset = Math.round(Number(slider.value) * 1000);
        const row = data.rows.find(r => r.offset_um === offset);
        const label = (offset > 0 ? "+" : "") + (offset / 1000).toFixed(2) + " mm";
        $("reading").textContent = label;
        slider.setAttribute("aria-valuetext", label);
        const slot = data.slot;
        for (const [id, width] of [["nom-slot", slot.width], ["core-slot", slot.minimum]]) {
            const line = $(id);
            line.setAttribute("stroke-width", width);
            line.setAttribute("y1", slot.axis[0][1] + offset);
            line.setAttribute("y2", slot.axis[1][1] + offset);
        }
        show("nom", row.nom);
        show("worst", row.worst);
        show("air", data.air);
        $("verdict").textContent = row.worst.state === "PASS" ? "缩宽后仍满足 8.00 mm 要求。"
            : row.worst.state !== "FAIL" ? "区间跨越门槛，暂不能判定。"
            : row.nom.state === "PASS" ? "名义槽宽通过，缩宽后爬电距离不足。" : "名义槽宽下爬电距离也不足。";
        $("verdict").className = row.worst.state;
    }
    slider.addEventListener("input", update);
    for (const button of document.querySelectorAll("[data-offset]")) {
        button.addEventListener("click", () => { slider.value = button.dataset.offset; update(); });
    }
    update();
})();
"""


_OFFSET_PAGE = Template("""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-$digest'; base-uri 'none'; form-action 'none'">
<title>槽位偏移敏感性 · CreepGuard</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f2f7f7;color:#10343a;font:16px/1.6 system-ui,"Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums}main{width:min(1080px,92%);margin:0 auto 40px}nav,.row{display:flex;align-items:center;
justify-content:space-between;flex-wrap:wrap;gap:8px}nav{padding:20px 0;border-bottom:1px solid #c3dada}
a{color:#006962;font-weight:700;text-underline-offset:4px}.badge{color:#006357;background:#daf3eb;font:700 14px monospace;
padding:6px 10px;border-radius:6px}h1{font-size:clamp(26px,3.6vw,42px);line-height:1.3;letter-spacing:-.03em;margin:24px 0 8px}
p,figure,h2{margin:0}p,small{color:#426168}h2{font-size:21px;line-height:1.4}strong,output{color:#006962}
.lab{display:grid;grid-template-columns:1.15fr 1fr;gap:20px;margin:22px 0}
figure,.panel,aside{border-radius:14px;overflow:hidden}figure{background:#092f36;color:white;display:flex;flex-direction:column}
svg{display:block;width:100%;flex:1;background-image:linear-gradient(#91d0ce12 1px,transparent 1px),
linear-gradient(90deg,#91d0ce12 1px,transparent 1px);background-size:22px 22px}
figcaption{padding:15px 20px;background:#07282e;color:#e4f5f4;font-size:14px}
figcaption .row{justify-content:flex-start;gap:8px 20px}figcaption small{color:#c5dedd;font-size:13px}
.key:before{content:"";display:inline-block;width:21px;border-top:3px solid #f9cd70;vertical-align:middle;margin-right:7px}
.worst:before{border-color:#6affe0}.air:before{border-color:#78bdff;border-top-style:dashed}
.panel{background:white;border:1px solid #c9dddd;padding:22px}label{font-weight:700;font-size:18px}output{font:bold 25px Consolas,monospace}
input{display:block;width:100%;margin:15px 0 5px;accent-color:#007668;cursor:pointer;height:23px}
.ticks{font:14px Consolas,monospace;color:#426168}button{font:inherit;font-weight:600;font-size:15px;
color:#005b55;background:#ecf7f5;cursor:pointer;border:1px solid #afd5ce;padding:7px 9px;border-radius:7px;flex:1}
button:hover{background:#d5f3ed}button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid #d87f16;outline-offset:4px}
.presets{margin:14px 0 18px}.metrics>div{display:grid;grid-template-columns:1fr auto;align-items:center;gap:4px 10px;
border-top:1px solid #d6e5e5;padding:10px 0;font-size:14px}.metrics b{grid-column:1;font:700 clamp(16px,2vw,22px) Consolas,monospace}
.metrics span{grid-row:1/3;grid-column:2;font:700 16px Consolas,monospace;padding:6px 10px;border-radius:6px}
.PASS{color:#00604a;background:#daf6eb}.FAIL{color:#a1252b;background:#ffe7e2}.UNMEASURED{color:#854a04;background:#fff1d3}
#verdict{font-size:15px;font-weight:650;padding:9px 12px;border-radius:7px}aside{padding:18px 22px;background:#e1f1ef}
aside b{padding:3px 8px;border-radius:5px}aside p,section p{margin-top:6px;font-size:15px}
.comparison{margin-top:20px}.scroll{overflow-x:auto;margin:16px 0}table{width:100%;border-collapse:collapse;text-align:right;white-space:nowrap}
th,td{padding:10px 14px}th:first-child{text-align:left}thead{background:#103e45;color:white;font-size:14px}
tbody tr{border-bottom:1px solid #d8e4e4}td small{display:block}code{font-family:Consolas,monospace}
@media(max-width:840px){.lab{grid-template-columns:1fr;gap:12px}svg{flex:auto;max-height:355px}.panel,aside{padding:16px}}
@media(max-width:480px){nav,.badge,button{font-size:13px}figcaption .row{gap:10px}figcaption{padding:12px;font-size:13px}
.metrics span{padding:5px;font-size:14px}output{font-size:21px}h2{font-size:18px}th,td{padding:9px}}
</style>
</head>
<body>
<main>
  <nav><a href="../index.html">← 返回交互展台</a><span class="badge">SYNTHETIC(E1/E2)</span></nav>
  <h1>隔离槽偏移 0.20 mm，还能通过吗？</h1>
  <p>拖动滑杆，让槽沿长轴移动。观察哪一端先出现更短的沿面路径。PD2 计槽门槛 X = 1.00 mm，要求爬电 ≥ 8.00 mm、空气间隙 ≥ 4.00 mm。</p>
  <div class="lab">
    <figure>
      <svg viewBox="-6000 -4000 12000 8000" role="img" aria-labelledby="drawing">
        <title id="drawing">圆焊盘间的最短路径。槽沿纵轴移动，空气间隙保持不变。</title>
        <g transform="scale(1,-1)">
          <path d="M-5400 0H5400 M0 -3650V3650" stroke="#689299" stroke-width="16" stroke-dasharray="60 90"/>
          <g fill="#ffc759"><circle cx="-4000" cy="0" r="1000"/><circle cx="4000" cy="0" r="1000"/></g>
          <g stroke-linecap="round">
            <line id="nom-slot" x1="0" x2="0" stroke="#adc9ce"/>
            <line id="core-slot" x1="0" x2="0" stroke="#031c22"/>
          </g>
          <g fill="none" stroke-width="66" stroke-linejoin="round" stroke-linecap="round">
            <polyline id="air-path" stroke="#78bdff" stroke-dasharray="165 150"/>
            <polyline id="nom-path" stroke="#f9cd70"/>
            <polyline id="worst-path" stroke="#6affe0"/>
          </g>
        </g>
        <g font-size="430" font-weight="700" text-anchor="middle" fill="#082e32">
          <text x="-4000" y="150">HV</text><text x="4000" y="150">LV</text>
        </g>
        <path d="M-5300 3150v200m0 -100h1000m0 -100v200M5100 -2150v-1000l-160 200m160 -200 160 200" stroke="#bedbdc" stroke-width="32" fill="none"/>
        <g fill="#bedbdc" font-size="320"><text x="-5200" y="3020">1 mm</text><text x="4420" y="-2630">+Y</text></g>
      </svg>
      <figcaption>
        <div class="row"><span class="key">名义爬电</span><span class="key worst">最坏槽宽爬电</span><span class="key air">空气间隙</span></div>
        <small>圆焊盘半径 1.00 mm，中心距 8.00 mm。浅色轮廓为名义槽宽，深色为缩宽后的槽。正偏移向上。</small>
      </figcaption>
    </figure>
    <section class="panel" aria-label="轴向偏移试验">
      <div class="row"><label for="offset">轴向偏移</label><output id="reading" for="offset"></output></div>
      <input type="range" id="offset" min="-0.30" max="0.30" step="0.05" value="0" aria-describedby="ticks">
      <div id="ticks" class="row ticks"><span>−0.30</span><span>0.00</span><span>+0.30 mm</span></div>
      <div class="row presets"><button data-offset="-0.20">−0.20 mm</button><button data-offset="0">回到中心</button><button data-offset="0.20">+0.20 mm</button></div>
      <div class="metrics" aria-live="polite" aria-atomic="true">
        <div>名义槽宽 1.60 mm · 爬电<b id="nom-value"></b><span id="nom-state"></span></div>
        <div>最坏槽宽 1.40 mm · 爬电<b id="worst-value"></b><span id="worst-state"></span></div>
        <div>空气间隙<b id="air-value"></b><span id="air-state"></span></div>
        <p id="verdict"></p>
      </div>
      <p>13 档均由求解器预计算。区间端点四舍五入到 0.001 mm，判定使用未舍入值。</p>
    </section>
  </div>
  <aside>
    <div class="row"><h2>连续位置误差 · 保守核心</h2><b class="$core_state">[$core_low, $core_high] mm $core_state</b></div>
    <p>固定在中心，另设 <code>position_err_mm = 0.20</code>。对 1.40 mm 槽沿边界向内收缩 0.20 mm，得到所有允许位置都覆盖的 1.00 mm 核心。这个保守下界独立于滑杆，不能把它当作某次实际偏移的测量值。</p>
  </aside>
  <section class="panel comparison">
    <h2>换一对方焊盘，比较三种开槽策略</h2>
    <p>独立合成例 · 两个 1 mm 方焊盘净距 4.20 mm，爬电要求 6.35 mm，空气要求 3.80 mm。三项首选方案在原位均通过。比较含圆头的总长、面积和最小裕量，再对整组槽分别平移 0.20 mm。</p>
    <div class="scroll" tabindex="0" role="region" aria-label="三种策略的计算结果">
      <table>
        <thead><tr><th scope="col">策略</th><th scope="col">总长 / mm</th><th scope="col">面积 / mm²</th><th scope="col">最小裕量 / mm</th><th scope="col">失效方向数</th></tr></thead>
        <tbody>$table</tbody>
      </table>
    </div>
    <p><strong>判读边界</strong>　滑杆仅扫轴向。<code>--offset-stress</code> 分别测试轴向和法向的正、负偏移。离散四向压测不等同于连续全方向最坏证明。<code>min_cut</code> / <code>balanced</code> 减少切削量不代表机械刚度认证。</p>
    <p>仅供合成几何演示。未运行原生 DRC，无实物 E4 验证，不构成 IEC 安规认证。</p>
  </section>
</main>
<script id="summary-data" type="application/json">$summary</script>
<script id="slider-data" type="application/json">$data</script>
<script>$script</script>
</body>
</html>
""")


_INDEX = Template("""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>CreepGuard · PCB 隔离槽交互展台</title>
<style>
:root{--ink:#0b3036;--dim:#426168;--line:#cfdfdf;--teal:#006d66;--mint:#64f0c9;--deep:#072c32}
*{box-sizing:border-box}body{margin:0;background:#f2f7f7;color:var(--ink);font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
h1,h2,h3,p,figure,pre{margin:0}a{color:var(--teal);text-underline-offset:.23em}
a:focus-visible,summary:focus-visible{outline:3px solid #e88c24;outline-offset:5px}
code,pre,.mono{font-family:ui-monospace,Consolas,"Liberation Mono",monospace}
.wrap{width:min(1160px,91%);margin:auto}.flex,nav,.head,.legend{display:flex;align-items:center;justify-content:space-between;gap:16px}
.mast{color:#f5fffc;background:radial-gradient(ellipse at 80% 65%,#104e52,transparent 57%),linear-gradient(115deg,#06232c,#072e35)}
.mast a,footer a{color:inherit;text-decoration:none}nav{min-height:76px;border-bottom:1px solid #ffffff24}
.brand{display:flex;align-items:center;gap:10px;font-size:22px;font-weight:760;letter-spacing:-.03em}
.links,.actions{display:flex;align-items:center;gap:26px;flex-wrap:wrap}.links{color:#daeae9;font-size:15px}
.links a:hover,.more:hover,footer a:hover{color:var(--mint);text-decoration:underline}
.hero{display:grid;grid-template-columns:1fr 1.08fr;align-items:center;gap:5%;padding:48px 0 52px}
.event{color:var(--mint);font-weight:650;font-size:14px;letter-spacing:.035em}
.event:before{display:inline-block;content:"";width:28px;height:2px;vertical-align:middle;background:currentColor;margin-right:10px}
h1{font-size:clamp(38px,4vw,58px);line-height:1.2;letter-spacing:-.025em;margin:14px 0 18px}
h1 span{color:var(--mint)}.intro{color:#d1e5e4;max-width:32em;font-size:17px}
.actions{margin-top:26px;font-size:15px;font-weight:700}.actions .primary{padding:11px 20px;background:var(--mint);
color:#073132;border-radius:8px;display:flex;gap:24px;align-items:center}.primary:hover{background:#a5ffe5}
.instrument{border:1px solid #8dd8cf57;border-radius:18px;background:#092e36;overflow:hidden;
box-shadow:0 22px 48px #02131626}.instrument svg{display:block;width:100%;
background-image:linear-gradient(#8cd3d010 1px,transparent 1px),linear-gradient(90deg,#8cd3d010 1px,transparent 1px);
background-size:22px 22px}.instrument text{font-family:ui-monospace,Consolas,monospace}
.legend{border-top:1px solid #ffffff25;padding:16px 0;background:#092830;gap:0}
.reading{flex:1;padding:0 5%;font-size:14px;color:#c8dcde}.reading+.reading{border-left:1px solid #ffffff35}
.reading b{font:700 clamp(19px,1.8vw,25px)/1.45 Consolas,monospace;display:block;color:var(--mint)}
.reading:last-child b{color:#ffac94}.reading span{display:inline-block;width:23px;border-top:3px solid var(--mint);
vertical-align:middle;margin-right:8px}.reading:last-child span{border-top:3px dashed #ffac94}
.reading small{font-size:.65em}.caption{font-size:13px;color:#c4deda;text-align:center;margin-top:10px}
main{padding:36px 0 52px}section+section{margin-top:46px}.head{margin-bottom:18px;flex-wrap:wrap;gap:4px 12px}
h2{font-size:clamp(24px,2.3vw,30px);letter-spacing:-.025em;line-height:1.4}
.head p,.muted{color:var(--dim);font-size:14px}.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:14px}
.capabilities{margin-top:16px;padding:14px 20px;font-size:15px}.capabilities p+p{margin-top:6px}
.card,.panel{background:white;border:1px solid var(--line);border-radius:14px}
.card{color:inherit;text-decoration:none;padding:21px;display:flex;flex-direction:column;align-items:flex-start;
transition:transform .15s,border-color .15s,box-shadow .15s}
.card:hover,.card:focus-visible{border-color:#168e85;box-shadow:0 7px 20px #043d4312;transform:translateY(-3px)}
.card .flex{width:100%;font-size:14px;font-weight:700;color:var(--teal)}
.arrow{display:grid;place-items:center;width:30px;height:30px;border-radius:50%;background:#e7f3f2;font-size:19px}
h3{font-size:21px;line-height:1.45}.card h3{margin:14px 0 8px}.card p{font-size:15px;color:var(--dim);margin-bottom:22px}
.tag{margin-top:auto;font:700 13px/1.4 Consolas,monospace;background:#def6ed;color:#05604f;border-radius:5px;padding:4px 8px}
.stop{background:#ffebe3;color:#9c381c}.blocked{background:#fff0cf;color:#804b00}
.featured{border-color:#168e85;background:linear-gradient(145deg,#d7f9f0,#f5fffd)}
.featured .arrow,.featured .tag{background:#006d66;color:white}.featured p{color:#153f40}
.panel{overflow:hidden}table{border-collapse:collapse;width:100%;text-align:left;font-size:15px;table-layout:fixed}
th,td{vertical-align:top;padding:18px 22px}thead{background:#103e45;color:white}
thead th{padding-block:12px}thead th:first-child{width:26%}thead th:nth-child(2){width:19%}
tbody tr+tr{border-top:1px solid var(--line)}tbody th small{display:block;color:var(--dim);font-weight:400}
td p+p{margin-top:8px}td code{font-size:14px;color:#0b5153;font-weight:650}summary{cursor:pointer;color:var(--teal)}
details{font-size:14px;font-weight:400;margin-top:6px}details code{display:block;font-size:13px;user-select:all}
.note{background:#e3f1f0;padding:15px 22px;font-size:15px;border-top:1px solid var(--line)}
.source{margin:12px 2px 0;color:var(--dim);font-size:14px}.source code{font-size:13px}
.bottom{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(0,1fr);gap:24px;align-items:start}
.shell{background:#092e36;color:#e9fffa;border-radius:13px;padding:20px 22px}
pre{font-size:14px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6}pre span{color:#84e2cc}
.bottom .muted{margin-top:12px}.limits{padding:22px 24px;border-top:4px solid var(--teal);font-size:15px}
.limits h3{margin-bottom:12px}.limits p+p{border-top:1px solid var(--line);margin-top:12px;padding-top:12px}
.limits strong{display:block;color:var(--teal)}footer{background:var(--deep);color:#d1e8e6;font-size:14px;padding:22px 0}
@media(max-width:1150px){.cards{grid-template-columns:repeat(2,1fr)}.card:last-child{grid-column:1/-1}}
@media(max-width:1050px){.reading{padding:0 3.5%}.hero{gap:3%}
.intro{font-size:16px}th,td{padding:14px}.bottom{grid-template-columns:1.4fr 1fr}}
@media(max-width:820px){.hero,.bottom{grid-template-columns:minmax(0,1fr);gap:28px}.hero{padding:32px 0}
.intro{max-width:none}.instrument{max-width:560px;margin:auto}.reading{padding:0 5%}.reading b{font-size:23px}
nav{padding:16px 0;flex-wrap:wrap;gap:12px}.links{gap:8px 18px;font-size:14px}
table,tbody,tbody th,td{display:block}thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
tbody tr{display:block;padding:17px}tbody th,td{padding:0}td{margin-top:10px}
td:first-of-type:before{content:"checkDetailed　";color:var(--dim)}.note{padding:16px}}
@media(max-width:540px){.wrap{width:90%}.cards{grid-template-columns:1fr;gap:12px}.card{padding:18px}
.card h3{margin:6px 0}.card p{margin-bottom:14px}.actions{gap:18px}
.actions .primary{gap:12px;padding:10px 15px}.reading{font-size:12px;padding:0 4%}
.reading b{font-size:clamp(15px,4.5vw,21px)}.reading span{width:15px;margin-right:5px}
.head p{font-size:13px}section+section{margin-top:34px}.shell{padding:16px}footer .flex{flex-wrap:wrap;gap:6px}}
@media(prefers-reduced-motion:reduce){.card{transition:none}.card:hover,.card:focus-visible{transform:none}}
</style>
</head>
<body>
<header class="mast">
<div class="wrap">
  <nav aria-label="项目导航">
    <div class="brand">
      <svg viewBox="0 0 40 40" width="38" height="38" aria-hidden="true" fill="none" stroke="#64f0c9" stroke-width="3">
        <rect x="2" y="2" width="36" height="36" rx="10" stroke-width="2"/>
        <path d="M10 23 17 12Q20 8 23 12L30 23M20 18V30" stroke-linecap="round"/>
        <circle cx="10" cy="24" r="3" fill="#092e36"/><circle cx="30" cy="24" r="3" fill="#092e36"/>
      </svg>CreepGuard
    </div>
    <div class="links">
      <a href="$github">GitHub 仓库 ↗</a>
      <a href="$github/blob/main/ACCEPTANCE.md">验收记录</a>
      <a href="$github/blob/main/docs/DEMO_SCRIPT.md">三分钟演示</a>
      <a href="$github/blob/main/COMMUNITY.md">社区实测台账</a>
    </div>
  </nav>
  <div class="hero">
    <div>
      <p class="event">#嘉立创EDA AI生态热身赛</p>
      <h1>隔离槽缩窄后，<br><span>爬电距离还够吗？</span></h1>
      <p class="intro">配置了对应规则时，原生 DRC 告诉你路径不够长。CreepGuard 进一步判断能不能开槽、开在哪、加工缩宽到 <b>w − 0.20 mm</b> 后路径会不会塌缩，以及什么时候该拒改。</p>
      <div class="actions">
        <a class="primary" href="demo/tolerance_collapse.html">打开公差演示 <span aria-hidden="true">→</span></a>
        <a class="more" href="#reproduce">60 秒复现 ↓</a>
      </div>
    </div>
    <figure>
      <div class="instrument">
        <svg viewBox="0 0 540 264" role="img" aria-labelledby="plot-title">
          <title id="plot-title">解析圆焊盘的沿面路径。名义槽宽时实线绕槽，最坏槽宽时虚线直接跨槽。</title>
          <g fill="#c5e4e3" font-size="15"><text x="21" y="30">L1 / HV ↔ LV</text>
            <text x="519" y="30" text-anchor="end">PD2 · X = 1.00 mm</text></g>
          <g transform="translate(270 132) scale(.035)">
            <path d="M-7600 0H7600M0 -3600V3600" stroke="#95d9ce" stroke-width="18" stroke-dasharray="90 120" opacity=".55"/>
            <rect x="-525" y="-3025" width="1050" height="6050" rx="525" fill="#174b54" stroke="#caedeb" stroke-width="40"/>
            <rect x="-425" y="-2925" width="850" height="5850" rx="425" fill="#021c25" stroke="#ffac94" stroke-width="28" stroke-dasharray="120 100"/>
            <circle cx="-4000" r="1000" fill="#f4bd77" stroke="#ffdbab" stroke-width="54"/>
            <circle cx="4000" r="1000" fill="#82ced2" stroke="#b6f5ee" stroke-width="54"/>
            <g stroke-linecap="round" stroke-linejoin="round" fill="none">
              <polyline points="$detour" stroke="#64f0c9" stroke-width="117"/>
              <polyline points="$direct" stroke="#ffac94" stroke-dasharray="215 190" stroke-width="88"/>
            </g>
          </g>
          <g fill="#092e36" font-size="19" font-weight="700" text-anchor="middle"><text x="130" y="138">HV</text><text x="410" y="138">LV</text></g>
          <g fill="#c5e4e3" font-size="15"><path d="M289 74h35l16-16h63" stroke="#95d9ce" fill="none"/>
            <circle cx="289" cy="74" r="3"/><text x="345" y="78">1.05 mm</text></g>
        </svg>
        <div class="legend">
          <div class="reading"><span></span>名义槽宽 1.05 mm<b>$midpoint <small>mm PASS</small></b></div>
          <div class="reading"><span></span>最坏槽宽 0.85 mm<b>$collapsed <small>mm FAIL</small></b></div>
        </div>
      </div>
      <figcaption class="caption">解析圆焊盘 · 名义值取区间 [$low, $high] mm 的中点，判定使用区间下界。</figcaption>
    </figure>
  </div>
</div>
</header>
<main class="wrap">
  <section aria-labelledby="demos">
    <div class="head"><h2 id="demos">免安装交互展台</h2><p>MIT 合成数据 · SYNTHETIC(E1/E2) · 五个演示均可离线打开</p></div>
    <div class="cards">
      <a class="card featured" href="demo/tolerance_collapse.html">
        <div class="flex">01　解析圆焊盘<span class="arrow" aria-hidden="true">→</span></div>
        <h3>公差塌缩</h3>
        <p>拖动滑杆到 <b>1.05 mm</b>，亲眼看 <b>$midpoint mm PASS</b> 在最坏缩宽 <b>0.85 mm</b> 下瞬间塌缩回 <b>$collapsed mm FAIL</b>。</p>
        <span class="tag">PASS → FAIL</span>
      </a>
      <a class="card" href="demo/relay_220v_after.html">
        <div class="flex">02　220 V 继电器<span class="arrow" aria-hidden="true">→</span></div>
        <h3>开槽后复验</h3>
        <p>切换不开槽基线和最坏公差，查看 1.20 mm 的槽如何延长沿面路径。修复副本的 12 对网络全部通过。</p>
        <span class="tag">PASS · 37 档</span>
      </a>
      <a class="card" href="demo/acdc_flyback_refusal.html">
        <div class="flex">03　AC-DC 反激电源<span class="arrow" aria-hidden="true">→</span></div>
        <h3>空气间隙不足</h3>
        <p>CY1 两端仅隔 3.000 mm，低于 4.000 mm 要求。查看为什么拒绝开槽，以及清单建议往哪移、移多远。</p>
        <span class="tag stop">CLEARANCE_FAIL</span>
      </a>
      <a class="card" href="demo/poe_bms_quick_audit.html">
        <div class="flex">04　PoE / BMS 驱动<span class="arrow" aria-hidden="true">→</span></div>
        <h3>网络域待确认</h3>
        <p>AUX_SENSE 尚未归类，已有网络对沿面也不足。工具拒绝写回，列出只读快检命令和待确认的配置。</p>
        <span class="tag blocked">UNKNOWN_DOMAIN</span>
      </a>
      <a class="card featured" href="demo/offset_sensitivity.html">
        <div class="flex">05　槽位偏移<span class="arrow" aria-hidden="true">→</span></div>
        <h3>偏移敏感性</h3>
        <p>从中心移到 <b>±0.20 mm</b>，最坏槽宽下的沿面下界从 8.180 降至 7.932 mm。再看三种策略各有几个失效方向。</p>
        <span class="tag">13 档 · PASS → FAIL</span>
      </a>
    </div>
    <div class="panel capabilities">
      <p><b>准备工程</b>　<code>creepguard init</code> 识别 NSM2015（ISOLATED_SENSOR），生成待签核草稿。<code>creepguard prepare</code> 检查板框与覆铜缓存。</p>
      <p><b>复核方案</b>　嘉立创 EDA 专业版 <code>.eext</code> 只读伴生面板可切换策略、查看偏移预警并定位路径与缺失覆铜。<code>verify --fab</code> 从制造文件反查槽形。</p>
    </div>
  </section>
  <section aria-labelledby="evidence">
    <div class="head"><h2 id="evidence">真实隔离工程 · 软件 E3</h2><p>3 块 GPL-3.0 工程的既有记录 · JLCEDA Pro V4.1.148</p></div>
    <div class="panel">
      <table aria-label="三块真实工程的原生检查与软件验证摘要">
        <thead><tr><th scope="col">工程 / 上游原件</th><th scope="col">原生 checkDetailed</th><th scope="col">几何验证与拒改依据</th></tr></thead>
        <tbody>
          <tr>
            <th scope="row">XDS110_高速隔离版.eprj3
              <details><summary>原件 SHA-256</summary><code>$xds</code></details></th>
            <td><span class="tag">passed/0</span><p>重开前后零回归</p></td>
            <td><p><b>Case A · 局部网络对</b>　自动开槽 1.600 mm。L1 名义爬电 6.382 → 8.312~8.319 mm，最坏 8.175~8.179 mm，均为 <b>PASS</b>。</p>
              <p>精确测地线搜索加速后，<code>max_margin</code> 用时 193.87 s → 27.06 s（<b>7.16×</b>）。<code>balanced</code> 保持最小裕量，槽长 -11.53%，面积 -11.65%。</p>
              <p><code>axial+ 0.20 mm</code> 时最坏爬电降至 [7.931, 7.935] mm，<b>FAIL</b>。离散四向压测不等同于连续全方向最坏证明。<code>min_cut</code> / <code>balanced</code> 不代表机械刚度认证。</p>
              <p><code>format.validate 323→323 delta=0</code>，重开保留 <code>layer12Count=1</code>，checkDetailed 零回归。GKO <code>da2a000e...</code> 精确验槽，字节级回滚 <code>EXACT_MATCH=True</code>。</p>
              <p><b>Case B · 全隔离带</b>　5V ↔ AGND 空气间隙 0.940 mm，<code>CLEARANCE_FAIL</code>，拒绝改板。</p></td>
          </tr>
          <tr>
            <th scope="row">IPT60R028G7半桥模块.eprj3
              <details><summary>原件 SHA-256</summary><code>$bridge</code></details></th>
            <td><span class="tag stop">failed/39</span></td>
            <td><code>MISSING_POURED_CACHE</code>　覆铜 <b>e485 L2 AGND</b> 缺少缓存，拒改并保留原件。另在副本重建覆铜，缓存覆盖 16/17 → 17/17。</td>
          </tr>
          <tr>
            <th scope="row">辅助电源.eprj3<small>50W功率平板变压器</small>
              <details><summary>原件 SHA-256</summary><code>$aux</code></details></th>
            <td><span class="tag stop">failed/38</span></td>
            <td><code>MISSING_OUTLINE</code> + <code>MISSING_POURED_CACHE</code>　24 段板框中有 4 个异常端点，覆铜 <b>e578 L2 +12V</b> 缺少缓存，拒改并保留原件。</td>
          </tr>
        </tbody>
      </table>
      <p class="note">三板原生爬电规则数均为 <code>RULE.CREEPAGE=0</code>，因此 <b>NATIVE_RULES_NOT_COMPARABLE</b>。原生 DRC 的结果不能证明同规爬电检查通过。</p>
    </div>
    <p class="source">上游 <a href="https://github.com/Epiphany-Leave/Switching-power-experimental-platform/tree/1e0df006834c15b9d7408d29e9a520b8d47c0362">Epiphany-Leave/Switching-power-experimental-platform</a>
      · commit <code>1e0df006834c15b9d7408d29e9a520b8d47c0362</code> · GPL-3.0。<br>
      SHA-256 对应转存前的上游原件。本 MIT 仓库不含这三块板的原件、转存工程、Gerber 或铜皮几何报告。</p>
  </section>
  <section class="bottom" id="reproduce" aria-labelledby="commands">
    <div>
      <div class="head"><h2 id="commands">60 秒复现入口</h2><p>PowerShell · 仓库根目录</p></div>
      <pre class="shell"><code><span># 已有 Python 3.11+、Shapely 2+ 与 NetworkX 3+</span>
$$env:PYTHONPATH = (Resolve-Path src).Path

<span># 只读快检，无需编写 TOML</span>
python -m creepguard.cli inspect benchmarks/synthetic/relay_220v_control --pair AC_L GND --pd PD2 --format text

<span># 离线验收</span>
python benchmarks/verify_all.py

<span># 可选，替换为仓库外的转存目录</span>
python benchmarks/verify_all.py --real-eprj3-dir "&lt;外部转存目录&gt;"</code></pre>
      <p class="muted">快检只量距离，未签核要求时本例返回 UNMEASURED / 2。省略外部目录时不会复算三板。提供目录仅复验几何与拒改行为，不重新运行客户端 DRC 或导出 Gerber。</p>
    </div>
    <aside class="panel limits">
      <h3>验证边界</h3>
      <p><strong>封装本体</strong>开槽只能延长 PCB 板面路径。封装本体的爬电距离与电气间隙须按器件手册单独核验。</p>
      <p><strong>PARTIAL_BARRIER_SCOPE</strong>局部网络对通过不代表完整隔离带通过。请逐项复核未覆盖的隔离边与网络对。</p>
      <p><strong>纯软件 E3</strong>真实工程记录止于软件验证。未做实物 PCB 打样或 E4 测试，几何结果不构成 IEC 安规认证。</p>
    </aside>
  </section>
</main>
<footer><div class="wrap flex"><span>CreepGuard · MIT</span><a href="$github/blob/main/COMMUNITY.md">参与社区实测 ↗</a></div></footer>
</body>
</html>
""")


if __name__ == "__main__":
    main()
