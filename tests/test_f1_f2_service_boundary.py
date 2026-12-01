from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase3 import GuardedMutationService, Phase3Error, validate_phase3_target


def contract():
    return {
        "schema": "task-contract", "version": "v1", "task_id": "boundary-task",
        "title": "Boundary", "description": "x", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["s1"],
    }


def step_entries():
    return [{"step_id": "s1", "title": "Execute boundary step",
             "objective": "execute the boundary step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["boundary contract"],
             "outputs": ["boundary result"],
             "acceptance": ["boundary result is readable"]}]


def actor(root: Path | None = None, suffix: str = "1"):
    value = {
        "session_id": f"session-{suffix}", "dispatch_id": f"dispatch-{suffix}",
        "process_id": f"process-{suffix}", "process_start_time": "start",
        "boot_generation": "boot", "provider": "provider", "model": "model",
        "resolver": "resolver", "budget_snapshot": {"tokens": 10},
    }
    if root is not None:
        value["task_root"] = str(root)
    return value


def snapshot(root: Path):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()
    }


def target(root: Path, *, operation: str = "read", capability: str = "task.read", scope: str = "task-runtime"):
    return {
        "schema": "typed-target", "version": "v1", "target_type": "file",
        "path": str(root / "runtime" / "evidence" / "result.txt"),
        "operation": operation, "capability": capability, "scope": scope,
    }


def test_phase3_target_allowlist_requires_capability_scope_and_excludes_delete(tmp_path):
    assert validate_phase3_target(target(tmp_path))["operation"] == "read"
    assert validate_phase3_target(target(tmp_path, operation="create", capability="task.write"))["capability"] == "task.write"
    for denied in (
        target(tmp_path, operation="delete"),
        target(tmp_path, capability="task.admin"),
        target(tmp_path, scope="global"),
    ):
        with pytest.raises(ValueError):
            validate_phase3_target(denied)


def test_direct_mutation_rejects_unallowlisted_target_without_event(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    before = snapshot(service.root)
    with pytest.raises(Phase3Error) as exc:
        service.dispatch(actor=actor(), result_id="dispatch-delete", target=target(service.root, operation="delete"))
    assert exc.value.code == "TARGET_NOT_AUTHORIZED"
    assert snapshot(service.root) == before
    assert service._read()["events"] == [service._read()["events"][0]]


def test_root_identity_and_legacy_writer_boundary_fail_closed(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    before = snapshot(service.root)
    with pytest.raises(Phase3Error) as exc:
        service.dispatch(actor=actor(tmp_path / "other"), result_id="wrong-root")
    assert exc.value.code == "TARGET_NOT_AUTHORIZED"
    with pytest.raises(Phase3Error) as exc:
        service.repair("apply")
    assert exc.value.code == "IDENTITY_MISMATCH"
    assert snapshot(service.root) == before


def test_mutation_result_requires_bound_receipt_and_canonical_readback(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    created = service.bootstrap(contract(), steps=step_entries(), actor=actor())
    assert created["readback"] is True
    receipt_path = service.root / "runtime" / "receipts" / f"{created['receipt']['receipt_id']}.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["readback_digest"] = "0" * 64
    receipt_path.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    with pytest.raises(Phase3Error) as exc:
        service.dispatch(actor=actor(), result_id="receipt-tamper")
    assert exc.value.code == "BLOCKED"
    assert (service.root / "needs_recovery.json").is_file()
    events_path = service.root / "runtime" / "state" / "events.jsonl"
    assert len(events_path.read_text(encoding="utf-8").splitlines()) == 1
