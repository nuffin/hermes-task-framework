"""Read-only repair and reindex boundaries for Phase 2.

Only Q-mode queries and deterministic plans exist here.  Applying a plan is an
explicit fail-closed contract and never creates a temp file, lease, event, or
receipt.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .runtime import (
    PathSecurityError,
    RuntimeIntegrityError,
    _assert_task_tree,
    _readback_runtime_unlocked,
    assert_safe_path,
    file_read_lock,
)
from .validator import content_digest
from scope import iter_scoped_paths

NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
_TRANSIENT_DIRS = frozenset({"cache", "tmp", "__pycache__", ".pytest_cache"})
_TRANSIENT_NAMES = frozenset({
    ".task-framework-runtime.lock", ".runtime.lock", ".mutation-journal.json",
    "needs_recovery.json",
})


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
        return {"root": self.root, "valid": self.valid, "findings": list(self.findings), "files": list(self.files), "contract_digest": self.contract_digest, "source_digest": self.source_digest, "root_digest": self.root_digest, "mutation_applied": self.mutation_applied}


def _files(root: Path) -> tuple[str, ...]:
    if root.is_symlink() or not root.exists():
        return ()
    try:
        assert_safe_path(root, allow_missing=False)
    except PathSecurityError:
        return ()
    result = []
    for path in iter_scoped_paths(root):
        if path.is_symlink():
            continue
        relative = path.relative_to(root)
        if (not path.is_file() or path.name in _TRANSIENT_NAMES
                or any(part in _TRANSIENT_DIRS for part in relative.parts)
                or any(part.startswith(".") and part.endswith(".tmp") for part in relative.parts)):
            continue
        result.append(str(relative))
    return tuple(sorted(result))


def _validate_root(path: Path) -> None:
    try:
        assert_safe_path(path, allow_missing=False)
        _assert_task_tree(path)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    if not path.is_dir():
        raise RuntimeIntegrityError(f"repair root must be a real directory: {path}")


def _root_digest(root: Path, files: tuple[str, ...] | None = None) -> str:
    names = files if files is not None else _files(root)
    return content_digest({name: content_digest((root / name).read_bytes()) for name in names})


def repair_check(root: str | Path) -> dict[str, Any]:
    path = Path(root).expanduser()
    findings: list[str] = []
    digest: str | None = None
    source_digest: str | None = None
    files: tuple[str, ...] = ()
    root_digest: str | None = None
    snapshot_id: str | None = None
    try:
        _validate_root(path)
        if (path / ".mutation-journal.json").is_file() or (path / "needs_recovery.json").is_file():
            raise RuntimeIntegrityError("recovery is required; repair check is fail-closed")
        with file_read_lock(path):
            snapshot = _readback_runtime_unlocked(path)
            digest = content_digest(snapshot["contract"])
            source_digest = content_digest((path / "task-contract.yaml").read_bytes())
            files = _files(path)
            root_digest = _root_digest(path, files)
            snapshot_id = snapshot.get("snapshot_id")
        valid = True
    except (OSError, RuntimeIntegrityError, ValueError) as exc:
        findings.append(str(exc))
        valid = False
        files = _files(path)
        root_digest = _root_digest(path, files) if path.exists() else None
    report = RepairReport(str(path), valid, tuple(findings), files, digest, source_digest, root_digest).as_dict()
    report["snapshot_id"] = snapshot_id
    return report


def repair_fill_plan(root: str | Path, check_report: Mapping[str, Any] | None = None) -> dict[str, Any]:
    report = dict(check_report or repair_check(root))
    actions: list[dict[str, Any]] = []
    if not report.get("valid"):
        actions.append({"operation": "inspect", "reason": "repair requires explicit review of findings", "findings": list(report.get("findings", []))})
    path = Path(root).expanduser()
    files = tuple(report.get("files", ()))
    plan: dict[str, Any] = {"schema": "repair-plan", "version": "v1", "mode": "PLAN", "root": str(path), "source_digest": report.get("source_digest", report.get("contract_digest")), "source_report_digest": content_digest(report), "root_digest": report.get("root_digest", _root_digest(path, files) if path.exists() else None), "source_valid": bool(report.get("valid")), "write_set": actions, "read_only": True, "mutation_applied": False}
    plan["plan_digest"] = content_digest(plan)
    return plan


def repair_dry_run(root: str | Path, plan: Mapping[str, Any], plan_digest: str) -> dict[str, Any]:
    value = dict(plan)
    supplied = value.pop("plan_digest", None)
    path = Path(root).expanduser()
    try:
        _validate_root(path)
    except RuntimeIntegrityError as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc), "mutation_applied": False, "readback": False, "write_set": []}
    current = repair_check(path)
    if supplied != plan_digest or content_digest(value) != plan_digest or value.get("root") != str(path) or value.get("root_digest") != _root_digest(path, tuple(current.get("files", ()))) or value.get("source_report_digest") != content_digest(current):
        return {"ok": False, "code": "DIGEST_MISMATCH", "mutation_applied": False, "readback": False, "write_set": []}
    return {"ok": True, "code": "OK", "mode": "DRY_RUN", "plan_digest": plan_digest, "write_set": copy.deepcopy(value.get("write_set", [])), "current": current, "mutation_applied": False, "readback": True}


def repair_apply(root: str | Path, *, plan: Mapping[str, Any] | None = None,
                 plan_digest: str | None = None, approval: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Validate a future repair plan, but never apply it in this release.

    The validation is still performed under the task lease so callers cannot
    approve a plan against one root snapshot and apply it to another.  A future
    implementation may add a journaled writer behind this boundary; this stub
    deliberately has no write-set side effects.
    """
    path = Path(root).expanduser()
    try:
        _validate_root(path)
    except RuntimeIntegrityError as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc), "mutation_applied": False, "readback": False, "write_set": []}
    if plan is None and plan_digest is None and approval is None:
        return {"ok": False, "code": NOT_IMPLEMENTED, "message": "repair --apply requires an explicit approved plan", "mutation_applied": False, "readback": False, "write_set": []}
    if not isinstance(plan, Mapping) or not plan_digest:
        return {"ok": False, "code": "SCHEMA_INVALID", "message": "apply requires plan and plan_digest", "mutation_applied": False, "readback": False, "write_set": []}
    candidate = dict(plan)
    embedded = candidate.pop("plan_digest", None)
    if embedded != plan_digest or content_digest(candidate) != plan_digest:
        return {"ok": False, "code": "DIGEST_MISMATCH", "mutation_applied": False, "readback": False, "write_set": []}
    if not isinstance(approval, Mapping) or approval.get("approved") is not True or approval.get("plan_digest") != plan_digest:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": "explicit approval bound to plan is required", "mutation_applied": False, "readback": False, "write_set": []}
    if candidate.get("schema") != "repair-plan" or candidate.get("version") != "v1" or candidate.get("mode") != "PLAN":
        return {"ok": False, "code": "SCHEMA_INVALID", "write_set": []}
    if candidate.get("read_only") is not True or candidate.get("mutation_applied") is not False:
        return {"ok": False, "code": "SCHEMA_INVALID", "write_set": []}
    write_set = candidate.get("write_set", [])
    if not isinstance(write_set, list):
        return {"ok": False, "code": "SCHEMA_INVALID", "write_set": []}
    if (path / ".mutation-journal.json").is_file() or (path / "needs_recovery.json").is_file():
        return {"ok": False, "code": "BLOCKED", "mutation_applied": False, "readback": False, "write_set": []}
    current = repair_check(path)
    if (candidate.get("root") != str(path)
            or candidate.get("root_digest") != current.get("root_digest")
            or candidate.get("source_report_digest") != content_digest(current)):
        return {"ok": False, "code": "CAS_CONFLICT", "mutation_applied": False, "readback": False, "write_set": []}
    for action in write_set:
        if (not isinstance(action, Mapping)
                or action.get("operation") not in {"write", "delete"}
                or not isinstance(action.get("path"), str)):
            return {"ok": False, "code": "SCHEMA_INVALID", "mutation_applied": False, "readback": False, "write_set": []}
        try:
            target = path / action["path"]
            assert_safe_path(target, root=path, allow_missing=True, require_regular=True)
        except (OSError, PathSecurityError):
            return {"ok": False, "code": "PATH_ESCAPE", "mutation_applied": False, "readback": False, "write_set": []}
    return {"ok": False, "code": NOT_IMPLEMENTED,
            "message": "repair --apply is reserved for a future journaled writer",
            "mode": "APPLY", "plan_digest": plan_digest,
            "write_set": copy.deepcopy(write_set), "mutation_applied": False,
            "readback": True}


def reindex_query(root: str | Path) -> dict[str, Any]:
    report = repair_check(root)
    return {"ok": bool(report["valid"]), "code": "OK" if report["valid"] else "BLOCKED", "mode": "Q", "report": report, "mutation_applied": False, "readback": True, "write_set": []}


def reindex(root: str | Path, *, mode: str = "Q", apply: bool = False, plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    path = Path(root).expanduser()
    try:
        _validate_root(path)
    except RuntimeIntegrityError as exc:
        return {"ok": False, "code": "TARGET_NOT_AUTHORIZED", "message": str(exc),
                "mode": mode, "mutation_applied": False, "readback": False, "write_set": []}
    if mode == "Q" and not apply:
        return reindex_query(path)
    return {"ok": False, "code": NOT_IMPLEMENTED, "mode": mode,
            "message": "reindex W-mode/apply is reserved for a future journaled writer",
            "mutation_applied": False, "readback": False, "write_set": []}


__all__ = ["NOT_IMPLEMENTED", "RepairReport", "reindex", "reindex_query", "repair_apply", "repair_check", "repair_dry_run", "repair_fill_plan"]
