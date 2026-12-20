"""Guarded recovery for a DISPATCHED event whose dispatch id lives only in ``payload.attempt``.

Before the fix the legacy ``status`` transition (``active`` / ``in_progress``)
wrote a DISPATCHED event with no top-level ``payload.dispatch_id``; the
dispatch id sat only in ``payload.attempt.dispatch_id`` and in the event
identity.  ``_dispatch_attempt_binding`` accepted the nested attempt only
when its ``dispatch_id`` was empty or equal to ``payload.dispatch_id``, so it
refused the framework's own event and every guarded repair/reindex plan came
back empty with an ``INSPECT_BLOCKED`` finding.

``tests/fixtures/tp-dispatched-attempt-binding`` is the exact-artifact
fixture for that shape (built by ``tests/tools/build_dispatched_attempt_binding_fixture.py``).
"""
from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService
from phase2.receipts import build_receipt
from phase2.repair import _repair_receipt_source, repair_fill_plan
from phase2.runtime import RuntimeIntegrityError, _dispatch_attempt_binding, readback_runtime
from phase2.validator import canonicalize, content_digest
from phase3.service import GuardedMutationService

FIXTURE = ROOT / "tests" / "fixtures" / "tp-dispatched-attempt-binding"


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def make_service(root: Path) -> GuardedMutationService:
    contract = {
        "schema": "task-contract", "version": "v1", "task_id": "repair-task",
        "title": "Repair task", "description": "repair test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"],
    }
    steps = [{"step_id": "step-1", "title": "step", "objective": "execute step",
              "execution_mode": "FLAT",
              "brief_role": {"unit_kind": "deliverable", "terminal": True},
              "work_type": "code", "assigned_level": "L1",
              "inputs": ["input"], "outputs": ["output"],
              "acceptance": ["output is readable"]}]
    MutationService(root).bootstrap(contract, steps=steps, actor=actor("bootstrap"))
    return GuardedMutationService(root)


def _copy_fixture(tmp_path: Path) -> Path:
    root = tmp_path / FIXTURE.name
    shutil.copytree(FIXTURE, root)
    for path in root.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    return root


def _events(root: Path) -> list[dict]:
    text = (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _dispatched(root: Path) -> dict:
    found = [event for event in _events(root) if event.get("event_type") == "DISPATCHED"]
    assert len(found) == 1
    return found[0]


def _state(root: Path) -> dict:
    return yaml.safe_load((root / "runtime" / "state.yaml").read_text(encoding="utf-8"))


def _task_id(root: Path) -> str:
    return yaml.safe_load((root / "task-contract.yaml").read_text(encoding="utf-8"))["task_id"]


def _assert_legacy_shape(root: Path) -> tuple[dict, dict]:
    event = _dispatched(root)
    payload = event["payload"]
    assert "dispatch_id" not in payload
    assert payload["attempt"]["dispatch_id"] == "dispatch-status"
    assert event["actor"]["dispatch_id"] == "dispatch-status"
    assert payload["legacy_status"] == "active"
    state = _state(root)
    assert "dispatch_id" not in state
    return event, state


def test_fixture_is_the_legacy_status_shape(tmp_path):
    root = _copy_fixture(tmp_path)
    event, state = _assert_legacy_shape(root)
    assert state["execution_state"] == "RUNNING"
    assert state["attempt_id"] == event["payload"]["attempt_id"] == event["payload"]["attempt"]["attempt_id"]
    # The canonical facts verify on their own; only the INDEX projection is stale.
    assert readback_runtime(root, allow_stale_index=True)["state"]["attempt_id"] == state["attempt_id"]
    plan = repair_fill_plan(root, authorized_root=root.parent)
    assert plan["source_valid"] is True
    assert any(item["code"] == "INDEX_DRIFT" for item in plan["findings"] if not item.get("inspect_only"))


@pytest.mark.parametrize("operation", ["repair-apply", "reindex-apply"])
def test_legacy_status_dispatched_event_yields_a_non_empty_guarded_plan(tmp_path, operation):
    root = _copy_fixture(tmp_path)
    event, state = _assert_legacy_shape(root)
    task_id = _task_id(root)
    attempt_id = state["attempt_id"]

    bound_event, bound_attempt = _dispatch_attempt_binding(_events(root), task_id=task_id, state=state)
    assert bound_event == event
    assert bound_attempt == attempt_id

    plan = repair_fill_plan(root, operation=operation, authorized_root=root.parent)
    blocked = [item for item in plan["findings"] if item["code"] == "INSPECT_BLOCKED"]
    assert blocked == [], blocked
    assert plan["source_valid"] is True
    assert plan["write_set"], plan
    assert [item["action"] for item in plan["write_set"]] == ["rebuild-index"]
    assert plan["write_set"][0]["path"] == "INDEX"
    assert plan["write_set"][0]["scope"] == ("canonical-index" if operation == "reindex-apply" else "task-root")
    assert "record-receipt" in {item["action"] for item in plan["system_set"]}


def test_repair_receipt_source_accepts_legacy_attempt_dispatch_id(tmp_path):
    root = _copy_fixture(tmp_path)
    _assert_legacy_shape(root)
    snapshot = {
        "contract": {"task_id": _task_id(root)},
        "state": _state(root),
        "events": _events(root),
    }
    source_event, attempt_id = _repair_receipt_source(snapshot)
    assert source_event == _dispatched(root)
    assert attempt_id == snapshot["state"]["attempt_id"]


def test_status_dispatched_writes_dispatch_id_at_payload_top_level(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    result = service.status("active", actor=actor("status"))
    event = result["event"]
    assert event["event_type"] == "DISPATCHED"
    assert event["payload"]["dispatch_id"] == "dispatch-status"
    assert event["payload"]["attempt"]["dispatch_id"] == "dispatch-status"
    assert event["actor"]["dispatch_id"] == "dispatch-status"
    attempt_id = event["payload"]["attempt_id"]
    assert attempt_id == event["payload"]["attempt"]["attempt_id"]
    # The reducer projects the top-level id exactly as it does for ``dispatch``.
    state = readback_runtime(root)["state"]
    assert state["attempt_id"] == attempt_id
    assert state["dispatch_id"] == "dispatch-status"
    assert state["execution_state"] == "RUNNING"

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    assert [item["code"] for item in plan["findings"] if item["code"] == "INSPECT_BLOCKED"] == []
    assert [item["action"] for item in plan["write_set"]] == ["rebuild-index"]
    source_event, bound_attempt = _repair_receipt_source({
        "contract": {"task_id": "repair-task"}, "state": state,
        "events": [json.loads(line) for line in (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()],
    })
    assert source_event["event_type"] == "DISPATCHED"
    assert bound_attempt == attempt_id


def test_conflicting_payload_and_attempt_dispatch_id_is_rejected(tmp_path):
    root = _copy_fixture(tmp_path)
    task_id = _task_id(root)
    state = _state(root)
    events = _events(root)
    conflicting = copy.deepcopy(events)
    dispatched = next(event for event in conflicting if event["event_type"] == "DISPATCHED")
    dispatched["payload"]["dispatch_id"] = "dispatch-other"
    assert dispatched["payload"]["attempt"]["dispatch_id"] == "dispatch-status"
    with pytest.raises(RuntimeIntegrityError, match="attempt dispatch_id mismatches event"):
        _dispatch_attempt_binding(conflicting, task_id=task_id, state=state)
    with pytest.raises(RuntimeIntegrityError, match="attempt dispatch_id mismatches event"):
        _repair_receipt_source({"contract": {"task_id": task_id}, "state": state, "events": conflicting})
    # The reverse direction conflicts too: the nested attempt names another dispatch.
    reversed_conflict = copy.deepcopy(events)
    reversed_dispatched = next(event for event in reversed_conflict if event["event_type"] == "DISPATCHED")
    reversed_dispatched["payload"]["dispatch_id"] = "dispatch-status"
    reversed_dispatched["payload"]["attempt"]["dispatch_id"] = "dispatch-other"
    with pytest.raises(RuntimeIntegrityError, match="attempt dispatch_id mismatches event"):
        _dispatch_attempt_binding(reversed_conflict, task_id=task_id, state=state)
    # Equal top-level and nested ids stay bound.
    agreeing = copy.deepcopy(events)
    agreeing_dispatched = next(event for event in agreeing if event["event_type"] == "DISPATCHED")
    agreeing_dispatched["payload"]["dispatch_id"] = "dispatch-status"
    bound_event, bound_attempt = _dispatch_attempt_binding(agreeing, task_id=task_id, state=state)
    assert bound_event is agreeing_dispatched
    assert bound_attempt == state["attempt_id"]


@pytest.mark.parametrize("bad", [7, "", True, ["dispatch-status"]])
def test_non_string_attempt_dispatch_id_is_rejected(tmp_path, bad):
    root = _copy_fixture(tmp_path)
    task_id = _task_id(root)
    state = _state(root)
    events = _events(root)
    dispatched = next(event for event in events if event["event_type"] == "DISPATCHED")
    dispatched["payload"]["attempt"]["dispatch_id"] = bad
    with pytest.raises(RuntimeIntegrityError, match="dispatch_id is invalid"):
        _dispatch_attempt_binding(events, task_id=task_id, state=state)


def test_legacy_shape_dispatch_still_rejects_mismatched_receipt_attempt_binding(tmp_path):
    root = _copy_fixture(tmp_path)
    _assert_legacy_shape(root)
    attempt_id = _state(root)["attempt_id"]
    receipts = [
        (path, json.loads(path.read_text(encoding="utf-8")))
        for path in sorted((root / "runtime" / "receipts").glob("*.json"))
    ]
    path, execution = next((path, value) for path, value in receipts if value["kind"] == "execution")
    assert execution["attempt_id"] == attempt_id
    forged = build_receipt(
        task_id=execution["task_id"], epoch=execution["epoch"], kind=execution["kind"],
        result=execution["result"], source_digest=execution["source_digest"],
        receipt_id=execution["receipt_id"], step_id=execution.get("step_id"),
        attempt_id="attempt-not-the-dispatch", identity=execution.get("identity"),
        created_at=execution["created_at"],
    )
    path.write_text(canonicalize(forged) + "\n", encoding="utf-8")
    # The INDEX projection of the fixture is deliberately stale; the receipt
    # binding is checked independently of it.
    with pytest.raises(RuntimeIntegrityError, match="receipt attempt binding mismatch"):
        readback_runtime(root, allow_stale_index=True)


def test_legacy_shape_dispatch_still_rejects_unbound_legacy_repair_receipt(tmp_path):
    root = _copy_fixture(tmp_path)
    event, state = _assert_legacy_shape(root)
    task_id = _task_id(root)
    legacy = build_receipt(
        task_id=task_id, epoch=event["epoch"], kind="repair",
        result={"operation": "repair-apply"}, source_digest=content_digest(event),
        receipt_id=f"receipt-repair-apply-{content_digest(event)[:20]}",
        identity=event["actor"],
    )
    assert "attempt_id" not in legacy
    (root / "runtime" / "receipts" / f"{legacy['receipt_id']}.json").write_text(
        canonicalize(legacy) + "\n", encoding="utf-8",
    )
    with pytest.raises(RuntimeIntegrityError, match="legacy receipt binding mismatch"):
        readback_runtime(root, allow_stale_index=True)
    # The binding check itself passes for the legacy shape; it is the receipt
    # that does not bind, so the plan stays closed on it as before.
    bound_event, bound_attempt = _dispatch_attempt_binding(_events(root), task_id=task_id, state=state)
    assert bound_event == event and bound_attempt == state["attempt_id"]
