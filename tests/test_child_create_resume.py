from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2 import placement_journal
from phase2 import runtime as rt
from phase2.mutation import MutationRejected, MutationService, _event
from phase2.repair import repair_check, repair_fill_plan
from phase2.runtime import EventStore, active_edges, readback_runtime, reduce_events
from phase2.validator import content_digest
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
            title: str | None = None) -> dict:
    child_value = contract(child)
    if title is not None:
        child_value["title"] = title
    return {
        "schema": "child-create-request", "version": "v1",
        "request_id": request_id or f"request-{child}",
        "parent_task_id": parent, "expected_parent_epoch": 0,
        "expected_parent_revision": revision, "child_contract": child_value,
        "child_step_briefs": [],
    }


def child_dir(root: Path) -> Path:
    return next((root / "subtasks").iterdir())


def interrupted_scene(tmp_path, *, request_id: str = "request-child", actor: dict = ACTOR):
    """Build the real-failure shape: every child-create fact on disk, the
    child-create journal stopped in needs_recovery, both recovery marks set.

    The commit is interrupted at its own final readback (the production failure
    site), after the child tree, both events, and both receipts landed.
    ``actor`` is the identity of the creating process (the module ACTOR by
    default).
    """
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=actor)
    value = request("parent", "child", 1, request_id=request_id)

    def interrupted(self, *args, **kwargs):
        raise RuntimeError("simulated interrupted child-create commit")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(MutationService, "readback", interrupted)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=actor)
    finally:
        monkeypatch.undo()

    assert (root / ".child-create-journal.json").is_file()
    journal = json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery"
    assert journal["request_digest"] == content_digest(value)
    assert (root / "needs_recovery.json").is_file()
    assert (root / ".mutation-journal.json").is_file()
    parent_events = (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    assert "CHILD_CREATED" in parent_events
    child_root = child_dir(root)
    assert "CREATED" in (child_root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    receipts = [json.loads(path.read_text(encoding="utf-8"))
                for path in (root / "runtime" / "receipts").glob("*.json")]
    assert sum(1 for item in receipts if item.get("kind") == "child-create") == 1
    return root, service, value


def history_entries(root: Path) -> list[dict]:
    path = root / ".mutation-recovery-history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_resume_completes_verified_facts_and_unblocks_the_parent(tmp_path):
    root, service, value = interrupted_scene(tmp_path)
    marks_bytes = {
        name: (root / name).read_bytes()
        for name in ("needs_recovery.json", ".mutation-journal.json")
    }

    result = service.child_create_resume(value, actor=ACTOR)

    # The journal is finalized: gone from disk, its exact committed bytes
    # preserved in the recovery history.
    assert not (root / ".child-create-journal.json").exists()
    entries = [entry for entry in history_entries(root)
               if entry.get("path") == ".child-create-journal.json"]
    assert entries, "child-create journal bytes must be preserved in recovery history"
    last = entries[-1]
    raw = base64.b64decode(last["raw_base64"])
    assert content_digest(raw) == last["raw_digest"]
    assert json.loads(raw)["phase"] == "committed"
    # Both recovery marks are cleared (also with preserved bytes) and the
    # strict readback and repair-check are clean.
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    cleared = [entry for entry in history_entries(root)
               if entry.get("path") in {"needs_recovery.json", ".mutation-journal.json"}]
    assert {entry["path"] for entry in cleared} == {"needs_recovery.json", ".mutation-journal.json"}
    for entry in cleared:
        assert base64.b64decode(entry["raw_base64"]) == marks_bytes[entry["path"]]
    assert service.validate()["snapshot_id"] == result["snapshot_id"]
    report = repair_check(root)
    assert report["valid"] is True
    assert report["findings"] == []
    # The landed facts are untouched: child tree, both events, both receipts.
    child_root = child_dir(root)
    assert (child_root / "task-contract.yaml").is_file()
    assert "CREATED" in (child_root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    assert "CHILD_CREATED" in (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    receipts = [json.loads(path.read_text(encoding="utf-8"))
                for path in (root / "runtime" / "receipts").glob("*.json")]
    assert sum(1 for item in receipts if item.get("kind") == "child-create") == 1
    assert result["event"]["event_type"] == "CHILD_CREATED"
    assert result["resumed"] is True
    # A subsequent protected write is no longer refused as unresolved recovery.
    followup = service.child_create(
        request("parent", "child2", 2, request_id="request-child2"), actor=ACTOR
    )
    assert followup["event"]["event_type"] == "CHILD_CREATED"


def test_resume_without_child_event_is_blocked_with_zero_writes(tmp_path):
    root, service, value = interrupted_scene(tmp_path)
    # Remove the child CREATED event: the landed child tree no longer matches
    # the committed child-create facts.
    child_root = child_dir(root)
    (child_root / "runtime" / "state" / "events.jsonl").write_text("", encoding="utf-8")
    guarded = {
        "journal": (root / ".child-create-journal.json").read_bytes(),
        "marker": (root / "needs_recovery.json").read_bytes(),
        "mutation_journal": (root / ".mutation-journal.json").read_bytes(),
        "parent_events": (root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "index": (root / "INDEX").read_bytes(),
    }

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert guarded["journal"] == (root / ".child-create-journal.json").read_bytes()
    assert guarded["marker"] == (root / "needs_recovery.json").read_bytes()
    assert guarded["mutation_journal"] == (root / ".mutation-journal.json").read_bytes()
    assert guarded["parent_events"] == (root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert guarded["index"] == (root / "INDEX").read_bytes()


def test_resume_with_tampered_receipt_is_blocked_with_zero_writes(tmp_path):
    root, service, value = interrupted_scene(tmp_path)
    receipt_path = next(path for path in (root / "runtime" / "receipts").glob("*.json")
                        if json.loads(path.read_text(encoding="utf-8")).get("kind") == "child-create")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["result"]["request_id"] = "request-tampered"
    receipt_path.write_text(json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n",
                            encoding="utf-8")
    guarded = {
        "journal": (root / ".child-create-journal.json").read_bytes(),
        "marker": (root / "needs_recovery.json").read_bytes(),
        "mutation_journal": (root / ".mutation-journal.json").read_bytes(),
        "parent_events": (root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "receipt": receipt_path.read_bytes(),
    }

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert guarded["journal"] == (root / ".child-create-journal.json").read_bytes()
    assert guarded["marker"] == (root / "needs_recovery.json").read_bytes()
    assert guarded["mutation_journal"] == (root / ".mutation-journal.json").read_bytes()
    assert guarded["parent_events"] == (root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert guarded["receipt"] == receipt_path.read_bytes()


def test_resume_with_changed_request_is_rejected_on_request_digest(tmp_path):
    root, service, value = interrupted_scene(tmp_path)
    changed = request("parent", "child", 1, request_id="request-child", title="changed")
    assert content_digest(changed) != content_digest(value)
    guarded = (root / ".child-create-journal.json").read_bytes()

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(changed, actor=ACTOR)

    assert failure.value.code == "DIGEST_MISMATCH"
    assert guarded == (root / ".child-create-journal.json").read_bytes()


def test_resume_without_journal_refuses_and_leaves_ordinary_recovery_alone(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.mark_recovery(RuntimeError("ordinary single-tree failure"))
    before = {
        name: (root / name).read_bytes()
        for name in ("needs_recovery.json", ".mutation-journal.json")
    }

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(request("parent", "child", 1), actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    after = {
        name: (root / name).read_bytes()
        for name in ("needs_recovery.json", ".mutation-journal.json")
    }
    assert before == after
    # The ordinary repair plan for this state still clears the two marks and
    # never mentions the child-create journal: plain recovery is unchanged.
    plan = repair_fill_plan(root, operation="repair-apply")
    paths = [action["path"] for action in plan["system_set"]] + [action["path"] for action in plan["write_set"]]
    assert "needs_recovery.json" in paths
    assert ".mutation-journal.json" in paths
    assert not any(str(path).endswith(".child-create-journal.json") for path in paths)


def test_child_create_resume_is_registered_for_the_cli():
    assert "child-create-resume" in COMMANDS
    spec = COMMANDS["child-create-resume"]
    assert spec.mode == "W"
    assert spec.implemented is True
    parser = build_parser()
    args = parser.parse_args(["--root", "/tmp/task", "child-create-resume", "/tmp/request.json"])
    assert args.command == "child-create-resume"
    assert args.request_json == "/tmp/request.json"


def parent_committed_scene(tmp_path, *, request_id: str = "request-child", actor: dict = ACTOR):
    """Build the hard-kill shape on top of ``interrupted_scene``.

    Every durable fact the ``parent_committed`` phase claims is on disk (child
    tree, both events, child-create receipt), the journal is rewritten to that
    phase, and no recovery mark remains on either tree: the commit's handler
    never ran.  The parent INDEX is stale, as a kill before the commit's own
    refresh would leave it.  ``actor`` is the identity of the creating process.
    """
    root, service, value = interrupted_scene(tmp_path, request_id=request_id, actor=actor)
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal.pop("error", None)
    journal["phase"] = "parent_committed"
    journal_path.write_text(json.dumps(journal, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    for tree in (root, child_dir(root)):
        for name in ("needs_recovery.json", ".mutation-journal.json"):
            (tree / name).unlink(missing_ok=True)
    (root / "INDEX").write_text("stale index\n", encoding="utf-8")
    return root, service, value


def child_create_receipt_path(root: Path) -> Path:
    return next(path for path in (root / "runtime" / "receipts").glob("*.json")
                if json.loads(path.read_text(encoding="utf-8")).get("kind") == "child-create")


def guarded_bytes(root: Path) -> dict:
    """Every byte a refused parent_committed resume must leave untouched."""
    return {
        "journal": (root / ".child-create-journal.json").read_bytes(),
        "index": (root / "INDEX").read_bytes(),
        "parent_events": (root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "receipts": {path.name: path.read_bytes() for path in (root / "runtime" / "receipts").glob("*.json")},
    }


def test_parent_committed_resume_finalizes_when_every_fact_is_on_disk(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    assert json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))["phase"] == "parent_committed"
    assert not (root / "needs_recovery.json").exists()
    assert not (child_dir(root) / "needs_recovery.json").exists()
    landed = {
        "parent_events": (root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "receipt": child_create_receipt_path(root).read_bytes(),
        "child_events": (child_dir(root) / "runtime" / "state" / "events.jsonl").read_bytes(),
    }

    result = service.child_create_resume(value, actor=ACTOR)

    assert result["resumed"] is True
    assert result["event"]["event_type"] == "CHILD_CREATED"
    # The journal is finalized: gone from disk, its committed bytes preserved
    # in the recovery history (one record: there was no mark to preserve).
    assert not (root / ".child-create-journal.json").exists()
    entries = [entry for entry in history_entries(root) if entry.get("path") == ".child-create-journal.json"]
    assert len(entries) == 1
    raw = base64.b64decode(entries[0]["raw_base64"])
    assert content_digest(raw) == entries[0]["raw_digest"]
    assert json.loads(raw)["phase"] == "committed"
    # No mark on either tree, the stale INDEX was rebuilt, strict readback and
    # repair-check are clean, and the landed facts are byte-identical.
    for tree in (root, child_dir(root)):
        assert not (tree / "needs_recovery.json").exists()
        assert not (tree / ".mutation-journal.json").exists()
    assert (root / "INDEX").read_bytes() != b"stale index\n"
    assert service.validate()["snapshot_id"] == result["snapshot_id"]
    assert service.validate()["index_valid"] is True
    report = repair_check(root)
    assert report["valid"] is True
    assert report["findings"] == []
    assert landed["parent_events"] == (root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert landed["receipt"] == child_create_receipt_path(root).read_bytes()
    assert landed["child_events"] == (child_dir(root) / "runtime" / "state" / "events.jsonl").read_bytes()
    followup = service.child_create(
        request("parent", "child2", 2, request_id="request-child2"), actor=ACTOR
    )
    assert followup["event"]["event_type"] == "CHILD_CREATED"


def test_parent_committed_resume_without_receipt_is_blocked_with_zero_writes(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    # Killed between the parent_committed write and the receipt write.
    child_create_receipt_path(root).unlink()
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 2/5 child-create receipt" in str(failure.value)
    assert guarded_bytes(root) == guarded


def test_parent_committed_resume_without_child_created_event_is_blocked(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    value = request("parent", "child", 1)
    original_append = EventStore.append

    def stopped_before_parent_event(self, event=None, **kwargs):
        if event is not None and event.get("event_type") == "CHILD_CREATED":
            raise RuntimeError("simulated stop before the CHILD_CREATED event landed")
        return original_append(self, event, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(EventStore, "append", stopped_before_parent_event)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=ACTOR)
    finally:
        monkeypatch.undo()
    journal_path = root / ".child-create-journal.json"
    assert journal_path.is_file()
    assert "CHILD_CREATED" not in (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8")
    # A journal that claims parent_committed although the event never landed.
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal.pop("error", None)
    journal["phase"] = "parent_committed"
    journal_path.write_text(json.dumps(journal, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    for tree in (root, child_dir(root)):
        for name in ("needs_recovery.json", ".mutation-journal.json"):
            (tree / name).unlink(missing_ok=True)
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 3/5 CHILD_CREATED event" in str(failure.value)
    assert guarded_bytes(root) == guarded


def test_parent_committed_resume_with_journal_child_outside_the_event_stream_is_blocked(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["child_task_id"] = "child-never-created"
    journal_path.write_text(json.dumps(journal, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 3/5 CHILD_CREATED event" in str(failure.value)
    assert guarded_bytes(root) == guarded


def test_parent_committed_resume_without_child_tree_is_blocked(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    child_dir(root).rename(tmp_path / "vanished-child")
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 4/5 child tree" in str(failure.value)
    assert "does not exist" in str(failure.value)
    assert guarded_bytes(root) == guarded


def test_parent_committed_resume_with_changed_request_is_blocked_on_digest(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    changed = request("parent", "child", 1, title="changed")
    assert content_digest(changed) != content_digest(value)
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(changed, actor=ACTOR)

    # The unmarked phase reports every missing fact as BLOCKED; the
    # needs_recovery path above keeps its DIGEST_MISMATCH code.
    assert failure.value.code == "BLOCKED"
    assert "fact 1/5 request digest" in str(failure.value)
    assert guarded_bytes(root) == guarded


def detach_child_edge(root: Path) -> dict:
    """Land a CHILD_DETACHED event on the parent the way ``placement._install`` does.

    ``EventStore.append`` refuses placement events, so the event goes through
    the placement journal's line appender and the parent's state projection is
    re-derived from the stream.  Afterwards the parent folds to no active edge
    for the child while every other ``parent_committed`` fact (CHILD_CREATED
    event, child-create receipt, child tree) stays on disk.
    """
    parent = readback_runtime(root, allow_stale_index=True)
    created = next(event for event in parent["events"] if event["event_type"] == "CHILD_CREATED")
    payload = created["payload"]
    task_id = parent["contract"]["task_id"]
    epoch, revision = parent["state"]["epoch"], parent["state"]["revision"]
    detached = _event(task_id, epoch, "CHILD_DETACHED", {
        "operation": "child-promote", "request_id": "request-child-detach",
        "reason": "child promoted out of the parent",
        "moving_task_id": payload["child"]["task_id"],
        "parent": {"task_id": task_id, "root_relpath": payload["parent"]["root_relpath"],
                   "epoch": epoch, "revision_before": revision, "revision_after": revision + 1},
        "child": {"task_id": payload["child"]["task_id"], "root_relpath": payload["child"]["root_relpath"],
                  "depth": payload["child"]["depth"]},
        "parent_link_id": payload["parent_link_id"],
        "child_event_digest": content_digest(created),
    }, ACTOR)
    placement_journal.append_line(root / "runtime" / "state" / "events.jsonl", detached)
    contract = rt._read_contract(root)
    state = reduce_events(EventStore(root).read_events(),
                          initial=rt._initial_state(contract["task_id"], contract["epoch"]))
    rt._atomic_write(root / "runtime" / "state.yaml", rt._yaml_dump(state))
    rt._write_state_projections(root, state)
    return detached


def test_parent_committed_resume_without_active_child_edge_is_blocked(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    detach_child_edge(root)
    # Scene precondition: the parent still reads back as a canonical tree and
    # the CHILD_CREATED event is still there exactly once, but the child is no
    # longer an active edge of the parent.
    parent = readback_runtime(root, allow_stale_index=True)
    assert sum(1 for event in parent["events"] if event["event_type"] == "CHILD_CREATED") == 1
    assert "child" not in active_edges(parent["events"])
    assert history_entries(root) == []
    guarded = guarded_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=ACTOR)

    # Refused by name at fact 5/5, before the shared path's own binding
    # readback, with nothing written: journal intact, no history record.
    assert failure.value.code == "BLOCKED"
    assert "fact 5/5 parent children binding" in str(failure.value)
    assert guarded_bytes(root) == guarded
    journal = json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "parent_committed"
    assert history_entries(root) == []


def test_parent_committed_resume_keeps_the_active_edge_and_one_history_record(tmp_path):
    root, service, value = parent_committed_scene(tmp_path)
    edges_before = active_edges(readback_runtime(root, allow_stale_index=True)["events"])
    assert set(edges_before) == {"child"}
    assert edges_before["child"]["event_type"] == "CHILD_CREATED"
    assert history_entries(root) == []

    result = service.child_create_resume(value, actor=ACTOR)

    assert result["resumed"] is True
    # Exactly one recovery-history record: the finalized journal, committed.
    history = history_entries(root)
    assert len(history) == 1
    assert history[0]["path"] == ".child-create-journal.json"
    assert json.loads(base64.b64decode(history[0]["raw_base64"]))["phase"] == "committed"
    # The resume only finalized the journal: the parent's children binding is
    # the same single active edge to the same CHILD_CREATED event as before.
    edges_after = active_edges(readback_runtime(root)["events"])
    assert edges_after == edges_before
    assert edges_after["child"]["event_type"] == "CHILD_CREATED"


ORIGIN_ACTOR = {
    "session_id": "session-origin", "process_id": "424242",
    "process_start_time": "1798720652527949109", "boot_generation": "boot-origin",
    "identity_id": "identity-origin", "invocation_provenance_id": "session-origin",
    "provider": "zai", "model": "glm-5.4", "resolver": "config-env",
}
# Another process, another conversation, another boot: the same executor.
RESUME_ACTOR = {
    "session_id": "session-resume", "process_id": "987654",
    "process_start_time": "1800000000000000000", "boot_generation": "boot-resume",
    "identity_id": "identity-resume", "invocation_provenance_id": "session-resume",
    "provider": "zai", "model": "glm-5.4", "resolver": "config-env",
}
PROCESS_FIELDS = ("process_id", "process_start_time", "session_id", "boot_generation",
                  "identity_id", "invocation_provenance_id")


def committed_scene(tmp_path, *, request_id: str = "request-child", actor: dict = ACTOR):
    """The kill window between the journal's ``committed`` rewrite and its
    deletion: every fact landed and no handler marked either tree."""
    root, service, value = parent_committed_scene(tmp_path, request_id=request_id, actor=actor)
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["phase"] = "committed"
    journal_path.write_text(json.dumps(journal, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    return root, service, value


RESUME_SCENES = {
    "needs_recovery": interrupted_scene,
    "committed": committed_scene,
    "parent_committed": parent_committed_scene,
}


def frozen_child_created_actor(root: Path) -> dict:
    events = [json.loads(line) for line in
              (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
              if line.strip()]
    return next(event for event in events if event.get("event_type") == "CHILD_CREATED")["actor"]


def journal_history(root: Path) -> list[dict]:
    return [entry for entry in history_entries(root) if entry.get("path") == ".child-create-journal.json"]


def test_child_create_resume_accepts_another_process_actor_with_the_same_stable_fields(tmp_path):
    root, service, value = interrupted_scene(tmp_path, actor=ORIGIN_ACTOR)
    # The committed event really froze the creating process's own identity.
    frozen = frozen_child_created_actor(root)
    for key in PROCESS_FIELDS:
        assert frozen[key] == ORIGIN_ACTOR[key]
        assert frozen[key] != RESUME_ACTOR[key]
    assert frozen["model"] == RESUME_ACTOR["model"] == "glm-5.4"
    assert frozen["provider"] == RESUME_ACTOR["provider"] == "zai"
    assert frozen != RESUME_ACTOR
    assert json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))["phase"] == "needs_recovery"

    result = service.child_create_resume(value, actor=RESUME_ACTOR)

    assert result["resumed"] is True
    # The journal is cleared, its committed bytes preserved as exactly one record.
    assert not (root / ".child-create-journal.json").exists()
    records = journal_history(root)
    assert len(records) == 1
    assert json.loads(base64.b64decode(records[0]["raw_base64"]))["phase"] == "committed"
    # The parent's two recovery marks are cleared.  The child tree's own marks
    # (this scene only) are not touched by this command, as in the existing
    # needs_recovery case.
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert service.validate()["snapshot_id"] == result["snapshot_id"]
    assert repair_check(root)["valid"] is True


def test_child_create_resume_rejects_another_stable_actor_identity_with_zero_writes(tmp_path):
    root, service, value = parent_committed_scene(tmp_path, actor=ORIGIN_ACTOR)
    before = guarded_bytes(root)
    history_before = history_entries(root)

    for changed in ({"model": "glm-5.4-other"}, {"provider": "other-provider"}, {"model": None}):
        with pytest.raises(MutationRejected) as info:
            service.child_create_resume(value, actor={**RESUME_ACTOR, **changed})
        assert info.value.code == "REPLAY_CONFLICT"

    assert guarded_bytes(root) == before
    assert history_entries(root) == history_before


@pytest.mark.parametrize("phase", sorted(RESUME_SCENES))
def test_child_create_resume_crosses_processes_in_every_admitted_phase(tmp_path, phase):
    root, service, value = RESUME_SCENES[phase](tmp_path, actor=ORIGIN_ACTOR)
    journal_path = root / ".child-create-journal.json"
    assert json.loads(journal_path.read_text(encoding="utf-8"))["phase"] == phase
    assert frozen_child_created_actor(root)["process_id"] == ORIGIN_ACTOR["process_id"]
    landed = {
        "parent_events": (root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "receipt": child_create_receipt_path(root).read_bytes(),
    }

    result = service.child_create_resume(value, actor=RESUME_ACTOR)

    assert result["resumed"] is True
    assert result["event"]["event_type"] == "CHILD_CREATED"
    assert not journal_path.exists()
    records = journal_history(root)
    assert len(records) == 1
    assert json.loads(base64.b64decode(records[0]["raw_base64"]))["phase"] == "committed"
    # The parent's two recovery marks are cleared.  The needs_recovery scene
    # also left marks on the child tree, which this command never touches (as
    # in the existing needs_recovery case); the other two phases have none.
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    if phase != "needs_recovery":
        for tree in (root, child_dir(root)):
            assert not (tree / "needs_recovery.json").exists()
            assert not (tree / ".mutation-journal.json").exists()
    assert landed["parent_events"] == (root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert landed["receipt"] == child_create_receipt_path(root).read_bytes()
    assert service.validate()["index_valid"] is True
