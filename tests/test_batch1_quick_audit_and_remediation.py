"""Batch 1. All PCB data in this file are synthetic, with no external evidence dependency."""

import json
import runpy
from pathlib import Path

import pytest

from creepguard import cli, domain, model, native, plan
from creepguard.units import mm_to_pcb
from creepguard.write import build_slot_fill_line
from test_cli_mcp_html import _embedded, project_at

ROOT = Path(__file__).resolve().parents[1]
VERIFIED = domain.UNDERBODY_VERIFIED
REVIEW = domain.UNDERBODY_REVIEW_REQUIRED
FORBIDDEN = domain.UNDERBODY_FORBIDDEN


@pytest.fixture
def run(capsys, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)

    def invoke(expected, *args):
        code = cli.main(list(map(str, args)))
        output = capsys.readouterr().out
        assert code == expected, output
        if "text" in args:
            return output
        data = json.loads(output)
        assert data["exit"] == expected
        return data

    return invoke


def _row(kind, key, **data):
    return json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|\n"


def _items(response):
    items = response["remediation"]
    for item in items:
        assert set(item) == {"code", "severity", "summary", "locations", "steps", "recheck_cmd"}
        assert item["severity"] in ("BLOCK", "FAIL", "WARN")
        assert item["summary"] and item["steps"] and item["recheck_cmd"].startswith("python -m creepguard.cli ")
        assert all(isinstance(loc, dict) for loc in item["locations"])
    return {item["code"]: item for item in items}


def _part(name, count, labels=None, nets=None):
    pins = [model.SchPin(str(i + 1), labels[i] if labels else "IO", i, 0,
                         nets[i] if nets else "L" if i < count // 2 else "GND")
            for i in range(count)]
    return model.SchPart("ref", "U1", name, name, "", pins, {}, 0, 0)


def _schematic(monkeypatch, part):
    page = model.SchematicIR("s", "P", parts=[part])
    monkeypatch.setattr(model, "build_schematics", lambda loaded: [page])


def test_quick_no_toml_measures_both_paths_without_passing(tmp_path, run):
    root, source, config = project_at(tmp_path / "quick")
    config.unlink()
    slot = plan.Slot((0, -3), (0, 3), 1.2)
    with source.open("a", encoding="utf-8") as f:
        f.write("\n" + build_slot_fill_line(slot, 9, "0123456789abcdef"))
    before = source.read_bytes()
    args = ("inspect", root, "--pair", "L", "GND")
    result = run(2, *args)
    assert result["geometry"] == "UNMEASURED"
    assert {"QUICK_AUDIT_DEFAULT_PD2", "UNKNOWN_DOMAIN", "RULE_UNVERIFIED"} <= set(result["codes"])
    assert "QUICK_AUDIT_DEFAULT_PD2" not in cli.assess(root, quick_pairs=[("L", "GND")]).blocks
    finding, = result["findings"]
    assert finding["source_a"] and finding["source_b"] and not finding["spec_confirmed"]
    assert finding["thresholds"]["x_groove"]["required_mm"] == 1.0
    assert finding["thresholds"]["write_allowed"] is False
    for key in ("creepage", "clearance"):
        assert finding["thresholds"][key]["verified_status"] == "RULE_UNVERIFIED"
    for key in ("air", "creep", "worst"):
        m = finding[key]
        assert m["state"] == "UNMEASURED" and m["req"] is None
        assert 0 < m["L"] <= m["U"] and len(m["pathU"]) >= 2
    assert finding["creep"]["L"] > finding["air"]["U"]
    assert finding["air"]["L"] <= 4200 <= finding["air"]["U"]
    pd3 = run(2, *args, "--pd", "PD3", "--pair", "GND", "L")
    assert len(pd3["findings"]) == 2 and "QUICK_AUDIT_DEFAULT_PD2" not in pd3["codes"]
    assert pd3["findings"][0]["thresholds"]["x_groove"]["required_mm"] == 1.5
    assert pd3["findings"][0]["creep"]["L"] == finding["air"]["L"]
    assert "L ↔ GND" in run(2, *args, "--format", "text")
    assert source.read_bytes() == before


def test_quick_signed_project_cannot_inherit_authorization(tmp_path, run):
    root, _, cfg = project_at(tmp_path / "signed", gap=7)
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("degree = 2", "degree = 3"),
                   encoding="utf-8")
    assert run(0, "inspect", root)["geometry"] == "PASS"
    for pd, width in ((None, 1.5), ("PD1", 0.25), ("PD2", 1.0)):
        a = cli.assess(root, quick_pairs=[("L", "GND")], quick_pd=pd)
        assert a.geometry == "UNMEASURED" and a.plan() is None
        assert "QUICK_AUDIT_DEFAULT_PD2" not in a.codes
        t, = a.targets
        assert t.thresholds.x_groove.required_mm == width
        assert not t.thresholds.write_allowed and not plan.plan_fix(
            a.board, t, board_sha256=a.sha).writable()
    absent = cli.assess(root, quick_pairs=[("L", "absent")])
    assert {"MISSING_CONDUCTOR", "UNKNOWN_DOMAIN"} <= set(absent.blocks)
    assert "UNKNOWN_DOMAIN" in absent.codes and not absent.findings
    for names in [("L", "L"), (" ", "GND"), ("L", "")]:
        assert run(2, "inspect", root, "--pair", *names)["codes"] == ["INVALID_PAIR"]
    for args in [("fix", "--pair", "L", "GND"), ("inspect", "--pd", "PD2"),
                 ("inspect", "--pair", "L", "GND", "--pd", "PD5")]:
        with pytest.raises(SystemExit) as exc:
            cli.main([args[0], str(root), *args[1:]])
        assert exc.value.code == 64


def test_cross_layer_quick_and_real_bypass(tmp_path, monkeypatch, run):
    root, source, cfg = project_at(tmp_path / "split")
    cfg.unlink()
    raw = source.read_bytes()
    source.write_bytes(raw.replace(b'"layerId": 1', b'"layerId": 2', 1))
    result = run(2, "inspect", root, "--pair", "GND", "L")
    assert "CROSS_LAYER_UNSUPPORTED" in result["codes"] and not result["findings"]
    source.write_bytes(raw)
    _schematic(monkeypatch, _part("PC817", 4, nets=["L", "L", "L", "GND"]))
    failed = run(1, "inspect", root, "--pair", "L", "GND")
    assert "BYPASS_SHORT" in failed["codes"] and failed["geometry"] == "FAIL"
    assert failed["underbody_policy"]["U1"] == REVIEW
    location, = _items(failed)["UNKNOWN_DOMAIN"]["locations"]
    assert location["unknown_count"] == 2 and location["unknown_examples"] == ["GND", "L"]
    assert location["isolation_edges"][0]["component_ref"] == "U1"
    assert "--pair" in str(_items(failed)) and "spec_confirmed = true" in str(_items(failed))


def test_missing_pour_and_mixed_open_outline(tmp_path, run):
    root, source, _ = project_at(tmp_path / "broken")
    rows = [line for line in source.read_text(encoding="utf-8").splitlines() if '"BOARD"' not in line]
    rows += [
        _row("LINE", "l", layerId=11, startX=0, startY=0, endX=100, endY=0, width=1),
        _row("ARC", "a", layerId=11, startX=100.25, startY=0, endX=100, endY=200, angle=90),
        _row("POLY", "p", polyType="BOARD_OUTLINE", path=[100, 200, "L", 0, 200]),
        _row("REGION", "r", layerId=11, path=[[0, 200, "L", 0, 150]]),
        _row("FILL", "f", layerId=11, path=[0, 150, "L", 0, 100]),
        _row("POUR", "zone", layerId=2, netName="GND", path=[["R", 100, 300, 200, 100, 0, 0]]),
        _row("POUR", "ok", layerId=1, netName="L", path=[["R", 100, 300, 200, 100, 0, 0]]),
        _row("POURED", '["POURED","ok"]', pourFill=[]),
    ]
    source.write_text("\n".join(rows), encoding="utf-8")
    for command in ("inspect", "fix"):
        items = _items(run(2, command, root))
        pour = items["MISSING_POURED_CACHE"]
        zone, = pour["locations"]
        assert (zone["source_id"], zone["net_name"], zone["layer_id"]) == ("zone", "GND", 2)
        assert zone["bounds_mm"] == pytest.approx([2.54, 5.08, 7.62, 7.62])
        assert "V4.1.103+" in str(pour) and "rebuildAllCopperRegions()" in str(pour)
        assert "INVALID_OUTLINE" in items
        outline, = items["MISSING_OUTLINE"]["locations"]
        assert outline["segment_count"] == 5
        assert [(p["x_mm"], p["y_mm"], p["degree"]) for p in outline["open_endpoints"]] == [
            (0, 0, 1), (0, 2.54, 1)]


def test_clearance_fail_instructions_and_no_html_injection(tmp_path, run):
    attack = "</script><img src=x onerror=alert(1)>"
    root, _, _ = project_at(tmp_path / "close", net=attack, gap=3)
    for command in ("inspect", "fix"):
        item = _items(run(1, command, root))["CLEARANCE_FAIL"]
        assert "开槽无法增大空气间隙" in item["summary"]
        loc, = item["locations"]
        assert loc["layer_id"] == 1 and loc["source_a"] and loc["source_b"]
        assert loc["lower_mm"] == pytest.approx(3) and loc["required_mm"] == 4
        assert loc["point_a"] != loc["point_b"] and loc["direction"] == pytest.approx([1, 0])
        assert loc["min_shift_mm"] == pytest.approx(1)
        assert "可执行修复清单" in run(1, command, root, "--format", "text")
    out = tmp_path / "denied.html"
    run(1, "report", root, "--out", out)
    html = out.read_text(encoding="utf-8")
    assert "可执行修复清单" in html and "开槽无法增大空气间隙" in html
    assert attack not in html and "innerHTML" not in html and html.count("</script>") == 3
    assert _embedded(html, "summary-data")["remediation"][0]["locations"][0]["net_a"] == attack


def test_unsigned_and_absent_pair_rules_give_read_only_next_steps(tmp_path, run):
    root, _, cfg = project_at(tmp_path / "unsigned")
    signed = cfg.read_text(encoding="utf-8")
    for text, codes in ((signed.split("[[pairs]]")[0], {"NO_PAIR_RULE"}),
                        (signed.replace("= true", "= false"), {"SPEC_UNCONFIRMED", "RULE_UNVERIFIED"})):
        cfg.write_text(text, encoding="utf-8")
        items = _items(run(2, "fix", root, "--dry-run"))
        for code in codes:
            item = items[code]
            assert "inspect --pair" in str(item["steps"]) and "spec_confirmed = true" in str(item["steps"])
            assert "--apply" not in str(item)


def test_plan_diagnostics_have_actual_contacts(tmp_path, monkeypatch):
    root, _, _ = project_at(tmp_path / "obstacles")
    a = cli.assess(root)
    a.board.pours.append(model.PourInfo("zone", 1, "L", ["R", -20, 200, 40, 400, 0, 0]))
    a.board.poured_ids.add("zone")
    candidates = [plan.Slot((x, -length), (x, length), 1.2)
                  for x, length in ((0, 3), (0, 16), (2.5, 3))]
    monkeypatch.setattr(plan, "_candidates", lambda *_: candidates)
    decision = a.plan()
    assert decision.status == "REFUSED" and not decision.slots
    items = _items(cli.preview(a, decision))
    for code, source in (("WEB_FAIL", "board edge"), ("COPPER_HIT", "copper:L1"),
                         ("REPOUR_REQUIRED", "pour:zone")):
        assert any(source in loc["source"] and len(loc["point_mm"]) == 2
                   for loc in items[code]["locations"])
    assert any(loc.get("path_um") for loc in items["SEARCH_LIMIT"]["locations"])


def test_poured_and_plane_diagnostics_retain_record_identity(tmp_path, run):
    root, source, _ = project_at(tmp_path / "plane", gap=7)
    with source.open("a", encoding="utf-8") as f:
        f.write("\n" + _row("LAYER", '["LAYER",15]', layerType="PLANE", use=True))
        f.write(_row("POUR", "p", layerId=1, netName="L", path=[["R", -420, 400, 20, 20, 0, 0]]))
        f.write(_row("POURED", '["POURED","p"]', pourFill=[
            dict(fill=True, strokeWidth=0, path=[[-35, 28, "L", -30, 35, -30, 28, -35, 35, -35, 28]])]))
    items = _items(run(2, "inspect", root))
    plane, = items["UNVERIFIED_PLANE"]["locations"]
    assert plane["layer_id"] == 15 and plane["line_no"]
    for code in ("REPAIRED_POURED_PATH", "POURED_OUT_OF_PARENT"):
        loc, = items[code]["locations"]
        assert loc["parent_id"] == "p" and loc["net_name"] == "L"
        assert loc["line_no"] and loc["source_id"] == '["POURED","p"]'


@pytest.mark.parametrize("name,count,labels,policy", [
    ("CA-IS3741HW", 16, None, VERIFIED), ("CA-IS3742HW", 16, None, VERIFIED),
    ("ISO7741", 16, None, VERIFIED), ("PC817", 4, None, VERIFIED),
    ("TRANSFORMER", 4, ["PRI1", "PRI2", "SEC1", "SEC2"], FORBIDDEN),
    ("RELAY", 4, ["COIL1", "COIL2", "COM", "NO"], FORBIDDEN),
    ("B0505S-1W", 4, None, FORBIDDEN), ("Y_CAP", 2, None, FORBIDDEN),
    ("X_CAP", 2, None, FORBIDDEN), ("ISO7799", 16, None, REVIEW),
])
def test_underbody_gate_on_actual_plan(tmp_path, monkeypatch, name, count, labels, policy):
    root, _, _ = project_at(tmp_path / "corridor")
    _schematic(monkeypatch, _part(name, count, labels))
    a = cli.assess(root)
    edge, = a.domains.edges
    assert edge.underbody_slot == policy and a.underbody_policy == {"U1": policy}
    assert a.isolation_refs == (("U1",) if policy == VERIFIED else ())
    for c in a.board.copper:
        c.component_ref = "U1"
    p = a.plan()
    if policy == VERIFIED:
        assert p.writable() and p.slots
    else:
        assert p.status == "REFUSED" and "KEEP_OUT" in p.refusal_codes
        items = _items(cli.preview(a, p))
        assert "U1" in str(items["KEEP_OUT"]["locations"]) and "SEARCH_LIMIT" in items
        assert len(items["KEEP_OUT"]["locations"][0]["point_mm"]) == 2


def test_partial_and_custom_do_not_gain_automatic_clearance(tmp_path, monkeypatch):
    root, _, cfg = project_at(tmp_path / "custom")
    part = _part("ISO7741", 16)
    part.pins.pop()
    part.footprint = "SOIC-16"
    _schematic(monkeypatch, part)
    a = cli.assess(root)
    assert not a.domains.edges and "PIN_GROUPS_UNRESOLVED" in a.codes
    assert a.underbody_policy["U1"] == REVIEW and not a.isolation_refs and a.plan() is None
    _schematic(monkeypatch, _part("Custom", 4))
    text = cfg.read_text(encoding="utf-8") + """
[overrides.components.U1]
device_type = "OPTOCOUPLER"
pin_groups = [[1,2],[3,4]]
"""
    cfg.write_text(text, encoding="utf-8")
    assert cli.assess(root).underbody_policy["U1"] == REVIEW
    for value in ("VERIFIED", VERIFIED, "REVIEW_REQUIRED", FORBIDDEN):
        cfg.write_text(text + f'underbody_slot = "{value}"', encoding="utf-8")
        a = cli.assess(root)
        assert a.domains.edges[0].underbody_slot == "UNDERBODY_" + value.removeprefix("UNDERBODY_")
        for c in a.board.copper:
            c.component_ref = "U1"
        assert a.plan().writable() == (value in ("VERIFIED", VERIFIED))
    cfg.write_text(text + 'underbody_slot = "AUTO"', encoding="utf-8")
    with pytest.raises(ValueError, match="underbody_slot"):
        cli.assess(root)


def test_partial_scope_and_package_boundary_keep_local_pass(tmp_path, monkeypatch, run):
    root, source, cfg = project_at(tmp_path / "partial", gap=7)
    _schematic(monkeypatch, _part("PC817", 4, nets=["L", "VCC", "GND", "GND"]))
    with source.open("a", encoding="utf-8") as f:
        f.write("\n" + _row("FILL", "extra", layerId=1, netName="VCC",
                             path=["R", mm_to_pcb(-8), 20, 30, 30, 0, 0]))
    cfg.write_text(cfg.read_text(encoding="utf-8").replace('["L"]', '["L", "VCC"]'), encoding="utf-8")
    result = run(0, "inspect", root)
    assert result["geometry"] == "PASS" and "PARTIAL_BARRIER_SCOPE" in result["codes"]
    edge, = result["barrier_scope"]["uncovered_edges"]
    assert edge["component_ref"] == "U1" and edge["uncovered_pairs"] == [["VCC", "GND"]]
    page = tmp_path / "scope.html"
    run(0, "report", root, "--out", page)
    for content in (run(0, "inspect", root, "--format", "text"),
                    run(0, "fix", root, "--format", "text"), page.read_text(encoding="utf-8")):
        for term in ("PARTIAL_BARRIER_SCOPE", "局部网络对通过不代表完整隔离带通过",
                     "封装本体外侧爬电/电气间隙", "CA-IS374x", VERIFIED):
            assert term in content
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("net:L", "domain:primary"), encoding="utf-8")
    full = run(0, "inspect", root)
    assert not full["barrier_scope"]["uncovered_edges"] and "PARTIAL_BARRIER_SCOPE" not in full["codes"]


def test_goal4_manifest_and_bound_native_badge(tmp_path, monkeypatch, run):
    root, _, _ = project_at(tmp_path / "p", gap=7)
    (root / "board.eprj3").write_text("{}", encoding="utf-8")
    a = cli.assess(root)
    entry = dict(cli._real_project_manifest()["goal4_real_isolated_eprj3"][0], board_uuid="b")
    monkeypatch.setattr(cli, "_real_project_manifest", lambda: {"goal4_real_isolated_eprj3": [entry]})
    assert cli._evidence_kind(a) == "REAL_OPENSOURCE"
    for key in ("repository", "commit", "license", "original_sha256", "board_uuid"):
        with monkeypatch.context() as patch:
            patch.setitem(entry, key, "")
            assert cli._evidence_kind(a) == "LOCAL_GEOMETRY"
    page, manifest = tmp_path / "report.html", tmp_path / "native.json"

    def badge(data):
        options = []
        if data:
            manifest.write_text(json.dumps(data), encoding="utf-8")
            options = ["--native-manifest", manifest]
        run(0, "report", root, "--out", page, *options)
        return _embedded(page.read_text(encoding="utf-8"), "summary-data")["native_badge"]

    bound = dict(board_uuid="b", after_sha256=a.sha, after_items=dict(
        state="passed", totalCount=0, failedItems=0, violations=[]))
    assert badge(bound) == "原生 DRC · PASS (0 违例) · 规则对照 NATIVE_RULES_NOT_COMPARABLE"
    assert "FAIL (1 违例)" in badge(dict(board_uuid="b", board_sha256=a.sha, drc=dict(
        state="failed", totalCount=1, failedItems=0, items=[{"ruleName": "r"}])))
    for data in [None, dict(bound, board_uuid="other"), dict(bound, after_sha256="wrong"),
                 dict(bound, board_sha256="wrong"), dict(bound, after_items={}),
                 dict(bound, after_items=dict(bound["after_items"], failedItems=1))]:
        assert badge(data) == "原生 DRC · UNMEASURED / CLI_NOT_INSTALLED"


def test_external_entry_missing_and_manifests(capsys, tmp_path, monkeypatch):
    folder = ROOT / "benchmarks/real_projects"
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert "3 / 3" in readme and "0 / 3" not in readme
    assert (folder / "MANIFEST.json").read_bytes() == (ROOT / "src/creepguard/data/MANIFEST.json").read_bytes()
    script = runpy.run_path(str(ROOT / "benchmarks/verify_all.py"))
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    monkeypatch.setitem(script["summary"].__globals__, "synthetic_case",
                        lambda name, refusal: dict(name=name, matched=True, evidence_kind="SYNTHETIC"))
    data = script["summary"]()
    assert data["goal4_local_verification"] == "EXTERNAL_NOT_PROVIDED"
    script["markdown"](data)
    markdown = capsys.readouterr().out
    assert "--real-eprj3-dir" in markdown and "3 / 3" in markdown and "GPL-3.0" in markdown
    missing = script["summary"](tmp_path)
    assert missing["exit"] == 1 and missing["goal4_local_verification"] == "FAIL"
    assert len(missing["goal4_local_cases"]) == 3 and not list(tmp_path.iterdir())
