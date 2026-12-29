"""I01 regressions on the read-only synthetic boards."""

import json
import re
from pathlib import Path

import pytest
from shapely.geometry import Point

from creepguard import cli, native
from creepguard.air import _attribute_clearance, compute_clearance
from creepguard.model import CopperFeature, build_boards
from creepguard.reader import load_project

SYNTH = Path(__file__).resolve().parents[1] / "benchmarks" / "synthetic"
RELAY = SYNTH / "relay_220v_control"


@pytest.fixture
def run(capsys, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)

    def invoke(expected, *args):
        code = cli.main(list(map(str, args)))
        out = capsys.readouterr().out
        assert code == expected, out
        return out

    return invoke


def test_relay_contacts_and_compact_preview(run):
    raw = run(0, "fix", RELAY, "--dry-run")
    plan = json.loads(raw)["diff"]
    board, = build_boards(load_project(RELAY))
    for stage in ("before", "before_nominal", "after_nominal", "after_worst"):
        gap, = [p["clearance"] for p in plan[stage]
                if (p["clearance"]["net_a"], p["clearance"]["net_b"]) == ("AC_L", "GND")]
        for side, ref in (("a", "J1"), ("b", "J2")):
            assert gap["source_" + side] == ref + ".pad1"
            pad, = [c for c in board.copper if c.component_ref == ref and c.source_id == ref + ":pad1"]
            assert pad.net_name == gap["net_" + side] and pad.layer_id == gap["layer_id"]
            assert pad.geom.distance(Point(gap["point_" + side])) < 1e-9

    text = run(0, "fix", RELAY, "--dry-run", "--format", "text")
    assert len(text.encode()) < len(raw.encode()) // 10
    slot, = plan["slots"]
    for key in ("start", "end"):
        x, y = slot[key]
        assert f"{key}=({x:.3f}, {y:.3f}) mm" in text
    assert f"width={slot['width_mm']:.3f} mm" in text
    assert "AC_L ↔ GND" in text and "J1.pad1 ↔ J2.pad1" in text
    assert "AC_N ↔ GND" not in text and "before → after" in text
    for label in ("creepage nominal", "creepage worst", "clearance"):
        assert re.search(label + r".* mm (FAIL|PASS) → .* mm PASS", text)


def test_layer_net_and_source_fallback():
    p, q = Point(0, 0), Point(3, 0)
    copper = [CopperFeature(2, "A", p, "EXPOSED", "other", "PAD", "U1"),
              CopperFeature(1, "C", p, "EXPOSED", "other", "PAD", "U2"),
              CopperFeature(1, "A", p, "EXPOSED", "track-7", "LINE"),
              CopperFeature(1, "B", q, "EXPOSED", "", "FILL")]
    gap = _attribute_clearance(compute_clearance(p, q, net_a="A", net_b="B"), copper)
    assert gap.source_a == "LINE:track-7"
    assert gap.source_b == "L1@(3.000, 0.000) mm"


def test_text_order_units_and_native_status(run, tmp_path):
    baseline = json.loads(run(1, "inspect", RELAY))
    assert baseline["units"] == "um"
    for f in baseline["findings"]:
        assert set(f["air"]) == {"pair", "L", "U", "req", "pathU", "state"}
        assert f["creep"]["req"] == 6350
    text = run(1, "inspect", RELAY, "--format", "text")
    lines = text.splitlines()
    assert lines[0] == "summary: 1 FAIL / 11 PASS / 0 UNMEASURED"
    assert lines[1].startswith("FAIL  AC_L ↔ GND") and "J1.pad1 ↔ J2.pad1" in lines[1]
    assert "6.350 mm" in lines[2] and "margin=-2.150 mm" in lines[2]
    assert "µm" not in text
    strict = run(2, "verify", RELAY, "--require-native-drc", "--format", "text")
    assert strict.splitlines()[:5] == lines[:5]
    assert "geometry=FAIL" in strict and "native_status=UNMEASURED" in strict
    assert "CLI_NOT_INSTALLED" in strict

    cfg = tmp_path / "extra.toml"
    cfg.write_text((RELAY / "creepguard.toml").read_text(encoding="utf-8") + """
[[pairs]]
a = "net:AC_L"
b = "net:CTRL"
insulation = "REINFORCED"
spec_confirmed = false
""", encoding="utf-8")
    mixed = run(1, "inspect", RELAY, "--config", cfg, "--format", "text")
    order = [s.split()[0] for s in mixed.splitlines() if " ↔ " in s]
    assert order == ["FAIL", "UNMEASURED"] + ["PASS"] * 11

    # Both rules apply to the same pair. Its signed and unsigned states must
    # remain distinct in the table even when no slider can be generated.
    out = tmp_path / "mixed.html"
    run(1, "report", RELAY, "--config", cfg, "--out", out)
    html = out.read_text(encoding="utf-8")
    assert embedded(html, "slider-data") is None
    rows = embedded(html, "summary-data")["findings"]
    pair = [f for f in rows if f["air"]["pair"] == ["AC_L", "CTRL"]]
    assert [f["spec_confirmed"] for f in pair] == [True, False]
    assert pair[1]["thresholds"]["x_groove"]["verified_status"] == "VERIFIED_PUBLIC"


def test_refused_shift_advice(run):
    text = run(1, "fix", SYNTH / "acdc_flyback_psu", "--dry-run", "--format", "text")
    for word in ("REFUSED", "CLEARANCE_FAIL", "PRI_RET ↔ SEC_RET", "移件建议", "1.000 mm"):
        assert word in text
    assert "before → after" not in text


def embedded(html, name):
    return json.loads(re.search(f'<script id="{name}" type="application/json">(.*?)</script>', html, re.S)[1])


def test_rule_table_ticks_and_escaped_basis(run, tmp_path):
    attack = "</script><img src=x onerror=alert(1)>"
    cfg = tmp_path / "rules.toml"
    original = (RELAY / "creepguard.toml").read_text(encoding="utf-8")
    cfg.write_text(original.replace("M7-R", attack), encoding="utf-8")
    out = tmp_path / "report.html"
    run(1, "report", RELAY, "--config", cfg, "--out", out)
    html = out.read_text(encoding="utf-8")
    for word in ("规则溯源表", "required_mm", "source_kind", "source_ref", "verified_status",
                 "spec_confirmed", "source_a ↔ source_b", "路径证明", "µm)", "createElement", "textContent",
                 "0.95 mm 不可制造", "1.00 mm PD2下限", "1.20 mm PD2+±0.2",
                 "1.50 mm PD3下限", "1.70 mm PD3+±0.2"):
        assert word in html
    assert html.count("</script>") == 3 and r"\u003c/script>" in html
    assert "innerHTML" not in html and "</script><img" not in html
    findings = embedded(html, "summary-data")["findings"]
    assert len(findings) == 12
    for f in findings:
        assert f["source_a"] and f["source_b"] and f["spec_confirmed"] is True
        for key in ("creepage", "clearance", "x_groove"):
            rule = f["thresholds"][key]
            assert rule["metric"] == key.upper() and rule["verified_status"]
        assert attack in f["thresholds"]["creepage"]["source_ref"]
    slider = embedded(html, "slider-data")
    selected, = [f for f in findings if f["air"] == slider["base"]["air"]]
    assert (selected["source_a"], selected["source_b"]) == ("J1.pad1", "J2.pad1")
    assert [r["w"] for r in slider["rows"]] == list(range(600, 2401, 50))
