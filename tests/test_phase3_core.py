from __future__ import annotations

import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

mutation_module = importlib.import_module("phase2.mutation")
runtime_module = importlib.import_module("phase2.runtime")
from phase3 import (
    GuardedMutationService,
    Phase3Error,
    invoke,
    list_commands,
    validate_registry,
)
from phase2.mutation import _event
from phase2.runtime import EventStore, RuntimeIntegrityError
from phase2.validator import content_digest


def contract():
    return {"schema": "task-contract", "version": "v1", "task_id": "p3", "title": "P3", "description": "x", "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "steps": ["s1"]}


def step_entries():
    return [{"step_id": "s1", "title": "Execute P3 step",
             "objective": "execute the P3 step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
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


def stale_index(service: GuardedMutationService):
    index_path = service.root / "INDEX"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["entries"].append("stale-projection.txt")
    index_path.write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")


def recovery_evidence(service: GuardedMutationService, *, marker=True, journal=True, reason="INDEX entries are stale"):
    if marker:
        (service.root / "needs_recovery.json").write_text(
            json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True,
                        "error": reason}, sort_keys=True) + "\n", encoding="utf-8"
        )
    if journal:
        (service.root / ".mutation-journal.json").write_text(
            json.dumps({"schema": "mutation-journal", "version": "v1",
                        "phase": "needs_recovery", "root": str(service.root),
                        "error": reason}, sort_keys=True) + "\n", encoding="utf-8"
        )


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


def test_abandon_repairs_index_only_recovery_through_canonical_event_and_receipt(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")

    index_path = service.root / "INDEX"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["entries"].append("stale-projection.txt")
    index_path.write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
    recovery = {"schema": "recovery", "version": "v1", "needs_recovery": True,
                "error": "INDEX entries are stale"}
    (service.root / "needs_recovery.json").write_text(
        json.dumps(recovery, sort_keys=True) + "\n", encoding="utf-8"
    )
    (service.root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1",
                    "phase": "needs_recovery", "root": str(service.root),
                    "error": "INDEX entries are stale"}, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result = service.abandon(actor=actor(), result_id="abandon-stale-index", reason="cancelled")
    assert result["mutation_applied"] is True
    assert result["readback"] is True
    assert result["event"]["event_type"] == "ABANDONED"
    assert result["receipt"]["source_digest"] == content_digest(result["event"])
    assert not (service.root / "needs_recovery.json").exists()
    assert not (service.root / ".mutation-journal.json").exists()
    readback = service._read()
    assert readback["state"]["execution_state"] == "CANCELLED"
    assert readback["index_valid"] is True

    replay = service.abandon(actor=actor(), result_id="abandon-stale-index", reason="cancelled")
    assert replay["code"] == "REPLAY_IDEMPOTENT"
    assert replay["mutation_applied"] is False


@pytest.mark.parametrize("mode", ["none", "marker", "journal", "both"])
def test_stale_index_requires_exact_marker_or_journal(tmp_path, mode):
    service = GuardedMutationService(tmp_path / mode)
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    stale_index(service)
    recovery_evidence(service, marker=mode in {"marker", "both"}, journal=mode in {"journal", "both"})
    before_events = service.core.events.read_events()

    result = invoke(service, "abandon", actor=actor(), result_id="abandon-matrix")
    assert result["readback"] is False if mode == "none" else result["readback"] is True
    if mode == "none":
        assert result["code"] == "BLOCKED"
        assert len(service.core.events.read_events()) == len(before_events)
        assert (service.root / "needs_recovery.json").is_file()
    else:
        assert result["mutation_applied"] is True
        assert result["event"]["event_type"] == "ABANDONED"
        assert not (service.root / "needs_recovery.json").exists()
        assert not (service.root / ".mutation-journal.json").exists()


def test_stale_index_wrong_recovery_reason_is_blocked(tmp_path):
    service = GuardedMutationService(tmp_path / "wrong-reason")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    stale_index(service)
    recovery_evidence(service, reason="INDEX contract digest mismatch")
    result = invoke(service, "abandon", actor=actor(), result_id="abandon-wrong-reason")
    assert result["code"] == "BLOCKED"
    assert result["mutation_applied"] is False
    assert not any(event["event_type"] == "ABANDONED" for event in service.core.events.read_events())
    assert json.loads((service.root / "needs_recovery.json").read_text(encoding="utf-8"))["error"] == "INDEX contract digest mismatch"


@pytest.mark.parametrize("new_status", ["cancelled", "failed"])
def test_legacy_status_does_not_receive_tolerant_abandon_capability(tmp_path, new_status):
    service = GuardedMutationService(tmp_path / new_status)
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    stale_index(service)
    recovery_evidence(service)
    result = invoke(service, "status", new_status=new_status, actor=actor(), result_id="legacy-status")
    assert result["code"] == "BLOCKED"
    assert result["mutation_applied"] is False
    assert not any(event["event_type"] == "ABANDONED" for event in service.core.events.read_events())


def test_event_store_has_no_public_stale_index_bypass(tmp_path):
    service = GuardedMutationService(tmp_path / "low-level")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    stale_index(service)
    recovery_evidence(service)
    event = _event("p3", 0, "ABANDONED", {"reason": "direct", "result_id": "direct"}, actor())
    store = EventStore(service.root)
    with pytest.raises(RuntimeIntegrityError):
        store.append(event, result_id="direct")
    with pytest.raises(RuntimeIntegrityError):
        store.append(event, result_id="direct", allow_stale_index=True)
    assert not any(item["event_type"] == "ABANDONED" for item in store.read_events())


@pytest.mark.parametrize("malformed", [
    [],
    {"contract_digest": "bad", "entries": {}, "digests": {}},
    {"contract_digest": "bad", "entries": [], "digests": []},
])
def test_malformed_index_is_structured_blocked_and_leaves_recovery_evidence(tmp_path, malformed):
    service = GuardedMutationService(tmp_path / "malformed")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    (service.root / "INDEX").write_text(json.dumps(malformed) + "\n", encoding="utf-8")
    result = invoke(service, "abandon", actor=actor(), result_id="abandon-malformed")
    assert result["code"] == "BLOCKED"
    assert result["mutation_applied"] is False
    assert not any(event["event_type"] == "ABANDONED" for event in service.core.events.read_events())
    assert (service.root / "needs_recovery.json").is_file()


def test_normal_abandon_is_canonical_and_idempotent(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    result = service.abandon(actor=actor(), result_id="abandon-1", reason="user requested")
    assert result["event"]["event_type"] == "ABANDONED"
    assert result["receipt"]["kind"] == "execution"
    assert result["state"]["execution_state"] == "CANCELLED"
    assert service.abandon(actor=actor(), result_id="abandon-1", reason="user requested")["code"] == "REPLAY_IDEMPOTENT"


def test_canonical_corruption_still_blocks_abandon(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    events_path = service.root / "runtime" / "state" / "events.jsonl"
    events_path.write_text(events_path.read_text(encoding="utf-8") + "not-json\n", encoding="utf-8")

    result = invoke(service, "abandon", actor=actor(), result_id="abandon-corrupt")
    assert result["code"] == "BLOCKED"
    assert result["mutation_applied"] is False
    assert "ABANDONED" not in events_path.read_text(encoding="utf-8")


def _instrument_mutation_order(service, monkeypatch, *, failure=None):
    order = []

    original_state_projections = runtime_module._write_state_projections

    def state_projections(root, state):
        order.append("reducer/state")
        return original_state_projections(root, state)

    monkeypatch.setattr(runtime_module, "_write_state_projections", state_projections)

    original_receipt_write = service.core.receipts.write

    def receipt_write(receipt):
        order.append("receipt")
        if failure == "receipt":
            raise OSError("injected receipt failure")
        return original_receipt_write(receipt)

    monkeypatch.setattr(service.core.receipts, "write", receipt_write)

    original_refresh_index = mutation_module._refresh_index

    def refresh_index(root):
        order.append("INDEX refresh")
        if failure == "index":
            raise OSError("injected INDEX refresh failure")
        return original_refresh_index(root)

    monkeypatch.setattr(mutation_module, "_refresh_index", refresh_index)

    def strict_readback():
        order.append("strict readback")
        if failure == "readback":
            raise OSError("injected strict readback failure")
        return service.core.__class__.readback(service.core)

    monkeypatch.setattr(service.core, "readback", strict_readback)

    original_cleanup = mutation_module._cleanup_recovery_evidence

    def cleanup(root):
        order.append("marker cleanup")
        if failure == "cleanup":
            raise OSError("injected marker cleanup failure")
        return original_cleanup(root)

    monkeypatch.setattr(mutation_module, "_cleanup_recovery_evidence", cleanup)
    return order


def _service_ready_for_order_test(tmp_path):
    service = GuardedMutationService(tmp_path / "ordered")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch-1")
    return service


def test_successful_mutation_has_receipt_bound_index_order_and_cleans_marker(tmp_path, monkeypatch):
    service = _service_ready_for_order_test(tmp_path)
    order = _instrument_mutation_order(service, monkeypatch)

    result = service.abandon(actor=actor(), result_id="ordered-abandon", reason="ordered test")

    assert result["mutation_applied"] is True
    assert order == ["reducer/state", "receipt", "INDEX refresh", "strict readback", "marker cleanup"]
    assert not (service.root / "needs_recovery.json").exists()
    assert not (service.root / ".mutation-journal.json").exists()


@pytest.mark.parametrize(
    ("failure", "expected_order"),
    [
        ("receipt", ["reducer/state", "receipt"]),
        ("index", ["reducer/state", "receipt", "INDEX refresh"]),
        ("readback", ["reducer/state", "receipt", "INDEX refresh", "strict readback"]),
        ("cleanup", ["reducer/state", "receipt", "INDEX refresh", "strict readback", "marker cleanup"]),
    ],
)
def test_mutation_order_failures_keep_recovery_evidence(tmp_path, monkeypatch, failure, expected_order):
    service = _service_ready_for_order_test(tmp_path)
    order = _instrument_mutation_order(service, monkeypatch, failure=failure)

    with pytest.raises(OSError, match="injected"):
        service.abandon(actor=actor(), result_id=f"ordered-{failure}", reason="fault injection")

    assert order == expected_order
    assert (service.root / "needs_recovery.json").is_file()
    assert (service.root / ".mutation-journal.json").is_file()
    assert service.core.events.read_events()[-1]["event_type"] == "ABANDONED"
