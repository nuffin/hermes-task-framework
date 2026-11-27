from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from phase3.cli import build_parser
from phase3.registry import COMMANDS


ACTOR = {"session_id": "session", "dispatch_id": "dispatch"}


def contract(task_id: str) -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": task_id, "description": task_id, "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "execution_profile": "fast", "review_rounds": 0, "final_review": True,
        "steps": [], "metadata": {},
    }


def request(parent: str, child: str, revision: int, *, request_id: str | None = None,
            confirmation: dict | None = None, title: str | None = None) -> dict:
    child_value = contract(child)
    if title is not None:
        child_value["title"] = title
    value = {
        "schema": "child-create-request", "version": "v1",
        "request_id": request_id or f"request-{child}",
        "parent_task_id": parent, "expected_parent_epoch": 0,
        "expected_parent_revision": revision, "child_contract": child_value,
        "child_step_briefs": [],
    }
    if confirmation is not None:
        value["depth_confirmation"] = confirmation
    return value


def child_dir(root: Path) -> Path:
    return next((root / "subtasks").iterdir())


def test_event_receipt_and_contract_bind_the_same_identities(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)

    result = service.child_create(request("parent", "child", 1), actor=ACTOR)
    event = result["event"]
    receipt = result["receipt"]
    child = result["child"]["contract"]
    payload = event["payload"]

    assert event["event_type"] == "CHILD_CREATED"
    assert receipt["kind"] == "child-create"
    assert payload["parent"]["task_id"] == receipt["result"]["parent"]["task_id"] == "parent"
    assert payload["child"]["task_id"] == receipt["result"]["child"]["task_id"] == child["task_id"] == "child"
    assert child["parent_task_id"] == payload["parent"]["task_id"]
    assert child["parent_link_id"] == payload["parent_link_id"]
    assert child["parent_revision"] == payload["parent"]["revision_before"]
    assert receipt["source_digest"] == result["binding"]["parent_snapshot_id"]
    assert receipt["result"]["readback"]["binding_verified"] is True


def test_depth_guard_is_zero_write_then_authorized_nested_create_succeeds(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    first = service.child_create(request("parent", "child", 1), actor=ACTOR)
    child_root = child_dir(root)
    nested = MutationService(child_root, authorized_root=tmp_path)
    before = sorted(str(path.relative_to(child_root)) for path in child_root.rglob("*"))

    with pytest.raises(MutationRejected) as failure:
        nested.child_create(request("child", "grandchild", 1), actor=ACTOR)
    assert failure.value.code == "CONFIRMATION_REQUIRED"
    assert not (child_root / "subtasks").exists()
    assert before == sorted(str(path.relative_to(child_root)) for path in child_root.rglob("*"))

    marker = {
        "schema": "child-depth-confirmation", "version": "v1",
        "kind": "explicit-current-confirmation", "confirmed": True,
        "confirmation_id": "confirmation-1", "authorized_input_id": "authorization-1",
        "parent_task_id": "child", "parent_epoch": 0, "parent_revision": 1,
        "confirmed_depth": 2,
    }
    result = nested.child_create(
        request("child", "grandchild", 1, confirmation=marker), actor=ACTOR
    )
    grandchild = result["child"]["contract"]
    assert grandchild["depth"] == 2
    assert grandchild["parent_task_id"] == "child"
    assert grandchild["parent_root_relpath"].endswith("/subtasks/" + child_root.name)
    assert next((child_root / "subtasks").iterdir()).is_dir()


def test_replay_changed_child_content_is_conflict(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.child_create(request("parent", "child", 1), actor=ACTOR)
    with pytest.raises(MutationRejected) as failure:
        service.child_create(
            request("parent", "child", 1, title="changed"), actor=ACTOR
        )
    assert failure.value.code == "REPLAY_CONFLICT"
    assert len(service.readback()["events"]) == 2


def test_subtasks_symlink_and_invalid_parent_fail_closed(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, root / "subtasks")
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child", 1), actor=ACTOR)
    assert failure.value.code in {"PATH_ESCAPE", "BLOCKED"}
    assert not any(outside.iterdir())

    missing = MutationService(tmp_path / "missing", authorized_root=tmp_path)
    with pytest.raises(Exception):
        missing.child_create(request("missing", "child", 0), actor=ACTOR)


def test_cli_registry_parity_includes_one_child_create_operation():
    parser = build_parser()
    choices = set(parser._subparsers._group_actions[0].choices)
    assert choices == {name for name, spec in COMMANDS.items() if spec.cli_available}
    assert "child-create" in choices
    assert "child-of-child-create" not in choices
