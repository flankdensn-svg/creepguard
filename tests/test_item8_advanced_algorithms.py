"""Item 8. Analytic geometry and synthetic, offline planning only. Distances in mm."""

import json
import math
from dataclasses import asdict, replace
from itertools import product
from time import perf_counter

import pytest
from shapely.geometry import LineString, box

from creepguard import cli, creep, native, plan
from creepguard.air import Capsule, Circle
from creepguard.creep import SlotInput, evaluate_creepage_envelope, measure_pair_both_distances
from creepguard.domain import PairRule
from creepguard.fab import FabProfile
from creepguard.log import parse_log
from creepguard.model import BoardIR, CopperFeature
from creepguard.plan import OFFSET_STRESS_DISCLAIMER, PairTarget, Slot, analyze_slot_position_sensitivity
from creepguard.receipt import read_receipt
from creepguard.rules import resolve_pair_thresholds, trace_pair_thresholds
from creepguard.units import mm_to_pcb
from test_cli_mcp_html import project_at


LEFT, RIGHT = Circle((-4, 0), 1), Circle((4, 0), 1)
BOARD = box(-15, -15, 15, 15)
SLOT = Slot((0, -2.4), (0, 2.4), 1.6)


def _truth(h, width, offset):
    if width < 1:  # PD2 dust bridge
        return 6.0
    # The shortest route uses the nearer cap. Each tangent from a pad centre
    # loses one pad radius, then follows half of the symmetric contact arc.
    y, r = h - abs(offset), width / 2
    d = math.hypot(4, y)
    angle = math.atan2(y, 4) + math.asin(r / d)
    return 2 * (math.sqrt(d*d - r*r) - 1 + r * angle)


def test_60_geometries_120_states():
    cases = list(product((2.20, 2.40, 2.50, 2.60), (1.05, 1.20, 1.40, 1.60, 1.80), (0, 0.15, 0.20)))

    def study(**options):
        start = perf_counter()
        states = {}
        for h, w, off in cases:
            slot = SlotInput("cut", LineString([(0, -h + off), (0, h + off)]), w, True)
            air, n, worst = measure_pair_both_distances(
                LEFT, RIGHT, BOARD, [slot], 1.0, required_creepage_mm=8, **options)
            assert air.lower_mm == air.upper_mm == 6
            for m, width in ((n, w), (worst, w - 0.2)):
                truth = _truth(h, width, off)
                assert m.lower_mm <= truth <= m.upper_mm, (h, w, off, m, truth)
                if m.state != "UNMEASURED":
                    assert m.state == ("PASS" if truth >= 8 else "FAIL")
                states[h, w, off, m.mode] = m
        return states, perf_counter() - start

    coarse, old_seconds = study(adaptive_refine=False)
    adaptive, seconds = study()
    unresolved = {k for k, m in coarse.items() if m.state == "UNMEASURED"}
    refined = {k for k, m in adaptive.items() if any(d.code == "ADAPTIVE_REFINED" for d in m.diagnostics)}
    assert len(coarse) == len(adaptive) == 120
    assert len(unresolved) == 4 and refined == unresolved
    assert all(m.state != "UNMEASURED" for m in adaptive.values())
    for key, m in adaptive.items():
        if key not in refined:
            assert m == coarse[key]
        else:
            assert coarse[key].lower_mm <= m.lower_mm <= m.upper_mm <= coarse[key].upper_mm
            assert [d.code for d in m.diagnostics] == ["ADAPTIVE_REFINED"]
            assert "64 segments" in m.diagnostics[0].message
    print(f"Item 8 120/120 enclosed, UNMEASURED {len(unresolved)} -> 0, refined={len(refined)}, "
          f"off={old_seconds:.6f}s default={seconds:.6f}s")


def test_segment_caps_and_borderline_only(monkeypatch):
    cut = SlotInput("cut", Capsule((0, -2.25), (0, 2.55), 0.7), 1.4)
    seen = []
    bounds = creep._bounds

    def counted(geom, n, shrink=0.0):
        if geom is LEFT:
            seen.append(n)
        return bounds(geom, n, shrink)

    monkeypatch.setattr(creep, "_bounds", counted)
    for req in (None, 7, 9):
        seen.clear()
        m = evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [cut], required_mm=req)
        assert not m.diagnostics and seen == [32]
    seen.clear()
    capped = evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [cut], required_mm=_truth(2.4, 1.4, 0.15),
                                        max_segments=32, max_interval_mm=0.001)
    assert seen == [32] and capped.state == "UNMEASURED"
    assert [d.code for d in capped.diagnostics] == ["INTERVAL_NOT_CONVERGED"]
    seen.clear()
    extended = evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [cut], required_mm=8,
                                          max_segments=32, refine_max_segments=128, max_interval_mm=0.001)
    assert seen == [32, 64] and extended.state == "PASS"
    assert [d.code for d in extended.diagnostics] == ["ADAPTIVE_REFINED", "INTERVAL_NOT_CONVERGED"]


def _circular_board():
    board = BoardIR("b", "synthetic", 0, 0, BOARD)
    for net, disk in (("A", LEFT), ("B", RIGHT)):
        feature = CopperFeature(1, net, disk.axis.buffer(1), "EXPOSED", net, "PAD")
        feature.circle = disk
        board.copper.append(feature)
    rule = PairRule("net:A", "net:B", "REINFORCED", basis="SYNTHETIC", spec_confirmed=True,
                    required_creepage_mm=8.0, required_clearance_mm=4.0)
    return board, PairTarget("A", "B", resolve_pair_thresholds(rule, {"pollution_degree": 2}))


def test_offset_collapse_and_continuous_lower_bound():
    board, target = _circular_board()
    report = analyze_slot_position_sensitivity(board, target, [SLOT], offset_mm=0.20)
    json.dumps(report, allow_nan=False)
    assert report["baseline_passed"] and not report["all_probes_passed"]
    assert report["baseline_obstacle_codes"] == []
    assert report["baseline_min_margin_mm"] > 0
    assert report["collapsed_directions"] == ["axial+", "axial-"]
    assert report["worst_direction"] in report["collapsed_directions"]
    assert "不等同于连续全方向最坏证明" in report["disclaimer"] == OFFSET_STRESS_DISCLAIMER
    axial, reverse, lateral, opposite = report["probes"]
    assert [p["shift_mm"] for p in report["probes"]] == [[0, 0.2], [0, -0.2], [-0.2, 0], [0.2, 0]]
    exact = _truth(2.4, 1.4, 0.2)
    assert exact == pytest.approx(7.942, abs=0.0005)
    for p in (axial, reverse):
        assert not p["obstacle_codes"] and not p["passed"]
        assert p["worst_creepage_lower_mm"] <= exact <= p["worst_creepage_upper_mm"] < 8
        assert p["nominal_creepage_lower_mm"] > 8
        assert p["min_margin_mm"] == pytest.approx(report["min_probe_margin_mm"])
    assert lateral["passed"] and opposite["passed"]
    cut = SlotInput("cut", SLOT.axis, 1.6, True, position_err_mm=0.2)
    _, n, w = measure_pair_both_distances(LEFT, RIGHT, BOARD, [cut], required_creepage_mm=8)
    assert n.lower_mm == report["baseline_nominal_creepage_lower_mm"]
    assert w.effective_slot_ids == ("cut",) and w.crossed_slot_ids == ("cut",)
    assert w.lower_mm <= _truth(2.4, 1.0, 0) <= w.upper_mm < exact
    assert all(w.lower_mm <= p["worst_creepage_upper_mm"] for p in report["probes"])
    core = analyze_slot_position_sensitivity(board, target, [SLOT], fab=FabProfile(position_err_mm=0.2))
    assert not core["baseline_passed"] and not core["collapsed_directions"]
    assert core["baseline_worst_creepage_lower_mm"] == w.lower_mm
    print("Item 8 offset", report["baseline_worst_creepage_lower_mm"], report["baseline_worst_creepage_upper_mm"],
          "axial", axial["worst_creepage_lower_mm"], axial["worst_creepage_upper_mm"], "truth", exact,
          "lateral", lateral["worst_creepage_lower_mm"], lateral["worst_creepage_upper_mm"],
          "core", w.lower_mm, w.upper_mm)


@pytest.mark.parametrize("shape", [
    Circle((0, 0), 0.8), Capsule(SLOT.start, SLOT.end, 0.8), box(-0.8, -2, 0.8, 2),
    box(-0.3, -2, 0.3, 2).union(box(0, 1.4, 1, 2)),
])
def test_eroded_core_can_disappear(shape):
    cut = SlotInput("gone", shape, 1.6, width_tol_mm=0, position_err_mm=0.8)
    assert all(g.is_empty for g in creep._bounds(shape, 32, 0.8))
    m = evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [cut], mode="worst_case", required_mm=8)
    assert m.state == "FAIL" and m.lower_mm == pytest.approx(6) and m.upper_mm == pytest.approx(6)
    assert m.crossed_slot_ids == m.effective_slot_ids == ("gone",)
    assert not m.bridged_slot_ids and not m.detoured_slot_ids and not m.diagnostics


def test_exact_decimal_collapse_cannot_leave_a_thin_wall():
    # 0.10 + 0.70 = 0.80 mm, exactly the cutter radius. Even a one-ulp
    # residual would force a detour and turn this 6 mm path into a false pass.
    cut = SlotInput("cut", SLOT.axis, 1.6, True, width_tol_mm=0.2, position_err_mm=0.7)
    m = evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [cut], mode="worst_case", required_mm=7)
    assert m.state == "FAIL" and (m.lower_mm, m.upper_mm) == pytest.approx((6, 6))
    assert m.crossed_slot_ids == ("cut",) and not m.detoured_slot_ids


def test_inputs_and_empty_batch():
    board, target = _circular_board()
    for v in (True, 0, -1, math.nan, math.inf, "1"):
        with pytest.raises(ValueError):
            measure_pair_both_distances(LEFT, RIGHT, BOARD, refine_interval_mm=v)
        with pytest.raises(ValueError):
            analyze_slot_position_sensitivity(board, target, [SLOT], offset_mm=v)
        if v != 0:
            with pytest.raises(ValueError):
                evaluate_creepage_envelope(LEFT, RIGHT, BOARD, [SlotInput("x", BOARD, 1.6, position_err_mm=v)])
    for cap in (31, 32.0, True):
        with pytest.raises(ValueError):
            evaluate_creepage_envelope(LEFT, RIGHT, BOARD, refine_max_segments=cap)
    with pytest.raises(ValueError):
        plan.plan_fix(board, target, board_sha256="0"*64, profile="unknown")
    empty = analyze_slot_position_sensitivity(board, target, [])
    assert not empty["probes"] and not empty["baseline_passed"] and not empty["all_probes_passed"]
    severed = analyze_slot_position_sensitivity(board, target, [Slot((0, -20), (0, 20), 1.6)])
    assert not severed["baseline_passed"] and severed["baseline_worst_creepage_upper_mm"] is None
    json.dumps(severed, allow_nan=False)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    monkeypatch.delenv("LCEDA_VALIDATE_JS", raising=False)
    monkeypatch.delenv("CREEPGUARD_VALIDATE_JS", raising=False)
    root, _, config = project_at(tmp_path / "board")
    text = config.read_text(encoding="utf-8").replace("creepage_mm = 6.0", "creepage_mm = 6.35")
    config.write_text(text.replace("clearance_mm = 4.0", "clearance_mm = 3.8"), encoding="utf-8")
    return root


def test_offset_moves_whole_batch_and_reuses_air_checks(project, monkeypatch):
    a = cli.assess(project)
    t, = a.targets
    other = replace(t, net_a=t.net_b, net_b=t.net_a, air_tol_mm=0.3)
    primary, remote = Slot((0, -3), (0, 3), 1.2), Slot((3, 6), (9, 6), 1.2)
    # Equal lengths, reversed input. Only the remote slot hits the protected
    # region when the batch moves along the canonical primary's positive axis.
    path = ["R", *map(mm_to_pcb, (5, 7.8, 1, 1)), 0, 0]
    record = '{"type":"REGION","id":"keep"}||' + json.dumps(dict(regionType="PROHIBIT", path=[path])) + '|'
    doc = parse_log(a.source.read_bytes() + b"\n" + record.encode()).documents[a.board.board_uuid]
    calls = []
    compute = plan.compute_clearance

    def counted(*args, **kwargs):
        calls.append(kwargs["net_a"])
        return compute(*args, **kwargs)

    monkeypatch.setattr(plan, "compute_clearance", counted)
    report = analyze_slot_position_sensitivity(a.board, iter([t, other]), iter([remote, primary]), document=doc)
    assert calls == [t.net_a, other.net_a]
    assert report["baseline_passed"] and report["baseline_net_a"] == other.net_a
    assert report["baseline_min_margin_mm"] == pytest.approx(0.1)
    assert all(len(p["targets"]) == 2 for p in report["probes"])
    axial = report["probes"][0]
    assert axial["shift_mm"] == [0, 0.2] and axial["obstacle_codes"] == ["KEEP_OUT"]
    assert not axial["passed"] and all(row["passed"] for row in axial["targets"])
    assert report["collapsed_directions"] == ["axial+"]


def test_profiles_shorten_without_breaking_either_mode(project):
    a = cli.assess(project)
    default = a.plan()
    cut, balanced = (a.plan(profile=name) for name in ("min_cut", "balanced"))
    assert default.rules_snapshot == {"fab": asdict(a.fab), "targets": [
        dict(net_a=t.net_a, net_b=t.net_b, layer_id=t.layer_id, air_tol_mm=t.air_tol_mm,
             thresholds=trace_pair_thresholds(t.thresholds)) for t in a.targets]}
    assert len({default.plan_id, cut.plan_id, balanced.plan_id}) == 3
    air_bound = default.before[0].clearance.lower_mm - a.targets[0].thresholds.clearance.required_mm
    assert balanced.alternatives[0]["min_worst_margin_mm"] >= min(0.25, air_bound)
    for name, decision in zip(plan.PLAN_PROFILES, (default, cut, balanced), strict=True):
        assert decision.writable()
        assert all(p.passed and p.creepage.path_points_mm for p in (*decision.after_worst, *decision.after_nominal))
        assert decision.counterfactuals[0].omitted_slot == decision.slots[0]
        assert decision.counterfactuals[0].without_worst == decision.before
        best = decision.alternatives[0]
        assert best["slots"] == [asdict(s) for s in decision.slots]
        assert best["total_length_mm"] == pytest.approx(sum(s.axis.length + s.width_mm for s in decision.slots))
        if name != "max_margin":
            assert decision.rules_snapshot == dict(default.rules_snapshot, profile=name)
            assert best["total_area_mm2"] < default.alternatives[0]["total_area_mm2"]
            assert best["total_length_mm"] < default.alternatives[0]["total_length_mm"]
        print("Item 8", name, best)


def test_wide_finalist_can_narrow_and_trim_both_tips(project, monkeypatch):
    a = cli.assess(project)
    wide = Slot((0, -4), (0, 4), 1.6)
    monkeypatch.setattr(plan, "_candidates", lambda *_: [wide])
    assert a.plan().slots == (wide,)
    for profile in ("min_cut", "balanced"):
        decision = a.plan(profile=profile)
        shortened, = decision.slots
        assert decision.writable() and shortened.width_mm == 1.2
        assert shortened.start[1] > wide.start[1] and shortened.end[1] < wide.end[1]
        assert shortened.axis.length >= 0.5
        assert decision.alternatives[0]["min_worst_margin_mm"] >= (0 if profile == "min_cut" else 0.25)


def test_min_cut_cli_preview_apply_and_verify(project, capsys):
    args = ["fix", str(project), "--profile", "min_cut"]
    assert cli.main([*args, "--offset-stress", "0.20", "--dry-run", "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert "length=" in text and "不代表板件机械刚度认证" in text and OFFSET_STRESS_DISCLAIMER in text
    assert all(k in text for k in ("0.200 mm", "基线=PASS", "失效方向", "axial+", "axial-", "lateral+", "lateral-"))
    assert cli.main([*args, "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["status"] == "APPLIED" and "sensitivity" not in applied
    receipt = read_receipt(applied["receipt"])
    assert receipt.rules_snapshot["profile"] == "min_cut"
    assert cli.main(["verify", str(project), "--receipt", applied["receipt"]]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["geometry"] == "PASS" and "RULE_SNAPSHOT_MISMATCH" not in checked["codes"]
    with (project / "creepguard.toml").open("a", encoding="utf-8") as f:
        f.write("\n[fab]\nposition_err_mm = 0.20\n")
    changed = cli.verify(project, receipt=applied["receipt"])
    assert "RULE_SNAPSHOT_MISMATCH" in changed["codes"]
    assert changed["diff"]["after"][0]["worst"]["state"] == "FAIL"


def test_cli_rejects_bad_stress(capsys):
    for value in ("0", "-0.2", "nan", "inf"):
        with pytest.raises(SystemExit) as exc:
            cli.main(["fix", ".", "--offset-stress", value])
        assert exc.value.code == 64 and "--offset-stress" in capsys.readouterr().err
