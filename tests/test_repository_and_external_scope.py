from __future__ import annotations

import json
import subprocess
import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "skills" / "task-framework" / "scripts"))
sys.path.insert(0, str(ROOT / "skills" / "task-artifact-integrity" / "scripts"))

from phase2.repository import IGNORE_RULES, detect_repository
from phase2.runtime import readback_runtime
from phase3 import GuardedMutationService, invoke
from phase3.service import _snapshot_files
from scope import iter_scoped_paths
from task_api import describe_path
from task_integrity import build_manifest
from task_symlink_policy import inspect_task
from symlink_policy import SCOPE_OUTSIDE, check_operation, list_task_links


def actor() -> dict:
    return {
        "session_id": "repo-test-session", "dispatch_id": "repo-test-dispatch",
        "process_id": "repo-test-process", "process_start_time": "start",
        "boot_generation": "boot", "provider": "provider", "model": "model",
        "resolver": "resolver", "budget_snapshot": {"source": "test"},
    }


def contract(task_id: str = "repo-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Repository task", "description": "repository scope test",
        "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0,
        "steps": [],
    }


def init_repo(root: Path) -> None:
    root.mkdir(parents=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True, text=True)


def bootstrap(root: Path, policy: str | None) -> GuardedMutationService:
    service = GuardedMutationService(root)
    service.bootstrap(contract(), actor=actor(), repository_policy=policy)
    return service


def test_existing_repository_detection_completes_ignore_and_readback(tmp_path: Path):
    repo = tmp_path / "parent"
    init_repo(repo)
    (repo / ".gitignore").write_text("keep-me\n**/repos/\n**/repositories/\n", encoding="utf-8")
    task = repo / "task"
    result = bootstrap(task, None)

    assert result.core.readback()["contract"]["task_id"] == "repo-task"
    lines = (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert all(lines.count(rule) == 1 for rule in IGNORE_RULES)
    assert lines[:2] == ["keep-me", "**/repos/"]
    assert len(result.core.readback()["events"]) == 1


def test_ignore_rules_are_idempotent_and_duplicates_are_removed(tmp_path: Path):
    repo = tmp_path / "parent"
    init_repo(repo)
    original = "before\n**/repos/\n**/repos/\n**/repositories/\nafter\n"
    (repo / ".gitignore").write_text(original, encoding="utf-8")
    task = repo / "task"
    bootstrap(task, None)
    once = (repo / ".gitignore").read_bytes()
    bootstrap_again = GuardedMutationService(repo / "task-2")
    bootstrap_again.bootstrap(contract("repo-task-2"), actor=actor(), repository_policy=None)
    assert (repo / ".gitignore").read_bytes() == once
    text = (repo / ".gitignore").read_text(encoding="utf-8")
    assert all(text.splitlines().count(rule) == 1 for rule in IGNORE_RULES)
    assert text.splitlines()[:4] == ["before", "**/repos/", "**/repositories/", "after"]


def test_missing_repository_policy_refuses_without_git_init_or_task_mutation(tmp_path: Path):
    task = tmp_path / "not-a-repo" / "task"
    service = GuardedMutationService(task)
    before = task.parent.exists()
    result = invoke(service, "bootstrap", contract=contract(), actor=actor(), repository_policy=None)
    assert result["code"] == "REPOSITORY_POLICY_REQUIRED"
    assert result["details"]["disposition"] == "unknown"
    assert result["mutation_applied"] is False
    assert not task.exists()
    assert not (task / ".git").exists()
    assert task.parent.exists() is before


def test_invalid_repository_policy_is_structured_and_non_mutating(tmp_path: Path):
    task = tmp_path / "invalid-policy" / "task"
    result = invoke(
        GuardedMutationService(task),
        "bootstrap",
        contract=contract(),
        actor=actor(),
        repository_policy="invalid",
    )
    assert result["code"] == "REPOSITORY_POLICY_INVALID"
    assert result["mutation_applied"] is False
    assert not task.exists()


def test_repository_detection_walks_nonexistent_task_ancestors(tmp_path: Path):
    repo = tmp_path / "parent"
    init_repo(repo)
    assert detect_repository(repo / "missing" / "nested" / "task") == repo.resolve()


def test_omitted_service_policy_uses_no_implicit_creation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("HERMES_REPOSITORY_BOOTSTRAP_POLICY", raising=False)
    task = tmp_path / "omitted-policy" / "task"
    result = invoke(GuardedMutationService(task), "bootstrap", contract=contract(), actor=actor())
    assert result["code"] == "REPOSITORY_POLICY_REQUIRED"
    assert result["details"]["git_init"] is False
    assert not task.exists()


def test_explicit_repository_creation_creates_ignore_and_reads_back(tmp_path: Path):
    task = tmp_path / "new-repo-task"
    service = bootstrap(task, "create-authorized")
    assert (task / ".git").is_dir()
    assert service.core.readback()["contract"]["task_id"] == "repo-task"
    assert all((task / ".gitignore").read_text(encoding="utf-8").splitlines().count(rule) == 1 for rule in IGNORE_RULES)


@pytest.mark.parametrize("boundary", ["worktrees", "repos", "repositories"])
def test_external_checkout_boundary_is_excluded_from_manifest_readback_and_parent_stage(tmp_path: Path, boundary: str):
    repo = tmp_path / "parent"
    init_repo(repo)
    service = bootstrap(repo / "task", None)
    task = service.root
    checkout = task / boundary / "nested" / ".git"
    checkout.mkdir(parents=True)
    (checkout / "manifest.json").write_text("external\n", encoding="utf-8")
    target = checkout / "target.txt"
    target.write_text("external target\n", encoding="utf-8")
    (task / boundary / "nested" / "link.txt").symlink_to(target)

    snapshot = readback_runtime(task)
    manifest = build_manifest(task)
    assert all(boundary not in entry["path"].split("/") for entry in manifest)
    assert all(boundary not in path.split("/") for path in snapshot["files"])
    assert inspect_task(task)["ok"]
    assert describe_path(task)["status"] == "PENDING"

    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    staged = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--name-only"], check=True, capture_output=True, text=True).stdout.splitlines()
    assert not any(boundary in path.split("/") for path in staged)


def test_pruned_scope_and_service_snapshot_skip_symlink_bytes_without_reading_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "parent"
    init_repo(repo)
    service = bootstrap(repo / "task", None)
    task = service.root
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (task / "output" / "link.txt").symlink_to(outside)
    external = task / "repos" / "checkout"
    external.mkdir(parents=True)
    (external / "link.txt").symlink_to(outside)
    original = Path.read_bytes

    def guarded(path, *args, **kwargs):
        if path.is_symlink() and path.resolve(strict=False) == outside:
            raise AssertionError("symlink bytes were read")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded)

    scoped = {path.relative_to(task).as_posix() for path in iter_scoped_paths(task)}
    assert "repos" not in scoped
    assert "repos/checkout/link.txt" not in scoped
    # The service snapshot skips links (never read) and the external checkout
    # never enters it; describe stays OK.  It never touched that link, so it
    # reports none; the whole-tree listing names it.
    snapshot = _snapshot_files(task)
    assert "output/link.txt" not in snapshot and "link.txt" not in snapshot
    described = service.describe()
    assert described["code"] == "OK" and described["mutation_applied"] is False
    assert described["symlinks"] == [] and described["symlink_question"] is None
    assert {entry["path"]: entry["scope"] for entry in list_task_links(task)} == {"output/link.txt": SCOPE_OUTSIDE}


def test_symlink_outside_external_boundaries_is_listed_and_audited_and_refused_as_a_write_target(tmp_path: Path):
    repo = tmp_path / "parent"
    init_repo(repo)
    service = bootstrap(repo / "task", None)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (service.root / "output" / "unsafe.txt").symlink_to(outside)
    snapshot = readback_runtime(service.root)
    assert snapshot["symlinks"] == []
    assert {entry["path"]: entry["scope"] for entry in list_task_links(service.root)} == {"output/unsafe.txt": SCOPE_OUTSIDE}
    assert "output/unsafe.txt" not in snapshot["files"]
    assert not inspect_task(service.root)["ok"]
    verdict = check_operation("write", service.root, [service.root / "output" / "unsafe.txt"])
    assert verdict["decision"] == "refuse" and "output/unsafe.txt" in verdict["message"]


def test_top_level_reindex_excludes_external_checkout_contracts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root = tmp_path / "tasks"
    external_contract = root / "repos" / "checkout" / "task-contract.yaml"
    external_contract.parent.mkdir(parents=True)
    external_contract.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(root))
    import manage_task
    manage_task = importlib.reload(manage_task)
    assert manage_task.cmd_reindex() is False
    assert "repos/checkout" not in capsys.readouterr().out
