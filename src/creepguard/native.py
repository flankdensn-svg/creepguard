"""EasyEDA Pro probes, checkDetailed evidence and copy-only pour rebuilding.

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
from collections import Counter, defaultdict
from pathlib import Path

from . import __version__, units

CLI_NOT_INSTALLED = "CLI_NOT_INSTALLED"
_EXIT = {"FAIL": 1, "UNMEASURED": 2, "PASS": 0}
# A failed binding invalidates the requested verification, independently of
# any local violations retained in geometry_status.
UNBOUND_NATIVE = frozenset({
    CLI_NOT_INSTALLED, "BOARD_IDENTITY_MISSING", "BOARD_IDENTITY_MISMATCH",
    "PROJECT_IDENTITY_MISMATCH", "SESSION_MISMATCH", "DOC_SYNC_UNCONFIRMED",
})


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
    # session list returns an array. Desktop doctor reports connected, whereas
    # invoke must always carry an explicit business-level success flag.
    if args == ["session", "list"]:
        valid = isinstance(value, list)
    elif args == ["doctor"] and isinstance(value, dict) and "connected" in value:
        if value["connected"] is not True:
            return _unmeasured("CLI_NOT_RUNNING")
        valid = value.get("ok", True) is True
    else:
        valid = isinstance(value, dict) and value.get("ok") is True
    if not valid:
        return _unmeasured("CLI_BUSINESS_FAILED")
    return {"status": "PASS", "code": "OK", "value": value, "command": argv}


def _fv_payload(data: dict) -> dict | None:
    if not isinstance(data, dict):
        return None
    inner = data.get("value") if "summary" not in data and isinstance(data.get("value"), dict) else data
    summary = inner.get("summary")
    if not isinstance(summary, dict) or type(summary.get("error")) is not int or summary["error"] < 0:
        return None
    return inner


def _fv_key(problem: dict) -> tuple:
    return (
        problem.get("code"),
        problem.get("severity"),
        problem.get("type"),
        problem.get("id"),
        problem.get("field"),
        problem.get("message"),
    )


def diff_format_validate(before: dict, after: dict) -> dict:
    """Compare two ``lceda-pro format validate`` results for newly added errors.

    Legacy V2-to-V4 imports often carry pre-existing schema errors; track the
    delta and multiset additions so newly introduced write-back defects stand out.
    """
    b = _fv_payload(before)
    a = _fv_payload(after)
    if b is None or a is None:
        return {"before_errors": None, "after_errors": None, "added_errors": [],
                "delta_errors": None, "regression": False, "complete": False}
    before_errors = b["summary"]["error"]
    after_errors = a["summary"]["error"]
    b_probs = b.get("problems")
    a_probs = a.get("problems")
    added_errors: list[dict] = []
    if isinstance(b_probs, list) and isinstance(a_probs, list):
        remaining = Counter(_fv_key(p) for p in b_probs if isinstance(p, dict) and p.get("severity") == "error")
        for p in a_probs:
            if not isinstance(p, dict) or p.get("severity") != "error":
                continue
            k = _fv_key(p)
            if remaining[k] > 0:
                remaining[k] -= 1
            else:
                added_errors.append(p)
    delta = after_errors - before_errors
    regression = delta > 0 or bool(added_errors)
    return {"before_errors": before_errors, "after_errors": after_errors,
            "added_errors": added_errors, "delta_errors": delta,
            "regression": regression, "complete": True}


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
    # Real JLCEDA Pro V4.1.148 checkDetailed() puts actual gap in minDistance
    # and the rule threshold in clearance; always read measured keys first.
    for key in ("minDistance", "actualDistance", "actual_mil", "actual", "distance_mil",
                "distance", "spacing_mil", "spacing", "clearance_mil", "clearance"):
        if key in item:
            value = item[key]
            if type(value) in (int, float) and math.isfinite(value):
                return value
            raise ValueError("invalid spacing")
    return None


def _items(data) -> tuple[list, bool]:
    if isinstance(data, dict):
        rows = data.get("violations", data.get("items"))
        if not isinstance(rows, list):
            return [], False
        if "violations" in data and "items" in data:
            # Python list equality alone treats a JSON boolean as 0 or 1.
            try:
                if (not isinstance(data["items"], list)
                        or json.dumps(data["items"], sort_keys=True, allow_nan=False)
                        != json.dumps(rows, sort_keys=True, allow_nan=False)):
                    return [], False
            except (TypeError, ValueError, OverflowError):
                return [], False
        failed = data.get("failedItems")
        count = data.get("totalCount")
        complete = (type(failed) is int and failed == 0
                    and data.get("state") in ("passed", "failed")
                    and type(count) is int and count == len(rows))
    elif isinstance(data, (list, tuple)):
        rows, complete = data, True
    else:
        return [], False
    items = [row for row in rows if isinstance(row, dict)]
    return items, complete and len(items) == len(rows)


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
            except (TypeError, ValueError, OverflowError, AttributeError):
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
    if reason in UNBOUND_NATIVE:
        status = "UNMEASURED"
    else:
        status = next(s for s in _EXIT if s in (geometry, native))
    return {"status": status, "exit_code": _EXIT[status], "geometry_status": geometry,
            "native_status": native, "reason": reason, "code": reason}


# IDMT_ProjectItem has a UUID, not a filesystem path. The desktop session
# registry supplies the path and waitForReady(path) checks the focused project.
# Never open, switch or close a document. Only the rebuild operation saves.
_BIND_PCB_JS = """
const {session, targetBoardUuid} = __CLI__.args;
const sessionId = session?.sessionId ?? null;
const projectPath = session?.path ?? null;
const out = {ok:true, sessionId, projectPath, boardUuid:null, docSynced:false};
let projectUuid, tabId;
async function onTarget() {
    const project = await eda.dmt_Project.getCurrentProjectInfo();
    const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    out.boardUuid = doc?.documentType === 3 ? doc.uuid : null;
    if (!project?.uuid || (projectUuid && project.uuid !== projectUuid) ||
        (doc && doc.parentProjectUuid !== project.uuid)) {
        out.projectPath = null;
        return false;
    }
    if (out.boardUuid !== targetBoardUuid || !doc.tabId ||
        (tabId && doc.tabId !== tabId)) return false;
    projectUuid = project.uuid;
    tabId = doc.tabId;
    return true;
}
async function readyOnTarget() {
    if (!sessionId || !projectPath || !await onTarget()) return false;
    try {
        if (await eda.dmt_Project.waitForReady(projectPath, 5000) !== true) return false;
        if (await eda.dmt_EditorControl.waitForDocumentReady(tabId, 10000) !== true) return false;
    } catch {
        return false;
    }
    return onTarget();
}
if (!await readyOnTarget()) return out;
"""

_VERIFY_JS = _BIND_PCB_JS + """
const drc = await eda.pcb_Drc.checkDetailed();
if (!await onTarget()) return out;
return {...out, docSynced:true, drc};
"""

_REBUILD_JS = _BIND_PCB_JS + """
const unavailable = {...out, docSynced:true, code:"REBUILD_API_UNAVAILABLE"};
try {
    if (typeof eda.pcb_PrimitivePour?.rebuildAllCopperRegions !== "function") return unavailable;
    if (typeof eda.pcb_Document?.save !== "function") return {...out, docSynced:true, code:"SAVE_FAILED"};
    const rebuilt = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
    if (!Array.isArray(rebuilt)) return unavailable;
    out.rebuiltCount = rebuilt.length;
} catch {
    return unavailable;
}
// Rebuilding can take time. Recheck the copy path, project and tab before saving.
if (!await readyOnTarget()) return out;
try {
    out.saved = await eda.pcb_Document.save();
} catch {
    return {...out, docSynced:true, code:"SAVE_FAILED"};
}
if (!await onTarget()) return out;
return {...out, docSynced:true};
"""


def _present(value):
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def _project_key(path):
    # Compare complete paths using the local platform's case and separator rules.
    return os.path.normcase(os.path.abspath(path)) if _present(path) else None


def _pcb_identity(project_path, board_uuid, session_id):
    path = os.fspath(project_path) if isinstance(project_path, os.PathLike) else project_path
    return dict(expected_project_path=path, expected_board_uuid=board_uuid,
                session_id=session_id, expected_session_id=session_id, actual_session_id=None,
                actual_project_path=None, actual_board_uuid=None, doc_synced=False)


def _invoke_pcb(identity, runner, *, rebuild=False):
    """Bind the desktop session before invoke and validate the observed identity afterwards."""
    session_id = identity["expected_session_id"]
    path = identity["expected_project_path"]
    expected_board_uuid = identity["expected_board_uuid"]
    doctor = probe_doctor(runner)
    if doctor["code"] == CLI_NOT_INSTALLED:
        return doctor
    if not all(map(_present, (session_id, path, expected_board_uuid))):
        return _unmeasured("BOARD_IDENTITY_MISSING")
    if doctor["status"] != "PASS":
        return doctor
    if rebuild:
        version = re.match(r"[vV]?(\d+)\.(\d+)\.(\d+)", str(doctor["value"].get("version")))
        if version and tuple(map(int, version.groups())) < (4, 1, 103):
            return _unmeasured("REBUILD_API_UNAVAILABLE")

    args = {"targetBoardUuid": expected_board_uuid}
    # A supplied runner provides the whole invoke envelope. For the desktop
    # transport obtain observed IDs from session list, never echo caller input.
    if runner is None:
        listing = _command(["session", "list"], None)
        if listing["status"] != "PASS":
            return listing
        matches = [s for s in listing["value"] if isinstance(s, dict)
                   and s.get("sessionId") == session_id and s.get("status") == "alive"]
        if len(matches) != 1:
            return _unmeasured("SESSION_MISMATCH")
        active = matches[0]
        identity.update(actual_session_id=active["sessionId"], actual_project_path=active.get("path"))
        if _project_key(active.get("path")) != _project_key(path):
            return _unmeasured("PROJECT_IDENTITY_MISMATCH")
        args["session"] = {"sessionId": active["sessionId"], "path": active["path"]}
    result = _command(["invoke", "--session", session_id, "--args", json.dumps(args),
                       "--code", _REBUILD_JS if rebuild else _VERIFY_JS], runner)
    if result["status"] != "PASS":
        return result
    value = result["value"]
    identity.update(actual_session_id=value.get("sessionId"), actual_project_path=value.get("projectPath"),
                    actual_board_uuid=value.get("boardUuid"), doc_synced=value.get("docSynced") is True)
    if value.get("sessionId") != session_id:
        return _unmeasured("SESSION_MISMATCH")
    if _project_key(value.get("projectPath")) != _project_key(path):
        return _unmeasured("PROJECT_IDENTITY_MISMATCH")
    if not _present(value.get("boardUuid")):
        return _unmeasured("BOARD_IDENTITY_MISSING")
    if value["boardUuid"] != expected_board_uuid:
        return _unmeasured("BOARD_IDENTITY_MISMATCH")
    if value.get("docSynced") is not True:
        return _unmeasured("DOC_SYNC_UNCONFIRMED")
    return result


def rebuild_pours_live(project_path, *, board_uuid: str, session_id: str, runner=None) -> dict:
    """Rebuild and request a save on an already open copy. The caller verifies disk bytes."""
    identity = _pcb_identity(project_path, board_uuid, session_id)
    invoked = _invoke_pcb(identity, runner, rebuild=True)
    value = invoked.get("value", {})
    count, saved = value.get("rebuiltCount"), value.get("saved")
    count = count if type(count) is int and count >= 0 else None
    saved = saved if type(saved) is bool else None
    code = value.get("code") or invoked["code"]
    if code == "OK" and count is None:
        code = "REBUILD_API_UNAVAILABLE"
    if code == "OK" and saved is not True:
        code = "SAVE_FAILED"
    return dict(status="PASS" if code == "OK" else "UNMEASURED", code=code,
                rebuilt_count=count, saved=saved, identity=identity)


def verify_with_native_policy(geometry_status: str, *, require_native_drc: bool = False,
                              runner=None, expected_project_path: str | Path | None = None,
                              expected_board_uuid: str | None = None, session_id: str | None = None) -> dict:
    """Accept live DRC evidence only for the requested session, project and synced PCB."""
    identity = _pcb_identity(expected_project_path, expected_board_uuid, session_id)

    def verdict(reason, state="UNMEASURED"):
        return {**_policy(geometry_status, state, reason), "identity": identity}

    if not require_native_drc:
        return verdict("", "NOT_REQUESTED")
    invoked = _invoke_pcb(identity, runner)
    if invoked["status"] != "PASS":
        return verdict(invoked["code"])

    report = invoked["value"].get("drc")
    rows, complete = _items(report)
    if not isinstance(report, dict) or not complete:
        return verdict("DRC_INCOMPLETE")
    try:
        for row in rows:
            _spacing(row)
    except (ValueError, OverflowError):
        return verdict("DRC_INCOMPLETE")
    if report.get("state") == "failed" or rows:
        return {**verdict("DRC_FAIL", "FAIL"), "drc": report}
    return {**verdict("", "PASS"), "drc": report}


def _pair_key(pair) -> tuple[str, str] | None:
    if isinstance(pair, dict):
        if "pair" in pair and ("a" in pair or "b" in pair):
            if _pair_key(pair["pair"]) != _pair_key((pair.get("a"), pair.get("b"))):
                return None
        pair = pair.get("pair", (pair.get("a"), pair.get("b")))
    if isinstance(pair, str):
        pair = re.split(r"->|::", pair)
    if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(map(_present, pair)):
        return None
    a, b = sorted(name.strip() for name in pair)
    return (a, b) if a != b else None


def _same_mm(a: float, b: float) -> bool:
    # Absolute tolerance only, including the boundary at exactly 1e-6 mm.
    return max(a, b) <= min(a, b) + 1e-6


def _creepage_mm(row) -> float | None:
    """Reject conflicting aliases rather than letting a display value hide a raw rule."""
    if not isinstance(row, dict):
        row = {"value_mm": row}
    values = []
    try:
        for context in (row, row.get("ruleContext")):
            if isinstance(context, dict):
                values.extend(units.rule_mm(context[k]) for k in ("creepage_raw", "creepageDistance")
                              if k in context)
        values.extend(row[k] for k in ("creepage_mm", "required_creepage_mm", "value_mm") if k in row)
        creep = row.get("creepage")
        if isinstance(creep, dict) and "required_mm" in creep:
            if creep.get("state", "RESOLVED") != "RESOLVED" or creep.get("usable", True) is not True:
                return None
            values.append(creep["required_mm"])
        if not values or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
                             for v in values):
            return None
    except (ValueError, OverflowError):
        return None
    return float(values[0]) if _same_mm(min(values), max(values)) else None


def _index_pair_rules(rules, geometry_pairs=()):
    """Only the CLI's ordered geometry traces may inherit the target pair by position."""
    if isinstance(rules, dict) and rules.keys() & {"pair", "a", "b"}:
        rules = [rules]
    keyed = isinstance(rules, dict)
    if keyed:
        entries = rules.items()
    elif isinstance(rules, (list, tuple)):
        entries = enumerate(rules)
    else:
        return {}
    indexed = {}
    for key, row in entries:
        pair = _pair_key(key) if keyed else None
        value = _creepage_mm(row)
        if isinstance(row, dict) and row.keys() & {"pair", "a", "b"}:
            declared = _pair_key(row)
            if pair is not None and pair != declared:
                value = None
            else:
                pair = declared
        elif (not keyed and len(rules) == len(geometry_pairs) and isinstance(row, dict)
              and isinstance(row.get("creepage"), dict) and "required_mm" in row["creepage"]):
            pair = geometry_pairs[key]
        if pair is None:
            continue
        # Repeated layers/states must agree. Never silently overwrite a bad threshold.
        if pair in indexed and indexed[pair] != value:
            value = None
        indexed[pair] = value
    return indexed


def _compare_pair_rules(conductor_pairs, geometry_rules, native_rules):
    pairs = [_pair_key(pair) for pair in conductor_pairs]
    geometry = _index_pair_rules(geometry_rules, pairs)
    native = _index_pair_rules(native_rules)
    diffs = []
    for pair in dict.fromkeys(pairs):
        g, n = geometry.get(pair), native.get(pair)
        if g is None or n is None:
            reason = "NATIVE_RULES_NOT_COMPARABLE"
        elif not _same_mm(g, n):
            reason = "RULE_MISMATCH"
        else:
            continue
        diffs.append({"pair": list(pair) if pair else None, "geometry_creepage_mm": g,
                      "native_creepage_mm": n, "reason": reason})
    return bool(pairs) and not diffs, diffs


def native_compare_contract(geometry_status: str = "UNMEASURED", *, board_uuid: str = "",
                            conductor_pairs=(), before_sha256: str = "", after_sha256: str = "",
                            geometry_rules=None, native_rules=None, before_distances=None,
                            after_distances=None, slots_retained=None, manufacturing_hashes=None,
                            manufacturing_slots_verified=None, before_items=None, after_items=None,
                            evidence_kind: str = "UNMEASURED", runner=None) -> dict:
    """Compose supplied same-board evidence. A probe alone cannot verify a board."""
    doctor = probe_doctor(runner)
    if isinstance(conductor_pairs, (str, dict)):
        pairs = [conductor_pairs]
    else:
        pairs = list(conductor_pairs or ())
        if len(pairs) == 2 and all(isinstance(p, str) and not re.search(r"->|::", p) for p in pairs):
            pairs = [pairs]
    rules_comparable, rule_diffs = _compare_pair_rules(pairs, geometry_rules, native_rules)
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
    elif not evidence_kind or evidence_kind == "UNMEASURED":
        # Retain the diff, but an unbound manifest cannot establish a regression on this PCB.
        reasons.append("NATIVE_EVIDENCE_INCOMPLETE")
    elif diff["regression"] or slots_retained is False or manufacturing_slots_verified is False:
        status = "FAIL"
        if diff["regression"]:
            reasons.append("DRC_REGRESSION")
        if slots_retained is False:
            reasons.append("SLOT_NOT_RETAINED")
        if manufacturing_slots_verified is False:
            reasons.append("MANUFACTURING_SLOT_MISMATCH")
    elif not all((board_uuid, valid_hashes, before_distances,
                  after_distances, slots_retained is True, manufacturing_slots_verified is True)):
        reasons.append("NATIVE_EVIDENCE_INCOMPLETE")
    if not rules_comparable:
        status = "UNMEASURED"
        reasons.extend(dict.fromkeys(d["reason"] for d in rule_diffs) or ["NATIVE_RULES_NOT_COMPARABLE"])
    elif not reasons:
        status = "PASS"
    policy = _policy(geometry_status, status, reasons[0] if reasons else "")
    return {**policy, "versions": {"creepguard": __version__, "cli": doctor.get("value", {}).get("version")},
            "board_uuid": board_uuid, "conductor_pairs": pairs, "before_sha256": before_sha256,
            "after_sha256": after_sha256, "rules": {"geometry": geometry_rules, "native": native_rules},
            "rules_comparable": rules_comparable, "rule_diffs": rule_diffs,
            "distances": {"before": before_distances, "after": after_distances},
            "slots_retained": slots_retained, "manufacturing_hashes": manufacturing_hashes,
            "manufacturing_slots_verified": manufacturing_slots_verified, "drc": diff,
            "refusal_codes": reasons, "evidence_kind": evidence_kind, "cli": doctor}
