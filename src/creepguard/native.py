"""Read-only EasyEDA Pro probes and checkDetailed evidence.

An injected runner takes one argv list and returns a decoded CLI envelope
or a subprocess.CompletedProcess. No client installation is needed for stubs.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from . import __version__

CLI_NOT_INSTALLED = "CLI_NOT_INSTALLED"
_EXIT = {"FAIL": 1, "UNMEASURED": 2, "PASS": 0}


def find_lceda_pro() -> str | None:
    configured = os.environ.get("LCEDA_PRO_BIN")
    if configured and (found := shutil.which(configured)):
        return found
    names = ("lceda-pro", "easyeda-pro")
    for name in names:
        if found := shutil.which(name):
            return found
    if os.name == "nt":
        roots = [Path(os.environ[key]) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
                 if os.environ.get(key)]
        for root in roots:
            for base in (root, root / "Programs"):
                for name in names:
                    exe = base / name / (name + ".exe")
                    if exe.is_file():
                        return str(exe)
    return None


def _unmeasured(code: str) -> dict:
    return {"status": "UNMEASURED", "code": code}


def _command(args: list[str], runner) -> dict:
    exe = find_lceda_pro() if runner is None else "lceda-pro"
    if not exe:
        return _unmeasured(CLI_NOT_INSTALLED)
    argv = [exe, *args]
    try:
        result = (runner(argv) if runner is not None else
                  subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=30, check=False))
        if isinstance(result, subprocess.CompletedProcess):
            if result.returncode:
                return _unmeasured("CLI_EXIT_ERROR")
            result = result.stdout
        if isinstance(result, (str, bytes)):
            result = json.loads(result)
    except FileNotFoundError:
        return _unmeasured(CLI_NOT_INSTALLED)
    except (OSError, subprocess.SubprocessError, ValueError):
        return _unmeasured("CLI_ERROR")
    if not isinstance(result, dict) or result.get("ok") is not True:
        return _unmeasured("CLI_COMMAND_FAILED")
    value = result.get("value")
    if not isinstance(value, dict) or value.get("ok") is not True:
        return _unmeasured("CLI_BUSINESS_FAILED")
    return {"status": "PASS", "code": "OK", "value": value, "command": argv}


def probe_doctor(runner=None) -> dict:
    return _command(["doctor"], runner)


def _fingerprint(item: dict) -> tuple:
    pos = item.get("pos_mil", item.get("position", item.get("pos", ())))
    if isinstance(pos, dict):
        pos = (pos.get("x"), pos.get("y"))
    layers = item.get("layers", item.get("layerIds", item.get("layer_ids", ())))
    objects = item.get("objects", [item[k] for k in ("obj1", "obj2") if k in item])

    def canonical(values):
        return tuple(sorted(json.dumps(v, sort_keys=True) for v in values))

    rule = item.get("rule_name", item.get("ruleName"))
    error = item.get("error_type", item.get("errorType"))
    if rule is None and error is None:
        raise ValueError("unidentified DRC violation")
    return rule, error, canonical(layers), canonical(objects), tuple(pos)


def _spacing(item: dict) -> float | None:
    for key in ("clearance", "clearance_mil", "distance_mil", "distance", "actualDistance",
                "actual_mil", "actual", "spacing_mil", "spacing"):
        if key in item:
            value = item[key]
            if type(value) in (int, float) and math.isfinite(value):
                return value
            raise ValueError("invalid spacing")
    return None


def _items(data) -> tuple[list, bool]:
    if isinstance(data, dict):
        rows = data.get("violations", data.get("items"))
        failed = data.get("failedItems", 0)
        count = data.get("totalCount", len(rows) if isinstance(rows, list) else None)
        complete = (type(failed) is int and failed == 0 and isinstance(rows, list)
                    and data.get("state", "passed") in ("passed", "failed")
                    and type(count) is int and count == len(rows))
        return (rows if isinstance(rows, list) else []), complete
    return list(data), True


def diff_drc_violations(before_items, after_items) -> dict:
    """Accept two flat item lists or two full IPCB_DrcResult objects.

    Match equal measurements within each fingerprint before pairing residual
    distances in sorted order. Keep actual rows and their multiplicities.
    """
    old, complete_old = _items(before_items)
    new, complete_new = _items(after_items)
    complete = complete_old and complete_new
    added, removed, worsened = [], [], []
    groups = defaultdict(lambda: (defaultdict(list), defaultdict(list)))
    for side, rows in enumerate((old, new)):
        for row in rows:
            try:
                groups[_fingerprint(row)][side][_spacing(row)].append(row)
            except (TypeError, ValueError, AttributeError):
                complete = False
    for left, right in groups.values():
        for distance in left.keys() & right.keys():
            n = min(len(left[distance]), len(right[distance]))
            del left[distance][:n]
            del right[distance][:n]

        def residual(group):
            return [(d, row) for d in sorted(group, key=lambda d: math.inf if d is None else d)
                    for row in group[d]]

        previous, current = residual(left), residual(right)
        for (a, before), (b, after) in zip(previous, current):
            if a is None or b is None:
                complete = False
            elif b < a:
                worsened.append({"before": before, "after": after})
        added.extend(row for _, row in current[len(previous):])
        removed.extend(row for _, row in previous[len(current):])
    regression = bool(added or worsened)
    return {"added": added, "removed": removed, "worsened": worsened,
            "complete": complete, "regression": regression,
            "status": "UNMEASURED" if not complete else "FAIL" if regression else "PASS"}


def _policy(geometry: str, native: str, reason: str) -> dict:
    if geometry not in _EXIT:
        raise ValueError("invalid geometry status")
    if reason == CLI_NOT_INSTALLED:
        status = "UNMEASURED"
    else:
        status = next(s for s in _EXIT if s in (geometry, native))
    return {"status": status, "exit_code": _EXIT[status], "geometry_status": geometry,
            "native_status": native, "reason": reason, "code": reason}


def verify_with_native_policy(geometry_status: str, *, require_native_drc: bool = False,
                              runner=None) -> dict:
    """Without a mandatory native check, only geometry affects the exit status."""
    if not require_native_drc:
        return _policy(geometry_status, "NOT_REQUESTED", "")
    doctor = probe_doctor(runner)
    if doctor["status"] != "PASS":
        return _policy(geometry_status, "UNMEASURED", doctor["code"])
    # Read the active PCB without creating, saving or closing any session.
    code = "return {ok:true,drc:await eda.pcb_Drc.checkDetailed()};"
    result = _command(["invoke", "--code", code], runner)
    if result["status"] != "PASS":
        return _policy(geometry_status, "UNMEASURED", result["code"])
    report = result["value"].get("drc")
    if not isinstance(report, dict) or "failedItems" not in report or not _items(report)[1]:
        return _policy(geometry_status, "UNMEASURED", "DRC_INCOMPLETE")
    rows, _ = _items(report)
    if report.get("state") == "failed" or rows:
        return _policy(geometry_status, "FAIL", "DRC_FAIL")
    if report.get("state") != "passed" or report.get("totalCount") != 0:
        return _policy(geometry_status, "UNMEASURED", "DRC_INCOMPLETE")
    return _policy(geometry_status, "PASS", "")


def native_compare_contract(geometry_status: str = "UNMEASURED", *, board_uuid: str = "",
                            conductor_pairs=(), before_sha256: str = "", after_sha256: str = "",
                            geometry_rules=None, native_rules=None, before_distances=None,
                            after_distances=None, slots_retained=None, manufacturing_hashes=None,
                            manufacturing_slots_verified=None, before_items=None, after_items=None,
                            evidence_kind: str = "UNMEASURED", runner=None) -> dict:
    """Compose supplied same-board evidence. A probe alone cannot verify a board."""
    doctor = probe_doctor(runner)
    pairs = list(conductor_pairs)
    diff = (diff_drc_violations(before_items, after_items)
            if before_items is not None and after_items is not None else None)
    reasons = []
    status = "UNMEASURED"
    hashes = [before_sha256, after_sha256]
    if isinstance(manufacturing_hashes, dict):
        hashes.extend(manufacturing_hashes.values())
    valid_hashes = (len(hashes) > 2 and all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h)
                                            for h in hashes))
    if doctor["status"] != "PASS":
        reasons.append(doctor["code"])
    elif diff is None or not diff["complete"]:
        reasons.append("DRC_INCOMPLETE")
    elif diff["regression"] or slots_retained is False or manufacturing_slots_verified is False:
        status = "FAIL"
        if diff["regression"]:
            reasons.append("DRC_REGRESSION")
        if slots_retained is False:
            reasons.append("SLOT_NOT_RETAINED")
        if manufacturing_slots_verified is False:
            reasons.append("MANUFACTURING_SLOT_MISMATCH")
    elif not all((board_uuid, pairs, valid_hashes, geometry_rules, native_rules, before_distances,
                  after_distances, slots_retained is True, manufacturing_slots_verified is True,
                  evidence_kind, evidence_kind != "UNMEASURED")):
        reasons.append("NATIVE_EVIDENCE_INCOMPLETE")
    else:
        status = "PASS"
    policy = _policy(geometry_status, status, reasons[0] if reasons else "")
    return {**policy, "versions": {"creepguard": __version__, "cli": doctor.get("value", {}).get("version")},
            "board_uuid": board_uuid, "conductor_pairs": pairs, "before_sha256": before_sha256,
            "after_sha256": after_sha256, "rules": {"geometry": geometry_rules, "native": native_rules},
            "distances": {"before": before_distances, "after": after_distances},
            "slots_retained": slots_retained, "manufacturing_hashes": manufacturing_hashes,
            "manufacturing_slots_verified": manufacturing_slots_verified, "drc": diff,
            "refusal_codes": reasons, "evidence_kind": evidence_kind, "cli": doctor}
