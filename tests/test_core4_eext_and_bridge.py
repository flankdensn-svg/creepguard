"""Core 4: real synthetic-board HTTP requests and a dependency-free EDA host mock."""

import json
import re
import shutil
import struct
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import pytest

from creepguard import __version__, bridge, cli, native
from test_batch1_quick_audit_and_remediation import _part, _row, _schematic
from test_cli_mcp_html import _embedded, project_at, snapshot

ROOT = Path(__file__).resolve().parents[1]
RELAY = ROOT / "benchmarks/synthetic/relay_220v_control"
UUID = "2c082d3be229575398643d6ad7ecc121"
EXT = ROOT / "extensions/creepguard-eext"
TOKEN = "core4-test"
PAIR = dict(net_a="AC_L", net_b="GND", pd="PD2")
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import build_eext
finally:
    sys.path.pop(0)


@pytest.fixture(scope="module")
def server():
    before = snapshot(RELAY)
    with bridge.create_server(RELAY, token=TOKEN) as httpd:
        worker = Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            yield httpd
        finally:
            httpd.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()
    assert snapshot(RELAY) == before


def request(server, route, method="POST", body=None, *, token=TOKEN, status=200):
    conn = HTTPConnection(*server.server_address, timeout=60)
    headers = {"Content-Type": "application/json", "Origin": "null"}
    if method == "OPTIONS":
        headers["Access-Control-Request-Private-Network"] = "true"
    if token is not None:
        headers["X-CreepGuard-Token"] = token
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    try:
        conn.request(method, "/api/" + route, body, headers)
        response = conn.getresponse()
        raw = response.read()
        assert response.status == status, raw[:300]
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        assert response.headers["Cache-Control"] == "no-store"
        if method == "OPTIONS":
            assert not raw
            return response.headers
        return json.loads(raw) if raw else None
    finally:
        conn.close()


def test_binding_and_tokens():
    for host in ("0.0.0.0", "localhost", "::1", "127.0.0.2", "192.168.1.2"):
        with pytest.raises(ValueError):
            bridge.create_server(RELAY, host=host)
    with pytest.raises(ValueError):
        bridge.create_server(RELAY, token="")
    with bridge.create_server(RELAY) as a, bridge.create_server(RELAY) as b:
        assert a.token != b.token and re.fullmatch("[0-9a-f]{32}", a.token)
        assert a.server_address[0] == "127.0.0.1" and a.server_port > 0


def test_health_auth_and_preflight(server):
    for token in (None, "wrong"):
        for path, method in (("health", "GET"), ("inspect", "POST"), ("prepare", "POST"),
                             ("plan-preview", "POST"), ("apply", "DELETE")):
            assert request(server, path, method, token=token, status=401) == {"error": "UNAUTHORIZED"}
    headers = request(server, "inspect-pair", "OPTIONS", token=None, status=204)
    assert "X-CreepGuard-Token" in headers["Access-Control-Allow-Headers"]
    assert "Content-Type" in headers["Access-Control-Allow-Headers"]
    assert headers["Access-Control-Allow-Private-Network"] == "true"
    data = request(server, "health", "GET")
    assert data["ok"] is data["read_only"] is True
    assert data["version"] == __version__ and data["board_uuid"] == UUID
    assert data["title"] and data["project_kind"] == "eprj3"


def test_inspect_and_pair(server):
    inspection = request(server, "inspect")
    assert inspection["exit"] == 1 and inspection["status"] == "FAIL"
    assert inspection["board_uuid"] == UUID and inspection["units"] == "um"
    assert inspection["read_only"] and not inspection["write_allowed"]
    assert len(inspection["display_findings"]) == len(inspection["findings"]) == 12
    assert isinstance(inspection["remediation"], list)
    assert inspection["underbody_policy"]["U1"] == "UNDERBODY_VERIFIED"
    assert "封装本体" in inspection["package_boundary"]
    assert {"source_a", "source_b", "detours", "bridges"} <= inspection["display_findings"][0].keys()
    pair = request(server, "inspect-pair", body=PAIR)
    assert pair["exit"] == 2 and pair["write_allowed"] is False
    assert {"UNKNOWN_DOMAIN", "RULE_UNVERIFIED", "PARTIAL_BARRIER_SCOPE"} <= set(pair["codes"])
    assert pair["barrier_scope"]["uncovered_edges"]
    row, = pair["display_findings"]
    assert row["thresholds"]["write_allowed"] is False
    assert row["source_a"] and row["source_b"] and row["air"]["pair"] == ["AC_L", "GND"]
    for name in ("air", "creep", "worst"):
        metric = row[name]
        assert metric["L"] <= 4200 <= metric["U"] and len(metric["pathU"]) >= 2
        assert all(type(v) is int for pt in metric["pathU"] for v in pt)
        assert metric["req"] is None and metric["state"] == "UNMEASURED"
    missing = request(server, "inspect-pair", body=dict(PAIR, net_a="absent", pd=None))
    assert "MISSING_CONDUCTOR" in missing["codes"] and missing["remediation"]


def test_pair_preserves_known_bypass_failure(server, monkeypatch):
    _schematic(monkeypatch, _part("PC817", 4, nets=["AC_L", "AC_L", "AC_L", "GND"]))
    failed = request(server, "inspect-pair", body=PAIR)
    assert "BYPASS_SHORT" in failed["codes"] and failed["geometry"] == "FAIL"
    assert failed["exit"] == 1 and failed["write_allowed"] is False


def test_preview_is_read_only(server):
    before = snapshot(RELAY)
    plan = request(server, "plan-preview", body={})
    assert plan["status"] == "PLANNED" and plan["geometry_before"] == "FAIL"
    assert plan["board_uuid"] == UUID and plan["diff"]["slots"][0]["width_mm"] == 1.2
    assert plan["display_findings"] and plan["read_only"] and not plan["write_allowed"]
    assert "sensitivity" not in plan
    assert snapshot(RELAY) == before


def test_prepare_is_read_only(server):
    data = request(server, "prepare", body={})
    assert data["board_uuid"] == UUID and data["read_only"] is True and data["write_allowed"] is False
    assert data["ready"] is data["outline_valid"] is True and data["missing_pours"] == []
    assert data["geometry"] == "FAIL"  # readiness alone says nothing about isolation
    request(server, "prepare", "GET", status=405)
    for body in (b"", b"null", [], {"rebuild_pours": True}, {"session": "other"}, {"profile": None}):
        request(server, "prepare", body=body, status=400)


def test_preview_profiles_and_offset_stress(server):
    data = request(server, "plan-preview", body={"profile": "min_cut", "offset_stress": 0.20})
    assert data["read_only"] is True and data["write_allowed"] is False
    assert data["diff"]["rules_snapshot"]["profile"] == "min_cut"
    assert data["diff"]["alternatives"][0]["selected"] is True
    assert data["sensitivity"]["offset_mm"] == 0.20
    assert [p["direction"] for p in data["sensitivity"]["probes"]] == [
        "axial+", "axial-", "lateral+", "lateral-"]
    for profile in ("", "unknown", True, ["balanced"]):
        request(server, "plan-preview", body={"profile": profile}, status=400)
    for value in (0, -0.1, 6.0, True, "0.2", float("nan"), float("inf"), 10**400, {}):
        request(server, "plan-preview", body={"offset_stress": value}, status=400)
    for body in ({"profile": None, "offset_stress": None}, {"offset_stress": 5},
                 {"profile": "balanced"}, {"profile": "max_margin", "offset_stress": 0.05}):
        assert bridge._valid_body("/api/plan-preview", body)


def test_only_allowed_routes_methods_and_fields(server):
    for route in ("apply", "write", "rollback", "fix", "unknown", "inspect?project=C:/elsewhere"):
        request(server, route, status=404)
    for method in ("GET", "PUT", "PATCH", "DELETE", "HEAD", "OTHER"):
        request(server, "inspect", method, status=405)
    request(server, "health", status=405)
    for field in ("project", "config", "board", "path", "apply", "confirm_write"):
        request(server, "inspect", body={field: "other"}, status=400)
        request(server, "prepare", body={field: "other"}, status=400)
        request(server, "plan-preview", body={field: "other"}, status=400)
        request(server, "plan-preview", body={"profile": "balanced", field: None}, status=400)
        request(server, "inspect-pair", body={**PAIR, field: "other"}, status=400)
    for value in (None, [], b"{", b"\xff", {}, dict(PAIR, pd="PD4"), dict(PAIR, net_b="AC_L"),
                  dict(PAIR, net_b=42), dict(PAIR, net_a="  ")):
        request(server, "inspect-pair", body=value, status=400)
    request(server, "inspect", body=b" " * 65537, status=413)
    request(server, "inspect-pair", body=json.dumps(PAIR).encode().ljust(65536))


def test_cli_serve_startup_and_invalid_options(monkeypatch, capsys):
    def interrupt(self):
        assert self.board_uuid == UUID and self.config == RELAY / "creepguard.toml"
        raise KeyboardInterrupt

    monkeypatch.setattr(bridge.ThreadingHTTPServer, "serve_forever", interrupt)
    assert cli.main(["serve", str(RELAY), "--board", UUID, "--config", str(RELAY / "creepguard.toml"),
                     "--port", "0", "--token", TOKEN]) == 0
    line, = capsys.readouterr().out.splitlines()
    data = json.loads(line)
    assert data["board_uuid"] == UUID and data["token"] == TOKEN and data["read_only"] is True
    assert re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]*", data["url"])
    assert cli._parser().parse_args(["serve", str(RELAY)]).port == 18765
    for args in (["--port", "-1"], ["--port", "65536"], ["--token", ""],
                 ["--apply"], ["--host", "0.0.0.0"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(["serve", str(RELAY), *args])
        assert exc.value.code == 64


@pytest.fixture
def package(tmp_path):
    return build_eext.build_eext(tmp_path / "out.eext")


def test_package_is_deterministic_and_complete(package, tmp_path):
    assert package.read_bytes() == build_eext.build_eext(tmp_path / "again.eext").read_bytes()
    with ZipFile(package) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == sorted(["extension.json", "dist/index.js", "iframe/panel.html",
                                              "images/logo.png", "LICENSE", "README.md"])
        assert all("\\" not in f.filename and f.date_time == (1980, 1, 1, 0, 0, 0) for f in z.infolist())
        manifest = json.loads(z.read("extension.json"))
        assert manifest["name"] == "creepguard-companion" and manifest["version"] == __version__
        assert re.fullmatch("[a-f0-9]{32}", manifest["uuid"])
        assert manifest["entry"] == "./dist/index" and manifest["license"] == "MIT"
        assert z.read("dist/index.js") == (EXT / "dist/index.js").read_bytes()
        png = z.read("images/logo.png")
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and struct.unpack(">II", png[16:24]) == (128, 128)
        assert png == build_eext._logo_png() == (EXT / "images/logo.png").read_bytes()
        assert "#嘉立创EDA AI生态热身赛" in z.read("README.md").decode()
        panel = z.read("iframe/panel.html").decode()
        assert "<script src=" not in panel
        for html in (panel, (EXT / "iframe/panel.html").read_text(encoding="utf-8")):
            assert not re.search(r"innerHTML|https?://(?!127\.0\.0\.1:)|@import|<link\b", html, re.I)


def run_node(script, *args):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the host contract")
    run = subprocess.run([node, "-", *args], input=script, capture_output=True, timeout=30,
                         encoding="utf-8", cwd=EXT)
    assert run.returncode == 0, run.stdout + run.stderr


def test_node_menu_and_marker_contract(package):
    run_node(r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const calls = [], pad = net => ({
    getState_Net: () => net, getState_Layer: () => 1, getState_PrimitiveId: () => net + "-pad"
});
const eda = {
    dmt_Pcb: {getCurrentPcbInfo: () => ({uuid: "board"})},
    pcb_SelectControl: {getAllSelectedPrimitives: async () => [pad("AC_L"), pad("GND")]},
    sys_Dialog: {showInformationMessage: text => calls.push(text)},
    sys_IFrame: {openIFrame: path => calls.push(path)},
    dmt_EditorControl: {removeIndicatorMarkers: () => calls.push("cleared")}
};
const sandbox = {eda, console}, plain = x => JSON.parse(JSON.stringify(x));
vm.runInNewContext(fs.readFileSync("dist/index.js", "utf8"), sandbox);
const api = sandbox.edaEsbuildExportName, h = api.helpers;
const menu = JSON.parse(fs.readFileSync("extension.json")).headerMenus.pcb;
assert.equal(menu.length, 1);
assert.deepEqual(menu[0].menuItems.map(i => i.registerFn), ["openPanel","inspectSelected","clearMarkers","about"]);
for (const {registerFn} of menu[0].menuItems) assert.equal(typeof api[registerFn], "function");
assert.equal(h.umToMil(25400), 1000);
assert.equal(h.mmToMil(25.4), 1000);
assert.deepEqual(plain(h.verifyBoardMatch({uuid:"x"}, {board_uuid:"x"})), {ok:true});
assert.equal(h.verifyBoardMatch({uuid:"x"}, {board_uuid:"y"}).code, "BOARD_MISMATCH");
for (const uuid of [null, undefined, "", " "])
    assert.equal(h.verifyBoardMatch({uuid}, {board_uuid:uuid}).code, "BOARD_IDENTITY_MISSING");
const path = h.buildPathMarkers([[0,0],[25400,-25400],[50800,0]]);
assert.deepEqual(plain(path[0]), {type:"line",startX:0,startY:0,endX:1000,endY:-1000});
assert.equal(path.filter(m => m.type === "circle").length, 2);
assert.equal(h.buildPathMarkers([[0,0],[NaN,0]]).length, 0);
const slot = h.buildSlotMarkers({start:[0,0],end:[25.4,0],width_mm:2.54});
assert.deepEqual(plain(slot.map(m => m.type)), ["line","line","circle","circle"]);
assert.equal(slot[0].endX, 1000);
assert.equal(slot[0].endY, 50);
assert.equal(slot[1].startY, -50);
assert.equal(slot[2].r, 50);
assert.equal(slot[3].x, 1000);
const [box] = h.buildRemediationMarkers({code:"MISSING_POURED_CACHE",locations:[{bounds_mm:[0,-25.4,25.4,0]}]});
assert.deepEqual(plain(box), {type:"rectangle",left:0,bottom:-1000,right:1000,top:0});
const points = h.buildRemediationMarkers({locations:[
    {open_endpoints:[{x_mm:25.4,y_mm:0}]}, {point_mm:[0,25.4]}, {point_a:[0,0],point_b:[0,-25.4]}
]});
assert.equal(points.length, 4);
assert.ok(points.every(m => m.type === "circle" && m.r === 25));
assert.equal(points[0].x, 1000);
assert.equal(points[1].y, 1000);
assert.equal(points[3].y, -1000);
assert.deepEqual(plain(h.extractSelectedNets([{},pad("A"),pad("A"),pad(""),pad("B")])), ["A","B"]);
assert.ok(h.buildPairCommand("a'b","GND").includes("'a''b'"));
(async () => {
    await api.openPanel();
    await api.inspectSelected();
    await api.clearMarkers();
    await api.about();
    assert.equal(calls[0], "/iframe/panel.html");
    assert.match(calls[1], /--pair 'AC_L' 'GND' --board 'board'/);
    assert.equal(calls[2], "cleared");
    assert.ok(calls.some(s => s.includes("封装")));
})().catch(e => { console.error(e); process.exitCode = 1; });
""")


def test_packaged_panel_offline_formats_and_live_board_guard(package, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    project, source, _ = project_at(tmp_path / "pcb-project", net="</script><img src=x>")
    assert cli.main(["inspect", str(project)]) == 1
    inspection = json.loads(capsys.readouterr().out)
    assert cli.main(["fix", str(project), "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    report = tmp_path / "board.html"
    assert cli.main(["report", str(project), "--out", str(report)]) == 1
    capsys.readouterr()
    # Mirror the offline export, which omits the board layers and repair text.
    evidence = _embedded(report.read_text(encoding="utf-8"), "summary-data")
    del evidence["layers"], evidence["repair_lines"]
    evidence.update(units="um", slots=[])
    assert inspection["board_uuid"] == preview["board_uuid"] == evidence["board_uuid"] == "b"
    assert evidence["candidate_slots"] == preview["diff"]["slots"]
    assert cli.main(["fix", str(project), "--dry-run", "--profile", "min_cut", "--offset-stress", "0.20"]) == 0
    stressed = json.loads(capsys.readouterr().out)
    with source.open("a", encoding="utf-8") as stream:
        stream.write("\n" + _row("POUR", "zone", layerId=2, netName="GND", path=[["R", 100, 300, 200, 100, 0, 0]]))
    assert cli.main(["prepare", str(project)]) == 2
    readiness = json.loads(capsys.readouterr().out)
    fixture = tmp_path / "reports.json"
    fixture.write_text(json.dumps([inspection, preview, evidence, stressed, readiness]), encoding="utf-8")
    with ZipFile(package) as z:
        panel = z.extract("iframe/panel.html", tmp_path)
    run_node(r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const [inspect, plan, evidence, stressed, readiness] = JSON.parse(fs.readFileSync(process.argv[2]));
const html = fs.readFileSync(process.argv[3], "utf8");
const elements = {}, calls = [], requests = [];
function element() {
    return {children:[], selectedIndex:0, append(...nodes) { this.children.push(...nodes); },
        replaceChildren() { this.children = []; }, setAttribute() {}};
}
for (const [,id] of html.matchAll(/ id="([^"]+)"/g)) elements[id] = element();
const el = id => elements[id];
const text = node => [node.textContent, ...node.children.map(text)].join("");
const document = {getElementById:el, createElement:element, querySelectorAll:() => []};
el("mode").value = "worst";
const window = {};
Object.defineProperty(window, "parent", {get:() => {throw Error("cross-origin");}});
let uuid = "b", changeDuringDraw = false, cleared = 0;
async function fetch(url, options) {
    requests.push({url,options});
    const data = url.endsWith("/health") ? {board_uuid:"b"} : url.endsWith("/prepare") ? readiness
        : url.endsWith("/plan-preview") ? (JSON.parse(options.body).offset_stress ? stressed : plan) : inspect;
    return {ok:true, json:async () => ({...data,read_only:true})};
}
const ctx = vm.createContext({window,document,fetch,console});
for (const [,script] of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) vm.runInContext(script, ctx);
async function load(data) {
    el("file").files = [{name:"test.json",text:async () => JSON.stringify(data)}];
    await el("file").onchange();
}
(async () => {
    await load(inspect);
    assert.match(el("pcb").textContent, /普通浏览器/);
    assert.match(el("pairs").children[0].textContent, /<img src=x>/);
    assert.ok(el("highlight").disabled);
    window.eda = {
        dmt_Pcb:{getCurrentPcbInfo:async () => ({uuid, name:"PCB"})},
        dmt_EditorControl:{
            generateIndicatorMarkers:async (...args) => {
                calls.push(args);
                if (changeDuringDraw) uuid = "other";
                return true;
            },
            removeIndicatorMarkers:async () => { cleared++; return true; }
        },
        pcb_SelectControl:{getAllSelectedPrimitives:async () =>
            ["AC_L","GND"].map(net => ({getState_Net:() => net}))}
    };
    await load({...inspect,board_uuid:null});
    assert.match(el("block").textContent, /BOARD_IDENTITY_MISSING/);
    await load({...inspect,board_uuid:"other"});
    assert.match(el("block").textContent, /BOARD_MISMATCH/);
    await el("highlight").onclick();
    assert.equal(calls.length,0);
    await load(evidence);
    assert.ok(el("block").hidden && !el("slot").disabled);
    await el("highlight").onclick();
    assert.equal(calls.length,2);
    for (const [markers,color,width,zoom] of calls) {
        assert.equal(color.alpha,255);
        assert.equal(zoom,true);
        assert.equal(markers[0].type,"line");
    }
    assert.ok(calls[0][1].b > calls[0][1].r && calls[1][1].r > calls[1][1].b);
    await load(plan);
    await el("slot").onclick();
    assert.equal(calls[2][0].length,4);
    await load(inspect);
    changeDuringDraw = true;
    await el("highlight").onclick();
    assert.equal(calls.length,4); // no second marker call on the new board
    assert.ok(el("highlight").disabled);
    assert.match(el("block").textContent,/BOARD_MISMATCH/);
    await el("clear").onclick();
    assert.equal(cleared,0);
    assert.equal(requests.length,0);
    el("online").onclick();
    el("token").value = "local-test";
    el("url").value = "http://127.0.0.1:18765@example.org";
    await el("health").onclick();
    assert.equal(requests.length,0);
    el("url").value = "http://127.0.0.1:18765";
    el("pd").value = "PD2";
    await el("quick").onclick();
    assert.equal(requests.length,1); // wrong board: no net names sent
    uuid = "b";
    await el("quick").onclick();
    assert.equal(requests.length,3);
    const {url,options} = requests[2];
    assert.equal(url,"http://127.0.0.1:18765/api/inspect-pair");
    assert.deepEqual(JSON.parse(options.body),{net_a:"AC_L",net_b:"GND",pd:"PD2"});
    assert.equal(options.headers["X-CreepGuard-Token"],"local-test");
    assert.equal(options.redirect,"error");
    changeDuringDraw = false;
    el("profile").value = "min_cut";
    for (const invalid of ["0","-0.1","6","NaN","Infinity"]) {
        el("stress").value = invalid;
        await el("preview").onclick();
        assert.match(el("notice").textContent,/偏移压测/);
    }
    assert.equal(requests.length,3);
    el("stress").value = "0.20";
    await el("preview").onclick();
    assert.ok(requests[3].url.endsWith("/api/plan-preview"));
    assert.equal(requests[3].options.method,"POST");
    assert.deepEqual(JSON.parse(requests[3].options.body),{profile:"min_cut",offset_stress:0.2});
    const alt = el("alternatives"), alert = el("sensitivity");
    assert.ok(!alt.hidden && !alert.hidden);
    assert.match(text(alt),/#1 已选.*1 槽.*总长.*面积.*最坏最小裕量.*最小铜距裕量.*#2.*机械刚度/);
    const best = stressed.diff.alternatives[0], stress = stressed.sensitivity;
    for (const key of ["total_length_mm","total_area_mm2","min_worst_margin_mm","min_copper_margin_mm"])
        assert.ok(text(alt).includes(best[key].toFixed(3)));
    assert.equal(alert.children[1].className,"FAIL");
    assert.match(text(alert),/0\.200 mm.*FAIL.*失效方向 axial\+.*最坏爬电.*最小裕量.*障碍/);
    for (const probe of stress.probes)
        assert.ok(text(alert).includes(probe.direction + (probe.passed ? " PASS" : " FAIL")));
    assert.ok(text(alert).includes(stress.disclaimer));
    el("stress").value = "";
    el("profile").value = "max_margin";
    await el("preview").onclick();
    assert.deepEqual(JSON.parse(requests[4].options.body),{profile:"max_margin"});
    assert.ok(alert.hidden && !alt.hidden);
    await el("prepare").onclick();
    assert.ok(requests[5].url.endsWith("/api/prepare"));
    assert.equal(requests[5].options.method,"POST");
    assert.deepEqual(JSON.parse(requests[5].options.body),{});
    assert.equal(el("origin").textContent,"本地只读服务 · 就绪检查");
    assert.ok(alert.hidden && alt.hidden && el("paths").hidden && el("empty").hidden);
    assert.match(el("readiness").textContent,/未就绪.*板框 有效.*缺失覆铜缓存 1/);
    assert.match(text(el("items")),/MISSING_POURED_CACHE/);
    assert.ok(!el("locate").disabled && el("steps").children.length);
    await el("locate").onclick();
    assert.equal(calls[4][0][0].type,"rectangle");
    assert.deepEqual(["left","bottom","right","top"].map(k => Math.round(calls[4][0][0][k])),[100,200,300,300]);
    await el("clear").onclick();
    assert.equal(cleared,1);
    await load(readiness);
    assert.ok(!el("readiness").hidden && !el("locate").disabled);
    uuid = "other";
    await el("locate").onclick();
    assert.equal(calls.length,5);
    assert.match(el("block").textContent,/BOARD_MISMATCH/);
    await load({board_uuid:"b",ready:true,outline_valid:true,missing_pours:[]});
    assert.match(el("readiness").textContent,/已就绪/);
    assert.ok(el("locate").disabled);
    await load(stressed);
    assert.ok(el("readiness").hidden && !alert.hidden && !alt.hidden);
    const passing = stress.probes.find(p => p.passed);
    await load({...plan,sensitivity:{...stress,all_probes_passed:true,collapsed_directions:[],
        probes:stress.probes.map(p => ({...passing,direction:p.direction}))}});
    assert.equal(alert.children[1].className,"PASS");
    assert.doesNotMatch(text(alert),/失效方向/);
})().catch(e => { console.error(e); process.exitCode = 1; });
""", fixture, panel)
