"""Runtime leaf tests use only pytest temporary task roots."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.runtime import (
    DuplicateEventError,
    EventStore,
    ImmutableEventStoreError,
    MalformedEventError,
    ResultConflictError,
    StaleEpochError,
    bootstrap_task,
    compare_and_swap,
    readback_runtime,
    reduce_events,
    replay_events,
)


def event(event_id: str, kind: str, *, epoch: int = 0, payload: dict | None = None) -> dict:
    return {
        "schema": "runtime-event", "version": "v1", "event_id": event_id,
        "task_id": "task-runtime", "epoch": epoch, "event_type": kind,
        "occurred_at": f"2026-01-01T00:00:0{epoch}Z", "payload": payload or {},
    }


def test_bootstrap_tree_and_readback_are_canonical_projection_split(tmp_path):
    root = tmp_path / "task"
    snapshot = bootstrap_task(root, task_id="task-runtime", title="Runtime", steps=[{
        "step_id": "step-a", "objective": "execute step a",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input-a"],
        "outputs": ["output-a"], "acceptance": ["output-a is readable"],
    }])
    assert (root / "task-contract.yaml").is_file()
    assert (root / "TASK.md").is_file()
    assert (root / "metadata").is_file()
    assert (root / "INDEX").is_file()
    for name in ("BRIEF.yaml", "TODO.md", "LOG.md", "MEMORY.md"):
        assert (root / "runtime" / "steps" / "step-a" / name).is_file()
    assert (root / "runtime" / "state" / "events.jsonl").is_file()
    assert (root / "runtime" / "receipts").is_dir()
    assert (root / "runtime" / "evidence").is_dir()
    assert snapshot["state"]["revision"] == 0
    assert readback_runtime(root)["events"] == []


def test_append_replay_reducer_and_projection(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="task-runtime")
    store = EventStore(root)
    store.append(event("e1", "CREATED"))
    store.append(event("e2", "DISPATCHED"))
    store.append(event("e3", "EXECUTION_RECORDED", payload={"status": "SUCCEEDED"}))
    store.append(event("e4", "REVIEW_RECORDED", payload={"decision": "REWORK_REQUIRED"}))
    state = reduce_events(replay_events(store))
    assert state["execution_state"] == "READY"
    assert state["acceptance_state"] == "PENDING"
    assert "REWORK_REQUIRED" not in state.values()
    assert readback_runtime(root)["state"] == state


def test_result_idempotency_conflict_and_duplicate_rejection(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="task-runtime")
    store = EventStore(root)
    created = event("e1", "CREATED", payload={"result_id": "r1"})
    stored = store.append(created)
    assert stored["event_id"] == created["event_id"]
    assert stored["source_digest"]
    assert store.append(created) == stored
    with pytest.raises(ResultConflictError):
        store.append(event("e2", "CREATED", payload={"result_id": "r1"}))
    with pytest.raises(DuplicateEventError):
        store.append(event("e1", "CREATED"))


def test_cas_conflict_and_rejected_writes_leave_snapshot_unchanged(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="task-runtime")
    store = EventStore(root)
    store.append(event("e1", "CREATED"))
    before = (root / "runtime" / "state.yaml").read_bytes()
    with pytest.raises(StaleEpochError):
        store.append(event("bad", "DISPATCHED", epoch=1))
    assert (root / "runtime" / "state.yaml").read_bytes() == before
    state = readback_runtime(root)["state"]
    with pytest.raises(ImmutableEventStoreError):
        compare_and_swap(root, state["revision"], {**state, "revision": state["revision"] + 1})
    with pytest.raises(ImmutableEventStoreError):
        compare_and_swap(root, state["revision"], {**state, "revision": 99})


def test_corrupt_event_is_rejected_without_rewrite(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="task-runtime")
    path = root / "runtime" / "state" / "events.jsonl"
    path.write_text('{"not":"an event"}\n', encoding="utf-8")
    with pytest.raises((RuntimeError, ValueError)):
        EventStore(root).append(event("e1", "CREATED"))
    assert path.read_text(encoding="utf-8") == '{"not":"an event"}\n'


def test_event_source_digest_and_auxiliary_paths_are_fail_closed(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, task_id="task-runtime")
    bad = event("e1", "CREATED")
    bad["source_digest"] = "0" * 64
    with pytest.raises(MalformedEventError):
        EventStore(root).append(bad)
    outside = tmp_path / "outside.txt"
    with pytest.raises(RuntimeError):
        bootstrap_task(tmp_path / "escape", task_id="escape", auxiliary_files={"../outside.txt": "no"})
    assert not outside.exists()
