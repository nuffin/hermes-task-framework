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

from phase2.mutation import _canonical_child_task_id_exists
from phase2.repair import repair_dry_run, repair_fill_plan
from phase2.runtime import PathSecurityError, bootstrap_task, compare_and_swap
from phase3.service import GuardedMutationService, Phase3Error


def contract(task_id: str = "v5-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "v5 remediation", "description": "guard regression",
        "execution_state": "PENDING", "acceptance_state": "PENDING",
        "epoch": 0, "steps": ["step-1"],
    }


def step_entries() -> list[dict]:
    return [{
        "step_id": "step-1", "title": "Step", "objective": "execute",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input"], "outputs": ["output"],
        "acceptance": ["output is readable"],
    }]


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": "start",
        "boot_generation": "boot", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 10}, "identity_source": "explicit",
    }


def make_task(root: Path) -> None:
    bootstrap_task(root, contract(), steps=step_entries())


def refuse_sentinel_reads(monkeypatch: pytest.MonkeyPatch, sentinel: Path) -> None:
    original = Path.read_bytes

    def guarded(path: Path, *args, **kwargs):
        if path.is_symlink() and path.resolve(strict=False) == sentinel:
            raise AssertionError(f"sentinel was read through symlink: {path}")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded)


def test_compare_and_swap_guards_symlink_before_metadata_read_or_write(tmp_path, monkeypatch):
    root = tmp_path / "task"
    make_task(root)
    sentinel = tmp_path / "outside-cas.json"
    sentinel.write_bytes(b'{"outside":true}\n')
    alias = root / "cas.json"
    alias.symlink_to(sentinel)
    refuse_sentinel_reads(monkeypatch, sentinel)

    with pytest.raises(PathSecurityError):
        compare_and_swap(alias, {"outside": True}, {"outside": False})

    assert sentinel.read_bytes() == b'{"outside":true}\n'


def test_direct_repair_root_aliases_refuse_without_a_plan_and_real_dry_run_succeeds(tmp_path):
    root = tmp_path / "task"
    make_task(root)
    alias = tmp_path / "task-alias"
    alias.symlink_to(root, target_is_directory=True)

    refused_plan = repair_fill_plan(alias, authorized_root=tmp_path)
    assert refused_plan["ok"] is False
    assert refused_plan["code"] == "TARGET_NOT_AUTHORIZED"
    assert "plan_digest" not in refused_plan
    assert refused_plan["write_set"] == []

    refused_dry_run = repair_dry_run(alias, refused_plan, "0" * 64)
    assert refused_dry_run["ok"] is False
    assert refused_dry_run["code"] == "TARGET_NOT_AUTHORIZED"
    assert refused_dry_run["mutation_applied"] is False
    assert refused_dry_run["write_set"] == []

    plan = repair_fill_plan(root, authorized_root=tmp_path)
    dry_run = repair_dry_run(root, plan, plan["plan_digest"])
    assert dry_run["ok"] is True
    assert dry_run["code"] == "OK"
    assert dry_run["mutation_applied"] is False


@pytest.mark.parametrize("relative", ["task-contract.yaml", "runtime/state/events.jsonl"])
def test_phase3_canonical_property_guards_sentinel_paths(tmp_path, monkeypatch, relative):
    root = tmp_path / "task"
    make_task(root)
    sentinel = tmp_path / "outside-canonical-sentinel"
    sentinel.write_bytes(b"CANONICAL-SENTINEL\n")
    target = root / relative
    target.unlink()
    target.symlink_to(sentinel)
    refuse_sentinel_reads(monkeypatch, sentinel)

    assert GuardedMutationService(root).canonical is False
    assert sentinel.read_bytes() == b"CANONICAL-SENTINEL\n"


def _fake_snapshot() -> dict:
    return {
        "contract": {"task_id": "v5-task", "steps": ["step-1"]},
        "state": {
            "epoch": 0, "execution_state": "RUNNING",
            "attempt_id": "attempt-1",
        },
    }


def test_phase3_review_record_guards_brief_before_digest_read(tmp_path, monkeypatch):
    root = tmp_path / "task"
    make_task(root)
    service = GuardedMutationService(root)
    service._mutation_read = _fake_snapshot  # type: ignore[method-assign]
    sentinel = tmp_path / "outside-review-brief"
    sentinel.write_bytes(b"REVIEW-SENTINEL\n")
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    brief.unlink()
    brief.symlink_to(sentinel)
    refuse_sentinel_reads(monkeypatch, sentinel)

    with pytest.raises(Phase3Error) as exc:
        service.review_record(
            "REWORK_REQUIRED", actor=actor("review"), expected_epoch=0,
            attempt_id="attempt-1", continues_from="v5-task", step_id="step-1",
            brief_sha="0" * 64, source_artifact_digest="1" * 64,
            reviewer_identity=actor("reviewer"),
        )
    assert exc.value.code == "DIGEST_MISMATCH"
    assert sentinel.read_bytes() == b"REVIEW-SENTINEL\n"


def test_phase3_revision_request_guards_brief_before_digest_read(tmp_path, monkeypatch):
    root = tmp_path / "task"
    make_task(root)
    service = GuardedMutationService(root)
    service._mutation_read = _fake_snapshot  # type: ignore[method-assign]
    sentinel = tmp_path / "outside-revision-brief"
    sentinel.write_bytes(b"REVISION-SENTINEL\n")
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    brief.unlink()
    brief.symlink_to(sentinel)
    refuse_sentinel_reads(monkeypatch, sentinel)
    review_identity = {
        "author_process_id": "author-process", "reviewer_process_id": "reviewer-process",
        "author_session_id": "author-session", "reviewer_session_id": "reviewer-session",
        "author_dispatch_id": "author-dispatch", "reviewer_dispatch_id": "reviewer-dispatch",
    }

    with pytest.raises(Phase3Error) as exc:
        service.revision_request(
            actor=actor("revision"), step_id="step-1", attempt_id="attempt-1",
            brief_sha="0" * 64, source_artifact_digest="1" * 64,
            review_identity=review_identity,
        )
    assert exc.value.code == "DIGEST_MISMATCH"
    assert sentinel.read_bytes() == b"REVISION-SENTINEL\n"


def test_cli_reindex_rejects_configured_symlink_root_before_traversal(tmp_path):
    real_root = tmp_path / "real-root"
    make_task(real_root)
    alias = tmp_path / "configured-root"
    alias.symlink_to(real_root, target_is_directory=True)
    env = os.environ.copy()
    env["HERMES_TASKS_ROOT"] = str(alias)
    env["HERMES_HOME"] = str(tmp_path / "hermes-home")
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    result = subprocess.run(
        [sys.executable, str(FRAMEWORK / "scripts" / "manage_task.py"), "reindex"],
        cwd=str(FRAMEWORK), env=env, capture_output=True, text=True, check=False,
    )
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert result.returncode != 0
    assert payload["code"] == "TARGET_NOT_AUTHORIZED"
    assert payload["mutation_applied"] is False
    assert payload["write_set"] == []


def test_cli_reindex_rejects_configured_regular_file_root_structured(tmp_path):
    configured_root = tmp_path / "configured-root-file"
    configured_root.write_text("not a task directory\n", encoding="utf-8")
    env = os.environ.copy()
    env["HERMES_TASKS_ROOT"] = str(configured_root)
    env["HERMES_HOME"] = str(tmp_path / "hermes-home")
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    result = subprocess.run(
        [sys.executable, str(FRAMEWORK / "scripts" / "manage_task.py"), "reindex"],
        cwd=str(FRAMEWORK), env=env, capture_output=True, text=True, check=False,
    )
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert result.returncode != 0
    assert payload["code"] == "TARGET_NOT_AUTHORIZED"
    assert payload["mutation_applied"] is False
    assert payload["write_set"] == []


def test_child_discovery_guards_subtasks_candidate_and_contract(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.yaml"
    sentinel.write_bytes(b"OUTSIDE-CHILD\n")

    subtasks_alias = parent / "subtasks"
    subtasks_alias.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSecurityError):
        _canonical_child_task_id_exists({}, parent, "child")

    subtasks_alias.unlink()
    subtasks = parent / "subtasks"
    subtasks.mkdir()
    candidate_alias = subtasks / "candidate"
    candidate_alias.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSecurityError):
        _canonical_child_task_id_exists({}, parent, "child")

    candidate_alias.unlink()
    candidate = subtasks / "candidate"
    candidate.mkdir()
    contract_alias = candidate / "task-contract.yaml"
    contract_alias.symlink_to(sentinel)
    with pytest.raises(PathSecurityError):
        _canonical_child_task_id_exists({}, parent, "child")

    assert sentinel.read_bytes() == b"OUTSIDE-CHILD\n"
