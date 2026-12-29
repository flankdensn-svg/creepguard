"""Offline benchmark summary. Run with Python 3.11+ and CreepGuard's normal runtime."""

import io
import json
import runpy
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))
try:
    from creepguard import cli
finally:
    sys.path.pop(0)


def verify_archives():
    folder = ROOT / "real_projects"
    manifest = json.loads((folder / "MANIFEST.json").read_bytes())
    fetch = runpy.run_path(str(folder / "fetch_real.py"))["main"]
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
        code = fetch(["--verify-only"])
    lines, errors = out.getvalue().splitlines(), err.getvalue().splitlines()
    rows = []
    for item in manifest["projects"]:
        name = item["filename"]
        expected = f"OK {name} {item['size_bytes']} bytes sha256={item['sha256']}"
        integrity = "PASS" if expected in lines else "FAIL"
        if f"ERROR {name}: missing from cache" in errors:
            integrity = "UNMEASURED"
        rows.append(dict(filename=name, format=item["format"], role=item["role"], integrity=integrity))
    return dict(evidence_kind=manifest["evidence_kind"], projects=rows,
                verify_only_exit=code, errors=errors,
                goal4_real_isolated_eprj3_count=manifest["goal4_real_isolated_eprj3_count"],
                required=manifest["required"])


def invoke(*args):
    """Use the same JSON commands as the end-to-end suite, without spawning shells."""
    with redirect_stdout(io.StringIO()) as output:
        code = cli.main(list(map(str, args)))
    result = json.loads(output.getvalue())
    if code != result["exit"]:
        raise ValueError(f"{args[0]} exit disagrees with JSON")
    return result


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def synthetic_case(name, expected_refusal):
    row = dict(name=name, evidence_kind="SYNTHETIC(E1/E2)", matched=False)
    with TemporaryDirectory(prefix="creepguard-") as tmp:
        work = Path(tmp)
        root = shutil.copytree(ROOT / "synthetic" / name, work / name)
        marker = root / f"{name}.eprj3"
        original = snapshot(root)
        meta = json.loads((root / "BENCHMARK_META.json").read_bytes())
        before = invoke("inspect", marker)
        row.update(inspect=before["geometry"], pairs=len(before.get("findings", [])),
                   inspect_codes=before["codes"])
        if (before["exit"] != 1 or before.get("board_sha256") != meta["board_sha256"]
                or before.get("board_uuid") != meta["board_uuid"]
                or meta["counts_toward_goal4_real_isolated_eprj3"] is not False):
            row["error"] = "unexpected input or initial inspection"
            return row
        if not expected_refusal:
            dry = invoke("fix", marker, "--dry-run")
            row["dry_run"] = dry["status"]
            if dry["exit"] or dry["status"] != "PLANNED" or snapshot(root) != original:
                row["error"] = "unexpected dry run"
                return row
            row["slot_count"] = len(dry["diff"]["slots"])
            row["alternatives"] = len(dry["diff"]["alternatives"])
        fix = invoke("fix", marker, "--apply", "--out-dir", work / "backup")
        row.update(fix=fix["status"], codes=fix["codes"])
        if expected_refusal:
            row["matched"] = (fix["exit"] == 1 and fix["status"] == "REFUSED"
                              and expected_refusal in fix["codes"])
        elif fix["exit"] == 0 and fix["status"] == "APPLIED":
            receipt = fix["receipt"]
            check = invoke("verify", marker, "--receipt", receipt)
            report = invoke("report", marker, "--receipt", receipt, "--out", work / "report.html")
            restored = invoke("rollback", marker, "--receipt", receipt)
            row.update(verify=check["geometry"], report_rows=report.get("rows"),
                       rollback=restored["status"])
            row["matched"] = (fix["planId"] == dry["planId"] and row["slot_count"] == 1
                              and check["exit"] == report["exit"] == restored["exit"] == 0
                              and row["verify"] == "PASS" and row["report_rows"] == 37
                              and row["rollback"] == "RESTORED")
        row["unchanged"] = snapshot(root) == original
        row["matched"] = row["matched"] and row["unchanged"]
    return row


def summary():
    real = verify_archives()
    doctor = cli.doctor()
    native = doctor["checks"]["lceda-pro"]
    cases = []
    for name, refusal in (("relay_220v_control", None), ("acdc_flyback_psu", "CLEARANCE_FAIL"),
                          ("poe_bms_driver", "UNKNOWN_DOMAIN")):
        try:
            cases.append(synthetic_case(name, refusal))
        except (OSError, ValueError, KeyError) as exc:
            cases.append(dict(name=name, evidence_kind="SYNTHETIC(E1/E2)", matched=False,
                              error=str(exc)))
    # The archives are optional in a clean checkout, as in M7. Preserve the
    # fetch exit and missing evidence separately. A corrupt cache always fails.
    missing = sum(p["integrity"] == "UNMEASURED" for p in real["projects"])
    ok = (bool(real["projects"]) and real["verify_only_exit"] == int(missing > 0)
          and len(real["errors"]) == missing and all(p["integrity"] != "FAIL" for p in real["projects"])
          and all(row["matched"] for row in cases))
    probe = {k: doctor[k] for k in ("status", "exit", "codes")}
    return dict(exit=0 if ok else 1, real=real, synthetic=cases,
                goal4_real_isolated_eprj3_count=real["goal4_real_isolated_eprj3_count"],
                goal4_required=real["required"], native_cli_status=native["status"],
                native_cli_code=native["code"], doctor=probe)


def markdown(data):
    real = data["real"]
    print("# CreepGuard 离线验收总览\n")
    print(f"合格真实隔离 .eprj3（G4） **{data['goal4_real_isolated_eprj3_count']} / "
          f"{data['goal4_required']}**\n")
    print(f"原包离线校验 `fetch_real.py --verify-only` 退出码 {real['verify_only_exit']}\n")
    print("| 证据类型 | 原包 | 字节数与 SHA-256 |\n|---|---|---|")
    for item in real["projects"]:
        print(f"| {real['evidence_kind']} ({item['format']}, {item['role']}) "
              f"| {item['filename']} | {item['integrity']} |")
    for error in real["errors"]:
        print(f"\n{error}")
    print("\n| 合成 .eprj3 | 检查 | 修复 | 几何复验 | 回滚 | 符合预期 |\n|---|---|---|---|---|---|")
    for row in data["synthetic"]:
        steps = [row.get(k, "—") for k in ("inspect", "fix", "verify", "rollback")]
        if row.get("codes"):
            steps[1] += " / " + ", ".join(row["codes"])
        print(f"| {row['evidence_kind']} {row['name']} | {' | '.join(steps)} "
              f"| {'是' if row['matched'] else '否'} |")
    for row in data["synthetic"]:
        if "error" in row:
            print(f"\n{row['name']}  {row['error']}")
    print(f"\ndoctor {data['doctor']['status']}（退出码 {data['doctor']['exit']}）  "
          f"原生 CLI {data['native_cli_status']} / {data['native_cli_code']}。未运行实机 DRC。")


def main(argv=None):
    parser = cli.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)
    data = summary()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        markdown(data)
    return data["exit"]


if __name__ == "__main__":
    sys.exit(main())
