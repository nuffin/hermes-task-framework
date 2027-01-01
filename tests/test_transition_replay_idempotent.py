"""TF-G2 (audit tfa1): a same-actor retry of a committed ``result_id`` through
``GuardedMutationService._transition`` is ``REPLAY_IDEMPOTENT`` with zero writes.

Baseline v1.7.6: the legacy ``status`` writers (``DISPATCHED``) and ``reopen``
answered ``REPLAY_CONFLICT result_id already committed`` to the very same call
that had just committed, because the replay candidate lacked the attempt
binding phase2 freezes into the stored payload (``status``) and carried the
state epoch + 1 (``reopen``).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import dispatch_attempt_binding
from phase3 import GuardedMutationService, Phase3Error, cli
from phase3.service import _replay_matches

TASK_ID = "p3"
RESULT_ID = "r1"
VOLATILE = ("tmp", "cache")


def contract(task_id: str) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id, "title": task_id,
            "description": "replay", "execution_state": "PENDING", "acceptance_state": "PENDING",
            "epoch": 0, "auto_complete": False, "execution_profile": "fast", "review_rounds": 0,
            "final_review": False, "steps": [],
            "metadata": {"risk": "low", "allow_final_review_skip": True}}


def actor(suffix: str = "1") -> dict:
    return {"session_id": f"s{suffix}", "process_id": f"p{suffix}", "process_start_time": f"start-{suffix}",
            "boot_generation": "boot-1", "provider": "provA", "model": "modelA", "resolver": "test",
            "budget_snapshot": {"tokens": 100}}


def tree_bytes(root: Path) -> dict:
    """Every byte of the task tree outside the volatile ``tmp/`` and ``cache/`` directories."""
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and not any(part in VOLATILE for part in path.relative_to(root).parts)}


def events(root: Path) -> list[dict]:
    path = root / "runtime" / "state" / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def status_write(service: GuardedMutationService, who: dict, *, reason: str = "retry") -> dict:
    return service.status("in_progress", actor=who, expected_epoch=0, result_id=RESULT_ID, reason=reason)


def abandon_write(service: GuardedMutationService, who: dict, *, reason: str = "retry") -> dict:
    return service.abandon(actor=who, expected_epoch=0, result_id=RESULT_ID, reason=reason)


def reopen_setup(service: GuardedMutationService) -> None:
    service.abandon(actor=actor(), expected_epoch=0, result_id="terminal", reason="setup")


def reopen_write(service: GuardedMutationService, who: dict, *, reason: str = "retry") -> dict:
    return service.reopen(actor=who, expected_epoch=0, continues_from=TASK_ID, result_id=RESULT_ID)


WRITES = {
    "status": (None, status_write),      # DISPATCHED without a binding: phase2 freezes its own
    "abandon": (None, abandon_write),    # ABANDONED: already idempotent on the baseline, kept as the guard
    "reopen": (reopen_setup, reopen_write),  # REOPENED: the event lands at epoch + 1
}


def service_for(tmp_path: Path) -> GuardedMutationService:
    service = GuardedMutationService(tmp_path / TASK_ID)
    service.bootstrap(contract(TASK_ID), actor=actor())
    return service


@pytest.mark.parametrize("verb", sorted(WRITES))
def test_same_actor_retry_of_a_committed_result_id_is_idempotent_with_zero_writes(tmp_path, verb):
    setup, write = WRITES[verb]
    service = service_for(tmp_path)
    if setup is not None:
        setup(service)
    first = write(service, actor())
    assert "event" in first
    before = tree_bytes(service.root)
    committed = events(service.root)

    replay = write(service, actor())

    assert replay["code"] == "REPLAY_IDEMPOTENT"
    assert replay["mutation_applied"] is False
    assert replay["exit_code"] == 0
    assert replay["details"] == {"result_id": RESULT_ID}
    assert tree_bytes(service.root) == before
    assert events(service.root) == committed


@pytest.mark.parametrize("verb", sorted(WRITES))
def test_another_actor_retry_of_the_same_result_id_still_conflicts_with_zero_writes(tmp_path, verb):
    setup, write = WRITES[verb]
    service = service_for(tmp_path)
    if setup is not None:
        setup(service)
    write(service, actor())
    before = tree_bytes(service.root)

    with pytest.raises(Phase3Error) as info:
        write(service, actor("2"))

    assert info.value.code == "REPLAY_CONFLICT"
    assert tree_bytes(service.root) == before


def test_same_actor_changed_content_with_the_same_result_id_still_conflicts_with_zero_writes(tmp_path):
    service = service_for(tmp_path)
    status_write(service, actor(), reason="first")
    before = tree_bytes(service.root)

    with pytest.raises(Phase3Error) as info:
        status_write(service, actor(), reason="changed")

    assert info.value.code == "REPLAY_CONFLICT"
    assert tree_bytes(service.root) == before


def test_status_event_freezes_the_shared_dispatch_binding_into_its_payload(tmp_path):
    service = service_for(tmp_path)
    status_write(service, actor())
    (event,) = [item for item in events(service.root) if item["event_type"] == "DISPATCHED"]
    binding = dispatch_attempt_binding(TASK_ID, 0, event["actor"])
    assert event["payload"]["attempt_id"] == binding["attempt_id"]
    assert event["payload"]["attempt"] == binding
    assert event["payload"]["attempt"]["actor"]["model"] == "modelA"
    # The candidate the service derives for the retry compares equal to that event.
    candidate = {"legacy_status": "in_progress", "reason": "retry", "result_id": RESULT_ID,
                 "attempt_id": binding["attempt_id"], "attempt": binding}
    assert _replay_matches(event, task_id=TASK_ID, epoch=0, event_type="DISPATCHED",
                           actor=event["actor"], payload=candidate)


def test_cli_status_retry_is_idempotent_with_zero_writes(tmp_path, capsys):
    root = tmp_path / TASK_ID
    contract_path = tmp_path / "contract.json"
    contract_path.write_text(json.dumps(contract(TASK_ID)), encoding="utf-8")
    flags = ["--root", str(root), "--authorized-root", str(tmp_path),
             "--session-id", "s1", "--process-id", "p1", "--process-start-time", "1", "--boot-generation", "b1",
             "--model", "modelA", "--provider", "provA"]
    rc = cli.main([*flags, "bootstrap", str(contract_path), "--repository-policy", "create-authorized"])
    assert rc == 0 and "event" in json.loads(capsys.readouterr().out)
    command = [*flags, "status", "in_progress", "--expected-epoch", "0", "--result-id", "d1", "--reason", "tfx4b"]
    rc = cli.main(command)
    assert rc == 0 and "event" in json.loads(capsys.readouterr().out)
    before = tree_bytes(root)

    rc = cli.main(command)
    replay = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert replay["code"] == "REPLAY_IDEMPOTENT"
    assert replay["mutation_applied"] is False
    assert tree_bytes(root) == before
