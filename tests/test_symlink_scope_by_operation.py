"""Symlink checks run per operation; the whole-tree check is an explicit command."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

import phase2.runtime as runtime_module  # noqa: E402
from phase2.mutation import MutationService, _refresh_index  # noqa: E402
from phase2.contracts import exit_code_for  # noqa: E402
from phase2.runtime import (  # noqa: E402
    EventStore, PathSecurityError, _atomic_write, _linked_raw_paths, _validate_raw_paths, readback_runtime,
)
from phase2.validator import content_digest  # noqa: E402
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

FULL_ACTOR = {"session_id": "s", "dispatch_id": "d", "process_id": "p", "process_start_time": "start",
              "boot_generation": "boot", "budget_snapshot": {"tokens": 100}}


def bootstrapped(tmp_path: Path, task_id: str = "link-task") -> Path:
    root = tmp_path / "task"
    MutationService(root, authorized_root=tmp_path).bootstrap(contract(task_id), actor=ACTOR)
    return root


def link(root: Path, relative: str, target: Path) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return path


def task_with_bound_evidence(tmp_path: Path) -> tuple[Path, GuardedMutationService, Path]:
    """Bootstrap, dispatch step-1, and bind runtime/evidence/evidence.txt through execution-record."""
    root = tmp_path / "task"
    service = GuardedMutationService(root)
    service.bootstrap({
        "schema": "task-contract", "version": "v1", "task_id": "evidence-task", "title": "E", "description": "test",
        "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "steps": ["step-1"],
    }, steps=[{"step_id": "step-1", "title": "Execute", "objective": "execute", "execution_mode": "FLAT",
               "brief_role": {"unit_kind": "deliverable", "terminal": True}, "work_type": "code", "assigned_level": "L1",
               "inputs": ["contract"], "outputs": ["result"], "acceptance": ["result is readable"]}], actor=FULL_ACTOR)
    service.dispatch(actor=FULL_ACTOR, expected_epoch=0, payload={"step_id": "step-1"})
    evidence_path = root / "runtime" / "evidence" / "evidence.txt"
    evidence_path.write_bytes(b"ordinary-evidence\n")
    # The in-task twin exists before the INDEX is built, so swapping the bound
    # file for a link to it changes no INDEX entry but the link itself.
    evidence_path.with_name("evidence-real.txt").write_bytes(b"ordinary-evidence\n")
    _refresh_index(root)
    digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    evidence = {"schema": "evidence", "version": "v1", "evidence_id": "evidence-1", "task_id": "evidence-task",
                "step_id": "step-1", "epoch": 0,
                "attempt_id": service.describe()["snapshot"]["state"]["attempt_id"],
                "path": "runtime/evidence/evidence.txt", "digest": digest, "readback_digest": digest, "kind": "readback"}
    recorded = service.execution_record("SUCCEEDED", actor=FULL_ACTOR, evidence=[evidence])
    assert recorded["mutation_applied"] is True and service.describe()["code"] == "OK"
    return root, service, evidence_path


def test_child_create_succeeds_when_another_subtask_holds_a_non_input_link(tmp_path: Path):
    root = bootstrapped(tmp_path, "parent")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload.txt").write_text("outside\n", encoding="utf-8")
    existing = root / "subtasks"
    service = MutationService(root, authorized_root=tmp_path)
    existing_result = service.child_create(request("parent", "existing-child", 1), actor=ACTOR)
    # The directory is located by the canonical event, never by a hand-built name.
    existing = tmp_path / existing_result["event"]["payload"]["child"]["root_relpath"]
    assert existing.is_dir() and existing.name.endswith("-" + existing_result["event"]["payload"]["parent_link_id"][-6:])
    link(root, "subtasks/existing-child/output/link.txt", outside / "payload.txt")

    result = service.child_create(request("parent", "new-child", 2), actor=ACTOR)

    assert result["event"]["event_type"] == "CHILD_CREATED"
    child_name = (tmp_path / result["event"]["payload"]["child"]["root_relpath"]).name
    assert child_name.endswith("-" + result["event"]["payload"]["parent_link_id"][-6:])
    assert (root / "subtasks" / child_name).is_dir()
    assert (outside / "payload.txt").read_text(encoding="utf-8") == "outside\n"
    described = GuardedMutationService(root).describe()
    assert described["code"] == "OK"
    assert described["mutation_applied"] is False
    # describe never read that link, so it reports none; the parent's explicit
    # listing and audit do not cover the root-level ``subtasks`` tree either
    # (every child is its own task root), so only that tree's own audit names it.
    assert described["symlinks"] == [] and described["symlink_question"] is None
    assert list_task_links(root) == [] and audit_task(root)["rejected"] == []
    holder = root / "subtasks" / "existing-child"
    assert {item["path"]: item["scope"] for item in list_task_links(holder)} == {
        "output/link.txt": SCOPE_OUTSIDE,
    }
    assert audit_task(holder)["rejected"][0]["path"] == "output/link.txt"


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


@pytest.mark.parametrize("relative, link_dir, alias", [
    ("task-contract.yaml", None, None),
    ("INDEX", None, None),
    ("runtime/state/state.yaml", "runtime/state", None),
    ("runtime/state/events.jsonl", "runtime/state", None),
    ("runtime/receipts/r.json", "runtime/receipts", None),
    ("runtime/steps/x/BRIEF.yaml", "runtime/steps", None),
    ("runtime/INDEX.md", None, None),
    ("TASK.md", None, None),
    # A directory link outside the control tree that lands on a control directory.
    ("runtime/state/events.jsonl", None, "output/state-link"),
])
def test_control_files_keep_the_per_path_rule_even_with_root(tmp_path: Path, relative: str, link_dir: str | None, alias: str | None):
    root = bootstrapped(tmp_path)
    original = root / relative
    if alias is not None:
        original.parent.mkdir(parents=True, exist_ok=True)
        if not original.exists():
            original.write_text("original\n", encoding="utf-8")
        alias_path = root / alias
        alias_path.parent.mkdir(parents=True, exist_ok=True)
        alias_path.symlink_to(os.path.relpath(original.parent, alias_path.parent), target_is_directory=True)
        target = alias_path / original.name
        assert target.parent.resolve() == original.parent
    else:
        target = original
    assert is_control_path(target, root) is True
    if alias is None and link_dir is None:
        # An in-task link as the leaf of a control file.
        target.parent.mkdir(parents=True, exist_ok=True)
        moved = target.with_name(target.name + ".real")
        if target.exists():
            target.rename(moved)
        else:
            moved.write_text("original\n", encoding="utf-8")
        original = moved
        target.symlink_to(moved.name)
    elif alias is None:
        # An in-task link as a directory component of a control file.
        real = root / (link_dir + "-real")
        (root / link_dir).mkdir(parents=True, exist_ok=True)
        (root / link_dir).rename(real)
        (root / link_dir).symlink_to(real.name, target_is_directory=True)
        original = real / Path(relative).name
    before = original.read_bytes() if original.exists() else None

    with pytest.raises(PathSecurityError):
        _atomic_write(target, "replaced\n", root=root)

    assert drain_write_notes() == []
    assert (original.read_bytes() if original.exists() else None) == before
    if alias is None and link_dir is None:
        assert target.is_symlink()
    elif alias is not None:
        assert (root / alias).is_symlink()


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
    assert read["symlink_question"] == QUESTION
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
    assert clean["mutation_applied"] is False and clean["symlinks"] == [] and clean["symlink_question"] is None
    # The JSON exit_code agrees with the process exit code (0 here, PATH_ESCAPE below).
    assert clean["exit_code"] == 0
    assert "symlink-check" in list_commands()

    (root / "output" / "link.txt").symlink_to(outside)
    (root / "input").mkdir(exist_ok=True)
    (root / "input" / "alias.txt").symlink_to("../TASK.md")
    (root / "output" / "dangling.txt").symlink_to(tmp_path / "nowhere")
    assert cli_main(["--root", str(root), "symlink-check"]) == exit_code_for("PATH_ESCAPE")
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["code"] == "PATH_ESCAPE"
    assert report["mutation_applied"] is False
    assert report["exit_code"] == exit_code_for("PATH_ESCAPE") == 2
    assert [item["path"] for item in report["rejected"]] == ["output/dangling.txt", "output/link.txt"]
    assert {item["path"]: item["scope"] for item in report["symlinks"]} == {
        "input/alias.txt": SCOPE_IN_TASK, "output/dangling.txt": SCOPE_DANGLING, "output/link.txt": SCOPE_OUTSIDE,
    }
    assert report["counts"] == {"in-task": 1, "outside": 1, "dangling": 1}
    assert report["scanned"] >= len(report["symlinks"])
    assert report["symlink_question"] == QUESTION
    audit = audit_task(root)
    assert audit["ok"] is False and audit["counts"] == report["counts"]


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
    walked_at_classification: list[int] = []

    def counting_walk(task_root):
        for path in real_walk(task_root):
            walked.append(1)
            yield path
        # One regular entry yielded after the real walk, so no link can be the
        # last thing the walk produced: a link classified only after the walk
        # ended would see walked == scanned.
        walked.append(1)
        yield task_root / "TASK.md"

    def counting_entry(path, task_root):
        # Record how far the walk had got when this link was classified.
        walked_at_classification.append(len(walked))
        return real_entry(path, task_root)

    monkeypatch.setattr(symlink_policy, "iter_scoped_paths_unsorted", counting_walk)
    monkeypatch.setattr(symlink_policy, "_entry", counting_entry)
    lines: list[int] = []

    report = symlink_policy.audit_task(root, progress=lines.append, progress_every=2)

    assert len(walked_at_classification) == 3
    # Every link was classified while the walk was still running: the number of
    # entries produced so far is strictly below the final count.  An
    # implementation that first collects the whole tree into a list classifies
    # every link only after the walk ended, with walked == scanned.
    assert max(walked_at_classification) < report["scanned"] == len(walked)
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
    assert verdict["symlink_question"] == QUESTION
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
    assert fresh["decision"] == "allow" and fresh["symlink_question"] is None


@pytest.mark.parametrize("link_scope", [SCOPE_IN_TASK, SCOPE_OUTSIDE])
def test_bound_evidence_that_is_a_link_is_recorded_not_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link_scope: str):
    root, service, evidence_path = task_with_bound_evidence(tmp_path)
    target = evidence_path.with_name("evidence-real.txt")
    if link_scope == SCOPE_OUTSIDE:
        target = tmp_path / "outside-evidence.txt"
    target.write_bytes(evidence_path.read_bytes())
    evidence_path.unlink()
    evidence_path.symlink_to(target.name if link_scope == SCOPE_IN_TASK else target)
    original_read = Path.read_bytes

    def guarded(path, *args, **kwargs):
        # The link itself is recorded, never read through or digested.
        if path == evidence_path:
            raise AssertionError("evidence link was read through")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded)
    assert EventStore(root).read_events()[2]["event_type"] == "EXECUTION_RECORDED"

    described = service.describe()
    snapshot = readback_runtime(root)

    assert described["code"] == "OK" and described["mutation_applied"] is False
    assert [(item["path"], item["scope"]) for item in described["symlinks"]] == [("runtime/evidence/evidence.txt", link_scope)]
    assert described["symlink_question"] == QUESTION
    note = next(item for item in described["symlink_notes"] if "证据摘要记为" in item and "runtime/evidence/evidence.txt" in item)
    assert f"链接 → {os.readlink(evidence_path)}" in note
    assert ("已跟随" if link_scope == SCOPE_IN_TASK else "未跟随") in note
    record = snapshot["evidence_links"][0]
    assert record["path"] == "runtime/evidence/evidence.txt" and record["kind"] == "link"
    assert record["digest_verified"] is False and record["digest"] is None
    assert snapshot["symlink_question"] == QUESTION
    assert evidence_path.is_symlink() and original_read(target) == b"ordinary-evidence\n"
    # One note per link: the evidence note is that link's own note, not a second one.
    assert sum(1 for item in described["symlink_notes"] if item.startswith("runtime/evidence/evidence.txt 是符号链接")) == 1
    assert len(described["symlink_notes"]) == len(described["symlinks"])
    assert len({item["path"] for item in described["symlinks"]}) == len(described["symlinks"])


def test_leaf_link_inside_the_task_is_written_through_and_kept(tmp_path: Path):
    root = bootstrapped(tmp_path)
    real = root / "output" / "real.txt"
    real.write_text("before\n", encoding="utf-8")
    leaf = root / "output" / "leaf.txt"
    leaf.symlink_to("real.txt")
    inode = real.stat().st_ino

    links = _atomic_write(leaf, "payload\n", root=root)

    assert real.read_text(encoding="utf-8") == "payload\n"
    assert leaf.is_symlink() and os.readlink(leaf) == "real.txt"
    assert real.stat().st_ino == inode
    assert [(item["path"], item["scope"]) for item in links] == [("output/leaf.txt", SCOPE_IN_TASK)]
    assert drain_write_notes() == links


def test_leaf_link_outside_the_task_is_refused_and_target_untouched(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    leaf = root / "output" / "leaf.txt"
    leaf.symlink_to(outside)

    with pytest.raises(PathSecurityError) as refused:
        _atomic_write(leaf, "payload\n", root=root)

    assert "output/leaf.txt" in str(refused.value) and str(outside) in str(refused.value)
    assert outside.read_text(encoding="utf-8") == "outside\n" and leaf.is_symlink()
    assert drain_write_notes() == []


def test_dangling_leaf_link_is_refused_and_not_created(tmp_path: Path):
    root = bootstrapped(tmp_path)
    leaf = root / "output" / "leaf.txt"
    leaf.symlink_to("missing.txt")

    with pytest.raises(PathSecurityError) as refused:
        _atomic_write(leaf, "payload\n", root=root)

    assert "dangling" in str(refused.value) and "output/leaf.txt" in str(refused.value)
    assert leaf.is_symlink() and not (root / "output" / "missing.txt").exists()
    assert drain_write_notes() == []


def test_write_rechecks_the_directory_after_open_so_a_swap_cannot_redirect_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = bootstrapped(tmp_path)
    swap = root / "output" / "swap"
    swap.mkdir()
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    real_check = runtime_module.check_operation

    def swapping_check(operation, task_root, paths=()):
        verdict = real_check(operation, task_root, paths)
        # Swap the directory for an outside link in the window after the check.
        shutil.rmtree(swap)
        swap.symlink_to(outside_dir, target_is_directory=True)
        return verdict

    monkeypatch.setattr(runtime_module, "check_operation", swapping_check)
    target = root / "output" / "swap" / "x.txt"
    with pytest.raises(PathSecurityError):
        _atomic_write(target, "payload\n", root=root)
    assert list(outside_dir.iterdir()) == []
    assert not target.exists() and swap.is_symlink()
    assert drain_write_notes() == []


def test_refusal_names_every_link_on_the_resolution_chain(tmp_path: Path):
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (root / "output" / "l1").symlink_to("l2", target_is_directory=True)
    (root / "output" / "l2").symlink_to(outside, target_is_directory=True)

    verdict = check_operation("write", root, [root / "output" / "l1" / "x.txt"])

    assert verdict["decision"] == "refuse"
    assert [item["path"] for item in verdict["paths"][0]["links"]] == ["output/l1", "output/l2"]
    assert "output/l1 → l2" in verdict["message"] and "output/l2 → " in verdict["message"]
    assert str(outside / "x.txt") in verdict["message"]
    # The chain is walked from the first link; an in-task second hop is named too.
    (root / "output" / "l2").unlink()
    (root / "output" / "l2").symlink_to("real", target_is_directory=True)
    (root / "output" / "real").mkdir()
    inside = check_operation("write", root, [root / "output" / "l1" / "x.txt"])
    assert inside["decision"] == "allow"
    assert [item["path"] for item in inside["paths"][0]["links"]] == ["output/l1", "output/l2"]
    assert inside["paths"][0]["resolved"] == str(root / "output" / "real" / "x.txt")


def _index_entries(root: Path) -> set[str]:
    return set(json.loads((root / "INDEX").read_text(encoding="utf-8"))["entries"])


def _raw_path_task(tmp_path: Path) -> tuple[Path, GuardedMutationService, Path]:
    """Bootstrap and dispatch with a non-evidence path field; return the bootstrap receipt."""
    root = tmp_path / "task"
    service = GuardedMutationService(root)
    service.bootstrap({
        "schema": "task-contract", "version": "v1", "task_id": "raw-path-task", "title": "R", "description": "test",
        "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "steps": ["step-1"],
    }, steps=[{"step_id": "step-1", "title": "Execute", "objective": "execute", "execution_mode": "FLAT",
               "brief_role": {"unit_kind": "deliverable", "terminal": True}, "work_type": "code", "assigned_level": "L1",
               "inputs": ["contract"], "outputs": ["result"], "acceptance": ["result is readable"]}], actor=FULL_ACTOR)
    service.dispatch(actor=FULL_ACTOR, expected_epoch=0,
                     payload={"step_id": "step-1", "write_paths": ["output/evil/x.txt"]})
    return root, service, next((root / "runtime" / "receipts").glob("*.json"))


@pytest.mark.parametrize("link_scope", [SCOPE_IN_TASK, SCOPE_OUTSIDE])
def test_indexed_file_that_became_a_link_is_reported_and_asked_about(tmp_path: Path, link_scope: str):
    root = bootstrapped(tmp_path)
    note = root / "output" / "note.txt"
    note.write_text("indexed\n", encoding="utf-8")
    _refresh_index(root)
    assert "output/note.txt" in _index_entries(root)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    note.unlink()
    note.symlink_to("../TASK.md" if link_scope == SCOPE_IN_TASK else outside)

    snapshot = readback_runtime(root)
    described = GuardedMutationService(root).describe()

    # Used as usual: not stale, not refused, and the link is named with the question.
    assert snapshot["index_valid"] is True and "output/note.txt" not in snapshot["files"]
    assert [(item["path"], item["scope"]) for item in snapshot["symlinks"]] == [("output/note.txt", link_scope)]
    assert snapshot["symlink_question"] == QUESTION
    note_text = snapshot["symlink_notes"][0]
    assert note_text.startswith("output/note.txt 是符号链接") and "INDEX 里仍列着 output/note.txt" in note_text
    assert ("已跟随" if link_scope == SCOPE_IN_TASK else "未跟随") in note_text
    assert described["code"] == "OK" and described["mutation_applied"] is False
    assert described["symlinks"] == snapshot["symlinks"] and described["symlink_notes"] == snapshot["symlink_notes"]
    assert described["symlink_question"] == QUESTION
    assert "output/note.txt" in _index_entries(root) and note.is_symlink()


@pytest.mark.parametrize("link_scope", [SCOPE_IN_TASK, SCOPE_OUTSIDE])
def test_indexed_entries_under_a_directory_link_follow_the_leaf_rule(tmp_path: Path, link_scope: str):
    root = bootstrapped(tmp_path)
    for directory in ("dir", "real-dir"):
        (root / "output" / directory).mkdir(parents=True)
        (root / "output" / directory / "x.txt").write_text("indexed\n", encoding="utf-8")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "x.txt").write_text("indexed\n", encoding="utf-8")
    _refresh_index(root)
    assert {"output/dir/x.txt", "output/real-dir/x.txt"} <= _index_entries(root)
    shutil.rmtree(root / "output" / "dir")
    (root / "output" / "dir").symlink_to(
        "real-dir" if link_scope == SCOPE_IN_TASK else outside_dir, target_is_directory=True)

    snapshot = readback_runtime(root)
    described = GuardedMutationService(root).describe()

    # The same user action (a component replaced by a link) gets the same answer
    # at both levels: not stale, the link named, the question asked.
    assert snapshot["index_valid"] is True and "output/dir/x.txt" not in snapshot["files"]
    assert "output/real-dir/x.txt" in snapshot["files"]
    assert [(item["path"], item["scope"]) for item in snapshot["symlinks"]] == [("output/dir", link_scope)]
    assert snapshot["symlink_question"] == QUESTION
    assert snapshot["symlink_notes"][0].startswith("output/dir 是符号链接")
    assert "INDEX 里仍列着 output/dir/x.txt" in snapshot["symlink_notes"][0]
    assert described["code"] == "OK" and described["symlinks"] == snapshot["symlinks"]
    assert "output/dir/x.txt" in _index_entries(root) and (root / "output" / "dir").is_symlink()


def test_paths_named_by_an_event_and_a_receipt_through_a_link_are_recorded_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    root, service, receipt_path = _raw_path_task(tmp_path)
    # The receipt's result is a free object: it names a path of its own.
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["result"]["write_paths"] = ["output/evil/y.txt"]
    candidate = dict(receipt)
    candidate.pop("digest")
    candidate.pop("readback_digest", None)
    receipt["digest"] = receipt["readback_digest"] = content_digest(candidate)
    receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    _refresh_index(root)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("secret\n", encoding="utf-8")
    (root / "output" / "evil").symlink_to(outside_dir, target_is_directory=True)
    original_read, original_open = Path.read_bytes, Path.open

    def guarded_read(path, *args, **kwargs):
        if path.resolve(strict=False).is_relative_to(outside_dir):
            raise AssertionError("a path through the link was read")
        return original_read(path, *args, **kwargs)

    def guarded_open(path, *args, **kwargs):
        if path.resolve(strict=False).is_relative_to(outside_dir) and not any(
            mode in str(arg) for arg in args for mode in ("w", "a", "x")
        ):
            raise AssertionError("a path through the link was opened for reading")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    monkeypatch.setattr(Path, "open", guarded_open)
    event = {"write_paths": ["output/evil/x.txt"]}
    with pytest.raises(PathSecurityError):
        _validate_raw_paths(event, root)
    _validate_raw_paths(event, root, allow_links=True)
    assert [item.relative_to(root).as_posix() for item in _linked_raw_paths(event, root)] == ["output/evil/x.txt"]
    assert _linked_raw_paths({"write_paths": ["output/plain.txt"]}, root) == []
    assert EventStore(root).read_events()

    snapshot = readback_runtime(root)
    described = service.describe()

    assert snapshot["index_valid"] is True
    assert [(item["path"], item["scope"]) for item in snapshot["symlinks"]] == [("output/evil", SCOPE_OUTSIDE)]
    assert snapshot["symlink_question"] == QUESTION and snapshot["evidence_links"] == []
    note = snapshot["symlink_notes"][0]
    assert note.startswith("output/evil 是符号链接") and "未跟随" in note
    assert "output/evil/x.txt" in note and "output/evil/y.txt" in note and "事件或收据" in note
    assert described["code"] == "OK" and described["symlinks"] == snapshot["symlinks"]
    assert described["symlink_question"] == QUESTION and described["symlink_notes"] == snapshot["symlink_notes"]
    with original_open(outside_dir / "secret.txt", "rb") as handle:
        assert handle.read() == b"secret\n"
    assert list(outside_dir.iterdir()) == [outside_dir / "secret.txt"]


def test_relative_target_with_root_is_judged_and_written_below_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = bootstrapped(tmp_path)
    real = root / "output" / "real.txt"
    real.write_text("before\n", encoding="utf-8")
    leaf = root / "output" / "leaf.txt"
    leaf.symlink_to("real.txt")
    inode = real.stat().st_ino
    monkeypatch.chdir(tmp_path)

    links = _atomic_write(Path("output/leaf.txt"), "payload\n", root=root)

    assert real.read_text(encoding="utf-8") == "payload\n" and real.stat().st_ino == inode
    assert leaf.is_symlink() and os.readlink(leaf) == "real.txt"
    assert [(item["path"], item["scope"]) for item in links] == [("output/leaf.txt", SCOPE_IN_TASK)]
    assert drain_write_notes() == links


def test_relative_control_path_with_root_keeps_the_per_path_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = bootstrapped(tmp_path)
    task_md = root / "TASK.md"
    moved = root / "TASK.real.md"
    task_md.rename(moved)
    task_md.symlink_to("TASK.real.md")
    before = moved.read_bytes()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(PathSecurityError):
        _atomic_write(Path("TASK.md"), "replaced\n", root=root)

    assert moved.read_bytes() == before and task_md.is_symlink()
    assert drain_write_notes() == []
