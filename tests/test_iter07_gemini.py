"""I07 offline reports on isolated copies of all three synthetic boards."""

import json
import re
from pathlib import Path
from shutil import copytree

import pytest

from creepguard import cli, native


SYNTHETIC = Path(__file__).resolve().parents[1] / "benchmarks" / "synthetic"


def embedded(html, name):
    block = re.search(rf'<script id="{name}" type="application/json">(.*?)</script>', html, re.S)
    assert block and "<" not in block[1]
    return json.loads(block[1])


@pytest.fixture
def render(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)

    def run(name, net=None):
        project = copytree(SYNTHETIC / name, tmp_path / name)
        if net:
            for item in ("pcb/main.epcb2", "sch/main/1.esch2", "creepguard.toml"):
                path = project / item
                path.write_bytes(path.read_bytes().replace(b"AC_L", net.encode()))
        out = tmp_path / "report.html"
        code = cli.main(["report", str(project), "--out", str(out)])
        result = json.loads(capsys.readouterr().out)
        # A successfully written report retains the current board's geometry exit.
        assert code == result["exit"] == 1, result
        assert result["geometry"] == "FAIL" and result["out"] == str(out)
        html = out.read_text(encoding="utf-8")
        assert html.startswith("<!doctype html>") and html.endswith("</body></html>")
        assert not re.search(r"<script\b[^>]*\bsrc\s*=|<link\b[^>]*\bhref\s*=|https?://", html, re.I)
        assert html.count("</script>") == 3
        for token in ("innerHTML", "outerHTML", "document.write", "fetch("):
            assert token not in html
        for token in ("受检网络对", "仅违例", 'id="pairList"', "路径证明", "毫米网格", "比例尺",
                      'id="scaleBar"', "导出 JSON 证明摘要", "new Blob", "URL.createObjectURL",
                      "URL.revokeObjectURL", "createElement", "textContent"):
            assert token in html
        header = html.split("</header>")[0]
        for badge in ("evidence", "native", "warnings"):
            assert f'id="{badge}"' in header
        meta = embedded(html, "summary-data")
        data = embedded(html, "slider-data")
        assert meta["status"] == "FAIL" and meta["codes"] == result["codes"]
        assert meta["evidence"] == "SYNTHETIC(E1/E2)" and meta["native"] == "CLI_NOT_INSTALLED"
        assert result["rows"] == (len(data["rows"]) if data else 0)
        for f in meta["findings"]:
            assert f["source_a"] and f["source_b"]
            assert all(f[k]["pathU"] for k in ("air", "creep", "worst"))
            assert all(meta["layers"]["copper"][str(f["layer"])][net] for net in f["air"]["pair"])
        return html, meta, data

    return run


def test_relay_navigation_and_integer_slider(render):
    _, meta, data = render("relay_220v_control")
    assert meta["violations"] == 1 and len(meta["findings"]) == 12
    pair = meta["findings"][meta["simulation"]["finding"]]
    assert pair["air"]["pair"] == ["AC_L", "GND"] and pair["state"] == "FAIL"
    assert (pair["source_a"], pair["source_b"]) == ("J1.pad1", "J2.pad1")
    assert pair["margin"] == meta["margin"] == -2150
    assert meta["simulation"]["slot_id"] is None and not meta["refused"]
    assert set(data) == {"v", "hash", "slot", "rule", "base", "rows"}
    assert data["v"] == 1 and len(data["rows"]) == 37
    assert data["hash"] == meta["hash"] and data["base"]["air"] == pair["air"]
    assert [row["w"] for row in data["rows"]] == list(range(600, 2401, 50))
    for row in data["rows"]:
        assert type(row["w"]) is int
        for mode, delta in (("nom", 0), ("min", 200)):
            sample = row[mode]
            assert type(sample["width"]) is int and sample["width"] == row["w"] - delta
            assert sample["air"] == data["base"]["air"]
            assert all(type(v) is int for p in sample["outline"] for v in p)
            for metric in (sample["air"], sample["creep"]):
                assert all(type(metric[k]) is int for k in ("L", "U", "req"))
                assert all(type(v) is int for p in metric["pathU"] for v in p)


def test_flyback_existing_slot_and_clearance_refusal(render):
    html, meta, data = render("acdc_flyback_psu")
    assert meta["refused"] == 1 and meta["fixed"] == 0
    assert {"TOLERANCE_MARGIN_WARNING", "CLEARANCE_FAIL"} <= set(meta["codes"])
    slot, = meta["layers"]["slots"]
    assert slot["outline"] and (slot["width"], slot["minimum"]) == (1050, 850)
    assert meta["simulation"]["slot_id"] == slot["id"] and data["slot"]["width"] == 1050
    transformer = meta["findings"][meta["simulation"]["finding"]]
    assert transformer["air"]["pair"] == ["BUS_P", "SEC_P"]
    assert transformer["detours"]["creep"] == transformer["bridges"]["worst"] == [slot["id"]]
    assert transformer["creep"]["state"] == "PASS" and transformer["worst"]["state"] == "FAIL"
    shift, = meta["shift_suggestions"]
    assert "移件建议" in html and [shift["net_a"], shift["net_b"]] == ["PRI_RET", "SEC_RET"]
    assert shift["direction"] and shift["min_shift_mm"] == pytest.approx(1.0)


def test_poe_bridge_survives_blocked_slider(render):
    html, meta, data = render("poe_bms_driver")
    assert "UNKNOWN_DOMAIN" in meta["codes"] and meta["refused"] == 1
    assert data is None and meta["simulation"] is None
    slot, = meta["layers"]["slots"]
    assert slot["width"] == 950 and slot["outline"]
    pair, = meta["findings"]
    assert set(pair["air"]["pair"]) == {"POE_TX", "BMS_RX"}
    assert pair["bridges"] == {"creep": [slot["id"]], "worst": [slot["id"]]}
    assert 'id="bridged"' in html and "窄槽桥接" in html
    assert pair["creep"]["state"] == "FAIL" and pair["air"]["state"] == "PASS"


def test_malicious_net_stays_inside_json(render):
    attack = "</script><img src=x onerror=alert(1)>"
    html, meta, data = render("relay_220v_control", net=attack)
    assert attack in data["base"]["air"]["pair"]
    assert attack in meta["layers"]["copper"]["1"]
    assert attack in meta["findings"][meta["simulation"]["finding"]]["air"]["pair"]
    assert attack not in html and "<img" not in html
    assert r"\u003c/script>\u003cimg" in html
