"""I06 regressions on synthetic inputs only."""

import json
import math
import shutil
from pathlib import Path

import pytest
from shapely.geometry import Point

from creepguard import air, cli, creep, plan, report, write
from creepguard.log import parse_log
from creepguard.model import build_board
from creepguard.units import mm_to_pcb

RELAY = Path(__file__).resolve().parents[1] / "benchmarks/synthetic/relay_220v_control"
ANGLE = math.pi / 64


def _row(kind, ident, **data):
    return json.dumps({"type": kind, "id": ident}) + "||" + json.dumps(data) + "|\n"


def _pad(net, x, y, **kwargs):
    return _row("PAD", net, layerId=1, netName=net, centerX=mm_to_pcb(x), centerY=mm_to_pcb(y),
                defaultPad=dict(padType="ELLIPSE", width=mm_to_pcb(2), height=mm_to_pcb(2)), **kwargs)


def _round_project(root, **pad_options):
    (root / "pcb").mkdir()
    (root / "board.eprj3").write_text('{"evidence_kind":"SYNTHETIC"}', encoding="utf-8")
    (root / "creepguard.toml").write_text("""
[standard]
pollution_degree = 2
[domains.primary]
category = "MAINS_HV"
nets = ["A"]
[domains.secondary]
category = "SELV"
nets = ["B"]
[[pairs]]
a = "net:A"
b = "net:B"
insulation = "REINFORCED"
basis = "SYNTHETIC I06"
spec_confirmed = true
required_creepage_mm = 4.0
required_clearance_mm = 4.0
""", encoding="utf-8")
    source = root / "pcb/main.epcb2"
    data = (_row("DOCHEAD", "head", docType="PCB", uuid="b")
            + _row("BOARD", "board", path=["R", -500, 500, 1000, 1000, 0, 0])
            + _pad("A", 0, 0, **pad_options)
            + _pad("B", 5.999 * math.cos(ANGLE), 5.999 * math.sin(ANGLE)))
    source.write_bytes(data.encode())
    return source


def test_oblique_disks_fail_clearance_at_every_entry(tmp_path, capsys):
    source = _round_project(tmp_path)
    original = source.read_bytes()
    a = cli.assess(tmp_path)
    left, right = a.board.copper
    assert left.geom.distance(right.geom) > 4  # The old inscribed chords missed this violation.
    assert left.circle == air.Circle((0, 0), 1)
    assert right.circle.radius_mm == 1
    finding, = a.findings
    assert finding["air"]["state"] == "FAIL" and "CLEARANCE_FAIL" in a.codes
    for key in ("creep", "worst"):
        assert finding[key]["L"] < 3999 < finding[key]["U"]
        assert finding[key]["state"] == "UNMEASURED"

    decision = a.plan()
    assert decision.refusal_codes == ("CLEARANCE_FAIL",)
    assert not decision.writable() and not decision.slots
    gap = decision.before[0].clearance
    assert gap.lower_mm == gap.upper_mm == pytest.approx(3.999)
    assert math.dist(gap.point_a, gap.point_b) == pytest.approx(3.999)
    assert (gap.source_a, gap.source_b) == ("PAD:A", "PAD:B")
    with pytest.raises(write.WriteRefused, match="PLAN_NOT_WRITABLE"):
        write.apply_fix_plan(source, decision)
    assert cli.main(["fix", str(tmp_path), "--apply"]) == 1
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "REFUSED" and "CLEARANCE_FAIL" in response["codes"]
    assert source.read_bytes() == original

    slider = report.build_slider_payload(a.board, a.targets[0], plan.Slot((-6, -2), (-6, 2), 1.2))
    assert slider["base"]["creep"] == finding["creep"]
    assert slider["base"]["air"] == finding["air"]
    assert all(row[mode]["air"] == finding["air"] for row in slider["rows"] for mode in ("nom", "min"))

    # A swept cutter must also respect the unsampled edge of a round pad.
    tip = (-2.0996 * math.cos(ANGLE), -2.0996 * math.sin(ANGLE))
    slot = plan.Slot(tip, (-4, tip[1]), 1.2)
    assert slot.axis.distance(left.geom) > 1.1
    assert "COPPER_HIT" in plan.slot_refusal_codes(a.board, [slot])


def test_mixed_net_and_mirrored_round_footprint():
    # Bottom placement reflects (1, 2), rotates by 90 degrees, then translates to (0, 0).
    data = (_row("DOCHEAD", "head", docType="FOOTPRINT", uuid="fp") + _pad("A", 1, 2)
            + _row("DOCHEAD", "head", docType="PCB", uuid="b")
            + _row("BOARD", "board", path=["R", -500, 500, 1000, 1000, 0, 0])
            + _row("COMPONENT", "U1", layerId=2, angle=90, footprintUuid="fp",
                   x=mm_to_pcb(-2), y=mm_to_pcb(-1))
            + _row("VIA", "via", viaDiameter=mm_to_pcb(2), netName="B",
                   x=mm_to_pcb(5.999 * math.cos(ANGLE)), y=mm_to_pcb(5.999 * math.sin(ANGLE)))
            + _row("FILL", "disk", layerId=2, netName="B", path=["CIRCLE", 380, 0, mm_to_pcb(1)])
            + _row("FILL", "far", layerId=2, netName="A", path=["R", -400, 100, 20, 20, 0, 0]))
    docs = parse_log(data.encode()).documents
    board = build_board(docs["b"], docs)
    assert not board.diagnostics
    a, b = (air._net_copper(board.copper, net, 2) for net in ("A", "B"))
    assert a.circles == (air.Circle((0, 0), 1),) and len(b.circles) == 2
    gap, nominal, worst = creep.measure_pair_both_distances(
        a, b, board.outline, layer_id=2, net_a="A", net_b="B", required_clearance_mm=4)
    gap = air._attribute_clearance(gap, board.copper)
    assert gap.lower_mm == pytest.approx(3.999) and gap.state == "FAIL"
    assert (gap.source_a, gap.source_b) == ("U1.A", "VIA:via")
    for path in (nominal, worst):
        assert path.lower_mm < 3.999 < path.upper_mm


def test_round_pad_keeps_outer_rim_and_excludes_offset_drill(tmp_path):
    hole = dict(holeType="ROUND", width=mm_to_pcb(0.4), height=mm_to_pcb(0.4))
    _round_project(tmp_path, plated=True, hole=hole, padOffsetX=mm_to_pcb(0.3), padAngle=90)
    a = cli.assess(tmp_path)
    decision = a.plan()
    assert decision.refusal_codes == ("CLEARANCE_FAIL",)
    assert decision.before[0].clearance.lower_mm == pytest.approx(3.999)
    terminal = air._net_copper(a.board.copper, "A", 1)
    inner, outer = creep._bounds(terminal, 32)
    assert inner.covers(Point(0, 0)) and not outer.covers(Point(0, 0.3))
    # At a bore chord midpoint the restrictive set excludes more, not less.
    near_bore = Point(0.2 * math.cos(math.pi / 32), 0.3 + 0.2 * math.sin(math.pi / 32))
    assert outer.covers(near_bore) and not inner.covers(near_bore)


def _uncached_batch(board, pairs, existing, fab, slots):
    """Reference the pre-I06 full measurement for the polygonal relay fixture."""
    cuts = existing + [creep.SlotInput(f"new-{i}", s.axis, s.width_mm, True, fab.slot_width_tol_mm)
                       for i, s in enumerate(slots, 1)]
    nominal, worst, margins = [], [], []
    for pair in pairs:
        t = pair.target
        req = t.thresholds
        gap, n, w = creep.measure_pair_both_distances(
            pair.a.geom, pair.b.geom, board.outline, cuts, req.x_groove.required_mm,
            required_clearance_mm=req.clearance.required_mm,
            required_creepage_mm=req.creepage.required_mm, layer_id=t.layer_id,
            net_a=t.net_a, net_b=t.net_b, tol_mm=t.air_tol_mm,
            source_a=pair.air.source_a, source_b=pair.air.source_b)
        nominal.append(plan.PairCheck(gap, n))
        worst.append(plan.PairCheck(gap, w))
        margins.append(min(gap.lower_mm - req.clearance.required_mm,
                           min(n.lower_mm, w.lower_mm) - req.creepage.required_mm))
    return plan._Batch(slots, tuple(nominal), tuple(worst), tuple(margins))


def test_relay_clearance_once_per_target(monkeypatch, capsys):
    a = cli.assess(RELAY)
    calls = []
    solve = air.compute_clearance

    def counted(*args, **kwargs):
        calls.append((kwargs["net_a"], kwargs["net_b"], kwargs["layer_id"]))
        return solve(*args, **kwargs)

    for module in (air, creep, plan):
        monkeypatch.setattr(module, "compute_clearance", counted)
    actual = a.plan()
    assert len(calls) == len(a.targets) == 12
    assert calls == [(t.net_a, t.net_b, t.layer_id) for t in a.targets]
    assert actual.writable() and len(actual.alternatives) == 3
    for checks in (actual.before_nominal, actual.after_nominal, actual.after_worst):
        assert all(p.clearance is q.clearance for p, q in zip(actual.before, checks, strict=True))

    calls.clear()
    monkeypatch.setattr(plan, "_measure", _uncached_batch)
    reference = a.plan()
    # Priority 1 added max(0.5, span) candidate length in plan._candidates(),
    # raising the uncached reference count from 456 to 588 while cached stays 12.
    assert len(calls) == 588
    assert actual.plan_id == reference.plan_id
    assert actual.alternatives == reference.alternatives
    assert actual == reference  # Both modes, all contacts, paths and counterfactuals.
    with capsys.disabled():
        print("I06 relay", actual.plan_id, "clearance 588 -> 12")


@pytest.mark.parametrize("changed", ["creepguard.toml", "sch/main/1.esch2"])
def test_changed_input_during_locked_validation(tmp_path, monkeypatch, capsys, changed):
    root = shutil.copytree(RELAY, tmp_path / RELAY.name)
    source = root / "pcb/main.epcb2"
    original = source.read_bytes()
    other = root / changed
    edited = other.read_bytes() + b"\n"

    def concurrent_edit(_):
        assert source.with_name(source.name + ".lock").is_file()
        assert list(source.parent.glob("*.tmp"))
        other.write_bytes(edited)
        return {"status": "UNMEASURED"}

    monkeypatch.setattr(write, "run_official_validator", concurrent_edit)
    code = cli.main(["fix", str(root), "--apply"])
    response = json.loads(capsys.readouterr().out)
    assert other.read_bytes() == edited
    assert code == response["exit"] == 2 and response["codes"] == ["STALE_FILE"]
    assert response["status"] == "REFUSED" and source.read_bytes() == original
    assert not list(root.rglob("*.lock")) and not list(root.rglob("*.tmp"))
    assert not list(root.rglob("receipt.json"))
