"""Offline prepare checks using synthetic projects and stub desktop sessions."""

import hashlib
import json
from functools import partial
from pathlib import Path
from zipfile import ZipFile

import pytest

from creepguard import cli, native
from test_cli_mcp_html import project_at

RELAY = Path(__file__).resolve().parents[1] / "benchmarks/synthetic/relay_220v_control"


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def append_row(board, kind, key, **data):
    row = json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(data) + "|\n"
    with board.open("a", encoding="utf-8") as stream:
        stream.write("\n" + row)


@pytest.fixture
def project(tmp_path):
    root, board, _ = project_at(tmp_path / "原工程")
    path = [["R", 100, 300, 200, 100, 0, 0]]
    append_row(board, "POUR", "zone", layerId=2, netName="GND", path=path)
    append_row(board, "POUR", "cached", layerId=1, netName="L", path=path)
    append_row(board, "POURED", '["POURED","cached"]', pourFill=[])
    return root


@pytest.fixture
def run(capsys, monkeypatch):
    monkeypatch.setattr(native, "find_lceda_pro", lambda: pytest.fail("unexpected desktop access"))

    def prepare(expected, *args):
        rc = cli.main(["prepare", *map(str, args)])
        output = capsys.readouterr().out
        assert rc == expected, output
        if "text" in args:
            return output
        response = json.loads(output)
        assert response["exit"] == expected
        return response

    return prepare


def test_ready_means_input_ready_only(run, tmp_path):
    original = snapshot(RELAY)
    dest = tmp_path / "unused"
    data = run(0, RELAY, "--out-dir", dest, "--session", "ignored")
    assert data["status"] == "READY" and data["ready"] and data["outline_valid"]
    assert data["geometry"] == "FAIL" and data["codes"] == data["missing_pours"] == []
    assert "板框有效" in run(0, RELAY, "--format", "text")
    assert not dest.exists() and snapshot(RELAY) == original


def test_missing_pour_details_and_text(project, run):
    original = snapshot(project)
    data = run(2, project / "board.eprj3", "--board", "隔离测试 L", "--config", project / "creepguard.toml")
    assert data["status"] == "UNMEASURED" and not data["ready"] and data["outline_valid"]
    assert data["codes"] == ["MISSING_POURED_CACHE"]
    zone, = data["missing_pours"]
    assert (zone["source_id"], zone["layer_id"], zone["net_name"]) == ("zone", 2, "GND")
    assert zone["bounds_mm"] == pytest.approx([2.54, 5.08, 7.62, 7.62])
    item = next(r for r in data["remediation"] if r["code"] == "MISSING_POURED_CACHE")
    assert item["locations"] == [zone]
    text = run(2, project, "--format", "text")
    assert all(s in text for s in ("未就绪", "板框有效", "zone", "L2", "GND", "包围盒", "mm"))
    assert snapshot(project) == original


def test_no_outline_is_not_ready_even_without_pours(tmp_path, run):
    root, board, _ = project_at(tmp_path / "open")
    rows = board.read_bytes().splitlines()
    board.write_bytes(b"\n".join(line for line in rows if b'"BOARD"' not in line))
    data = run(2, root)
    assert not data["ready"] and not data["outline_valid"] and not data["missing_pours"]
    assert {"MISSING_OUTLINE", "INVALID_OUTLINE"} <= set(data["codes"])


def test_unsafe_destinations_refused_before_writing(project, tmp_path, run):
    occupied = tmp_path / "existing"
    occupied.mkdir()
    (occupied / "keep").write_bytes(b"unchanged")
    original = snapshot(tmp_path)
    indirect = tmp_path / "x" / ".." / project.name / "new"
    for out in (None, occupied, project, tmp_path, project / "inside", indirect):
        flags = [] if out is None else ["--out-dir", out]
        data = run(2, project / "board.eprj3", "--rebuild-pours", "--session", "s", *flags)
        assert data["status"] == "UNMEASURED" and data["codes"] == ["UNSAFE_OUTPUT"]
    assert snapshot(tmp_path) == original
    assert not (project / "inside").exists() and not (project / "new").exists()


def test_archive_only_allows_readiness(project, tmp_path, run):
    archive = tmp_path / "board.epro2"
    with ZipFile(archive, "w") as z:
        z.write(project / "pcb/power.epcb2", "board.epru")
        z.writestr("project2.json", "{}")
    original = archive.read_bytes()
    assert run(2, archive)["codes"] == ["MISSING_POURED_CACHE"]
    dest = tmp_path / "copy"
    failure = run(2, archive, "--rebuild-pours", "--out-dir", dest)
    assert failure["status"] == "UNMEASURED" and failure["codes"] == ["READ_ONLY_ARCHIVE"]
    assert archive.read_bytes() == original and not dest.exists()


def test_session_required_preserves_copy(project, tmp_path, run):
    dest = tmp_path / "副本"
    original = snapshot(project)
    data = run(2, project, "--rebuild-pours", "--out-dir", dest)
    assert data["status"] == "UNMEASURED" and data["codes"] == ["SESSION_REQUIRED"]
    assert Path(data["copy_project_path"]) == dest / "board.eprj3"
    assert "--session" in data["message"] and data["missing_pours_before"] == 1
    assert data["original_board_sha256"] == hashlib.sha256(original[Path("pcb/power.epcb2")]).hexdigest()
    assert snapshot(dest) == snapshot(project) == original


def stub_rebuild(monkeypatch, dest, *, version="4.1.148", write=None, **changes):
    calls = []

    def runner(argv):
        calls.append(argv[1])
        if argv[1:] == ["doctor"]:
            return {"ok": True, "value": {"connected": True, "version": version}}
        assert argv[1:4] == ["invoke", "--session", "s"]
        assert json.loads(argv[argv.index("--args") + 1])["targetBoardUuid"] == "b"
        js = argv[argv.index("--code") + 1]
        assert "checkDetailed" not in js and "waitForReady(projectPath" in js
        assert js.index("waitForDocumentReady") < js.index("rebuildAllCopperRegions()") < js.index("save()")
        if write:
            write(dest / "pcb/power.epcb2")
        value = dict(ok=True, sessionId="s", projectPath=str(dest / "board.eprj3"),
                     boardUuid="b", docSynced=True, rebuiltCount=1, saved=True)
        return {"ok": True, "value": value | changes}

    monkeypatch.setattr(native, "rebuild_pours_live", partial(native.rebuild_pours_live, runner=runner))
    return calls


@pytest.mark.parametrize("changes,code", [
    (dict(boardUuid="other"), "BOARD_IDENTITY_MISMATCH"),
    (dict(sessionId="wrong"), "SESSION_MISMATCH"),
    (dict(projectPath="another/board.eprj3"), "PROJECT_IDENTITY_MISMATCH"),
    (dict(docSynced=1), "DOC_SYNC_UNCONFIRMED"),
    (dict(version="V4.1.102"), "REBUILD_API_UNAVAILABLE"),
    (dict(code="REBUILD_API_UNAVAILABLE", rebuiltCount=None, saved=None), "REBUILD_API_UNAVAILABLE"),
    (dict(saved=False), "SAVE_FAILED"),
    (dict(saved=1), "SAVE_FAILED"),
])
def test_native_refusals_do_not_prepare(project, tmp_path, run, monkeypatch, changes, code):
    original = snapshot(project)
    dest = tmp_path / "copy"
    calls = stub_rebuild(monkeypatch, dest, **changes)
    data = run(2, project, "--rebuild-pours", "--out-dir", dest, "--session", "s")
    assert data["status"] == "UNMEASURED" and data["codes"] == [code]
    assert calls == (["doctor"] if "version" in changes else ["doctor", "invoke"])
    assert snapshot(project) == snapshot(dest) == original


def test_no_desktop_never_invokes(tmp_path, monkeypatch):
    target = tmp_path / "board.eprj3"
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    absent = native.rebuild_pours_live(target, board_uuid="b", session_id="s")
    assert absent["status"] == "UNMEASURED" and absent["code"] == "CLI_NOT_INSTALLED"

    def offline(argv):
        assert argv[1:] == ["doctor"]
        return {"ok": True, "value": {"connected": False}}

    stopped = native.rebuild_pours_live(target, board_uuid="b", session_id="s", runner=offline)
    assert stopped["status"] == "UNMEASURED" and stopped["code"] == "CLI_NOT_RUNNING"
    assert stopped["saved"] is stopped["rebuilt_count"] is None


def test_desktop_rejects_source_session_before_invoke(project, tmp_path, run, monkeypatch):
    original = snapshot(project)
    dest = tmp_path / "copy"
    marker = project / "board.eprj3"

    def desktop(argv, **kwargs):
        if argv[1:] == ["doctor"]:
            return {"ok": True, "value": {"connected": True}}
        assert argv[1:] == ["session", "list"]
        return {"ok": True, "value": [dict(sessionId="s", status="alive", path=str(marker))]}

    monkeypatch.setattr(native, "find_lceda_pro", lambda: "offline-client")
    monkeypatch.setattr(native.subprocess, "run", desktop)
    data = run(2, marker, "--rebuild-pours", "--out-dir", dest, "--session", "s")
    assert data["codes"] == ["PROJECT_IDENTITY_MISMATCH"]
    assert data["identity"]["actual_project_path"] == str(marker)
    assert snapshot(project) == snapshot(dest) == original


@pytest.mark.parametrize("mode,code", [
    ("unchanged", "DISK_SAVE_UNCONFIRMED"),
    ("other-edit", "MISSING_POURED_CACHE"),
    ("rebuilt", None),
])
def test_save_requires_disk_evidence(project, tmp_path, run, monkeypatch, mode, code):
    dest = tmp_path / "copy"
    original = snapshot(project)

    def write(board):
        if mode == "rebuilt":
            append_row(board, "POURED", '["POURED","zone"]', pourFill=[])
        elif mode == "other-edit":
            board.write_bytes(board.read_bytes() + b"\n")

    calls = stub_rebuild(monkeypatch, dest, write=write)
    data = run(2 if code else 0, project, "--board", "b", "--rebuild-pours",
               "--out-dir", dest, "--session", "s")
    assert calls == ["doctor", "invoke"]
    assert data["status"] == ("UNMEASURED" if code else "PREPARED")
    assert data["codes"] == ([code] if code else []) and data["ready"] is (code is None)
    assert data["saved"] is True and data["rebuilt_count"] == 1
    assert data["missing_pours_before"] == 1 and data["missing_pours_after"] == (1 if code else 0)
    assert data["original_board_sha256"] == hashlib.sha256(original[Path("pcb/power.epcb2")]).hexdigest()
    assert data["after_board_sha256"] == hashlib.sha256((dest / "pcb/power.epcb2").read_bytes()).hexdigest()
    assert data["identity"]["actual_project_path"] == data["copy_project_path"] == str(dest / "board.eprj3")
    assert data["identity"]["doc_synced"] is True and data["identity"]["actual_board_uuid"] == "b"
    receipt = dest / "prepare_receipt.json"
    assert Path(data["receipt"]) == receipt
    proof = json.loads(receipt.read_bytes())
    for key in ("codes", "status", "original_project_path", "copy_project_path", "original_board_sha256",
                "after_board_sha256", "missing_pours_before", "missing_pours_after",
                "rebuilt_count", "identity"):
        assert proof[key] == data[key]
    assert proof["original_project_path"] == str(project)
    assert snapshot(project) == original


def test_disappearing_pour_is_not_a_rebuilt_cache(project, tmp_path, run, monkeypatch):
    dest = tmp_path / "copy"
    original = snapshot(project)

    def truncate(board):
        board.write_bytes(board.read_bytes().split(b'{"type": "POUR"')[0])

    stub_rebuild(monkeypatch, dest, write=truncate)
    data = run(2, project, "--rebuild-pours", "--out-dir", dest, "--session", "s")
    assert data["status"] == "UNMEASURED" and data["codes"] == ["DISK_SAVE_UNCONFIRMED"]
    assert data["after_board_sha256"] != data["original_board_sha256"]
    assert snapshot(project) == original


def test_rebuild_text_includes_receipt(project, tmp_path, run, monkeypatch):
    dest = tmp_path / "copy"
    stub_rebuild(monkeypatch, dest,
                 write=lambda path: append_row(path, "POURED", '["POURED","zone"]', pourFill=[]))
    text = run(0, project, "--rebuild-pours", "--out-dir", dest, "--session", "s", "--format", "text")
    assert "PREPARED" in text and "1 → 0" in text and str(dest / "prepare_receipt.json") in text
