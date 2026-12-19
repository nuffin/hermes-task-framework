from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.repair import NOT_IMPLEMENTED, reindex, repair_apply
from phase2.runtime import (
    EventStore,
    MalformedEventError,
    PathSecurityError,
    RuntimeIntegrityError,
    _atomic_write,
    assert_safe_path,
    bootstrap_task,
    readback_runtime,
)
from phase2.validator import ValidationError, ValidationErrorCode, validate_document


def _event(event_id: str, payload: dict | None = None) -> dict:
    from phase2.runtime import _normalize_event, _replay_identity
    from phase2.validator import content_digest

    value = {
        "schema": "runtime-event", "version": "v1", "event_id": event_id,
        "task_id": "f3-task", "epoch": 0, "event_type": "CREATED",
        "occurred_at": "2026-01-01T00:00:00Z", "payload": payload or {},
    }
    value["source_digest"] = content_digest(_replay_identity(value))
    return _normalize_event(value)


def test_validator_rejects_artifact_path_traversal_before_runtime_use():
    value = _event("e-path", {"final_artifact_path": "../escape.txt"})
    with pytest.raises(ValidationError) as exc:
        validate_document("runtime-event", value)
    assert exc.value.code == ValidationErrorCode.PATH_ERROR.value


def test_raw_leaf_and_parent_symlinks_are_rejected_before_containment(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload").write_text("outside\n", encoding="utf-8")

    leaf = root / "leaf"
    leaf.symlink_to(outside / "payload")
    with pytest.raises(PathSecurityError):
        assert_safe_path(leaf, root=root, allow_missing=False, require_regular=True)

    parent = root / "parent"
    parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSecurityError):
        assert_safe_path(parent / "payload", root=root, allow_missing=False, require_regular=True)


def test_task_root_parent_symlink_is_rejected_without_following_it(tmp_path):
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(real_parent, target_is_directory=True)

    with pytest.raises(PathSecurityError):
        bootstrap_task(link_parent / "task", task_id="f3-task")


def test_event_evidence_raw_path_symlink_is_rejected(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="f3-task")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    evidence = root / "runtime" / "evidence" / "link.txt"
    evidence.symlink_to(outside)

    with pytest.raises(MalformedEventError):
        EventStore(root).append(_event("e1", {"evidence": [{"path": "runtime/evidence/link.txt"}]}))


def test_control_file_symlinks_fail_closed_through_the_per_path_guard(tmp_path):
    # Locks no longer scan the tree; a control file that is itself a link is
    # still refused, by the per-path guard at the moment it is read or written.
    root = tmp_path / "task"
    bootstrap_task(root, task_id="f3-task")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")

    events = root / "runtime" / "state" / "events.jsonl"
    original_events = events.read_bytes()
    events.unlink()
    events.symlink_to(outside)
    with pytest.raises(PathSecurityError):
        EventStore(root).append(_event("e1"))
    events.unlink()
    events.write_bytes(original_events)

    projection = root / "TASK.md"
    original_projection = projection.read_bytes()
    projection.unlink()
    projection.symlink_to(outside)
    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        readback_runtime(root)
    projection.unlink()
    projection.write_bytes(original_projection)

    receipt = root / "runtime" / "receipts" / "receipt-link.json"
    receipt.symlink_to(outside)
    with pytest.raises(PathSecurityError):
        readback_runtime(root)
    receipt.unlink()

    marker = root / ".mutation-journal.json"
    marker.symlink_to(outside)
    with pytest.raises(PathSecurityError):
        _atomic_write(marker, "{}\n")
    assert marker.is_symlink() and outside.read_text(encoding="utf-8") == "outside\n"


def test_repair_apply_and_w_mode_validate_paths_before_not_implemented(tmp_path):
    real = tmp_path / "real-task"
    bootstrap_task(real, task_id="f3-task")
    alias = tmp_path / "task-alias"
    alias.symlink_to(real, target_is_directory=True)

    applied = repair_apply(alias)
    assert applied["code"] == "TARGET_NOT_AUTHORIZED"
    assert applied["mutation_applied"] is False

    written = reindex(alias, mode="W")
    assert written["code"] == "TARGET_NOT_AUTHORIZED"
    assert written["code"] != NOT_IMPLEMENTED
