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
    from creepguard.domain import PairRule
    from creepguard.fab import FabProfile
    from creepguard.model import BoardIR, CopperFeature
    from creepguard.plan import PairTarget, Slot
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


def _tolerance_report() -> tuple[str, dict]:
    title = "解析公差塌缩演示：1.05 mm → 0.85 mm"
    board = BoardIR("analytic-pads", title, 0, 0, outline=box(-10, -10, 10, 10))
    for name, x in (("HV", -4.0), ("LV", 4.0)):
        circle = Circle((x, 0.0), 1.0)
        pad = CopperFeature(1, name, circle.axis.buffer(circle.radius_mm),
                            "EXPOSED", f"{name}.pad1", "PAD")
        pad.circle = circle
        board.copper.append(pad)
    basis = "ANALYTICAL_TOLERANCE_BENCHMARK"
    pair = PairRule(a="net:HV", b="net:LV", insulation="REINFORCED", basis=basis,
                    source="scripts/build_pages.py", required_creepage_mm=8.0,
                    required_clearance_mm=4.0, clearance_basis=basis, spec_confirmed=True)
    standard = {"standard": "IEC 60664-1", "pollution_degree": "PD2"}
    thresholds = resolve_pair_thresholds(pair, standard)
    target = PairTarget("HV", "LV", thresholds, layer_id=1)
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
                   thresholds=trace_pair_thresholds(thresholds))
    page = report.render_html_report(data, title=title, evidence_kind="SYNTHETIC(E1/E2)",
                                     native_code="NOT_RUN", findings=[finding])
    return page, sample


def _offline_page(page: str, title: str, hint: str) -> str:
    """Bind CSP to the unmodified report script instead of publishing a fixed nonce."""
    script = re.search(r'<script nonce="([0-9a-f]+)">(.*?)</script>', page, re.S)
    if not script or page.count("<script") != 3:
        raise ValueError("Unexpected report template")
    digest = base64.b64encode(hashlib.sha256(script[2].encode()).digest()).decode("ascii")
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
    """Build only the six public artifacts, leaving other documentation untouched."""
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
    print(f"Built {args.out / 'index.html'} and 4 offline demos")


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
.head p,.muted{color:var(--dim);font-size:14px}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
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
@media(max-width:1050px){.cards{grid-template-columns:repeat(2,1fr)}.reading{padding:0 3.5%}.hero{gap:3%}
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
    <div class="head"><h2 id="demos">免安装交互展台</h2><p>MIT 合成数据 · SYNTHETIC(E1/E2) · 四份报告均可离线打开</p></div>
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
            <td><p><b>Case A · 局部网络对</b>　自动开槽 1.600 mm。L1 名义爬电 6.382 → 8.312~8.319 mm，最坏 8.174~8.180 mm，均为 <b>PASS</b>。</p>
              <p><code>format.validate 323→323 delta=0</code>，重开保留 <code>layer12Count=1</code>，checkDetailed 零回归。GKO <code>da2a000e...</code> 精确验槽，字节级回滚 <code>EXACT_MATCH=True</code>。</p>
              <p><b>Case B · 全隔离带</b>　5V ↔ AGND 空气间隙 0.940 mm，<code>CLEARANCE_FAIL</code>，拒绝改板。</p></td>
          </tr>
          <tr>
            <th scope="row">IPT60R028G7半桥模块.eprj3
              <details><summary>原件 SHA-256</summary><code>$bridge</code></details></th>
            <td><span class="tag stop">failed/39</span></td>
            <td><code>MISSING_POURED_CACHE</code>　覆铜 <b>e485 L2 AGND</b> 缺少缓存，拒改并保留原件。</td>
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
      <p><strong>纯软件 E3</strong>真实工程记录止于软件验证。未做实物 PCB 打样或 E4 测试，几何结果不构成安规认证。</p>
    </aside>
  </section>
</main>
<footer><div class="wrap flex"><span>CreepGuard · MIT</span><a href="$github/blob/main/COMMUNITY.md">参与社区实测 ↗</a></div></footer>
</body>
</html>
""")


if __name__ == "__main__":
    main()
