"""Each guarded reindex / repair apply in one dispatch attempt records its own receipt.

Before this change the receipt id was ``receipt-{operation}-{source_digest[:20]}``,
constant per attempt, so a second reindex (every ledger edit after a refresh makes
INDEX stale again) or a second repair collided with the first receipt and was refused
with ``legacy receipt binding mismatch`` — after the journal had been written, which
left the task in ``needs_recovery``.  A lifecycle write attempted on a stale INDEX was
also recorded as recovery state although nothing had been written.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

from test_guarded_repair_apply import (  # noqa: E402
    actor, apply, make_service, repair_check, repair_fill_plan, snapshot,
)
from phase2.validator import content_digest  # noqa: E402
from phase3.service import GuardedMutationService, Phase3Error  # noqa: E402


def _reindex(service: GuardedMutationService, root: Path, *, name: str) -> dict:
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    assert plan.get("plan_digest"), plan
    bound = actor(name); bound["task_root"] = str(root)
    approval = {"approved": True, "plan_digest": plan["plan_digest"], "actor_identity_digest": content_digest(bound),
                "authorized_root": plan["authorized_root"], "scope": plan["scope"]}
    result = service.reindex_apply(plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=actor(name))
    assert result["code"] == "OK", result
    return result


def _add_file(root: Path, name: str) -> None:
    path = root / "runtime" / "evidence" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{name}\n", encoding="utf-8")


def _seed_markers(root: Path, note: str) -> None:
    (root / "needs_recovery.json").write_text(
        json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": note}) + "\n", encoding="utf-8")
    (root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n",
        encoding="utf-8")


def _evidence(root: Path, name: str) -> list[dict]:
    raw = (root / "runtime" / "evidence" / name).read_bytes()
    digest = content_digest(raw)
    return [{"evidence_id": f"e-{name}", "task_id": "repair-task", "step_id": "step-1", "epoch": 0, "kind": "readback",
             "path": f"runtime/evidence/{name}", "digest": digest, "readback_digest": digest}]


def test_reindex_twice_in_one_attempt_records_two_bound_receipts(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    attempt_id = dispatch["state"]["attempt_id"]

    _add_file(root, "a.txt")
    first = _reindex(service, root, name="reindex-1")
    base_id = first["receipt"]["receipt_id"]
    assert base_id.startswith("receipt-reindex-apply-") and "-apply-" in base_id
    assert base_id.count("-") == 3  # receipt-reindex-apply-<20 hex>: no suffix
    assert first["receipt"]["attempt_id"] == attempt_id
    assert not (root / "needs_recovery.json").exists()

    _add_file(root, "b.txt")
    assert any(item.startswith("INDEX_DRIFT") for item in repair_check(root)["findings"])
    second = _reindex(service, root, name="reindex-2")
    second_id = second["receipt"]["receipt_id"]
    assert second_id == f"{base_id}-2"
    assert second["receipt"]["attempt_id"] == attempt_id
    assert (root / "runtime" / "receipts" / f"{base_id}.json").exists()
    assert (root / "runtime" / "receipts" / f"{second_id}.json").exists()
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert repair_check(root)["findings"] == []
    # The task keeps accepting lifecycle writes after the refresh.
    execution = service.execution_record("SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id, result_id="after-two-reindexes", evidence=_evidence(root, "a.txt"))
    assert execution["state"]["execution_state"] == "SUCCEEDED"


def test_repair_twice_in_one_attempt_records_two_bound_receipts(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    attempt_id = dispatch["state"]["attempt_id"]

    _seed_markers(root, "first incident")
    first_plan = repair_fill_plan(root, authorized_root=root.parent)
    first = apply(service, first_plan, name="repair-1")
    assert first["code"] == "OK", first
    base_id = first["receipt"]["receipt_id"]
    assert base_id.count("-") == 3
    assert first["receipt"]["attempt_id"] == attempt_id
    assert not (root / "needs_recovery.json").exists()

    _seed_markers(root, "second incident")
    second_plan = repair_fill_plan(root, authorized_root=root.parent)
    second = apply(service, second_plan, name="repair-2")
    assert second["code"] == "OK", second
    assert second["receipt"]["receipt_id"] == f"{base_id}-2"
    assert second["receipt"]["attempt_id"] == attempt_id
    assert not (root / "needs_recovery.json").exists()
    assert repair_check(root)["findings"] == []


def test_lifecycle_write_on_stale_index_is_blocked_without_recovery_state(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    attempt_id = dispatch["state"]["attempt_id"]
    _add_file(root, "late.txt")
    before = snapshot(root)

    with pytest.raises(Phase3Error) as info:
        service.execution_record("SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id, result_id="too-early")
    assert info.value.code == "BLOCKED"
    assert "INDEX entries are stale" in str(info.value)
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert not (root / ".mutation-recovery-history.jsonl").exists()
    assert snapshot(root) == before  # nothing was written

    refreshed = _reindex(service, root, name="reindex")
    assert refreshed["code"] == "OK"
    execution = service.execution_record("SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id, result_id="after-refresh", evidence=_evidence(root, "late.txt"))
    assert execution["state"]["execution_state"] == "SUCCEEDED"
