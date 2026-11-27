from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase3 import (
    GuardedMutationService,
    Phase3Error,
    invoke,
    list_commands,
    validate_registry,
)


def contract():
    return {"schema": "task-contract", "version": "v1", "task_id": "p3", "title": "P3", "description": "x", "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "steps": ["s1"]}


def step_entries():
    return [{"step_id": "s1", "title": "Execute P3 step",
             "objective": "execute the P3 step",
             "inputs": ["P3 task contract"],
             "outputs": ["P3 execution result"],
             "acceptance": ["P3 execution result is readable"]}]


def actor(suffix="1"):
    return {"session_id": f"s{suffix}", "dispatch_id": f"d{suffix}", "process_id": f"p{suffix}",
            "process_start_time": f"start-{suffix}", "boot_generation": "boot-1",
            "provider": "provider-1", "model": "model-1", "resolver": "test",
            "budget_snapshot": {"tokens": 100}}


def test_full_phase3_registry_validates_against_command_contract_v1():
    assert list_commands()
    assert validate_registry() == ()


def snap(root: Path):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


def test_unified_pipeline_and_completion(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    created = service.bootstrap(contract(), steps=step_entries(), actor=actor())
    assert created["mutation_applied"] is True and created["readback"] is True
    service.dispatch(actor=actor(), result_id="dispatch-1")
    evidence_path = service.root / "runtime" / "evidence" / "readback.txt"
    evidence_path.write_text("real readback\n", encoding="utf-8")
    evidence_digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    evidence = [{"evidence_id": "e1", "task_id": "p3", "step_id": "s1", "epoch": 0,
                 "kind": "readback", "path": "runtime/evidence/readback.txt",
                 "digest": evidence_digest, "readback_digest": evidence_digest}]
    execution = service.execution_record("SUCCEEDED", actor=actor(), result_id="execution-1", evidence=evidence)
    assert execution["state"]["execution_state"] == "SUCCEEDED"
    review = service.review_record("ACCEPTED", actor=actor(), result_id="review-1")
    assert review["state"]["acceptance_state"] == "ACCEPTED"
    assert service.completion_check()["eligible"] is False


def test_failed_success_and_legacy_refusal_are_noops(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    before = snap(service.root)
    result = invoke(service, "execution-record", status="SKIPPED", actor=actor(), result_id="bad")
    assert result["code"] == "BLOCKED" and result["exit_code"] == 13 and not result["mutation_applied"]
    assert snap(service.root) == before
    assert service.legacy_refusal("reset")["mutation_applied"] is False


def test_rework_has_attempt_and_old_receipt_is_immutable(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    dispatch = service.dispatch(actor=actor("author"), result_id="dispatch-rework")
    brief_sha = hashlib.sha256((service.root / "runtime/steps/s1/BRIEF.yaml").read_bytes()).hexdigest()
    result = service.review_record("REWORK_REQUIRED", actor=actor("review"), result_id="review-1", attempt_id=dispatch["state"]["attempt_id"], expected_epoch=0, continues_from="p3", step_id="s1", brief_sha=brief_sha, source_artifact_digest="a" * 64, reviewer_identity=actor("review"))
    assert result["state"]["acceptance_state"] == "PENDING"
    receipts = service.core.receipts.list()
    review_receipts = [receipt for receipt in receipts if receipt["kind"] == "review"]
    assert review_receipts[-1]["attempt_id"] == dispatch["state"]["attempt_id"]
    assert result["state"]["attempt_id"] != dispatch["state"]["attempt_id"]


def test_fake_completion_evidence_and_late_result_are_rejected_or_quarantined(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    with pytest.raises(Phase3Error):
        service.execution_record("SUCCEEDED", actor=actor(), result_id="bad", evidence=["runtime/evidence/fake.txt"])
    late = {"result_id": "late", "status": "SUCCEEDED", "task_id": "p3", "step_id": "s1",
            "epoch": 99, "attempt_id": "a1", "dispatch_id": "d1", "session_id": "s1", "process_id": "p1"}
    result = service.reconcile(late, actor=actor())
    assert result["code"] == "EPOCH_CONFLICT" and result["details"]["quarantined"]


def test_accept_is_not_dispatch_and_commit_failure_leaves_recovery_marker(tmp_path, monkeypatch):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    evidence_path = service.root / "runtime" / "steps" / "s1" / "BRIEF.yaml"
    digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    service.core.record_execution("SUCCEEDED", actor=actor(), result_id="exec",
                                  evidence=[{"schema": "evidence", "version": "v1", "evidence_id": "core",
                                             "task_id": "p3", "step_id": "s1", "epoch": 0,
                                             "kind": "readback", "path": "runtime/steps/s1/BRIEF.yaml",
                                             "digest": digest, "readback_digest": digest}])
    accepted = service.accept(actor=actor(), result_id="accept")
    assert accepted["event"]["event_type"] == "ACCEPTED"
    service = GuardedMutationService(tmp_path / "task-2")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch")
    original = service.core.receipts.write
    def fail(receipt):
        raise OSError("receipt backend unavailable")
    monkeypatch.setattr(service.core.receipts, "write", fail)
    with pytest.raises(OSError):
        service.abandon(actor=actor(), result_id="abandon")
    assert (service.root / "needs_recovery.json").is_file()
    monkeypatch.setattr(service.core.receipts, "write", original)


def test_identity_and_replay_gates_are_fail_closed(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    incomplete = {"session_id": "s", "dispatch_id": "d", "process_id": "p"}
    with pytest.raises(Phase3Error):
        service.bootstrap(contract(), steps=step_entries(), actor=incomplete)
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    replay = service.dispatch(actor=actor(), result_id="dispatch-1")
    assert replay["code"] == "REPLAY_IDEMPOTENT" and not replay["mutation_applied"]
