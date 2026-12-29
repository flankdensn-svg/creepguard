"""C05 analytic fixtures and synthetic same-face routing cases. Units are mm."""

from math import asin, dist, inf, pi, sqrt
from time import perf_counter

import pytest
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box

from creepguard.air import Capsule, Circle, compute_clearance
from creepguard.creep import SlotInput, evaluate_creepage_envelope, measure_pair_both_distances
from creepguard.rules import groove_width_mm


BOARD = box(-5, -4, 5, 4)
A, B = Point(-1.1, 0), Point(1.1, 0)
X = groove_width_mm("PD2")
SQUARE = SlotInput("square", box(-1, -1, 1, 1), 2)
ROUND = SlotInput("hole", Circle((0, 0), 1), 2, True)


def codes(result):
    return {d.code for d in result.diagnostics}


def assert_interval(result, exact, width=0.05):
    assert result.lower_mm <= exact <= result.upper_mm
    assert result.upper_mm - result.lower_mm < width
    assert LineString(result.path_points_mm).length == pytest.approx(result.upper_mm)


@pytest.mark.parametrize("case,a,b,slots,gap,truth", [
    ("foot", Point(0, 0), LineString([(4, -1), (4, 1)]), (), 4.0, 4.0),
    ("square", A, B, (SQUARE,), 2.2, 2 + 2 * sqrt(1.01)),
    ("circle", Circle((-2, 0), 0.2), Circle((2, 0), 0.2), (ROUND,), 3.6,
     2 * sqrt(3) + pi / 3 - 0.4),
])
def test_c05_closed_forms(case, a, b, slots, gap, truth):
    started = perf_counter()
    air, nominal, worst = measure_pair_both_distances(
        a, b, BOARD, slots, X, required_clearance_mm=gap, required_creepage_mm=truth,
    )
    seconds = perf_counter() - started
    print(f"\nC05 {case} air=[{air.lower_mm!r}, {air.upper_mm!r}] "
          f"nominal=[{nominal.lower_mm!r}, {nominal.upper_mm!r}] total={seconds:.6f}s")
    assert air.lower_mm == air.upper_mm == gap
    assert air.state == "PASS"
    assert dist(air.point_a, air.point_b) == pytest.approx(gap)
    assert (nominal.mode, worst.mode) == ("nominal", "worst_case")
    assert_interval(nominal, truth)
    assert not nominal.crossed_slot_ids
    if case == "foot":
        assert nominal.path_points_mm == (air.point_a, air.point_b) == ((0, 0), (4, 0))
        assert nominal.state == worst.state == "PASS"
    elif case == "square":
        assert nominal.state == "PASS"
        assert BOARD.difference(SQUARE.geom).covers(LineString(nominal.path_points_mm))
        assert len(nominal.path_points_mm) == 4
    else:
        assert nominal.lower_mm < truth < nominal.upper_mm
        assert nominal.state == "UNMEASURED"
        assert LineString(nominal.path_points_mm).distance(Point(0, 0)) >= 1 - 1e-14


def long_slot(width):
    return SlotInput("route", box(-width / 2, -2, width / 2, 2), width)


def test_pd2_dust_bridge_gives_no_distance_credit():
    air, nominal, worst = measure_pair_both_distances(A, B, BOARD, [long_slot(0.95)], X)
    for result in (nominal, worst):
        assert result.bridged_slot_ids == result.crossed_slot_ids == ("route",)
        assert not result.effective_slot_ids
        assert result.lower_mm == result.upper_mm == air.lower_mm == air.upper_mm == 2.2
        assert not codes(result)


def test_pd2_tolerance_flips_creepage_only():
    reference = compute_clearance(A, B, 2.3)
    air, nominal, worst = measure_pair_both_distances(
        A, B, BOARD, iter([long_slot(1.05)]), X, required_clearance_mm=2.3, required_creepage_mm=3,
    )
    assert air == reference
    assert (air.state, nominal.state, worst.state) == ("FAIL", "PASS", "FAIL")
    assert nominal.effective_slot_ids == worst.bridged_slot_ids == worst.crossed_slot_ids == ("route",)
    assert not nominal.bridged_slot_ids and not worst.effective_slot_ids
    assert nominal.lower_mm > 3
    assert worst.lower_mm == worst.upper_mm == air.lower_mm == 2.2
    for result in (nominal, worst):
        assert "TOLERANCE_MARGIN_WARNING" in codes(result)
        assert result.diagnostics[0].source == "route"


def test_pd2_inclusive_worst_width_and_half_tolerance_per_wall():
    _, nominal, worst = measure_pair_both_distances(A, B, BOARD, [long_slot(1.2)], X)
    assert nominal.effective_slot_ids == worst.effective_slot_ids == ("route",)
    assert not worst.diagnostics
    assert_interval(nominal, 1.2 + 2 * sqrt(0.5**2 + 2**2))
    assert_interval(worst, 1.0 + 2 * sqrt(0.6**2 + 1.9**2))
    assert worst.upper_mm < nominal.lower_mm


@pytest.mark.parametrize("layer_pair", [(1, 2), ("BOTTOM", "TOP")])
def test_cross_layer_no_projected_distance(layer_pair):
    air, nominal, worst = measure_pair_both_distances(
        A, B, BOARD, [SQUARE], X, layer_id=layer_pair,
        required_clearance_mm=1.0, required_creepage_mm=1.0,
    )
    assert air.point_a is air.point_b is None
    for measurement in (air, nominal, worst):
        assert measurement.state == "UNMEASURED"
        assert codes(measurement) == {"CROSS_LAYER_UNSUPPORTED"}
        assert measurement.lower_mm == 0 and measurement.upper_mm == inf


def test_air_capsules_and_shared_contact():
    a = Capsule((-1, 0), (1, 0), 0.25)
    b = Capsule((0, 3), (0, 4), 0.5)
    result = compute_clearance(a, b, net_a="L", net_b="N", source_a="pad", source_b="track")
    assert result.lower_mm == result.upper_mm == 2.25
    assert (result.point_a, result.point_b) == ((0, 0.25), (0, 2.5))
    assert (result.net_a, result.net_b, result.source_a, result.source_b) == ("L", "N", "pad", "track")
    contact = compute_clearance(a, Circle((0, 0.5), 0.4), required_mm=0.1)
    assert contact.point_a == contact.point_b
    assert contact.lower_mm == contact.upper_mm == 0
    assert contact.state == "FAIL"
    assert compute_clearance(Point(0, 0), b).lower_mm == 2.5


@pytest.mark.parametrize("required,state", [(1.75, "PASS"), (2, "UNMEASURED"),
                                             (2.25, "UNMEASURED"), (2.251, "FAIL")])
def test_air_interval_comparisons(required, state):
    result = compute_clearance(Point(0, 0), Point(2, 0), required, tol_mm=0.25)
    assert (result.lower_mm, result.upper_mm) == (1.75, 2.25)
    assert result.state == state


def test_reflex_vertex_projects_to_track_interior():
    track = LineString([(-3, -2), (-3, 2)])
    path = evaluate_creepage_envelope(track, Point(2, 0), BOARD, [SQUARE], X)
    assert_interval(path, 4 + sqrt(2))
    x, y = path.path_points_mm[0]
    assert x == -3 and abs(y) == 1
    assert BOARD.difference(SQUARE.geom).covers(LineString(path.path_points_mm))


def test_parallel_contacts_with_both_ends_obscured():
    left, right = (LineString([(x, -2), (x, 2)]) for x in (-3, 3))
    cuts = [SlotInput("north", box(-1, 1, 1, 3), 2), SlotInput("south", box(-1, -3, 1, -1), 2)]
    path = evaluate_creepage_envelope(left, right, BOARD, cuts, X)
    assert_interval(path, 6)
    assert abs(path.path_points_mm[0][1]) <= 1
    assert BOARD.difference(cuts[0].geom.union(cuts[1].geom)).covers(LineString(path.path_points_mm))


def test_blocked_euclidean_pair_can_have_a_shorter_visible_direct_alternative():
    left = MultiLineString([[(-2, -0.5), (-2, 0.5)], [(-2.0625, 2), (-2.0625, 3)]])
    right = LineString([(2, -0.5), (2, 3)])
    assert compute_clearance(left, right).lower_mm == 4
    path = evaluate_creepage_envelope(left, right, BOARD, [SQUARE], X)
    assert_interval(path, 4.0625)
    assert len(path.path_points_mm) == 2
    assert path.path_points_mm[0][1] >= 2


def test_a_short_intrusion_into_a_slot_is_still_blocked():
    a, b = Point(-1.0001, 0.9999), Point(1.0001, 0.9999)
    path = evaluate_creepage_envelope(a, b, BOARD, [SQUARE], X)
    assert path.lower_mm > a.distance(b)
    assert BOARD.difference(SQUARE.geom).covers(LineString(path.path_points_mm))


def test_partial_occlusion_and_grazing_a_second_corner():
    cuts = [SlotInput("first", box(-2, -1, -1, 1), 1), SlotInput("second", box(0, -3, 1, 2), 1)]
    track = LineString([(4, -3), (4, 3)])
    result = evaluate_creepage_envelope(Point(-4, 0), track, BOARD, cuts, X)
    assert_interval(result, sqrt(20) + 4)
    assert result.path_points_mm[-1] == (4, 2)
    assert BOARD.difference(cuts[0].geom.union(cuts[1].geom)).covers(LineString(result.path_points_mm))


def test_concave_board_notch_and_clipped_slot_agree():
    notch = SlotInput("notch", box(-1, -1, 1, 6), 2)
    a, b = Point(-2, 0), Point(2, 0)
    for board, slots in ((BOARD, [notch]), (BOARD.difference(notch.geom), [])):
        result = evaluate_creepage_envelope(a, b, board, slots, X)
        assert_interval(result, 2 + 2 * sqrt(2))
        assert result.path_points_mm[1:-1] == ((-1, -1), (1, -1))


@pytest.mark.parametrize("a,b,cut", [
    (A, B, box(-0.6, -5, 0.6, 5)),
    (Point(0, 0), Point(3, 0), Polygon(box(-2, -2, 2, 2).exterior, [box(-1, -1, 1, 1).exterior])),
])
def test_board_cut_is_never_a_pass(a, b, cut):
    result = evaluate_creepage_envelope(a, b, BOARD, [SlotInput("cut", cut, 1.2)], X, required_mm=1)
    assert result.lower_mm == result.upper_mm == inf
    assert result.state == "UNMEASURED"
    assert not result.path_points_mm
    assert "DISCONNECTED_BOARD" in codes(result)


def test_worst_case_erodes_both_boundaries_of_a_ring_slot():
    ring = box(-2, -2, 2, 2).difference(box(-0.75, -0.75, 0.75, 0.75))
    slot = SlotInput("ring", ring, 1.25)
    outside = evaluate_creepage_envelope(Point(-3, 0), Point(3, 0), BOARD, [slot], X,
                                          mode="worst_case")
    assert outside.effective_slot_ids == ("ring",)
    assert outside.lower_mm == pytest.approx(3.8 + 2 * sqrt(1.1**2 + 1.9**2))
    assert outside.upper_mm == pytest.approx(outside.lower_mm)
    # The inner island grows by 0.1 mm on each side when the cut narrows.
    inside = evaluate_creepage_envelope(Point(-0.8, 0), Point(0.8, 0), BOARD, [slot], X,
                                         mode="worst_case")
    assert_interval(inside, 1.6)


def test_terminal_entirely_off_the_surface_is_unmeasured():
    path = evaluate_creepage_envelope(Point(0, 0), Point(3, 0), BOARD, [SQUARE], X,
                                       required_mm=1.0)
    assert path.state == "UNMEASURED"
    assert not path.path_points_mm
    assert "NO_SURFACE_PATH" in codes(path)


def test_refinement_and_segment_limit_for_round_ended_slot():
    slot = SlotInput("oval", Capsule((-1, 0), (1, 0), 1), 2, True)
    args = Point(-3, 0), Point(3, 0), Circle((0, 0), 5), [slot], X
    truth = 2 + 2 * sqrt(3) + pi / 3
    coarse = evaluate_creepage_envelope(*args, required_mm=truth, max_interval_mm=0.001,
                                         max_segments=32)
    assert coarse.state == "UNMEASURED"
    assert "INTERVAL_NOT_CONVERGED" in codes(coarse)
    fine = evaluate_creepage_envelope(*args, max_interval_mm=0.001)
    assert_interval(fine, truth, 0.001)
    assert fine.upper_mm - fine.lower_mm < coarse.upper_mm - coarse.lower_mm
    worst = evaluate_creepage_envelope(*args, mode="worst_case")
    assert_interval(worst, 2 + 2 * sqrt(4 - 0.9**2) + 2 * 0.9 * asin(0.9 / 2))


def test_five_effective_slots_under_three_seconds():
    slots = []
    for i, x in enumerate((-6, -3, 0, 3, 6)):
        y = 0.8 if i % 2 else -0.8
        slots.append(SlotInput(str(i), Capsule((x, y - 1.5), (x, y + 1.5), 0.7), 1.4, True))
    left, right = Circle((-9, 0), 0.35), Circle((9, 0), 0.35)
    board = box(-12, -7, 12, 7)
    started = perf_counter()
    air, nominal, worst = measure_pair_both_distances(left, right, board, slots, X)
    seconds = perf_counter() - started
    print(f"\n5 slots total={seconds:.6f}s")
    for result in (nominal, worst):
        assert len(result.effective_slot_ids) == 5
        assert result.lower_mm > air.upper_mm
        assert 0 <= result.upper_mm - result.lower_mm < 0.05
    assert seconds < 3.0
