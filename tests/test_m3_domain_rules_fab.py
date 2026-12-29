"""M3 synthetic circuits and rule examples. No board-level compliance claims."""

from dataclasses import replace

import pytest

from creepguard.domain import (
    UNKNOWN_DOMAIN, CreepGuardConfig, DomainDef, PairRule, build_domain_model,
    load_creepguard_config,
)
from creepguard.fab import FabProfile, check_copper_to_slot_margin, evaluate_slot_effectiveness
from creepguard.model import BoardIR, PourInfo, SchPart, SchPin, SchematicIR, SchWire
from creepguard.rules import (
    GROOVE_RULES, PROJECT_SPEC_VERIFIED, RULE_UNVERIFIED, VERIFIED_PUBLIC, groove_width_mm,
    resolve_pair_thresholds, resolve_requirement, trace_pair_thresholds,
)
from creepguard.selector import RuleRecord, RuleSelector, resolve_creepage


def part(ref, model, *pins):
    terminals = [SchPin(str(i), name, i, 0, net) for i, (name, net) in enumerate(pins, 1)]
    return SchPart(ref, ref, model, model, "", terminals, {}, 0, 0)


def link(ref, model, a, b):
    return part(ref, model, ("1", a), ("2", b))


def codes(result):
    return {d.code for d in result.diagnostics}


PAIR = PairRule("net:L", "net:N", "BASIC", rms_v=250)
IEC = {"standard_id": "IEC 60664-1:2020", "pollution_degree": 2, "cti": 175}


@pytest.mark.parametrize("ref", ["BR1", "MB1", "KBP1", "GBJ1", "DB1"])
def test_fuse_bridge_directed_propagation_and_distinct_potentials(ref):
    page = SchematicIR("p", "rectifier", [
        part(ref, "", ("+", "HV+"), ("~", "N"), ("-", "HV-"), ("~", "L_FUSED")),
        link("L1", "10uH", "HV+", "VOUT"),
        link("F1", "250mA", "L", "L_FUSED"),
    ])
    domain = DomainDef("mains", "MAINS_HV", ("L", "N"), voltage_rms_v=230)
    line = PairRule("net:L_FUSED", "net:N", "FUNCTIONAL", rms_v=230)
    bus = PairRule("net:HV+", "net:HV-", "BASIC", dc_v=325)
    cfg = CreepGuardConfig({"mains": domain}, [line, bus])
    graph = build_domain_model(page, cfg)
    assert graph.net_to_domain == dict.fromkeys(("L", "N", "L_FUSED", "HV+", "HV-", "VOUT"), "mains")
    assert graph.rules_for("N", "L_FUSED") == [line]
    assert graph.rules_for("HV+", "HV-") == [bus]
    assert graph.rules_for("L", "VOUT") == []  # no voltage inferred from the domain
    dc = DomainDef("bus", "HIGH_DC", ("HV+",))
    reverse = build_domain_model(page, CreepGuardConfig({"bus": dc}))
    assert {"L_FUSED", "N", "HV-"} <= reverse.unknown_nets


def test_two_relay_poles_and_direction_independent_isolator():
    relay = part("K1", "G5V-2", ("A1", "DRV"), ("A2", "0V"),
                 ("COM1", "C1"), ("NO1", "N1"), ("NC1", "X1"),
                 ("2COM", "C2"), ("2NO", "N2"), ("2NC", "X2"))
    iso = part("U1", "ISO7721", ("VCC1", "V1"), ("INA", "TX"), ("OUTB", "RX"),
               ("GND1", "G1"), ("GND2", "G2"), ("INB", "R2"), ("OUTA", "T2"), ("VCC2", "V2"))
    iso.pins.reverse()  # symbol order need not be package order
    graph = build_domain_model(SchematicIR("p", "", [relay, iso]), {
        "domains": {"LV": {"category": "SELV", "nets": ["V1", "C1"]}},
    })
    k1, k2, u = graph.edges
    assert k1.side_a_nets == k2.side_a_nets == ("DRV", "0V")
    assert k1.side_b_nets == ("C1", "N1", "X1")
    assert k2.side_b_nets == ("C2", "N2", "X2")
    assert set(u.side_a_nets) == {"TX", "RX", "V1", "G1"}
    assert set(u.side_b_nets) == {"T2", "R2", "V2", "G2"}
    assert {"TX", "RX", "N1", "C2"} <= graph.unknown_nets
    assert not graph.bypass_shorts


def opto(model="PC817"):
    return part("U1", model, ("A", "L"), ("K", "RET"), ("E", "GND"), ("C", "OUT"))


@pytest.mark.parametrize("model", ["PC817", "EL817C", "TLP291", "MOC3021", "ADuM1201",
                                   "ISO1540", "ISO1640", "SI8610", "UCC21520"])
def test_zero_ohm_bypass_even_without_domain_labels(model):
    page = SchematicIR("p", "", [opto(model), link("R1", "0Ω", "L", "MID"),
                                 link("R2", "0R00", "MID", "GND")])
    graph = build_domain_model(page)
    assert "BYPASS_SHORT" in codes(graph)
    assert graph.bypass_shorts == graph.edges
    assert graph.bypass_shorts[0].state == "FAIL"
    assert graph.bypass_shorts[0].component_ref == "U1"
    assert graph.unknown_nets and graph.state == "FAIL"


def test_partial_pin_list_uses_footprint_and_rotated_wire_endpoints():
    iso = opto("ISO7721")
    iso.pins[2].number = "7"
    iso.pins[3].number = "8"
    iso.pins[0].x, iso.pins[0].y = 0.0, 1.0 + 1e-14
    iso.pins[2].x, iso.pins[2].y = 4.0, 1.0
    iso.pins[0].net_name = iso.pins[2].net_name = ""
    page = SchematicIR("p", "", [iso], [SchWire("w", "BYPASS", [((0, 1), (4, 1))])])
    unresolved = build_domain_model(page)
    assert "PIN_GROUPS_UNRESOLVED" in codes(unresolved)
    assert unresolved.state == "UNMEASURED"
    iso.footprint = "SOIC-8"
    graph = build_domain_model(page)
    assert graph.state == "FAIL"
    assert "BYPASS_SHORT" in codes(graph)
    assert "" not in graph.net_to_domain


def test_bridge_pin_override_and_same_domain_endpoint_matching():
    page = SchematicIR("p", "", [part("BR1", "", ("1", "P"), ("2", "N"),
                                     ("3", "M"), ("4", "L"))])
    cfg = {
        "domains": {"mains": {"category": "MAINS_HV", "nets": ["N", "L"]}},
        "pairs": [{"a": "domain:mains", "b": ["N", "L"], "insulation": "FUNCTIONAL"}],
    }
    assert build_domain_model(page, cfg).unknown_nets == {"P", "M"}
    cfg["overrides"] = {"components": {"BR1": {"pin_groups": [[2, 4], [1, 3]]}}}
    graph = build_domain_model(page, cfg)
    assert graph.state == "RESOLVED" and not graph.unknown_nets
    assert graph.rules_for("L", "N") and not graph.rules_for("N", "N")


def test_wired_bypass_at_t_junction_but_not_plain_crossing():
    iso = opto()
    iso.pins[0].x, iso.pins[0].y = 0, 1
    iso.pins[2].x, iso.pins[2].y = 2, 2
    iso.pins[1].x = -1
    horizontal = SchWire("a", "L", [((0, 1), (4, 1))])
    vertical = SchWire("b", "GND", [((2, -1), (2, 2))])
    page = SchematicIR("p", "", [iso], [horizontal, vertical])
    assert not build_domain_model(page).bypass_shorts
    vertical.segments = [((2, 1), (2, 2))]
    assert build_domain_model(page).bypass_shorts[0].state == "FAIL"
    iso.pins[2].net_name = "L"
    assert "BYPASS_SHORT" in codes(build_domain_model(SchematicIR("p", "", [iso])))


def test_only_zero_ohm_and_wire_create_bypass_and_multicoil_does_not_propagate():
    page = SchematicIR("p", "", [opto(), link("F1", "", "L", "GND"),
                                 link("R1", "0.1R", "L", "OUT"),
                                 part("L1", "", ("1", "L"), ("2", "A"), ("3", "B"), ("4", "C"))])
    graph = build_domain_model(page, {"domains": {"hv": {"category": "MAINS_HV", "nets": ["L"]}}})
    assert graph.net_to_domain["GND"] == "hv"
    assert not graph.bypass_shorts
    assert {"A", "B", "C", "OUT"} <= graph.unknown_nets


def test_wire_aliases_match_rules_but_zero_ohm_preserves_net_identity():
    page = SchematicIR("p", "", [link("W1", "wire", "L", "alias"),
                                 link("R1", "0R", "alias", "SW")], nets={"N"})
    cfg = CreepGuardConfig({"hv": DomainDef("hv", "MAINS_HV", ("L", "N"))}, [PAIR])
    graph = build_domain_model(page, cfg)
    assert graph.same_node("L", "alias") and not graph.same_node("alias", "SW")
    assert graph.net_to_domain["SW"] == "hv"
    assert graph.rules_for("alias", "N") == [PAIR]
    assert not graph.rules_for("SW", "N")


def test_coupling_does_not_assign_domain_and_hints_do_not_approve():
    page = SchematicIR("p", "", [link("CY1", "Y2", "AC_L", "GND"),
                                 link("CX1", "X2", "AC_L", "AC_N"),
                                 part("TX1", "", ("PRI1", "AC_L"), ("SEC1", "5V"))])
    board = BoardIR("b", "", 1, 0, pours=[PourInfo("f", 1, "3V3", [])])
    graph = build_domain_model(page, {
        "domains": {"mains": {"category": "MAINS_HV", "nets": ["AC_L"]}},
        "pairs": [{"a": "domain:mains", "b": "net:GND", "insulation": "REINFORCED", "rms_v": 250}],
    }, board=board, nets=["PE", "EARTH", "MAINS", "HV", "220V", "unclassified"])
    assert [e.device_type for e in graph.edges] == ["Y_CAP", "X_CAP", "TRANSFORMER"]
    assert all(e.state == "COUPLED" for e in graph.edges)
    assert graph.unknown_nets == set(graph.net_to_domain) - {"AC_L"}
    assert graph.net_to_domain["GND"] == UNKNOWN_DOMAIN
    assert {UNKNOWN_DOMAIN, "DOMAIN_HINT"} <= codes(graph)
    rule, = graph.rules_for("GND", "AC_L")
    result = resolve_requirement(rule, IEC, reference_mode=True)
    assert result.state == "UNMEASURED" and result.required_mm is None
    assert UNKNOWN_DOMAIN in codes(result)
    assert resolve_requirement(rule, dict(IEC, metric="X_GROOVE")).state == "UNMEASURED"


def test_toml_precedence_endpoints_and_explicit_physical_groups(tmp_path):
    path = tmp_path / "creepguard.toml"
    path.write_text("""
[domains.mains]
category = "MAINS_HV"
patterns = ["A*"]
nets = ["A1", "A3"]
voltage_rms_v = 230
[domains."逻辑"]
category = "SELV"
nets = ["A2"]
[[pairs]]
a = "domain:mains"
b = "nets:[A2,A3]"
insulation = "REINFORCED"
rms_v = 250
[standard]
id = "IEC 60664-1:2020"
pd = "PD2"
material_group = "IIIa"
reference_mode = true
[fab]
slot_width_tol_mm = 0.1
[overrides]
A3 = "逻辑"
[overrides.components.U1]
pin_groups = [[1, 3], [2, 4]]
""", encoding="utf-8")
    cfg = load_creepguard_config(path)
    graph = build_domain_model(SchematicIR("p", "", [opto(), link("F1", "", "A1", "A3")]),
                               cfg, nets=["A2", "A4"])
    assert [graph.net_to_domain[f"A{i}"] for i in range(1, 5)] == ["mains", "逻辑", "逻辑", "mains"]
    assert "DOMAIN_CONFLICT" in codes(graph)
    assert graph.edges[0].side_a_nets == ("L", "GND")
    assert graph.rules_for("A2", "A1") == graph.rules_for("A4", "A3") == cfg.pairs
    result = resolve_requirement(cfg.pairs[0], cfg.standard)
    assert result.required_mm == 5 and "MATERIAL_GROUP_ASSUMED" in codes(result)
    assert evaluate_slot_effectiveness(1.1, 1, FabProfile(**cfg.fab)).worst_effective


def test_conflict_is_order_independent():
    cfg = {"domains": {"hv": DomainDef("hv", "HIGH_DC", ("DC",)),
                       "lv": DomainDef("lv", "SELV", ("VCC",))}}
    parts = [link("L1", "", "DC", "X"), link("F1", "", "X", "VCC")]
    for order in (parts, parts[::-1]):
        result = build_domain_model(SchematicIR("p", "", order), cfg)
        assert result.unknown_nets == {"X"}
        assert "DOMAIN_CONFLICT" in codes(result)


@pytest.mark.parametrize("pd,width,worst,valid,minimum,preferred", [
    (2, 1.0, 0.8, False, 1.2, 1.6),
    (2, 1.2, 1.0, True, 1.2, 1.6),
    (3, 1.6, 1.4, False, 1.7, 1.7),
    (3, 1.7, 1.5, True, 1.7, 1.7),
    (1, 1.0, 0.8, True, 1.0, 1.6),
])
def test_slot_width_boundary(pd, width, worst, valid, minimum, preferred):
    evaluation = evaluate_slot_effectiveness(width, groove_width_mm(pd), FabProfile())
    assert evaluation.manufacturable and evaluation.nominal_effective
    assert evaluation.worst_width_mm == worst
    assert evaluation.worst_effective == evaluation.auto_allowed == valid
    assert evaluation.margin_warning == ("TOLERANCE_MARGIN_WARNING" in evaluation.codes) == (not valid)
    assert evaluation.min_auto_slot_width_mm == minimum
    assert evaluation.preferred_auto_slot_width_mm == preferred


def test_tool_limits_and_unknown_tolerance():
    fab = FabProfile()
    narrow = evaluate_slot_effectiveness(0.99, 0.25, fab)
    assert narrow.worst_effective and not narrow.manufacturable and not narrow.auto_allowed
    assert "SLOT_UNMANUFACTURABLE" in narrow.codes
    assert check_copper_to_slot_margin(0.19, fab).hard_violation
    assert not check_copper_to_slot_margin(0.2, fab).hard_violation
    assert not check_copper_to_slot_margin(0.39, fab).auto_allowed
    assert check_copper_to_slot_margin(0.4, fab).auto_allowed
    assert not check_copper_to_slot_margin(0.4, FabProfile(position_err_mm=0.01)).auto_allowed
    unknown = FabProfile(position_err_mm=None)
    for result in (evaluate_slot_effectiveness(1.6, 1.0, unknown),
                   check_copper_to_slot_margin(1, unknown)):
        assert "TOL_UNKNOWN" in result.codes and not result.auto_allowed
    with pytest.raises(ValueError):
        FabProfile(slot_width_tol_mm=-0.2)
    with pytest.raises(ValueError):
        check_copper_to_slot_margin(float("nan"))


def test_verified_public_rows_only_and_reduction_opt_in():
    for pd, x in enumerate((0.25, 1.0, 1.5), 1):
        cfg = dict(IEC, metric="X_GROOVE", pollution_degree=pd, clearance_mm=0.3)
        result = resolve_requirement(PAIR, cfg)
        assert result.verified_status == VERIFIED_PUBLIC
        assert result.required_mm == result.x_groove_mm == x
        assert result.source_entries == (GROOVE_RULES[pd - 1],)
        with pytest.raises(ValueError):
            replace(result.source_entries[0], value=9.9)
    assert groove_width_mm(2, allow_clearance_reduction=True, clearance_mm=1.5) == 0.5
    assert groove_width_mm(3, allow_clearance_reduction=True, clearance_mm=3) == 1.5


@pytest.mark.parametrize("standard", ["IEC 60664-1:2020", "IEC 62368-1:2023"])
@pytest.mark.parametrize("rms,basic", [(250, 2.5), (300, 3.0), (320, 3.2)])
def test_strict_unverified_and_secondary_reference(standard, rms, basic):
    cfg = dict(IEC, standard_id=standard)
    for insulation, factor in (("BASIC", 1), ("REINFORCED", 2)):
        pair = replace(PAIR, rms_v=rms, insulation=insulation)
        strict = resolve_requirement(pair, cfg)
        assert strict.state == "UNMEASURED" and strict.required_mm is None
        assert strict.verified_status == RULE_UNVERIFIED and RULE_UNVERIFIED in codes(strict)
        demo = resolve_requirement(pair, cfg, reference_mode=True)
        assert demo.required_mm == basic * factor
        assert demo.state == "UNMEASURED" and demo.verified_status == RULE_UNVERIFIED
        assert {"APPROX_SECONDARY_SOURCE", RULE_UNVERIFIED} <= codes(demo)
        rows = [r for r in demo.source_entries if r.metric == "CREEPAGE"]
        assert all(r.source_url and r.verified_status == RULE_UNVERIFIED for r in rows)
        assert len(rows) == (2 if rms == 300 else 1)
        with pytest.raises(ValueError):
            replace(rows[0], verified_status=VERIFIED_PUBLIC)


def test_reinforced_before_rounding_and_explicit_cti():
    pair = replace(PAIR, rms_v=251, insulation="REINFORCED")
    cfg = dict(IEC, standard_id="IEC 62368-1", reference_mode=True)
    assert resolve_requirement(pair, cfg).required_mm == 5.1
    assert resolve_requirement(pair, dict(cfg, cti=399)).required_mm == 5.1
    for cti in (174, 400, None):
        result = resolve_requirement(pair, dict(cfg, cti=cti, material="FR-4"))
        assert result.required_mm is None
        assert RULE_UNVERIFIED in codes(result)
    for settings in ({"metric": "CLEARANCE"}, {"edition": "2018"}, {"pollution_degree": 3},
                     {"frequency_hz": 50000}, {"reference_mode": "true"}):
        assert resolve_requirement(pair, cfg | settings).required_mm is None


@pytest.mark.parametrize("column,base,six_hundred", [
    ("B1", 0.25, 0.5), ("B2", 2.5, 3.0), ("B4", 0.8, 1.105),
])
def test_ipc_requires_dc_or_peak_and_adds_slope_above_500(column, base, six_hundred):
    cfg = {"standard_id": "IPC-2221B", "ipc_category": column}
    pair = replace(PAIR, dc_v=500)
    assert resolve_requirement(PAIR, cfg, reference_mode=True).required_mm is None
    assert resolve_requirement(pair, cfg).required_mm is None
    result = resolve_requirement(pair, cfg, 10.0, reference_mode=True)
    assert result.metric == "CONDUCTOR_SPACING" and result.x_groove_mm is None
    assert result.required_mm == base and result.state == "UNMEASURED"
    result = resolve_requirement(replace(pair, peak_v=600), cfg, reference_mode=True)
    assert result.required_mm == six_hundred
    assert [r.unit for r in result.source_entries] == ["mm", "mm/V"]
    assert result.verified_status == RULE_UNVERIFIED


def test_native_selector_priority_zero_and_rule_units():
    high = RuleRecord("CREEPAGE", "min", "DEFAULT", {"creepageDistance": 20})
    zero = RuleRecord("CREEPAGE", "zero", "", {"creepageDistance": 0, "ignoreLayer": True})
    selectors = [RuleSelector("s2", "ALL", 2, {"CREEPAGE": "min"}, high),
                 RuleSelector("s1", ["NET", "N"], 1, {"CREEPAGE": "zero"}, zero)]
    chosen = resolve_creepage([high, zero], selectors, [], net_names=["L", "N"])
    strict = resolve_requirement(PAIR, IEC, chosen.creepage_mm)
    assert {RULE_UNVERIFIED, "NATIVE_CREEPAGE_ZERO"} <= codes(strict)
    assert strict.state == "UNMEASURED" and strict.required_mm is None
    demo = resolve_requirement(PAIR, IEC, chosen.creepage_mm, reference_mode=True)
    assert demo.required_mm == 2.5
    stricter = resolve_requirement(PAIR, IEC, high.creepage_mm, reference_mode=True)
    assert stricter.required_mm == 5.08
    assert stricter.state == "UNMEASURED"
    assert resolve_requirement(PAIR, IEC, 1.2, reference_mode=True).required_mm == 2.5


def test_synthetic_project_thresholds_and_provenance(tmp_path):
    """Synthetic signed contract, independent of the E1/E2 reference rows."""
    path = tmp_path / "creepguard.toml"
    path.write_text("""
[[pairs]]
a = "net:L"
b = "net:GND"
insulation = "REINFORCED"
basis = "SPEC-HV-001"
spec_confirmed = true
required_creepage_mm = 6.0
required_clearance_mm = 4.0
[standard]
pollution_degree = 2
""", encoding="utf-8")
    cfg = load_creepguard_config(path)
    pair, = cfg.pairs
    assert pair.spec_confirmed is True
    result = resolve_pair_thresholds(pair, cfg.standard)
    assert result.write_allowed is True and result.refusal_reasons == ()
    for req, mm in ((result.creepage, 6.0), (result.clearance, 4.0)):
        assert req.state == "RESOLVED" and req.required_mm == mm
        assert req.verified_status == PROJECT_SPEC_VERIFIED
        assert req.source_kind == "PROJECT_SPEC" and req.source_ref == "SPEC-HV-001"
        assert not req.source_entries
    x = result.x_groove
    assert x.state == "RESOLVED" and x.required_mm == 1.0
    assert x.verified_status == VERIFIED_PUBLIC and x.source_kind == "RULE_TABLE"
    trace = trace_pair_thresholds(result)
    assert trace["creepage"]["source_ref"] == trace["clearance"]["source_ref"] == pair.basis
    assert "Table 1" in trace["x_groove"]["source_ref"]
    separate = replace(pair, clearance_basis="SPEC-AIR-002")
    strict = resolve_pair_thresholds(separate, dict(cfg.standard, metric="X_GROOVE"), 7.0)
    assert strict.creepage.required_mm == 7.0 and strict.clearance.required_mm == 4.0
    assert strict.clearance.source_ref == "SPEC-AIR-002"
    reduction = dict(cfg.standard, allow_clearance_reduction=True, clearance_mm=1.5)
    assert resolve_pair_thresholds(pair, reduction).x_groove.required_mm == 1.0
    assert resolve_requirement(pair, cfg.standard, 5.0, metric="CREEPAGE").required_mm == 6.0
    zero = resolve_requirement(pair, cfg.standard, 0, metric="CREEPAGE")
    assert zero.required_mm == 6.0 and "NATIVE_CREEPAGE_ZERO" in codes(zero)


def test_spec_confirmation_is_independent_of_its_reference():
    pair = replace(PAIR, basis="SPEC-HV-001", required_creepage_mm=6.0, required_clearance_mm=4.0)
    assert pair.spec_confirmed is False
    signed = replace(pair, spec_confirmed=True)
    assert resolve_pair_thresholds(signed, IEC).write_allowed
    for candidate in (pair, replace(signed, basis="待确认"), replace(signed, basis="SPEC-TbD-1")):
        result = resolve_pair_thresholds(candidate, IEC)
        assert not result.write_allowed
        for req in (result.creepage, result.clearance):
            assert req.verified_status == RULE_UNVERIFIED and req.state == "UNMEASURED"
            assert "SPEC_UNCONFIRMED" in codes(req)
    separate = resolve_pair_thresholds(replace(signed, clearance_basis="签核 待定"), IEC)
    assert separate.creepage.state == "RESOLVED" and not separate.write_allowed
    assert "SPEC_UNCONFIRMED" in codes(separate.clearance)
    for bad in (0, 1, "true", None):
        with pytest.raises(ValueError, match="spec_confirmed"):
            replace(pair, spec_confirmed=bad)


def test_missing_or_unverified_thresholds_block_writing():
    signed = replace(PAIR, basis="SPEC-HV-001", spec_confirmed=True,
                     required_creepage_mm=6.0, required_clearance_mm=4.0)
    no_air = replace(signed, required_clearance_mm=None)
    no_creep = replace(signed, required_creepage_mm=None)
    for pair, metric in ((no_air, "CLEARANCE"), (no_creep, "CREEPAGE")):
        result = resolve_pair_thresholds(pair, IEC)
        assert result.write_allowed is False and any(metric in r for r in result.refusal_reasons)
        missing = resolve_requirement(pair, IEC, metric=metric)
        assert missing.state == "UNMEASURED" and missing.verified_status == RULE_UNVERIFIED
        assert missing.required_mm is None
    demo = resolve_pair_thresholds(no_creep, IEC, reference_mode=True)
    assert demo.creepage.required_mm == 2.5 and demo.write_allowed is False
    assert not trace_pair_thresholds(demo)["creepage"]["usable"]
    assert "Table F.5" in trace_pair_thresholds(demo)["creepage"]["source_ref"]
    assert resolve_pair_thresholds(no_air, IEC, reference_mode=True).clearance.required_mm is None
    zero = resolve_pair_thresholds(no_creep, IEC, 0)
    assert "NATIVE_CREEPAGE_ZERO" in codes(zero.creepage) and zero.write_allowed is False
    for basis in ("UNVERIFIED", "", "  ", "explicit", "unknown", "ref-UNKNOWN_DOMAIN", "unverified-A"):
        assert not resolve_pair_thresholds(replace(signed, basis=basis), IEC).write_allowed
    assert not resolve_pair_thresholds(replace(signed, clearance_basis="UNVERIFIED"), IEC).write_allowed
    for state in (UNKNOWN_DOMAIN, "FAIL", "UNMEASURED"):
        blocked = resolve_pair_thresholds(replace(signed, state=state), IEC)
        assert not blocked.write_allowed and any(state in r for r in blocked.refusal_reasons)
    for field in ("required_creepage_mm", "required_clearance_mm"):
        for bad in (0, -1, True, False, float("nan"), float("inf"), "4"):
            with pytest.raises(ValueError, match=field):
                replace(signed, **{field: bad})
    assert not resolve_pair_thresholds(signed, IEC, float("nan")).write_allowed
    assert not resolve_pair_thresholds(signed, {}).write_allowed  # missing X


def test_groove_alone_never_authorizes_either_distance():
    result = resolve_pair_thresholds(PAIR, {"pd": "PD2", "metric": "X_GROOVE"})
    assert result.x_groove.required_mm == 1.0 and result.x_groove.verified_status == VERIFIED_PUBLIC
    assert result.creepage.required_mm is None and result.clearance.required_mm is None
    assert result.write_allowed is False and len(result.refusal_reasons) == 2
    trace = trace_pair_thresholds(result)
    assert trace["x_groove"]["usable"] and not trace["write_allowed"]
    assert not trace["creepage"]["usable"] and not trace["clearance"]["usable"]
