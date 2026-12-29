"""M2 parser regression tests. All inputs except the optional cache are synthetic."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import pytest

from creepguard.log import normalize_id, parse_log
from creepguard.model import (
    build_board, build_boards, build_schematics, inspect_real_archive_summary, parse_pcb_path,
)
from creepguard.reader import load_project
from creepguard.selector import parse_rule, resolve_creepage
from creepguard.units import PcbLength, RuleLength, SchLength, mm_to_pcb, pcb_mm, rule_mm, sch_mm


def head(uuid="b", doc_type="PCB", client="a", **extra):
    body = dict(uuid=uuid, docType=doc_type, client=client, editVersion="4.1.140", **extra)
    return '{"type":"DOCHEAD"}||' + json.dumps(body) + "|\n"


def row(kind, key, data, ticket=1, **extra):
    outer = dict(type=kind, id=key, ticket=ticket, **extra)
    return json.dumps(outer) + "||" + json.dumps(data, ensure_ascii=False) + "|\n"


def board(*lines):
    docs = parse_log(head() + "".join(lines)).documents
    return build_board(docs["b"], docs)


def rule(name, distance, unit="mm", state="NORMAL"):
    context = dict(ignoreLayer=True, unit=unit)
    if distance is not None:
        context["creepageDistance"] = distance
    return row("RULE", json.dumps(["RULE", "CREEPAGE", name]), dict(ruleState=state, ruleContext=context))


def selector(net, name, order):
    return row("RULE_SELECTOR", ["RULE_SELECTOR", ["NET", net]],
               dict(ruleKeyValue={"CREEPAGE": name}, ruleOrder=order))


@pytest.mark.parametrize("unit", ["mm", "mil", "inch"])
def test_tenfold_length_regression(unit):
    doc = parse_log(head() + rule("creepage", 10, unit)).documents["b"]
    parsed = parse_rule(next(doc.of_type("RULE")))
    assert parsed.creepage_raw == 10
    assert parsed.creepage_mm == rule_mm(10) == rule_mm(RuleLength(10)) == 2.54
    assert parsed.display_unit == unit
    assert pcb_mm(10) == pcb_mm(PcbLength(10)) == 0.254
    assert sch_mm(10) == sch_mm(SchLength(10)) == 2.54
    assert mm_to_pcb(0.254) == 10


@pytest.mark.parametrize("bad", [True, False, float("inf"), float("-inf"), float("nan")])
def test_invalid_lengths(bad):
    for convert in (rule_mm, pcb_mm, sch_mm, mm_to_pcb, RuleLength, PcbLength, SchLength):
        with pytest.raises(ValueError):
            convert(bad)


def test_unit_wrappers_cannot_mix():
    for convert, wrong in [(pcb_mm, RuleLength(1)), (rule_mm, SchLength(1)),
                           (sch_mm, PcbLength(1)), (mm_to_pcb, PcbLength(1))]:
        with pytest.raises(ValueError):
            convert(wrong)


def test_cross_type_merge_tombstones_and_revival():
    first = head(client="z") + row("PAD", "id", {"winner": True}, 5)
    second = head(client="a") + row("LINE", "id", {}, 5)
    for source in (first + second, second + first):
        assert parse_log(source).documents["b"].records["id"].type == "PAD"
    delete = row("DELETE_DOC", "DELETE_DOC", {"isDelete": True}, 6)
    assert not parse_log(first + second + delete).documents
    undo = row("DELETE_DOC", "DELETE_DOC", {"isDelete": False}, 7)
    assert "id" in parse_log(first + second + delete + undo).documents["b"].records
    revived = first + second + delete + row("VIA", "id", {}, 7)
    assert parse_log(revived).documents["b"].records["id"].type == "VIA"
    assert "b" in parse_log(first + second + delete + row("VIA", "id", {}, 6, client="b")).documents
    erased = revived + row("PAD", "id", "", 8) + row("LINE", "new", {}, 9)
    assert "id" not in parse_log(erased).documents["b"].records
    assert parse_log(erased + row("ARC", "id", None, 10)).documents["b"].records["id"].payload is None
    empty = row("PAD", "id", "", 11).replace('||""|', '|||')
    other = head("other") + row("LINE", "id", {}, 1)
    docs = parse_log(erased + empty + other).documents
    assert "id" not in docs["b"].records and "id" in docs["other"].records


def test_lossless_framing_diagnostics_and_keyed_ids():
    key = ["POURED", "foo||bar"]
    orphan = row("LINE", "orphan", {})
    first = head() + row("META", "META", {"title": "中文||标题"})
    raw = row("POURED", json.dumps(key), {}, 2).replace("|\n", "\r\n")
    tail = row("POURED", key, {}, 3) + "broken\n"
    prefix = (orphan + first + raw + tail).encode()
    data = prefix + head("c").encode() + row("NET", "k", None).strip().removesuffix("|").encode()
    parsed = parse_log(data)
    a, b = parsed.segments
    assert a.start_offset == len(orphan.encode())
    assert a.end_offset == len(prefix) == b.start_offset
    assert b.end_offset == len(data)
    assert a.records[1].line_no == 4 and a.records[1].raw_line == raw
    assert data[a.records[1].byte_offset:a.records[1].end_offset] == raw.encode()
    assert parsed.documents["b"].records[normalize_id(key)].ticket == 3
    assert {d.code for d in parsed.diagnostics} == {"MISSING_DOCHEAD", "DAMAGED_LINE", "DUPLICATE_RECORD"}
    broken = parse_log(head() + '{"type":"DOCHEAD"}||{|\n' + row("LINE", "stray", {}))
    assert "stray" not in broken.documents["b"].records
    assert [d.code for d in broken.diagnostics] == ["DAMAGED_LINE", "MISSING_DOCHEAD"]


def test_folder_snapshot_and_schematic(tmp_path):
    files = {
        "main.eprj3": head("symbol", "SYMBOL") + row("PIN", "p", {"x": 1, "y": 1})
        + row("ATTR", "n", {"parentId": "p", "key": "Pin Number", "value": "3"}),
        "sch/main/page.esch2": head("page", "SCH_PAGE")
        + row("COMPONENT", "part", dict(x=1, y=2, yAxisDirection="up",
              attrs={"Symbol": "symbol", "Designator": "U1", "Manufacturer Part": "PC817",
                     "Footprint": "DIP4", "Name": "opto"}))
        + row("WIRE", "w", {}) + row("ATTR", "l", dict(parentId="w", key="NET", value="HV",
              x=1, y=2, valueVisible=True))
        + row("LINE", "seg", dict(lineGroup="w", startX=0, startY=2, endX=3, endY=4))
        + row("PORT", "port", dict(x=0, y=2, name="LV", yAxisDirection="up")),
        "pcb/main.epcb2": head() + row("BOARD", "BOARD", {"path": [["R", 0, 0, 1800, 200, 0, 0]]}),
        "main.ecfg": head("config", "CONFIG"),
        "main.evar": "{}",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode())
    project = load_project(tmp_path)
    assert project.project_kind == "eprj3"
    assert project.raw_sources == {k: v.encode() for k, v in files.items()}
    assert project.sha256 == load_project(tmp_path / "main.eprj3").sha256
    assert not project.diagnostics
    assert build_boards(project)[0].doc_end_offset == len(files["pcb/main.epcb2"].encode())
    page, = build_schematics(project)
    part, = page.parts
    assert (part.ref, part.model, part.name, part.footprint) == ("U1", "PC817", "opto", "DIP4")
    assert part.y == sch_mm(2) and part.pins[0].number == "3"
    assert part.pins[0].y == sch_mm(1)
    assert page.nets == {"HV", "LV"}
    assert page.net_labels[0].y == sch_mm(-2) and page.ports[0].y == sch_mm(2)
    assert page.wires[0].segments == [((0, sch_mm(-2)), (sch_mm(3), sch_mm(-4)))]
    for name, content in files.items():
        assert (tmp_path / name).read_bytes() == content.encode()
        assert project.source_hashes[name] == hashlib.sha256(content.encode()).hexdigest()


@pytest.mark.parametrize("bad", ["../escape.epru", r"a\..\x", "/abs", "C:/drive", r"\\host\share"])
def test_zip_slip_even_for_ignored_members(tmp_path, bad):
    path = tmp_path / "test.epro2"
    with ZipFile(path, "w") as z:
        z.writestr("data.epru", head())
        z.writestr(bad, "bad")
    with pytest.raises(ValueError, match="unsafe zip member"):
        load_project(path)


def test_archive_read_only_merge(tmp_path):
    path = tmp_path / "test.epro2"
    with ZipFile(path, "w") as z:
        z.writestr("project2.json", '{"title":"test"}')
        z.writestr("a.epru", head(client="b") + row("VIA", "v", {}))
        z.writestr("b.epru", head() + row("POLY", "v", {}))
        z.writestr("IMAGE/a", "x")
    original = path.read_bytes()
    project = load_project(path)
    assert project.project_kind == "epro2" and project.metadata["title"] == "test"
    assert project.documents["b"].records["v"].type == "VIA"
    assert project.sha256 == hashlib.sha256(original).hexdigest()
    assert path.read_bytes() == original
    assert set(project.raw_sources) == {"project2.json", "a.epru", "b.epru"}


def test_board_first_path_rect_units_and_holes():
    shape = ["R", 10, 100, 1800, 100, 0, 15]
    b = board(row("BOARD", "BOARD", {"path": [shape, ["CIRCLE", 0, 0, 50]]}),
              row("PAD", "p", dict(plated=False, hole=dict(width=0, height=0),
                                   defaultPad=dict(padType="ELLIPSE", width=10, height=5))),
              row("FILL", "slot", dict(layerId=12, fillStyle="SOLID",
                  path=[["CIRCLE", 1, 1, 1], ["R", 10, 10, 3, 6, 0, 1]])))
    assert b.outline.bounds[2] - b.outline.bounds[0] == pytest.approx(45.72)
    assert b.outline.area < 45.72 * pcb_mm(100)
    assert [h.source_type for h in b.holes] == ["FILL", "FILL"]
    assert b.copper[0].exposure == "UNKNOWN"
    assert b.max_ticket == 1
    assert not b.diagnostics


def test_bottom_components_do_not_share_local_ids_or_holes():
    footprint = head("fp", "FOOTPRINT")
    footprint += row("PAD", "p", dict(layerId=1, num="1", centerX=10, centerY=0,
                      defaultPad=dict(padType="OVAL", width=5, height=3), topSolderExpansion=0))
    footprint += row("LINE", "l", dict(layerId=1, startX=0, startY=1, endX=5, endY=1, width=1))
    footprint += row("FILL", "s", dict(layerId=12, fillStyle="SOLID", path=["CIRCLE", 1, 4, 2]))
    footprint += row("PAD", "h", dict(layerId=12, centerX=10, centerY=0, padAngle=90,
                     hole=dict(holeType="SLOT", width=8, height=2), padOffsetX=2, relativeAngle=90,
                     plated=False))
    source = footprint + head()
    for ref, x, net in [("U1", 100, "HV"), ("U2", 200, "LV")]:
        source += row("COMPONENT", ref, dict(layerId=2, x=x, y=100, angle=90, attrs={"Designator": ref}))
        source += row("ATTR", ref + "fp", dict(parentId=ref, key="Footprint", value="fp"))
        source += row("PAD_NET", ["PAD_NET", ref, "1", "p"], {"padNet": net})
        source += row("FOOTPRINT_NET", ["FOOTPRINT_NET", ref, "l"], {"net": net + "_L"})
    docs = parse_log(source).documents
    b = build_board(docs["b"], docs)
    assert len(b.components) == 2
    assert len(b.holes) == len({h.source_id for h in b.holes}) == 4
    for ref, x, net in [("U1", 100, "HV"), ("U2", 200, "LV")]:
        pad, line = [f for f in b.copper if f.component_ref == ref]
        assert pad.layer_id == line.layer_id == 2
        assert (pad.net_name, line.net_name, pad.exposure) == (net, net + "_L", "EXPOSED")
        assert pad.geom.centroid.coords[0] == pytest.approx((pcb_mm(x), pcb_mm(110)))
        slot, drill = [h for h in b.holes if h.component_ref == ref]
        assert slot.geom.centroid.coords[0] == pytest.approx((pcb_mm(x + 4), pcb_mm(101)))
        assert drill.geom.centroid.coords[0] == pytest.approx((pcb_mm(x + 2), pcb_mm(110)))
        assert drill.geom.bounds[3] - drill.geom.bounds[1] == pytest.approx(pcb_mm(8))


def test_arcs_bezier_strokes_copper_layers_and_poured():
    warnings = []
    circle = parse_pcb_path([10, 0, "ARC", 180, -10, 0, "CARC", 180, 10, 0], warnings)
    assert not warnings and circle.area == pytest.approx(0.20268, rel=0.003)
    assert parse_pcb_path([1, 1, "C", 1, 2, 3, 4, 5, 6], warnings) is None
    assert warnings[0].code == "UNSUPPORTED_BEZIER"
    trace = dict(layerId=1, startX=0, startY=0, endX=10, endY=0, width=1)
    b = board(*(row("LAYER_PHYS", ["LAYER_PHYS", layer], {"zIndex": z}) for layer, z in
                [(2, 3), (1, 1), (15, 2)]),
              row("VIA", "v", dict(viaDiameter=20, startLayerId=1, endLayerId=15)),
              row("LINE", "tiny", {**trace, "endX": 0.09}),
              row("LINE", "zero", {**trace, "width": 0}),
              row("ARC", "a", dict(**trace, angle=90)),
              row("POLY", "p", dict(layerId=1, path=[1, 1, "L", 2, 2, 3, 4], width=2)),
              row("PAD", "poly", dict(defaultPad=dict(padType="POLYGON", path=[0, 0, "L", 2, 0, 2, 1]))),
              row("PAD", "rect", dict(plated=True, defaultPad=dict(padType="RECT", width=9, height=4),
                  hole=dict(holeType="ROUND", width=2, height=2))),
              row("FILL", "c", dict(layerId=2, fillStyle="SOLID", path=["CIRCLE", 0, 0, 3])),
              row("POUR", "pour", dict(layerId=15, netName="HV")),
              # Preserve the original 2 mil radius and stroke in 10 mil cache units.
              row("POURED", ["POURED", "pour"], dict(pourFill=[
                  dict(path=[["CIRCLE", 0.3, 0.4, 0.2]], fill=True),
                  dict(path=[[0.1, 0.1, "L", 0.2, 0.2]], fill=False, strokeWidth=0.2)])))
    assert [layer.layer_id for layer in b.stack] == [1, 15, 2]
    assert [f.layer_id for f in b.copper if f.source_type == "VIA"] == [1, 15]
    assert [f.source_type for f in b.copper[2:]] == ["ARC", "POLY", "PAD", "PAD", "FILL", "POURED", "POURED"]
    assert not b.holes and not b.has_missing_poured and b.poured_ids == {"pour"}
    assert b.copper[-1].exposure == "COVERED" and b.copper[-1].net_name == "HV"
    assert [d.code for d in b.diagnostics].count("DEGENERATE_LINE") == 2


def test_missing_cache_and_negative_plane():
    b = board(row("POLY", "border", dict(layerId=11, path=["R", 0, 0, 100, 100, 0, 0])),
              row("POUR", "p", dict(layerId=1, netName="VCC")),
              row("LAYER", ["LAYER", 15], dict(layerType="PLANE", polarity="NEGATIVE")))
    assert b.outline is not None
    assert b.has_missing_poured and b.has_unverified_plane
    assert {d.code for d in b.diagnostics} == {"MISSING_POURED_CACHE", "UNVERIFIED_PLANE"}


def test_damaged_poured_ring_is_flagged_and_recovered_only_for_copper():
    bow = [0, 0, "L", 10, 10, 0, 10, 10, 0, 0, 0]
    # The same 10 mil bow tie spans one cache unit but ten PCB slot units.
    cached_bow = [0, 0, "L", 1, 1, 0, 1, 1, 0, 0, 0]
    b = board(row("POUR", "p", {"layerId": 1}),
              row("POURED", ["POURED", "p"], {"pourFill": [{"path": [cached_bow]}]}),
              row("FILL", "s", {"layerId": 12, "fillStyle": "SOLID", "path": [bow]}))
    assert not b.holes
    assert len(b.copper) == 1 and b.copper[0].geom.is_valid
    assert b.copper[0].geom.area == pytest.approx(pcb_mm(10) ** 2 / 2)
    assert {"INVALID_PATH", "REPAIRED_POURED_PATH"} <= {d.code for d in b.diagnostics}


def test_selector_links_priority_and_zero_never_imply_pass():
    b = board(rule("low", 10), rule("high", 0), rule("fallback", None, state="DEFAULT"),
              selector("hv", "high", 1), selector("lv", "low", 3), selector("other", "broken", 0))
    assert [s.rule_order for s in b.rule_selectors] == [0, 1, 3]
    assert "RULE_SELECTOR_UNRESOLVED" in [d.code for d in b.diagnostics]
    warnings = []
    chosen = resolve_creepage(b.rules, b.rule_selectors, warnings, net_names=["hv", "lv"])
    assert not warnings and chosen.rule_name == "high"
    assert chosen.creepage_mm == 0 and chosen.is_explicit_zero and chosen.ignore_layer
    assert not hasattr(chosen, "passed")
    fallback = resolve_creepage(b.rules, b.rule_selectors, warnings)
    assert fallback.creepage_mm is None and not fallback.is_explicit_zero
    assert resolve_creepage(b.rules, b.rule_selectors, warnings, net_names=["other"]) is None
    assert warnings[-1].code == "RULE_SELECTOR_UNRESOLVED"


def test_same_priority_and_ambiguous_default_are_unresolved():
    b = board(rule("r1", 10, state="DEFAULT"), rule("r2", 1, state="DEFAULT"),
              selector("a", "r1", 2), selector("b", "r2", 2))
    for nets in ([], ["a", "b"]):
        warnings = []
        assert resolve_creepage(b.rules, b.rule_selectors, warnings, net_names=nets) is None
        assert warnings[0].code == "RULE_SELECTOR_UNRESOLVED"


CACHE = Path(__file__).resolve().parents[1] / "benchmarks" / "real_projects" / "cache"


def bottom_pad_contacts(board):
    """Use existing same-net traces as an independent check on footprint placement."""
    traces = defaultdict(list)
    for f in board.copper:
        if f.layer_id == 2 and f.source_type == "LINE":
            traces[f.net_name].append(f.geom)
    bottom = {c.ref for c in board.components if c.layer_id == 2}
    pads = [f for f in board.copper if f.source_type == "PAD" and f.layer_id == 2
            and f.component_ref in bottom and f.net_name and f.net_name in traces]
    hits = sum(any(p.geom.intersects(t) for t in traces[p.net_name]) for p in pads)
    return hits, len(pads)


@pytest.mark.parametrize("name", ["DSP_C2000", "Loop0", "DigitalCurrentPower"])
def test_real_project(name, capsys):
    path = CACHE / (name + ".epro2")
    if not path.is_file():
        pytest.skip(f"no local cache for {name}")
    loaded = load_project(path)
    boards = build_boards(loaded)
    summary = inspect_real_archive_summary(loaded, boards=boards)
    contacts = {b.title: bottom_pad_contacts(b) for b in boards}
    with capsys.disabled():
        print(name, json.dumps(summary, ensure_ascii=False), "bottom contacts", contacts)
    assert loaded.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert summary["board_count"] and summary["components"]
    assert summary["schematic_pages"] and summary["parts"]
    assert all(b.outline is not None for b in boards)
    if name in ("DSP_C2000", "Loop0"):
        assert summary["board_count"] == 4
        assert summary["fill_slots"] > 0
        assert any(b["creepage"] for b in summary["boards"])
    if name == "DSP_C2000":
        assert contacts["PCB1"][0] > 0
    if name == "Loop0":
        assert all(b["edit_version"] == "4.1.140" for b in summary["boards"])
    if name == "DigitalCurrentPower":
        assert summary["isolation_hints"]
