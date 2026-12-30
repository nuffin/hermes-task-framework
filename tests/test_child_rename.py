"""(B) child-rename: same parent, new basename, no edge change (D46 / D87=b; tmp fixtures only).

Existing ``child-*`` directories are never touched: every old-named child here is
created canonically in a tmp fixture with the pre-1.7.0 naming rule injected.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
import phase2.mutation as mutation_module  # noqa: E402
from test_child_create_integration import ACTOR, request  # noqa: E402
from test_e_core_cli_contracts import actor
from test_placement_transaction import recover
from test_reparent_check import attach, bootstrap, files
from phase2.mutation import MutationRejected, MutationService, _refresh_index
from phase2.runtime import readback_child_binding, readback_runtime
from phase2.receipts import ReceiptStore, build_receipt
from phase2.validator import content_digest
from phase3 import GuardedMutationService, command_contract, invoke
from phase3.cli import build_parser

NAME = re.compile(r"^\d{8}-\d{6}\..+-[0-9a-f]{6}$")
OLD_RULE = lambda task_id, hash6, moment=None: f"child-{task_id}-{hash6}"  # noqa: E731 - the pre-1.7.0 rule


def local_stamp(iso_utc: str) -> str:
    return dt.datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone().strftime("%Y%m%d-%H%M%S")


def rename_request(parent: Path, child: Path, key: str = "rename-1", **extra) -> dict:
    p, c = readback_runtime(parent)["state"], readback_runtime(child)["state"]
    return dict(schema="child-rename-request", version="v1", request_id=key, reason="align directory naming",
                child_task_id="item", expected_child_epoch=c["epoch"], expected_child_revision=c["revision"],
                expected_parent_epoch=p["epoch"], expected_parent_revision=p["revision"], **extra)


def apply(child: Path, root: Path, req: dict) -> dict:
    return invoke(GuardedMutationService(child, authorized_root=root), "child-rename", request=req, actor=actor("rename"))


def preview(child: Path, root: Path, req: dict) -> dict:
    return invoke(GuardedMutationService(child, authorized_root=root), "reparent-check", request=req)


@pytest.fixture
def legacy_scene(tmp_path, monkeypatch):
    """A canonical child whose directory still carries the pre-1.7.0 ``child-`` name."""
    root = tmp_path / "tasks"
    root.mkdir()
    parent = bootstrap(root, "parent")
    monkeypatch.setattr(mutation_module, "task_directory_name", OLD_RULE)
    child = attach(root, parent)
    assert child.name.startswith("child-item-")
    return root, parent, child


def test_rename_keeps_edge_changes_basename_and_leaves_parent_stream_alone(legacy_scene):
    root, parent, child = legacy_scene
    created = readback_runtime(child)["events"][0]
    edge = readback_runtime(parent)["events"][-1]
    parent_events = readback_runtime(parent)["events"]
    req = rename_request(parent, child)
    report = preview(child, root, req)
    assert report["ok"] and report["operation"] == "child-rename" and report["transport"] == "rename"
    new_name = report["rename"]["new_name"]
    assert NAME.fullmatch(new_name) and new_name.endswith(child.name[len("child-item"):])
    assert report["destination"] == (parent / "subtasks" / new_name).relative_to(root).as_posix()
    # B-7: the stamp is CREATED time rendered locally, not the rename moment.
    assert new_name.startswith(local_stamp(created["occurred_at"]) + ".item-")
    assert [e["event_type"] for e in report["event_preview"]] == ["SUBTREE_RELOCATED"]
    assert report["binding_preview"] == report["event_preview"][0]["old_binding"] == report["event_preview"][0]["new_binding"]
    result = apply(child, root, req)
    assert result["ok"] and result["command"] == "child-rename", result
    moved = parent / "subtasks" / new_name
    assert moved.is_dir() and not child.exists() and result["destination"] == str(moved)
    snap = readback_runtime(moved)
    event = snap["events"][-1]
    assert event["event_type"] == "SUBTREE_RELOCATED" and event["payload"]["operation"] == "child-rename"
    assert event["payload"]["old_binding"] == event["payload"]["new_binding"] == report["binding_preview"]
    assert event["payload"]["old_root_relpath"] == child.relative_to(root).as_posix()
    assert event["payload"]["new_root_relpath"] == moved.relative_to(root).as_posix()
    assert snap["contract"]["parent_link_id"] == report["binding_preview"]["parent_link_id"]
    receipt = result["receipts"][0]
    assert receipt["kind"] == "child-rename" and receipt in snap["receipts"]
    assert receipt["result"]["parent_cas"]["observed_revision"] == req["expected_parent_revision"]
    assert receipt["result"]["old_location"] == str(child) and receipt["result"]["new_location"] == str(moved)
    # D86 ⑨: the parent stream gets no event at all (no CHILD_RENAMED either).
    assert readback_runtime(parent)["events"] == parent_events
    assert not any(e["event_type"] == "CHILD_RENAMED" for e in parent_events)
    assert invoke(GuardedMutationService(parent, authorized_root=root), "describe")["code"] == "OK"
    assert invoke(GuardedMutationService(moved, authorized_root=root), "describe")["code"] == "OK"
    # B-2: the edge readback follows the relocation chain, not the old path.
    assert readback_child_binding(parent, moved, edge, authorized_root=root)["binding_verified"]
    with pytest.raises(Exception):
        readback_child_binding(parent, child, edge)
    # B-3: the original child-create replays against the renamed tree.
    replay = MutationService(parent, authorized_root=root).child_create(request("parent", "item", 1), actor=ACTOR)
    assert replay["replay"] is True and replay["child"]["contract"]["task_id"] == "item"
    # B-6: the same rename request replays its receipt with zero writes.
    before = files(root)
    again = apply(moved, root, req)
    assert again["ok"] and again["replayed"] and again["receipts"] == result["receipts"] and files(root) == before
    assert apply(moved, root, dict(req, reason="other"))["code"] == "REPLAY_CONFLICT" and files(root) == before


def test_rename_with_descendant_requires_count_and_cascades_relocation(tmp_path, monkeypatch):
    root = tmp_path / "tasks"
    root.mkdir()
    parent = bootstrap(root, "parent")
    monkeypatch.setattr(mutation_module, "task_directory_name", OLD_RULE)
    child = attach(root, parent)
    marker = {"schema": "child-depth-confirmation", "version": "v1", "kind": "explicit-current-confirmation",
              "confirmed": True, "confirmation_id": "confirmation-1", "authorized_input_id": "authorization-1",
              "parent_task_id": "item", "parent_epoch": 0, "parent_revision": 1, "confirmed_depth": 2}
    MutationService(child, authorized_root=root,
                    authorization_verifier=lambda value: value["authorized_input_id"] == "authorization-1").child_create(
        request("item", "leaf", 1, confirmation=marker), actor=ACTOR)
    leaf = next((child / "subtasks").iterdir())
    req = rename_request(parent, child)
    before = files(root)
    assert apply(child, root, req)["code"] == "CONFIRMATION_REQUIRED"
    assert apply(child, root, dict(req, subtree_confirmation=2))["code"] == "CONFIRMATION_STALE"
    assert files(root) == before
    result = apply(child, root, dict(req, subtree_confirmation=1))
    assert result["ok"], result
    moved = Path(result["destination"])
    new_leaf = moved / "subtasks" / leaf.name
    assert [r["kind"] for r in result["receipts"]] == ["child-rename", "subtree-relocate"]
    leaf_snap = readback_runtime(new_leaf)
    assert leaf_snap["contract"]["parent_root_relpath"] == moved.relative_to(root).as_posix()
    assert leaf_snap["contract"]["depth"] == 2
    assert leaf_snap["events"][-1]["event_type"] == "SUBTREE_RELOCATED"
    assert leaf_snap["events"][-1]["payload"]["operation"] == "child-rename"
    assert leaf_snap["events"][-1]["payload"]["old_root_relpath"] == leaf.relative_to(root).as_posix()
    readback_child_binding(moved, new_leaf, readback_runtime(moved)["events"][-2], authorized_root=root)
    assert invoke(GuardedMutationService(new_leaf, authorized_root=root), "describe")["code"] == "OK"


@pytest.mark.parametrize("case,code,fragment", [
    ("marker", "BLOCKED", "active process"),
    ("running", "BLOCKED", "attempt in flight"),
    ("recovery", "BLOCKED", "unresolved journal or recovery"),
    ("occupied", "CHILD_DESTINATION_CONFLICT", "destination exists"),
    ("link", "BLOCKED", "link target would change"),
    ("stale", "CAS_CONFLICT", "stale parent revision"),
    ("stale_child", "CAS_CONFLICT", "stale child revision"),
])
def test_rename_refusals_are_zero_write(legacy_scene, case, code, fragment):
    root, parent, child = legacy_scene
    req = rename_request(parent, child)
    if case == "marker":
        (child / "tmp" / ".task-framework-active-process.json").write_text("{}")
        _refresh_index(child)
    elif case == "running":
        # B-5 in-flight attempt: RUNNING is the reduced state after DISPATCHED
        # (runtime.py), so a real dispatch is what reaches the guard.
        MutationService(child, authorized_root=root).transition("DISPATCHED", actor=actor("dispatch"), result_id="dispatch")
        assert readback_runtime(child)["state"]["execution_state"] == "RUNNING"
        req = rename_request(parent, child)
    elif case == "recovery":
        (child / "needs_recovery.json").write_text("{}")
    elif case == "occupied":
        (parent / "subtasks" / preview(child, root, req)["rename"]["new_name"]).mkdir()
    elif case == "link":
        # B-5 absolute link into the old location: the rename would orphan it.
        (child / "links").mkdir()
        (child / "links" / "note").symlink_to(str(child / "TASK.md"))
        _refresh_index(child)
    elif case == "stale_child":
        req["expected_child_revision"] += 1
    else:
        req["expected_parent_revision"] += 1
    before = files(root)
    result = apply(child, root, req)
    assert result["code"] == code and fragment in result["message"], result
    assert files(root) == before and child.is_dir()


def tree_bytes(path: Path) -> dict:
    """Bytes and link texts below ``path`` (no mtimes, no directory entries)."""
    return {str(p.relative_to(path)): (str(p.readlink()) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
            for p in path.rglob("*")}


@pytest.mark.parametrize("drift,fragment", [
    ("event", "relocated child stream"),
    # A receipt no event binds is refused by the canonical readback itself;
    # a second receipt on the rename event is likewise refused. Either way the
    # replay never reaches the tolerant branch with a receipt-only drift.
    ("receipt", "receipt source binding mismatch"),
])
def test_replay_after_rename_tolerates_only_the_rename_itself(legacy_scene, drift, fragment):
    root, parent, child = legacy_scene
    moved = Path(apply(child, root, rename_request(parent, child))["destination"])
    original = request("parent", "item", 1)
    service = MutationService(parent, authorized_root=root)
    assert service.child_create(original, actor=ACTOR)["replay"] is True  # the rename alone is tolerated
    if drift == "event":
        MutationService(moved, authorized_root=root).transition("DISPATCHED", actor=actor("dispatch"), result_id="dispatch")
    else:
        ReceiptStore(moved).write(build_receipt(task_id="item", epoch=0, kind="execution", result={"ok": True},
                                                source_digest=content_digest(readback_runtime(moved)["events"][-1])))
        _refresh_index(moved)
    before = files(root)
    # Symmetric with a never-renamed child: any further event or receipt BLOCKS the replay.
    with pytest.raises(MutationRejected) as refused:
        service.child_create(original, actor=ACTOR)
    assert refused.value.code == "BLOCKED" and fragment in str(refused.value), refused.value
    assert files(root) == before


@pytest.mark.parametrize("crash", ["_publish", "_finish"])
def test_crash_inside_the_rename_restores_the_old_directory(legacy_scene, monkeypatch, crash):
    from phase2 import placement
    root, parent, child = legacy_scene
    req = rename_request(parent, child)
    new_name = preview(child, root, req)["rename"]["new_name"]
    before = tree_bytes(child)
    with monkeypatch.context() as patch:
        patch.setattr(placement, crash, lambda *a, **k: (_ for _ in ()).throw(OSError(crash)))
        result = apply(child, root, req)
    assert result["code"] == "BLOCKED" and "placement aborted" in result["message"], result
    assert child.is_dir() and tree_bytes(child) == before and not (parent / "subtasks" / new_name).exists()
    readback_runtime(child)
    assert readback_runtime(child)["events"][-1]["event_type"] == "CREATED"


@pytest.mark.parametrize("action", ["reparent-resume", "reparent-rollback"])
def test_hard_crash_after_publication_is_recovered_from_the_old_address(legacy_scene, monkeypatch, action):
    from phase2 import placement_journal as journal
    from phase2.validator import canonicalize
    root, parent, child = legacy_scene
    req = rename_request(parent, child)
    key = req["request_id"]
    moved = parent / "subtasks" / preview(child, root, req)["rename"]["new_name"]
    before = tree_bytes(child)
    advance = journal.advance

    def stop_after_published(root_path, plan, phase, **details):  # a hard crash leaves no undo behind
        advance(root_path, plan, phase, **details)
        if phase == "published":
            raise SystemExit(91)

    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(journal, "advance", stop_after_published)
        apply(child, root, req)
    assert moved.is_dir() and not child.exists()
    record = journal.history(root)[0][key]
    assert record["phase"] == "published" and record["plan"]["changes"]["operation"] == "child-rename"
    if action == "reparent-resume":
        # The marker a pending placement leaves on the published tree; the
        # recovery must accept it and clear it.
        marker = canonicalize({"schema": "placement-recovery", "transaction": content_digest(record["plan"])}) + "\n"
        (moved / "needs_recovery.json").write_text(marker)
    result = recover(root, child, key, action)
    assert result["ok"], result
    assert journal.history(root)[0][key]["phase"] == ("committed" if action == "reparent-resume" else "aborted")
    if action == "reparent-resume":
        snap = readback_runtime(moved)
        assert [e["event_type"] for e in snap["events"]] == ["CREATED", "SUBTREE_RELOCATED"]
        assert sorted(r["kind"] for r in snap["receipts"]) == ["bootstrap", "child-rename"]
        assert not (moved / "needs_recovery.json").exists() and not child.exists()
        assert MutationService(parent, authorized_root=root).child_create(request("parent", "item", 1), actor=ACTOR)["replay"]
    else:
        assert child.is_dir() and not moved.exists() and tree_bytes(child) == before
        readback_runtime(child)


def test_directory_already_under_current_rule_is_refused(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    parent = bootstrap(root, "parent")
    child = attach(root, parent)  # created under the 1.7.0 rule: nothing to rename
    before = files(root)
    result = apply(child, root, rename_request(parent, child))
    assert result["code"] == "REPARENT_PRECONDITION" and "already follows" in result["message"]
    assert files(root) == before


def test_top_level_task_is_refused_as_not_a_canonical_child(tmp_path):
    # A top-level directory with an old-style hash6 name reaches the rename
    # branch: the refusal must name the precondition, not a missing key.
    root = tmp_path / "tasks"
    root.mkdir()
    top = bootstrap(root, "child-item-abc123")
    req = dict(schema="child-rename-request", version="v1", request_id="rename-top", reason="align directory naming",
               child_task_id="child-item-abc123", expected_child_epoch=0, expected_child_revision=1,
               expected_parent_epoch=0, expected_parent_revision=0)
    before = files(root)
    result = apply(top, root, req)
    assert result["code"] == "REPARENT_PRECONDITION" and result["message"] == "not a canonical child", result
    assert files(root) == before


def test_cli_and_registry_expose_child_rename():
    assert command_contract("child-rename")["name"] == "child-rename"
    assert command_contract("child-rename")["receipt_kind"] == "child-rename"
    assert "child-rename" in set(build_parser()._subparsers._group_actions[0].choices)
