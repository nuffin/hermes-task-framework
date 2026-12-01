from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from schema import UnknownFieldError, ValidationError, validate


ACTOR = {"session_id": "session", "dispatch_id": "dispatch"}


def contract(task_id: str) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id,
            "title": task_id, "description": task_id, "execution_state": "PENDING",
            "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
            "execution_profile": "fast", "review_rounds": 0, "final_review": True,
            "steps": [], "metadata": {}}


def request(parent: str = "parent", child: str = "child", revision: int = 1) -> dict:
    return {"schema": "child-create-request", "version": "v1", "request_id": "request-1",
            "parent_task_id": parent, "expected_parent_epoch": 0,
            "expected_parent_revision": revision, "child_contract": contract(child),
            "child_step_briefs": []}


def test_child_create_request_is_strict_and_rejects_derived_paths():
    value = request()
    assert validate(value, "child-create-request")["request_id"] == "request-1"
    with pytest.raises(UnknownFieldError):
        validate({**value, "child_path": "outside"}, "child-create-request")
    with pytest.raises(ValidationError):
        validate({**value, "depth_confirmation": {"schema": "child-depth-confirmation"}}, "child-create-request")


def test_child_step_briefs_require_contract_order():
    value = request()
    value["child_contract"]["steps"] = ["first", "second"]
    brief = lambda step_id: {
        "step_id": step_id, "title": step_id, "objective": "do " + step_id,
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input"], "outputs": ["output"], "acceptance": ["accepted"],
    }
    value["child_step_briefs"] = [brief("second"), brief("first")]
    with pytest.raises(ValidationError, match="order"):
        validate(value, "child-create-request")


def test_child_create_commits_bidirectional_binding_and_replays(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root)
    service.bootstrap(contract("parent"), actor=ACTOR)
    result = service.child_create(request(), actor=ACTOR)
    assert result["event"]["event_type"] == "CHILD_CREATED"
    assert result["receipt"]["kind"] == "child-create"
    assert result["binding"]["binding_verified"] is True
    assert result["child"]["contract"]["parent_task_id"] == "parent"
    replay = service.child_create(request(), actor=ACTOR)
    assert replay["replay"] is True
    assert len(service.readback()["events"]) == 2


def test_child_create_stale_cas_has_zero_child_mutation(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root)
    service.bootstrap(contract("parent"), actor=ACTOR)
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request(revision=0), actor=ACTOR)
    assert failure.value.code == "CAS_CONFLICT"
    assert not (root / "subtasks").exists()
    assert len(service.readback()["events"]) == 1
