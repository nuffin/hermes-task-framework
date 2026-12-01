from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
sys.path.insert(0, str(FRAMEWORK))

from phase3 import GuardedMutationService
from phase3.cli import build_parser
from phase3.registry import COMMANDS


def actor(suffix: str) -> dict:
    return {
        "session_id": f"session-{suffix}", "dispatch_id": f"dispatch-{suffix}",
        "process_id": f"process-{suffix}", "process_start_time": f"start-{suffix}",
        "boot_generation": "boot-test", "provider": "provider-test",
        "model": "model-test", "resolver": "resolver-test",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract() -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": "cli-task",
        "title": "CLI task", "description": "test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"],
    }


def step_entries() -> list[dict]:
    return [{"step_id": "step-1", "title": "Execute CLI contract step",
             "objective": "execute the CLI contract step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["CLI contract"],
             "outputs": ["CLI contract result"],
             "acceptance": ["CLI contract result is readable"]}]


def complete_to_ordinary_review(service: GuardedMutationService) -> dict:
    dispatch = service.dispatch(actor=actor("author"), result_id="dispatch")
    artifact = service.root / "runtime" / "evidence" / "final.txt"
    artifact.write_text("final artifact\n", encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    evidence = [{
        "evidence_id": "e1", "task_id": "cli-task", "step_id": "step-1",
        "epoch": 0, "kind": "readback", "path": "runtime/evidence/final.txt",
        "digest": digest, "readback_digest": digest,
    }]
    service.execution_record("SUCCEEDED", actor=actor("worker"),
                             attempt_id=dispatch["state"]["attempt_id"],
                             result_id="execution", evidence=evidence)
    service.review_record("ACCEPTED", actor=actor("reviewer"),
                          attempt_id=dispatch["state"]["attempt_id"],
                          result_id="review")
    return {"path": artifact, "digest": digest,
            "receipt": next(r for r in service.core.receipts.list() if r["kind"] == "review")}


def test_registry_and_parser_have_exact_fail_closed_surface():
    parser = build_parser()
    choices = set(parser._subparsers._group_actions[0].choices)
    assert choices == {name for name, spec in COMMANDS.items() if spec.cli_available}
    assert all(not spec.cli_available for spec in COMMANDS.values()
               if spec.status == "NOT_IMPLEMENTED")
    assert all("name" in spec.contract() and "aliases" in spec.contract()
               and "readback" in spec.contract() for spec in COMMANDS.values())


def test_final_review_cli_reads_artifact_and_writes_receipt_then_completion(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor("bootstrap"))
    values = complete_to_ordinary_review(service)
    reviewer_json = json.dumps(actor("final"), separators=(",", ":"))
    command = [
        sys.executable, "-m", "phase3.cli", "--root", str(service.root),
        "--session-id", "session-final", "--dispatch-id", "dispatch-final",
        "--process-id", "process-final", "--process-start-time", "start-final",
        "--boot-generation", "boot-test", "--provider", "provider-test",
        "--model", "model-test", "--resolver", "resolver-test", "final-review",
        "ACCEPTED", "--final-artifact-path", "runtime/evidence/final.txt",
        "--final-artifact-digest", values["digest"],
        "--final-artifact-readback-digest", values["digest"],
        "--scope", json.dumps(["step-1"]),
        "--review-receipt-id", values["receipt"]["receipt_id"],
        "--reviewer-identity-json", reviewer_json, "--result-id", "final-cli",
    ]
    env = {**os.environ, "PYTHONPATH": str(FRAMEWORK)}
    completed = subprocess.run(command, cwd=FRAMEWORK, env=env, capture_output=True,
                               text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["event"]["event_type"] == "FINAL_REVIEW_RECORDED"
    assert payload["receipt"]["kind"] == "final-review"
    assert payload["receipt"]["readback_digest"] == payload["receipt"]["digest"]
    assert service.completion_check()["eligible"] is True


def test_cli_missing_identity_fails_before_mutation(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    before = sorted(service.root.rglob("*")) if service.root.exists() else []
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--root", str(service.root), "final-review", "ACCEPTED"])
    assert not service.root.exists() or sorted(service.root.rglob("*")) == before
