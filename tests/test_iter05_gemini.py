"""I05 ranking, witness attribution, web limits and offline benchmark evidence."""

import hashlib
import json
import math
import runpy
import shutil
import sys
from dataclasses import asdict, replace
from itertools import pairwise
from pathlib import Path

import pytest
from shapely.geometry import LineString, Point, box

from creepguard import cli, native, plan
from creepguard.creep import SlotInput, measure_pair_both_distances
from creepguard.log import parse_log
from creepguard.model import HoleFeature, build_board
from creepguard.plan import Slot, plan_fix, slot_refusal_codes
from creepguard.write import build_slot_fill_line

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"
RELAY = BENCH / "synthetic" / "relay_220v_control"


@pytest.fixture(scope="module")
def relay(tmp_path_factory):
    root = shutil.copytree(RELAY, tmp_path_factory.mktemp("relay") / RELAY.name)
    a = cli.assess(root)
    return a, plan_fix(a.board, a.targets, board_sha256=a.sha, fab=a.fab, document=a.doc)


def test_ranked_relay_alternatives(relay):
    a, decision = relay
    options = decision.alternatives
    assert decision.writable() and len(options) == 3
    assert options[0]["slots"] == [asdict(s) for s in decision.slots]
    assert decision.slots[0].width_mm == 1.2
    keys = []
    for i, row in enumerate(options, 1):
        slots = tuple(Slot(**s) for s in row["slots"])
        assert row["rank"] == i and row["selected"] is (i == 1)
        assert row["slot_count"] == len(slots) and not slot_refusal_codes(a.board, slots, fab=a.fab)
        assert row["total_area_mm2"] == pytest.approx(sum(s.area_mm2 for s in slots))
        margin = min(s.axis.distance(c.geom) - s.sweep_radius(a.fab) - a.fab.default_copper_to_slot_mm
                     for c in a.board.copper for s in slots)
        assert row["min_copper_margin_mm"] >= 0
        assert row["min_copper_margin_mm"] == pytest.approx(margin)
        assert row["min_worst_margin_mm"] >= 0
        # Symmetric placements can tie on all three metrics. Use the existing
        # canonical geometry tie-breaker to require a strict order.
        keys.append((-row["min_worst_margin_mm"], len(slots), row["total_area_mm2"], slots))
    assert all(left < right for left, right in pairwise(keys))
    assert len({key[-1] for key in keys}) == len(options)
    slot, = decision.slots
    for checks, tolerance in ((decision.after_nominal, 0), (decision.after_worst, a.fab.slot_width_tol_mm)):
        path, = [p.creepage for p in checks if (p.clearance.net_a, p.clearance.net_b) == ("AC_L", "GND")]
        assert path.detoured_slot_ids == ("new-1",) and len(path.path_points_mm) > 2
        line = LineString(path.path_points_mm)
        distance = min(line.distance(Point(tip)) for tip in (slot.start, slot.end))
        assert distance == pytest.approx((slot.width_mm - tolerance) / 2)


def test_wider_passing_slot_is_ranked_even_after_air_limit(relay, monkeypatch, capsys):
    a, decision = relay
    narrow, = decision.slots
    wide = replace(narrow, width_mm=1.6)
    monkeypatch.setattr(plan, "_candidates", lambda *_: [narrow, narrow, wide])
    comparison = a.plan()
    first, second = comparison.alternatives
    assert comparison.plan_id == decision.plan_id
    assert first["slots"] == [asdict(narrow)] and second["slots"] == [asdict(wide)]
    assert first["min_worst_margin_mm"] == second["min_worst_margin_mm"] == pytest.approx(0.2)
    assert first["total_area_mm2"] < second["total_area_mm2"]
    with capsys.disabled():
        print("I05 relay", comparison.plan_id, "1.2 / 1.6 mm areas",
              first["total_area_mm2"], second["total_area_mm2"])


def test_verify_text_names_reopened_fill(relay, tmp_path, monkeypatch, capsys):
    _, decision = relay
    for key in ("LCEDA_VALIDATE_JS", "CREEPGUARD_VALIDATE_JS"):
        monkeypatch.delenv(key, raising=False)
    root = shutil.copytree(RELAY, tmp_path / RELAY.name)
    receipt, _ = cli.apply(cli.assess(root), decision, out_dir=tmp_path / "backup")
    fill_id = receipt.added_records[0]["outer"]["id"]
    assert cli.main(["verify", str(root), "--receipt", str(receipt.receipt_path), "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert f"绕槽={fill_id}" in text and "new-1" not in text


def test_dry_run_text_keeps_original_plan_id(relay, monkeypatch, capsys):
    a, decision = relay
    payload = [a.sha, a.board.board_uuid, [asdict(s) for s in sorted(decision.slots)],
               decision.rules_snapshot]
    legacy_id = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
    assert decision.plan_id == legacy_id and replace(decision, alternatives=()).writable()
    preview = cli.preview
    ids = []

    def capture(assessment, proposed):
        result = preview(assessment, proposed)
        ids.append(result["planId"])
        return result

    monkeypatch.setattr(cli, "preview", capture)
    assert cli.main(["fix", str(a.project.source_path), "--dry-run", "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert text.index("slot 1") < text.index("alternatives:") < text.index("before → after")
    assert "#1 selected" in text and "#3" in text and "绕槽=new-1" in text
    assert ids == [legacy_id] and hashlib.sha256(a.source.read_bytes()).hexdigest() == a.sha


def test_detour_does_not_credit_remote_or_bridged_slots():
    slots = [SlotInput("wall", box(-0.6, -2, 0.6, 2), 1.2),
             SlotInput("far", box(-1, 4, 1, 6), 2),
             SlotInput("bridge", box(-2.5, -3, -2, 3), 0.5)]
    _, nominal, worst = measure_pair_both_distances(Point(-3, 0), Point(3, 0),
                                                    box(-5, -7, 5, 7), slots)
    for path in (nominal, worst):
        assert path.effective_slot_ids == ("wall", "far")
        assert path.detoured_slot_ids == ("wall",)
        assert "bridge" in path.crossed_slot_ids
    assert nominal.crossed_slot_ids == ("bridge",)


def test_existing_slot_web_and_sources(relay, monkeypatch):
    a, _ = relay
    slot = Slot((0, -3), (0, 3), 1.2)
    # Halfway between two arc samples, the polygon overstates the web.
    angle = math.pi / 64
    x, y = 2.3996 * math.sin(angle), 3 + 2.3996 * math.cos(angle)
    old = Slot((x, y), (x, y + 1), 1.2)
    old_id = "0123456789abcdef"
    raw = a.source.read_bytes() + build_slot_fill_line(old, a.doc.max_ticket + 1, old_id).encode()
    docs = parse_log(raw).documents
    doc = docs[a.board.board_uuid]
    board = build_board(doc, docs)
    assert slot.axis.distance(old.axis) - 2 * slot.sweep_radius(a.fab) == pytest.approx(0.9996)
    edge = Slot((0, -16), (0, -15), 1.2)
    copper = Slot((-2.6, -1), (-2.6, 1), 1.2)
    monkeypatch.setattr(plan, "_candidates", lambda *_: [slot, edge, copper])
    decision = plan_fix(board, a.targets, board_sha256=hashlib.sha256(raw).hexdigest(), document=doc)
    assert decision.status == "REFUSED" and "WEB_FAIL" in decision.refusal_codes
    assert not decision.writable() and not decision.alternatives
    notes = {d.code: d.message for d in decision.diagnostics}
    assert old_id in notes["WEB_FAIL"] and "board edge" in notes["WEB_FAIL"]
    assert "J1:pad1" in notes["COPPER_HIT"]

    # Arbitrary holes retain their full geometry. The inclusive web limit
    # includes 0.1 mm of routing tolerance on each wall.
    for gap, blocked in ((1.0, False), (0.99999, True)):
        hole = HoleFeature(box(-0.2, 3.8 + gap, 0.2, 6), "narrow", "FILL")
        codes = slot_refusal_codes(replace(a.board, holes=[hole]), [slot])
        assert ("WEB_FAIL" in codes) is blocked


def test_verify_all_json(monkeypatch, capsys, tmp_path):
    for key in ("LCEDA_VALIDATE_JS", "CREEPGUARD_VALIDATE_JS"):
        monkeypatch.delenv(key, raising=False)
    installed = native.find_lceda_pro()
    if installed:
        monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    script = str(BENCH / "verify_all.py")
    monkeypatch.setattr(sys, "argv", [script, "--json"])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(script, run_name="__main__")
    data = json.loads(capsys.readouterr().out)
    assert result.value.code == data["exit"] == 0, data
    assert data["goal4_real_isolated_eprj3_count"] == 3 and data["goal4_required"] == 3
    assert data["native_cli_status"] == "UNMEASURED" and data["native_cli_code"] == "CLI_NOT_INSTALLED"
    assert data["doctor"]["exit"] == 2
    assert data["real"]["evidence_kind"] == "REAL_OPENSOURCE"
    projects = data["real"]["projects"]
    assert len(projects) == 3
    cache = BENCH / "real_projects" / "cache"
    for item in projects:
        assert item["role"] == "PARSER_REGRESSION" and item["format"] == ".epro2"
        expected = "PASS" if (cache / item["filename"]).is_file() else "UNMEASURED"
        assert item["integrity"] == expected
    assert data["real"]["verify_only_exit"] == int(any(p["integrity"] == "UNMEASURED" for p in projects))
    cases = {row["name"]: row for row in data["synthetic"]}
    assert all(row["evidence_kind"] == "SYNTHETIC(E1/E2)" and row["matched"] and row["unchanged"]
               for row in cases.values())
    assert cases[RELAY.name]["verify"] == "PASS" and cases[RELAY.name]["rollback"] == "RESTORED"
    assert "CLEARANCE_FAIL" in cases["acdc_flyback_psu"]["codes"]
    assert "UNKNOWN_DOMAIN" in cases["poe_bms_driver"]["codes"]
    with capsys.disabled():
        print("I05 summary", data["doctor"], "native absence", "simulated" if installed else "observed")
