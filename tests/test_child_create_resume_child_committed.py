"""``child-create-resume`` for a journal left in ``child_committed``.

The real failure (task-framework v1.7.4): ``child_create`` rewrites its journal
to ``child_committed`` right after the child ``CREATED`` event is durable and
only then lands the child bootstrap receipt, the child INDEX refresh and the
whole parent side.  A process killed inside that window leaves the child tree,
its ``CREATED`` event and its bootstrap receipt on disk, the journal in
``child_committed`` without an ``error`` key (no handler ran), no recovery mark
on either tree, the parent's ``.mutation-journal.json`` still the killed
transaction's ``prepared`` document, and the parent side untouched.  That is an
interrupted create, yet the resume refused it as "not an interrupted create".
"""

from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2 import placement_journal
from phase2 import runtime as rt
from phase2.mutation import MutationRejected, MutationService, _event
from phase2.repair import repair_check
from phase2.runtime import EventStore, active_edges, readback_runtime, reduce_events
from phase2.validator import content_digest


ACTOR = {"session_id": "session", "dispatch_id": "dispatch"}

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
    return next(path for path in (root / "subtasks").iterdir() if path.is_dir())


def child_dir_named(root: Path, child: str) -> Path:
    return next(path for path in (root / "subtasks").iterdir()
                if path.is_dir() and rt._read_contract(path)["task_id"] == child)


def history_entries(root: Path) -> list[dict]:
    path = root / ".mutation-recovery-history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def journal_history(root: Path) -> list[dict]:
    return [entry for entry in history_entries(root) if entry.get("path") == ".child-create-journal.json"]


def tree_bytes(root: Path) -> dict[str, bytes]:
    """Every regular file of a tree a refused resume must leave untouched."""
    out: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative.startswith("tmp/") or ".lock" in path.name:
            continue
        out[relative] = path.read_bytes()
    return out


def scene_bytes(root: Path) -> dict[str, Any]:
    return {"parent": tree_bytes(root), "child": tree_bytes(child_dir(root))}


def dump(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def stop_before_parent_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next child_create die right before its CHILD_CREATED event."""
    original_append = EventStore.append

    def stopped(self, event=None, **kwargs):
        if event is not None and event.get("event_type") == "CHILD_CREATED":
            raise RuntimeError("simulated hard kill before the CHILD_CREATED event landed")
        return original_append(self, event, **kwargs)

    monkeypatch.setattr(EventStore, "append", stopped)


def rewrite_to_hard_kill(root: Path, child_root: Path) -> dict:
    """Rewrite a handler-marked interruption into the killed-process shape:
    journal at ``child_committed`` with no ``error`` key, no recovery mark on
    either tree, the parent's ``.mutation-journal.json`` back to the killed
    transaction's ``prepared`` document."""
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery"
    prepared_digest = json.loads((root / ".mutation-journal.json").read_text(encoding="utf-8"))["before_digest"]
    journal.pop("error", None)
    journal["phase"] = "child_committed"
    dump(journal_path, journal)
    for tree in (root, child_root):
        for name in ("needs_recovery.json", ".mutation-journal.json"):
            (tree / name).unlink(missing_ok=True)
    dump(root / ".mutation-journal.json", {
        "schema": "mutation-journal", "version": "v1", "phase": "prepared",
        "root": str(root), "before_digest": prepared_digest,
    })
    return journal


def assert_hard_kill_shape(root: Path, value: dict, *, parent: str, child: str, revision: int) -> Path:
    """The real incident's facts, one for one."""
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert "error" not in journal
    assert journal["phase"] == "child_committed"
    assert journal["request_digest"] == content_digest(value)
    assert journal["expected_parent_revision"] == revision
    child_root = child_dir_named(root, child)
    assert Path(journal["child_root"]) == child_root
    for tree in (root, child_root):
        assert not (tree / "needs_recovery.json").exists()
    assert json.loads((root / ".mutation-journal.json").read_text(encoding="utf-8"))["phase"] == "prepared"
    assert not (child_root / ".mutation-journal.json").exists()
    parent_view = readback_runtime(root, allow_stale_index=True)
    assert not any(event["event_type"] == "CHILD_CREATED" and event["payload"]["child"]["task_id"] == child
                   for event in parent_view["events"])
    assert child not in active_edges(parent_view["events"])
    assert parent_view["state"]["revision"] == revision
    child_view = readback_runtime(child_root, allow_stale_index=True)
    assert [event["event_type"] for event in child_view["events"]] == ["CREATED"]
    assert [item["kind"] for item in child_view["receipts"]] == ["bootstrap"]
    assert child_view["contract"]["task_id"] == child
    assert child_view["contract"]["parent_task_id"] == parent
    assert child_view["contract"]["parent_link_id"] == journal["parent_link_id"]
    assert repair_check(child_root)["findings"] == []
    return child_root


def child_committed_scene(tmp_path, *, parent: str = "parent", child: str = "child",
                          revision: int = 1, actor: dict = ORIGIN_ACTOR):
    """Build the hard-kill shape of the real incident on a fresh parent.

    The create is stopped right before its parent ``CHILD_CREATED`` event
    (the handler then marks both trees) and rewritten to what a kill inside
    the ``child_committed`` window leaves.  The child tree, its ``CREATED``
    event, its bootstrap receipt and its INDEX are exactly what the real
    commit wrote.
    """
    root = tmp_path / parent
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract(parent), actor=actor)
    value = request(parent, child, revision)
    monkeypatch = pytest.MonkeyPatch()
    stop_before_parent_event(monkeypatch)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=actor)
    finally:
        monkeypatch.undo()
    rewrite_to_hard_kill(root, child_dir(root))
    assert_hard_kill_shape(root, value, parent=parent, child=child, revision=revision)
    return root, service, value


# --- 1. the phase resumes: the parent side lands and the journal finalizes ---

def test_child_committed_resume_lands_the_parent_side_and_finalizes(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    child_root = child_dir(root)
    journal = json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))
    landed = {
        "child_events": (child_root / "runtime" / "state" / "events.jsonl").read_bytes(),
        "child_receipts": {path.name: path.read_bytes() for path in (child_root / "runtime" / "receipts").glob("*")},
        "child_contract": (child_root / "task-contract.yaml").read_bytes(),
        "child_index": (child_root / "INDEX").read_bytes(),
    }

    result = service.child_create_resume(value, actor=RESUME_ACTOR)

    assert result["resumed"] is True
    assert result["event"]["event_type"] == "CHILD_CREATED"
    # Parent side, exactly what a normal child_create lands: one CHILD_CREATED
    # event bound to the request, the active edge to it, revision +1.
    parent = readback_runtime(root)
    created = [event for event in parent["events"] if event["event_type"] == "CHILD_CREATED"]
    assert len(created) == 1
    assert created[0] == result["event"]
    assert active_edges(parent["events"]) == {"child": created[0]}
    assert parent["state"]["epoch"] == 0
    assert parent["state"]["revision"] == 2
    payload = created[0]["payload"]
    assert payload["request_id"] == value["request_id"]
    assert payload["parent_link_id"] == journal["parent_link_id"]
    assert payload["parent"]["revision_before"] == 1 and payload["parent"]["revision_after"] == 2
    assert payload["child"]["task_id"] == "child"
    # The parent event carries the creating process's frozen actor, agreeing
    # with the child's CREATED event as the binding readback requires; the
    # resume ran as another process of the same executor.
    child_events = [json.loads(line) for line in
                    (child_root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()]
    assert created[0]["actor"] == ORIGIN_ACTOR == child_events[0]["actor"]
    assert created[0]["actor"] != RESUME_ACTOR
    # One child-create receipt on the parent, bound to that event.
    receipts = [item for item in parent["receipts"] if item["kind"] == "child-create"]
    assert len(receipts) == 1
    assert receipts[0] == result["receipt"]
    assert receipts[0]["source_digest"] == content_digest(created[0])
    assert receipts[0]["result"]["request_id"] == value["request_id"]
    assert receipts[0]["result"]["child"]["created_event_digest"] == content_digest(child_events[0])
    assert result["binding"]["binding_verified"] is True
    # The journal is finalized: gone, its committed bytes preserved once.
    assert not (root / ".child-create-journal.json").exists()
    records = journal_history(root)
    assert len(records) == 1
    raw = base64.b64decode(records[0]["raw_base64"])
    assert content_digest(raw) == records[0]["raw_digest"]
    assert json.loads(raw)["phase"] == "committed"
    assert "error" not in json.loads(raw)
    # The killed transaction's prepared journal is cleared with its bytes kept.
    assert not (root / ".mutation-journal.json").exists()
    assert not (root / "needs_recovery.json").exists()
    kept = [entry for entry in history_entries(root) if entry.get("path") == ".mutation-journal.json"]
    assert len(kept) == 1
    assert kept[0]["stage"] == "before-clear"
    assert json.loads(base64.b64decode(kept[0]["raw_base64"]))["phase"] == "prepared"
    assert not (child_root / "needs_recovery.json").exists()
    assert not (child_root / ".mutation-journal.json").exists()
    # The child side the create had already committed is byte-identical.
    assert landed["child_events"] == (child_root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert landed["child_receipts"] == {path.name: path.read_bytes() for path in (child_root / "runtime" / "receipts").glob("*")}
    assert landed["child_contract"] == (child_root / "task-contract.yaml").read_bytes()
    assert landed["child_index"] == (child_root / "INDEX").read_bytes()
    # Strict readback on the parent and repair-check on both trees are clean.
    assert service.validate()["snapshot_id"] == result["snapshot_id"]
    assert service.validate()["index_valid"] is True
    assert repair_check(root)["valid"] is True
    assert repair_check(root)["findings"] == []
    assert repair_check(child_root)["findings"] == []
    # The next guarded write passes.
    followup = service.child_create(request("parent", "child2", 2, request_id="request-child2"), actor=ACTOR)
    assert followup["event"]["event_type"] == "CHILD_CREATED"


def test_child_committed_resume_lands_the_same_parent_side_as_a_normal_create(tmp_path):
    """Differential: the resumed parent side equals a normal create's."""
    _, _, value = child_committed_scene(tmp_path / "a")
    root_b = tmp_path / "b" / "parent"
    service_b = MutationService(root_b, authorized_root=tmp_path / "b")
    service_b.bootstrap(contract("parent"), actor=ORIGIN_ACTOR)
    normal = service_b.child_create(request("parent", "child", 1), actor=ORIGIN_ACTOR)
    service_a = MutationService(tmp_path / "a" / "parent", authorized_root=tmp_path / "a")
    resumed = service_a.child_create_resume(value, actor=RESUME_ACTOR)

    def strip(event):
        """Drop what two scenes cannot share: timestamps, the digests the child
        CREATED event's own timestamp feeds (event_id, source_digest,
        created_event_digest), and the second-resolution stamp that the child
        directory name carries (``<YYYYMMDD-HHMMSS>.child-<hash6>``)."""
        event = json.loads(json.dumps(event))
        for key in ("occurred_at", "event_id", "source_digest"):
            event.pop(key, None)
        child = event["payload"]["child"]
        child.pop("created_event_digest", None)
        child["root_relpath"] = re.sub(r"(?<=/)\d{8}-\d{6}\.", "<ts>.", child["root_relpath"])
        return event

    # Same parent event, same parent-side shape.
    assert strip(resumed["event"]) == strip(normal["event"])
    assert resumed["receipt"]["kind"] == normal["receipt"]["kind"] == "child-create"
    assert resumed["receipt"]["source_digest"] == content_digest(resumed["event"])
    for key in ("request_id", "parent_link_id", "parent_cas", "depth_confirmation"):
        assert resumed["receipt"]["result"][key] == normal["receipt"]["result"][key]
    # created_event_source_digest and contract_digest are deterministic across
    # scenes (child CREATED payload and actor are equal).  root_relpath is not:
    # its directory name carries the second-resolution stamp, so it is checked
    # per scene, as is the parent event_source_digest, which is fed by the
    # child CREATED event's second-resolution occurred_at.
    for key in ("task_id", "epoch", "depth", "contract_digest",
                "created_event_source_digest"):
        assert resumed["receipt"]["result"]["child"][key] == normal["receipt"]["result"]["child"][key]
    for scene in (resumed, normal):
        child_result = scene["receipt"]["result"]["child"]
        assert child_result["root_relpath"] == scene["event"]["payload"]["child"]["root_relpath"]
        receipt_parent = scene["receipt"]["result"]["parent"]
        assert receipt_parent["event_source_digest"] == scene["event"]["source_digest"]
    assert resumed["receipt"]["result"]["readback"]["binding_verified"] is True
    assert resumed["binding"]["binding_verified"] is True
    for key in ("epoch", "revision", "execution_state", "acceptance_state"):
        assert readback_runtime(tmp_path / "a" / "parent")["state"][key] == readback_runtime(root_b)["state"][key]


# --- 2. child bootstrap receipt missing / tampered -> BLOCKED, zero writes ---

def test_child_committed_resume_without_child_receipt_is_blocked_with_zero_writes(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    for path in (child_dir(root) / "runtime" / "receipts").glob("*.json"):
        path.unlink()
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "child_committed journal refused" in str(failure.value)
    assert "bootstrap receipt" in str(failure.value)
    assert scene_bytes(root) == guarded


def test_child_committed_resume_with_tampered_child_receipt_is_blocked_with_zero_writes(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    receipt_path = next((child_dir(root) / "runtime" / "receipts").glob("*.json"))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["result"]["ok"] = False
    dump(receipt_path, receipt)
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    # A receipt whose bytes no longer match its digest fails the child readback
    # itself, before the by-name receipt fact: BLOCKED naming the receipt,
    # with nothing written.
    assert failure.value.code == "BLOCKED"
    assert "child_committed journal refused" in str(failure.value)
    assert "receipt" in str(failure.value)
    assert scene_bytes(root) == guarded


# --- 3. parent side already applied (kill between the event and the
#        parent_committed rewrite) -> BLOCKED naming it, zero writes ---

def partially_applied_scene(tmp_path):
    """The kill window after the CHILD_CREATED event landed but before the
    journal was rewritten to parent_committed: every parent fact is on disk
    and the journal still says child_committed."""
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ORIGIN_ACTOR)
    value = request("parent", "child", 1)
    service.child_create(value, actor=ORIGIN_ACTOR)
    parent = readback_runtime(root)
    event = next(item for item in parent["events"] if item["event_type"] == "CHILD_CREATED")
    dump(root / ".child-create-journal.json", {
        "schema": "child-create-journal", "version": "v1", "operation": "child-create",
        "phase": "child_committed", "parent_root": str(root), "child_root": str(child_dir(root)),
        "parent_task_id": "parent", "child_task_id": "child",
        "request_digest": content_digest(value),
        "parent_link_id": event["payload"]["parent_link_id"],
        "expected_parent_epoch": 0, "expected_parent_revision": 1,
    })
    assert json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))["phase"] == "child_committed"
    return root, service, value


def test_child_committed_resume_with_the_parent_event_already_landed_is_blocked(tmp_path):
    root, service, value = partially_applied_scene(tmp_path)
    assert "child" in active_edges(readback_runtime(root, allow_stale_index=True)["events"])
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "child_committed journal refused" in str(failure.value)
    assert "parent side not applied" in str(failure.value)
    assert "CHILD_CREATED" in str(failure.value)
    assert scene_bytes(root) == guarded
    assert json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))["phase"] == "child_committed"


# --- 4. parent revision moved on -> BLOCKED, zero writes ---

def detach_child_edge(root: Path, child: str) -> dict:
    """Land a CHILD_DETACHED event the way ``placement._install`` does."""
    parent = readback_runtime(root, allow_stale_index=True)
    created = next(event for event in parent["events"]
                   if event["event_type"] == "CHILD_CREATED" and event["payload"]["child"]["task_id"] == child)
    payload = created["payload"]
    task_id = parent["contract"]["task_id"]
    epoch, revision = parent["state"]["epoch"], parent["state"]["revision"]
    detached = _event(task_id, epoch, "CHILD_DETACHED", {
        "operation": "child-promote", "request_id": f"request-detach-{child}",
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
    contract_value = rt._read_contract(root)
    state = reduce_events(EventStore(root).read_events(),
                          initial=rt._initial_state(contract_value["task_id"], contract_value["epoch"]))
    rt._atomic_write(root / "runtime" / "state.yaml", rt._yaml_dump(state))
    rt._write_state_projections(root, state)
    return detached


def test_child_committed_resume_with_the_parent_revision_moved_on_is_blocked(tmp_path):
    # A sibling child was created first (parent at revision 2); the create of
    # "child2" was killed in child_committed; then the sibling was detached
    # (parent at revision 3) before the resume ran.
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ORIGIN_ACTOR)
    service.child_create(request("parent", "sibling", 1, request_id="request-sibling"), actor=ORIGIN_ACTOR)
    assert readback_runtime(root)["state"]["revision"] == 2
    value = request("parent", "child2", 2, request_id="request-child2")
    monkeypatch = pytest.MonkeyPatch()
    stop_before_parent_event(monkeypatch)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=ORIGIN_ACTOR)
    finally:
        monkeypatch.undo()
    rewrite_to_hard_kill(root, child_dir_named(root, "child2"))
    assert_hard_kill_shape(root, value, parent="parent", child="child2", revision=2)
    detach_child_edge(root, "sibling")
    moved = readback_runtime(root, allow_stale_index=True)
    assert moved["state"]["revision"] == 3
    assert active_edges(moved["events"]) == {}
    guarded = {"parent": tree_bytes(root), "child": tree_bytes(child_dir_named(root, "child2"))}

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "child_committed journal refused" in str(failure.value)
    assert "parent revision" in str(failure.value)
    assert {"parent": tree_bytes(root), "child": tree_bytes(child_dir_named(root, "child2"))} == guarded


# --- guards around the new phase ---

def test_child_committed_resume_with_a_changed_request_is_blocked_on_digest(tmp_path):
    root, service, _ = child_committed_scene(tmp_path)
    changed = request("parent", "child", 1, title="changed")
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(changed, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "request digest" in str(failure.value)
    assert scene_bytes(root) == guarded


def test_child_committed_resume_rejects_another_stable_actor_with_zero_writes(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    guarded = scene_bytes(root)
    for changed in ({"model": "glm-5.4-other"}, {"provider": "other-provider"}, {"model": None}):
        with pytest.raises(MutationRejected) as info:
            service.child_create_resume(value, actor={**RESUME_ACTOR, **changed})
        assert info.value.code == "REPLAY_CONFLICT"
    assert scene_bytes(root) == guarded


def test_child_committed_resume_with_a_changed_child_contract_is_blocked(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    child_root = child_dir(root)
    contract_value = rt._read_contract(child_root)
    contract_value["title"] = "changed"
    rt._atomic_write(child_root / "task-contract.yaml", rt._yaml_dump(contract_value))
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    # A child contract edited after bootstrap is canonical source drift: an
    # integrity refusal of the child tree, not merely a different replay.
    assert failure.value.code == "BLOCKED"
    assert "child_committed journal refused" in str(failure.value)
    assert "child tree" in str(failure.value)
    assert scene_bytes(root) == guarded


def test_child_committed_resume_with_a_journal_child_outside_the_parent_is_blocked(tmp_path):
    root, service, value = child_committed_scene(tmp_path)
    journal_path = root / ".child-create-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["child_root"] = str(tmp_path / "elsewhere")
    dump(journal_path, journal)
    guarded = scene_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "child tree" in str(failure.value)
    assert scene_bytes(root) == guarded
