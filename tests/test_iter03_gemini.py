"""I03 regressions for pour ownership and numbered isolation barriers."""

import hashlib
import json
from pathlib import Path

import pytest

from creepguard.domain import PairRule, build_domain_model
from creepguard.log import parse_log
from creepguard.model import SchPart, SchPin, SchematicIR, SchWire, build_board, build_boards
from creepguard.plan import PairTarget, plan_fix
from creepguard.reader import load_project
from creepguard.rules import resolve_pair_thresholds
from creepguard.write import WriteRefused, apply_fix_plan


CACHE = Path(__file__).resolve().parents[1] / "benchmarks" / "real_projects" / "cache"
PARENT = ["R", 300, 100, 100, 100, 0, 0]
OUTSIDE = "POURED_OUT_OF_PARENT"


def pcb(*fills, right=500, holes=()):
    lines = ['{"type":"DOCHEAD"}||{"uuid":"b","docType":"PCB","editVersion":"4.1.140"}|']
    for kind, key, data in [
        ("BOARD", "outline", dict(path=["R", -500, 600, right + 500, 1200, 0, 0])),
        ("FILL", "left", dict(layerId=1, netName="L", path=["R", -122, 20, 40, 40, 0, 0])),
        ("FILL", "right", dict(layerId=1, netName="GND", path=["R", 82, 20, 40, 40, 0, 0])),
        ("POUR", "p07", dict(layerId=2, netName="GND", path=[PARENT, *holes])),
        ("POURED", ["POURED", "p07"], dict(pourFill=fills)),
    ]:
        lines.append(json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|")
    return ("\n".join(lines) + "\n").encode()


def circle(x=35, y=5, radius=2):
    return dict(path=[["CIRCLE", x, y, radius]])


@pytest.mark.parametrize("scale", [1, 10])
def test_poured_ownership_and_write_gate(tmp_path, scale):
    path = tmp_path / "main.epcb2"
    path.write_bytes(pcb(circle(35 * scale, 5 * scale, 2 * scale)))
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    board = build_board(parse_log(raw, path.name).documents["b"])
    feature, = (c for c in board.copper if c.source_type == "POURED")
    assert feature.geom.centroid.x == pytest.approx(8.89 * scale)
    assert feature.geom.bounds == pytest.approx(tuple(v * scale for v in (8.382, 0.762, 9.398, 1.778)))

    rule = PairRule("net:L", "net:GND", "REINFORCED", basis="SPEC-HV-001", spec_confirmed=True,
                    required_creepage_mm=6.0, required_clearance_mm=4.0)
    target = PairTarget("L", "GND", resolve_pair_thresholds(rule, {"pollution_degree": 2}))
    plan = plan_fix(board, target, board_sha256=digest)
    if scale == 1:
        assert not board.diagnostics
        assert plan.status == "PLANNED" and plan.writable()
    else:
        note, = board.diagnostics
        assert (note.code, note.source, note.line_no) == (OUTSIDE, path.name, 6)
        assert all(s in note.message for s in ("p07", "POUR contour", "BOARD outline",
                                               "bounds_mm", "83.82", "93.98"))
        assert plan.status == "REFUSED" and plan.refusal_codes == (OUTSIDE,)
        assert not plan.writable() and not plan.slots
        with pytest.raises(WriteRefused, match="PLAN_NOT_WRITABLE"):
            apply_fix_plan(path, plan)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("right,boundary", [(500, "POUR contour"), (360, "BOARD outline")])
def test_poured_tolerance_applies_to_full_geometry(right, boundary):
    # Only the rim crosses the limiting contour. The centre stays inside.
    edge = min(400, right) / 10
    for excess_mm in (0.009, 0.011):
        raw = pcb(circle(edge - 2 + excess_mm / 0.254), right=right)
        board = build_board(parse_log(raw).documents["b"])
        if excess_mm < 0.01:
            assert not board.diagnostics
        else:
            note, = board.diagnostics
            assert note.code == OUTSIDE and boundary in note.message
            assert ("BOARD outline" in note.message) == (right == 360)
            assert ("POUR contour" in note.message) == (right == 500)


def test_poured_checks_stroke_width_and_parent_holes():
    stroke = dict(path=[[39.5, 2, "L", 39.5, 8]], fill=False, strokeWidth=1.2)
    for raw in (pcb(circle(), stroke), pcb(circle(), holes=[["R", 340, 60, 20, 20, 0, 0]])):
        board = build_board(parse_log(raw).documents["b"])
        note, = board.diagnostics
        assert note.code == OUTSIDE and "POUR contour" in note.message


@pytest.mark.parametrize("name,count", [("DSP_C2000", 25), ("Loop0", 42), ("DigitalCurrentPower", 18)])
def test_real_poured_no_false_positives(name, count):
    path = CACHE / f"{name}.epro2"
    if not path.is_file():
        pytest.skip(f"no local cache for {name}")
    project = load_project(path)
    matched = 0
    for board in build_boards(project):
        doc = project.documents[board.board_uuid]
        parents = {r.normalized_id for r in doc.of_type("POUR")}
        cached = {r.normalized_id for r in doc.of_type("POURED") if r.key[1] in parents}
        assert {c.source_id for c in board.copper if c.source_type == "POURED"} == cached
        assert not [d for d in board.diagnostics if d.code == OUTSIDE]
        matched += len(cached)
    assert matched == count


def isolator(model, size):
    pins = [SchPin(str(i), "IO", 0 if i <= size // 2 else 10, min(i, size + 1 - i), f"N{i}")
            for i in range(1, size + 1)]
    return SchPart("u", "U1", model, model, "", pins[::2] + pins[1::2], {}, 0, 0)


CASES = [("ISO1640", 8), ("UCC21520", 16), ("B0505S", 4), ("LTV-817", 4)]


@pytest.mark.parametrize("model,size", CASES + [
    ("PC817", 4), ("EL817C", 4), ("TLP291", 4), ("TLP521", 4), ("MOC3021", 6), ("MOC3063", 6),
    ("ISO1540", 8), ("ISO1640", 16), ("ISO7721", 8), ("ISO7731", 16), ("ISO7741", 16),
    ("ADuM1201", 8), ("ADuM1401", 16), ("CA-IS3741", 16), ("NSI8221", 8),
    ("Si8233", 16), ("NSI6602", 16), ("B1205S", 4), ("HLK-PM01", 4),
])
def test_numbered_sides_and_wire_bypass(model, size):
    page = SchematicIR("p", "", [isolator(model, size)])
    half = size // 2
    graph = build_domain_model(page)
    edge, = graph.edges
    assert not graph.bypass_shorts and edge.state == "DECLARED"
    assert set(edge.side_a_nets) == {f"N{i}" for i in range(1, half + 1)}
    assert set(edge.side_b_nets) == {f"N{i}" for i in range(half + 1, size + 1)}
    assert model in edge.evidence and f"1..{half} / {half+1}..{size}" in edge.evidence

    page.wires = [SchWire("w", "link", [((0, 1), (0, 2))])]
    assert not build_domain_model(page).bypass_shorts
    page.wires = [SchWire("w", "link", [((0, 1), (10, 1))])]
    failed = build_domain_model(page)
    assert failed.state == "FAIL" and failed.bypass_shorts == failed.edges
    assert failed.edges[0].evidence.startswith(edge.evidence)
    assert any(d.code == "BYPASS_SHORT" and d.source == "U1" for d in failed.diagnostics)


@pytest.mark.parametrize("model,size", CASES)
@pytest.mark.parametrize("bad_number", ["", "?", "1", "0", None])
def test_no_inferred_sides_with_bad_or_absent_pin(model, size, bad_number):
    part = isolator(model, size)
    if bad_number is None:
        part.pins.pop()
    else:
        part.pins[-1].number = bad_number
    wire = SchWire("w", "link", [((0, 1), (10, 1))])
    graph = build_domain_model(SchematicIR("p", "", [part], [wire]))
    assert not graph.edges and not graph.bypass_shorts and graph.state == "UNMEASURED"
    note, = (d for d in graph.diagnostics if d.code == "PIN_GROUPS_UNRESOLVED")
    assert note.source == "U1" and model in note.message


def test_truncated_driver_is_not_a_smaller_package():
    part = isolator("UCC21520", 8)
    graph = build_domain_model(SchematicIR("p", "", [part]))
    assert not graph.edges
    assert any(d.code == "PIN_GROUPS_UNRESOLVED" for d in graph.diagnostics)


def test_configured_groups_do_not_supply_missing_pin_numbers():
    part = isolator("LTV-817", 4)
    page = SchematicIR("p", "", [part])
    config = {"overrides": {"components": {"U1": {"pin_groups": [[1, 2], [3, 4]]}}}}
    edge, = build_domain_model(page, config).edges
    assert "LTV-817" in edge.evidence and "configured pin_groups" in edge.evidence
    part.pins[-1].number = ""
    graph = build_domain_model(page, config)
    assert not graph.edges and any(d.code == "PIN_GROUPS_UNRESOLVED" for d in graph.diagnostics)


def test_partial_footprint_can_prove_a_short_but_not_a_complete_barrier():
    part = isolator("ISO1640", 8)
    part.footprint = "SOIC-8"
    part.pins = [p for p in part.pins if p.number in ("1", "2", "7", "8")]
    page = SchematicIR("p", "", [part])
    graph = build_domain_model(page)
    assert not graph.edges and any(d.code == "PIN_GROUPS_UNRESOLVED" for d in graph.diagnostics)
    page.wires = [SchWire("w", "link", [((0, 1), (10, 1))])]
    failed = build_domain_model(page)
    assert {"PIN_GROUPS_UNRESOLVED", "BYPASS_SHORT"} <= {d.code for d in failed.diagnostics}
    edge, = failed.bypass_shorts
    assert "ISO1640" in edge.evidence and "SOIC-8" in edge.evidence
