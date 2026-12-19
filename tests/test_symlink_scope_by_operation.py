"""Symlink checks run per operation; the whole-tree check is an explicit command."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService  # noqa: E402
from phase2.contracts import exit_code_for  # noqa: E402
from phase2.runtime import PathSecurityError, _assert_task_tree, _atomic_write, readback_runtime  # noqa: E402
from phase3.cli import main as cli_main  # noqa: E402
from phase3.registry import list_commands  # noqa: E402
from phase3.service import GuardedMutationService  # noqa: E402
from symlink_policy import (  # noqa: E402
    QUESTION,
    SCOPE_DANGLING,
    SCOPE_IN_TASK,
    SCOPE_OUTSIDE,
    audit_task,
    check_operation,
    summarize_paths,
)
from test_child_create_integration import ACTOR, contract, request  # noqa: E402


def bootstrapped(tmp_path: Path, task_id: str = "link-task") -> Path:
    root = tmp_path / "task"
    MutationService(root, authorized_root=tmp_path).bootstrap(contract(task_id), actor=ACTOR)
    return root


def link(root: Path, relative: str, target: Path) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


def test_child_create_succeeds_when_another_subtask_holds_a_non_input_link(tmp_path: Path):
    root = bootstrapped(tmp_path, "parent")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload.txt").write_text("outside\n", encoding="utf-8")
    existing = root / "subtasks"
    service = MutationService(root, authorized_root=tmp_path)
    existing_result = service.child_create(request("parent", "existing-child", 1), actor=ACTOR)
    existing = root / "subtasks" / ("child-existing-child-" + existing_result["event"]["payload"]["parent_link_id"][-6:])
    assert existing.is_dir()
    link(root, "subtasks/existing-child/output/link.txt", outside / "payload.txt")

    result = service.child_create(request("parent", "new-child", 2), actor=ACTOR)

    assert result["event"]["event_type"] == "CHILD_CREATED"
    child_name = "child-new-child-" + result["event"]["payload"]["parent_link_id"][-6:]
    assert (root / "subtasks" / child_name).is_dir()
    assert (outside / "payload.txt").read_text(encoding="utf-8") == "outside\n"
    described = GuardedMutationService(root).describe()
    assert described["code"] == "OK"
    assert described["mutation_applied"] is False
    assert {item["path"]: item["scope"] for item in described["symlinks"]} == {
        "subtasks/existing-child/output/link.txt": SCOPE_OUTSIDE,
    }
    assert described["symlink_question"] == QUESTION


def test_write_through_a_link_that_leaves_the_task_is_refused_before_writing(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    link(root, "output/dir", outside_dir)
    target = root / "output" / "dir" / "x.txt"

    verdict = check_operation("write", root, [target])

    assert verdict["covered"] is True
    assert verdict["decision"] == "refuse"
    entry = verdict["paths"][0]
    assert entry["outcome"] == "refuse"
    assert [item["path"] for item in entry["links"]] == ["output/dir"]
    assert entry["resolved"] == str(outside_dir / "x.txt")
    assert entry["scope"] == SCOPE_OUTSIDE
    assert "output/dir" in verdict["message"] and "target escapes task root" in verdict["message"]
    with pytest.raises(PathSecurityError):
        _atomic_write(target, "x\n")
    assert not (outside_dir / "x.txt").exists()
    assert not target.exists()


def test_write_through_a_dangling_link_is_refused(tmp_path: Path):
    root = bootstrapped(tmp_path)
    (root / "output" / "dangling").symlink_to(tmp_path / "nowhere")
    target = root / "output" / "dangling"

    verdict = check_operation("write", root, [target])
    summary = check_operation("write", root, [target / "x.txt"])

    assert verdict["decision"] == "refuse"
    assert verdict["paths"][0]["scope"] == SCOPE_DANGLING
    assert any("dangling" in reason for reason in verdict["paths"][0]["reasons"])
    assert summary["decision"] == "refuse"
    with pytest.raises(PathSecurityError):
        _atomic_write(target / "x.txt", "x\n")
    assert not (tmp_path / "nowhere").exists()


def test_describe_is_not_blocked_and_lists_in_task_and_outside_links_with_the_question(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "input").mkdir(exist_ok=True)
    (root / "input" / "in-link.txt").symlink_to("../TASK.md")
    (root / "output" / "out-link.txt").symlink_to(outside)

    described = GuardedMutationService(root).describe()
    snapshot = readback_runtime(root)

    assert described["code"] == "OK"
    assert described["mutation_applied"] is False
    scopes = {item["path"]: item["scope"] for item in described["symlinks"]}
    assert scopes == {"input/in-link.txt": SCOPE_IN_TASK, "output/out-link.txt": SCOPE_OUTSIDE}
    assert described["symlink_question"] == QUESTION
    assert snapshot["symlinks"] == described["symlinks"]
    assert snapshot["symlink_question"] == QUESTION
    assert "input/in-link.txt" not in snapshot["files"] and "output/out-link.txt" not in snapshot["files"]
    read = check_operation("read", root, [root / "input/in-link.txt", root / "output/out-link.txt"])
    assert read["decision"] == "allow"
    assert read["question"] == QUESTION
    assert "已跟随" in read["notes"][0] and "未跟随" in read["notes"][1]


def test_evidence_summary_records_link_target_instead_of_summarizing_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("never summarized\n", encoding="utf-8")
    (root / "output" / "evidence-link.txt").symlink_to(outside)
    regular = root / "output" / "evidence.txt"
    regular.write_text("evidence\n", encoding="utf-8")
    original = Path.read_bytes

    def guarded(path, *args, **kwargs):
        if path.resolve(strict=False) == outside:
            raise AssertionError("link target was summarized")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    summary = summarize_paths(root, [regular, root / "output/evidence-link.txt"])
    by_path = {item["path"]: item for item in summary}

    assert by_path[str(regular)]["kind"] == "file" and by_path[str(regular)]["digest"]
    linked = by_path[str(root / "output/evidence-link.txt")]
    assert linked["kind"] == "link" and linked["digest"] is None
    assert linked["summary"] == f"链接 → {outside}"
    assert linked["scope"] == SCOPE_OUTSIDE


def test_symlink_check_command_is_the_explicit_whole_tree_audit(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.delenv("HERMES_TASKS_ROOT", raising=False)
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")

    assert cli_main(["--root", str(root), "symlink-check"]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["command"] == "symlink-check" and clean["ok"] is True
    assert clean["mutation_applied"] is False and clean["symlinks"] == [] and clean["question"] is None
    assert "symlink-check" in list_commands()

    (root / "output" / "link.txt").symlink_to(outside)
    (root / "input").mkdir(exist_ok=True)
    (root / "input" / "alias.txt").symlink_to("../TASK.md")
    assert cli_main(["--root", str(root), "symlink-check"]) == exit_code_for("PATH_ESCAPE")
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["code"] == "PATH_ESCAPE"
    assert report["mutation_applied"] is False
    assert [item["path"] for item in report["rejected"]] == ["output/link.txt"]
    assert {item["path"]: item["scope"] for item in report["symlinks"]} == {
        "input/alias.txt": SCOPE_IN_TASK, "output/link.txt": SCOPE_OUTSIDE,
    }
    assert report["question"] == QUESTION
    assert audit_task(root)["ok"] is False
    with pytest.raises(PathSecurityError):
        _assert_task_tree(root)


def test_uncovered_operation_is_allowed_with_warning_and_question(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "output" / "link.txt").symlink_to(outside)

    verdict = check_operation("collect-evidence", root, [root / "output/link.txt"])

    assert verdict["covered"] is False
    assert verdict["decision"] == "allow"
    assert verdict["warnings"] and "未覆盖" in verdict["warnings"][0]
    assert verdict["question"] == QUESTION
    assert verdict["links"][0]["scope"] == SCOPE_OUTSIDE


def test_create_refuses_an_existing_target_and_an_escaping_one(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    conflict = check_operation("create", root, [root / "output"])
    (root / "output" / "dir").symlink_to(outside, target_is_directory=True)
    escaping = check_operation("create", root, [root / "output/dir/new-child"])
    fresh = check_operation("create", root, [root / "subtasks/new-child"])

    assert conflict["decision"] == "refuse" and any("already exists" in r for r in conflict["paths"][0]["reasons"])
    assert escaping["decision"] == "refuse" and escaping["paths"][0]["scope"] == SCOPE_OUTSIDE
    assert fresh["decision"] == "allow" and fresh["question"] is None
