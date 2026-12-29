"""I02 regression tests for cached pours, artwork and direct planning."""

import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import pytest
from shapely import prepare

from creepguard.domain import PairRule
from creepguard.log import parse_log
from creepguard.model import build_board, build_boards, parse_pcb_path
from creepguard.plan import PairTarget, plan_fix
from creepguard.reader import load_project
from creepguard.rules import resolve_pair_thresholds
from creepguard.units import PcbLength, pcb_mm, poured_mm


CACHE = Path(__file__).resolve().parents[1] / "benchmarks" / "real_projects" / "cache"


@pytest.mark.parametrize("name,pairs,orphans", [
    ("DSP_C2000", 25, 0),
    ("Loop0", 42, 46),
    ("DigitalCurrentPower", 18, 14),
])
def test_real_poured_ownership(name, pairs, orphans):
    path = CACHE / (name + ".epro2")
    if not path.is_file():
        pytest.skip(f"no local cache for {name}")
    loaded = load_project(path)
    boards = build_boards(loaded)
    matched = orphan_count = 0
    for board in boards:
        doc = loaded.documents[board.board_uuid]
        parents = {r.normalized_id: r for r in doc.of_type("POUR")}
        children = defaultdict(list)
        for feature in board.copper:
            if feature.source_type == "POURED":
                children[feature.source_id].append(feature)

        outline = board.outline.buffer(0.01)
        prepare(outline)
        missing = Counter()
        for row in doc.of_type("POURED"):
            tag, parent_id = row.key
            assert tag == "POURED"
            if parent_id not in parents:
                missing[row.source, row.line_no] += 1
                continue
            parent = parents[parent_id].data
            ring, = parent["path"]
            boundary = parse_pcb_path(ring, []).buffer(0.01)
            prepare(boundary)
            features = children.pop(row.normalized_id)
            assert len(features) == sum(len(item["path"]) for item in row.data["pourFill"])
            for feature in features:
                assert (feature.layer_id, feature.net_name) == (parent["layerId"], parent["netName"])
                assert boundary.covers(feature.geom), (board.title, parent_id, "POUR")
                assert outline.covers(feature.geom), (board.title, parent_id, "BOARD")
            matched += 1

        assert not children
        assert board.poured_ids == set(parents)
        assert Counter((d.source, d.line_no) for d in board.diagnostics
                       if d.code == "ORPHAN_POURED") == missing
        orphan_count += missing.total()
    assert (matched, orphan_count) == (pairs, orphans)

    if name == "DSP_C2000":
        silk, = (r for doc in loaded.documents.values() if doc.doc_type == "FOOTPRINT"
                 for r in doc.of_type("FILL") if r.line_no == 1433)
        assert silk.data["layerId"] == 3
        instances = {f"{part.source_id}:{silk.normalized_id}" for b in boards for part in b.components
                     if part.footprint_uuid == silk.doc_uuid}
        assert instances and not any(f.source_id in instances for b in boards for f in b.copper)
        assert not any(d.code == "INVALID_PATH" and d.line_no == silk.line_no
                       for b in boards for d in b.diagnostics)


def synthetic(*records):
    lines = ['{"type":"DOCHEAD"}||{"uuid":"b","docType":"PCB","editVersion":"4.1.140"}|']
    for kind, key, data in [
        ("BOARD", "outline", {"path": ["R", -500, 600, 1000, 1200, 0, 0]}),
        ("FILL", "left", dict(layerId=1, netName="L", path=["R", -122, 20, 40, 40, 0, 0])),
        ("FILL", "right", dict(layerId=1, netName="GND", path=["R", 82, 20, 40, 40, 0, 0])),
        *records,
    ]:
        lines.append(json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|")
    source = ("\n".join(lines) + "\n").encode()
    return build_board(parse_log(source).documents["b"]), hashlib.sha256(source).hexdigest()


def plan(board, digest):
    rule = PairRule("net:L", "net:GND", "REINFORCED", basis="SPEC-HV-001", spec_confirmed=True,
                    required_creepage_mm=6.0, required_clearance_mm=4.0)
    target = PairTarget("L", "GND", resolve_pair_thresholds(rule, {"pollution_degree": 2}))
    return plan_fix(board, target, board_sha256=digest)


def test_poured_lengths_only_and_ordinary_pcb_units():
    assert poured_mm(1) == pcb_mm(10) == 0.254
    assert pcb_mm(1) == 0.0254
    for invalid in (True, float("nan"), float("inf"), PcbLength(1)):
        with pytest.raises(ValueError):
            poured_mm(invalid)
    board, _ = synthetic(
        ("POUR", "p", dict(layerId=2, netName="GND", path=[["R", -100, 100, 200, 200, 0, 0]])),
        ("POURED", ["POURED", "p"], {"pourFill": [
            dict(path=[["CIRCLE", 3, -4, 2]]),
            dict(path=[["R", 1, 2, 6, 4, 90, 1]]),
            dict(path=[[-2, 0, "ARC", -90, 0, 2, "CARC", -90, 2, 0, "L", -2, 0]]),
            dict(path=[[1, 2, "L", 5, 2]], fill=False, strokeWidth=2),
        ]}),
    )
    assert not board.diagnostics
    circle, rect, arc, stroke = [f.geom for f in board.copper if f.source_type == "POURED"]
    assert circle.bounds == pytest.approx((0.254, -1.524, 1.270, -0.508))
    assert rect.bounds == pytest.approx((0.254, 0.508, 1.270, 2.032))
    assert rect.equals_exact(parse_pcb_path(["R", 10, 20, 60, 40, 90, 10], []), 1e-10)
    assert arc.bounds == pytest.approx((-0.508, 0, 0.508, 0.508))
    # A smaller sweep could still have the same three extreme points.
    assert arc.area == pytest.approx(math.pi * 0.508**2 / 2, rel=0.002)
    assert stroke.bounds == pytest.approx((0, 0.254, 1.524, 0.762))
    assert board.outline.bounds == pytest.approx((-12.7, -15.24, 12.7, 15.24))


BOW = [0, 0, "L", 10, 10, 0, 10, 10, 0, 0, 0]


def test_artwork_fills_do_not_pollute_plan_or_copper():
    board, digest = synthetic(
        ("LAYER", ["LAYER", 73], dict(layerType="TOP_SILK")),
        ("FILL", "bad-silk", dict(layerId=73, path=BOW)),
        ("FILL", "silk", dict(layerId=3, path=["CIRCLE", 0, 0, 50])),
        ("FILL", "bad-bottom-silk", dict(layerId=4, path=BOW)),
        ("LAYER", ["LAYER", 12], dict(layerType="MULTI")),
        ("FILL", "slot", dict(layerId=12, fillStyle="SOLID", path=["CIRCLE", 300, 300, 30])),
    )
    assert not board.diagnostics
    assert [f.source_id for f in board.copper] == ["left", "right"]
    assert [h.source_id for h in board.holes] == ["slot"]
    decision = plan(board, digest)
    assert decision.status == "PLANNED" and decision.writable()


@pytest.mark.parametrize("layer,kind", [(1, "TOP"), (2, "BOTTOM"), (15, "SIGNAL"),
                                        (16, "PLANE"), (73, "SIGNAL"), (73, "UNKNOWN"),
                                        (12, "MULTI")])
def test_invalid_copper_unknown_layer_or_slot_still_refused(layer, kind):
    board, digest = synthetic(
        ("LAYER", ["LAYER", layer], dict(layerType=kind, polarity="POSITIVE")),
        ("FILL", "damaged", dict(layerId=layer, fillStyle="SOLID", path=BOW)),
    )
    assert [d.code for d in board.diagnostics] == ["INVALID_PATH"]
    decision = plan(board, digest)
    assert decision.status == "REFUSED" and decision.refusal_codes == ("INVALID_PATH",)
    assert not decision.writable()


def test_repaired_poured_geometry_is_diagnostic_only():
    board, digest = synthetic(
        ("POUR", "p", dict(layerId=2, netName="GND", path=[["R", -10, 110, 120, 120, 0, 0]])),
        ("POURED", ["POURED", "p"], {"pourFill": [{"path": [BOW]}]}),
    )
    assert [d.code for d in board.diagnostics] == ["REPAIRED_POURED_PATH"]
    feature, = (f for f in board.copper if f.source_type == "POURED")
    assert feature.geom.is_valid and feature.geom.area == pytest.approx(2.54**2 / 2)
    decision = plan(board, digest)
    assert decision.status == "REFUSED" and decision.refusal_codes == ("REPAIRED_POURED_PATH",)
    assert not decision.slots and not decision.writable()
