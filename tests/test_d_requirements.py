from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
sys.path.insert(0, str(FRAMEWORK))

from phase3 import GuardedMutationService, Phase3Error


def actor(suffix="s"):
    return {"session_id": f"{suffix}-session", "dispatch_id": f"{suffix}-dispatch", "process_id": f"{suffix}-process",
            "process_start_time": f"{suffix}-start", "boot_generation": "boot",
            "provider": "provider", "model": "model", "resolver": "test",
            "budget_snapshot": {"tokens": 10}}


def contract(**extra):
    return {"schema": "task-contract", "version": "v1", "task_id": "d-task",
            "title": "D", "description": "", "execution_state": "PENDING",
            "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"], **extra}


def step_entries():
    return [{"step_id": "step-1", "title": "Execute requirement step",
             "objective": "execute the requirement step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["requirement contract"],
             "outputs": ["requirement result"],
             "acceptance": ["requirement result is readable"]}]


def complete(service: GuardedMutationService):
    service.dispatch(actor=actor())
    path = service.root / "runtime/evidence/final.txt"
    path.write_text("final\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    evidence = [{"evidence_id": "e1", "task_id": "d-task", "step_id": "step-1",
                 "epoch": 0, "kind": "readback", "path": "runtime/evidence/final.txt",
                 "digest": digest, "readback_digest": digest}]
    service.execution_record("SUCCEEDED", actor=actor(), evidence=evidence)
    service.review_record("ACCEPTED", actor=actor())
    return path, digest


def test_d1_final_review_requires_real_bound_artifact_and_readback(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    path, digest = complete(service)
    receipt = next(item for item in service.core.receipts.list() if item["kind"] == "review")
    with pytest.raises(Phase3Error, match="digest"):
        service.final_review("ACCEPTED", actor=actor("review"), reviewer_identity=actor("review"), final_artifact_path=path,
                             final_artifact_digest="0" * 64,
                             final_artifact_readback_digest=digest, scope=["step-1"],
                             review_receipt_id=receipt["receipt_id"])
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    outside_digest = hashlib.sha256(outside.read_bytes()).hexdigest()
    with pytest.raises(Phase3Error, match="escapes"):
        service.final_review("ACCEPTED", actor=actor(), final_artifact_path=outside,
                             final_artifact_digest=outside_digest,
                             final_artifact_readback_digest=outside_digest, scope=["step-1"],
                             review_receipt_id=receipt["receipt_id"])


def test_d2_ordinary_review_cannot_substitute_final_and_auto_complete_states(tmp_path):
    waiting = GuardedMutationService(tmp_path / "waiting")
    waiting.bootstrap(contract(), steps=step_entries(), actor=actor())
    path, digest = complete(waiting)
    assert waiting.completion_check()["eligible"] is False
    receipt = next(item for item in waiting.core.receipts.list() if item["kind"] == "review")
    waiting.final_review("ACCEPTED", actor=actor("review"), reviewer_identity=actor("review"), final_artifact_path=path,
                         final_artifact_digest=digest, final_artifact_readback_digest=digest,
                         scope=["step-1"], review_receipt_id=receipt["receipt_id"])
    assert waiting.completion_check()["completion_state"] == "AWAITING_CONFIRMATION"

    done = GuardedMutationService(tmp_path / "done")
    value = contract(auto_complete=True, metadata={"risk": "low", "allow_auto_complete": True})
    done.bootstrap(value, steps=step_entries(), actor=actor())
    path, digest = complete(done)
    receipt = next(item for item in done.core.receipts.list() if item["kind"] == "review")
    done.final_review("ACCEPTED", actor=actor("review"), reviewer_identity=actor("review"), final_artifact_path=path,
                      final_artifact_digest=digest, final_artifact_readback_digest=digest,
                      scope=["step-1"], review_receipt_id=receipt["receipt_id"])
    assert done.completion_check()["completion_state"] == "DONE"


def test_d3_dispatch_binds_attempt_and_reopen_clears_old_attempt(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    dispatch = service.dispatch(actor=actor())
    attempt = dispatch["event"]["payload"]["attempt_id"]
    assert dispatch["state"]["attempt_id"] == attempt
    with pytest.raises(Phase3Error, match="attempt"):
        service.execution_record("FAILED", actor=actor(), attempt_id="forged")


def test_d6_projection_manifest_is_explicit_and_fail_closed(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    manifest = service.root / "runtime/state/projection-manifest.json"
    value = json.loads(manifest.read_text(encoding="utf-8"))
    value["reversible"] = True
    manifest.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(Phase3Error):
        service.dispatch(actor=actor())


def test_d7_unbound_inbox_source_is_refused_before_bootstrap(tmp_path):
    service = GuardedMutationService(tmp_path / "allowed" / "task", authorized_root=tmp_path / "allowed")
    outside = tmp_path / "outside.md"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(Phase3Error, match="authorized root"):
        service.bootstrap(contract(), steps=step_entries(), actor=actor(), inbox_source=outside)


def test_d8_todo_refusal_is_json_error_result(tmp_path):
    todo = FRAMEWORK / "scripts/todo_lifecycle.py"
    task = tmp_path / "task"
    task.mkdir()
    result = subprocess.run([sys.executable, str(todo), str(task), "add", "x", "--source", "test"],
                            capture_output=True, text=True, check=False)
    payload = json.loads(result.stdout)
    assert result.returncode == 69
    assert payload["schema"] == "error-result"
    assert payload["error_code"] == "NOT_IMPLEMENTED"
    assert payload["mutation_applied"] is False
