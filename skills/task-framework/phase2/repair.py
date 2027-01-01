"""Guarded repair and reindex operations for canonical task projections.

Canonical contract, step briefs, the event stream, and receipts are facts.  The
repair writer only regenerates projections from those facts.  It never accepts
caller-supplied file content, discovers a second task root, follows symlinks, or
writes external checkout trees.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scope import iter_scoped_paths

from .receipts import ReceiptStore, build_receipt, legacy_repair_receipt_equivalent
from .runtime import (
    PathSecurityError,
    RuntimeIntegrityError,
    _assert_task_root,
    _atomic_write,
    _index_value,
    _is_volatile_task_path,
    _projection_manifest_value,
    _recovery_history_readback,
    _legacy_repair_receipt_binding,
    _legacy_repair_receipt_context,
    _readback_runtime_unlocked,
    _dispatch_attempt_binding,
    _guarded_path,
    _volatile_patterns_for_listing,
    assert_safe_path,
    file_lock,
    file_read_lock,
)
from .validator import canonicalize, content_digest

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
_JOURNAL = ".mutation-journal.json"
_RECOVERY = "needs_recovery.json"
_RECOVERY_HISTORY = ".mutation-recovery-history.jsonl"
_CHILD_JOURNAL = ".child-create-journal.json"
_ALLOWED_PROJECTION_PATHS = frozenset({"INDEX", "runtime/state/projection-manifest.json"})
_EXTERNAL_PARTS = frozenset({"worktrees", "repos", "repositories"})


@dataclass(frozen=True)
class RepairReport:
    root: str
    valid: bool
    findings: tuple[str, ...]
    files: tuple[str, ...]
    contract_digest: str | None
    source_digest: str | None = None
    root_digest: str | None = None
    mutation_applied: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "valid": self.valid,
            "findings": list(self.findings),
            "files": list(self.files),
            "contract_digest": self.contract_digest,
            "source_digest": self.source_digest,
            "root_digest": self.root_digest,
            "mutation_applied": self.mutation_applied,
        }


def _files(root: Path) -> tuple[str, ...]:
    try:
        _guarded_path(root, allow_missing=True)
    except PathSecurityError:
        return ()
    _guarded_path(root, allow_missing=True)
    if not root.exists():
        return ()
    try:
        assert_safe_path(root, allow_missing=False)
        _assert_task_root(root)
    except PathSecurityError:
        return ()
    result: list[str] = []
    # A declared volatile file takes no part in the repair report's file list or
    # its root digest: a writer that rewrites it between the plan and the apply
    # must not turn a guarded reindex-apply into a CAS_CONFLICT.
    volatile = _volatile_patterns_for_listing(root)
    for path in iter_scoped_paths(root):
        if path.is_symlink():
            continue
        _guarded_path(path, root=root, allow_missing=False)
        relative = path.relative_to(root)
        _guarded_path(path, root=root, allow_missing=False)
        if (
            not path.is_file()
            or path.name in {_JOURNAL, _CHILD_JOURNAL, _RECOVERY, _RECOVERY_HISTORY}
            or path.name.endswith(".lock")
        ):
            continue
        if _is_volatile_task_path(relative.as_posix(), volatile):
            continue
        result.append(str(relative))
    return tuple(sorted(result))


def _validate_root(path: Path) -> None:
    try:
        assert_safe_path(path, allow_missing=False)
        _assert_task_root(path)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    _guarded_path(path, allow_missing=False)
    if not path.is_dir():
        raise RuntimeIntegrityError(f"repair root must be a real directory: {path}")


def _safe_authorized_root(path: Path) -> Path:
    """Validate the raw authorization root before resolving it or the task root."""
    try:
        _guarded_path(path, allow_missing=False)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    if not path.is_dir():
        raise RuntimeIntegrityError(f"authorized root must be a real directory: {path}")
    return path.resolve()


def _prepare_authorized_paths(
    root: str | Path,
    authorized_root: str | Path | None,
) -> tuple[Path, Path, Path, Path]:
    """Return raw and resolved paths only after both raw authorization checks pass."""
    raw_path = Path(root).expanduser()
    raw_authorized = (
        Path(authorized_root).expanduser()
        if authorized_root is not None
        else raw_path.parent
    )
    # Authorization is deliberately checked first.  In particular, a
    # symlinked authorized root must be refused before validating or resolving
    # the task root, because the alias itself is not an authorized boundary.
    authorized = _safe_authorized_root(raw_authorized)
    _validate_root(raw_path)
    path = raw_path.resolve()
    try:
        path.relative_to(authorized)
    except ValueError as exc:
        raise RuntimeIntegrityError(
            f"repair root is outside the authorized root: {raw_path}"
        ) from exc
    return raw_path, raw_authorized, path, authorized


def _root_digest(root: Path, files: tuple[str, ...] | None = None) -> str:
    names = files if files is not None else _files(root)
    return content_digest({
        name: content_digest(_guarded_path(
            root / name, root=root, allow_missing=False, require_regular=True,
        ).read_bytes())
        for name in names
    })


def _digest_path(root: Path, relative: str) -> str | None:
    target = root / relative
    try:
        _guarded_path(target, root=root, allow_missing=True, require_regular=True)
    except PathSecurityError:
        raise RuntimeIntegrityError(f"unsafe repair path: {relative}")
    _guarded_path(target, root=root, allow_missing=True, require_regular=True)
    if not target.exists():
        return None
    _guarded_path(target, root=root, allow_missing=False, require_regular=True)
    return content_digest(target.read_bytes())


def _canonical_snapshot(root: Path) -> dict[str, Any]:
    """Read canonical facts while allowing only derived projections to drift."""
    return _readback_runtime_unlocked(
        root, check_index=False, check_projection_manifest=False
    )


def _canonical_snapshot_digest(snapshot: Mapping[str, Any]) -> str:
    return content_digest({
        "contract": snapshot.get("contract"),
        "state": snapshot.get("state"),
        "events": snapshot.get("events", []),
        "steps": snapshot.get("steps", {}),
        "receipts": snapshot.get("receipts", []),
        "canonical_source_digests": snapshot.get("canonical_source_digests", {}),
    })


def _legacy_repair_replay_context(
    root: Path, snapshot: Mapping[str, Any], checked_before_receipt: Mapping[str, Any],
    expected: Mapping[str, Any], prior: Mapping[str, Any],
) -> dict[str, Any]:
    """Preserve complete source-bound tuples for legacy receipt replay."""
    context: dict[str, Any] = {"contexts": []}
    source_event, attempt_id = _repair_receipt_source(snapshot)
    if source_event is None or not isinstance(attempt_id, str) or not attempt_id:
        return context
    source_digest = content_digest(source_event)
    actor = source_event.get("actor", {})
    result = expected.get("result")

    def add_context(value: Any) -> None:
        if not isinstance(value, Mapping):
            return
        required = {
            "source_digest", "attempt_id", "actor", "plan_digest",
            "canonical_snapshot_digest", "pre_receipt_snapshot_id",
            "write_set", "evidence",
        }
        if set(value) != required:
            return
        if (value.get("source_digest") != source_digest
                or value.get("attempt_id") != attempt_id
                or value.get("actor") != actor
                or not isinstance(value.get("plan_digest"), str)
                or not isinstance(value.get("canonical_snapshot_digest"), str)
                or not isinstance(value.get("pre_receipt_snapshot_id"), str)
                or not isinstance(value.get("write_set"), list)
                or not isinstance(value.get("evidence"), list)
                or any(not isinstance(action, Mapping) for action in value["write_set"])):
            return
        context["contexts"].append(copy.deepcopy(dict(value)))

    def add_record(value: Any) -> None:
        if not isinstance(value, Mapping):
            return
        record = value.get("record") if "record" in value else value
        if isinstance(record, Mapping):
            add_context(record.get("receipt_context"))

    for name in (_JOURNAL, _RECOVERY):
        add_record(_read_json_object(root / name))
    history = _recovery_history_readback(root)
    for entry in history.get("entries", []):
        add_record(entry)

    if isinstance(result, Mapping):
        current = {
            "source_digest": source_digest,
            "attempt_id": attempt_id,
            "actor": copy.deepcopy(dict(actor)) if isinstance(actor, Mapping) else actor,
            "plan_digest": result.get("plan_digest"),
            "canonical_snapshot_digest": result.get("canonical_snapshot_digest"),
            "pre_receipt_snapshot_id": result.get("pre_receipt_snapshot_id"),
            "write_set": result.get("write_set"),
            "evidence": result.get("evidence"),
        }
        add_context(current)

        # A legacy receipt was absent from the canonical snapshot used to
        # create it. Reconstruct that digest while retaining the same tuple.
        without_prior = copy.deepcopy(dict(snapshot))
        receipts = without_prior.get("receipts")
        if isinstance(receipts, list):
            without_prior["receipts"] = [
                value for value in receipts
                if not isinstance(value, Mapping)
                or value.get("receipt_id") != prior.get("receipt_id")
            ]
        prior_context = copy.deepcopy(current)
        prior_context["canonical_snapshot_digest"] = _canonical_snapshot_digest(without_prior)
        add_context(prior_context)
    historical = _legacy_repair_receipt_context(
        root, _recovery_history_readback(root),
    )
    context["legacy_plan_contexts"] = historical.get("legacy_plan_contexts", [])
    return context


def _repair_receipt_stem(operation: str, source_digest: str) -> str:
    """Base receipt name for one guarded repair operation on one source event."""
    return f"receipt-{operation}-{source_digest[:20]}"


def _plan_receipt_path(root: Path, operation: str, source_digest: str, *, attempt_id: str | None = None) -> str:
    """Pick the first free receipt path for this operation on this source event.

    One dispatch attempt may need more than one guarded reindex or repair
    (every ledger edit after a refresh makes INDEX stale again).  Each apply
    records its own receipt: the base name, then ``-2``, ``-3``, ... for later
    applies.  The suffix is derived from the receipts on disk, never from an
    event: a task without a DISPATCHED event writes its receipts without an
    attempt id, and its second apply takes ``-2`` like any other.

    Pre-attempt-id receipts keep the base name, which the readback's legacy
    binding still requires.  Such a receipt is recognized only when this apply
    itself carries an attempt id (``attempt_id``): a receipt without one on a
    task that has no dispatch attempt is an ordinary earlier apply's receipt
    written by the current writer, not a legacy one to replay.
    """
    base = _repair_receipt_stem(operation, source_digest)
    first = root / "runtime" / "receipts" / f"{base}.json"
    _guarded_path(first, root=root, allow_missing=True)
    if not first.exists():
        return f"runtime/receipts/{base}.json"
    # A pre-attempt-id receipt under the base name is the interrupted apply
    # this plan resumes: keep the base name so the apply's replay check
    # reuses (or refuses) it instead of writing a second receipt.
    if attempt_id is not None:
        try:
            value = _read_json_object(first)
            legacy = isinstance(value, Mapping) and "attempt_id" not in value
        except (OSError, ValueError, TypeError):
            legacy = False
        if legacy:
            return f"runtime/receipts/{base}.json"
    candidate = f"{base}-2.json"
    suffix = 3
    while True:
        target = root / "runtime" / "receipts" / candidate
        _guarded_path(target, root=root, allow_missing=True)
        if not target.exists():
            return f"runtime/receipts/{candidate}"
        candidate = f"{base}-{suffix}.json"
        suffix += 1


def _repair_receipt_source(snapshot: Mapping[str, Any]) -> tuple[Mapping[str, Any] | None, str | None]:
    """Return the canonical repair source event and its dispatch attempt.

    A repair receipt may be created after later canonical events have been
    appended.  Its attempt binding must therefore come from the canonical
    DISPATCHED event, not from whichever event happens to be last.  A stream
    without a DISPATCHED event retains the historical unbound receipt
    behavior, using its last event only as the source identity.

    The dispatch id of that event is bound when its payload top level and
    its nested ``attempt`` agree; either one alone is a complete binding
    (``_dispatch_attempt_binding``), so a legacy ``status`` event that
    recorded the id only inside ``attempt`` binds like a ``dispatch`` event.
    """
    events = snapshot.get("events", [])
    if not isinstance(events, list):
        raise RuntimeIntegrityError("canonical event stream is not a list")
    dispatched = [
        event for event in events
        if isinstance(event, Mapping) and event.get("event_type") == "DISPATCHED"
    ]
    if len(dispatched) > 1:
        raise RuntimeIntegrityError(
            "repair receipt requires exactly one canonical DISPATCHED event; "
            f"found {len(dispatched)}"
        )
    if not dispatched:
        return (events[-1] if events else None), None

    event = dispatched[0]
    payload = event.get("payload") or {}
    if not isinstance(payload, Mapping):
        raise RuntimeIntegrityError("canonical DISPATCHED payload is not an object")
    return _dispatch_attempt_binding(
        events, task_id=snapshot["contract"]["task_id"], state=snapshot["state"],
    )


def _index_value_for(root: Path, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    contract = snapshot["contract"]
    # Keep the generator identical to the runtime writer.  The projection is
    # derived from the complete canonical task scope, not from the old INDEX.
    return _index_value(root, contract)


def _projection_manifest_value_for(root: Path, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    return _projection_manifest_value(root, snapshot["contract"], snapshot["state"])


def _projection_bytes(value: Mapping[str, Any]) -> str:
    return canonicalize(value) + "\n"


def _read_json_object(path: Path) -> dict[str, Any] | None:
    _guarded_path(path, allow_missing=True, require_regular=True)
    if not path.exists():
        return None
    try:
        _guarded_path(path, allow_missing=False, require_regular=True)
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # A malformed derived projection is an inspectable drift finding.  It
        # must not become a source of facts or prevent a plan from rebuilding
        # that named projection from canonical data.
        return None
    if not isinstance(value, dict):
        return None
    return value


def _finding(code: str, path: str, message: str, *, inspect_only: bool = False) -> dict[str, Any]:
    return {"code": code, "path": path, "message": message, "inspect_only": inspect_only}


def _recovery_value(root: Path, name: str) -> tuple[dict[str, Any] | None, str | None]:
    path = root / name
    _guarded_path(path, root=root, allow_missing=True, require_regular=True)
    if not path.exists():
        return None, None
    value = _read_json_object(path)
    if value is None:
        return None, f"{name} is not a readable JSON recovery record"
    if name == _RECOVERY:
        if value.get("schema") != "recovery" or value.get("version") != "v1" or value.get("needs_recovery") is not True:
            return None, "recovery marker is not a validated v1 marker"
    else:
        if value.get("schema") != "mutation-journal" or value.get("version") != "v1":
            return None, "mutation journal is not a validated v1 journal"
        if value.get("root") not in (None, str(root)):
            return None, "mutation journal root does not match the authorized task root"
    return value, None


def _child_journal_finding(root: Path) -> dict[str, Any] | None:
    """Report another guarded writer's open child-create journal.

    Every guarded write on this task is refused while it is open and no
    repair clears it, so the finding is inspect-only (no repair write is
    authorized by it) and names the one command that finishes the journal.
    """
    path = root / _CHILD_JOURNAL
    try:
        _guarded_path(path, root=root, allow_missing=True, require_regular=True)
        if not path.exists():
            return None
        value = _read_json_object(path)
    except (OSError, PathSecurityError, RuntimeIntegrityError) as exc:
        return _finding(
            "CHILD_JOURNAL_PRESENT", _CHILD_JOURNAL,
            f"child-create journal cannot be inspected ({exc}); every guarded write on this task is refused; "
            "next: inspect it by hand, then child-create-resume <the original request.json>", inspect_only=True)
    if not isinstance(value, dict) or value.get("schema") != "child-create-journal" or value.get("version") != "v1":
        return _finding(
            "CHILD_JOURNAL_PRESENT", _CHILD_JOURNAL,
            "child-create journal is not a readable v1 journal; every guarded write on this task is refused; "
            "next: inspect it by hand, then child-create-resume <the original request.json>", inspect_only=True)
    return _finding(
        "CHILD_JOURNAL_PRESENT", _CHILD_JOURNAL,
        f"open child-create journal (phase {value.get('phase')!r}) blocks every guarded write on this task; "
        "next: child-create-resume <the original request.json>", inspect_only=True)


def repair_check(root: str | Path) -> dict[str, Any]:
    path = Path(root).expanduser()
    findings: list[dict[str, Any]] = []
    files = _files(path)
    _guarded_path(path, allow_missing=True)
    root_digest: str | None = _root_digest(path, files) if path.exists() and files else None
    contract_digest: str | None = None
    source_digest: str | None = None
    snapshot_id: str | None = None
    canonical_digest: str | None = None
    source_valid = False
    try:
        _validate_root(path)
        snapshot = None
        with file_read_lock(path):
            snapshot = _canonical_snapshot(path)
            contract_digest = content_digest(snapshot["contract"])
            contract_path = path / "task-contract.yaml"
            _guarded_path(contract_path, root=path, allow_missing=False, require_regular=True)
            source_digest = content_digest(contract_path.read_bytes())
            canonical_digest = _canonical_snapshot_digest(snapshot)
            snapshot_id = canonical_digest
            expected_index = _index_value_for(path, snapshot)
            expected_manifest = _projection_manifest_value_for(path, snapshot)
            actual_index = _read_json_object(path / "INDEX")
            if actual_index != expected_index:
                findings.append(_finding("INDEX_DRIFT", "INDEX", "INDEX entries, contract digest, or file digest projections are stale"))
            actual_manifest = _read_json_object(path / "runtime" / "state" / "projection-manifest.json")
            if actual_manifest != expected_manifest:
                findings.append(_finding("PROJECTION_MANIFEST_DRIFT", "runtime/state/projection-manifest.json", "projection manifest is stale or incomplete"))
            marker, marker_error = _recovery_value(path, _RECOVERY)
            journal, journal_error = _recovery_value(path, _JOURNAL)
            if marker is not None:
                findings.append(_finding("RECOVERY_PRESENT", _RECOVERY, "validated recovery marker requires explicit cleanup after readback", inspect_only=True))
            if journal is not None:
                findings.append(_finding("JOURNAL_PRESENT", _JOURNAL, "validated mutation journal requires explicit cleanup after readback", inspect_only=True))
            if marker_error:
                findings.append(_finding("RECOVERY_REQUIRED", _RECOVERY, marker_error, inspect_only=True))
            if journal_error:
                findings.append(_finding("RECOVERY_REQUIRED", _JOURNAL, journal_error, inspect_only=True))
            child_finding = _child_journal_finding(path)
            if child_finding is not None:
                findings.append(child_finding)
            source_valid = not marker_error and not journal_error
        valid = not findings
    except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
        findings.append(_finding("INSPECT_BLOCKED", ".", str(exc), inspect_only=True))
        valid = False
    # Preserve the historical string finding surface while exposing typed
    # findings for callers that must distinguish inspect-only diagnostics from
    # authorized writes.
    messages = [f"{item['code']}: {item['message']}" for item in findings]
    report = RepairReport(
        str(path), valid, tuple(messages), files, contract_digest, source_digest,
        root_digest,
    ).as_dict()
    report.update({
        "findings_detail": findings,
        "source_valid": source_valid,
        "canonical_snapshot_digest": canonical_digest,
        "snapshot_id": snapshot_id,
        "mode": "Q",
        "mutation_applied": False,
        "readback": True,
    })
    return report


def _action(*, action: str, path: str, operation: str, owner: str,
            scope: str, expected_digest: str | None) -> dict[str, Any]:
    return {
        "schema": "repair-write", "version": "v1", "action": action,
        "path": path, "operation": operation, "owner": owner,
        "scope": scope, "expected_digest": expected_digest,
    }


def repair_fill_plan(
    root: str | Path,
    check_report: Mapping[str, Any] | None = None,
    *,
    operation: str = "repair-apply",
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    raw_path = Path(root).expanduser()
    raw_authorized = Path(authorized_root).expanduser() if authorized_root is not None else raw_path.parent
    try:
        # Validate raw paths before resolve: resolving a supplied alias would
        # turn an unauthorized task-root symlink into a different identity.
        _, _, path, authorized = _prepare_authorized_paths(raw_path, raw_authorized)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return {
            "ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc),
            "mode": "PLAN", "root": str(raw_path), "authorized_root": str(raw_authorized),
            "write_set": [], "system_set": [], "read_only": True,
            "mutation_applied": False, "readback": False,
        }
    report = dict(check_report or repair_check(path))
    actions: list[dict[str, Any]] = []
    system: list[dict[str, Any]] = []
    findings = list(report.get("findings_detail", []))
    canonical_ready = bool(report.get("source_valid")) and bool(report.get("canonical_snapshot_digest"))
    snapshot: dict[str, Any] | None = None
    if canonical_ready:
        try:
            with file_read_lock(path):
                snapshot = _canonical_snapshot(path)
                expected_index = _index_value_for(path, snapshot)
                expected_manifest = _projection_manifest_value_for(path, snapshot)
                current_index_digest = _digest_path(path, "INDEX")
                current_manifest_digest = _digest_path(path, "runtime/state/projection-manifest.json")
                index_changed = _read_json_object(path / "INDEX") != expected_index
                manifest_changed = _read_json_object(path / "runtime/state/projection-manifest.json") != expected_manifest
                marker, marker_error = _recovery_value(path, _RECOVERY)
                journal, journal_error = _recovery_value(path, _JOURNAL)
                recovery_ready = marker_error is None and journal_error is None
                if operation == "reindex-apply":
                    if index_changed:
                        actions.append(_action(action="rebuild-index", path="INDEX", operation="update", owner="runtime-reducer", scope="canonical-index", expected_digest=current_index_digest))
                elif operation == "repair-apply":
                    if index_changed:
                        actions.append(_action(action="rebuild-index", path="INDEX", operation="update", owner="runtime-reducer", scope="task-root", expected_digest=current_index_digest))
                    if manifest_changed:
                        actions.append(_action(action="rebuild-projection-manifest", path="runtime/state/projection-manifest.json", operation="update", owner="runtime-reducer", scope="task-root", expected_digest=current_manifest_digest))
                else:
                    findings.append(_finding("SCHEMA_INVALID", "operation", f"unsupported plan operation: {operation}", inspect_only=True))
                if recovery_ready and (marker is not None or journal is not None) and operation == "repair-apply":
                    if marker is not None:
                        system.append(_action(action="clear-recovery", path=_RECOVERY, operation="delete-after-readback", owner="mutation-recovery", scope="task-root", expected_digest=_digest_path(path, _RECOVERY)))
                    if journal is not None:
                        system.append(_action(action="clear-journal", path=_JOURNAL, operation="delete-after-readback", owner="mutation-recovery", scope="task-root", expected_digest=_digest_path(path, _JOURNAL)))
                if (actions or system) and canonical_ready:
                    # A guarded operation always regenerates the owned INDEX
                    # projection so its post-write readback is explicit, even
                    # when the triggering finding is recovery-only.
                    if not any(item["path"] == "INDEX" for item in actions):
                        actions.insert(0, _action(action="rebuild-index", path="INDEX", operation="update", owner="runtime-reducer", scope="canonical-index" if operation == "reindex-apply" else "task-root", expected_digest=current_index_digest))
                    source_event, source_attempt = _repair_receipt_source(snapshot)
                    if source_event is not None:
                        receipt_name = _plan_receipt_path(path, operation, content_digest(source_event), attempt_id=source_attempt)
                        system.append(_action(action="record-receipt", path=receipt_name, operation="create-or-replay", owner="repair-operation", scope="task-runtime", expected_digest=_digest_path(path, receipt_name)))
                    system.insert(0, _action(action="journal-transaction", path=_JOURNAL, operation="create-or-update", owner="mutation-recovery", scope="task-root", expected_digest=_digest_path(path, _JOURNAL)))
                    if not any(item["action"] == "clear-journal" for item in system):
                        system.append(_action(action="clear-journal", path=_JOURNAL, operation="delete-after-readback", owner="mutation-recovery", scope="task-root", expected_digest=_digest_path(path, _JOURNAL)))
                if not recovery_ready:
                    findings.append(_finding("RECOVERY_REQUIRED", ".", "recovery facts are incomplete; no apply write-set is authorized", inspect_only=True))
                    actions = []
                    system = []
        except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
            findings.append(_finding("INSPECT_BLOCKED", ".", str(exc), inspect_only=True))
            actions = []
            system = []
    plan: dict[str, Any] = {
        "schema": "repair-plan", "version": "v1", "operation": operation,
        "mode": "PLAN", "root": str(path), "authorized_root": str(authorized),
        "scope": "canonical-index" if operation == "reindex-apply" else "task-root",
        "source_digest": report.get("source_digest"),
        "source_report_digest": content_digest(report),
        "canonical_snapshot_digest": report.get("canonical_snapshot_digest"),
        "root_digest": report.get("root_digest"),
        "source_valid": bool(report.get("source_valid")),
        "findings": findings,
        "write_set": actions,
        "system_set": system,
        "read_only": True, "mutation_applied": False,
    }
    plan["plan_digest"] = content_digest(plan)
    return plan


def _plan_digest(plan: Mapping[str, Any], supplied: str | None) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(plan, Mapping) or not isinstance(supplied, str):
        return None, "SCHEMA_INVALID"
    candidate = dict(plan)
    embedded = candidate.pop("plan_digest", None)
    if embedded != supplied or content_digest(candidate) != supplied:
        return None, "DIGEST_MISMATCH"
    required = {"schema", "version", "operation", "mode", "root", "authorized_root", "scope", "source_digest", "source_report_digest", "canonical_snapshot_digest", "root_digest", "source_valid", "findings", "write_set", "system_set", "read_only", "mutation_applied"}
    if set(candidate) != required or candidate.get("schema") != "repair-plan" or candidate.get("version") != "v1" or candidate.get("mode") != "PLAN" or candidate.get("read_only") is not True or candidate.get("mutation_applied") is not False:
        return None, "SCHEMA_INVALID"
    if (candidate["operation"], candidate["scope"]) not in (
            ("repair-apply", "task-root"), ("reindex-apply", "canonical-index")):
        return None, "SCHEMA_INVALID"
    if not isinstance(candidate["source_valid"], bool):
        return None, "SCHEMA_INVALID"
    if not isinstance(candidate.get("write_set"), list) or not isinstance(candidate.get("system_set"), list):
        return None, "SCHEMA_INVALID"
    return candidate, None


def _validate_action(action: Mapping[str, Any], *, system: bool, operation: str) -> dict[str, Any]:
    required = {"schema", "version", "action", "path", "operation", "owner", "scope", "expected_digest"}
    value = dict(action)
    if set(value) != required or value.get("schema") != "repair-write" or value.get("version") != "v1":
        raise RuntimeIntegrityError("repair write-set action schema is not exact")
    path = value.get("path")
    if not isinstance(path, str) or not path or Path(path).is_absolute() or "\\" in path or any(part in {"", ".", ".."} for part in Path(path).parts):
        raise RuntimeIntegrityError("repair write-set path is not a safe relative path")
    parts = set(Path(path).parts)
    if parts & _EXTERNAL_PARTS or ".git" in parts or path.startswith("subtasks/"):
        raise RuntimeIntegrityError("repair write-set crosses an external or nested task boundary")
    expected = value.get("expected_digest")
    if expected is not None and (not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected)):
        raise RuntimeIntegrityError("repair write-set expected_digest is invalid")
    allowed = {"journal-transaction", "record-receipt", "clear-recovery", "clear-journal"} if system else {"rebuild-index", "rebuild-projection-manifest"}
    if value.get("action") not in allowed:
        raise RuntimeIntegrityError("repair write-set action is not authorized for this mode")
    if operation == "reindex-apply" and not system and path != "INDEX":
        raise RuntimeIntegrityError("reindex-apply may write only INDEX")
    if not system and path not in _ALLOWED_PROJECTION_PATHS:
        raise RuntimeIntegrityError("repair-apply may write only owned projections")
    expected = {
        "rebuild-index": ("update", "runtime-reducer", "canonical-index" if operation == "reindex-apply" else "task-root", "INDEX"),
        "rebuild-projection-manifest": ("update", "runtime-reducer", "task-root", "runtime/state/projection-manifest.json"),
        "journal-transaction": ("create-or-update", "mutation-recovery", "task-root", _JOURNAL),
        "record-receipt": ("create-or-replay", "repair-operation", "task-runtime", None),
        "clear-recovery": ("delete-after-readback", "mutation-recovery", "task-root", _RECOVERY),
        "clear-journal": ("delete-after-readback", "mutation-recovery", "task-root", _JOURNAL),
    }[value["action"]]
    if value.get("operation") != expected[0] or value.get("owner") != expected[1] or value.get("scope") != expected[2]:
        raise RuntimeIntegrityError("repair write-set action owner, operation, or scope is not authorized")
    if expected[3] is not None and path != expected[3]:
        raise RuntimeIntegrityError("repair write-set action path does not match its owner")
    if value["action"] == "record-receipt" and not (path.startswith("runtime/receipts/") and path.endswith(".json")):
        raise RuntimeIntegrityError("repair receipt path is outside runtime receipts")
    return value


def _approval_ok(approval: Mapping[str, Any] | None, plan_digest: str, actor: Mapping[str, Any], authorized_root: str, scope: str) -> bool:
    required = {"approved", "plan_digest", "actor_identity_digest", "authorized_root", "scope"}
    if not isinstance(approval, Mapping) or set(approval) != required or approval.get("approved") is not True or approval.get("plan_digest") != plan_digest:
        return False
    if approval["actor_identity_digest"] != content_digest(dict(actor)):
        return False
    if approval["authorized_root"] != authorized_root:
        return False
    if approval["scope"] != scope:
        return False
    return True


_APPROVAL_KEYS = ("approved", "plan_digest", "actor_identity_digest", "authorized_root", "scope")


def _approval_template(plan_digest: str, actor: Mapping[str, Any], authorized_root: str, scope: str) -> dict[str, Any]:
    """The exact approval object ``_approval_ok`` accepts for this plan, actor, root and scope.

    ``actor_identity_digest`` is ``content_digest(actor)``: the SHA-256 of the
    canonical JSON encoding (``phase2.validator.canonicalize``) of the executor
    identity object exactly as the guarded service built it for this call — the
    same value the CLI prints in the ``--approval -`` request.
    """
    return {"approved": True, "plan_digest": plan_digest,
            "actor_identity_digest": content_digest(dict(actor)),
            "authorized_root": authorized_root, "scope": scope}


def _approval_refusal(operation: str, approval: Mapping[str, Any] | None, plan_digest: str,
                      actor: Mapping[str, Any], authorized_root: str, scope: str) -> tuple[str, dict[str, Any]]:
    """Name every way ``approval`` falls short of ``_approval_ok`` and hand back the object that passes.

    The refusal is a discoverable path, not a secret check: the digest binds the
    approval to this executor, and ``approved`` is the external decision.
    """
    template = _approval_template(plan_digest, actor, authorized_root, scope)
    missing: list[str] = []
    unexpected: list[str] = []
    mismatched: list[str] = []
    if not isinstance(approval, Mapping):
        reasons = ["the approval is not a JSON object"]
    else:
        present = set(approval)
        missing = [key for key in _APPROVAL_KEYS if key not in present]
        unexpected = sorted(present - set(_APPROVAL_KEYS))
        mismatched = [key for key in _APPROVAL_KEYS if key in present and (
            approval[key] is not True if key == "approved" else approval[key] != template[key])]
        reasons = []
        if missing:
            reasons.append("missing keys: " + ", ".join(missing))
        if unexpected:
            reasons.append("unexpected keys: " + ", ".join(unexpected))
        if mismatched:
            reasons.append("keys that do not match this plan or actor: " + ", ".join(mismatched))
    next_step = ("write that object to a file outside the task and rerun with --approval <file>, or rerun with "
                 "--approval - to have the CLI print the same request on stderr and read the decision JSON from stdin")
    message = (
        f"{operation} approval refused ({'; '.join(reasons)}): the approval file must be a JSON object with exactly the "
        "five keys approved, plan_digest, actor_identity_digest, authorized_root, scope — approved is true, plan_digest is "
        "this plan's digest, authorized_root and scope are the plan's, and actor_identity_digest is content_digest(actor), "
        "the SHA-256 of the canonical JSON of the executor identity object as the CLI built it for this call ("
        f"{template['actor_identity_digest']}); example: {json.dumps(template, sort_keys=True)}; next: {next_step}")
    details = {"operation": operation, "required_keys": list(_APPROVAL_KEYS), "missing_keys": missing,
               "unexpected_keys": unexpected, "mismatched_keys": mismatched, "approval_template": template,
               "actor_identity_digest": template["actor_identity_digest"], "next": next_step}
    return message, details


def _actor_complete(actor: Mapping[str, Any] | None) -> bool:
    if not isinstance(actor, Mapping):
        return False
    required = ("session_id", "process_id", "process_start_time", "boot_generation", "budget_snapshot")
    return all(actor.get(key) not in (None, "") for key in required)


def _safe_action_digest(root: Path, action: Mapping[str, Any]) -> str | None:
    return _digest_path(root, str(action["path"]))


def _remove_recovery_file(root: Path, relative: str, expected: str | None) -> None:
    current = _safe_action_digest(root, {"path": relative})
    if current != expected:
        raise RuntimeIntegrityError(f"recovery CAS changed: {relative}")
    target = root / relative
    _guarded_path(target, root=root, allow_missing=True, require_regular=True)
    _guarded_path(target, root=root, allow_missing=True, require_regular=True)
    if target.exists():
        _guarded_path(target, root=root, allow_missing=False, require_regular=True)
        target.unlink()


def _preserve_recovery_record(root: Path, relative: str, *, stage: str) -> None:
    """Append the exact prior recovery record before replacing or deleting it."""
    source = root / relative
    _guarded_path(source, root=root, allow_missing=True, require_regular=True)
    _guarded_path(source, root=root, allow_missing=True, require_regular=True)
    if not source.exists():
        return
    _guarded_path(source, root=root, allow_missing=False, require_regular=True)
    raw = source.read_bytes()
    entry: dict[str, Any] = {
        "schema": "mutation-recovery-history", "version": "v1",
        "stage": stage, "path": relative,
        "raw_base64": base64.b64encode(raw).decode("ascii"),
        "raw_digest": content_digest(raw),
    }
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    if isinstance(parsed, dict):
        entry["record"] = copy.deepcopy(parsed)
        entry["record_digest"] = content_digest(parsed)
    history = root / _RECOVERY_HISTORY
    _guarded_path(history, root=root, allow_missing=True, require_regular=True)
    history_readback = _recovery_history_readback(root)
    sequence = len(history_readback["entries"]) + 1
    entry["sequence"] = sequence
    _guarded_path(history, root=root, allow_missing=True, require_regular=True)
    with history.open("ab") as handle:
        handle.write((canonicalize(entry) + "\n").encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def _record_apply_failure(
    root: Path, journal_path: Path, journal_value: dict[str, Any], *,
    operation: str, plan_digest: str | None, error: BaseException,
) -> None:
    """Write the durable fail-closed outcome of a failed guarded apply.

    The recovery marker and the ``needs_recovery`` journal are the outcome;
    preserving their prior bytes first is part of it, not a precondition.  A
    preservation that itself fails (for example an unreadable recovery
    history) is recorded verbatim in the marker's ``details.preserve_error``
    and the marker and journal are written regardless, so a failed apply
    never ends with nothing written.  This helper never raises: the caller
    re-raises the apply's own exception.
    """
    failure: dict[str, Any] = {
        "schema": "recovery", "version": "v1", "needs_recovery": True,
        "error": str(error), "operation": operation, "plan_digest": plan_digest,
    }
    preserve_errors: list[str] = []
    for relative, stage in ((_RECOVERY, "before-failure-marker"), (_JOURNAL, "before-failure-journal")):
        try:
            _preserve_recovery_record(root, relative, stage=stage)
        except BaseException as exc:
            preserve_errors.append(f"{relative} ({stage}): {type(exc).__name__}: {exc}")
    details: dict[str, Any] = {}
    if preserve_errors:
        details["preserve_error"] = "; ".join(preserve_errors)
    index_details = getattr(error, "index_stale_details", None)
    if isinstance(index_details, dict) and index_details:
        # A stale-INDEX failure carries the differing paths so the marker alone
        # already names which file a concurrent writer touched.
        details["index"] = copy.deepcopy(index_details)
    if details:
        failure["details"] = details
    marker_errors: list[str] = []
    try:
        _atomic_write(root / _RECOVERY, canonicalize(failure) + "\n")
    except BaseException as exc:
        marker_errors.append(f"{_RECOVERY}: {type(exc).__name__}: {exc}")
    journal_value["phase"] = "needs_recovery"
    journal_value["error"] = str(error) + (f"; recovery marker could not be written ({'; '.join(marker_errors)})" if marker_errors else "")
    try:
        _atomic_write(journal_path, canonicalize(journal_value) + "\n")
    except BaseException:
        pass


# The resume command of every guarded writer whose journal ``repair-apply`` and
# ``reindex-apply`` may find open.  Closed: an operation outside it has no hint.
_JOURNAL_RESUME_COMMANDS: dict[str, str] = {
    "source-rebaseline": "source-rebaseline --apply --plan-digest {plan_digest} --approval <approval newly signed for that plan_digest>",
}


def _foreign_journal_refusal(root: Path) -> dict[str, Any] | None:
    """Refuse a repair/reindex apply over another guarded writer's open journal.

    Such a journal is that writer's own to finish: taking it over would write a
    repair-kind receipt for a write it never made and lose the resume.  The
    refusal names the resume command and writes nothing.
    """
    journal, _error = _recovery_value(root, _JOURNAL)
    if journal is None:
        return None
    operation = journal.get("operation")
    if not isinstance(operation, str) or not operation or operation in {"repair-apply", "reindex-apply"}:
        return None
    template = _JOURNAL_RESUME_COMMANDS.get(operation)
    next_command = (template.format(plan_digest=journal.get("plan_digest")) if template is not None
                    else f"finish the {operation} apply with its own command first")
    return {
        "ok": False, "code": "RECOVERY_REQUIRED", "mutation_applied": False, "readback": False, "write_set": [],
        "message": (f"the open mutation journal belongs to `{operation}` (phase {journal.get('phase')}, "
                    f"plan_digest {journal.get('plan_digest')}); repair-apply and reindex-apply never take over another "
                    f"guarded write's journal; {next_command}; nothing was written"),
        "journal": {"operation": operation, "phase": journal.get("phase"), "plan_digest": journal.get("plan_digest"),
                    "root": journal.get("root")},
        "next_command": next_command,
    }


def _verified_replay(root: Path, plan: Mapping[str, Any], digest: str) -> dict[str, Any] | None:
    """Called under the writer lock after authorization. Never repair on a retry."""
    paths = [a["path"] for a in plan["system_set"] if a["action"] == "record-receipt"]
    if len(paths) != 1 or any(os.path.lexists(root / p) for p in (_RECOVERY, _JOURNAL, _CHILD_JOURNAL)):
        return None
    try:
        current = _readback_runtime_unlocked(root)
        # An interrupted apply can persist a receipt before final readback.
        # A later recovery must not retroactively turn it into a success.
        for entry in current["recovery_history"]["entries"]:
            record = entry.get("record")
            if isinstance(record, Mapping) and record.get("plan_digest") == digest:
                return None
        source, attempt = _repair_receipt_source(current)
        if source is None:
            return None
        source_digest = content_digest(source)
        stem = _repair_receipt_stem(plan["operation"], source_digest)
        if not _receipt_path_matches(paths[0], stem):
            return None
        original = ReceiptStore(root).read(Path(paths[0]).stem)
        result = original["result"]
        if (original not in current["receipts"] or original["kind"] != "repair"
                or original["receipt_id"] != Path(paths[0]).stem
                or original["task_id"] != current["contract"]["task_id"]
                or original["source_digest"] != source_digest or original.get("attempt_id") != attempt
                or original.get("identity") != source.get("actor", {})
                or original["epoch"] != current["state"]["epoch"]
                or result["ok"] is not True or result["mode"] != "W"
                or result["actor"] != original["identity"] or result["plan_digest"] != digest
                or any(result[k] != plan[k] for k in ("operation", "scope", "write_set", "canonical_snapshot_digest"))):
            return None
        return {"ok": True, "code": "OK", "mode": "W", "replayed": True,
                "receipt": original, "plan_digest": digest, "snapshot_id": current["snapshot_id"],
                "mutation_applied": False, "readback": True, "write_set": [], "system_set": []}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return None


def _receipt_path_matches(path: str, stem: str) -> bool:
    return re.fullmatch(rf"runtime/receipts/{re.escape(stem)}(?:-(?:[2-9]|[1-9][0-9]+))?\.json", path) is not None


def _apply_plan(
    root: Path,
    *,
    plan: Mapping[str, Any],
    plan_digest: str,
    approval: Mapping[str, Any] | None,
    actor: Mapping[str, Any],
    authorized_root: Path,
    operation: str,
) -> dict[str, Any]:
    try:
        _, _, root, authorized_root = _prepare_authorized_paths(root, authorized_root)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return {
            "ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc),
            "mutation_applied": False, "readback": False, "write_set": [],
        }
    candidate, error = _plan_digest(plan, plan_digest)
    if error:
        return {"ok": False, "code": error, "mutation_applied": False, "readback": False, "write_set": []}
    assert candidate is not None
    if candidate["operation"] != operation:
        return {"ok": False, "code": "SCHEMA_INVALID", "mutation_applied": False, "readback": False, "write_set": []}
    if candidate["root"] != str(root) or candidate["authorized_root"] != str(authorized_root):
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "mutation_applied": False, "readback": False, "write_set": []}
    if operation == "reindex-apply" and candidate["scope"] != "canonical-index":
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "mutation_applied": False, "readback": False, "write_set": []}
    if operation == "repair-apply" and candidate["scope"] != "task-root":
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "mutation_applied": False, "readback": False, "write_set": []}
    if not candidate["source_valid"]:
        return {"ok": False, "code": "RECOVERY_REQUIRED", "mutation_applied": False, "readback": False, "write_set": []}
    if not _approval_ok(approval, plan_digest, actor, candidate["authorized_root"], candidate["scope"]):
        # A refused approval is the one way out of a stale INDEX, so the refusal
        # itself names the exact object that passes (five keys, this call's
        # actor digest, an example) instead of a bare code.
        message, details = _approval_refusal(operation, approval, plan_digest, actor,
                                             candidate["authorized_root"], candidate["scope"])
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": message, "details": details,
                "mutation_applied": False, "readback": False, "write_set": []}
    try:
        write_set = [_validate_action(item, system=False, operation=operation) for item in candidate["write_set"]]
        system_set = [_validate_action(item, system=True, operation=operation) for item in candidate["system_set"]]
        if operation == "reindex-apply" and any(item["path"] != "INDEX" for item in write_set):
            raise RuntimeIntegrityError("reindex-apply write-set is broader than INDEX")
        _validate_root(root)
        with file_lock(root):
            # Another guarded writer's open journal is that writer's to finish:
            # refuse before any CAS check or write and name its resume command.
            foreign = _foreign_journal_refusal(root)
            if foreign is not None:
                return foreign
            current_files = _files(root)
            current_root_digest = _root_digest(root, current_files)
            if current_root_digest != candidate["root_digest"]:
                replay = _verified_replay(root, candidate, plan_digest)
                if replay is not None:
                    return replay
                return {"ok": False, "code": "CAS_CONFLICT", "mutation_applied": False, "readback": False, "write_set": []}
            for action in [*write_set, *system_set]:
                if _safe_action_digest(root, action) != action["expected_digest"]:
                    return {"ok": False, "code": "CAS_CONFLICT", "mutation_applied": False, "readback": False, "write_set": []}
            snapshot = _canonical_snapshot(root)
            if _canonical_snapshot_digest(snapshot) != candidate["canonical_snapshot_digest"]:
                return {"ok": False, "code": "CAS_CONFLICT", "mutation_applied": False, "readback": False, "write_set": []}
            contract_path = root / "task-contract.yaml"
            _guarded_path(contract_path, root=root, allow_missing=False, require_regular=True)
            if candidate["source_digest"] != content_digest(contract_path.read_bytes()):
                return {"ok": False, "code": "CAS_CONFLICT", "message": "canonical contract source digest changed", "mutation_applied": False, "readback": False, "write_set": []}
            fresh_report = repair_check(root)
            if content_digest(fresh_report) != candidate["source_report_digest"]:
                return {"ok": False, "code": "CAS_CONFLICT", "message": "repair source report changed", "mutation_applied": False, "readback": False, "write_set": []}
            expected_index = _index_value_for(root, snapshot)
            expected_manifest = _projection_manifest_value_for(root, snapshot)
            current_index = _read_json_object(root / "INDEX")
            current_manifest = _read_json_object(root / "runtime/state/projection-manifest.json")
            has_index_action = any(a["action"] == "rebuild-index" for a in write_set)
            has_manifest_action = any(a["action"] == "rebuild-projection-manifest" for a in write_set)
            has_receipt_action = any(a["action"] == "record-receipt" for a in system_set)
            has_journal_action = any(a["action"] == "journal-transaction" for a in system_set)
            has_clear_journal = any(a["action"] == "clear-journal" for a in system_set)
            if current_index != expected_index and not has_index_action:
                return {"ok": False, "code": "SCHEMA_INVALID", "message": "plan omits required INDEX reconciliation", "mutation_applied": False, "readback": False, "write_set": []}
            if operation == "reindex-apply" and current_manifest != expected_manifest:
                return {"ok": False, "code": "BLOCKED", "message": "reindex-apply cannot repair a stale projection manifest", "mutation_applied": False, "readback": False, "write_set": []}
            if current_manifest != expected_manifest and operation == "repair-apply" and not has_manifest_action:
                return {"ok": False, "code": "SCHEMA_INVALID", "message": "plan omits required projection-manifest reconciliation", "mutation_applied": False, "readback": False, "write_set": []}
            if has_manifest_action and current_manifest == expected_manifest:
                return {"ok": False, "code": "CAS_CONFLICT", "mutation_applied": False, "readback": False, "write_set": []}
            if has_receipt_action and not has_index_action:
                return {"ok": False, "code": "SCHEMA_INVALID", "message": "receipt-bearing plan must authorize final INDEX regeneration", "mutation_applied": False, "readback": False, "write_set": []}
            if (write_set or system_set) and (not has_journal_action or not has_clear_journal):
                return {"ok": False, "code": "SCHEMA_INVALID", "message": "guarded plan must declare journal transaction and cleanup", "mutation_applied": False, "readback": False, "write_set": []}
            if not write_set and not system_set:
                strict = _readback_runtime_unlocked(root)
                return {"ok": True, "code": "OK", "mode": "W", "plan_digest": plan_digest, "write_set": [], "receipt": None, "snapshot_id": strict["snapshot_id"], "mutation_applied": False, "readback": True}
            source_event, attempt_id = _repair_receipt_source(snapshot)
            if source_event is None:
                return {"ok": False, "code": "BLOCKED", "message": "canonical event stream is empty", "mutation_applied": False, "readback": False, "write_set": []}
            source_digest = content_digest(source_event)
            # Check the reserved slot before the first recovery or projection write.
            slots = [a["path"] for a in system_set if a["action"] == "record-receipt"]
            if slots != [_plan_receipt_path(root, operation, source_digest, attempt_id=attempt_id)]:
                return {"ok": False, "code": "SCHEMA_INVALID", "message": "invalid repair receipt slot",
                        "mutation_applied": False, "readback": False, "write_set": []}
            receipt_id = Path(slots[0]).stem
            journal_path = root / _JOURNAL
            journal_value = {
                "schema": "mutation-journal", "version": "v1", "phase": "prepared",
                "root": str(root), "operation": operation, "plan_digest": plan_digest,
                "before_digest": candidate["root_digest"],
                "previous_journal_digest": _digest_path(root, _JOURNAL),
                "previous_recovery_digest": _digest_path(root, _RECOVERY),
                "receipt_context": {
                    "source_digest": source_digest,
                    "attempt_id": attempt_id,
                    "actor": copy.deepcopy(dict(source_event.get("actor", {}))),
                    "plan_digest": plan_digest,
                    "canonical_snapshot_digest": candidate["canonical_snapshot_digest"],
                    "write_set": copy.deepcopy(write_set),
                },
            }
            try:
                _preserve_recovery_record(root, _JOURNAL, stage="before-apply")
                _preserve_recovery_record(root, _RECOVERY, stage="before-apply")
                _atomic_write(journal_path, canonicalize(journal_value) + "\n")
                if any(a["path"] == "runtime/state/projection-manifest.json" for a in write_set):
                    _atomic_write(root / "runtime/state/projection-manifest.json", _projection_bytes(expected_manifest))
                if has_index_action:
                    _atomic_write(root / "INDEX", _projection_bytes(_index_value_for(root, snapshot)))
                checked_before_receipt = _readback_runtime_unlocked(root)
                # The receipt is evidence of this guarded operation.  When a
                # dispatch exists, it is bound to that canonical event rather
                # than a later event that may not carry attempt_id.
                target_paths = [a["path"] for a in write_set]
                evidence = []
                for relative in target_paths:
                    target = root / relative
                    _guarded_path(target, root=root, allow_missing=True, require_regular=True)
                    if target.exists():
                        _guarded_path(target, root=root, allow_missing=False, require_regular=True)
                        digest = content_digest(target.read_bytes())
                    else:
                        digest = content_digest(b"")
                    evidence.append({"path": relative, "digest": digest, "readback_digest": digest, "kind": "readback"})
                receipt_result = {
                    "ok": True, "operation": operation, "mode": "W", "plan_digest": plan_digest,
                    "actor": copy.deepcopy(dict(source_event.get("actor", {}))), "scope": candidate["scope"],
                    "write_set": copy.deepcopy(write_set), "evidence": evidence,
                    "canonical_snapshot_digest": candidate["canonical_snapshot_digest"],
                    "pre_receipt_snapshot_id": checked_before_receipt["snapshot_id"],
                }
                journal_value["receipt_context"]["pre_receipt_snapshot_id"] = checked_before_receipt["snapshot_id"]
                journal_value["receipt_context"]["evidence"] = copy.deepcopy(evidence)
                _atomic_write(journal_path, canonicalize(journal_value) + "\n")
                receipt = build_receipt(
                    task_id=snapshot["contract"]["task_id"], epoch=snapshot["state"]["epoch"],
                    kind="repair", result=receipt_result, source_digest=source_digest,
                    receipt_id=receipt_id,
                    attempt_id=attempt_id,
                    identity=source_event.get("actor", {}),
                )
                receipt_store = ReceiptStore(root)
                receipt_path = root / slots[0]
                legacy_receipt_reused = False
                _guarded_path(receipt_path, root=root, allow_missing=True, require_regular=True)
                if receipt_path.exists():
                    # One pre-fix writer produced a valid repair receipt without
                    # the top-level attempt_id.  Reuse it only when its complete
                    # operation envelope matches this deterministic apply; do
                    # do not rewrite its bytes or recompute its historical digest.
                    prior_receipt = receipt_store.read(receipt_id)
                    replay_context = _legacy_repair_replay_context(
                        root, snapshot, checked_before_receipt, receipt, prior_receipt,
                    )
                    if legacy_repair_receipt_equivalent(
                        prior_receipt, receipt, replay_context=replay_context,
                    ) or (
                        "attempt_id" not in prior_receipt
                        and attempt_id is not None
                        and _legacy_repair_receipt_binding(
                            prior_receipt,
                            source_event=source_event,
                            attempt_id=attempt_id,
                            task_id=snapshot["contract"]["task_id"],
                            state=snapshot["state"],
                            replay_context=replay_context,
                            root=root,
                        )
                    ):
                        legacy_receipt_reused = "attempt_id" not in prior_receipt
                        receipt = prior_receipt
                    else:
                        raise RuntimeIntegrityError(
                            f"legacy receipt binding mismatch: {receipt_id}"
                        )
                else:
                    receipt_store.preflight(receipt)
                    receipt = receipt_store.write(receipt)
                if legacy_receipt_reused:
                    legacy_result = receipt.get("result")
                    if not isinstance(legacy_result, Mapping):
                        raise RuntimeIntegrityError("legacy repair receipt result is not an object")
                    journal_value["receipt_context"] = {
                        "source_digest": source_digest,
                        "attempt_id": attempt_id,
                        "actor": copy.deepcopy(dict(source_event.get("actor", {}))),
                        "plan_digest": legacy_result["plan_digest"],
                        "canonical_snapshot_digest": legacy_result["canonical_snapshot_digest"],
                        "pre_receipt_snapshot_id": legacy_result["pre_receipt_snapshot_id"],
                        "write_set": copy.deepcopy(legacy_result["write_set"]),
                        "evidence": copy.deepcopy(legacy_result["evidence"]),
                    }
                # Repair receipts are durable evidence and are intentionally
                # excluded from the task INDEX projection; this avoids making
                # the receipt digest self-referential while preserving strict
                # INDEX byte/readback verification.
                if has_index_action:
                    _atomic_write(root / "INDEX", _projection_bytes(_index_value_for(root, snapshot)))
                journal_value["phase"] = "written"
                _atomic_write(journal_path, canonicalize(journal_value) + "\n")
                checked = _readback_runtime_unlocked(root)
                if checked.get("snapshot_id") is None:
                    raise RuntimeIntegrityError("repair readback did not produce a snapshot")
                # Recovery facts are cleared only after strict canonical and
                # projection readback succeeds.  A failed readback leaves both
                # the journal and marker durable and blocks ordinary writers.
                # Preserve the newly written journal with the exact legacy
                # receipt tuple before cleanup.  This is the durable adapter
                # attestation used after the old receipt's bytes outlive the
                # recovery transaction and later execution records change INDEX.
                if legacy_receipt_reused:
                    _preserve_recovery_record(root, _JOURNAL, stage="before-clear")
                for action in system_set:
                    if action["action"] == "clear-recovery":
                        _remove_recovery_file(root, action["path"], action["expected_digest"])
                clear_journal = next(item for item in system_set if item["action"] == "clear-journal")
                _guarded_path(journal_path, root=root, allow_missing=True, require_regular=True)
                if clear_journal["path"] != _JOURNAL or not journal_path.exists():
                    raise RuntimeIntegrityError("journal cleanup path is not the declared transaction path")
                _guarded_path(journal_path, root=root, allow_missing=False, require_regular=True)
                journal_path.unlink()
                final = _readback_runtime_unlocked(root)
                return {
                    "ok": True, "code": "OK", "mode": "W", "plan_digest": plan_digest,
                    "write_set": copy.deepcopy(write_set), "system_set": copy.deepcopy(system_set),
                    "event": None, "receipt": receipt, "evidence": evidence,
                    "snapshot_id": final["snapshot_id"], "mutation_applied": True,
                    "readback": True, "pre_digest": candidate["root_digest"],
                    "post_digest": _root_digest(root),
                    "recovery_history": copy.deepcopy(final["recovery_history"]),
                    "recovery_history_digest": final["recovery_history"]["digest"],
                    "recovery_cleared": not _guarded_path(root / _RECOVERY, root=root, allow_missing=True, require_regular=True).exists() and not _guarded_path(root / _JOURNAL, root=root, allow_missing=True, require_regular=True).exists(),
                }
            except BaseException as exc:
                # Never roll back canonical facts or delete evidence.  The
                # marker and journal are the durable fail-closed outcome; a
                # failed preservation is recorded in the marker, not allowed to
                # keep it unwritten.
                _record_apply_failure(root, journal_path, journal_value, operation=operation, plan_digest=plan_digest, error=exc)
                raise
    except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
        return {"ok": False, "code": "BLOCKED", "message": str(exc), "mutation_applied": False, "readback": False, "write_set": []}


def repair_dry_run(root: str | Path, plan: Mapping[str, Any], plan_digest: str) -> dict[str, Any]:
    if not isinstance(plan, Mapping):
        return {"ok": False, "code": "SCHEMA_INVALID", "mutation_applied": False, "readback": False, "write_set": []}
    if not isinstance(plan.get("authorized_root"), str):
        return {"ok": False, "code": "SCHEMA_INVALID", "mutation_applied": False, "readback": False, "write_set": []}
    raw_path = Path(root).expanduser()
    try:
        raw_authorized = Path(plan["authorized_root"]).expanduser()
        _, _, path, authorized = _prepare_authorized_paths(raw_path, raw_authorized)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc), "mutation_applied": False, "readback": False, "write_set": []}
    value, error = _plan_digest(plan, plan_digest)
    if error:
        return {"ok": False, "code": error, "mutation_applied": False, "readback": False, "write_set": []}
    assert value is not None
    current = repair_check(path)
    if (value.get("root") != str(path)
            or value.get("authorized_root") != str(authorized)
            or value.get("root_digest") != current.get("root_digest")
            or value.get("source_report_digest") != content_digest(current)):
        return {"ok": False, "code": "DIGEST_MISMATCH", "mutation_applied": False, "readback": False, "write_set": []}
    expected = repair_fill_plan(path, current, authorized_root=authorized, operation=value["operation"])
    if expected.get("plan_digest") != plan_digest:
        return {"ok": False, "code": "DIGEST_MISMATCH", "mutation_applied": False, "readback": False, "write_set": []}
    return {"ok": True, "code": "OK", "mode": "DRY_RUN", "plan_digest": plan_digest, "write_set": copy.deepcopy(value.get("write_set", [])), "current": current, "mutation_applied": False, "readback": True}


def _repair_apply_guarded(
    root: str | Path,
    *,
    plan: Mapping[str, Any] | None = None,
    plan_digest: str | None = None,
    approval: Mapping[str, Any] | None = None,
    actor: Mapping[str, Any] | None = None,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    path = Path(root).expanduser()
    try:
        _, _, path, authorized = _prepare_authorized_paths(path, authorized_root)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc), "mutation_applied": False, "readback": False, "write_set": []}
    # Keep the old low-level compatibility refusal.  The guarded Phase 3
    # service is the only public writer and must supply a complete actor.
    if not _actor_complete(actor):
        return {"ok": False, "code": NOT_IMPLEMENTED, "message": "repair-apply requires the guarded service actor identity", "mutation_applied": False, "readback": True, "write_set": []}
    actor_value: dict[str, Any] = dict(actor or {})
    return _apply_plan(
        path, plan=plan or {}, plan_digest=plan_digest or "", approval=approval,
        actor=actor_value, authorized_root=authorized,
        operation="repair-apply",
    )


def _public_command_result(value: Mapping[str, Any], command: str, mode: str) -> dict[str, Any]:
    result = dict(value)
    result.setdefault("command", command)
    result.setdefault("mode", mode)
    result.setdefault("exit_code", 0 if result.get("ok") else 1)
    return result


def repair_apply(
    root: str | Path,
    *,
    plan: Mapping[str, Any] | None = None,
    plan_digest: str | None = None,
    approval: Mapping[str, Any] | None = None,
    actor: Mapping[str, Any] | None = None,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    """Apply an exact guarded repair plan through the public W entrypoint."""
    path = Path(root).expanduser()
    return _public_command_result(
        _repair_apply_guarded(
            path, plan=plan, plan_digest=plan_digest, approval=approval,
            actor=actor, authorized_root=authorized_root,
        ),
        "repair-apply", "W",
    )


def reindex_query(root: str | Path) -> dict[str, Any]:
    report = repair_check(root)
    return {"ok": bool(report["valid"]), "code": "OK" if report["valid"] else "BLOCKED", "mode": "Q", "report": report, "mutation_applied": False, "readback": True, "write_set": []}


def _reindex_apply_guarded(
    root: str | Path,
    *,
    mode: str = "Q",
    apply: bool = False,
    plan: Mapping[str, Any] | None = None,
    plan_digest: str | None = None,
    approval: Mapping[str, Any] | None = None,
    actor: Mapping[str, Any] | None = None,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    path = Path(root).expanduser()
    normalized_mode = mode.upper()
    if normalized_mode == "Q" and apply:
        return {"ok": False, "code": "SCHEMA_INVALID", "mode": "Q",
                "message": "Q-mode reindex is query-only; use mode='W' for apply",
                "mutation_applied": False, "readback": True, "write_set": []}
    try:
        _, _, path, authorized = _prepare_authorized_paths(path, authorized_root)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc), "mode": mode, "mutation_applied": False, "readback": False, "write_set": []}
    if normalized_mode == "Q" and not apply:
        return reindex_query(path)
    if not _actor_complete(actor):
        return {"ok": False, "code": NOT_IMPLEMENTED, "mode": mode, "message": "reindex-apply requires the guarded service actor identity", "mutation_applied": False, "readback": True, "write_set": []}
    actor_value: dict[str, Any] = dict(actor or {})
    return _apply_plan(
        path, plan=plan or {}, plan_digest=plan_digest or "", approval=approval,
        actor=actor_value, authorized_root=authorized,
        operation="reindex-apply",
    )


def reindex(root: str | Path, *, mode: str = "Q", apply: bool = False, **kwargs: Any) -> dict[str, Any]:
    """Preserve Q-mode query behavior and route W-mode through guarded apply."""
    path = Path(root).expanduser()
    normalized_mode = mode.upper()
    if normalized_mode == "Q" and apply:
        return _public_command_result(
            {"ok": False, "code": "SCHEMA_INVALID",
             "message": "Q-mode reindex is query-only; use mode='W' for apply",
             "mode": "Q", "mutation_applied": False, "readback": True,
             "write_set": []},
            "reindex", "Q",
        )
    if normalized_mode == "Q":
        return reindex_query(path)
    result = _reindex_apply_guarded(
        path, mode=normalized_mode, apply=True, **kwargs,
    )
    return _public_command_result(result, "reindex-apply", "W")


__all__ = [
    "NOT_IMPLEMENTED", "RepairReport", "reindex", "reindex_query", "repair_apply",
    "repair_check", "repair_dry_run", "repair_fill_plan",
]
