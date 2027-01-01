"""Published Pages artifacts, provenance, and reproducibility in a clean directory."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
DEMOS = ("relay_220v_after.html", "acdc_flyback_refusal.html",
         "poe_bms_quick_audit.html", "tolerance_collapse.html", "offset_sensitivity.html")
EVENT = "#嘉立创EDA AI生态热身赛"
GITHUB = "https://github.com/flankdensn-svg/creepguard"

sys.path.insert(0, str(ROOT / "scripts"))
try:
    import build_pages
finally:
    sys.path.pop(0)


def _demo(name):
    return (DOCS / "demo" / name).read_text(encoding="utf-8")


def _data(name, block="slider-data"):
    match = re.search(rf'<script id="{block}" type="application/json">(.*?)</script>',
                      _demo(name), re.S)
    assert match and "<" not in match[1]
    return json.loads(match[1])


def test_published_files_and_navigation():
    # GitHub Pages uses an empty marker. The HTML files must have content.
    assert (DOCS / ".nojekyll").read_bytes() == b""
    assert {f.name for f in (DOCS / "demo").iterdir()} == set(DEMOS)
    index = (DOCS / "index.html").read_text(encoding="utf-8")
    assert EVENT in index
    assert set(re.findall(r'href="demo/([^"]+)"', index)) == set(DEMOS)
    assert f'href="{GITHUB}"' in index
    for path in ("ACCEPTANCE.md", "docs/DEMO_SCRIPT.md", "COMMUNITY.md"):
        assert f'href="{GITHUB}/blob/main/{path}"' in index
    assert not re.search(r"<(?:script|link|img|iframe)\b|@import|url\s*\(", index, re.I)
    for name in DEMOS:
        assert _demo(name).strip()


def test_external_evidence_is_public_metadata_only():
    index = (DOCS / "index.html").read_text(encoding="utf-8")
    manifest = json.loads((ROOT / "benchmarks/real_projects/MANIFEST.json").read_bytes())
    for row in manifest["goal4_real_isolated_eprj3"]:
        for field in ("converted_project", "repository", "commit", "license", "original_sha256"):
            assert row[field] in index
        assert row["board_uuid"] not in index
    for text in ("RULE.CREEPAGE=0", "NATIVE_RULES_NOT_COMPARABLE", "PARTIAL_BARRIER_SCOPE",
                 "EXACT_MATCH=True", "failed/39", "e485 L2 AGND", "failed/38", "e578 L2 +12V",
                 "inspect benchmarks/synthetic/relay_220v_control --pair AC_L GND",
                 "python benchmarks/verify_all.py --real-eprj3-dir", "E3", "E4", "安规认证",
                 "193.87 s → 27.06 s", "7.16×", "-11.53%", "-11.65%", "axial+ 0.20 mm",
                 "creepguard init", "NSM2015", "ISOLATED_SENSOR", "creepguard prepare", "verify --fab", ".eext"):
        assert text in index


@pytest.mark.parametrize("name", DEMOS)
def test_demos_are_offline_synthetic_and_csp_matches_script(name):
    page = _demo(name)
    meta = _data(name, "summary-data")
    assert meta["evidence"] == "SYNTHETIC(E1/E2)"
    assert meta["native"] == "NOT_RUN" and meta["native_summary"] is None
    assert not re.search(r"https?://|<script\b[^>]*\bsrc\s*=|<link\b|\burl\s*\(", page, re.I)
    assert not re.search(r"innerHTML|@import|GPL|\.epro2?|\.eprj3|Gerber", page, re.I)
    assert 'href="../index.html"' in page and "← 返回交互展台" in page
    assert str(ROOT) not in page and ROOT.as_posix() not in page
    for token in ("fe3566c6d1674c9d81306555ebbb6f82", "EXT_3V3", "XDS_VCC",
                  "5e314bff86cf4ee5b3a65d6bc5e2b8ca", "3f3a53b7ddab43d8193a55dd0424dfe",
                  "3f3a53b7ddab43d88193a55dd0424dfe", "XDS110", "IPT60R028G7", "辅助电源"):
        assert token not in page
    script, = re.findall(r"<script>(.*?)</script>", page, re.S)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert "default-src 'none'" in page and f"script-src 'sha256-{digest}'" in page


@pytest.mark.parametrize("name", ("relay_220v_after.html", "tolerance_collapse.html"))
def test_full_width_sweep(name):
    slider = _data(name)
    assert [row["w"] for row in slider["rows"]] == list(range(600, 2401, 50))
    for row in slider["rows"]:
        assert row["nom"]["width"] == row["w"]
        assert row["min"]["width"] == row["w"] - 200
        assert row["nom"]["air"] == row["min"]["air"] == slider["base"]["air"]


def test_analytic_tolerance_collapse():
    data = _data("tolerance_collapse.html")
    rule, base = data["rule"], data["base"]
    assert (rule["pd"], rule["x"], rule["tol"]) == ("PD2", 1000, 200)
    assert (rule["creep"], rule["air"], rule["layer"]) == (8000, 4000, 1)
    assert base["air"]["pair"] == ["HV", "LV"]
    assert base["air"]["L"] == base["air"]["U"] == 6000
    assert base["creep"]["state"] == "FAIL"
    row = next(r for r in data["rows"] if r["w"] == 1050)
    nom, worst = row["nom"]["creep"], row["min"]["creep"]
    assert nom["state"] == "PASS" and nom["L"] >= 8000
    assert (nom["L"] + nom["U"]) / 2 == 8079
    assert row["min"]["width"] == 850 < rule["x"]
    assert worst["state"] == "FAIL" and worst["U"] <= 6050
    assert worst["L"] == worst["U"] == 6000
    assert "TOLERANCE_MARGIN_WARNING" in row["min"]["codes"]
    index = (DOCS / "index.html").read_text(encoding="utf-8")
    assert "8.079 mm PASS" in index and "6.000 mm FAIL" in index


def test_offset_sensitivity_demo():
    name = "offset_sensitivity.html"
    data, page = _data(name), _demo(name)
    assert data["rule"] == {"pd": "PD2", "x": 1000, "tol": 200, "creep": 8000, "air": 4000}
    assert data["slot"] == {"axis": [[0, -2400], [0, 2400]], "width": 1600, "minimum": 1400}
    assert data["air"]["L"] == data["air"]["U"] == 6000
    assert [r["offset_um"] for r in data["rows"]] == list(range(-300, 301, 50))
    rows = {r["offset_um"]: r for r in data["rows"]}
    for offset, row in rows.items():
        for metric in (row["nom"], row["worst"]):
            assert metric["L"] <= metric["U"] and len(metric["pathU"]) > 2
            assert metric["L"] >= 8000 if metric["state"] == "PASS" else metric["U"] < 8000
        worst = row["worst"]
        assert worst["state"] == ("PASS" if abs(offset) <= 150 else "FAIL")
    center = rows[0]["worst"]
    assert [round(center[k]) for k in ("L", "U")] == [8180, 8204]
    core = data["core"]
    assert core["position_err_um"] == 200 and core["width"] == 1000
    assert core["state"] == "FAIL" and round(core["L"]) == 7915
    for offset in (-200, 200):
        assert rows[offset]["nom"]["state"] == "PASS"
        worst = rows[offset]["worst"]
        assert core["U"] < worst["L"] <= worst["U"] <= 7960
        assert [round(worst[k]) for k in ("L", "U")] == [7932, 7951]
    profiles = data["profiles"]
    assert [p["profile"] for p in profiles] == ["max_margin", "balanced", "min_cut"]
    assert [len(p["collapsed_directions"]) for p in profiles] == [0, 2, 3]
    for key in ("total_length_mm", "total_area_mm2", "min_worst_margin_mm"):
        assert profiles[0][key] > profiles[1][key] > profiles[2][key] > 0
    table = re.search(r"<tbody>(.*?)</tbody>", page, re.S)[1]
    for p in profiles:
        assert f'<code>{p["profile"]}</code>' in table
        assert f'{p["min_worst_margin_mm"]:.6f}' in table
    assert 'min="-0.30" max="0.30" step="0.05"' in page
    assert "不等同于连续全方向最坏证明" in page and "不代表机械刚度认证" in page


def test_offset_slider_updates_paths_and_badges():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise the offline slider")
    script = r"""
const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
const page = fs.readFileSync(process.argv[2], "utf8");
const element = () => ({
    setAttribute(k, v) {this[k] = String(v);}, addEventListener(k, f) {this[k] = f;}
});
const els = Object.fromEntries(Array.from(page.matchAll(/ id="([^"]+)"/g), m => [m[1], element()]));
const buttons = Array.from(page.matchAll(/data-offset="([^"]+)"/g), m => ({...element(),dataset:{offset:m[1]}}));
const document = {getElementById: id => els[id], querySelectorAll: () => buttons};
els.offset.value = "0";
els["slider-data"].textContent = page.match(/<script id="slider-data"[^>]*>(.*?)<\/script>/s)[1];
vm.runInNewContext(page.match(/<script>(.*?)<\/script>/s)[1], {document});
assert.equal(els["worst-state"].textContent, "PASS");
assert.equal(els["worst-value"].textContent, "[8.180, 8.204] mm");
const air = els["air-path"].points, center = els["worst-path"].points;
assert.equal(buttons.length, 3);
for (const button of buttons) {
    button.click();
    const offset = Number(button.dataset.offset);
    assert.equal(els["nom-state"].textContent, "PASS");
    assert.equal(els["worst-state"].textContent, offset ? "FAIL" : "PASS");
    if (offset) {
        assert.equal(els["worst-value"].textContent, "[7.932, 7.951] mm");
        assert.notEqual(els["worst-path"].points, center);
    }
    assert.equal(els["air-path"].points, air);
    assert.equal(Number(els["core-slot"].y1), -2400 + 1000 * offset);
}
els.offset.value = "-0.30";
els.offset.input();
assert.equal(els["nom-state"].textContent, "FAIL");
assert.equal(els.reading.textContent, "-0.30 mm");
"""
    subprocess.run([node, "-", DOCS / "demo/offset_sensitivity.html"], input=script, encoding="utf-8",
                   timeout=10, check=True)


def test_relay_repaired_and_refusals_actionable():
    relay = _data("relay_220v_after.html", "summary-data")
    assert relay["status"] == "PASS" and relay["fixed"] == 1
    assert len(relay["findings"]) == 12 and not relay["violations"]
    for name, code, project in (("acdc_flyback_refusal.html", "CLEARANCE_FAIL", "acdc_flyback_psu"),
                                ("poe_bms_quick_audit.html", "UNKNOWN_DOMAIN", "poe_bms_driver")):
        meta = _data(name, "summary-data")
        assert meta["refused"] == 1 and meta["fixed"] == 0 and code in meta["codes"]
        item = next(i for i in meta["remediation"] if i["code"] == code)
        assert item["steps"] and item["locations"]
        assert f"inspect 'benchmarks/synthetic/{project}'" in item["recheck_cmd"]
        if code == "CLEARANCE_FAIL":
            assert meta["shift_suggestions"][0]["min_shift_mm"] == 1.0
        else:
            assert "AUX_SENSE" in item["locations"][0]["unknown_examples"]
            assert _data(name) is None


def test_clean_build_matches_published_site(tmp_path):
    build_pages.build_site(tmp_path)
    expected = {Path(".nojekyll"), Path("index.html"), *(Path("demo") / name for name in DEMOS)}
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file()} == expected
    for path in expected:
        # A Windows checkout may have converted the tracked HTML to CRLF.
        assert (tmp_path / path).read_bytes() == (DOCS / path).read_bytes().replace(b"\r\n", b"\n")


def test_community_register():
    ledger = (ROOT / "COMMUNITY.md").read_text(encoding="utf-8")
    assert EVENT in ledger
    assert re.search(r"当前已完成验证的外部独立试用人数：0\b", ledger)
    assert re.findall(r"^\| (T\d) \|", ledger, re.M) == ["T1", "T2", "T3", "T4", "T5"]
    assert "反馈链接 | 发现问题 | 修复提交 | 复验结果 | 公开授权" in ledger
