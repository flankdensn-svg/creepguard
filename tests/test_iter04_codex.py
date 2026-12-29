"""I04 regressions with synthetic PCB records and offline DRC evidence."""

import hashlib
import json

import pytest

from creepguard import native
from creepguard.domain import PairRule
from creepguard.log import parse_log
from creepguard.model import build_board
from creepguard.plan import PairTarget, plan_fix
from creepguard.rules import resolve_pair_thresholds
from creepguard.selector import UNRESOLVED, resolve_creepage
from creepguard.write import WriteRefused, apply_fix_plan


def rule(name, raw, state="NORMAL"):
    context = {} if raw is None else {"creepageDistance": raw}
    return "RULE", ["RULE", "CREEPAGE", name], dict(ruleState=state, ruleContext=context)


def selector(scope, name, order=1):
    return ("RULE_SELECTOR", ["RULE_SELECTOR", scope],
            dict(ruleKeyValue={"CREEPAGE": name}, ruleOrder=order))


def pcb(*records):
    lines = ['{"type":"DOCHEAD"}||{"uuid":"b","docType":"PCB"}|']
    for kind, key, data in [
        ("BOARD", "outline", dict(path=["R", -500, 600, 1000, 1200, 0, 0])),
        ("FILL", "left", dict(layerId=1, netName="L", path=["R", -122, 20, 40, 40, 0, 0])),
        ("FILL", "right", dict(layerId=1, netName="GND", path=["R", 82, 20, 40, 40, 0, 0])),
        *records,
    ]:
        lines.append(json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|")
    raw = ("\n".join(lines) + "\n").encode()
    return build_board(parse_log(raw).documents["b"]), raw


def target(a="L", b="GND", *, confirmed=True, clearance=4.0):
    pair = PairRule(f"net:{a}", f"net:{b}", "REINFORCED", basis="SPEC-HV-001",
                    spec_confirmed=confirmed, required_creepage_mm=6.0, required_clearance_mm=clearance)
    return PairTarget(a, b, resolve_pair_thresholds(pair, {"pollution_degree": 2}))


def plan(board, raw, *targets):
    return plan_fix(board, targets or target(), board_sha256=hashlib.sha256(raw).hexdigest())


def assert_refused(tmp_path, raw, decision, code):
    assert decision.status == "REFUSED" and code in decision.refusal_codes
    assert not decision.slots and not decision.writable()
    path = tmp_path / "main.epcb2"
    path.write_bytes(raw)
    with pytest.raises(WriteRefused, match="PLAN_NOT_WRITABLE"):
        apply_fix_plan(path, decision)
    assert path.read_bytes() == raw and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("scope", [
    "UNKNOWN", ["NET_CLASS", "mains"], ["NET"], ["NET", "L", "GND"],
    ["NET", ["L"]], ["NET", {"name": "L"}], ["NET", None], ["NET", True], ["NET", " "],
])
def test_unknown_scope_cannot_fall_back_or_write(tmp_path, scope):
    board, raw = pcb(rule("fallback", 10, "DEFAULT"), rule("strict", 40), selector(scope, "strict"))
    notes = []
    assert resolve_creepage(board.rules, board.rule_selectors, notes, net_names=("L", "GND")) is None
    assert notes[0].code == UNRESOLVED
    assert_refused(tmp_path, raw, plan(board, raw), UNRESOLVED)


@pytest.mark.parametrize("order", [0, 1, 2])
def test_only_unknown_scopes_that_can_win_or_tie_block(order):
    board, raw = pcb(rule("known", 10), rule("unknown", 40),
                     selector(["NET", "L"], "known"), selector(["NET", ["L"]], "unknown", order))
    notes = []
    chosen = resolve_creepage(board.rules, reversed(board.rule_selectors), notes, net_names=("L", "GND"))
    decision = plan(board, raw)
    if order <= 1:
        assert chosen is None and notes[0].code == UNRESOLVED
        assert UNRESOLVED in decision.refusal_codes and not decision.writable()
    else:
        assert not notes and chosen.rule_name == "known" and decision.writable()


def test_valid_net_miss_permits_default():
    board, raw = pcb(rule("fallback", 10, "DEFAULT"), rule("strict", 40),
                     selector(["NET", "OTHER"], "strict"))
    notes = []
    chosen = resolve_creepage(board.rules, board.rule_selectors, notes, net_names=("L", "GND"))
    assert not notes and chosen.rule_name == "fallback" and plan(board, raw).writable()


def test_direct_plan_checks_native_floor_for_every_pair(tmp_path):
    board, raw = pcb(
        ("FILL", "n", dict(layerId=1, netName="N", path=["R", -122, 260, 40, 40, 0, 0])),
        ("FILL", "lv", dict(layerId=1, netName="LV", path=["R", 82, 260, 40, 40, 0, 0])),
        rule("fallback", 10, "DEFAULT"), rule("strict", 40), selector(["NET", "LV"], "strict"))
    decision = plan(board, raw, target(), target("N", "LV"))
    assert_refused(tmp_path, raw, decision, "RULE_MISMATCH")
    assert not decision.before and not decision.after_worst
    assert any("N / LV" in d.message and "10.16 mm" in d.message and "6.0 mm" in d.message
               for d in decision.diagnostics)


@pytest.mark.parametrize("records", [
    [selector(["NET", "L"], "missing")],
    [rule("a", 10), rule("b", 12), selector(["NET", "L"], "a"), selector(["NET", "GND"], "b")],
    [rule("empty", None), selector("ALL", "empty")],
    [rule("negative", -1), selector("ALL", "negative")],
    [rule("strict", 40), selector("ALL", "strict", False)],
])
def test_direct_plan_refuses_unresolved_links_even_with_default(tmp_path, records):
    board, raw = pcb(rule("fallback", 10, "DEFAULT"), *records)
    assert_refused(tmp_path, raw, plan(board, raw), UNRESOLVED)


def test_default_alone_is_a_native_floor(tmp_path):
    board, raw = pcb(rule("strict", 40, "DEFAULT"))
    assert_refused(tmp_path, raw, plan(board, raw), "RULE_MISMATCH")


def test_explicit_zero_preserves_signature_and_independent_clearance(tmp_path):
    board, raw = pcb(rule("fallback", 40, "DEFAULT"), rule("zero", 0), selector(["NET", "L"], "zero"))
    decision = plan(board, raw)
    assert decision.writable() and any(d.code == "NATIVE_CREEPAGE_ZERO" for d in decision.diagnostics)
    assert decision.before[0].creepage.state == "FAIL"
    assert decision.after_worst[0].creepage.lower_mm >= 6.0
    assert decision.before[0].clearance.state == "PASS"
    assert decision.after_worst[0].clearance.lower_mm == decision.before[0].clearance.lower_mm
    unsigned = plan(board, raw, target(confirmed=False))
    assert_refused(tmp_path, raw, unsigned, "SPEC_UNCONFIRMED")
    air = plan(board, raw, target(clearance=5.0))
    assert air.refusal_codes == ("CLEARANCE_FAIL",) and not air.writable()


def compare(before, after):
    return native.native_compare_contract(
        "PASS", board_uuid="b", conductor_pairs=[("L", "GND")],
        before_sha256="a" * 64, after_sha256="b" * 64,
        geometry_rules={"L->GND": 6.0}, native_rules={"GND->L": 6.0},
        before_distances=[4.2], after_distances=[6.9], slots_retained=True,
        manufacturing_hashes={"drill": "c" * 64}, manufacturing_slots_verified=True,
        before_items=before, after_items=after, evidence_kind="OFFLINE_STUB",
        runner=lambda argv: {"ok": True, "value": {"connected": True}})


@pytest.mark.parametrize("bad", [
    "", "abc", b"", True, 123, None, set(), [123], (False,), {"items": ""}, {"violations": [123]},
])
def test_invalid_drc_evidence_is_incomplete(bad):
    assert native._items(bad) == ([], False)
    for before, after in ((bad, []), ([], bad)):
        diff = native.diff_drc_violations(before, after)
        assert diff["complete"] is False and diff["status"] == "UNMEASURED"
        result = compare(before, after)
        assert result["reason"] == "DRC_INCOMPLETE" and result["exit_code"] == 2


def test_empty_drc_inputs_and_missing_client(monkeypatch):
    assert native._items([]) == ([], True)
    assert compare([], ())["status"] == "PASS"
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    for result in (native.verify_with_native_policy("FAIL", require_native_drc=True),
                   native.native_compare_contract("FAIL", before_items="", after_items=[])):
        assert result["reason"] == "CLI_NOT_INSTALLED" and result["exit_code"] == 2
        assert result["status"] == "UNMEASURED" and result["geometry_status"] == "FAIL"


def test_malformed_check_detailed_rows_are_incomplete():
    def stub(argv):
        value = {"ok": True}
        if argv[1] == "invoke":
            value.update(sessionId="s", boardUuid="b", projectPath="fixture", docSynced=True,
                         drc=dict(state="failed", failedItems=0, totalCount=1, violations=[123]))
        return {"ok": True, "value": value}

    result = native.verify_with_native_policy("PASS", require_native_drc=True, runner=stub,
                                              expected_project_path="fixture", expected_board_uuid="b",
                                              session_id="s")
    assert result["reason"] == "DRC_INCOMPLETE" and result["exit_code"] == 2
