"""M7 acceptance. Only the archive integrity check reads the real cache."""

import hashlib
import json
import re
import runpy
import shutil
import sys
from pathlib import Path

import pytest
from shapely.geometry import LineString

from creepguard import cli, native
from creepguard.domain import build_domain_model, load_creepguard_config
from creepguard.model import build_boards, build_schematics
from creepguard.plan import Slot
from creepguard.reader import load_project
from creepguard.schema import validate_slot_fill_record
from creepguard.units import pcb_mm, rule_mm

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"
REAL = BENCH / "real_projects"
SYNTH = BENCH / "synthetic"
PINS = {
    "DSP_C2000.epro2": "41e26a5220972bcbb4c3070cff504d89953375995a5cbab1005d6a0179560a4c",
    "Loop0.epro2": "5901b18f3ba114c56fbe837918f7024895791dc4bb93ba75edfe4e4f5d864e20",
    "DigitalCurrentPower.epro2": "95c84b3a6f76d2b5e8b9bc7c839406ed3d18627d1d39e1bd19c1d6fc9809112b",
}


def test_real_manifest():
    manifest = json.loads((REAL / "MANIFEST.json").read_bytes())
    assert manifest["evidence_kind"] == "REAL_OPENSOURCE"
    assert manifest["goal4_real_isolated_eprj3_count"] == 3 and manifest["required"] == 3
    assert len(manifest["goal4_real_isolated_eprj3"]) == 3
    assert all(p["counts_toward_goal4_real_isolated_eprj3"] is True and p["license"] == "GPL-3.0"
               for p in manifest["goal4_real_isolated_eprj3"])
    entries = manifest["projects"]
    assert len(entries) == 3
    assert {p["filename"]: p["sha256"] for p in entries} == PINS
    for p in entries:
        assert p["role"] == "PARSER_REGRESSION" and p["format"] == ".epro2"
        assert p["schematic_isolation_evidence"].startswith("NONE (")
        assert p["counts_toward_goal4_real_isolated_eprj3"] is False


def test_real_verify_only(monkeypatch, capsys):
    cache = REAL / "cache"
    if not all((cache / name).is_file() for name in PINS):
        pytest.skip("three optional .epro2 archives not all cached")

    def no_network(*args, **kwargs):
        pytest.fail("offline verification attempted a download")

    monkeypatch.setattr("urllib.request.urlopen", no_network)
    script = str(REAL / "fetch_real.py")
    monkeypatch.setattr(sys, "argv", [script, "--verify-only"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(script, run_name="__main__")
    assert result.value.code == 0
    output = capsys.readouterr().out.splitlines()
    assert sorted(output) == sorted(
        f"OK {name} {(cache / name).stat().st_size} bytes sha256={digest}"
        for name, digest in PINS.items()
    )
    with capsys.disabled():
        print(*output, sep="\n")


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def copy_case(tmp_path, name, models, edge_types):
    root = shutil.copytree(SYNTH / name, tmp_path / name)
    meta = json.loads((root / "BENCHMARK_META.json").read_bytes())
    assert meta["evidence_level"] == "E1/E2 SYNTHETIC"
    assert meta["counts_toward_goal4_real_isolated_eprj3"] is False
    loaded = load_project(root / (name + ".eprj3"))
    assert loaded.metadata["evidence_kind"] == "SYNTHETIC(E1/E2)"
    assert loaded.source_hashes["pcb/main.epcb2"] == meta["board_sha256"]
    board, = build_boards(loaded)
    page, = build_schematics(loaded)
    assert board.board_uuid == meta["board_uuid"]
    assert not (loaded.diagnostics or board.diagnostics or page.diagnostics)
    assert models <= {part.model for part in page.parts}
    assert {c.net_name for c in board.copper} == page.nets
    cfg = load_creepguard_config(root / "creepguard.toml")
    assert all(r.spec_confirmed and "SYNTHETIC(E1/E2)" in r.basis for r in cfg.pairs)
    domains = build_domain_model(page, cfg, board=board)
    assert {edge.device_type for edge in domains.edges} == edge_types
    assert not domains.bypass_shorts
    return root, board, domains


@pytest.fixture
def run(capsys, monkeypatch):
    for var in ("LCEDA_VALIDATE_JS", "CREEPGUARD_VALIDATE_JS"):
        monkeypatch.delenv(var, raising=False)

    def invoke(expected_exit, *args):
        code = cli.main(list(map(str, args)))
        result = json.loads(capsys.readouterr().out)
        assert code == result["exit"] == expected_exit, result
        return result

    return invoke


def finding(rows, a, b):
    match, = [f for f in rows if set(f["air"]["pair"]) == {a, b}]
    return match


def cut(root, board):
    hole, = board.holes
    record = load_project(root).documents[board.board_uuid].records[hole.source_id]
    validate_slot_fill_record(record.outer, record.data)
    slot = Slot.from_fill_path(record.data["path"])
    assert slot is not None
    return slot, hole


def embedded(html, key):
    block = re.search(f'<script id="{key}" type="application/json">(.*?)</script>', html, re.S)
    assert block
    return json.loads(block[1])


def test_relay_transaction(tmp_path, run, capsys, monkeypatch):
    root, board, domains = copy_case(tmp_path, "relay_220v_control", {"PC817", "SRD-05VDC"},
                                     {"OPTOCOUPLER", "RELAY"})
    assert not domains.unknown_nets and not board.holes
    original = snapshot(root)
    source = root / "pcb/main.epcb2"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    before = run(1, "inspect", root)
    assert before["board_sha256"] == digest and before["units"] == "um"
    assert "CREEPAGE_FAIL" in before["codes"] and "CLEARANCE_FAIL" not in before["codes"]
    assert len(before["findings"]) == 12
    pair = finding(before["findings"], "AC_L", "GND")
    assert pair["creep"]["state"] == pair["worst"]["state"] == "FAIL"
    assert pair["air"]["state"] == "PASS" and pair["air"]["req"] == 4000
    assert pair["air"]["L"] <= 4200 <= pair["air"]["U"]
    rule = board.rule_selectors[0].creepage_rule
    assert rule.creepage_raw == 25 and rule.creepage_mm == pytest.approx(6.35)
    assert rule_mm(10) == 2.54 and pcb_mm(10) == 0.254
    assert "NATIVE_CREEPAGE" in before["codes"] and pair["creep"]["req"] == 6350

    dry = run(0, "fix", root, "--dry-run")
    assert dry["status"] == "PLANNED" and dry["geometry_before"] == "FAIL"
    assert len(dry["diff"]["slots"]) == 1 and snapshot(root) == original
    receipt = tmp_path / "receipt.json"
    applied = run(0, "fix", root, "--apply", "--receipt", receipt, "--out-dir", tmp_path / "backup")
    assert applied["status"] == "APPLIED" and applied["planId"] == dry["planId"]
    proof = json.loads(receipt.read_bytes())
    assert Path(proof["backup_path"]).read_bytes() == original[source.relative_to(root)]
    assert proof["before_sha256"] == digest != applied["after_sha256"]
    assert proof["after_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    slot, hole = cut(root, build_boards(load_project(root))[0])
    record, = proof["added_records"]
    assert record["outer"]["id"] == hole.source_id and record["outer"]["type"] == "FILL"
    inner = record["inner"]
    assert (inner["layerId"], inner["fillStyle"], inner["groupId"], inner["zIndex"]) == (12, "SOLID", 0, -1)
    assert slot.width_mm >= 1.2

    check = run(0, "verify", root, "--receipt", receipt)
    assert check["geometry"] == check["status"] == "PASS"
    assert check["diff"]["before"] == before["findings"]
    after = check["diff"]["after"]
    assert len(after) == 12
    assert all(row[key]["state"] == "PASS" for row in after for key in ("air", "creep", "worst"))
    fixed = finding(after, "AC_L", "GND")
    assert fixed["air"] == pair["air"]
    assert min(fixed[k]["L"] for k in ("creep", "worst")) >= 6350

    # Use actual absence when possible. Never invoke an installed desktop in this offline suite.
    installed = native.find_lceda_pro()
    if installed:
        monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    strict = run(2, "verify", root, "--receipt", receipt, "--require-native-drc")
    assert strict["geometry_status"] == "PASS"
    assert strict["status"] == strict["native_status"] == "UNMEASURED"
    assert strict["drc"]["code"] == "CLI_NOT_INSTALLED"

    out = tmp_path / "report.html"
    assert run(0, "report", root, "--receipt", receipt, "--out", out)["rows"] == 37
    html = out.read_text(encoding="utf-8")
    summary, data = embedded(html, "summary-data"), embedded(html, "slider-data")
    assert summary["evidence"] == "SYNTHETIC(E1/E2)" and summary["fixed"] == 1
    assert summary["hash"] == data["hash"] == proof["after_sha256"]
    assert 'type="range"' in html and data["base"]["creep"]["state"] == "FAIL"
    assert [r["w"] for r in data["rows"]] == list(range(600, 2401, 50))
    for row in data["rows"]:
        assert row["nom"]["width"] == row["w"] == row["min"]["width"] + 200
        assert row["nom"]["air"] == row["min"]["air"] == pair["air"]
    restored = run(0, "rollback", root, "--receipt", receipt)
    assert restored["status"] == "RESTORED" and restored["sha256"] == digest
    assert snapshot(root) == original
    with capsys.disabled():
        print("M7 relay", slot, "after", proof["after_sha256"], "native absence",
              "simulated" if installed else "observed", "um",
              {k: (fixed[k]["L"], fixed[k]["U"]) for k in ("creep", "worst", "air")})


def test_flyback_refuses_clearance(tmp_path, run, capsys):
    root, board, domains = copy_case(tmp_path, "acdc_flyback_psu",
                                     {"Bridge rectifier", "EE25 flyback transformer", "Y1"},
                                     {"TRANSFORMER", "Y_CAP"})
    assert not domains.unknown_nets
    original = snapshot(root)
    slot, _ = cut(root, board)
    assert slot.width_mm == 1.05
    report = run(1, "inspect", root)
    assert {"TOLERANCE_MARGIN_WARNING", "CLEARANCE_FAIL"} <= set(report["codes"])
    t1 = finding(report["findings"], "BUS_P", "SEC_P")
    assert t1["air"]["state"] == t1["creep"]["state"] == "PASS"
    assert t1["worst"]["state"] == "FAIL" and t1["worst"]["U"] < 6000
    cy = finding(report["findings"], "PRI_RET", "SEC_RET")
    assert cy["creep"]["state"] == cy["worst"]["state"] == "PASS"
    assert cy["air"]["state"] == "FAIL" and cy["air"]["U"] < cy["air"]["req"]
    refused = run(1, "fix", root, "--apply")
    assert refused["status"] == "REFUSED" and "CLEARANCE_FAIL" in refused["refusal_codes"]
    shift, = refused["diff"]["shift_suggestions"]
    assert {shift["net_a"], shift["net_b"]} == {"PRI_RET", "SEC_RET"}
    assert shift["direction"] and shift["min_shift_mm"] == pytest.approx(1.0)
    tol = refused["diff"]["rules_snapshot"]["fab"]["slot_width_tol_mm"]
    assert slot.width_mm - tol == pytest.approx(0.85)
    assert hashlib.sha256((root / "pcb/main.epcb2").read_bytes()).hexdigest() == report["board_sha256"]
    assert snapshot(root) == original
    with capsys.disabled():
        print("M7 flyback T1 um", [(t1[k]["L"], t1[k]["U"]) for k in ("creep", "worst")],
              "CY1", shift)


def test_driver_bridged_slot_and_unconfirmed_spec(tmp_path, run):
    root, board, domains = copy_case(tmp_path, "poe_bms_driver", {"ISO7741"}, {"DIGITAL_ISOLATOR"})
    assert domains.unknown_nets == {"AUX_SENSE"}
    original = snapshot(root)
    slot, hole = cut(root, board)
    report = run(1, "inspect", root)
    assert {"UNKNOWN_DOMAIN", "CREEPAGE_FAIL"} <= set(report["codes"])
    row = finding(report["findings"], "POE_TX", "BMS_RX")
    assert slot.width_mm == 0.95 < row["thresholds"]["x_groove"]["required_mm"]
    assert row["air"]["state"] == "PASS"
    for key in ("creep", "worst"):
        metric = row[key]
        assert metric["state"] == "FAIL" and metric["L"] <= 4200 <= metric["U"]
        path = LineString([(x / 1000, y / 1000) for x, y in metric["pathU"]])
        assert path.crosses(hole.geom) and path.length == pytest.approx(4.2)
    assert "UNKNOWN_DOMAIN" in run(1, "fix", root, "--apply")["refusal_codes"]
    variant = root / "creepguard_unconfirmed.toml"
    rule, = load_creepguard_config(variant).pairs
    assert rule.basis == "待确认" and rule.spec_confirmed is False
    refused = run(2, "fix", root, "--config", variant, "--apply")
    assert refused["status"] == "REFUSED" and "UNKNOWN_DOMAIN" not in refused["codes"]
    assert {"SPEC_UNCONFIRMED", "RULE_UNVERIFIED"} <= set(refused["refusal_codes"])
    assert snapshot(root) == original
