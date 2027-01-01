"""TF-G13 (audit tfa1), ``continue`` half: a repeated ``continue`` is idempotent.

``continue`` never goes through ``_transition``: the source gets no event, the
write is the destination's ``bootstrap`` (its ``CREATED`` event and receipt).
Baseline v1.7.7 answered a retry of the very same call with ``CAS_CONFLICT
task root is not empty`` (exit 70), indistinguishable from a root occupied by
another task.  The retry is now compared the way ``_transition`` compares a
replay since v1.7.7 (``_replay_matches`` over the stored ``CREATED`` event,
whole actor, destination binding): the same continuation by the same actor
under the same ``result_id`` is ``REPLAY_IDEMPOTENT``; anything else is
refused with zero writes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.contracts import EXIT_DOMAIN, result_exit
from phase3 import GuardedMutationService, Phase3Error, cli
from phase3.service import _replay_matches

TASK_ID = "source"
RESULT_ID = "c1"
VOLATILE = ("tmp", "cache")


def contract(task_id: str = TASK_ID) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id, "title": task_id,
            "description": "continue replay", "execution_state": "PENDING", "acceptance_state": "PENDING",
            "epoch": 0, "auto_complete": True, "execution_profile": "fast", "review_rounds": 0,
            "final_review": False, "steps": [],
            "metadata": {"risk": "low", "allow_auto_complete": True, "allow_final_review_skip": True}}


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


def terminal_source(tmp_path: Path) -> GuardedMutationService:
    """An ``auto_complete`` source in a terminal state (CANCELLED): exactly what ``continue`` requires."""
    service = GuardedMutationService(tmp_path / TASK_ID, authorized_root=tmp_path)
    service.bootstrap(contract(), actor=actor())
    service.abandon(actor=actor(), expected_epoch=0, result_id="abandon", reason="setup")
    return service


def continue_write(service: GuardedMutationService, who: dict, new_root: Path, *, result_id: str | None = RESULT_ID,
                   expected_epoch: int = 0, new_contract: dict | None = None) -> dict:
    return service.continue_task(actor=who, expected_epoch=expected_epoch, continues_from=TASK_ID,
                                 new_root=new_root, result_id=result_id, new_contract=new_contract)


# --- 1. the retry is idempotent ------------------------------------------------------

def test_same_actor_retry_of_continue_is_idempotent_with_zero_writes(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    first = continue_write(service, actor(), destination)
    assert "event" in first and first["command"] == "continue"
    assert first["contract"]["continues_from"] == TASK_ID
    source_before, destination_before = tree_bytes(service.root), tree_bytes(destination)
    committed = events(destination)

    replay = continue_write(service, actor(), destination)

    assert replay["code"] == "REPLAY_IDEMPOTENT"
    assert replay["message"] == "result_id was already committed"
    assert replay["mutation_applied"] is False
    assert replay["exit_code"] == 0 and result_exit(replay) == 0
    assert replay["command"] == "continue"
    assert replay["source_task"] == str(service.root)
    assert replay["new_root"] == str(destination)
    assert replay["continues_from"] == TASK_ID and replay["source_epoch"] == 0
    assert replay["details"] == {"result_id": RESULT_ID, "new_root": str(destination), "continues_from": TASK_ID,
                                 "source_epoch": 0, "task_id": first["contract"]["task_id"]}
    assert tree_bytes(service.root) == source_before
    assert tree_bytes(destination) == destination_before
    assert events(destination) == committed


def test_retry_without_a_result_id_replays_the_default_continuation_id(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination, result_id=None)
    before = tree_bytes(destination)

    replay = continue_write(service, actor(), destination, result_id=None)

    assert replay["code"] == "REPLAY_IDEMPOTENT"
    assert replay["details"]["result_id"] == "continuation"
    assert tree_bytes(destination) == before


def test_the_replay_compares_the_destination_created_event_with_the_destination_actor(tmp_path):
    """The comparator is ``_transition``'s: the stored ``CREATED`` event equals the candidate built from the retry."""
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination)
    stored = next(event for event in events(destination) if event["event_type"] == "CREATED")

    # The destination actor is the source identity re-rooted at the destination
    # (``identity_source`` is filled in by the service's identity check).
    destination_actor = {"identity_source": "explicit", **actor(), "task_root": str(destination)}
    candidate = {"execution_state": "PENDING", "acceptance_state": "PENDING", "result_id": RESULT_ID}
    assert _replay_matches(stored, task_id=stored["task_id"], epoch=0, event_type="CREATED",
                           actor=destination_actor, payload=candidate)
    assert stored["actor"]["task_root"] == str(destination)


# --- 2. everything else is refused with zero writes --------------------------------

def test_another_actor_retry_of_the_same_result_id_is_replay_conflict_with_zero_writes(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination)
    before_source, before_destination = tree_bytes(service.root), tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor("2"), destination)

    assert info.value.code == "REPLAY_CONFLICT"
    assert info.value.exit_code == 2
    assert RESULT_ID in str(info.value) and "another actor" in str(info.value)
    assert tree_bytes(service.root) == before_source
    assert tree_bytes(destination) == before_destination


def test_same_actor_retry_with_another_new_contract_is_replay_conflict_with_zero_writes(tmp_path):
    """Same ``result_id``, different content: the destination binds another ``task_id``."""
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination, new_contract={"task_id": "custom-a", "title": "a"})
    before = tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor(), destination, new_contract={"task_id": "custom-b", "title": "b"})

    assert info.value.code == "REPLAY_CONFLICT"
    assert tree_bytes(destination) == before


def test_retry_after_the_source_reopened_is_refused_with_zero_writes(tmp_path):
    """The destination binds the source at epoch 0; a retry against the reopened source is not that continuation.

    ``continue_task`` checks the source before it looks at the destination: the reopened source no
    longer satisfies its source preconditions, so the retry is refused by one of them (``BLOCKED``,
    exit 13) and never reaches the replay comparison.  It is not ``REPLAY_IDEMPOTENT`` and writes
    nothing."""
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination)
    service.reopen(actor=actor(), expected_epoch=0, continues_from=TASK_ID, result_id="reopen")
    before_source, before_destination = tree_bytes(service.root), tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor(), destination, expected_epoch=1)
    assert info.value.code == "BLOCKED"
    assert info.value.exit_code == EXIT_DOMAIN
    # one of the source preconditions of continue_task (phase3/service.py), checked before the destination
    assert str(info.value) in {
        "continue requires a terminal source task",
        "a succeeded source must pass acceptance before continuation",
        "auto_complete=false requires an explicit reopen in a new epoch",
    }
    assert tree_bytes(service.root) == before_source
    assert tree_bytes(destination) == before_destination

def test_retry_with_another_result_id_is_cas_conflict_naming_the_occupant_with_zero_writes(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    continue_write(service, actor(), destination)
    before_source, before_destination = tree_bytes(service.root), tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor(), destination, result_id="c2")

    assert info.value.code == "CAS_CONFLICT"
    assert info.value.exit_code == 2
    assert "c1" in str(info.value) and "c2" in str(info.value) and "--new-root" in str(info.value)
    assert info.value.details["occupied_by_result_id"] == RESULT_ID
    assert tree_bytes(service.root) == before_source
    assert tree_bytes(destination) == before_destination


def test_retry_when_the_destination_holds_another_task_is_cas_conflict_with_zero_writes(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    other = GuardedMutationService(destination, authorized_root=tmp_path)
    other.bootstrap(contract("other-task"), actor=actor("9"))
    before_source, before_destination = tree_bytes(service.root), tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor(), destination)

    assert info.value.code == "CAS_CONFLICT"
    assert "other-task" in str(info.value)
    assert info.value.details["occupied_by"] == "other-task"
    assert tree_bytes(service.root) == before_source
    assert tree_bytes(destination) == before_destination


def test_retry_when_the_destination_is_not_a_canonical_task_is_cas_conflict_with_zero_writes(tmp_path):
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    destination.mkdir()
    (destination / "stray.txt").write_text("occupied\n", encoding="utf-8")
    before_source, before_destination = tree_bytes(service.root), tree_bytes(destination)

    with pytest.raises(Phase3Error) as info:
        continue_write(service, actor(), destination)

    assert info.value.code == "CAS_CONFLICT"
    assert "not a canonical task" in str(info.value)
    assert tree_bytes(service.root) == before_source
    assert tree_bytes(destination) == before_destination


def test_an_empty_destination_is_still_bootstrapped(tmp_path):
    """Only an occupied destination is a replay question: an empty root bootstraps as before."""
    service = terminal_source(tmp_path)
    destination = tmp_path / "continuation"
    destination.mkdir()

    first = continue_write(service, actor(), destination)

    assert "event" in first
    assert first["contract"]["task_id"] == f"{TASK_ID}-continuation-{first['contract']['source_artifact_digest'][:12]}"


# --- 3. CLI round trip (the audit's ``continue.p3.again`` shape) -----------------------

FLAGS = ["--session-id", "s1", "--process-id", "p1", "--process-start-time", "1", "--boot-generation", "b1",
         "--model", "modelA", "--provider", "provA"]
OTHER = ["--session-id", "s2", "--process-id", "p2", "--process-start-time", "2", "--boot-generation", "b1",
         "--model", "modelA", "--provider", "provA"]


def test_cli_continue_retry_is_idempotent_and_every_other_retry_is_refused_with_zero_writes(tmp_path, capsys):
    root, destination = tmp_path / TASK_ID, tmp_path / "continuation"
    contract_path = tmp_path / "contract.json"
    contract_path.write_text(json.dumps(contract()), encoding="utf-8")
    common = ["--root", str(root), "--authorized-root", str(tmp_path)]
    assert cli.main([*common, *FLAGS, "bootstrap", str(contract_path), "--repository-policy", "create-authorized"]) == 0
    capsys.readouterr()
    assert cli.main([*common, *FLAGS, "abandon", "--expected-epoch", "0", "--reason", "setup", "--result-id", "ab1"]) == 0
    capsys.readouterr()
    command = [*common, *FLAGS, "continue", "--continues-from", TASK_ID, "--new-root", str(destination),
               "--expected-epoch", "0", "--result-id", RESULT_ID]
    assert cli.main(command) == 0 and "event" in json.loads(capsys.readouterr().out)
    before_source, before_destination = tree_bytes(root), tree_bytes(destination)

    assert cli.main(command) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["code"] == "REPLAY_IDEMPOTENT" and replay["mutation_applied"] is False

    rc = cli.main([*common, *OTHER, *command[len(common) + len(FLAGS):]])
    conflict = json.loads(capsys.readouterr().out)
    assert rc == 2 and conflict["code"] == "REPLAY_CONFLICT"

    rc = cli.main([*command[:-1], "c2"])
    occupied = json.loads(capsys.readouterr().out)
    assert rc == 2 and occupied["code"] == "CAS_CONFLICT" and occupied["exit_code"] == 2

    assert tree_bytes(root) == before_source
    assert tree_bytes(destination) == before_destination