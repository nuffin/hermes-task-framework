from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from phase2.receipts import (
    ReceiptConflictError,
    ReceiptIntegrityError,
    ReceiptStore,
    build_receipt,
)


def contract():
    return {
        "schema": "task-contract", "version": "v1", "task_id": "t-m", "title": "Mutation",
        "description": "test", "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0,
        "steps": ["s1"], "metadata": {"risk": "low"},
    }


def step_entries():
    return [{"step_id": "s1", "title": "Execute mutation step",
             "objective": "execute the mutation step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["mutation contract"],
             "outputs": ["mutation result"],
             "acceptance": ["mutation result is readable"]}]


def actor():
    return {"session_id": "s-a", "dispatch_id": "d-a"}


def evidence(service):
    path = service.root / "runtime" / "steps" / "s1" / "BRIEF.yaml"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return [{"schema": "evidence", "version": "v1", "evidence_id": "e1",
             "task_id": "t-m", "step_id": "s1", "epoch": 0, "kind": "readback",
             "path": "runtime/steps/s1/BRIEF.yaml", "digest": digest,
             "readback_digest": digest}]


def test_receipt_roundtrip_and_conflict(tmp_path):
    store = ReceiptStore(tmp_path)
    receipt = build_receipt(task_id="t", epoch=0, kind="bootstrap", result={"ok": True}, source_digest="a" * 64, receipt_id="r1", created_at="2026-01-01T00:00:00Z")
    assert store.write(receipt)["readback_digest"] == receipt["digest"]
    assert store.write(receipt)["receipt_id"] == "r1"
    changed = build_receipt(task_id="t", epoch=0, kind="bootstrap", result={"ok": False}, source_digest="a" * 64, receipt_id="r1", created_at="2026-01-01T00:00:00Z")
    with pytest.raises(ReceiptConflictError):
        store.write(changed)


def test_guarded_pipeline_completion_and_read_only_check(tmp_path):
    service = MutationService(tmp_path / "task")
    snapshot = service.bootstrap(contract(), steps=step_entries(), actor=actor())
    assert snapshot["state"]["execution_state"] == "PENDING"
    service.record_execution("SUCCEEDED", actor=actor(), expected_epoch=0, result_id="exec-1", evidence=evidence(service))
    service.record_review("ACCEPTED", actor=actor(), expected_epoch=0, result_id="review-1")
    before = {str(p.relative_to(service.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in service.root.rglob("*") if p.is_file()}
    result = service.completion_check()
    after = {str(p.relative_to(service.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in service.root.rglob("*") if p.is_file()}
    assert result["eligible"] is False
    assert result["completion_state"] == "AWAITING_CONFIRMATION"
    assert result["mutation_applied"] is False
    assert before == after


def test_reject_epoch_and_identity_without_mutation(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    before = {str(p.relative_to(service.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in service.root.rglob("*") if p.is_file()}
    with pytest.raises(MutationRejected) as identity_exc:
        service.record_execution("SUCCEEDED", actor={"session_id": ""}, expected_epoch=0, result_id="bad-identity")
    assert identity_exc.value.code == "IDENTITY_MISMATCH"
    assert {str(p.relative_to(service.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in service.root.rglob("*") if p.is_file()} == before
    with pytest.raises(MutationRejected) as exc:
        service.record_execution("SUCCEEDED", actor={"session_id": ""}, expected_epoch=9, result_id="bad")
    assert exc.value.code == "EPOCH_CONFLICT"
    after = {str(p.relative_to(service.root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in service.root.rglob("*") if p.is_file()}
    assert before == after


def test_reopen_advances_epoch_and_result_replay(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.record_execution("SUCCEEDED", actor=actor(), result_id="exec-1", evidence=evidence(service))
    first = service.readback()
    second = service.record_execution("SUCCEEDED", actor=actor(), result_id="exec-1", evidence=evidence(service))
    assert second["events"] == first["events"]
    reopened = service.transition("REOPENED", actor=actor(), expected_epoch=0, result_id="reopen-1")
    assert reopened["state"]["epoch"] == 1


def test_cli_contract_is_readback_only(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    assert service.completion_check()["mutation_applied"] is False


def test_receipt_types_and_digest_are_checked_on_write(tmp_path):
    store = ReceiptStore(tmp_path)
    receipt = build_receipt(task_id="t", epoch=0, kind="execution", result={"ok": True}, source_digest="a" * 64)
    invalid = dict(receipt, epoch=-1)
    invalid["digest"] = receipt["digest"]
    with pytest.raises(ReceiptIntegrityError):
        store.write(invalid)
