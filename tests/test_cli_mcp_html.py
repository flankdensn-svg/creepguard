"""M6 end-to-end tests. All boards and native-client absences are synthetic."""

import hashlib
import json
import re
from io import BytesIO
from zipfile import ZipFile

import pytest

from creepguard import cli, mcp, native, report
from creepguard.plan import Slot
from creepguard.units import mm_to_pcb


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    monkeypatch.delenv("LCEDA_VALIDATE_JS", raising=False)
    monkeypatch.delenv("CREEPGUARD_VALIDATE_JS", raising=False)


def project_at(root, net="L", gap=4.2):
    (root / "pcb").mkdir(parents=True)
    (root / "board.eprj3").write_text('{"evidence_kind":"SYNTHETIC"}', encoding="utf-8")
    source = root / "pcb" / "power.epcb2"
    config = root / "creepguard.toml"
    config.write_text(f"""
[standard]
pollution_degree = 2
[domains.primary]
category = "MAINS_HV"
nets = [{json.dumps(net)}]
[domains.secondary]
category = "SELV"
nets = ["GND"]
[[pairs]]
a = {json.dumps("net:" + net)}
b = "net:GND"
insulation = "REINFORCED"
basis = "SPEC-HV-001"
spec_confirmed = true
required_creepage_mm = 6.0
required_clearance_mm = 4.0
""", encoding="utf-8")

    def rect(*dims):
        return ["R", *map(mm_to_pcb, dims), 0, 0]

    lines = ['{"type":"DOCHEAD"}||{"uuid":"b","docType":"PCB","client":"a"}|']

    def row(kind, **data):
        header = dict(type=kind, id=str(len(lines)), ticket=len(lines))
        lines.append(json.dumps(header) + "||" + json.dumps(data, ensure_ascii=False) + "|")

    row("META", title="隔离测试 " + net)
    row("BOARD", path=rect(-12, 15, 24, 30))
    for name, x in [(net, -gap/2-1), ("GND", gap/2)]:
        row("FILL", layerId=1, netName=name, fillStyle="SOLID", path=[rect(x, .5, 1, 1)])
    source.write_bytes("\r\n".join(lines).encode())
    return root, source, config


@pytest.fixture
def pcb(tmp_path):
    return project_at(tmp_path / "隔离板")


def _embedded(html, key="slider-data"):
    match = re.search(r'<script id="' + key + r'" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(match[1])


def _rows(data):
    assert set(data) == {"v", "hash", "slot", "rule", "base", "rows"}
    assert data["v"] == 1 and len(data["rows"]) == 37
    assert [r["w"] for r in data["rows"]] == list(range(600, 2401, 50))
    assert data["base"]["width"] == 0 and not data["base"]["outline"]
    air = data["base"]["air"]
    assert air["state"] == "PASS" and data["base"]["creep"]["state"] == "FAIL"
    for row in data["rows"]:
        for k, delta in [("nom", 0), ("min", 200)]:
            sample = row[k]
            assert set(sample) == {"width", "outline", "creep", "air", "codes"}
            assert sample["width"] == row["w"]-delta and sample["outline"]
            assert sample["air"] == air
            for metric in (sample["creep"], sample["air"]):
                assert set(metric) == {"pair", "L", "U", "pathU", "req", "state"}
                assert all(type(metric[s]) is int for s in ("L", "U", "req"))
                assert all(type(n) is int for pt in metric["pathU"] for n in pt)
    return {r["w"]: r for r in data["rows"]}


def test_real_double_solve_37_and_xss(tmp_path, monkeypatch):
    attack = "</script><img src=x onerror=alert(1)>\u2028\u2029"
    root, _, _ = project_at(tmp_path / "xss", attack)
    a = cli.assess(root)
    calls = []
    solve = report.measure_pair_both_distances

    def count(*args, **kwargs):
        calls.append([s.nominal_width_mm for s in args[3]])
        return solve(*args, **kwargs)

    monkeypatch.setattr(report, "measure_pair_both_distances", count)
    data = report.build_slider_payload(a.board, a.targets[0], Slot((0, -3), (0, 3), 1.2))
    assert calls == [[], *([w/1000] for w in range(600, 2401, 50))]
    html = report.render_html_report(data, title=attack, evidence_kind="SYNTHETIC(E1/E2)")
    assert _embedded(html) == data and attack in data["base"]["air"]["pair"]
    assert html.count("</script>") == 3
    for s in ("</script><img", "innerHTML", "outerHTML", "document.write", "\u2028", "\u2029",
              "<script src=", "<link ", "fetch("):
        assert s not in html
    for s in (r"\u003c/script>", r"\u2028", r"\u2029", "textContent", "Number.isFinite",
              "CLI_NOT_INSTALLED", "SYNTHETIC(E1/E2)", "onpointermove", "wheel", 'type="range"'):
        assert s in html
    rows = _rows(data)
    for mode in ("nom", "min"):
        assert "SLOT_UNMANUFACTURABLE" in rows[950][mode]["codes"]
        assert rows[950][mode]["creep"]["state"] == "FAIL"
        assert "TOLERANCE_MARGIN_WARNING" in rows[1050][mode]["codes"]
        assert "TOLERANCE_MARGIN_WARNING" not in rows[1200][mode]["codes"]
        assert rows[1200][mode]["creep"]["state"] == "PASS"
    assert rows[1050]["nom"]["creep"]["state"] == "PASS"
    assert rows[1050]["min"]["width"] == 850
    assert rows[1050]["min"]["creep"]["state"] == "FAIL"
    assert rows[1200]["min"]["width"] == 1000
    assert rows[1200]["min"]["creep"]["pathU"] != rows[1050]["min"]["creep"]["pathU"]
    # Same groove threshold, insufficient path length even after the cut.
    short = report.build_slider_payload(a.board, a.targets[0], Slot((0, -.2), (0, .2), 1.2))
    assert _rows(short)[1200]["min"]["creep"]["state"] == "FAIL"


def rpc(method, params=None, ident=1):
    req = {"jsonrpc": "2.0", "method": method, "params": {} if params is None else params}
    if ident is not None:
        req["id"] = ident
    return req


def init(version="2025-03-26"):
    return rpc("initialize", {"protocolVersion": version, "capabilities": {},
                              "clientInfo": {"name": "测试", "version": "1"}})


def tool(name, **kwargs):
    return rpc("tools/call", {"name": "cg_" + name, "arguments": kwargs})


def connect(root):
    server = mcp.MCPServer(allowed_roots=[root])
    assert "result" in server.handle(init())
    assert server.handle(rpc("notifications/initialized", ident=None)) is None
    return server


def call(server, name, *, error=False, **kwargs):
    result = server.handle(tool(name, **kwargs))["result"]
    assert result["isError"] is error, result
    response = json.loads(result["content"][0]["text"])
    assert set(response) == {"exit", "geometry", "codes", "data"}
    assert response["data"]["exit"] == response["exit"]
    return response


@pytest.fixture
def run(capsys):
    def invoke(*args):
        code = cli.main(list(map(str, args)))
        captured = capsys.readouterr()
        result = json.loads(captured.out)
        assert result["exit"] == code, captured
        return result
    return invoke


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_cli_mcp_same_board_and_strict_missing_client(pcb, tmp_path, run):
    root, source, config = pcb
    p = str(root)
    server = connect(root)
    original = snapshot(root)
    assert run("doctor", "--json")["checks"] == call(server, "doctor")["data"]["checks"]
    inspect = run("inspect", root / "board.eprj3", "--config", config, "--board", "b",
                  "--format", "json")
    remote = call(server, "inspect", p=p, c=str(config))
    assert inspect["findings"] == remote["data"]["findings"]
    assert inspect["geometry"] == remote["geometry"] == "FAIL"
    assert inspect["exit"] == remote["exit"] == 1
    baseline = tmp_path / "inspect.json"
    assert cli.main(["inspect", p, "--out", str(baseline)]) == 1
    assert json.loads(baseline.read_bytes())["findings"] == inspect["findings"]
    for flag, param in [("--require-native-drc", "require_native_drc"),
                        ("--native-compare", "native")]:
        strict = run("verify", p, flag)
        remote = call(server, "verify", p=p, **{param: True})
        assert strict["exit"] == remote["exit"] == 2
        assert strict["geometry_status"] == remote["geometry"] == "FAIL"
        assert strict["status"] == remote["data"]["status"] == "UNMEASURED"
        assert "CLI_NOT_INSTALLED" in strict["codes"] == remote["codes"]
    dry = run("fix", p, "--dry-run")
    assert run("fix", p) == dry
    planned = call(server, "plan_fix", p=p)
    assert dry["exit"] == planned["exit"] == 0
    assert dry["status"] == "PLANNED" and dry["diff"] == planned["data"]["diff"]
    assert snapshot(root) == original
    path = tmp_path / "receipt.json"
    applied = run("fix", p, "--apply", "--receipt", path, "--out-dir", tmp_path / "out")
    assert applied["exit"] == 0 and path.is_file()
    assert applied["after_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    check = run("verify", p, "--receipt", path)
    assert check["exit"] == 0 and check["geometry"] == "PASS"
    assert check["diff"]["before_sha256"] == applied["before_sha256"]
    assert check["diff"]["before"] == inspect["findings"]
    assert check["diff"]["after"][0]["worst"]["state"] == "PASS"
    assert run("verify", p, "--before", baseline)["diff"] == check["diff"]
    page = tmp_path / "offline.html"
    assert run("report", p, "--out", page, "--receipt", path, "--slot-index", 0)["exit"] == 0
    html = page.read_text(encoding="utf-8")
    _rows(_embedded(html))
    summary = _embedded(html, "summary-data")
    assert summary["status"] == "PASS" and summary["fixed"] == 1
    assert summary["native"] == "CLI_NOT_INSTALLED"
    assert summary["evidence"] == "SYNTHETIC(E1/E2)"
    settings = config.read_bytes()
    config.write_bytes(settings.replace(b"6.0", b"5.0"))
    changed = run("verify", p, "--receipt", path)
    assert changed["exit"] == 2 and "RULE_SNAPSHOT_MISMATCH" in changed["codes"]
    config.write_bytes(settings)
    undone = run("rollback", root, "--receipt", path)
    assert undone["exit"] == 0 and snapshot(root) == original
    saved = call(server, "apply_fix", p=p, planId=planned["data"]["planId"], confirm_write=True)
    assert saved["exit"] == applied["exit"]
    verified = call(server, "verify", p=p)
    assert verified["exit"] == check["exit"] and verified["geometry"] == "PASS"
    restored = call(server, "rollback", p=p, receiptId=saved["data"]["receiptId"], confirm_write=True)
    assert restored["exit"] == undone["exit"] and source.read_bytes() == original[source.relative_to(root)]


@pytest.mark.parametrize("version", ["2024-11-05", "2025-03-26"])
def test_stdio_negotiation_notifications_batch_and_errors(version, pcb, monkeypatch):
    root, _, _ = pcb
    notify = rpc("notifications/initialized", ident=None)
    reqs = [rpc("tools/list"), notify, rpc("unknown", ident=2), tool("inspect", p=str(root), extra=1),
            rpc("tools/call", [], 4), tool("inspect", p=str(root))]
    batch = version == "2025-03-26"
    frames = [init(version), notify, *([reqs, [notify], [init()], []] if batch else reqs)]
    wire = b"{bad json\n" + b"".join((json.dumps(f, ensure_ascii=False)+"\n").encode() for f in frames)
    stdout = BytesIO()
    monkeypatch.setattr(mcp.sys, "stdin", type("Input", (), {"buffer": BytesIO(wire)})())
    monkeypatch.setattr(mcp.sys, "stdout", type("Output", (), {"buffer": stdout})())
    assert cli.main(["mcp", "--allow-root", str(root)]) == 0
    raw = stdout.getvalue().decode("utf-8")
    assert "Content-Length" not in raw and "\r" not in raw and "隔离测试" in raw
    parsed = [json.loads(line) for line in raw.strip().split("\n")]
    assert parsed[0]["error"]["code"] == -32700
    assert parsed[1]["result"]["protocolVersion"] == version
    if batch:
        assert len(parsed) == 5
        assert parsed[3][0]["error"]["code"] == parsed[4]["error"]["code"] == -32600
    answers = parsed[2] if batch else parsed[2:]
    assert len(answers) == 5
    tools = answers[0]["result"]["tools"]
    assert len(tools) == 6 and {t["name"] for t in tools} == {
        "cg_doctor", "cg_inspect", "cg_plan_fix", "cg_apply_fix", "cg_verify", "cg_rollback"}
    assert all(t["inputSchema"]["additionalProperties"] is False for t in tools)
    assert [x["error"]["code"] for x in answers[1:4]] == [-32601, -32602, -32602]
    assert answers[4]["result"]["isError"] is False


def test_confirmation_roots_replay_stale_and_exact_restore(pcb, tmp_path):
    root, source, config = pcb
    p = str(root)
    server = connect(root)
    original = source.read_bytes()
    before = snapshot(root)
    for method, args in [("inspect", {"p": str(tmp_path)}),
                         ("inspect", {"p": str(root/".."/root.name)}),
                         ("plan_fix", {"p": p, "c": str(tmp_path/"outside.toml")}),
                         ("verify", {"p": p, "b": str(tmp_path/"baseline.json")})]:
        assert "PATH_NOT_ALLOWED" in call(server, method, error=True, **args)["codes"]
    token = call(server, "plan_fix", p=p)["data"]["planId"]
    assert token and snapshot(root) == before
    params = dict(p=p, planId=token)
    for wrong in ({}, {"confirm_write": 1}, {"confirm_write": "true"}):
        assert server.handle(tool("apply_fix", **params, **wrong))["error"]["code"] == -32602
    assert "CONFIRM_WRITE_REQUIRED" in call(server, "apply_fix", error=True, **params,
                                             confirm_write=False)["codes"]
    silent = tool("apply_fix", **params, confirm_write=True)
    del silent["id"]
    assert server.handle(silent) is None and snapshot(root) == before
    config.write_bytes(before[config.relative_to(root)] + b"\n")
    assert "STALE_FILE" in call(server, "apply_fix", error=True, **params, confirm_write=True)["codes"]
    config.write_bytes(before[config.relative_to(root)])
    stale = call(server, "plan_fix", p=p)["data"]["planId"]
    meta = root / "board.eprj3"
    meta.write_bytes(b"{}")
    assert "STALE_FILE" in call(server, "apply_fix", error=True, p=p, planId=stale,
                                confirm_write=True)["codes"]
    meta.write_bytes(before[meta.relative_to(root)])
    assert snapshot(root) == before
    params["planId"] = call(server, "plan_fix", p=p)["data"]["planId"]
    applied = call(server, "apply_fix", **params, confirm_write=True)
    saved = source.read_bytes()
    assert saved != original and applied["exit"] == 0
    assert "INVALID_OR_REPLAYED_PLAN" in call(server, "apply_fix", error=True, **params,
                                               confirm_write=True)["codes"]
    undo = dict(p=p, receiptId=applied["data"]["receiptId"])
    assert call(server, "rollback", error=True, **undo, confirm_write=False)["exit"] == 2
    source.write_bytes(saved + b"external")
    assert "STALE_FILE" in call(server, "rollback", error=True, **undo, confirm_write=True)["codes"]
    assert source.read_bytes() == saved + b"external"
    source.write_bytes(saved)
    restored = call(server, "rollback", **undo, confirm_write=True)
    assert source.read_bytes() == original
    assert restored["data"]["sha256"] == hashlib.sha256(original).hexdigest()
    assert call(server, "apply_fix", error=True, **params, confirm_write=True)["exit"] == 2


def test_missing_native_preserves_diff_without_claiming_live_drc(pcb, tmp_path, run):
    root, source, _ = pcb
    before = tmp_path / "before.json"
    manifest = tmp_path / "evidence.json"
    row = {"ruleName": "A", "errorType": "spacing", "clearance": 8}
    worse = {**row, "clearance": 7}
    before.write_text(json.dumps([row]), encoding="utf-8")
    manifest.write_text(json.dumps({"board_uuid": "b", "after_items": [worse],
                                    "after_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}),
                        encoding="utf-8")
    check = run("verify", root, "--before", before, "--manifest", manifest, "--native-compare")
    assert check["exit"] == 2 and check["geometry"] == "FAIL"
    assert check["drc"]["code"] == "CLI_NOT_INSTALLED"
    assert check["diff"]["drc"]["worsened"] == [{"before": row, "after": worse}]


def test_archive_and_unconfirmed_spec_guard(pcb, tmp_path, run):
    root, source, config = pcb
    archive = tmp_path / "sample.epro2"
    with ZipFile(archive, "w") as z:
        z.writestr("p.epru", source.read_bytes())
        z.writestr("project2.json", "{}")
    saved = archive.read_bytes()
    assert run("inspect", archive, "--config", config)["geometry"] == "FAIL"
    assert run("fix", archive, "--config", config, "--dry-run")["status"] == "PLANNED"
    rejected = run("fix", archive, "--apply")
    assert "READ_ONLY_ARCHIVE" in rejected["codes"] and ".eprj3" in rejected["message"]
    assert run("report", archive, "--config", config, "--out", archive)["exit"] == 2
    refusal = call(connect(tmp_path), "apply_fix", p=str(archive), planId="invalid",
                   confirm_write=True, error=True)
    assert "READ_ONLY_ARCHIVE" in refusal["codes"]
    assert archive.read_bytes() == saved
    config.write_text(config.read_text(encoding="utf-8").replace("true", "false"), encoding="utf-8")
    before = snapshot(root)
    refused = run("fix", root, "--apply")
    assert refused["exit"] == 2 and "RULE_UNVERIFIED" in refused["codes"]
    page = tmp_path / "unknown.html"
    assert run("report", root, "--out", page)["exit"] == 2
    html = page.read_text(encoding="utf-8")
    assert _embedded(html) is None and _embedded(html, "summary-data")["status"] == "UNMEASURED"
    assert snapshot(root) == before


def test_wrong_options_exit_64(pcb):
    with pytest.raises(SystemExit) as error:
        cli.main(["fix", str(pcb[0]), "--apply", "--dry-run"])
    assert error.value.code == 64
