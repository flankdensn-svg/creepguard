"""Regression tests for real JLCEDA Pro V4.1.148 live-hardware findings."""

from __future__ import annotations

import json
import math
from creepguard import model, native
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
