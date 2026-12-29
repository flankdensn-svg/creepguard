"""Synthetic M5 evidence only. No live CLI, board or official validator is needed."""

import hashlib
import json
import subprocess
from dataclasses import replace

import pytest
from shapely.geometry import Point, box

from creepguard import native, plan, schema, write
from creepguard.domain import PairRule
from creepguard.fab import FabProfile
from creepguard.log import parse_log
from creepguard.model import CopperFeature, HoleFeature, PcbComponent, PourInfo, build_board
from creepguard.plan import PairTarget, Slot, plan_fix, slot_refusal_codes
from creepguard.receipt import read_receipt, validate_receipt
from creepguard.rules import resolve_pair_thresholds
from creepguard.units import mm_to_pcb
from creepguard.write import WriteRefused, apply_fix_plan, build_slot_fill_line, rollback_from_receipt

SIGNED = PairRule("net:L", "net:GND", "REINFORCED", basis="SPEC-HV-001", spec_confirmed=True,
                  required_creepage_mm=6.0, required_clearance_mm=4.0)


def target(rule=SIGNED, layer_id=1):
    return PairTarget(rule.a[4:], rule.b[4:], resolve_pair_thresholds(rule, {"pollution_degree": 2}),
                      layer_id)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def rect(x, y, width, height):
    return ["R", *map(mm_to_pcb, (x, y, width, height)), 0, 0]


def source(*, gap=4.2, ys=(0,), suffix=True):
    lines = ['{"type":"DOCHEAD"}||{"uuid":"b","docType":"PCB","client":"a"}|\r\n']

    def row(kind, ident, ticket, **data):
        outer = dict(type=kind, id=ident, ticket=ticket)
        lines.append(json.dumps(outer) + "||" + json.dumps(data, ensure_ascii=False) + "|\r\n")

    row("META", "META", 1, title="合成板||测试")
    row("BOARD", "outline", 7, path=rect(-12, 15, 24, 30))
    for i, y in enumerate(ys):
        for net, x in [("L", -gap/2 - 1), ("GND", gap/2)]:
            name = f"{net}{i}" if i else net
            row("FILL", name, 8+i, layerId=1, netName=name, fillStyle="SOLID",
                path=[rect(x, y+0.5, 1, 1)])
    row("NET", "old", 50, netName="old")
    lines.append('{"type":"NET","id":"old","ticket":66}||""|\n')
    if suffix:
        lines.append('{"type":"DOCHEAD"}||{"uuid":"other","docType":"PCB"}|\n')
        row("META", "META", 99, title="其他板")
    return "".join(lines).encode()


def board(data):
    return build_board(parse_log(data).documents["b"])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("LCEDA_VALIDATE_JS", raising=False)
    monkeypatch.delenv("CREEPGUARD_VALIDATE_JS", raising=False)
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)


@pytest.fixture(scope="module")
def planned():
    data = source()
    decision = plan_fix(board(data), target(), board_sha256=sha(data))
    assert decision.status == "PLANNED"
    return data, decision


def assert_refused(tmp_path, data, decision, code):
    assert decision.status == "REFUSED" and code in decision.refusal_codes
    path = tmp_path / "board.epcb2"
    path.write_bytes(data)
    with pytest.raises(WriteRefused, match="PLAN_NOT_WRITABLE"):
        apply_fix_plan(path, decision)
    assert sha(path.read_bytes()) == sha(data)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("changes", [{"basis": "待确认"}, {"spec_confirmed": False},
                                     {"clearance_basis": "spec-PENDING"}])
def test_signature_gate_precedes_geometry_and_write(tmp_path, changes):
    data = source()
    pair = target(replace(SIGNED, **changes))
    assert not pair.thresholds.write_allowed
    decision = plan_fix(board(data), pair, board_sha256=sha(data))
    assert not decision.before
    assert set(pair.thresholds.refusal_reasons) <= set(decision.refusal_codes)
    assert_refused(tmp_path, data, decision, "SPEC_UNCONFIRMED")


@pytest.mark.parametrize("gap,tol,shift", [(2.0, 0, 0.5), (2.6, 0.2, 0.1)])
def test_air_lower_bound_and_shift_before_search(tmp_path, gap, tol, shift):
    data = source(gap=gap)
    pair = replace(target(replace(SIGNED, required_clearance_mm=2.5)), air_tol_mm=tol)
    decision = plan_fix(board(data), pair, board_sha256=sha(data))
    assert_refused(tmp_path, data, decision, "CLEARANCE_FAIL")
    suggestion, = decision.shift_suggestions
    assert suggestion.direction == pytest.approx((1, 0))
    assert suggestion.min_shift_mm == pytest.approx(shift)
    assert decision.before[0].creepage is None
    assert not decision.slots


@pytest.mark.parametrize("code", ["MISSING_POURED_CACHE", "UNVERIFIED_PLANE", "TOL_UNKNOWN",
                                  "COPPER_HIT", "KEEP_OUT", "REPOUR_REQUIRED"])
def test_board_and_sweep_blocks(tmp_path, code):
    data = source()
    b = board(data)
    fab = FabProfile()
    if code == "MISSING_POURED_CACHE":
        b.has_missing_poured = True
    elif code == "UNVERIFIED_PLANE":
        b.has_unverified_plane = True
    elif code == "TOL_UNKNOWN":
        fab = FabProfile(position_err_mm=None)
    elif code == "COPPER_HIT":
        b.copper.append(CopperFeature(15, "L", box(-0.3, -10, 0.3, 10), "COVERED", "in", "LINE"))
    elif code == "KEEP_OUT":
        b.components.append(PcbComponent("p", "J1", "lib", 2, 0, -0.5, 0, {}))
    else:
        b.pours.append(PourInfo("pour", 2, "L", [rect(-1, 10, 2, 20)]))
        b.poured_ids.add("pour")
    decision = plan_fix(b, target(), board_sha256=sha(data), fab=fab)
    assert_refused(tmp_path, data, decision, code)
    if code in ("COPPER_HIT", "KEEP_OUT", "REPOUR_REQUIRED"):
        assert "SEARCH_LIMIT" in decision.refusal_codes


def test_radius_includes_position_and_width_and_all_holes():
    b = board(source())
    slot = Slot((0, -2), (0, 2), 1.6)
    b.copper.append(CopperFeature(15, "L", box(1.31, -1, 1.4, 1), "COVERED", "in", "LINE"))
    assert slot_refusal_codes(b, [slot]) == ()
    assert "COPPER_HIT" in slot_refusal_codes(b, [slot], fab=FabProfile(position_err_mm=0.02))
    assert "KEEP_OUT" in slot_refusal_codes(b, [slot], keep_outs=[Point(0.89, 0)])
    b.holes.append(HoleFeature(Point(0, 3).buffer(0.2), "h", "PAD"))
    assert {"WEB_FAIL", "KEEP_OUT"} <= set(slot_refusal_codes(b, [slot]))
    assert "WEB_FAIL" in slot_refusal_codes(b, [Slot((0, -16), (0, 16), 1.2)])


def two_pairs():
    return [target(), target(replace(SIGNED, a="net:L1", b="net:GND1"))]


def test_beam_search_two_channels_without_fixed_candidates():
    data = source(ys=(-6, 6))
    decision = plan_fix(board(data), two_pairs(), board_sha256=sha(data))
    assert decision.writable() and len(decision.slots) == 2
    assert all(p.passed for p in (*decision.after_nominal, *decision.after_worst))
    assert not slot_refusal_codes(board(data), decision.slots)
    assert all(not all(p.passed for p in alt.without_worst) for alt in decision.counterfactuals)


def test_narrow_fallback_at_eof_without_newline(tmp_path):
    data = source(gap=2.4, suffix=False).rstrip(b"\r\n")
    pair = target(replace(SIGNED, required_clearance_mm=2.3, required_creepage_mm=4.0))
    decision = plan_fix(board(data), pair, board_sha256=sha(data))
    assert decision.writable() and decision.slots[0].width_mm == 1.2
    path = tmp_path / "narrow.epcb2"
    path.write_bytes(data)
    receipt = apply_fix_plan(path, decision)
    assert path.read_bytes().startswith(data + b"\n") and len(board(path.read_bytes()).holes) == 1
    reopened = parse_log(path.read_bytes()).documents["b"]
    check = plan_fix(build_board(reopened), pair, document=reopened, board_sha256=receipt.after_sha256)
    assert check.status == "NO_CHANGE" and check.before[0].passed
    assert rollback_from_receipt(path, receipt.receipt_path)["status"] == "RESTORED"
    assert path.read_bytes() == data


def test_prohibited_region_rechecked_even_with_reduced_ir(tmp_path):
    data = source(suffix=False) + (
        '{"type":"REGION","ticket":70,"id":"k"}||'
        '{"regionType":"PROHIBIT","path":[["R",-60,400,120,800,0,0]]}|\n'
    ).encode()
    b = board(data)
    doc = parse_log(data).documents["b"]
    guarded = plan_fix(b, target(), document=doc, board_sha256=sha(data))
    assert_refused(tmp_path, data, guarded, "KEEP_OUT")
    reduced = plan_fix(b, target(), board_sha256=sha(data))
    path = tmp_path / "board.epcb2"
    with pytest.raises(WriteRefused, match="KEEP_OUT"):
        apply_fix_plan(path, reduced)
    assert path.read_bytes() == data


@pytest.mark.parametrize("block", ["WEB_FAIL", "COPPER_HIT", None])
def test_joint_batch_no_partial_writes(tmp_path, monkeypatch, block):
    y = 3.4 if block == "WEB_FAIL" else 6
    data = source(ys=(-y, y))
    b = board(data)
    first = Slot((0, -y-2.4), (0, -y+2.4), 1.6)
    second = Slot((0, y-2.4), (0, y+2.4), 1.6)
    if block == "COPPER_HIT":
        b.copper.append(CopperFeature(16, "L1", box(-1, y-1, 1, y+1), "COVERED", "int", "PAD"))
    if block == "WEB_FAIL":
        assert not slot_refusal_codes(b, [first]) and not slot_refusal_codes(b, [second])
        assert "WEB_FAIL" in slot_refusal_codes(b, [first, second])
    # Constrain the candidate pool to isolate whole-batch checks from heuristic coverage.
    monkeypatch.setattr(plan, "_candidates", lambda *_: [first, second])
    decision = plan_fix(b, two_pairs(), board_sha256=sha(data))
    if block:
        assert_refused(tmp_path, data, decision, block)
        assert "SEARCH_LIMIT" in decision.refusal_codes
        return
    assert decision.status == "PLANNED" and decision.slots == (first, second)
    assert all(p.passed for p in (*decision.after_worst, *decision.after_nominal))
    assert all(any(not p.passed for p in alternative.without_worst)
               for alternative in decision.counterfactuals)
    path = tmp_path / "two.epcb2"
    path.write_bytes(data)
    receipt = apply_fix_plan(path, decision)
    assert [r["outer"]["ticket"] for r in receipt.added_records] == [67, 68]
    assert len(board(path.read_bytes()).holes) == 2


def test_beam_write_reopen_and_rollback(tmp_path, planned):
    data, decision = planned
    assert decision.before[0].clearance.state == "PASS"
    assert decision.before[0].creepage.state == "FAIL"
    assert len(decision.slots) == 1
    for state in (decision.after_worst, decision.after_nominal):
        assert state[0].clearance.lower_mm == decision.before[0].clearance.lower_mm
        assert state[0].passed and state[0].creepage.lower_mm >= 6
    assert decision.counterfactuals[0].without_worst == decision.before
    path = tmp_path / "board.epcb2"
    path.write_bytes(data)
    offset = board(data).doc_end_offset
    receipt = apply_fix_plan(path, decision, doc_end_offset=offset, max_ticket=66)
    updated = path.read_bytes()
    assert updated[:offset] == data[:offset] and updated.endswith(data[offset:])
    assert receipt == read_receipt(receipt.receipt_path)
    assert receipt.after_sha256 == sha(updated) and receipt.before_sha256 == sha(data)
    assert receipt.plan_id == decision.plan_id and receipt.drc["status"] == "UNMEASURED"
    assert receipt.geometry["after_worst"][0]["creepage"]["lower_mm"] >= 6
    parsed = parse_log(updated)
    assert not parsed.diagnostics and parsed.documents["other"].max_ticket == 99
    row, = [r for r in parsed.documents["b"].of_type("FILL") if r.data["layerId"] == 12]
    assert row.ticket == 67 and row.data["fillStyle"] == "SOLID"
    assert row.data["groupId"] == 0 and type(row.data["groupId"]) is int
    assert row.data["isBridgingCopper"] is False and row.data["networkList"] == row.data["refs"] == []
    hole, = board(updated).holes
    slot, = decision.slots
    assert hole.geom.hausdorff_distance(slot.axis.buffer(slot.width_mm/2)) < 0.004
    assert rollback_from_receipt(path, receipt.receipt_path)["status"] == "RESTORED"
    assert sha(path.read_bytes()) == sha(data) and path.read_bytes() == data
    second = apply_fix_plan(path, decision)
    assert receipt.receipt_path != second.receipt_path and receipt.receipt_path.exists()
    changed = path.read_bytes() + b"external edit\n"
    path.write_bytes(changed)
    assert rollback_from_receipt(path, second.receipt_path)["code"] == "STALE_FILE"
    assert path.read_bytes() == changed


def test_stale_backup_and_receipt_validation(tmp_path, planned):
    data, decision = planned
    path = tmp_path / "pcb.epcb2"
    path.write_bytes(data)
    receipt = apply_fix_plan(path, decision, backup_dir=tmp_path / "copies")
    with pytest.raises(ValueError):
        validate_receipt(replace(receipt, before_sha256="x"))
    with pytest.raises(ValueError):
        validate_receipt(replace(receipt, exit_code=True))
    evidence = json.loads(receipt.receipt_path.read_bytes())
    evidence["added_records"][0]["inner"]["width"] = 1
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(evidence), encoding="utf-8")
    with pytest.raises(WriteRefused, match="INVALID_RECEIPT"):
        rollback_from_receipt(path, edited)
    assert sha(path.read_bytes()) == receipt.after_sha256
    backup, = (tmp_path / "copies").glob("*.bak")
    backup.write_bytes(b"unrelated")
    assert rollback_from_receipt(path, receipt.receipt_path)["code"] == "STALE_FILE"
    assert sha(path.read_bytes()) == receipt.after_sha256


def test_preconditions_and_concurrent_edit(tmp_path, planned, monkeypatch):
    data, decision = planned
    path = tmp_path / "pcb.epcb2"
    path.write_bytes(data)
    for invalid in (replace(decision, slots=()), replace(decision, status="REFUSED"),
                    replace(decision, slots=(Slot((0, 0), (1, 2), 1.6),))):
        with pytest.raises(WriteRefused):
            apply_fix_plan(path, invalid)
    with pytest.raises(WriteRefused, match="OFFSET"):
        apply_fix_plan(path, decision, doc_end_offset=len(data))
    with pytest.raises(WriteRefused, match="TICKET"):
        apply_fix_plan(path, decision, max_ticket=65)
    lock = tmp_path / "pcb.epcb2.lock"
    lock.write_bytes(b"other")
    with pytest.raises(WriteRefused, match="LOCKED"):
        apply_fix_plan(path, decision)
    assert lock.read_bytes() == b"other" and path.read_bytes() == data
    lock.unlink()
    external = data + b"changed\n"

    def edit(_):
        path.write_bytes(external)
        return {"status": "UNMEASURED"}

    monkeypatch.setattr(write, "run_official_validator", edit)
    for _ in range(2):  # under the lock, then stale before the transaction starts
        with pytest.raises(WriteRefused, match="STALE_FILE"):
            apply_fix_plan(path, decision)
        assert not lock.exists() and path.read_bytes() == external
        assert not list(tmp_path.glob("*.tmp"))


def test_receipt_failure_restores_original(tmp_path, planned, monkeypatch):
    data, decision = planned
    path = tmp_path / "pcb.epcb2"
    path.write_bytes(data)

    def fail(*args):
        raise OSError("receipt failed")

    monkeypatch.setattr(write, "write_receipt", fail)
    with pytest.raises(OSError, match="receipt failed"):
        apply_fix_plan(path, decision)
    assert path.read_bytes() == data
    assert not list(tmp_path.glob("*.lock")) and not list(tmp_path.glob("*.tmp"))


def test_strict_schema_and_mil_path():
    line = build_slot_fill_line(Slot((0, 0), (2.54, 0), 2.54), 8, "0123456789abcdef")
    assert line.endswith("|\n")
    outer, inner = map(json.loads, line[:-2].split("||"))
    schema.validate_slot_fill_record(outer, inner)
    assert inner["path"][0][:5] == [0.0, -50.0, "L", 100.0, -50.0]
    for group in (False, True, 0.0, "0", 1):
        with pytest.raises(ValueError, match="groupId"):
            schema.validate_slot_fill_record(outer, dict(inner, groupId=group))
    for patch in ({"ticket": True}, {"ticket": 0}, {"id": "F"*16}, {"type": "SLOT"}):
        with pytest.raises(ValueError):
            schema.validate_slot_fill_record(outer | patch, inner)
    for patch in ({"width": False}, {"width": float("nan")}, {"width": -0.1}, {"locked": 0},
                  {"zIndex": 0}, {"layerId": 1}, {"fillStyle": "GRID"}, {"netName": None},
                  {"path": []}, {"path": [[0, 0, "L", 10, 0, 1, 10, 0.101, 0]]},
                  {"path": [0, 0, "C", 2, 4, 4, 2, 0, 0]}):
        with pytest.raises(ValueError):
            schema.validate_slot_fill_record(outer, inner | patch)
    schema.validate_slot_fill_record(outer, dict(inner, path=[[0, 0, "L", 10, 0, 1, 10, 0.1, 0]]))
    assert schema.run_official_validator(line) == {
        "status": "UNMEASURED", "code": "OFFICIAL_VALIDATOR_UNAVAILABLE"}


def test_cli_nested_failures_and_missing_client():
    for response in ({"ok": False, "value": {"ok": True}},
                     {"ok": True, "value": {"ok": False}}, {"ok": True}):
        assert native.probe_doctor(lambda argv: response)["status"] == "UNMEASURED"
    assert native.probe_doctor()["code"] == "CLI_NOT_INSTALLED"
    assert native.verify_with_native_policy("FAIL")["exit_code"] == 1
    assert native.verify_with_native_policy("PASS")["exit_code"] == 0
    assert native.verify_with_native_policy("UNMEASURED")["exit_code"] == 2
    for r in (native.verify_with_native_policy("FAIL", require_native_drc=True),
              native.native_compare_contract("FAIL")):
        assert r["exit_code"] == 2 and r["status"] == "UNMEASURED"
        assert r["reason"] == "CLI_NOT_INSTALLED" and r["geometry_status"] == "FAIL"


def test_optional_validator_bridge_uses_inner_json(tmp_path, monkeypatch):
    script = tmp_path / "validate.js"
    script.touch()
    monkeypatch.setenv("LCEDA_VALIDATE_JS", str(script))
    monkeypatch.setattr(schema.shutil, "which", lambda _: "node")

    def stub(argv, **kwargs):
        assert argv[:-1] == ["node", str(script), "--doc", "PCB", "FILL"]
        assert json.loads(argv[-1])["groupId"] == 0
        return subprocess.CompletedProcess(argv, 1, "", "groupId should be string")

    monkeypatch.setattr(schema.subprocess, "run", stub)
    line = build_slot_fill_line(Slot((0, 0), (5, 0), 1.2), 5, "f"*16)
    assert schema.run_official_validator(line)["status"] == "FAIL"


def test_drc_fingerprints_keep_multiplicity_and_distances():
    a = dict(ruleName="A", errorType="spacing", layerIds=[15, 2], obj1="x", obj2="y",
             position={"x": 2, "y": 3}, clearance=8)
    b = dict(a, ruleName="B")
    same = dict(a, layerIds=[2, 15], obj1="y", obj2="x", globalIndex=127)
    diff = native.diff_drc_violations([a, a, b], [same, b, b])
    assert diff["added"] == [b] and diff["removed"] == [a]
    assert diff["status"] == "FAIL" and diff["regression"]
    worse = dict(same, clearance=7)
    diff = native.diff_drc_violations([a, a], [worse, same])
    assert not diff["added"] and not diff["removed"]
    assert diff["worsened"] == [{"before": a, "after": worse}]
    assert native.diff_drc_violations([worse, a], [a, worse])["status"] == "PASS"
    assert native.diff_drc_violations([a], [dict(a, position={"x": 3, "y": 2})])["added"]
    incomplete = native.diff_drc_violations({"failedItems": 1, "violations": [a]}, [a])
    assert not incomplete["complete"] and incomplete["status"] == "UNMEASURED"


@pytest.mark.parametrize("state,failed,geometry,expected", [
    ("passed", 0, "PASS", 0), ("failed", 0, "PASS", 1), ("passed", 1, "PASS", 2),
    ("incomplete", 1, "FAIL", 1), ("passed", 0, "UNMEASURED", 2),
])
def test_stub_doctor_is_independent_of_drc(state, failed, geometry, expected):
    def stub(argv):
        value = {"ok": True}
        if argv[1] == "invoke":
            assert "checkDetailed" in argv[-1]
            value["drc"] = dict(state=state, violations=[], failedItems=failed, totalCount=0)
        return subprocess.CompletedProcess(argv, 0, json.dumps(dict(ok=True, value=value)))

    result = native.verify_with_native_policy(geometry, require_native_drc=True, runner=stub)
    assert result["exit_code"] == expected
    assert native.native_compare_contract("PASS", runner=stub)["status"] == "UNMEASURED"
