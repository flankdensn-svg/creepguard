"""Synthetic manufacturing exports only. No client, network or external Gerbers."""

import hashlib
import json
import math
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from shapely.geometry import Point, box

from creepguard import cli, fab_verify, native
from creepguard.plan import Slot

RELAY = Path(__file__).resolve().parents[1] / "benchmarks/synthetic/relay_220v_control"
GKO = "Gerber_BoardOutlineLayer.GKO"
PTH = "Drill_PTH_Through.DRL"
NPTH = "Drill_NPTH_Through.DRL"


@pytest.fixture(scope="module")
def relay(tmp_path_factory):
    root = tmp_path_factory.mktemp("core6")
    project = shutil.copytree(RELAY, root / RELAY.name)
    a = cli.assess(project)
    plan = a.plan()
    slot, = plan.slots
    assert slot.width_mm == 1.2
    with pytest.MonkeyPatch.context() as mp:
        for var in ("LCEDA_VALIDATE_JS", "CREEPGUARD_VALIDATE_JS"):
            mp.delenv(var, raising=False)
        proof, _ = cli.apply(a, plan, out_dir=root / "backup")
    return project, proof, slot


def _coord(x, unit, trailing, places=5):
    value = round(x / unit * 10**places)
    if trailing:
        digits = str(abs(value)).zfill(4 + places).rstrip("0") or "0"
        return ("-" if value < 0 else "") + digits
    return str(value)


def _gko(slot=None, *, shift=(0, 0), unit=1, trailing=False, clockwise=False,
         width=40, extra="", places=5):
    def num(x):
        return _coord(x, unit, trailing, places)

    def xy(p):
        return "X" + num(p[0] + shift[0]) + "Y" + num(p[1] + shift[1])

    fmt = f"4{places}"
    rows = ["G04 synthetic outline*", f"%FS{'T' if trailing else 'L'}AX{fmt}Y{fmt}*%",
            "%MOMM*%" if unit == 1 else "%MOIN*%", "%ADD10C,0.1*%", "%LPD*%",
            "G75*", "G54D10*", "G01*"]
    # Independent moves, out of order, with reversed segments.
    left, right = -20, width - 20
    a, b, c, d = (left, -17), (right, -17), (right, 17), (left, 17)
    for p, q in ((a, b), (d, c), (b, c), (a, d)):
        rows.extend((xy(p) + "D02*", xy(q) + "D01*"))
    if slot:
        a, b = slot.start, slot.end
        ratio = (-1 if clockwise else 1) * slot.width_mm / (2 * math.dist(a, b))
        x, y = (a[1] - b[1]) * ratio, (b[0] - a[0]) * ratio
        arc = "G02" if clockwise else "G03"
        start = xy((a[0] + x, a[1] + y))
        rows.extend([start + "D02*",
                     arc + xy((a[0] - x, a[1] - y)) + "I" + num(-x) + "J" + num(-y) + "D01*",
                     "G01" + xy((b[0] - x, b[1] - y)) + "D01*",
                     arc + xy((b[0] + x, b[1] + y)) + "I" + num(x) + "J" + num(y) + "D01*",
                     "G01" + start + "D01*"])
    return "\n".join([*rows, extra, "M02*"])


def _drl(slot, plating="PLATED", *, unit=1, shift=(0, 0), trailing=False, decimal=False):
    def num(v):
        return f"{v / unit:.9f}" if decimal else _coord(v, unit, trailing)

    def xy(p):
        return "X" + num(p[0] + shift[0]) + "Y" + num(p[1] + shift[1])

    units = "METRIC" if unit == 1 else "INCH"
    return "\n".join(["M48", ";TYPE=" + plating if plating else "",
                      f"{units},{'TZ' if trailing else 'LZ'},0000.00000",
                      "T01C0.30", f"T02C{slot.width_mm / unit:.12f}", "%", "G90", "G05",
                      "T01", "X0Y0", "T02", xy(slot.start) + "G85" + xy(slot.end), "T00", "M30"])


def _zip(root, files):
    path = root / "gerber.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        for name, contents in files.items():
            z.writestr(name, contents)
    return path


@pytest.fixture
def verify(relay, capsys):
    project, proof, _ = relay

    def run(path, expected=0, *, receipt=True, text=False):
        args = ["verify", str(project), "--fab", str(path)]
        if receipt:
            args.extend(["--receipt", str(proof.receipt_path)])
        if text:
            args.extend(["--format", "text"])
        code = cli.main(args)
        output = capsys.readouterr().out
        assert code == expected, output[:1500]
        if text:
            return output
        response = json.loads(output)
        assert response["exit"] == code
        assert response["geometry_status"] == "PASS"
        fab = response["fab"]
        assert fab["status"] == response["status"] == ["PASS", "FAIL", "UNMEASURED"][code]
        assert set(fab["codes"]) <= set(response["codes"])
        return fab

    return run


def _critical(fab):
    row, = [f for f in fab["fab_findings"]
            if f["layer"] == 1 and set(f["air"]["pair"]) == {"AC_L", "GND"}]
    return row


@pytest.mark.parametrize("extension", [".zip", ".GKO", ".gm1"])
def test_roundtrip(relay, verify, tmp_path, extension):
    raw = _gko(relay[2]).encode()
    if extension == ".zip":
        path = _zip(tmp_path, {"out/" + GKO: raw, "other.gko": "ignored", "x.gm1": "ignored"})
    else:
        path = tmp_path / ("outline" + extension)
        path.write_bytes(raw)
    fab = verify(path)
    assert fab["fab_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert fab["gko_sha256"] == hashlib.sha256(raw).hexdigest()
    hit, = fab["matches"]
    assert abs(hit["width_delta_mm"]) < 1e-4
    assert hit["axis_hausdorff_mm"] < 1e-4
    assert abs(hit["length_delta_mm"]) < 1e-4
    assert fab["units"] == "um" and len(fab["fab_findings"]) == 12
    assert all(row["state"] == "PASS" for row in fab["fab_findings"])
    row = _critical(fab)
    assert row["creep"]["state"] == row["worst"]["state"] == "PASS"
    assert (row["creep"]["L"], row["creep"]["U"]) == (7111, 7118)
    assert (row["worst"]["L"], row["worst"]["U"]) == (6910, 6916)
    assert row["air"]["L"] <= 4200 <= row["air"]["U"]


def test_deleted_slot(verify, tmp_path):
    path = tmp_path / GKO
    path.write_text(_gko(), encoding="ascii")
    fab = verify(path, 1)
    assert {"FAB_SLOT_MISSING", "FAB_CREEPAGE_FAIL"} <= set(fab["codes"])
    assert len(fab["missing_slots"]) == 1 and not fab["matches"]
    row = _critical(fab)
    assert row["creep"]["state"] == row["worst"]["state"] == "FAIL"
    assert row["creep"]["L"] <= 4200 <= row["creep"]["U"]


def test_narrower_slot(relay, verify, tmp_path):
    s = relay[2]
    fab = verify(_zip(tmp_path, {GKO: _gko(Slot(s.start, s.end, 1))}), 1)
    assert {"FAB_SLOT_WIDTH_MISMATCH", "FAB_CREEPAGE_FAIL"} <= set(fab["codes"])
    assert fab["matches"][0]["width_delta_mm"] == pytest.approx(-0.2, abs=1e-4)
    row = _critical(fab)
    assert row["creep"]["state"] == "PASS" and row["worst"]["state"] == "FAIL"


def _shift(slot, dx, dy):
    return Slot((slot.start[0] + dx, slot.start[1] + dy),
                (slot.end[0] + dx, slot.end[1] + dy), slot.width_mm)


def test_offset_slot(relay, verify, tmp_path):
    fab = verify(_zip(tmp_path, {GKO: _gko(_shift(relay[2], 0.2, 0))}), 1)
    assert "FAB_SLOT_GEOMETRY_MISMATCH" in fab["codes"]
    assert fab["matches"][0]["axis_hausdorff_mm"] == pytest.approx(0.2, abs=1e-4)


def test_shortened_slot(relay, verify, tmp_path):
    s = relay[2]
    short = Slot(s.start, s.axis.interpolate(-1).coords[0], s.width_mm)
    fab = verify(_zip(tmp_path, {GKO: _gko(short)}), 1)
    assert "FAB_SLOT_GEOMETRY_MISMATCH" in fab["codes"]
    assert fab["matches"][0]["length_delta_mm"] == pytest.approx(-1, abs=1e-4)


def test_old_package_without_slot(verify, tmp_path):
    unrelated = Slot((12, 5), (12, 9), 1.2)
    fab = verify(_zip(tmp_path, {"old.gm1": _gko(), NPTH: _drl(unrelated, "NON_PLATED")}), 1)
    assert "FAB_SLOT_MISSING" in fab["codes"]


@pytest.mark.parametrize("places", [5, 6])
def test_inches_and_translated_origin(relay, verify, tmp_path, places):
    gko = _gko(relay[2], shift=(50, -25), unit=25.4, places=places)
    fab = verify(_zip(tmp_path, {"board.gKo": gko, "other.gm1": "ignored"}))
    assert fab["origin_offset_mm"] == pytest.approx([-50, 25], abs=0.0002)
    assert fab["outline_hausdorff_mm"] < 0.0004


def test_wrong_board_size(relay, verify, tmp_path):
    fab = verify(_zip(tmp_path, {GKO: _gko(relay[2], width=41)}), 1)
    assert fab["codes"] == ["FAB_OUTLINE_MISMATCH"]
    assert fab["outline_hausdorff_mm"] == pytest.approx(1)
    assert not fab["fab_findings"]


@pytest.mark.parametrize("plating", ["PLATED", None])
def test_plated_slot_even_with_perfect_outline(relay, verify, tmp_path, plating):
    s = relay[2]
    shift = (50, -25)
    fab = verify(_zip(tmp_path, {GKO: _gko(s, shift=shift),
                                 PTH: _drl(s, plating, shift=shift)}), 1)
    assert fab["codes"] == ["FAB_PLATED_SLOT"]
    assert fab["plated_conflicts"][0]["gap_mm"] == 0
    assert _critical(fab)["state"] == "PASS"


@pytest.mark.parametrize("case", ["incremental", "bad-fs", "no-unit", "bad-unit", "bad-coord",
                                  "bad-mode", "no-outline", "conflict", "duplicate", "slip",
                                  "drive", "bomb", "corrupt", "bad-drill"])
def test_unsupported(relay, verify, tmp_path, case):
    gko = _gko(relay[2])
    change = {
        "incremental": ("FSLAX", "FSLIX"), "bad-fs": ("FSLAX", "FSIAX"),
        "no-unit": ("%MOMM*%", ""), "bad-unit": ("MOMM", "MOXX"),
        "bad-coord": ("X-2000000", "X-20A0000"), "bad-mode": ("G75", "G74"),
    }
    if case in change:
        files = {GKO: gko.replace(*change[case])}
    else:
        files = {"no-outline": {"board.gtl": gko}, "conflict": {"1.gko": gko, "2.GKO": gko},
                 "duplicate": {GKO: gko, "dir/" + GKO.lower(): gko},
                 "slip": {GKO: gko, r"dir\..\evil": "x"}, "drive": {GKO: gko, "C:/bad": "x"},
                 "bomb": {GKO: gko, "other.gtl": b"x" * 100000},
                 "corrupt": {}, "bad-drill": {GKO: gko, PTH: _drl(relay[2]).replace("G85", "G91")}
                 }[case]
    path = _zip(tmp_path, files)
    if case == "corrupt":
        path.write_bytes(b"not a zip")
    fab = verify(path, 2)
    assert fab["codes"] == ["FAB_FORMAT_UNSUPPORTED"]
    assert not fab["fab_findings"]


@pytest.mark.parametrize("clockwise", [True, False])
def test_no_receipt_and_text_trailing_zeros(relay, verify, tmp_path, clockwise):
    path = _zip(tmp_path, {GKO: _gko(relay[2], trailing=True, clockwise=clockwise)})
    fab = verify(path, receipt=False)
    assert fab["matches"][0]["axis_hausdorff_mm"] < 1e-4
    text = verify(path, receipt=False, text=True)
    for token in (GKO, "SHA-256", fab["gko_sha256"], "原点偏移", "槽宽差", "轴长差",
                  "轴线 Hausdorff", "金属化槽冲突", "复算=PASS", "7.111", "6.910"):
        assert token in text
