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
    drain_write_notes,
    is_control_path,
    links_on_paths,
    list_task_links,
    note_write,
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
    # describe never read that link, so it reports none; the explicit listing names it.
    assert described["symlinks"] == [] and described["symlink_question"] is None
    assert {item["path"]: item["scope"] for item in list_task_links(root)} == {
        "subtasks/existing-child/output/link.txt": SCOPE_OUTSIDE,
    }
    assert audit_task(root)["rejected"][0]["path"] == "subtasks/existing-child/output/link.txt"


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
    with pytest.raises(PathSecurityError) as refused:
        _atomic_write(target, "x\n", root=root)
    assert "output/dir" in str(refused.value) and str(outside_dir / "x.txt") in str(refused.value)
    assert not (outside_dir / "x.txt").exists()
    assert not target.exists()
    assert list(outside_dir.iterdir()) == []
    assert drain_write_notes() == []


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
    with pytest.raises(PathSecurityError) as refused:
        _atomic_write(target / "x.txt", "x\n", root=root)
    assert "dangling" in str(refused.value)
    assert not (tmp_path / "nowhere").exists()
    assert drain_write_notes() == []


def test_write_through_an_in_task_link_lands_inside_and_is_noted(tmp_path: Path):
    root = bootstrapped(tmp_path)
    real = root / "output" / "real"
    real.mkdir()
    (root / "output" / "alias").symlink_to("real", target_is_directory=True)
    assert is_control_path(root / "output" / "alias" / "x.txt", root) is False

    links = _atomic_write(root / "output" / "alias" / "x.txt", "x\n", root=root)

    assert (real / "x.txt").read_text(encoding="utf-8") == "x\n"
    assert not (root / "output" / "alias" / "x.txt").is_symlink()
    assert [item["path"] for item in links] == ["output/alias"]
    assert links[0]["scope"] == SCOPE_IN_TASK and links[0]["target"] == "real"
    noted = drain_write_notes()
    assert noted == links and drain_write_notes() == []
    # A regular target under root reports no link and writes as before.
    assert _atomic_write(root / "output" / "plain.txt", "p\n", root=root) == []
    assert (root / "output" / "plain.txt").read_text(encoding="utf-8") == "p\n"


@pytest.mark.parametrize("relative, link_dir", [
    ("task-contract.yaml", None),
    ("INDEX", None),
    ("runtime/state/state.yaml", "runtime/state"),
    ("runtime/state/events.jsonl", "runtime/state"),
    ("runtime/receipts/r.json", "runtime/receipts"),
    ("runtime/steps/x/BRIEF.yaml", "runtime/steps"),
    ("runtime/INDEX.md", None),
    ("TASK.md", None),
])
def test_control_files_keep_the_per_path_rule_even_with_root(tmp_path: Path, relative: str, link_dir: str | None):
    root = bootstrapped(tmp_path)
    target = root / relative
    assert is_control_path(target, root) is True
    if link_dir is None:
        # An in-task link as the leaf of a control file.
        target.parent.mkdir(parents=True, exist_ok=True)
        original = target.with_name(target.name + ".real")
        if target.exists():
            target.rename(original)
        else:
            original.write_text("original\n", encoding="utf-8")
        before = original.read_bytes()
        target.symlink_to(original.name)
    else:
        # An in-task link as a directory component of a control file.
        real = root / (link_dir + "-real")
        (root / link_dir).mkdir(parents=True, exist_ok=True)
        (root / link_dir).rename(real)
        (root / link_dir).symlink_to(real.name, target_is_directory=True)

    with pytest.raises(PathSecurityError):
        _atomic_write(target, "replaced\n", root=root)

    assert drain_write_notes() == []
    if link_dir is None:
        assert target.is_symlink() and original.read_bytes() == before


def test_describe_is_not_blocked_and_reports_only_the_links_it_touched(tmp_path: Path):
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
    # describe read manifests, state, contract and control files only; it never
    # touched those two links, so it reports none and asks nothing.
    assert described["symlinks"] == [] and described["symlink_question"] is None
    assert snapshot["symlinks"] == described["symlinks"]
    assert snapshot["symlink_question"] is None
    assert "input/in-link.txt" not in snapshot["files"] and "output/out-link.txt" not in snapshot["files"]
    # The explicit listing and a read of those paths name both with their scope.
    assert {item["path"]: item["scope"] for item in list_task_links(root)} == {
        "input/in-link.txt": SCOPE_IN_TASK, "output/out-link.txt": SCOPE_OUTSIDE,
    }
    touched = links_on_paths(root, [root / "TASK.md", root / "output/out-link.txt"])
    assert [item["path"] for item in touched] == ["output/out-link.txt"]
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
    (root / "output" / "dangling.txt").symlink_to(tmp_path / "nowhere")
    assert cli_main(["--root", str(root), "symlink-check"]) == exit_code_for("PATH_ESCAPE")
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["code"] == "PATH_ESCAPE"
    assert report["mutation_applied"] is False
    assert [item["path"] for item in report["rejected"]] == ["output/dangling.txt", "output/link.txt"]
    assert {item["path"]: item["scope"] for item in report["symlinks"]} == {
        "input/alias.txt": SCOPE_IN_TASK, "output/dangling.txt": SCOPE_DANGLING, "output/link.txt": SCOPE_OUTSIDE,
    }
    assert report["counts"] == {"in-task": 1, "outside": 1, "dangling": 1}
    assert report["scanned"] >= len(report["symlinks"])
    assert report["question"] == QUESTION
    audit = audit_task(root)
    assert audit["ok"] is False and audit["counts"] == report["counts"]
    with pytest.raises(PathSecurityError):
        _assert_task_tree(root)


def test_audit_classifies_while_walking_and_reports_progress(tmp_path: Path, monkeypatch):
    import symlink_policy

    root = bootstrapped(tmp_path)
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    (root / "input").mkdir(exist_ok=True)
    (root / "input" / "alias.txt").symlink_to("../TASK.md")
    (root / "output" / "link.txt").symlink_to(tmp_path / "outside.txt")
    (root / "output" / "dangling.txt").symlink_to(tmp_path / "nowhere")
    real_walk = symlink_policy.iter_scoped_paths_unsorted
    real_entry = symlink_policy._entry
    walked: list[int] = []
    classified: list[int] = []
    interleaved = True

    def counting_walk(task_root):
        for path in real_walk(task_root):
            walked.append(1)
            yield path

    def counting_entry(path, task_root):
        # A link must be classified before the walk yields further entries.
        nonlocal interleaved
        interleaved = interleaved and sum(walked) >= len(classified) + 1
        classified.append(1)
        return real_entry(path, task_root)

    monkeypatch.setattr(symlink_policy, "iter_scoped_paths_unsorted", counting_walk)
    monkeypatch.setattr(symlink_policy, "_entry", counting_entry)
    lines: list[int] = []

    report = symlink_policy.audit_task(root, progress=lines.append, progress_every=2)

    assert interleaved and len(classified) == 3
    assert sum(walked) == report["scanned"] >= 3
    assert lines == [n for n in range(2, report["scanned"] + 1, 2)]
    assert report["counts"] == {"in-task": 1, "outside": 1, "dangling": 1}
    assert report["counts"]["in-task"] + report["counts"]["outside"] + report["counts"]["dangling"] == len(report["symlinks"])


def test_write_notes_reach_the_next_operation_result(tmp_path: Path):
    actor = {"session_id": "s", "dispatch_id": "d", "process_id": "p", "process_start_time": "start",
             "boot_generation": "boot", "budget_snapshot": {"tokens": 100}}
    root = tmp_path / "task"
    service = GuardedMutationService(root)
    service.bootstrap({
        "schema": "task-contract", "version": "v1", "task_id": "noted", "title": "Noted", "description": "test",
        "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "steps": ["step-1"],
    }, steps=[{"step_id": "step-1", "title": "Execute", "objective": "execute", "execution_mode": "FLAT",
               "brief_role": {"unit_kind": "deliverable", "terminal": True}, "work_type": "code", "assigned_level": "L1",
               "inputs": ["contract"], "outputs": ["result"], "acceptance": ["result is readable"]}], actor=actor)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "output" / "link.txt").symlink_to(outside)
    assert drain_write_notes() == []

    # A runtime write through a link records it; the next W command's result
    # carries the link, its note, and the question, then the record is spent.
    note = links_on_paths(root, [root / "output" / "link.txt"])[0]
    note_write([{**note, "scope": SCOPE_IN_TASK}])
    result = service.dispatch(actor=actor, result_id="first")

    assert result["mutation_applied"] is True
    assert [item["path"] for item in result["symlinks"]] == ["output/link.txt"]
    assert "output/link.txt" in result["symlink_notes"][0] and result["symlink_question"] == QUESTION
    assert drain_write_notes() == []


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
