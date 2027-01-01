"""Refusals that name the way out and write nothing (audit tfa1: TF-G7 and TF-G11).

TF-G7: ``reindex-apply`` (and ``repair-apply`` through the same ``_apply_plan``)
refused a file approval with ``TARGET_NOT_AUTHORIZED`` and an empty message; the
five-key shape and the ``actor_identity_digest = content_digest(actor)`` binding
were discoverable only from the source.  The refusal now lists the exact five
keys, this call's actor digest, a ready example, and the ``--approval -`` path.

TF-G11: ``supersede --successor-root <missing>`` was refused ``BLOCKED`` only
after the guarded reader had created the successor directory with a journal and
a recovery marker — an undeclared write under ``mutation_applied: false``.  The
successor root is now checked (exists, canonical) before anything reads it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.repair import _approval_ok, _approval_refusal, repair_fill_plan  # noqa: E402
from phase2.validator import content_digest  # noqa: E402
from phase3.identity import build_identity  # noqa: E402
from phase3.service import GuardedMutationService, Phase3Error, invoke  # noqa: E402

CLI = ROOT / "skills" / "task-framework" / "scripts" / "cli.py"
VOLATILE = ("tmp", "cache")
FIVE_KEYS = ("approved", "plan_digest", "actor_identity_digest", "authorized_root", "scope")
ACTOR_FLAGS = ("--session-id", "s1", "--process-id", "p1", "--process-start-time", "1",
               "--boot-generation", "b1", "--model", "modelA", "--provider", "provA")


def contract(task_id: str) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id, "title": task_id,
            "description": "refusal paths", "execution_state": "PENDING", "acceptance_state": "PENDING",
            "epoch": 0, "auto_complete": False, "execution_profile": "fast", "review_rounds": 0,
            "final_review": False, "steps": [],
            "metadata": {"risk": "low", "allow_final_review_skip": True}}


def tree_bytes(root: Path) -> dict:
    """Every byte of a tree outside the volatile ``tmp/`` and ``cache/`` directories."""
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and not any(part in VOLATILE for part in path.relative_to(root).parts)}


def actor_for(root: Path) -> dict:
    return build_identity(root=str(root), session_id="s1", process_id="p1", process_start_time="1",
                          boot_generation="b1", provider="provA", model="modelA", explicit_authorized=False)


def bootstrapped(tmp_path: Path, task_id: str) -> tuple[GuardedMutationService, dict]:
    root = tmp_path / task_id
    service = GuardedMutationService(root, authorized_root=tmp_path)
    actor = actor_for(root)
    service.bootstrap(contract(task_id), actor=actor)
    return service, actor


def stale_plan(service: GuardedMutationService) -> tuple[dict, str]:
    """A stale INDEX (one unindexed file) and the ``reindex-apply`` plan that heals it."""
    (service.root / "stray.md").write_text("stray\n", encoding="utf-8")
    plan = repair_fill_plan(service.root, authorized_root=service.authorized_root, operation="reindex-apply")
    assert plan.get("ok") is not False, plan
    return plan, plan["plan_digest"]


def process(root: Path, authorized: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CLI), "--root", str(root), "--authorized-root", str(authorized), *args],
                          capture_output=True, text=True, check=False,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


def cancelled(tmp_path: Path, task_id: str = "superseded") -> tuple[GuardedMutationService, dict, int]:
    """A bootstrapped task abandoned once (a terminal state ``supersede`` accepts)."""
    service, actor = bootstrapped(tmp_path, task_id)
    service.abandon(actor=actor, expected_epoch=0, result_id="ab1", reason="tfx4d")
    return service, actor, service._mutation_read()["state"]["epoch"]


def refuse_supersede(service: GuardedMutationService, actor: dict, epoch: int, successor_root: Path) -> Phase3Error:
    with pytest.raises(Phase3Error) as info:
        service.supersede(actor=actor, expected_epoch=epoch, supersedes="superseded",
                          successor_task_id="next", successor_root=successor_root, result_id="sp2")
    return info.value


class TestReindexApplyApprovalRefusal:
    def test_missing_keys_refusal_names_five_keys_digest_and_example(self, tmp_path):
        service, actor = bootstrapped(tmp_path, "stale")
        plan, plan_digest = stale_plan(service)
        before = tree_bytes(service.root)
        result = service.reindex_apply(plan=plan, plan_digest=plan_digest, approval={"approved": True}, actor=actor)
        assert result["ok"] is False and result["code"] == "TARGET_NOT_AUTHORIZED"
        assert result["mutation_applied"] is False and result["readback"] is False and result["write_set"] == []
        message = result["message"]
        for key in FIVE_KEYS:
            assert key in message
        assert "content_digest(actor)" in message and "example:" in message and "--approval -" in message
        assert "missing keys: plan_digest, actor_identity_digest, authorized_root, scope" in message
        expected_digest = content_digest(service._identity(actor))
        assert expected_digest in message
        details = result["details"]
        assert details["required_keys"] == list(FIVE_KEYS)
        assert details["missing_keys"] == ["plan_digest", "actor_identity_digest", "authorized_root", "scope"]
        assert details["approval_template"] == {"approved": True, "plan_digest": plan_digest,
                                               "actor_identity_digest": expected_digest,
                                               "authorized_root": str(service.authorized_root), "scope": "canonical-index"}
        assert tree_bytes(service.root) == before

    @pytest.mark.parametrize("approval, fragment", [
        ({"approved": True, "plan_digest": "0" * 64, "actor_identity_digest": "0" * 64,
          "authorized_root": "/elsewhere", "scope": "canonical-index"},
         "keys that do not match this plan or actor: plan_digest, actor_identity_digest, authorized_root"),
        ({"approved": True, "note": "x"}, "unexpected keys: note"),
        ({"approved": 1}, "keys that do not match this plan or actor: approved"),
    ])
    def test_each_shortfall_is_named(self, tmp_path, approval, fragment):
        service, actor = bootstrapped(tmp_path, "stale")
        plan, plan_digest = stale_plan(service)
        result = service.reindex_apply(plan=plan, plan_digest=plan_digest, approval=approval, actor=actor)
        assert result["code"] == "TARGET_NOT_AUTHORIZED" and fragment in result["message"]

    def test_refused_example_passes_and_heals_the_index(self, tmp_path):
        service, actor = bootstrapped(tmp_path, "stale")
        plan, plan_digest = stale_plan(service)
        refused = service.reindex_apply(plan=plan, plan_digest=plan_digest, approval={"approved": True}, actor=actor)
        template = refused["details"]["approval_template"]
        assert _approval_ok(template, plan_digest, service._identity(actor), str(service.authorized_root), "canonical-index")
        applied = service.reindex_apply(plan=plan, plan_digest=plan_digest, approval=template, actor=actor)
        assert applied["ok"] is True and applied["readback"] is True and applied["mutation_applied"] is True
        assert service.reindex(mode="Q")["ok"] is True

    def test_shared_path_names_repair_apply_too(self):
        message, details = _approval_refusal("repair-apply", {"approved": True}, "a" * 64, {"session_id": "s"}, "/root", "task-root")
        assert message.startswith("repair-apply approval refused")
        assert details["operation"] == "repair-apply" and details["approval_template"]["scope"] == "task-root"
        for key in FIVE_KEYS:
            assert key in message

    def test_cli_refusal_then_its_template_file_is_accepted(self, tmp_path):
        root = tmp_path / "cli-stale"
        contract_file = tmp_path / "cli-stale.json"
        contract_file.write_text(json.dumps(contract("cli-stale")), encoding="utf-8")
        assert process(root, tmp_path, "bootstrap", str(contract_file)).returncode == 0
        (root / "stray.md").write_text("stray\n", encoding="utf-8")
        plan_file = tmp_path / "plan.json"
        plan_file.write_text(process(root, tmp_path, "repair-fill-plan", "--operation", "reindex-apply").stdout, encoding="utf-8")
        plan_digest = json.loads(plan_file.read_text(encoding="utf-8"))["plan_digest"]
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"approved": True}), encoding="utf-8")
        completed = process(root, tmp_path, *ACTOR_FLAGS, "reindex-apply", "--plan", str(plan_file),
                            "--plan-digest", plan_digest, "--approval", str(bad))
        assert completed.returncode == 2, completed.stdout
        result = json.loads(completed.stdout)
        assert result["code"] == "TARGET_NOT_AUTHORIZED" and result["write_set"] == [] and result["mutation_applied"] is False
        for key in FIVE_KEYS:
            assert key in result["message"]
        assert result["details"]["approval_template"]["plan_digest"] == plan_digest
        good = tmp_path / "good.json"
        good.write_text(json.dumps(result["details"]["approval_template"]), encoding="utf-8")
        completed = process(root, tmp_path, *ACTOR_FLAGS, "reindex-apply", "--plan", str(plan_file),
                            "--plan-digest", plan_digest, "--approval", str(good))
        assert completed.returncode == 0, completed.stdout
        assert json.loads(completed.stdout)["ok"] is True


class TestSupersedeSuccessorRefusal:
    def test_missing_successor_root_is_refused_with_zero_writes(self, tmp_path):
        service, actor, epoch = cancelled(tmp_path)
        before = tree_bytes(service.root)
        refusal = refuse_supersede(service, actor, epoch, tmp_path / "nope")
        assert refusal.code == "BLOCKED"
        message = str(refusal)
        assert f"successor root does not exist: {tmp_path / 'nope'}" in message
        assert "supersede refused before any write" in message
        assert "next: bootstrap the successor" in message
        assert "continues_from=superseded" in message and "source_task_id=superseded" in message
        assert refusal.details["source_artifact_digest"] in message
        assert refusal.details["successor_root"] == str(tmp_path / "nope")
        assert not (tmp_path / "nope").exists()
        assert tree_bytes(service.root) == before

    def test_invoke_result_declares_the_refusal(self, tmp_path):
        service, actor, epoch = cancelled(tmp_path)
        result = invoke(service, "supersede", actor=actor, expected_epoch=epoch, supersedes="superseded",
                        successor_task_id="next", successor_root=tmp_path / "nope", result_id="sp2")
        assert result["code"] == "BLOCKED" and result["exit_code"] == 13
        assert result["write_set"] == [] and result["mutation_applied"] is False and result["readback"] is False
        assert "successor root does not exist" in result["message"]
        assert not (tmp_path / "nope").exists()

    def test_empty_successor_directory_gets_no_recovery_facts(self, tmp_path):
        service, actor, epoch = cancelled(tmp_path)
        (tmp_path / "nope").mkdir()
        before = tree_bytes(service.root)
        refusal = refuse_supersede(service, actor, epoch, tmp_path / "nope")
        assert refusal.code == "BLOCKED"
        assert "successor root has no Phase 3 canonical task" in str(refusal)
        assert list((tmp_path / "nope").iterdir()) == []
        assert tree_bytes(service.root) == before

    def test_source_is_untouched_and_still_writable_after_the_refusal(self, tmp_path):
        service, actor, epoch = cancelled(tmp_path)
        refuse_supersede(service, actor, epoch, tmp_path / "nope")
        assert service.reindex(mode="Q")["ok"] is True
        service.reopen(actor=actor, expected_epoch=epoch, continues_from="superseded", result_id="ro1")
        assert service._mutation_read()["state"]["execution_state"] == "READY"

    def test_cli_refusal_has_empty_write_set_and_no_directory(self, tmp_path):
        root = tmp_path / "superseded"
        contract_file = tmp_path / "superseded.json"
        contract_file.write_text(json.dumps(contract("superseded")), encoding="utf-8")
        assert process(root, tmp_path, "bootstrap", str(contract_file)).returncode == 0
        assert process(root, tmp_path, *ACTOR_FLAGS, "abandon", "--expected-epoch", "0", "--result-id", "ab1",
                       "--reason", "tfx4d").returncode == 0
        completed = process(root, tmp_path, *ACTOR_FLAGS, "supersede", "--supersedes", "superseded",
                            "--successor-task-id", "next", "--successor-root", str(tmp_path / "nope"),
                            "--expected-epoch", "0", "--result-id", "sp2")
        assert completed.returncode == 13, completed.stdout
        result = json.loads(completed.stdout)
        assert result["code"] == "BLOCKED" and result["write_set"] == [] and result["mutation_applied"] is False
        assert "successor root does not exist" in result["message"]
        assert not (tmp_path / "nope").exists()
