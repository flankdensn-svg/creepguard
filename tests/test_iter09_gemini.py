"""I09: one synthetic board, from the distance kernel through CLI and HTML."""

import json
import os
import re
import subprocess
import sys
import warnings
from time import perf_counter

import pytest

from creepguard import cli
from creepguard.air import _net_copper
from creepguard.creep import measure_pair_both_distances
from creepguard.fab import FabProfile
from creepguard.model import build_board
from creepguard.plan import Slot, _existing_cuts
from creepguard.reader import load_project
from creepguard.units import mm_to_pcb
from creepguard.write import build_slot_fill_line


WIDTHS = (1.40, 1.05, 0.95, 1.30, 0.90, 1.05, 0.85, 1.20, 0.95, 0.90)
IDS = tuple(f"{i + 1:016x}" for i in range(len(WIDTHS)))


def _rect(x, top, width, height):
    return ["R", *map(mm_to_pcb, (x, top, width, height)), 0, 0]


def _record(kind, key, **data):
    return json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|\n"


@pytest.fixture(scope="module")
def dense(tmp_path_factory):
    root = tmp_path_factory.mktemp("dense")
    (root / "dense.eprj3").write_text('{"evidence_kind":"SYNTHETIC"}', encoding="utf-8")
    (root / "creepguard.toml").write_text("""
[standard]
pollution_degree = 2
[fab]
slot_width_tol_mm = 0.2
[domains.primary]
category = "MAINS_HV"
nets = ["A", "C"]
[domains.secondary]
category = "SELV"
nets = ["B", "D"]
""" + "".join(f"""
[[pairs]]
a = "net:{left}"
b = "net:{right}"
insulation = "REINFORCED"
basis = "SYNTHETIC(E1/E2) I09"
spec_confirmed = true
required_creepage_mm = 5.0
required_clearance_mm = 4.0
""" for left, right in (("A", "B"), ("C", "D"))), encoding="utf-8")

    lines = [_record("DOCHEAD", "head", docType="PCB", uuid="dense"),
             _record("BOARD", "outline", path=_rect(-20, 118, 40, 128))]
    for i, width in enumerate(WIDTHS):
        y = 12 * i
        slot = Slot((0, y - 3), (0, y + 3), width)
        lines.append(build_slot_fill_line(slot, i + 1, IDS[i]))
        # Row 0 isolates a real detour on C/D. On A/B the shortest path switches
        # from row 2 to row 1 when the 1.05 mm slot loses credit. Row 3 would
        # beat row 2 if the wide slot were incorrectly bridged.
        gap = {0: 3.8, 1: 4.2, 2: 5.2, 3: 4.6}.get(i, 6.4)
        left, right = ("C", "D") if i == 0 else ("A", "B")
        for col in range(1 if i == 0 else 6):
            x = gap / 2 + 2 * col
            for net, start in ((left, -x - 1), (right, x)):
                lines.append(_record("FILL", f"{net}-{i}-{col}", layerId=1, netName=net,
                                     path=_rect(start, y + 0.5, 1, 1)))
    (root / "pcb").mkdir()
    (root / "pcb/main.epcb2").write_bytes("".join(lines).encode())
    return root


def test_dense_dual_distance(dense, capsys):
    doc = load_project(dense).documents["dense"]
    board = build_board(doc)
    a, b = (_net_copper(board.copper, net, 1) for net in ("A", "B"))
    cuts = _existing_cuts(board, FabProfile(), doc)
    assert not board.diagnostics and len(board.copper) == 110
    assert len(a.geom.geoms) == len(b.geom.geoms) == 54
    assert len(cuts) == 10 and all(c.is_round_slot for c in cuts)
    assert {c.slot_id: c.nominal_width_mm for c in cuts} == dict(zip(IDS, WIDTHS, strict=True))

    start = perf_counter()
    air, nom, worst = measure_pair_both_distances(
        a, b, board.outline, cuts, x_groove_mm=1.0, net_a="A", net_b="B",
        required_clearance_mm=4.0, required_creepage_mm=5.0)
    elapsed = perf_counter() - start
    with capsys.disabled():
        print(f"I09 A/B (54+54 conductors, 10 slots) Air + nominal/worst Creep: {elapsed:.6f} s")
    if elapsed >= 3.0:
        warnings.warn(f"I09 core took {elapsed:.6f} s (target <3 s). Profile nominal path "
                      "search across 54 x 54 islands with five effective slots.", stacklevel=2)

    wide = {IDS[0], IDS[3], IDS[7]}
    narrow = {IDS[i] for i in (2, 4, 6, 8, 9)}
    marginal = {IDS[1], IDS[5]}
    assert set(nom.effective_slot_ids) == wide | marginal
    assert set(worst.effective_slot_ids) == wide
    assert set(nom.bridged_slot_ids) == narrow
    assert set(worst.bridged_slot_ids) == narrow | marginal
    for path in (nom, worst):
        assert {(d.code, d.source) for d in path.diagnostics} == {
            ("TOLERANCE_MARGIN_WARNING", sid) for sid in marginal}
    assert nom.crossed_slot_ids == (IDS[2],)
    assert worst.crossed_slot_ids == (IDS[1],)
    assert (air.state, nom.state, worst.state) == ("PASS", "PASS", "FAIL")
    for metric, gap in ((air, 4.2), (nom, 5.2), (worst, 4.2)):
        assert (metric.lower_mm, metric.upper_mm) == pytest.approx((gap, gap))


def test_dense_inspect_deterministic(dense):
    def inspect(seed):
        # Hash randomization is fixed at interpreter startup. Preserve every
        # field and list order, including codes, thresholds and path points.
        run = subprocess.run(
            [sys.executable, "-m", "creepguard.cli", "inspect", str(dense), "--format", "json"],
            env=dict(os.environ, PYTHONHASHSEED=str(seed), PYTHONIOENCODING="utf-8"),
            capture_output=True, encoding="utf-8", check=False)
        assert run.returncode == 1, (run.stdout, run.stderr)
        return run.stdout

    first, second = inspect(19), inspect(97)
    result = json.loads(first)
    assert result == json.loads(second)
    assert first == second
    assert result["exit"] == 1 and result["geometry"] == "FAIL"
    assert set(result["codes"]) == {"CREEPAGE_FAIL", "CLEARANCE_FAIL", "TOLERANCE_MARGIN_WARNING"}
    assert [f["air"]["pair"] for f in result["findings"]] == [["A", "B"], ["C", "D"]]
    ab, cd = result["findings"]
    assert [ab[k]["state"] for k in ("air", "creep", "worst")] == ["PASS", "PASS", "FAIL"]
    assert [cd[k]["state"] for k in ("air", "creep", "worst")] == ["FAIL", "PASS", "PASS"]


def test_dense_html_slider(dense, tmp_path, capsys):
    out = tmp_path / "dense.html"
    code = cli.main(["report", str(dense), "--slot-index", "0", "--out", str(out)])
    result = json.loads(capsys.readouterr().out)
    assert code == result["exit"] == 1 and result["geometry"] == "FAIL"
    html = out.read_text(encoding="utf-8")
    assert "CreepGuard" in html

    def embedded(name):
        block = re.search(rf'<script id="{name}-data" type="application/json">(.*?)</script>', html, re.S)
        assert block
        return json.loads(block[1])

    meta, slider = embedded("summary"), embedded("slider")
    assert meta["evidence"] == "SYNTHETIC(E1/E2)" and len(meta["layers"]["slots"]) == 10
    assert meta["simulation"]["slot_id"] == IDS[0]
    cd = meta["findings"][meta["simulation"]["finding"]]
    assert cd["detours"] == {"creep": [IDS[0]], "worst": [IDS[0]]}
    assert slider["v"] == 1 and slider["hash"] == meta["hash"]
    rows = slider["rows"]
    assert result["rows"] == len(rows) == 37
    assert [r["w"] for r in rows] == list(range(600, 2401, 50))
    air = slider["base"]["air"]
    assert air == cd["air"] and air["pair"] == ["C", "D"] and air["state"] == "FAIL"
    assert air["L"] <= 3800 <= air["U"] < air["req"] == 4000
    for row in rows:
        assert row["nom"]["air"] == row["min"]["air"] == air
        for mode, delta in (("nom", 0), ("min", 200)):
            sample = row[mode]
            assert sample["width"] == row["w"] - delta
            assert sample["creep"]["state"] == ("PASS" if sample["width"] >= 1000 else "FAIL")
