"""I10 offline evidence, packaged provenance, redirected CLI and documentation."""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tomllib
from importlib import resources
from pathlib import Path

import pytest

from creepguard import cli, native
from test_cli_mcp_html import project_at
from test_m5_plan_write_native import STUB_TARGET, stub_observation

ROOT = Path(__file__).resolve().parents[1]
EMPTY = dict(state="passed", failedItems=0, totalCount=0, violations=[])
HUGE = dict(ruleName="A", errorType="spacing", clearance=10**400)


@pytest.fixture
def compare(tmp_path, monkeypatch, capsys):
    """Supply measured synthetic geometry and a successful offline doctor probe."""
    before, original, _ = project_at(tmp_path / "before")
    after, current, _ = project_at(tmp_path / "after", gap=7)
    manifest = tmp_path / "evidence.json"
    monkeypatch.setattr(native, "find_lceda_pro", lambda: None)
    monkeypatch.setattr(native, "probe_doctor", lambda runner=None: {
        "status": "PASS", "code": "OK", "value": {"connected": True}})
    evidence = dict(board_uuid="b", before_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                    after_sha256=hashlib.sha256(current.read_bytes()).hexdigest(),
                    native_rules={"L->GND": 6.0}, before_items=[], after_items=[],
                    slots_retained=True, manufacturing_hashes={"drill": "c" * 64},
                    manufacturing_slots_verified=True, evidence_kind="OFFLINE_STUB")

    def run(*, omit=None, **changes):
        data = {**evidence, **changes}
        if omit:
            del data[omit]
        manifest.write_text(json.dumps(data), encoding="utf-8")
        code = cli.main(["verify", str(after), "--before", str(before), "--native-compare",
                         "--manifest", str(manifest)])
        result = json.loads(capsys.readouterr().out)
        assert result["exit"] == code
        assert result["geometry_status"] == "PASS"
        assert result["comparison"]["rules_comparable"] is True
        return result

    return run


@pytest.mark.parametrize("missing", ["before_sha256", "after_sha256", "board_uuid"])
def test_manifest_must_bind_both_snapshots(compare, missing):
    result = compare(omit=missing)
    assert (result["status"], result["exit"]) == ("UNMEASURED", 2)
    assert result["drc"]["code"] == "NATIVE_EVIDENCE_INCOMPLETE"


def test_unbound_delta_remains_visible_without_a_same_board_verdict(compare):
    row = {"ruleName": "A", "clearance": 1}
    result = compare(omit="before_sha256", after_items=[row])
    assert (result["status"], result["exit"]) == ("UNMEASURED", 2)
    assert result["diff"]["drc"]["added"] == [row]
    bound = compare(after_items=[row])
    assert (bound["status"], bound["exit"]) == ("FAIL", 1)
    assert bound["drc"]["code"] == "DRC_REGRESSION"


@pytest.mark.parametrize("side", ["before_items", "after_items"])
@pytest.mark.parametrize("bad", [
    {"violations": []},
    *({k: v for k, v in EMPTY.items() if k != missing}
      for missing in ("failedItems", "state", "totalCount")),
    dict(EMPTY, items=[{"ruleName": "A"}]),
    dict(state="failed", failedItems=0, totalCount=1,
         violations=[{"ruleName": "A", "clearance": 1}],
         items=[{"ruleName": "A", "clearance": True}]),
    [HUGE],
], ids=["bare", "no-failed", "no-state", "no-count", "conflict", "type-conflict", "overflow"])
def test_incomplete_drc_cannot_pass(compare, bad, side):
    result = compare(**{side: bad})
    assert (result["status"], result["exit"]) == ("UNMEASURED", 2)
    assert result["drc"]["code"] == "DRC_INCOMPLETE"
    assert result["diff"]["drc"]["complete"] is False


@pytest.mark.parametrize("valid", [[], EMPTY, dict(EMPTY, items=[]),
                                   dict(state="passed", failedItems=0, totalCount=0, items=[])])
def test_complete_empty_drc_is_comparable(compare, valid):
    result = compare(before_items=valid, after_items=valid)
    assert (result["status"], result["exit"]) == ("PASS", 0)
    assert result["diff"]["drc"]["complete"] is True


@pytest.mark.parametrize("bad", [
    dict(EMPTY, items=[{"ruleName": "A"}]),
    dict(EMPTY, state="failed", totalCount=1, violations=[HUGE]),
])
def test_incomplete_active_pcb_result_with_offline_runner(bad):
    def stub(argv):
        value = dict(stub_observation(), drc=bad) if argv[1] == "invoke" else {"ok": True}
        return {"ok": True, "value": value}

    result = native.verify_with_native_policy("PASS", require_native_drc=True, runner=stub,
                                              **STUB_TARGET)
    assert (result["status"], result["exit_code"]) == ("UNMEASURED", 2)
    assert result["code"] == "DRC_INCOMPLETE"


def test_packaged_manifest_matches_source_and_loads_outside_repo(tmp_path, monkeypatch):
    source = (ROOT / "benchmarks/real_projects/MANIFEST.json").read_bytes()
    packaged = resources.files("creepguard").joinpath("data", "MANIFEST.json")
    assert packaged.read_bytes() == source
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "data/MANIFEST.json" in metadata["tool"]["setuptools"]["package-data"]["creepguard"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "site-packages/creepguard/cli.py"))
    assert cli._real_project_manifest() == json.loads(source)


def test_source_checkout_takes_precedence_over_packaged_copy(tmp_path, monkeypatch):
    manifest = tmp_path / "benchmarks/real_projects/MANIFEST.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"projects": []}', encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "src/creepguard/cli.py"))
    assert cli._real_project_manifest() == {"projects": []}


def test_redirected_gbk_inspect_preserves_arrows_and_exit(tmp_path):
    project, _, _ = project_at(tmp_path / "隔离板", gap=7)
    result = subprocess.run(
        [sys.executable, "-m", "creepguard.cli", "inspect", str(project), "--format", "text"],
        cwd=tmp_path, capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "gbk:strict"})
    assert result.returncode == 0, result.stderr
    assert "GND ↔ L" in result.stdout and "status=PASS" in result.stdout


def test_redirected_cp936_argument_error_keeps_exit_64(monkeypatch):
    buf = io.BytesIO()
    stream = io.TextIOWrapper(buf, encoding="cp936", errors="strict")
    monkeypatch.setattr(sys, "stderr", stream)
    with pytest.raises(SystemExit) as exc:
        cli.main(["verify", "P", "--bad↔option"])
    stream.flush()
    assert exc.value.code == 64 and "--bad↔option" in buf.getvalue().decode("utf-8")


def test_verify_help_and_docs_agree_on_native_prerequisites(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["verify", "--help"])
    assert exc.value.code == 0
    texts = {"verify --help": capsys.readouterr().out}
    for path in ("README.md", "ACCEPTANCE.md", "skills/creepguard/SKILL.md", "docs/DEMO_SCRIPT.md"):
        texts[path] = (ROOT / path).read_text(encoding="utf-8")
        assert "#嘉立创EDA AI生态热身赛" in texts[path], path
    for name, text in texts.items():
        for term in ("V4.1.70+", "仅保证内置 CLI", "V4.1.79+", "就绪接口", "V4.1.93+", "checkDetailed"):
            assert term in " ".join(text.split()), (name, term)
        assert not re.search(r"原生\s*DRC\s*(?:不支持|不查|不检查|无法检查|漏检)爬电", text), name
        assert not re.search(r"开槽(?:可以|能|可)?(?:增大|增加|延长|提高)(?:空气|电气)间隙", text), name
