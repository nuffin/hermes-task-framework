from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
sys.path.insert(0, str(FRAMEWORK))

from phase2.mutation import MutationRejected, MutationService
from phase2.runtime import RuntimeIntegrityError, bootstrap_task, readback_runtime
from phase3.service import GuardedMutationService, invoke



def contract(task_id: str = "brief-contract") -> dict:
    return {
        "schema": "task-contract",
        "version": "v1",
        "task_id": task_id,
        "title": "Structured brief contract",
        "description": "A task with a semantic step brief",
        "execution_state": "PENDING",
        "acceptance_state": "PENDING",
        "epoch": 0,
        "steps": ["step-1"],
    }



def step_entries() -> list[dict]:
    return [{
        "step_id": "step-1",
        "title": "Execute structured brief",
        "objective": "execute the structured brief contract",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["task contract"],
        "outputs": ["structured result"],
        "acceptance": ["structured result is readable"],
    }]



def actor() -> dict:
    return {"session_id": "brief-session", "dispatch_id": "brief-dispatch"}


def guarded_actor(root) -> dict:
    return {
        "session_id": "brief-session",
        "dispatch_id": "brief-dispatch",
        "process_id": "brief-process",
        "process_start_time": "brief-start",
        "boot_generation": "brief-boot",
        "provider": "test-provider",
        "model": "test/model",
        "resolver": "test-resolver",
        "budget_snapshot": {"source": "test"},
        "task_root": str(root.resolve()),
    }



def test_valid_structured_fields_survive_bootstrap_brief_readback(tmp_path):
    root = tmp_path / "task"
    snapshot = bootstrap_task(root, contract(), steps=step_entries())

    brief = snapshot["steps"]["step-1"]
    assert brief["objective"] == "execute the structured brief contract"
    assert brief["inputs"] == ["task contract"]
    assert brief["outputs"] == ["structured result"]
    assert brief["acceptance"] == ["structured result is readable"]
    assert readback_runtime(root)["steps"]["step-1"] == brief



def test_successful_bootstrap_requires_semantic_brief_closure(tmp_path):
    root = tmp_path / "task"
    service = MutationService(root)
    result = service.bootstrap(contract(), steps=step_entries(), actor=actor())

    assert result["event"]["event_type"] == "CREATED"
    assert result["receipt"]["kind"] == "bootstrap"
    assert result["state"]["execution_state"] == "PENDING"
    assert result["state"]["acceptance_state"] == "PENDING"
    readback = service.readback()
    assert readback["steps"]["step-1"]["objective"]
    assert readback["steps"]["step-1"]["inputs"]
    assert readback["steps"]["step-1"]["outputs"]
    assert readback["steps"]["step-1"]["acceptance"]



def test_missing_structured_steps_are_rejected_before_created_or_receipt(tmp_path):
    root = tmp_path / "task"
    root.mkdir()
    service = MutationService(root)

    with pytest.raises(MutationRejected) as exc:
        service.bootstrap(contract(), actor=actor())

    assert exc.value.code == "SCHEMA_INVALID"
    events_path = root / "runtime" / "state" / "events.jsonl"
    receipts_dir = root / "runtime" / "receipts"
    assert not events_path.exists()
    assert not receipts_dir.exists() or not list(receipts_dir.glob("*.json"))
    assert not any(path.name == "CREATED" for path in root.rglob("*"))
    assert not any(path.name.endswith(".json") and "receipt" in path.name for path in root.rglob("*"))


_MISSING = object()
_INVALID_BRIEF_CASES = [
    pytest.param("objective", _MISSING, id="objective-missing"),
    pytest.param("objective", None, id="objective-null"),
    pytest.param("objective", "", id="objective-empty-string"),
    pytest.param("objective", "   ", id="objective-whitespace"),
]
for _field in ("inputs", "outputs", "acceptance"):
    _INVALID_BRIEF_CASES.extend([
        pytest.param(_field, _MISSING, id=f"{_field}-missing"),
        pytest.param(_field, None, id=f"{_field}-null"),
        pytest.param(_field, [], id=f"{_field}-empty-array"),
        pytest.param(_field, [None], id=f"{_field}-null-item"),
        pytest.param(_field, [""], id=f"{_field}-empty-string-item"),
        pytest.param(_field, ["   "], id=f"{_field}-whitespace-item"),
        pytest.param(_field, [{}], id=f"{_field}-empty-dict-item"),
        pytest.param(_field, [[]], id=f"{_field}-empty-list-item"),
    ])


@pytest.mark.parametrize(("field", "value"), _INVALID_BRIEF_CASES)
def test_invalid_structured_brief_matrix_is_rejected_atomically(tmp_path, field, value):
    root = tmp_path / f"{field}-{len(list(tmp_path.iterdir()))}"
    invalid = step_entries()
    if value is _MISSING:
        invalid[0].pop(field)
    else:
        invalid[0][field] = value

    result = invoke(
        GuardedMutationService(root), "bootstrap",
        contract=contract(task_id=f"brief-{field}"),
        steps=invalid,
        actor=guarded_actor(root),
    )

    assert result["schema"] == "error-result"
    assert result["error_code"] == "SCHEMA_INVALID"
    assert result["ok"] is False
    assert result["mutation_applied"] is False
    assert result["readback"] is False
    events_path = root / "runtime" / "state" / "events.jsonl"
    if events_path.exists():
        assert not any(json.loads(line)["event_type"] == "CREATED"
                       for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip())
    receipts_dir = root / "runtime" / "receipts"
    assert not list(receipts_dir.glob("*.json")) if receipts_dir.exists() else True
    assert not list(root.glob("runtime/steps/*/BRIEF.yaml"))
    assert not (root / "task-contract.yaml").exists()
    assert not (root / "INDEX").exists()


def test_manage_task_create_cli_accepts_explicit_structured_steps_and_reads_back_canonical_success(tmp_path):
    tasks_root = tmp_path / "tasks"
    steps_file = tmp_path / "steps.json"
    steps_file.write_text(json.dumps(step_entries()), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "HERMES_TASKS_ROOT": str(tasks_root),
        "HERMES_SESSION_ID": "create-session",
        "HERMES_DISPATCH_ID": "create-dispatch",
        "HERMES_INFERENCE_MODEL": "test/model",
        "HERMES_INFERENCE_PROVIDER": "test-provider",
        "HERMES_MODEL_RESOLVER": "test-resolver",
        "HERMES_REPOSITORY_BOOTSTRAP_POLICY": "create-authorized",
    })
    result = subprocess.run(
        [sys.executable, str(FRAMEWORK / "scripts" / "manage_task.py"),
         "create", "cli-positive", "--desc", "explicit structured CLI task",
         "--steps-file", str(steps_file)],
        env=env, capture_output=True, text=True, check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    task_dirs = list(tasks_root.glob("*.cli-positive-*"))
    assert len(task_dirs) == 1
    task_dir = task_dirs[0]
    for artifact in ("task-contract.yaml", "TASK.md", "README.md", "MEMORY.md",
                     "CHANGELOG.md", ".hermes-task.json", "metadata", "INDEX"):
        assert (task_dir / artifact).is_file(), artifact
    snapshot = readback_runtime(task_dir)
    assert snapshot["contract"]["steps"] == ["step-1"]
    assert snapshot["steps"]["step-1"]["objective"] == step_entries()[0]["objective"]
    assert snapshot["steps"]["step-1"]["inputs"] == step_entries()[0]["inputs"]
    assert snapshot["steps"]["step-1"]["outputs"] == step_entries()[0]["outputs"]
    assert snapshot["steps"]["step-1"]["acceptance"] == step_entries()[0]["acceptance"]
    events = [json.loads(line) for line in
              (task_dir / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
              if line.strip()]
    assert [event["event_type"] for event in events] == ["CREATED"]
    receipts = list((task_dir / "runtime" / "receipts").glob("*.json"))
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_text(encoding="utf-8"))["kind"] == "bootstrap"
    assert (task_dir / "runtime" / "steps" / "step-1" / "BRIEF.yaml").is_file()
    assert (task_dir / "runtime" / "INDEX.md").is_file()
    assert (task_dir / "INDEX").is_file()



def test_manage_task_create_desc_refuses_without_creating_blank_brief(tmp_path):
    tasks_root = tmp_path / "tasks"
    env = os.environ.copy()
    env.update({
        "HERMES_TASKS_ROOT": str(tasks_root),
        "HERMES_SESSION_ID": "create-session",
        "HERMES_DISPATCH_ID": "create-dispatch",
        "HERMES_INFERENCE_MODEL": "test/model",
        "HERMES_INFERENCE_PROVIDER": "test-provider",
        "HERMES_MODEL_RESOLVER": "test-resolver",
        "HERMES_REPOSITORY_BOOTSTRAP_POLICY": "create-authorized",
    })
    result = subprocess.run(
        [sys.executable, str(FRAMEWORK / "scripts" / "manage_task.py"),
         "create", "blank-brief", "--desc", "description without structured steps"],
        env=env, capture_output=True, text=True, check=False,
    )

    payload = json.loads(result.stdout)
    assert result.returncode != 0
    assert payload["schema"] == "error-result"
    assert payload["error_code"] == "SCHEMA_INVALID"
    assert "structured step entries" in payload["message"]
    assert payload["mutation_applied"] is False
    assert payload["write_set"] == []
    assert not list(tasks_root.glob("*.blank-brief-*"))

    steps_file = tmp_path / "steps.json"
    steps_file.write_text(json.dumps(step_entries()), encoding="utf-8")
    retry = subprocess.run(
        [sys.executable, str(FRAMEWORK / "scripts" / "manage_task.py"),
         "create", "blank-brief", "--desc", "description with structured steps",
         "--steps-file", str(steps_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert retry.returncode == 0, retry.stdout + retry.stderr
    task_dirs = list(tasks_root.glob("*.blank-brief-*"))
    assert len(task_dirs) == 1
    task_dir = task_dirs[0]
    readback = readback_runtime(task_dir)
    assert readback["contract"]["steps"] == ["step-1"]
    events = [json.loads(line) for line in
              (task_dir / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
              if line.strip()]
    assert [event["event_type"] for event in events] == ["CREATED"]
    receipts = list((task_dir / "runtime" / "receipts").glob("*.json"))
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_text(encoding="utf-8"))["kind"] == "bootstrap"
    assert (task_dir / "runtime" / "steps" / "step-1" / "BRIEF.yaml").is_file()



def test_invalid_semantic_brief_cannot_be_read_back_as_closed(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, contract(), steps=step_entries())
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    brief.write_text(
        "schema: step-brief\nversion: v1\ntask_id: brief-contract\nstep_id: step-1\n"
        "title: Execute structured brief\nobjective: ''\ninputs: []\noutputs: []\n"
        "acceptance: []\nexecution_state: PENDING\nacceptance_state: PENDING\nepoch: 0\n",
        encoding="utf-8",
    )
    with pytest.raises((RuntimeIntegrityError, ValueError)):
        readback_runtime(root)
