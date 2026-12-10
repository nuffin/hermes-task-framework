"""update-index.py command-line contract: help and argument errors exit before any index file is touched."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "task-framework" / "scripts" / "update-index.py"


def _run(arguments, tasks_root, cwd):
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["HERMES_TASKS_ROOT"] = str(tasks_root)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        cwd=cwd,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def _make_task(tasks_root):
    task = tasks_root / "20260101-000000.sample-task-abc123"
    task.mkdir(parents=True)
    (task / "TASK.md").write_text(
        "# Task: sample\n\n## Status\nPENDING\n\n## Goal\nsample goal\n", encoding="utf-8"
    )
    return task


def test_long_help_prints_usage_and_writes_nothing(tmp_path):
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()

    completed = _run(["--help"], tasks_root, tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout
    assert "--tasks-dir" in completed.stdout
    assert not (tasks_root / "README.md").exists()
    assert not (tasks_root / "TASKS.md").exists()


def test_short_help_prints_usage_and_writes_nothing(tmp_path):
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()

    completed = _run(["-h"], tasks_root, tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout
    assert not (tasks_root / "README.md").exists()
    assert not (tasks_root / "TASKS.md").exists()


def test_unknown_option_exits_two_and_writes_nothing(tmp_path):
    tasks_root = tmp_path / "tasks"
    tasks_root.mkdir()

    completed = _run(["--bogus"], tasks_root, tmp_path)

    assert completed.returncode == 2
    assert "unrecognized arguments" in completed.stderr
    assert not (tasks_root / "README.md").exists()
    assert not (tasks_root / "TASKS.md").exists()


def test_no_arguments_still_regenerates_both_indexes(tmp_path):
    tasks_root = tmp_path / "tasks"
    _make_task(tasks_root)

    completed = _run([], tasks_root, tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert (tasks_root / "README.md").exists()
    assert (tasks_root / "TASKS.md").exists()
    assert "sample-task-abc123" in (tasks_root / "TASKS.md").read_text(encoding="utf-8")


def test_tasks_dir_argument_selects_the_root(tmp_path):
    other = tmp_path / "elsewhere"
    _make_task(other)
    default_root = tmp_path / "tasks"
    default_root.mkdir()

    completed = _run(["--tasks-dir", str(other)], default_root, tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert (other / "TASKS.md").exists()
    assert not (default_root / "TASKS.md").exists()
