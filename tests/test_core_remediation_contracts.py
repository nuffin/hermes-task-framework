from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from phase2.receipts import RECEIPT_KINDS as RUNTIME_RECEIPT_KINDS
from phase2.validator import ValidationError, validate_policy
from phase3 import COMMANDS, command_contract, list_commands
from phase3.service import GuardedMutationService, Phase3Error
from schema import RECEIPT_KINDS, validate


def contract():
    return {
        "schema": "task-contract", "version": "v1", "task_id": "remediation",
        "title": "Remediation", "description": "test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "steps": ["step-1"],
    }


def step_entries():
    return [{"step_id": "step-1", "title": "Execute remediation step",
             "objective": "execute the remediation step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["remediation contract"],
             "outputs": ["remediation result"],
             "acceptance": ["remediation result is readable"]}]


def actor(suffix="1"):
    return {
        "session_id": f"session-{suffix}", "dispatch_id": f"dispatch-{suffix}",
        "process_id": f"process-{suffix}", "process_start_time": f"start-{suffix}",
        "boot_generation": f"boot-{suffix}", "provider": "provider",
        "model": "model", "resolver": "test", "budget_snapshot": {"tokens": 100},
    }


def tree_digest(root: Path):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def test_brief_source_bytes_are_immutable_across_runtime_projection(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    brief = service.root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    before = brief.read_bytes()
    service.transition("DISPATCHED", actor=actor(), result_id="dispatch")
    assert brief.read_bytes() == before
    assert service.readback()["canonical"]["runtime/steps/BRIEF.yaml"]["step-1"] == hashlib.sha256(before).hexdigest()


def test_replay_conflict_includes_identity_and_does_not_mutate(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.transition("DISPATCHED", actor=actor(), result_id="same")
    before = tree_digest(service.root)
    with pytest.raises(MutationRejected) as exc:
        service.transition("DISPATCHED", actor=actor("other"), result_id="same")
    assert exc.value.code == "REPLAY_CONFLICT"
    assert tree_digest(service.root) == before


def test_phase3_replay_conflict_checks_actor_identity(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="same")
    with pytest.raises(Phase3Error) as exc:
        service.dispatch(actor=actor("other"), result_id="same")
    assert exc.value.code == "REPLAY_CONFLICT"


def test_repair_apply_is_future_contract_and_policy_materializes_defaults(tmp_path):
    assert validate_policy({"schema": "task-contract", "version": "v1", "task_id": "t",
                            "execution_state": "PENDING", "acceptance_state": "PENDING",
                            "epoch": 0, "auto_complete": False})["final_review"] is True
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    from phase2.repair import NOT_IMPLEMENTED, repair_apply, repair_fill_plan
    plan = repair_fill_plan(service.root)
    before = tree_digest(service.root)
    result = repair_apply(service.root, plan=plan, plan_digest=plan["plan_digest"],
                          approval={"approved": True, "plan_digest": plan["plan_digest"]})
    assert result["code"] == NOT_IMPLEMENTED and not result["mutation_applied"]
    assert tree_digest(service.root) == before


def test_closed_late_result_is_quarantined_without_mutation(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    service.dispatch(actor=actor(), result_id="dispatch")
    evidence_path = service.root / "runtime" / "evidence" / "readback.txt"
    evidence_path.write_text("readback\n", encoding="utf-8")
    digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    evidence = [{"evidence_id": "e1", "task_id": "remediation", "step_id": "step-1",
                 "epoch": 0, "kind": "readback", "path": "runtime/evidence/readback.txt",
                 "digest": digest, "readback_digest": digest}]
    service.execution_record("SUCCEEDED", actor=actor(), result_id="execution", evidence=evidence)
    service.review_record("ACCEPTED", actor=actor(), result_id="review")
    before = tree_digest(service.root)
    late = {"result_id": "late", "status": "SUCCEEDED", "task_id": "remediation",
            "step_id": "step-1", "epoch": 0, "attempt_id": "attempt-1",
            "dispatch_id": "dispatch-1", "session_id": "session-1", "process_id": "process-1"}
    result = service.reconcile(late, actor=actor())
    assert result["code"] == "CLOSED_TASK"
    assert result["details"]["quarantined"] is True
    assert result["details"]["diagnostic_receipt"]["durable"] is False
    assert tree_digest(service.root) == before


def test_metadata_parse_failure_preserves_bytes_and_blocks_future_mutation(tmp_path):
    service = MutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    metadata = service.root / "metadata"
    metadata.write_bytes(b"{not-json\n")
    before = metadata.read_bytes()
    with pytest.raises(RuntimeError, match="metadata parse failed"):
        service.transition("DISPATCHED", actor=actor(), result_id="blocked")
    assert metadata.read_bytes() == before
    assert (service.root / ".mutation-journal.json").is_file()
    assert (service.root / "needs_recovery.json").is_file()
    with pytest.raises(MutationRejected) as exc:
        service.transition("DISPATCHED", actor=actor(), result_id="blocked-again")
    assert exc.value.code == "BLOCKED"


def test_guarded_service_marks_corrupt_metadata_recovery(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    metadata = service.root / "metadata"
    metadata.write_bytes(b"{broken")
    before = hashlib.sha256(metadata.read_bytes()).hexdigest()
    with pytest.raises(Phase3Error) as exc:
        service.dispatch(actor=actor(), result_id="blocked")
    assert exc.value.code == "BLOCKED"
    assert hashlib.sha256(metadata.read_bytes()).hexdigest() == before
    assert (service.root / ".mutation-journal.json").is_file()
    assert (service.root / "needs_recovery.json").is_file()


def test_every_registry_contract_is_schema_valid_without_reversing_planned_semantics():
    assert list_commands() == tuple(sorted(COMMANDS))
    for name in list_commands():
        contract_value = command_contract(name)
        validate(contract_value, "command-contract")
        assert contract_value["planned"] is True
        assert contract_value["implemented"] is COMMANDS[name].implemented
        assert contract_value["cli_available"] is COMMANDS[name].implemented


def test_receipt_kind_set_has_one_schema_authority():
    assert RUNTIME_RECEIPT_KINDS == frozenset(RECEIPT_KINDS)
    assert {spec.receipt_kind for spec in COMMANDS.values() if spec.receipt_kind} <= RUNTIME_RECEIPT_KINDS


def test_cli_generates_unique_identity_tuple_and_accepts_typed_evidence(tmp_path):
    from phase3.cli import _actor, _typed_evidence, build_parser

    parser = build_parser()
    args = parser.parse_args(["--root", str(tmp_path), "--session-id", "s", "--dispatch-id", "d", "--process-id", "p", "--process-start-time", "start", "--boot-generation", "boot", "--provider", "provider", "--model", "model", "--resolver", "resolver", "commands"])
    first = _actor(args)
    second = _actor(args)
    assert (first["process_id"], first["session_id"], first["dispatch_id"]) == (
        second["process_id"], second["session_id"], second["dispatch_id"]
    )
    assert _typed_evidence(['{"evidence_id":"e1"}']) == [{"evidence_id": "e1"}]
    assert first["identity_source"] == "explicit"
    with pytest.raises((TypeError, ValueError)):
        _typed_evidence(["plain-text-evidence"])
    incomplete = parser.parse_args(["--root", str(tmp_path), "--session-id", "only-session", "commands"])
    with pytest.raises(ValueError, match="requires all"):
        _actor(incomplete)


def test_completion_check_non_eligible_is_read_only_but_nonzero(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    result = service.completion_check()
    assert result["eligible"] is False
    assert result["mutation_applied"] is False
    assert result["exit_code"] != 0


def test_repair_apply_and_reindex_w_mode_do_not_create_writer_lease(tmp_path):
    from phase2.repair import reindex, repair_apply, repair_fill_plan
    from phase2.runtime import bootstrap_task

    root = tmp_path / "task"
    bootstrap_task(root, contract(), steps=step_entries())
    plan = repair_fill_plan(root)
    before = tree_digest(root)
    lease = tmp_path / ".task-framework-runtime.lock"
    lease_before = lease.read_bytes() if lease.exists() else None
    assert repair_apply(root, plan=plan, plan_digest=plan["plan_digest"],
                        approval={"approved": True, "plan_digest": plan["plan_digest"]})["code"] == "NOT_IMPLEMENTED"
    assert reindex(root, mode="W", apply=True)["code"] == "NOT_IMPLEMENTED"
    assert tree_digest(root) == before
    assert (lease.read_bytes() if lease.exists() else None) == lease_before


def test_policy_handoff_and_budget_are_checked_fail_closed():
    base = {"schema": "task-contract", "version": "v1", "task_id": "policy",
            "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0}
    assert validate_policy({**base, "budget": {"tokens": 1, "seconds": 2, "rounds": 0}})["budget"]["tokens"] == 1
    with pytest.raises(ValidationError):
        validate_policy({**base, "budget": {"tokens": -1}})
    with pytest.raises(ValidationError):
        validate_policy({**base, "handoff": {"bounded": False}})


def _complete_task(service, *, actor_offset=10):
    service.dispatch(actor=actor(str(actor_offset)), result_id=f"dispatch-{actor_offset}")
    evidence_path = service.root / "runtime" / "evidence" / "final.txt"
    evidence_path.write_text("final\n", encoding="utf-8")
    digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    evidence = [{"evidence_id": f"e-{actor_offset}", "task_id": "remediation",
                 "step_id": "step-1", "epoch": 0, "kind": "readback",
                 "path": "runtime/evidence/final.txt", "digest": digest,
                 "readback_digest": digest}]
    service.execution_record("SUCCEEDED", actor=actor(str(actor_offset + 1)),
                             result_id=f"execution-{actor_offset}", evidence=evidence)
    service.review_record("ACCEPTED", actor=actor(str(actor_offset + 2)),
                          result_id=f"review-{actor_offset}")
    return digest


def test_continuation_is_a_new_task_and_source_bytes_remain_unchanged(tmp_path):
    source = GuardedMutationService(tmp_path / "source")
    value = contract()
    value["auto_complete"] = True
    value["metadata"] = {"risk": "low", "allow_auto_complete": True}
    source.bootstrap(value, steps=step_entries(), actor=actor("0"))
    _complete_task(source)
    before = tree_digest(source.root)
    continued = source.continue_task(actor=actor("20"), expected_epoch=0,
                                     continues_from="remediation",
                                     new_root=tmp_path / "continuation")
    assert tree_digest(source.root) == before
    assert continued["contract"]["continues_from"] == "remediation"
    assert continued["contract"]["source_epoch"] == 0
    assert continued["contract"]["task_id"] != value["task_id"]
    assert continued["contract"]["epoch"] == 0
    assert continued["steps"]["step-1"]["task_id"] == continued["contract"]["task_id"]
    assert continued["steps"]["step-1"]["epoch"] == 0
    assert continued["steps"]["step-1"]["objective"] == step_entries()[0]["objective"]
    reopened = GuardedMutationService(tmp_path / "reopen")
    reopened.bootstrap(contract(), steps=step_entries(), actor=actor("30"))
    _complete_task(reopened, actor_offset=40)
    result = reopened.reopen(actor=actor("50"), expected_epoch=0,
                             continues_from="remediation", result_id="reopen")
    assert result["state"]["epoch"] == 1


def test_revision_request_and_final_review_bind_immutable_identity(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor("0"))
    digest = _complete_task(service)
    brief_sha = hashlib.sha256((service.root / "runtime/steps/step-1/BRIEF.yaml").read_bytes()).hexdigest()
    revision = service.revision_request(
        actor=actor("20"), step_id="step-1", attempt_id=service.core.readback()["state"]["attempt_id"],
        brief_sha=brief_sha, source_artifact_digest=digest,
        review_identity={"author_process_id": "author", "reviewer_process_id": "reviewer",
                         "author_session_id": "author-session", "reviewer_session_id": "reviewer-session",
                         "author_dispatch_id": "author-dispatch", "reviewer_dispatch_id": "reviewer-dispatch"},
        result_id="revision-2")
    assert revision["event"]["event_type"] == "REVISION_REQUESTED"
    assert revision["receipt"]["attempt_id"] == service.core.readback()["state"]["attempt_id"]
    assert revision["event"]["payload"]["brief_sha"] == brief_sha


def test_final_review_and_supersede_state_gates_are_public(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor("0"))
    with pytest.raises(Phase3Error) as exc:
        service.supersede(actor=actor("1"), expected_epoch=0,
                          supersedes="remediation", result_id="illegal")
    assert exc.value.code == "BLOCKED"
    _complete_task(service)
    review = next(item for item in service.core.receipts.list() if item["kind"] == "review")
    final = service.final_review("ACCEPTED", actor=actor("30"),
                                 final_artifact_digest=hashlib.sha256((service.root / "runtime/evidence/final.txt").read_bytes()).hexdigest(),
                                 final_artifact_path="runtime/evidence/final.txt",
                                 final_artifact_readback_digest=hashlib.sha256((service.root / "runtime/evidence/final.txt").read_bytes()).hexdigest(),
                                 scope=["step-1"],
                                 review_receipt_id=review["receipt_id"], reviewer_identity=actor("30"), result_id="final")
    assert final["receipt"]["kind"] == "final-review"
    assert service.completion_check()["eligible"] is True


def test_canonical_readback_rejects_unindexed_projection_files(tmp_path):
    service = GuardedMutationService(tmp_path / "task")
    service.bootstrap(contract(), steps=step_entries(), actor=actor())
    (service.root / "runtime" / "evidence" / "unbound.txt").write_text("audit\n", encoding="utf-8")
    with pytest.raises((RuntimeError, ValueError)):
        service.describe()


@pytest.mark.parametrize(("profile", "rounds", "required"),
                         (("standard", 1, 1), ("strict", 2, 2)))
def test_minimum_review_rounds_gate_completion(profile, rounds, required, tmp_path):
    service = GuardedMutationService(tmp_path / profile)
    value = contract()
    value.update({"execution_profile": profile, "review_rounds": rounds})
    service.bootstrap(value, steps=step_entries(), actor=actor("0"))
    _complete_task(service)
    if required == 2:
        service.review_record("ACCEPTED", actor=actor("30"), result_id="second-review")
    result = service.completion_check()
    assert result["minimum_reviews"] == required
    assert result["review_count"] >= required
