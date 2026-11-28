from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService
from phase2.repair import repair_check, repair_fill_plan
from phase3.service import GuardedMutationService, invoke
from phase2.runtime import readback_runtime
from phase2.validator import content_digest


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract(task_id: str = "repair-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Repair task", "description": "repair test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"],
    }


def steps() -> list[dict]:
    return [{"step_id": "step-1", "title": "step", "objective": "execute step",
             "inputs": ["input"], "outputs": ["output"],
             "acceptance": ["output is readable"]}]


def make_service(root: Path) -> GuardedMutationService:
    MutationService(root).bootstrap(contract(), steps=steps(), actor=actor("bootstrap"))
    return GuardedMutationService(root)


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and p.name not in {".task-framework-runtime.lock"}}


def apply(service: GuardedMutationService, plan: dict, *, name: str = "repair") -> dict:
    bound_actor = actor(name)
    bound_actor["task_root"] = str(service.root)
    return service.repair(
        "apply", plan=plan, plan_digest=plan["plan_digest"],
        approval={"approved": True, "plan_digest": plan["plan_digest"],
                  "actor_identity_digest": content_digest(bound_actor),
                  "authorized_root": str(service.authorized_root), "scope": plan["scope"]},
        actor=bound_actor,
    )


def test_fill_plan_distinguishes_stale_index_and_missing_output_entries(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    output = root / "output" / "docs"
    output.mkdir(parents=True, exist_ok=True)
    (output / "new.md").write_text("new\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")

    report = repair_check(root)
    plan = repair_fill_plan(root, report, authorized_root=root.parent)
    assert report["source_valid"] is True
    assert any(item["code"] == "INDEX_DRIFT" for item in report["findings_detail"])
    assert "output/docs/new.md" not in index["entries"]
    assert [item["path"] for item in plan["write_set"]] == ["INDEX"]
    assert all(item["inspect_only"] for item in plan["findings"] if item.get("inspect_only"))


def test_valid_plan_digest_apply_receipt_readback_and_recovery_cleanup(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    (root / "output").mkdir(exist_ok=True)
    (root / "output" / "artifact.txt").write_text("artifact\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"].remove("runtime/steps/step-1/LOG.md")
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True}) + "\n", encoding="utf-8")
    (root / ".mutation-journal.json").write_text(json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n", encoding="utf-8")

    plan = repair_fill_plan(root, authorized_root=root.parent)
    assert len(plan["plan_digest"]) == 64
    result = apply(service, plan)
    assert result["code"] == "OK"
    assert result["mutation_applied"] is True
    assert result["readback"] is True
    assert result["receipt"]["kind"] == "repair"
    assert result["receipt"]["readback_digest"] == result["receipt"]["digest"]
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert service.describe()["snapshot"]["state"]["execution_state"] == "PENDING"
    assert readback_runtime(root)["snapshot_id"] == result["snapshot_id"]


@pytest.mark.parametrize("kind", ["bad-digest", "unknown-action", "external-action", "symlink-action"])
def test_invalid_plan_is_zero_ordinary_writes(tmp_path, kind):
    root = tmp_path / "task"
    service = make_service(root)
    (root / "output").mkdir(exist_ok=True)
    (root / "output" / "artifact.txt").write_text("artifact\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    candidate = copy.deepcopy(plan)
    if kind == "bad-digest":
        supplied = "0" * 64
    else:
        action = candidate["write_set"][0]
        if kind == "unknown-action":
            action["action"] = "delete-task"
        elif kind == "external-action":
            action["path"] = "repos/escape"
        else:
            link = root / "output" / "link"
            link.symlink_to(root / "INDEX")
            action["path"] = "output/link"
        candidate["plan_digest"] = hashlib.sha256(json.dumps({k: candidate[k] for k in candidate if k != "plan_digest"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        supplied = candidate["plan_digest"]
    before = snapshot(root)
    invalid_actor = actor("invalid")
    invalid_actor["task_root"] = str(root)
    result = service.repair("apply", plan=candidate, plan_digest=supplied, approval={"approved": True, "plan_digest": supplied, "actor_identity_digest": content_digest(invalid_actor), "authorized_root": str(root.parent), "scope": candidate["scope"]}, actor=invalid_actor)
    assert result["mutation_applied"] is False
    assert snapshot(root) == before


def test_reindex_apply_only_writes_index_and_excludes_external_boundaries(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    external = root / "repos" / "checkout"
    external.mkdir(parents=True, exist_ok=True)
    external_file = external / "do-not-write.txt"
    external_file.write_text("external\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    reindex_actor = actor("reindex")
    reindex_actor["task_root"] = str(root)
    result = service.reindex(mode="W", plan=plan, plan_digest=plan["plan_digest"], approval={"approved": True, "plan_digest": plan["plan_digest"], "actor_identity_digest": content_digest(reindex_actor), "authorized_root": str(root.parent), "scope": plan["scope"]}, actor=reindex_actor)
    assert result["code"] == "OK"
    assert [item["path"] for item in result["write_set"]] == ["INDEX"]
    assert external_file.read_text(encoding="utf-8") == "external\n"
    assert "repos/checkout/do-not-write.txt" not in json.loads((root / "INDEX").read_text(encoding="utf-8"))["entries"]


def test_recovery_incomplete_is_structured_and_does_not_clear_marker(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    marker = root / "needs_recovery.json"
    marker.write_text("not-json\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    result = apply(service, plan)
    assert result["mutation_applied"] is False
    assert result["code"] in {"RECOVERY_REQUIRED", "TARGET_NOT_AUTHORIZED", "BLOCKED"}
    assert marker.exists()
