"""Regression tests for real JLCEDA Pro V4.1.148 live-hardware findings."""

from __future__ import annotations

import json
import math
from creepguard import domain, model, native, reader
from creepguard.log import parse_log


def _board(pcb_records: list[tuple[dict, dict]]):
    lines = [
        '{"type":"DOCHEAD"}||' + json.dumps(
            {"uuid": "pcb1", "docType": "PCB", "client": "c1", "editVersion": "4.1.148"}
        ) + "|",
        json.dumps({"type": "META", "ticket": 2, "id": "META"}) + "||" +
        json.dumps({"title": "PCB1", "parent": "", "board": "b1", "zIndex": None}) + "|",
    ]
    for outer, payload in pcb_records:
        lines.append(json.dumps(outer) + "||" + json.dumps(payload) + "|")
    docs = parse_log("\n".join(lines) + "\n").documents
    return model.build_board(docs["pcb1"], docs)


def _poly(rec_id: str, ticket: int, path: list, *, poly_type: str = "BOARD_OUTLINE") -> tuple[dict, dict]:
    return (
        {"type": "POLY", "ticket": ticket, "id": rec_id},
        {"partitionId": "", "groupId": 0, "netName": "", "layerId": 11, "width": 1,
         "path": path, "locked": False, "zIndex": ticket, "polyType": poly_type},
    )


def test_split_rounded_outline_stitches_sub_tol_gap_and_validates_pours():
    # Mirror real XDS110_高速隔离版 12-segment rounded outline (0.0111 mil ≈ 0.00028 mm gap).
    segs = [
        [2855.8661, -657.4803, "L", 3144.6174, -657.4803],
        [3144.6063, -657.4803, "L", 3144.6063, -968.5039],
        [3144.6063, -968.5039, "ARC", -90, 3065.8661, -1047.2441],
        [3065.8661, -1047.2441, "L", 73.7402, -1047.2441],
        [73.7402, -1047.2441, "ARC", -90, -5, -968.5039],
        [-5, -968.5039, "L", -5, 968.5039],
        [-5, 968.5039, "ARC", -90, 73.7402, 1047.2441],
        [73.7402, 1047.2441, "L", 3065.8661, 1047.2441],
        [3065.8661, 1047.2441, "ARC", -90.00000000000006, 3144.6063, 968.5039],
        [3144.6063, 968.5039, "L", 3144.6063, 657.4803],
        [3144.6063, 657.4803, "L", 2855.8661, 657.4803],
        [2855.8661, 657.4803, "L", 2855.8661, -657.4803],
    ]
    records = [_poly(f"e{876 + i}", 10 + i, path) for i, path in enumerate(segs)]
    # Add one POUR/POURED pair inside (10 mil cache coords) and one outside board outline.
    records.extend([
        ({"type": "POUR", "ticket": 30, "id": "p_in"},
         {"layerId": 1, "netName": "GND", "path": [["R", 100, 100, 200, 100, 0, 0]]}),
        ({"type": "POURED", "ticket": 31, "id": '["POURED","p_in"]'},
         {"pourFill": [{"id": "pf1", "strokeWidth": 0, "fill": True,
                        "path": [["R", 11, 9, 18, 8, 0, 0]]}]}),
        ({"type": "POUR", "ticket": 32, "id": "p_out"},
         {"layerId": 1, "netName": "HV", "path": [["R", 4000, 100, 200, 100, 0, 0]]}),
        ({"type": "POURED", "ticket": 33, "id": '["POURED","p_out"]'},
         {"pourFill": [{"id": "pf2", "strokeWidth": 0, "fill": True,
                        "path": [["R", 401, 9, 18, 8, 0, 0]]}]}),
    ])
    board = _board(records)
    assert board.outline is not None
    minx, miny, maxx, maxy = board.outline.bounds
    assert math.isclose(maxx - minx, (3144.6063 - (-5)) * 0.0254, abs_tol=0.05)
    assert math.isclose(maxy - miny, (1047.2441 - (-1047.2441)) * 0.0254, abs_tol=0.05)
    codes = [d.code for d in board.diagnostics]
    assert "INVALID_PATH" not in codes
    assert "MISSING_OUTLINE" not in codes
    outside = [d for d in board.diagnostics if d.code == "POURED_OUT_OF_PARENT"]
    assert len(outside) == 1
    assert "p_out" in outside[0].message


def test_open_multiseg_outline_never_bridges_large_gap_or_warns_invalid_path():
    records = [
        _poly("e1", 10, [0, 0, "L", 1000, 0]),
        _poly("e2", 11, [1000, 0, "L", 1000, 500]),
        _poly("e3", 12, [0, 500, "L", 0, 0]),
    ]
    board = _board(records)
    codes = [d.code for d in board.diagnostics]
    assert board.outline is None
    assert "MISSING_OUTLINE" in codes
    assert "INVALID_PATH" not in codes


def test_standalone_open_arc_outline_not_closed_into_sliver():
    records = [_poly("e1", 10, [0, 0, "ARC", 90, 100, 100])]
    board = _board(records)
    assert board.outline is None
    assert "MISSING_OUTLINE" in [d.code for d in board.diagnostics]


def test_doctor_disconnected_reports_cli_not_running_and_preserves_fail():
    res = native.probe_doctor(runner=lambda argv: {"ok": True, "value": {"connected": False}})
    assert res["status"] == "UNMEASURED"
    assert res["code"] == "CLI_NOT_RUNNING"
    verdict = native.verify_with_native_policy(
        "FAIL",
        require_native_drc=True,
        session_id="s1",
        expected_project_path="E:/a/b.eprj3",
        expected_board_uuid="u1",
        runner=lambda argv: {"ok": True, "value": {"connected": False}},
    )
    assert verdict["status"] == "FAIL"
    assert verdict["exit_code"] == 1
    assert verdict["reason"] == "CLI_NOT_RUNNING"


def test_diff_format_validate_baseline_and_regression():
    base_err = {"severity": "error", "code": "SCHEMA_TYPE", "type": "META", "id": "META",
                "field": "zIndex", "message": "legacy"}
    new_err = {"severity": "error", "code": "SCHEMA_REQUIRED", "type": "FILL", "id": "slot1",
               "field": "groupId", "message": "missing"}
    before = {"ok": True, "value": {"summary": {"error": 323}, "problems": [base_err]}}
    same = {"ok": True, "value": {"summary": {"error": 323}, "problems": [base_err]}}
    worse = {"ok": True, "value": {"summary": {"error": 324}, "problems": [base_err, new_err]}}
    d_same = native.diff_format_validate(before, same)
    assert d_same["complete"] is True
    assert d_same["delta_errors"] == 0
    assert d_same["added_errors"] == []
    assert d_same["regression"] is False
    d_worse = native.diff_format_validate(before, worse)
    assert d_worse["complete"] is True
    assert d_worse["delta_errors"] == 1
    assert len(d_worse["added_errors"]) == 1
    assert d_worse["regression"] is True


def test_disabled_template_plane_layer_does_not_flag_unverified_plane():
    board = _board([
        ({"type": "LAYER", "ticket": 3, "id": '["LAYER",15]'},
         {"layerType": "PLANE", "layerName": "Inner1", "use": False, "show": False}),
        ({"type": "LAYER", "ticket": 4, "id": '["LAYER",16]'},
         {"layerType": "PLANE", "layerName": "Inner2", "use": False, "show": False}),
    ])
    assert board.has_unverified_plane is False
    assert "UNVERIFIED_PLANE" not in [d.code for d in board.diagnostics]


def test_active_or_omitted_use_plane_layer_still_flags_unverified_plane():
    for payload in (
        {"layerType": "PLANE", "layerName": "Inner1", "use": True},
        {"layerType": "PLANE", "layerName": "Inner1"},
    ):
        board = _board([({"type": "LAYER", "ticket": 3, "id": '["LAYER",15]'}, payload)])
        assert board.has_unverified_plane is True
        assert "UNVERIFIED_PLANE" in [d.code for d in board.diagnostics]
    prim = _board([({"type": "PLANE", "ticket": 3, "id": "pl1"}, {"layerId": 15, "use": False})])
    assert prim.has_unverified_plane is True
    assert "UNVERIFIED_PLANE" in [d.code for d in prim.diagnostics]


def test_eprj3_json_manifest_with_embedded_pipes_loads_without_damaged_line(tmp_path):
    proj_dir = tmp_path / "real_like"
    (proj_dir / "pcb").mkdir(parents=True)
    proj = proj_dir / "real_like.eprj3"
    proj.write_text(json.dumps({
        "name": "XDS110_test",
        "format": "folder",
        "config": '{"type":"DOCHEAD","ticket":2}||{"docType":"BOARD","uuid":"b1"}|\n{"type":"META","ticket":1,"id":"META"}||{"title":"Board1"}|',
    }, indent=2), encoding="utf-8")
    (proj_dir / "pcb" / "PCB1.epcb2").write_text(
        '{"type":"DOCHEAD"}||{"uuid":"pcb1","docType":"PCB","client":"c1","editVersion":"4.1.148"}|\n'
        '{"type":"META","ticket":2,"id":"META"}||{"title":"PCB1","board":"b1"}|\n',
        encoding="utf-8",
    )
    loaded = reader.load_project(proj)
    assert loaded.metadata["name"] == "XDS110_test"
    assert "DAMAGED_LINE" not in [d.code for d in loaded.diagnostics]


def test_single_pin_k_mounting_hole_not_flagged_as_relay_while_4pin_k_is():
    hole = model.SchPart("h1", "K1", "125 X 300", "", "fp1",
                         [model.SchPin("1", "1", 0.0, 0.0, "")], {"DeviceName": "125 X 300"}, 0.0, 0.0)
    relay = model.SchPart("k1", "K2", "Relay", "", "fp2",
                          [model.SchPin(str(i), str(i), 0.0, 0.0, "") for i in range(1, 5)],
                          {"DeviceName": "Relay"}, 0.0, 0.0)
    sch = model.SchematicIR("s1", "P1", parts=[hole])
    dm_hole = domain.build_domain_model(sch)
    assert "PIN_GROUPS_UNRESOLVED" not in [d.code for d in dm_hole.diagnostics]
    sch_relay = model.SchematicIR("s2", "P1", parts=[relay])
    dm_relay = domain.build_domain_model(sch_relay)
    assert "PIN_GROUPS_UNRESOLVED" in [d.code for d in dm_relay.diagnostics]


def test_real_v4148_drc_diff_reads_mindistance_over_threshold_clearance():
    # Exact shape observed from live JLCEDA Pro V4.1.148 pcb_Drc.checkDetailed().
    before_item = {
        "ruleName": "copperThickness1oz", "errorType": "Safe Spacing", "layerIds": [1],
        "position": {"x": 1249.61575, "y": -698.522},
        "obj1": "e278", "obj1Type": "Track", "obj2": "e17e15", "obj2Type": "SMD Pad",
        "minDistance": 0.25, "clearance": 0.59843, "globalIndex": "err0",
    }
    worse_item = {**before_item, "minDistance": 0.05}
    before = {"state": "failed", "totalCount": 1, "failedItems": 0, "violations": [before_item]}
    after = {"state": "failed", "totalCount": 1, "failedItems": 0, "violations": [worse_item]}
    diff = native.diff_drc_violations(before, after)
    assert diff["complete"] is True
    assert diff["regression"] is True
    assert diff["status"] == "FAIL"
    assert len(diff["worsened"]) == 1


def test_isolation_component_under_body_corridor_open_while_regular_component_protected():
    from shapely.geometry import box

    from creepguard import fab as fab_mod, plan as plan_mod, rules

    def make_board(ref: str):
        board = model.BoardIR(
            "pcb_iso", "PCB1", 10, 0,
            outline=box(-15, -15, 15, 15),
        )
        board.components.append(model.PcbComponent("c1", ref, "fp", 1, 0.0, 0.0, 0.0, {}))
        # Two rows of SMD pads 7.0 mm apart (gap x in [-3.5, +3.5]) with copper-free center.
        board.copper.append(model.CopperFeature(1, "PRI", box(-5.5, -1.0, -3.5, 1.0), "EXPOSED", "p1", "PAD", ref))
        board.copper.append(model.CopperFeature(1, "SEC", box(3.5, -1.0, 5.5, 1.0), "EXPOSED", "p2", "PAD", ref))
        return board

    thresholds = rules.resolve_pair_thresholds(
        domain.PairRule("net:PRI", "net:SEC", "BASIC", 60.0, required_creepage_mm=8.0,
                        required_clearance_mm=4.0, spec_confirmed=True, basis="TEST"),
        {"pollution_degree": 2},
    )
    target = plan_mod.PairTarget("PRI", "SEC", thresholds, layer_id=1)
    fp = fab_mod.FabProfile(slot_width_tol_mm=0.2)

    p_iso = plan_mod.plan_fix(make_board("U43"), target, board_sha256="a" * 64,
                              fab=fp, isolation_refs=("U43",))
    assert p_iso.status == "PLANNED", p_iso.refusal_codes
    assert len(p_iso.slots) >= 1

    p_reg = plan_mod.plan_fix(make_board("U99"), target, board_sha256="a" * 64,
                              fab=fp, isolation_refs=("U43",))
    assert p_reg.status == "REFUSED"
    assert "KEEP_OUT" in p_reg.refusal_codes
