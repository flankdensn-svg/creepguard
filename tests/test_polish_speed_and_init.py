"""Exact visibility-graph comparisons and read-only configuration drafts."""

import hashlib
import json
import re
import shutil
import sys
import tomllib
from itertools import combinations
from math import dist, inf
from pathlib import Path

import networkx as nx
import pytest
from shapely import union_all
from shapely.geometry import GeometryCollection, LineString, MultiPoint, MultiPolygon, Point, box
from shapely.ops import nearest_points

from creepguard import cli, creep
from creepguard.domain import UNDERBODY_FORBIDDEN, build_domain_model, load_creepguard_config
from creepguard.model import SchPart, SchPin, SchematicIR
from test_cli_mcp_html import project_at


SYNTHETIC = Path(__file__).resolve().parents[1] / "benchmarks/synthetic"


def _direct_candidates(a, b):
    for p in dict.fromkeys(p for edge in a for p in edge):
        for edge in b:
            yield p, creep._foot(p, *edge)
    for q in dict.fromkeys(q for edge in b for q in edge):
        for edge in a:
            yield creep._foot(q, *edge), q


def _brute_routes(surface, a, b):
    """Unbounded direct product and all visible corner pairs, without solver pruning."""
    def shortest(pairs):
        for length, edge in sorted((dist(*e), e) for e in set(pairs)):
            if creep._visible(surface, *edge):
                return length
        return inf

    edges_a, edges_b = list(creep._edges(a)), list(creep._edges(b))
    direct = shortest(_direct_candidates(edges_a, edges_b))
    vertices, _ = creep._corners(surface)
    graph = nx.Graph()
    graph.add_nodes_from(["A", "B", *vertices])
    for v in vertices:
        tangents = [w for w, (u, z) in vertices.items()
                    if w != v and creep._turn(v, w, u) * creep._turn(v, w, z) >= 0]
        for terminal, edges in (("A", edges_a), ("B", edges_b)):
            points = {creep._foot(v, *edge) for edge in edges}
            points.update(p for edge in edges for p in edge)
            points.update(creep._shadow_limits(v, tangents, edges))
            length = shortest((v, p) for p in points)
            if length < inf:
                graph.add_edge(terminal, v, weight=length)
    for u, v in combinations(vertices, 2):
        if creep._visible(surface, u, v):
            graph.add_edge(u, v, weight=dist(u, v))
    return direct, nx.shortest_path_length(graph, "A", "B", weight="weight")


def _check_routes(surface, a, b):
    # Exercise the bounded search, not the nearest_points fast path.
    assert not surface.covers(LineString(nearest_points(a, b)))
    direct, bent = _brute_routes(surface, a, b)
    for start, end in ((a, b), (b, a)):
        route = creep._geodesic(surface, start, end)
        assert route.length == pytest.approx(min(direct, bent), abs=1e-12, rel=0)
        assert surface.covers(LineString(route.points))
        assert start.distance(Point(route.points[0])) <= 1e-12
        assert end.distance(Point(route.points[-1])) <= 1e-12
    return direct, bent


@pytest.mark.parametrize("offset", [3.25, 6.5])
def test_multipart_pads_match_full_graph(offset, monkeypatch):
    def pads(side):
        parts = [box(3 * side, -0.4, 3.5 * side, 0.4),
                 box(offset * side, 3, (offset + 0.5) * side, 3.5)]
        for i in range(20):
            x, y = (12 + 2 * (i % 5)) * side, 2 * (i // 5) - 3
            parts.append(Point(x, y).buffer(0.4, quad_segs=2) if i % 2
                         else box(x - 0.3, y - 0.4, x + 0.3, y + 0.4))
        return MultiPolygon(parts)

    holes = [box(-1, -2, 1, 2), box(-6, 5, -5, 9), Point(5, -6).buffer(1, quad_segs=2)]
    surface = box(-24, -12, 24, 12).difference(union_all(holes))
    a, b = pads(-1), pads(1)
    direct, bent = _check_routes(surface, a, b)
    assert (direct < bent) if offset == 3.25 else (bent < direct)

    # Count projections to catch a regression to the Cartesian product
    # independently of CPU speed and of contact searches in the graph.
    calls = 0
    foot = creep._foot

    def counted(*args):
        nonlocal calls
        calls += 1
        return foot(*args)

    monkeypatch.setattr(creep, "_foot", counted)
    parts_a, parts_b = list(creep._parts(a)), list(creep._parts(b))
    list(creep._direct_candidates_bounded(parts_a, parts_b, [bent]))
    exhaustive = 2 * len(list(creep._edges(a))) * len(list(creep._edges(b)))
    assert calls < exhaustive // 10


def test_interior_copper_ring_and_nested_parts():
    surface = box(-12, -12, 12, 12).difference(box(3.5, -1, 4.5, 1))
    ring = box(-8, -8, 8, 8).difference(box(-5, -5, 5, 5))
    track = LineString([(-10, -1), (-10, 1)])
    a = GeometryCollection([track, GeometryCollection([ring, Point(-9, 4)])])
    b = MultiPoint([(3, 0), (2.9, 2.6)])
    direct, bent = _check_routes(surface, a, b)
    assert direct == pytest.approx(2.1) and direct < bent


def test_last_corner_needs_only_a_b_contact():
    # Each side sees only its own wall. The shortest path also needs an
    # intermediate edge between different holes, absent from the wall graph.
    surface = box(-10, -8, 10, 8).difference(union_all([box(-3, -6, -2, 1), box(2, -1, 3, 6)]))
    direct, bent = _check_routes(surface, Point(-5, 0), Point(5, 0))
    assert direct == inf and bent < inf


def test_long_visible_contact_is_not_a_lower_bound():
    # The upper hole gives a feasible 4.716 mm bound. At (1, 1), the visible
    # A pad costs 3.45 mm, but arriving via (-1, 1) costs only 3.281 mm.
    # Subtracting 3.45 would discard the winning link from (1, 1) to B.
    holes = [box(-1, -1, 1, 1), box(1.25, 0.85, 1.65, 2.5), box(0, 10, 2, 13)]
    surface = box(-6, -6, 6, 16).difference(union_all(holes))
    a = MultiPoint([(-2, 0.2), (-2.45, 1), (-1, 11)])
    b = MultiPoint([(2, 0.2), (1.85, 1.5), (2.1, 11.4), (3.3, 9.9)])
    direct, bent = _check_routes(surface, a, b)
    assert bent < direct and bent == pytest.approx(4.56124969497314, abs=1e-12)


def test_link_limit_is_strict_and_updates_the_generator():
    surface = box(-1, -1, 5, 1)
    edge = ((0, 0), (2, 0))
    assert creep._shortest_link(surface, [edge], limit=2) == creep._NO_PATH
    bound = [3.0]

    def pairs():
        yield from [edge] * 256
        assert bound[0] == 2
        yield (0, 0), (1, 0)

    route = creep._shortest_link(surface, pairs(), limit=bound[0], limit_ref=bound)
    assert route.length == bound[0] == 1


@pytest.mark.parametrize("model,size", [
    ("NSM2015", 8), ("NSM2015", 16), ("NSM2016", 16),
    ("ACS712", 8), ("ACS724", 16), ("TMCS1100", 8),
])
def test_isolated_sensor_forbids_underbody_slot(model, size):
    nets = tuple(f"N{i}" for i in range(1, size + 1))
    pins = [SchPin(str(i), "", i, 0, net) for i, net in enumerate(nets, 1)]
    part = SchPart("s", "U5", "", model, f"SOIC-{size}", pins, {}, 0, 0)
    domains = build_domain_model(SchematicIR("p", "", [part]))
    edge, = domains.edges
    assert edge.device_type == "ISOLATED_SENSOR" and edge.state == "DECLARED"
    assert edge.side_a_nets == nets[:size // 2]
    assert edge.side_b_nets == nets[size // 2:]
    assert domains.underbody_policy["U5"] == edge.underbody_slot == UNDERBODY_FORBIDDEN


def _hashes(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name,count,targets", [
    ("relay_220v_control", 2, 12), ("poe_bms_driver", 1, 49),
])
def test_init_round_trip_is_unconfirmed_and_read_only(tmp_path, capsys, name, count, targets):
    original = SYNTHETIC / name
    before = _hashes(original)
    root = shutil.copytree(original, tmp_path / name)
    draft = tmp_path / "草稿" / "creepguard.toml"
    args = ["init", str(root)]
    assert cli.main([*args, "--out", str(draft)]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    response = json.loads(captured.out)
    assert response["status"] == "DRAFT" and response["geometry"] == "UNMEASURED"
    assert response["exit"] == 0 and response["codes"] == ["DRAFT_CONFIG_UNCONFIRMED"]
    assert response["edge_count"] == response["pair_count"] == count
    assert response["out"] == str(draft)
    text = response["config_toml"]
    assert draft.read_bytes() == text.encode("utf-8") and text.startswith("#")
    config = load_creepguard_config(draft)
    assert config.standard == {"pollution_degree": 2}
    assert config.fab == {"slot_width_tol_mm": 0.2}
    nets = [net for group in config.domains.values() for net in group.nets]
    assert len(set(nets)) == len(nets) and "" not in nets
    assert all(re.fullmatch("[a-z0-9_]+", key) for key in config.domains)
    assert len(config.pairs) == count
    for pair in config.pairs:
        assert pair.spec_confirmed is False and pair.insulation == "BASIC"
        assert pair.basis.startswith("DRAFT_FROM_INIT:")
        assert pair.required_creepage_mm is pair.required_clearance_mm is None
        assert not pair.clearance_basis and pair.a != pair.b
        assert all(ep.startswith("domain:") and ep[7:] in config.domains for ep in (pair.a, pair.b))
    a = cli.assess(root, config=draft)
    assert response["board_uuid"] == a.board.board_uuid and response["title"] == a.board.title
    assert response["underbody_policy"] == a.underbody_policy
    assert a.domains.unknown_nets == set(nets)
    assert len(a.targets) == targets and all(t.thresholds.write_allowed is False for t in a.targets)
    assert a.geometry == "UNMEASURED" and a.plan() is None
    assert "MISSING_CONDUCTOR" not in a.codes
    for edge in a.domains.edges:
        assert all(s in text for s in (edge.component_ref, edge.device_type, edge.underbody_slot))
    if name == "relay_220v_control":
        assert config.pairs[0].b == config.pairs[1].a
    else:
        assert config.domains["other_nets"].category == "UNKNOWN"
        assert set(config.domains["other_nets"].nets) == {"AUX_SENSE", "POE_48V"}

    assert cli.main([*args, "--format", "text", "--board", a.board.title]) == 0
    raw = capsys.readouterr().out
    assert raw == text and tomllib.loads(raw)["pairs"]
    assert cli.main([*args, "--board", a.board.board_uuid, "--out", str(draft)]) == 2
    assert json.loads(capsys.readouterr().out)["codes"] == ["CONFIG_EXISTS"]
    assert draft.read_bytes() == text.encode("utf-8")
    assert _hashes(root) == _hashes(original) == before


def test_init_no_barrier_escapes_names_and_ignores_existing_config(tmp_path, capsys):
    net = '高"压\\支路\n\x7f'
    root, source, config = project_at(tmp_path / "board", net=net)
    config.write_text("not valid TOML", encoding="utf-8")
    with source.open("ab") as stream:
        stream.write(b'\n{"type":"NET","id":["NET","UNROUTED"]}||{}|')
    before = _hashes(root)
    args = ["init", str(root)]
    assert cli.main(args) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["edge_count"] == response["pair_count"] == 0 and response["out"] is None
    data = tomllib.loads(response["config_toml"])
    assert "pairs" not in data
    assert data["domains"]["primary"]["nets"] == data["domains"]["secondary"]["nets"] == []
    assert set(data["domains"]["other_nets"]["nets"]) == {net, "GND", "UNROUTED"}
    draft = tmp_path / "new.toml"
    assert cli.main([*args, "--format", "text", "--out", str(draft)]) == 0
    summary = capsys.readouterr().out
    assert str(draft) in summary and "spec_confirmed = false" in summary and len(summary.splitlines()) == 1
    assert draft.read_text(encoding="utf-8") == response["config_toml"]
    assert cli.main([*args, "--board", "absent"]) == 2
    assert json.loads(capsys.readouterr().out)["codes"] == ["BOARD_NOT_FOUND"]
    assert _hashes(root) == before


def test_draft_transitive_sharing_duplicate_refs_and_reversed_pairs():
    def part(ref, nets):
        pins = [SchPin(str(i), "", i, 0, n) for i, n in enumerate(nets, 1)]
        return SchPart(ref, ref, "", "PC817", "DIP-4", pins, {}, 0, 0)

    model = build_domain_model(SchematicIR("p", "", [
        part("U-1", "ABXY"), part("U2", "CDWZ"), part("U3", "XWBD"),
        part("U 1", "MNYZ"), part("U4", "YXYZ"),
    ]))
    text, count = cli._draft_toml(model, set(model.net_to_domain))
    data = tomllib.loads(text)
    assert count == len(data["pairs"]) == 2
    assert set(data["domains"]) == {"u_1_side_a", "u_1_side_b", "side_a_4"}
    assert data["domains"]["u_1_side_a"]["nets"] == list("ABCD")
    assert data["domains"]["u_1_side_b"]["nets"] == list("WXYZ")
    assert all(p["a"] != p["b"] for p in data["pairs"])


def test_init_refuses_unsafe_targets(tmp_path, capsys):
    root, source, config = project_at(tmp_path / "board")
    link = tmp_path / "alias.toml"
    link.hardlink_to(source)
    before = _hashes(root)
    outputs = [tmp_path, source, link, *(tmp_path / f"new.{ext}" for ext in
                                       ("eprj3", "EPCB2", "esch2", "epro2", "bak"))]
    for out in outputs:
        assert cli.main(["init", str(root), "--out", str(out)]) == 2
        assert json.loads(capsys.readouterr().out)["codes"] == ["UNSAFE_OUTPUT"]
    assert cli.main(["init", str(root), "--out", str(config)]) == 2
    assert json.loads(capsys.readouterr().out)["codes"] == ["CONFIG_EXISTS"]
    assert not list(tmp_path.glob("new.*"))
    assert _hashes(root) == before


def test_init_refuses_dangling_symlink(tmp_path, capsys, monkeypatch):
    root, _, _ = project_at(tmp_path / "board")
    link, target = tmp_path / "link.toml", tmp_path / "target.toml"
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows without the create-symbolic-link privilege.
        is_symlink = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == link or is_symlink(p))
    assert cli.main(["init", str(root), "--out", str(link)]) == 2
    assert json.loads(capsys.readouterr().out)["codes"] == ["UNSAFE_OUTPUT"]
    assert link.is_symlink() and not target.exists()


@pytest.mark.parametrize("fmt,tty", [("json", False), ("json", True), ("text", False), ("text", True)])
def test_progress_only_on_interactive_text_fix(tmp_path, monkeypatch, capsys, fmt, tty):
    root, _, _ = project_at(tmp_path / "board")
    monkeypatch.setattr(sys.stderr, "isatty", lambda: tty)
    assert cli.main(["fix", str(root), "--dry-run", "--format", fmt, "--offset-stress", "0.1"]) == 0
    captured = capsys.readouterr()
    if fmt == "json":
        assert json.loads(captured.out)["status"] == "PLANNED"
    if fmt == "text" and tty:
        lines = captured.err.splitlines()
        assert all(line.startswith("[CreepGuard] ") for line in lines)
        assert "基准" in lines[0] and "1/3" in lines[1]
        assert "完成" in lines[-2] and "偏移" in lines[-1]
    else:
        assert captured.err == ""
