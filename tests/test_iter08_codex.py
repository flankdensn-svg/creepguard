"""I08 transaction races, injected deterministically on synthetic boards."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest

from creepguard import cli, receipt, write
from test_cli_mcp_html import call, connect, project_at


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("LCEDA_VALIDATE_JS", raising=False)
    monkeypatch.delenv("CREEPGUARD_VALIDATE_JS", raising=False)
    root, source, _ = project_at(tmp_path / "board")
    return root, source


def _assert_clean(root):
    assert not list(root.rglob("*.lock"))
    assert not list(root.rglob("*.tmp"))


def _tamper_after_source_check(monkeypatch, source):
    unchanged = write._unchanged

    def check(path, digest):
        ok = unchanged(path, digest)
        if ok and path == source:
            for tmp in source.parent.glob(source.name + ".*.tmp"):
                assert source.with_name(source.name + ".lock").is_file()
                tmp.write_bytes(b"changed after staging")
        return ok

    monkeypatch.setattr(write, "_unchanged", check)


@pytest.mark.parametrize("operation", ["apply", "rollback"])
def test_reject_changed_temp_before_replace(project, monkeypatch, operation):
    root, source = project
    assessment = cli.assess(root)
    plan = assessment.plan()
    if operation == "rollback":
        proof, _ = cli.apply(assessment, plan)
    before = source.read_bytes()
    _tamper_after_source_check(monkeypatch, source)
    with pytest.raises(write.WriteRefused, match="TEMP_VERIFY_FAILED"):
        if operation == "apply":
            cli.apply(assessment, plan)
        else:
            write.rollback_from_receipt(source, proof.receipt_path)
    assert source.read_bytes() == before
    _assert_clean(root)


def test_reject_changed_compensation_temp(project, monkeypatch):
    root, source = project
    original = source.read_bytes()
    applied = None

    def fail_receipt(path, proof):
        nonlocal applied
        applied = source.read_bytes()
        _tamper_after_source_check(monkeypatch, source)
        raise OSError("receipt failed")

    monkeypatch.setattr(write, "write_receipt", fail_receipt)
    assessment = cli.assess(root)
    with pytest.raises(write.WriteRefused, match="TEMP_VERIFY_FAILED"):
        cli.apply(assessment, assessment.plan())
    # The initial edit already committed. Never install a corrupted recovery file.
    assert source.read_bytes() == applied != original
    backup, = root.rglob("*.bak")
    assert backup.read_bytes() == original
    _assert_clean(root)


@pytest.mark.parametrize("change", ["metadata", "json_type"])
def test_mcp_rollback_binds_authorized_receipt_under_lock(project, monkeypatch, change):
    root, source = project
    original = source.read_bytes()
    server = connect(root)
    token = call(server, "plan_fix", p=str(root))["data"]["planId"]
    saved = call(server, "apply_fix", p=str(root), planId=token, confirm_write=True)["data"]
    undo = dict(p=str(root), receiptId=saved["receiptId"], confirm_write=True)
    applied = source.read_bytes()
    path = Path(saved["receipt"])
    authorized = path.read_bytes()
    swapped = json.loads(authorized)
    # Keep the run ID, source, hashes and replayable edit intact.
    if change == "metadata":
        swapped["drc"]["code"] = "OTHER"
    else:
        swapped["added_records"][0]["inner"]["isBridgingCopper"] = 0  # False == 0 in Python
    locked = write._locked

    @contextmanager
    def swap_on_lock(board):
        with locked(board):
            assert board == source
            path.write_text(json.dumps(swapped), encoding="utf-8")
            yield

    with monkeypatch.context() as patch:
        patch.setattr(write, "_locked", swap_on_lock)
        refused = call(server, "rollback", error=True, **undo)
    assert refused["exit"] == 2 and refused["codes"] == ["INVALID_RECEIPT"]
    assert source.read_bytes() == applied != original
    _assert_clean(root)

    path.write_bytes(authorized)
    restored = call(server, "rollback", **undo)
    assert restored["exit"] == 0 and restored["data"]["status"] == "RESTORED"
    assert source.read_bytes() == original
    _assert_clean(root)


@pytest.mark.parametrize("failure", ["conflict", "unsupported"])
def test_copy_failure_keeps_original_receipt_usable(project, tmp_path, monkeypatch, capsys, failure):
    root, source = project
    original = source.read_bytes()
    out = tmp_path / "copies" / "result.json"
    link = os.link

    def publish(tmp, dest):
        assert tmp.parent == out.parent and dest == out
        proof = receipt.read_receipt(tmp)
        assert proof.receipt_path.read_bytes() == tmp.read_bytes()
        if failure == "unsupported":
            raise NotImplementedError
        with out.open("xb") as other:
            other.write(b"concurrent owner")
        link(tmp, dest)

    monkeypatch.setattr(os, "link", publish)
    code = cli.main(["fix", str(root), "--apply", "--receipt", str(out)])
    result = json.loads(capsys.readouterr().out)
    assert code == result["exit"] == 2 and result["codes"] == ["RECEIPT_COPY_FAILED"]
    assert result["status"] == "APPLIED" and source.read_bytes() != original
    if failure == "conflict":
        assert out.read_bytes() == b"concurrent owner"
    else:
        assert not out.exists() and "hard link" in result["message"]
    _assert_clean(tmp_path)

    saved = Path(result["receipt"])
    assert saved == receipt.read_receipt(saved).receipt_path
    assert cli.main(["rollback", str(root), "--receipt", str(saved)]) == 0
    assert source.read_bytes() == original
    _assert_clean(tmp_path)
