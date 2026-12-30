"""(A) child-create directory naming: one rule shared with top-level create (D86 ①-⑤)."""
from __future__ import annotations

import datetime as dt
import re
import runpy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
import phase2.mutation as mutation_module  # noqa: E402
from test_child_create_integration import ACTOR, contract, request  # noqa: E402
from test_reparent_check import FRAMEWORK, files
from phase2.mutation import MutationService
from phase2.runtime import bootstrap_task, task_directory_name
from phase2.validator import content_digest

NAME = re.compile(r"^\d{8}-\d{6}\.(?P<task>.+)-(?P<hash>[0-9a-f]{6})$")
PINNED = dt.datetime(2026, 12, 29, 21, 22, 16)


def local_stamp(iso_utc: str) -> str:
    return dt.datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone().strftime("%Y%m%d-%H%M%S")


def test_rule_shape_and_injected_moment():
    assert task_directory_name("eir538-job", "d80297", PINNED) == "20261229-212216.eir538-job-d80297"
    assert NAME.fullmatch(task_directory_name("x", "abc123"))
    assert task_directory_name("a/b", "abc123", PINNED) == "20261229-212216.a-b-abc123"


def test_pinned_moment_gives_exact_name_and_hash_is_link_digest(tmp_path, monkeypatch):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    monkeypatch.setattr(mutation_module, "task_directory_name",
                        lambda task_id, hash6, moment=None: task_directory_name(task_id, hash6, PINNED))
    result = service.child_create(request("parent", "eir538-job", 1), actor=ACTOR)
    link = result["event"]["payload"]["parent_link_id"]
    # ②: hash6 == link_id[-6:], and link_id is the deterministic request digest.
    assert link == "child-link-" + content_digest({"request_id": "request-eir538-job", "parent_task_id": "parent",
                                                   "child_task_id": "eir538-job"})[:24]
    child = root / "subtasks" / f"20261229-212216.eir538-job-{link[-6:]}"
    assert child.is_dir() and [p.name for p in (root / "subtasks").iterdir()] == [child.name]
    assert result["event"]["payload"]["child"]["root_relpath"] == child.relative_to(tmp_path).as_posix()
    match = NAME.fullmatch(child.name)
    assert match.group("task") == "eir538-job" and match.group("hash") == link[-6:]


def test_production_stamp_matches_child_created_within_one_second(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    result = service.child_create(request("parent", "child", 1), actor=ACTOR)
    name = next((root / "subtasks").iterdir()).name
    match = NAME.fullmatch(name)
    assert match and match.group("task") == "child" and not name.startswith("child-")
    assert match.group("hash") == result["event"]["payload"]["parent_link_id"][-6:]
    created = local_stamp(result["child"]["events"][0]["occurred_at"])
    assert abs((dt.datetime.strptime(name[:15], "%Y%m%d-%H%M%S") - dt.datetime.strptime(created, "%Y%m%d-%H%M%S")).total_seconds()) <= 1


def test_same_request_replays_same_directory_with_zero_writes(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    first = service.child_create(request("parent", "child", 1), actor=ACTOR)
    name = next((root / "subtasks").iterdir()).name
    before = files(root)
    second = service.child_create(request("parent", "child", 1), actor=ACTOR)
    assert second["replay"] is True and second["receipt"] == first["receipt"]
    assert [p.name for p in (root / "subtasks").iterdir()] == [name] and files(root) == before


def test_child_tree_writes_no_readme_memory_changelog_and_matches_bootstrap_skeleton(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.child_create(request("parent", "child", 1), actor=ACTOR)
    child = next((root / "subtasks").iterdir())
    names = {p.relative_to(child).as_posix() for p in child.rglob("*")}
    # ⑤: no README.md / MEMORY.md / CHANGELOG.md, no legacy projection or repo policy.
    assert not names & {"README.md", "MEMORY.md", "CHANGELOG.md", ".gitignore", ".hermes-task.json"}
    top = tmp_path / "top"
    bootstrap_task(top, contract("top"))
    top_names = {p.relative_to(top).as_posix() for p in top.rglob("*")}
    extra = names - top_names
    assert not top_names - names and len(extra) == 1 and next(iter(extra)).startswith("runtime/receipts/")


def test_top_level_create_rule_is_byte_identical(tmp_path, monkeypatch):
    """④ manage_task.py wiring: the wrapper delegates to the same rule.

    The wiring itself is not observable through cmd_create -- old and new rules
    produce byte-identical names, so no output assertion can tell them apart.
    The behavioural regression guard for ④ is tests/test_nested_subtasks.py:63
    (the top-level name pattern); this test only pins the delegation.
    """
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    namespace = runpy.run_path(str(FRAMEWORK / "scripts" / "manage_task.py"))
    rule = namespace["_task_directory_name"]
    stamp = rule("child", "abc123")[:15]
    assert re.fullmatch(r"\d{8}-\d{6}", stamp) and rule("child", "abc123") == f"{stamp}.child-abc123"
    assert rule("child", "abc123") == task_directory_name("child", "abc123")
