"""A ``prepared`` child-create journal is rolled back by ``child-create-resume`` (v1.7.6).

``child_create`` writes that phase before its first child-side write and
rewrites it to ``child_committed`` once the child ``CREATED`` event is
durable.  A process killed inside that window ran no handler: the journal
stays ``prepared``, the parent's own ``.mutation-journal.json`` stays the
killed transaction's ``prepared`` document, nothing landed on the parent side
and no mark exists on either tree.  v1.7.5 refused the resume with "not an
interrupted create", every guarded write on the parent kept refusing without
naming the way out, and ``repair-check`` never mentioned the journal (audit
tfa1: TF-G4 / TF-G6).
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from phase2.repair import repair_check, repair_fill_plan
from phase2.runtime import EventStore, _yaml_dump, readback_runtime
from phase2.validator import content_digest
from phase3 import cli

JOURNAL = ".child-create-journal.json"
MUTATION_JOURNAL = ".mutation-journal.json"
HISTORY = ".mutation-recovery-history.jsonl"
MARKS = ("needs_recovery.json", MUTATION_JOURNAL)
ORIGIN_ACTOR = {"session_id": "session-origin", "provider": "provA", "model": "modelA"}
RESUME_ACTOR = {"session_id": "session-resume", "process_id": "424242", "provider": "provA", "model": "modelA"}
OTHER_MODEL_ACTOR = {"session_id": "session-resume", "provider": "provA", "model": "modelB"}
OTHER_PROVIDER_ACTOR = {"session_id": "session-resume", "provider": "provB", "model": "modelA"}


def contract(task_id: str) -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": task_id, "description": task_id, "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "execution_profile": "fast", "review_rounds": 0, "final_review": True,
        "steps": [], "metadata": {},
    }


def request(parent: str, child: str, revision: int, *, request_id: str = "request-child") -> dict:
    return {
        "schema": "child-create-request", "version": "v1",
        "request_id": request_id, "parent_task_id": parent,
        "expected_parent_epoch": 0, "expected_parent_revision": revision,
        "child_contract": contract(child), "child_step_briefs": [],
    }


def dump(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def tree_bytes(root: Path) -> dict[str, object]:
    """Every entry under ``root`` except lock files: the zero-write surface.

    A symlink is recorded as its target, never followed.
    """
    result: dict[str, object] = {}
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        for name in sorted(dirnames + filenames):
            path = Path(current) / name
            relative = str(path.relative_to(root))
            if path.is_symlink():
                result[relative] = "symlink:" + os.readlink(path)
            elif path.is_file() and not name.endswith(".lock"):
                result[relative] = path.read_bytes()
    return result


def strip_tree(child_root: Path, keep: tuple[str, ...] = ()) -> None:
    """Remove everything under ``child_root`` except ``keep`` (relative paths)."""
    for current, dirnames, filenames in os.walk(child_root, topdown=False, followlinks=False):
        for name in filenames:
            path = Path(current) / name
            if str(path.relative_to(child_root)) not in keep:
                path.unlink()
        for name in dirnames:
            Path(current, name).rmdir()


def history_entries(root: Path) -> list[dict]:
    path = root / HISTORY
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def preserved(root: Path, relative: str, stage: str) -> list[dict]:
    return [entry for entry in history_entries(root) if entry.get("path") == relative and entry.get("stage") == stage]


def read_journal(root: Path) -> dict:
    return json.loads((root / JOURNAL).read_text(encoding="utf-8"))


def prepared_scene(tmp_path, *, parent: str = "parent", child: str = "child", revision: int = 1,
                   request_id: str = "request-child", actor: dict = ORIGIN_ACTOR, shape: str = "event"):
    """Build the hard-kill shape of the ``prepared`` window on a fresh parent.

    The real create is stopped right before its parent ``CHILD_CREATED`` event
    (its handler then marks both trees) and rewritten to what a kill inside
    the ``prepared`` window leaves: the journal at ``prepared`` with no
    ``error`` key, no recovery mark on either tree, the parent's
    ``.mutation-journal.json`` back to the killed transaction's ``prepared``
    document, and no bootstrap receipt on the child (it is written only after
    the ``child_committed`` rewrite).  ``shape`` selects what the kill left
    under ``subtasks/``: ``event`` (tree + child ``CREATED`` event), ``tree``
    (tree, no event), ``partial`` (contract file only), ``none`` (nothing).
    """
    root = tmp_path / parent
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract(parent), actor=actor)
    value = request(parent, child, revision, request_id=request_id)
    original_append = EventStore.append

    def stopped(self, event=None, **kwargs):
        if event is not None and event.get("event_type") == "CHILD_CREATED":
            raise RuntimeError("simulated hard kill inside the prepared window")
        return original_append(self, event, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(EventStore, "append", stopped)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=actor)
    finally:
        monkeypatch.undo()
    journal_path = root / JOURNAL
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery"
    prepared_digest = json.loads((root / MUTATION_JOURNAL).read_text(encoding="utf-8"))["before_digest"]
    journal.pop("error", None)
    journal["phase"] = "prepared"
    dump(journal_path, journal)
    child_root = Path(journal["child_root"])
    assert child_root.parent == root / "subtasks" and child_root.is_dir()
    for tree in (root, child_root):
        for name in MARKS:
            (tree / name).unlink(missing_ok=True)
    for receipt in (child_root / "runtime" / "receipts").glob("*.json"):
        receipt.unlink()
    dump(root / MUTATION_JOURNAL, {
        "schema": "mutation-journal", "version": "v1", "phase": "prepared",
        "root": str(root), "before_digest": prepared_digest,
    })
    if shape == "tree":
        (child_root / "runtime" / "state" / "events.jsonl").write_text("", encoding="utf-8")
    elif shape == "partial":
        strip_tree(child_root, keep=("task-contract.yaml",))
    elif shape == "none":
        strip_tree(child_root)
        child_root.rmdir()
    assert_prepared_shape(root, value, child_root, revision, shape)
    return root, service, value, child_root


def assert_prepared_shape(root: Path, value: dict, child_root: Path, revision: int, shape: str) -> None:
    journal = read_journal(root)
    assert "error" not in journal and journal["phase"] == "prepared"
    assert journal["request_digest"] == content_digest(value)
    assert journal["expected_parent_revision"] == revision
    assert not (root / "needs_recovery.json").exists()
    assert json.loads((root / MUTATION_JOURNAL).read_text(encoding="utf-8"))["phase"] == "prepared"
    view = readback_runtime(root, allow_stale_index=True)
    assert not any(event["event_type"] == "CHILD_CREATED" for event in view["events"])
    assert view["state"]["revision"] == revision
    assert not (root / "subtasks" / child_root.name).exists() is (shape == "none")
    if shape == "event":
        child_view = readback_runtime(child_root, allow_stale_index=True)
        assert [event["event_type"] for event in child_view["events"]] == ["CREATED"]
        assert child_view["receipts"] == []
        assert not (child_root / MUTATION_JOURNAL).exists()
    if shape == "tree":
        assert (child_root / "task-contract.yaml").is_file()
        assert (child_root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8") == ""
    if shape == "partial":
        assert [str(p.relative_to(child_root)) for p in child_root.rglob("*") if p.is_file()] == ["task-contract.yaml"]


# --- 1. the phase resumes: the uncommitted create is rolled back, nothing else changes ---

@pytest.mark.parametrize("shape", ["event", "tree", "partial", "none"])
def test_prepared_resume_rolls_back_the_uncommitted_create_and_reopens_the_parent(tmp_path, shape):
    root, service, value, child_root = prepared_scene(tmp_path, shape=shape)
    parent_events = (root / "runtime" / "state" / "events.jsonl").read_bytes()
    receipts_before = sorted(path.name for path in (root / "runtime" / "receipts").glob("*.json"))
    contract_before = (root / "task-contract.yaml").read_bytes()

    result = service.child_create_resume(value, actor=RESUME_ACTOR)

    assert result["resumed"] is True
    assert result["rolled_back"] is True
    assert result["child_removed"] is (shape != "none")
    assert result["child_event_removed"] is (shape == "event")
    assert result["event"] is None and result["receipt"] is None
    # The uncommitted tree is gone, the create's own empty subtasks/ with it,
    # and nothing landed on the parent side.
    assert not child_root.exists()
    assert not (root / "subtasks").exists()
    assert (root / "runtime" / "state" / "events.jsonl").read_bytes() == parent_events
    assert "CHILD_CREATED" not in parent_events.decode(encoding="utf-8")
    assert sorted(path.name for path in (root / "runtime" / "receipts").glob("*.json")) == receipts_before
    assert (root / "task-contract.yaml").read_bytes() == contract_before
    # The journal and the killed transaction's own prepared mutation journal
    # are gone, their exact bytes preserved in the recovery history.
    assert not (root / JOURNAL).exists()
    assert not (root / MUTATION_JOURNAL).exists()
    assert not (root / "needs_recovery.json").exists()
    journal_entries = preserved(root, JOURNAL, "before-clear")
    assert len(journal_entries) == 1
    raw = base64.b64decode(journal_entries[0]["raw_base64"])
    assert content_digest(raw) == journal_entries[0]["raw_digest"]
    assert json.loads(raw)["phase"] == "prepared"
    mutation_entries = preserved(root, MUTATION_JOURNAL, "before-clear")
    assert len(mutation_entries) == 1
    assert json.loads(base64.b64decode(mutation_entries[0]["raw_base64"]))["phase"] == "prepared"
    # The parent is healthy again: strict readback, clean repair-check, and
    # the same create passes as a fresh one.
    assert service.validate()["snapshot_id"] == result["snapshot_id"]
    report = repair_check(root)
    assert report["valid"] is True
    assert report["findings"] == []
    followup = service.child_create(value, actor=ORIGIN_ACTOR)
    assert followup["event"]["event_type"] == "CHILD_CREATED"
    assert len(list((root / "subtasks").iterdir())) == 1
    assert not (root / JOURNAL).exists()


# --- 2. refusals: zero writes, the fact named ---

def test_prepared_resume_with_a_changed_request_is_rejected_on_digest_with_zero_writes(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path)
    changed = dict(value)
    changed["child_contract"] = {**value["child_contract"], "title": "other"}
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(changed, actor=RESUME_ACTOR)

    assert failure.value.code == "DIGEST_MISMATCH"
    assert tree_bytes(root) == before


@pytest.mark.parametrize("tamper", ["contract", "stray", "receipt", "mark", "event", "event-extra"])
def test_prepared_resume_with_child_content_not_matching_the_request_is_blocked_with_zero_writes(tmp_path, tamper):
    root, service, value, child_root = prepared_scene(tmp_path)
    if tamper == "contract":
        actual = dict(readback_runtime(child_root, allow_stale_index=True)["contract"])
        actual["title"] = "tampered"
        (child_root / "task-contract.yaml").write_text(_yaml_dump(actual), encoding="utf-8")
    elif tamper == "stray":
        (child_root / "stray.txt").write_text("not from this create", encoding="utf-8")
    elif tamper == "receipt":
        (child_root / "runtime" / "receipts" / "x.json").write_text("{}", encoding="utf-8")
    elif tamper == "mark":
        (child_root / "needs_recovery.json").write_text("{}", encoding="utf-8")
    elif tamper == "event":
        event_path = child_root / "runtime" / "state" / "events.jsonl"
        event_path.write_text(event_path.read_text(encoding="utf-8") * 2, encoding="utf-8")
    elif tamper == "event-extra":
        event_path = child_root / "runtime" / "state" / "events.jsonl"
        event = json.loads(event_path.read_text(encoding="utf-8").splitlines()[0])
        event["payload"]["result_id"] = "child-create:other"
        event_path.write_text(json.dumps(event, sort_keys=True) + "\n", encoding="utf-8")
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "prepared journal refused, fact 4/5" in str(failure.value) or "fact 5/5" in str(failure.value)
    assert tree_bytes(root) == before
    assert not (root / HISTORY).exists()


@pytest.mark.parametrize("field,replacement", [
    ("parent_link_id", "child-link-other"), ("child_task_id", "other-child"),
    ("expected_parent_revision", 2), ("parent_root", "/elsewhere"),
])
def test_prepared_resume_with_journal_bindings_not_matching_the_request_is_blocked_with_zero_writes(tmp_path, field, replacement):
    root, service, value, child_root = prepared_scene(tmp_path)
    journal = read_journal(root)
    journal[field] = replacement
    dump(root / JOURNAL, journal)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "prepared journal refused, fact 1/5" in str(failure.value)
    assert tree_bytes(root) == before


def test_prepared_resume_with_a_journal_child_root_outside_subtasks_is_blocked_with_zero_writes(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep", encoding="utf-8")
    journal = read_journal(root)
    journal["child_root"] = str(elsewhere)
    dump(root / JOURNAL, journal)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 3/5 child location" in str(failure.value)
    assert tree_bytes(root) == before
    assert (elsewhere / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert child_root.is_dir()


def test_prepared_resume_with_the_parent_side_already_landed_is_blocked_with_zero_writes(tmp_path):
    # A needs_recovery scene has the CHILD_CREATED event on the parent; a
    # journal claiming ``prepared`` there is not a prepared create.
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ORIGIN_ACTOR)
    value = request("parent", "child", 1)
    original_readback = MutationService.readback

    def interrupted(self, *args, **kwargs):
        raise RuntimeError("simulated interrupted child-create commit")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(MutationService, "readback", interrupted)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=ORIGIN_ACTOR)
    finally:
        monkeypatch.undo()
    journal = read_journal(root)
    journal["phase"] = "prepared"
    journal.pop("error", None)
    dump(root / JOURNAL, journal)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert "fact 2/5 parent side not applied" in str(failure.value)
    assert tree_bytes(root) == before


def test_prepared_resume_with_a_symlink_in_the_child_tree_refuses_with_zero_writes(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path)
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    (child_root / "runtime" / "link.txt").symlink_to(target)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "PATH_ESCAPE"
    assert tree_bytes(root) == before
    assert (child_root / "runtime" / "link.txt").is_symlink()


def test_prepared_resume_rolls_back_for_another_process_with_the_same_stable_actor(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path, actor=ORIGIN_ACTOR)

    result = service.child_create_resume(value, actor=RESUME_ACTOR)

    assert result["rolled_back"] is True
    assert not child_root.exists()


@pytest.mark.parametrize("actor", [OTHER_MODEL_ACTOR, OTHER_PROVIDER_ACTOR], ids=["model", "provider"])
def test_prepared_resume_rejects_another_stable_actor_with_zero_writes(tmp_path, actor):
    root, service, value, child_root = prepared_scene(tmp_path)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=actor)

    assert failure.value.code == "REPLAY_CONFLICT"
    assert tree_bytes(root) == before


@pytest.mark.parametrize("phase,operation", [("written", "child-create"), ("prepared", "reparent")], ids=["phase", "operation"])
def test_a_journal_that_is_no_interrupted_create_is_refused_naming_the_accepted_phases(tmp_path, phase, operation):
    root, service, value, child_root = prepared_scene(tmp_path)
    journal = read_journal(root)
    journal["phase"] = phase
    journal["operation"] = operation
    dump(root / JOURNAL, journal)
    before = tree_bytes(root)

    with pytest.raises(MutationRejected) as failure:
        service.child_create_resume(value, actor=RESUME_ACTOR)

    assert failure.value.code == "BLOCKED"
    message = str(failure.value)
    assert "is not an interrupted create" in message
    assert f"phase={phase!r}" in message and f"operation={operation!r}" in message
    assert "prepared" in message and "child_committed" in message and "parent_committed" in message
    assert tree_bytes(root) == before


# --- 3. diagnosis: repair-check sees the journal, every writer names the way out ---

@pytest.mark.parametrize("phase", ["prepared", "child_committed", "parent_committed", "committed", "needs_recovery", "written"])
def test_repair_check_reports_the_open_child_create_journal_and_names_the_resume(tmp_path, phase):
    root, service, value, child_root = prepared_scene(tmp_path)
    # The quiet variant of tfa1: only the child journal is open.
    (root / MUTATION_JOURNAL).unlink()
    journal = read_journal(root)
    journal["phase"] = phase
    dump(root / JOURNAL, journal)
    before = tree_bytes(root)

    report = repair_check(root)

    assert report["valid"] is False
    finding = [item for item in report["findings_detail"] if item["code"] == "CHILD_JOURNAL_PRESENT"]
    assert len(finding) == 1
    assert finding[0]["inspect_only"] is True
    assert finding[0]["path"] == JOURNAL
    assert "child-create-resume" in finding[0]["message"]
    assert f"phase {phase!r}" in finding[0]["message"]
    assert report["findings"] == [f"CHILD_JOURNAL_PRESENT: {finding[0]['message']}"]
    assert tree_bytes(root) == before
    # The finding authorizes no repair write: the journal is its own
    # writer's to finish.
    plan = repair_fill_plan(root, operation="repair-apply")
    assert not any(str(action["path"]).endswith(JOURNAL) for action in plan["write_set"] + plan["system_set"])


def test_repair_check_reports_an_unreadable_child_create_journal(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path)
    (root / JOURNAL).write_text("not json", encoding="utf-8")

    report = repair_check(root)

    assert report["valid"] is False
    assert report["findings"] == [
        "JOURNAL_PRESENT: validated mutation journal requires explicit cleanup after readback",
        "CHILD_JOURNAL_PRESENT: child-create journal is not a readable v1 journal; every guarded write on this task is refused; "
        "next: inspect it by hand, then child-create-resume <the original request.json>",
    ]


def test_every_guarded_writer_names_child_create_resume_in_its_refusal(tmp_path):
    root, service, value, child_root = prepared_scene(tmp_path)

    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child2", 1, request_id="request-child2"), actor=ORIGIN_ACTOR)

    assert failure.value.code == "BLOCKED"
    assert str(failure.value) == (
        "child-create has unresolved multi-tree recovery; next: child-create-resume "
        "<the original request.json> (journal phase 'prepared')"
    )
    assert child_root.is_dir()


def test_cli_repair_check_refusal_and_resume_on_a_prepared_journal(tmp_path, capsys):
    root, service, value, child_root = prepared_scene(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(value), encoding="utf-8")

    def run(*argv):
        capsys.readouterr()
        rc = cli.main([
            "--root", str(root), "--authorized-root", str(tmp_path),
            "--session-id", "s1", "--process-id", "p1", "--process-start-time", "1", "--boot-generation", "b1",
            "--model", "modelA", "--provider", "provA", *argv,
        ])
        return rc, json.loads(capsys.readouterr().out)

    rc, report = run("repair-check")
    assert report["valid"] is False
    assert report["exit_code"] == 1
    assert any("child-create-resume" in finding for finding in report["findings"])
    # Since v1.7.8 (TF-G5) the process exit code is the report's own exit_code.
    assert rc == 1

    rc, refusal = run("status", "paused", "--expected-epoch", "0", "--result-id", "s1")
    assert rc == 13
    assert refusal["code"] == "BLOCKED"
    assert refusal["message"] == (
        "child-create has unresolved multi-tree recovery; next: child-create-resume "
        "<the original request.json> (journal phase 'prepared')"
    )
    assert child_root.is_dir()

    rc, result = run("child-create-resume", str(request_path))
    assert rc == 0
    assert result["rolled_back"] is True
    assert result["resumed"] is True
    assert not (root / JOURNAL).exists()
    assert not child_root.exists()

    rc, report = run("repair-check")
    assert rc == 0
    assert report["valid"] is True
    assert report["findings"] == []
