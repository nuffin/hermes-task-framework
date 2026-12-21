"""Guarded source-manifest rebaseline (``source-rebaseline``).

``runtime/state/source-manifest.json`` records the digest of every canonical
source: the contract and one brief per contract step.  When a maintainer rules
that a later edit to a step brief is authoritative, the manifest has to be
re-recorded from the current bytes; until then every canonical readback is
refused with ``canonical source drift detected`` and no guarded writer runs.
This module is the one guarded path for that re-record.  It follows the guarded
repair sequence (preflight, dry-run plan, approval, journal, write, strict
readback, cleanup) in a single process and never touches ``task-contract.yaml``:
contract drift is refused because a contract change has a different owner.
"""
from __future__ import annotations

import copy
import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .receipts import ReceiptStore, build_receipt
from .repair import (
    _JOURNAL,
    _RECOVERY,
    _actor_complete,
    _approval_ok,
    _digest_path,
    _plan_receipt_path,
    _prepare_authorized_paths,
    _preserve_recovery_record,
    _read_json_object,
    _repair_receipt_source,
    _recovery_value,
    _validate_root,
)
from .runtime import (
    _SOURCE_MANIFEST,
    EventStore,
    PathSecurityError,
    RuntimeIntegrityError,
    _atomic_write,
    _index_value,
    _initial_state,
    _read_contract,
    _read_projection_manifest,
    _readback_runtime_unlocked,
    _source_manifest_value,
    _state_document,
    file_lock,
    reduce_events,
)
from .validator import canonicalize, content_digest, validate_document

OPERATION = "source-rebaseline"
SCOPE = "canonical-sources"
MANIFEST_PATH = "runtime/state/source-manifest.json"
CONTRACT_PATH = "task-contract.yaml"
REBASELINABLE_PREFIX = "runtime/steps/"
REBASELINABLE_SUFFIX = "/BRIEF.yaml"
NEXT_COMMAND = "source-rebaseline"
_BLOCKED = {"ok": False, "code": "BLOCKED", "mutation_applied": False, "readback": False, "write_set": []}


def _checkpoint(_stage: str) -> None:
    """Process checkpoint between guarded write steps; tests replace it to interrupt an apply."""
    return None


def _blocked(message: str, **extra: Any) -> dict[str, Any]:
    value = dict(_BLOCKED)
    value["message"] = message
    value.update(extra)
    return value


def _refusal(code: str, message: str, **extra: Any) -> dict[str, Any]:
    value = dict(_BLOCKED)
    value.update({"code": code, "message": message})
    value.update(extra)
    return value


def _modified(path: Path) -> str | None:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        return None


def _is_rebaselined_source(relative: str) -> bool:
    """Only step briefs are re-recorded; the contract and unknown keys are refused."""
    return relative.startswith(REBASELINABLE_PREFIX) and relative.endswith(REBASELINABLE_SUFFIX) and len(Path(relative).parts) == 4


def source_drift(root: str | Path) -> dict[str, Any]:
    """Compare the recorded manifest with the current source bytes.

    Never raises for a readable manifest: the result is also attached to a
    refused readback, so a missing brief or an unreadable manifest is reported
    as ``error`` instead of hiding the drift list.
    """
    path = Path(root).expanduser()
    report: dict[str, Any] = {"manifest_path": MANIFEST_PATH, "drift": [], "refused": [],
                              "error": None, "manifest_digest": None, "manifest_modified": None}
    manifest_path = path / _SOURCE_MANIFEST
    try:
        raw = manifest_path.read_bytes()
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("schema") != "source-manifest" or value.get("version") != "v1":
            raise ValueError("invalid canonical source manifest schema")
        report["manifest_digest"] = content_digest(raw)
        report["manifest_modified"] = _modified(manifest_path)
        recorded = value.get("sources") if isinstance(value.get("sources"), dict) else {}
        current = _source_manifest_value(path)["sources"]
    except (OSError, ValueError, RuntimeError) as exc:
        report["error"] = str(exc)
        return report
    for relative in sorted(set(recorded) | set(current)):
        old, new = recorded.get(relative), current.get(relative)
        if old == new:
            continue
        entry: dict[str, Any] = {"path": relative, "recorded_digest": old, "current_digest": new}
        full = path / relative
        if full.is_file():
            entry.update({"modified": _modified(full), "bytes": full.stat().st_size})
        else:
            entry.update({"modified": None, "bytes": None})
        (report["drift"] if _is_rebaselined_source(relative) else report["refused"]).append(entry)
    return report


def source_drift_details(report: Mapping[str, Any]) -> dict[str, Any]:
    """Turn a refused canonical readback into an actionable BLOCKED payload.

    One builder for every readback that can be refused for source drift (the
    Phase 3 ``_read``/``_mutation_read`` and the Phase 2 ``_mutation_readback``
    the child-create writer reads the parent through), so every refusal names
    the same files, digests, and the guarded command that re-records them.
    """
    drifted = [item["path"] for item in report.get("drift", [])]
    refused = [item["path"] for item in report.get("refused", [])]
    if drifted:
        hint = (f"run `{NEXT_COMMAND}` on this task to list the drifted sources (dry run, writes nothing), then "
                f"`{NEXT_COMMAND} --apply` with the dry-run plan and an approval carrying its plan_digest to re-record them")
    else:
        hint = (f"`{NEXT_COMMAND}` re-records step briefs only; "
                + ("the contract drift must be resolved by its owner (restore the recorded bytes or use the guarded lifecycle)" if refused
                   else "no re-recordable source differs, so the manifest itself must be inspected"))
    return {"reason": "SOURCE_DRIFT", "command": NEXT_COMMAND, "next_command": NEXT_COMMAND,
            "manifest_path": report.get("manifest_path"), "manifest_modified": report.get("manifest_modified"),
            "source_drift": list(report.get("drift", [])), "refused": list(report.get("refused", [])),
            "manifest_error": report.get("error"), "hint": hint}


def _action(action: str, path: str, expected_digest: str | None) -> dict[str, Any]:
    return {"schema": "repair-write", "version": "v1", "action": action, "path": path,
            "operation": "update", "owner": "runtime-reducer" if action == "rebuild-index" else "source-rebaseline",
            "scope": SCOPE, "expected_digest": expected_digest}


def _build_plan(root: Path, authorized: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    contract_path = root / CONTRACT_PATH
    contract_digest = content_digest(contract_path.read_bytes())
    try:
        sources_after = _source_manifest_value(root)["sources"]
    except (RuntimeIntegrityError, PathSecurityError, OSError) as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    drift = list(report.get("drift", []))
    write_set: list[dict[str, Any]] = []
    if drift:
        write_set.append(_action("rebaseline-source-manifest", MANIFEST_PATH, report.get("manifest_digest")))
        write_set.append(_action("rebuild-index", "INDEX", _digest_path(root, "INDEX")))
    plan: dict[str, Any] = {
        "schema": "source-rebaseline-plan", "version": "v1", "operation": OPERATION, "mode": "PLAN",
        "root": str(root), "authorized_root": str(authorized), "scope": SCOPE,
        "source_digest": contract_digest, "manifest_path": MANIFEST_PATH,
        "manifest_digest_before": report.get("manifest_digest"),
        "sources_after": sources_after, "drift": drift, "refused": list(report.get("refused", [])),
        "write_set": write_set, "read_only": True, "mutation_applied": False,
    }
    plan["plan_digest"] = content_digest(plan)
    return plan


def _supplied_plan_digest(plan: Mapping[str, Any] | None, supplied: str | None) -> str | None:
    if not isinstance(plan, Mapping) or not isinstance(supplied, str):
        return "SCHEMA_INVALID"
    candidate = dict(plan)
    if candidate.pop("plan_digest", None) != supplied or content_digest(candidate) != supplied:
        return "DIGEST_MISMATCH"
    if candidate.get("schema") != "source-rebaseline-plan" or candidate.get("operation") != OPERATION:
        return "SCHEMA_INVALID"
    return None


def _preflight_facts(root: Path) -> dict[str, Any]:
    """Read the canonical facts a receipt must bind to, without the drifted manifest."""
    contract = _read_contract(root)
    events = EventStore(root).read_events()
    state_path = root / "runtime" / "state.yaml"
    state = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
    derived = reduce_events(events, initial=_initial_state(contract["task_id"], contract["epoch"])) if events else _initial_state(contract["task_id"], contract["epoch"])
    if state != derived:
        raise RuntimeIntegrityError("state projection differs from deterministic event replay")
    _read_projection_manifest(root, contract, state)
    return {"contract": contract, "events": events, "state": state}


def _journal_is_ours(value: Mapping[str, Any] | None, plan_digest: str, phases: tuple[str, ...] = ("prepared",)) -> bool:
    return bool(isinstance(value, Mapping) and value.get("operation") == OPERATION
                and value.get("phase") in phases and value.get("plan_digest") == plan_digest)


def source_rebaseline(
    root: str | Path,
    *,
    apply: bool = False,
    plan: Mapping[str, Any] | None = None,
    plan_digest: str | None = None,
    approval: Mapping[str, Any] | None = None,
    actor: Mapping[str, Any] | None = None,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    """Dry-run (default) or apply the guarded source-manifest rebaseline."""
    raw_path = Path(root).expanduser()
    raw_authorized = Path(authorized_root).expanduser() if authorized_root is not None else raw_path.parent
    try:
        _, _, path, authorized = _prepare_authorized_paths(raw_path, raw_authorized)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return _refusal("TARGET_NOT_AUTHORIZED", str(exc), root=str(raw_path), authorized_root=str(raw_authorized))
    if not apply:
        report = source_drift(path)
        return _dry_run(path, authorized, report)
    if not _actor_complete(actor):
        return _refusal("NOT_IMPLEMENTED", "source-rebaseline --apply requires the guarded service actor identity", mode="W")
    error = _supplied_plan_digest(plan, plan_digest)
    if error:
        return _refusal(error, "source-rebaseline --apply requires the dry-run plan and its plan_digest", mode="W")
    try:
        return _apply(path, authorized, plan_digest=plan_digest, approval=approval, actor=dict(actor or {}))
    except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
        return _blocked(str(exc), mode="W", plan_digest=plan_digest, operation=OPERATION)


def _dry_run(path: Path, authorized: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    drift = list(report["drift"])
    refused = list(report["refused"])
    result: dict[str, Any] = {
        "command": OPERATION, "operation": OPERATION, "mode": "Q", "root": str(path), "authorized_root": str(authorized),
        "manifest_path": MANIFEST_PATH, "manifest_digest": report["manifest_digest"], "manifest_modified": report["manifest_modified"],
        "drift_detected": bool(drift), "drift": drift, "refused": refused, "write_set": [], "plan": None, "plan_digest": None,
        "approval_template": None, "mutation_applied": False, "readback": True, "exit_code": 0,
    }
    if report["error"]:
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source manifest cannot be compared: {report['error']}"})
        return result
    try:
        plan_value = _build_plan(path, authorized, report)
    except (RuntimeIntegrityError, PathSecurityError, OSError, ValueError) as exc:
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source manifest cannot be compared: {exc}"})
        return result
    result.update({"plan": plan_value, "plan_digest": plan_value["plan_digest"], "write_set": list(plan_value["write_set"])})
    if refused:
        names = ", ".join(item["path"] for item in refused)
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source drift detected for {names}; source-rebaseline re-records step briefs only: "
                                  "the contract is the canonical source of task intent and a changed task-contract.yaml belongs to "
                                  "its owner (restore the recorded bytes or go through the guarded lifecycle); nothing was written"})
        return result
    if not drift:
        result.update({"ok": True, "code": "OK", "message": "no canonical source drift: every canonical source matches runtime/state/source-manifest.json"})
        return result
    result.update({"ok": True, "code": "OK",
                   "message": f"canonical source drift detected for {len(drift)} source file(s); re-record them with source-rebaseline --apply "
                              "and an approval carrying this plan_digest",
                   "approval_template": {"approved": True, "plan_digest": plan_value["plan_digest"],
                                         "authorized_root": str(authorized), "scope": SCOPE}})
    return result


def _apply(path: Path, authorized: Path, *, plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any]) -> dict[str, Any]:
    _validate_root(path)
    with file_lock(path):
        report = source_drift(path)
        if report["error"]:
            raise RuntimeIntegrityError(f"canonical source manifest cannot be compared: {report['error']}")
        current = _build_plan(path, authorized, report)
        if current["plan_digest"] != plan_digest:
            return _refusal("CAS_CONFLICT", "the dry-run plan is stale: the manifest, the contract, or a drifted source changed since the dry run; run source-rebaseline again",
                            mode="W", plan_digest=plan_digest, drift=current["drift"], refused=current["refused"])
        if current["refused"]:
            names = ", ".join(item["path"] for item in current["refused"])
            return _blocked(f"canonical source drift detected for {names}; source-rebaseline re-records step briefs only, nothing was written",
                            mode="W", plan_digest=plan_digest, refused=current["refused"])
        if not _approval_ok(approval, plan_digest, actor, str(authorized), SCOPE):
            return _refusal("TARGET_NOT_AUTHORIZED", "approval does not match the plan digest, the actor identity, the authorized root, or the scope", mode="W", plan_digest=plan_digest)
        marker, marker_error = _recovery_value(path, _RECOVERY)
        journal, journal_error = _recovery_value(path, _JOURNAL)
        if marker_error or journal_error or (journal is not None and not _journal_is_ours(journal, plan_digest)):
            return _refusal("RECOVERY_REQUIRED", "recovery facts are open (a recovery marker or another guarded write's journal); finish it with repair-apply first, nothing was written",
                            mode="W", plan_digest=plan_digest)
        if not current["drift"]:
            checked = _readback_runtime_unlocked(path)
            return {"ok": True, "code": "OK", "command": OPERATION, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
                    "write_set": [], "receipt": None, "evidence": [], "drift": [], "snapshot_id": checked["snapshot_id"],
                    "mutation_applied": False, "readback": True, "exit_code": 0,
                    "message": "no canonical source drift: nothing to re-record"}
        facts = _preflight_facts(path)
        source_event, attempt_id = _repair_receipt_source(facts)
        if source_event is None:
            raise RuntimeIntegrityError("canonical event stream is empty")
        source_digest = content_digest(source_event)
        journal_path = path / _JOURNAL
        journal_value: dict[str, Any] = {
            "schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(path),
            "operation": OPERATION, "plan_digest": plan_digest, "before_digest": current["manifest_digest_before"],
            "previous_journal_digest": _digest_path(path, _JOURNAL), "previous_recovery_digest": _digest_path(path, _RECOVERY),
            "receipt_context": {"source_digest": source_digest, "attempt_id": attempt_id,
                                "actor": copy.deepcopy(dict(source_event.get("actor", {}))), "plan_digest": plan_digest,
                                "write_set": copy.deepcopy(current["write_set"])},
        }
        try:
            _preserve_recovery_record(path, _JOURNAL, stage="before-apply")
            _preserve_recovery_record(path, _RECOVERY, stage="before-apply")
            _atomic_write(journal_path, canonicalize(journal_value) + "\n")
            _checkpoint("journal-prepared")
            expected_sources = dict(current["sources_after"])
            if source_drift(path)["drift"] != current["drift"]:
                raise RuntimeIntegrityError("a drifted source changed between the plan and the write")
            new_manifest = _source_manifest_value(path)
            if new_manifest["sources"] != expected_sources:
                raise RuntimeIntegrityError("canonical sources changed between the plan and the write")
            new_manifest["manifest_digest"] = content_digest(new_manifest)
            _atomic_write(path / _SOURCE_MANIFEST, canonicalize(new_manifest) + "\n")
            _checkpoint("manifest-written")
            contract = facts["contract"]
            _atomic_write(path / "INDEX", canonicalize(_index_value(path, contract)) + "\n")
            _checkpoint("index-written")
            evidence = []
            for relative in ("runtime/state/source-manifest.json", "INDEX"):
                digest = content_digest((path / relative).read_bytes())
                evidence.append({"path": relative, "digest": digest, "readback_digest": digest, "kind": "readback"})
            writer = {"pid": os.getpid(), "process_id": actor.get("process_id"),
                      "process_start_time": actor.get("process_start_time"), "boot_generation": actor.get("boot_generation")}
            journal_value["receipt_context"]["evidence"] = copy.deepcopy(evidence)
            journal_value["phase"] = "written"
            _atomic_write(journal_path, canonicalize(journal_value) + "\n")
            checked_before_receipt = _readback_runtime_unlocked(path)
            receipt_result = {
                "ok": True, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
                "actor": copy.deepcopy(dict(actor)), "scope": SCOPE, "write_set": copy.deepcopy(current["write_set"]),
                "evidence": evidence, "approval": copy.deepcopy(dict(approval)), "writer": writer,
                "drift": copy.deepcopy(current["drift"]), "manifest_digest_before": current["manifest_digest_before"],
                "manifest_digest_after": new_manifest["manifest_digest"], "pre_receipt_snapshot_id": checked_before_receipt["snapshot_id"],
            }
            receipt_name = _plan_receipt_path(path, OPERATION, source_digest)
            receipt = build_receipt(task_id=contract["task_id"], epoch=facts["state"]["epoch"], kind="repair",
                                    result=receipt_result, source_digest=source_digest, receipt_id=Path(receipt_name).stem,
                                    attempt_id=attempt_id, identity=source_event.get("actor", {}))
            receipt_store = ReceiptStore(path)
            receipt_store.preflight(receipt)
            receipt = receipt_store.write(receipt)
            _checkpoint("receipt-written")
            final = _readback_runtime_unlocked(path)
            if final.get("snapshot_id") is None or final["canonical_source_digests"].get(_SOURCE_MANIFEST.as_posix()) != content_digest(new_manifest):
                raise RuntimeIntegrityError("source rebaseline readback did not confirm the re-recorded manifest")
            if not _journal_is_ours(_read_json_object(journal_path), plan_digest, phases=("written",)):
                raise RuntimeIntegrityError("journal changed during the rebaseline")
            journal_path.unlink()
            final = _readback_runtime_unlocked(path)
            return {
                "ok": True, "code": "OK", "command": OPERATION, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
                "write_set": copy.deepcopy(current["write_set"]), "receipt": receipt, "evidence": evidence, "writer": writer,
                "drift": copy.deepcopy(current["drift"]), "snapshot_id": final["snapshot_id"], "mutation_applied": True,
                "readback": True, "pre_digest": current["manifest_digest_before"], "post_digest": new_manifest["manifest_digest"],
                "needs_recovery": final["needs_recovery"], "exit_code": 0,
                "message": f"re-recorded {len(current['drift'])} source file(s) into runtime/state/source-manifest.json; strict readback passed",
            }
        except BaseException as exc:
            # Never roll back or delete evidence: the marker and journal are the
            # durable fail-closed outcome, exactly as for a guarded repair.
            failure = {"schema": "recovery", "version": "v1", "needs_recovery": True,
                       "error": str(exc), "operation": OPERATION, "plan_digest": plan_digest}
            try:
                _preserve_recovery_record(path, _RECOVERY, stage="before-failure-marker")
                _preserve_recovery_record(path, _JOURNAL, stage="before-failure-journal")
                _atomic_write(path / _RECOVERY, canonicalize(failure) + "\n")
                journal_value["phase"] = "needs_recovery"
                journal_value["error"] = str(exc)
                _atomic_write(journal_path, canonicalize(journal_value) + "\n")
            except BaseException:
                pass
            raise


__all__ = ["MANIFEST_PATH", "NEXT_COMMAND", "OPERATION", "SCOPE", "source_drift", "source_rebaseline"]
