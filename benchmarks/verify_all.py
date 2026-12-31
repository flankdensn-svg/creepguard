"""Offline benchmark summary. Run with Python 3.11+ and CreepGuard's normal runtime."""

import io
import json
import re
import runpy
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))
try:
    from creepguard import cli, reader
    from creepguard.domain import UNDERBODY_FORBIDDEN, UNDERBODY_VERIFIED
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


def _locate_projects(directory, entries):
    """Prefer the conversion tree over historical run copies; always verify the PCB UUID."""
    directory = Path(directory).resolve()
    if (directory / "converted_eprj3").is_dir():
        directory /= "converted_eprj3"
    found = {e["board_uuid"]: [] for e in entries}
    for marker in sorted(directory.rglob("*.eprj3")):
        if not marker.is_file() or not marker.resolve().is_relative_to(directory):
            continue
        try:
            project = reader.load_project(marker)
        except (OSError, ValueError):
            continue
        for uuid in found:
            doc = project.documents.get(uuid)
            if doc and doc.doc_type == "PCB":
                found[uuid].append(marker)
    for entry in entries:
        matches = found[entry["board_uuid"]]
        exact = [p for p in matches if p.name == entry["converted_project"]]
        candidates = exact or matches
        yield entry, candidates[0] if len(candidates) == 1 else None


def _xds_profile(full):
    # Regression inputs only, never install this profile in an external project.
    a, b = (("domain:host", "domain:isolated") if full else ("net:EXT_3V3", "net:XDS_VCC"))
    return f"""[standard]
pollution_degree = "PD2"
[fab]
slot_width_tol_mm = 0.2
[domains.host]
category = "SELV"
nets = ["5V", "GND", "XDS_VCC", "TYPEC", "VBUS", "VDDC", "DN_IN", "DP_IN"]
patterns = ["XDS_*", "USB_*", "LED*", "I_*", "@*", "$1N*"]
[domains.isolated]
category = "SELV"
nets = ["AGND", "A5V", "EXT_3V3", "RESET_OUT", "TXD", "RXD", "TDI", "TDO_SWO",
        "TMS_SWDIO", "TCK_SWDCLK"]
[[pairs]]
a = "{a}"
b = "{b}"
insulation = "BASIC"
rms_v = 60
required_creepage_mm = 8.0
required_clearance_mm = 4.0
basis = "XDS110 regression profile U42 U43 U45 / software geometry only"
spec_confirmed = true
"""


def _case_a(marker, uuid, work):
    a = cli.assess(marker, board=uuid)
    missing = a.barrier_scope["uncovered_edges"]
    partial = ("PARTIAL_BARRIER_SCOPE" in a.codes and any(
        e["component_ref"] == "U45" and ["5V", "AGND"] in e["uncovered_pairs"] for e in missing))
    row = dict(matched=False, inspect=a.geometry, partial_barrier_scope=partial,
               underbody_policy=a.underbody_policy)
    plan = a.plan()
    row["plan"] = plan.status if plan else "REFUSED"
    if not plan or not plan.writable():
        row["codes"] = list(plan.refusal_codes) if plan else a.blocks
        return row
    before = snapshot(marker.parent)
    receipt, applied = cli.apply(a, plan, out_dir=work / "backup")
    row.update(apply=applied["status"], slots=len(plan.slots))
    try:
        check = invoke("verify", marker, "--receipt", receipt.receipt_path)
        page = work / "report.html"
        report = invoke("report", marker, "--receipt", receipt.receipt_path, "--out", page)
        row.update(verify=check["geometry"], report_rows=report.get("rows"))
        current = check.get("diff", {}).get("after", [])
        for f, g in zip(a.findings, current, strict=True):
            if (f["layer"] == g["layer"] == 1 and f["air"] == g["air"]
                    and set(f["air"]["pair"]) == {"EXT_3V3", "XDS_VCC"}):
                row.update(before_um=[f["creep"]["L"], f["creep"]["U"]],
                           nominal_um=[g["creep"]["L"], g["creep"]["U"]],
                           worst_um=[g["worst"]["L"], g["worst"]["U"]])
        match = re.search(r'<script id="summary-data" type="application/json">(.*?)</script>',
                          page.read_text(encoding="utf-8"), re.S)
        meta = json.loads(match[1]) if match else {}
        ok = (a.geometry == "FAIL" and partial and row["slots"] == 1
              and all(a.underbody_policy.get(ref) == UNDERBODY_VERIFIED for ref in ("U42", "U43"))
              and a.underbody_policy.get("U45") == UNDERBODY_FORBIDDEN
              and applied["status"] == "APPLIED" and check["exit"] == report["exit"] == 0
              and row["verify"] == "PASS" and row["report_rows"] == 37
              and row.get("before_um") == [6382, 6383] and row.get("nominal_um") == [8312, 8319]
              and row.get("worst_um") == [8174, 8180]
              and "PARTIAL_BARRIER_SCOPE" in meta.get("codes", [])
              and meta.get("evidence") == "REAL_OPENSOURCE" and meta.get("hash") == receipt.after_sha256)
    finally:
        restored = invoke("rollback", marker, "--receipt", receipt.receipt_path)
        row.update(rollback=restored["status"], byte_exact=snapshot(marker.parent) == before)
    row["matched"] = ok and row["rollback"] == "RESTORED" and row["byte_exact"]
    return row


def _case_b(marker, uuid):
    before = snapshot(marker.parent)
    a = cli.assess(marker, board=uuid)
    refusal = cli.preview(a, a.plan())
    gaps = [loc for item in refusal["remediation"] if item["code"] == "CLEARANCE_FAIL"
            for loc in item["locations"] if {loc["net_a"], loc["net_b"]} == {"5V", "AGND"}]
    gap = min((loc["lower_mm"] for loc in gaps), default=None)
    missing = [e["component_ref"] for e in a.barrier_scope["uncovered_edges"]]
    unchanged = before == snapshot(marker.parent)
    ok = (refusal["exit"] == 1 and refusal["status"] == "REFUSED"
          and "CLEARANCE_FAIL" in refusal["codes"] and gap is not None and round(gap, 3) == 0.940
          and not missing and "PARTIAL_BARRIER_SCOPE" not in a.codes and unchanged)
    return dict(matched=ok, fix=refusal["status"], codes=refusal["codes"], pairs=len(a.targets),
                clearance_mm=gap, uncovered_edges=missing, unchanged=unchanged)


def _verify_xds(marker, uuid, directory):
    # Only copy the reader's source set, never run artifacts, symlinks or arbitrary subtrees.
    temp = Path(gettempdir()).resolve()
    if temp.is_relative_to(ROOT.parent) or temp.is_relative_to(directory.resolve()):
        raise ValueError("temporary directory must be outside both the MIT repo and external inputs")
    with TemporaryDirectory(prefix="creepguard-xds-", dir=temp) as tmp:
        work = Path(tmp)
        root = work / "project"
        for name, content in reader._local_sources(marker.parent).items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        copy = root / marker.name
        config = root / "creepguard.toml"
        config.write_text(_xds_profile(False), encoding="utf-8")
        case_a = _case_a(copy, uuid, work)
        if case_a.get("byte_exact", True) is False:
            return dict(matched=False, case_a=case_a, error="rollback mismatch")
        config.write_text(_xds_profile(True), encoding="utf-8")
        case_b = _case_b(copy, uuid)
        return dict(matched=case_a["matched"] and case_b["matched"], case_a=case_a, case_b=case_b)


def _verify_refusal(marker, uuid, expected):
    result = invoke("fix", marker, "--board", uuid, "--dry-run")
    actionable = {item["code"]: item["locations"] for item in result.get("remediation", [])
                  if item["steps"] and item["locations"] and item["recheck_cmd"]}
    ok = (result["status"] == "REFUSED" and expected <= set(result["codes"])
          and expected <= actionable.keys()
          and all({"source_id", "layer_id", "net_name", "bounds_mm"} <= loc.keys()
                  for loc in actionable["MISSING_POURED_CACHE"]))
    if "MISSING_OUTLINE" in expected:
        ok = ok and all(loc["segment_count"] and loc["open_endpoints"]
                        for loc in actionable["MISSING_OUTLINE"])
    return dict(matched=ok, fix=result["status"], codes=result["codes"],
                remediation={code: len(locations) for code, locations in actionable.items()})


def verify_external(directory):
    entries = cli._real_project_manifest()["goal4_real_isolated_eprj3"]
    rows = []
    for entry, marker in _locate_projects(directory, entries):
        name, uuid = entry["converted_project"], entry["board_uuid"]
        row = dict(name=name, board_uuid=uuid, matched=False)
        rows.append(row)
        if marker is None:
            row["error"] = "missing or ambiguous project for board_uuid"
            continue
        try:
            original = reader.load_project(marker).sha256
            if name.startswith("XDS110"):
                row.update(_verify_xds(marker, uuid, directory))
            else:
                expected = {"MISSING_POURED_CACHE"}
                if name.startswith("辅助电源"):
                    expected.add("MISSING_OUTLINE")
                row.update(_verify_refusal(marker, uuid, expected))
            row["unchanged"] = reader.load_project(marker).sha256 == original
            row["matched"] = row["matched"] and row["unchanged"]
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            row.update(matched=False, error=str(exc))
    return rows


def summary(real_eprj3_dir=None):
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
    local, rows = "EXTERNAL_NOT_PROVIDED", []
    if real_eprj3_dir is not None:
        rows = verify_external(real_eprj3_dir)
        passed = len(rows) == real["required"] and all(row["matched"] for row in rows)
        local = "PASS" if passed else "FAIL"
        ok = ok and passed
    return dict(exit=0 if ok else 1, real=real, synthetic=cases,
                goal4_local_verification=local, goal4_local_cases=rows,
                goal4_real_isolated_eprj3_count=real["goal4_real_isolated_eprj3_count"],
                goal4_required=real["required"], native_cli_status=native["status"],
                native_cli_code=native["code"], doctor=probe)


def markdown(data):
    real = data["real"]
    print("# CreepGuard 离线验收总览\n")
    print(f"外部 GPL-3.0 隔离工程实机记录（软件 E3） **{data['goal4_real_isolated_eprj3_count']} / "
          f"{data['goal4_required']}**\n")
    print(f"本次本地几何复验 **{data['goal4_local_verification']}**。"
          "提供外部目录时仅在临时副本写回 XDS110，其余工程只读。\n")
    print('复验命令 `python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>"`\n')
    for case in data["goal4_local_cases"]:
        print(f"- {case['name']}  {'符合预期' if case['matched'] else '未通过'}  "
              f"{case.get('error', '')} {', '.join(case.get('codes', []))}")
        if "case_a" in case:
            a, b = case["case_a"], case.get("case_b", {})
            print(f"  - Case A  {a.get('plan')} → {a.get('apply')} → {a.get('verify')}，"
                  f"报告 {a.get('report_rows')} 档，回滚 {a.get('rollback')}，"
                  f"逐字节一致 {a.get('byte_exact')}，局部范围警示 {a.get('partial_barrier_scope')}")
            if "before_um" in a:
                print(f"    L1 沿面 {a['before_um']} → 名义 {a['nominal_um']} / 最坏 {a['worst_um']} µm")
            if b:
                print(f"  - Case B  {b['fix']} {' / '.join(b['codes'])}，"
                      f"5V ↔ AGND 空气间隙 {b['clearance_mm']} mm")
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
    parser.add_argument("--real-eprj3-dir", type=Path, help="外部已转存的 GPL-3.0 工程目录（只读）")
    args = parser.parse_args(argv)
    data = summary(args.real_eprj3_dir)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        markdown(data)
    return data["exit"]


if __name__ == "__main__":
    sys.exit(main())
