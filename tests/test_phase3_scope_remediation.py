from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
MANAGE = FRAMEWORK / "scripts" / "manage_task.py"
TODO = FRAMEWORK / "scripts" / "todo_lifecycle.py"
RUN = FRAMEWORK / "templates" / "run.py"


def load(path: Path, name: str):
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def snapshot(root: Path):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_run_auto_is_refusal_only():
    runner = load(RUN, "phase3_scope_run_auto")
    result = runner.run_auto()
    assert result["code"] == "NOT_IMPLEMENTED"
    assert result["mutation_applied"] is False
    assert result["readback"] is False
    assert result["write_set"] == []


def test_phase4_direct_and_cli_calls_fail_closed_without_subprocess_or_writes(tmp_path):
    runner = load(RUN, "phase3_scope_runner")
    before = snapshot(tmp_path)
    result = runner.phase4()
    assert result["code"] == "NOT_IMPLEMENTED"
    assert result["mutation_applied"] is False
    assert result["write_set"] == []
    assert result["details"]["subprocess"] is False
    assert result["evidence"] == ["Phase 4 NOT_RUN"]
    assert runner.PHASES["phase4"] is runner.phase4
    assert snapshot(tmp_path) == before

    completed = subprocess.run(
        [sys.executable, str(RUN), "phase4"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 69
    payload = json.loads(completed.stdout)
    assert payload["code"] == "NOT_IMPLEMENTED"
    assert payload["mutation_applied"] is False
    assert payload["write_set"] == []
    assert payload["evidence"] == ["Phase 4 NOT_RUN"]
    assert snapshot(tmp_path) == before


def test_old_manage_writers_are_legacy_bypass_zero_mutation(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "request.md").write_text("request\n", encoding="utf-8")
    archive = tmp_path / "legacy.tar.gz"
    archive.write_bytes(b"not imported")
    before = snapshot(tmp_path)
    manage = load(MANAGE, "phase3_scope_manage")

    results = [
        manage.cmd_init("abcdef"),
        manage.cmd_import(str(archive)),
        manage.cmd_decline("request.md", reason="out of scope"),
        manage._legacy_cmd_create("legacy"),
    ]
    assert all(result is False for result in results)
    assert snapshot(tmp_path) == before
    assert sorted(path.name for path in inbox.iterdir()) == ["request.md"]


def test_todo_task_md_writers_fail_closed_and_reconcile_legacy_is_read_only(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    (task / "TASK.md").write_text("# Task: legacy\n\n## Checklist\n\n- [ ] work\n", encoding="utf-8")
    before = snapshot(task)
    todo = load(TODO, "phase3_scope_todo")

    for result in (
        todo.add_todo(task, "new", "test"),
        todo.update_todo(task, "todo-1", "nested", "child"),
        todo.set_terminal(task, "todo-1", "blocked", "blocked"),
        todo.reconcile_return(task, {"result_id": "r1", "status": "completed"}),
    ):
        assert result["mutation_applied"] is False
        assert result["write_set"] == []
        assert result["evidence"]
    assert snapshot(task) == before

    completed = subprocess.run(
        [sys.executable, str(TODO), str(task), "add", "new", "--source", "test"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 69
    assert "LEGACY_BYPASS" in completed.stdout
    assert snapshot(task) == before


def test_guarded_create_path_bootstraps_canonical_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    monkeypatch.setenv("HERMES_MODEL", "model-1")
    monkeypatch.setenv("HERMES_INFERENCE_PROVIDER", "provider-1")
    monkeypatch.setenv("HERMES_MODEL_RESOLVER", "test-resolver")
    monkeypatch.setenv("HERMES_SESSION_ID", "create-session")
    monkeypatch.setenv("HERMES_DISPATCH_ID", "create-dispatch")
    monkeypatch.setenv("HERMES_REPOSITORY_BOOTSTRAP_POLICY", "create-authorized")
    steps_file = tmp_path / "structured-steps.json"
    steps_file.write_text(json.dumps([{"step_id": "step-1", "title": "Guarded create step",
                                       "objective": "exercise the guarded create path",
                                       "execution_mode": "FLAT",
                                       "brief_role": {"unit_kind": "deliverable", "terminal": True},
                                       "work_type": "code", "assigned_level": "L1",
                                       "inputs": ["guarded create input"],
                                       "outputs": ["guarded create output"],
                                       "acceptance": ["guarded create output is readable"]}]))
    completed = subprocess.run(
        [sys.executable, str(MANAGE), "create", "guarded-positive",
         "--steps-file", str(steps_file)],
        env=dict(os.environ), capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    task_dirs = list(tmp_path.glob("*.guarded-positive-*"))
    assert len(task_dirs) == 1
    task = task_dirs[0]
    assert (task / "task-contract.yaml").is_file()
    assert (task / "runtime" / "state" / "events.jsonl").is_file()
    assert (task / "INDEX").is_file()
