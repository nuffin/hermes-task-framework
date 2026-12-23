from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
MANAGE = FRAMEWORK / "scripts" / "manage_task.py"
API = FRAMEWORK / "scripts" / "task_api.py"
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
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


def legacy_task(root: Path):
    task = root / "20261124-000000.legacy-a1b2c3"
    task.mkdir(parents=True)
    (task / "TASK.md").write_text("# Task: legacy\n\n## Status\n\nactive\n\n## Checklist\n\n- [x] Existing\n", encoding="utf-8")
    (task / "metadata").write_text("legacy\n", encoding="utf-8")
    (task / "INDEX").write_text("legacy\n", encoding="utf-8")
    (task / "runtime-state").write_text("worker\n", encoding="utf-8")
    return task


def test_legacy_manage_and_api_mutations_are_unified_noops(tmp_path, monkeypatch):
    task = legacy_task(tmp_path)
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    manage = load(MANAGE, "phase3_manage")
    before = snapshot(task)
    assert manage.cmd_status(str(task), "completed") is False
    assert manage.cmd_reset(str(task)) is False
    assert manage.cmd_reindex() is False
    assert snapshot(task) == before
    # task_api imports manage_task by its public name. An earlier module
    # may have cached a different root before this test set the environment.
    monkeypatch.setitem(sys.modules, "manage_task", manage)
    api = load(API, "phase3_api")
    assert Path(api.manage_task.TASKS_ROOT) == tmp_path
    assert api.command_set_extension(str(task), "x", "k", "1")["mutation_applied"] is False
    assert api.command_reconcile(str(task), '{"result_id":"r1","status":"completed"}') ["mutation_applied"] is False
    assert snapshot(task) == before


def test_todo_reconcile_and_runner_refuse_without_mutation(tmp_path):
    task = legacy_task(tmp_path)
    todo = load(TODO, "phase3_todo")
    before = snapshot(task)
    result = todo.reconcile_return(task, {"result_id": "r1", "status": "completed"})
    assert result["mutation_applied"] is False
    assert snapshot(task) == before
    completed = subprocess.run([sys.executable, str(RUN)], check=False, cwd=task, capture_output=True, text=True)
    assert completed.returncode == 69
    payload = json.loads(completed.stdout)
    assert payload["code"] == "NOT_IMPLEMENTED" and payload["mutation_applied"] is False
    assert snapshot(task) == before
