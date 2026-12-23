"""Real multi-tree writes with only pytest-owned task roots."""
import json
from pathlib import Path

import pytest

from test_reparent_check import attach, bootstrap, document, files, query
from test_e_core_cli_contracts import actor
from phase2.runtime import readback_runtime
from phase3 import GuardedMutationService, invoke


def apply(path, root, req, dest=None, verifier=None):
    service = GuardedMutationService(path, authorized_root=root, authorization_verifier=verifier)
    result = invoke(service, req["schema"].removesuffix("-request"), request=req,
                  actor=actor("move"), target_authorized_root=dest)
    if not result["ok"]:
        print(result["code"], result.get("message"))
    return result


def relocation(key="relocate", revision=1):
    return dict(schema="task-relocate-request", version="v1", request_id=key, reason="move",
                child_task_id="item", expected_child_epoch=0, expected_child_revision=revision)


def test_round_trip_and_replay(tmp_path):
    a, b, child = [bootstrap(tmp_path, name) for name in ("target", "next", "item")]
    original = (child / "runtime/state/events.jsonl").read_bytes()
    steps = [(document(), a / "subtasks/item", ["reparent", "child-attach"]),
             (dict(document("child-move", target="next"), request_id="move", expected_child_revision=2),
              b / "subtasks/item", ["reparent", "child-detach", "child-attach"]),
             (dict(document("child-promote"), request_id="promote", expected_child_revision=3),
              child, ["reparent", "child-detach"])]
    current = child
    for index, (doc, destination, kinds) in enumerate(steps, 2):
        result = apply(current, tmp_path, doc)
        assert result["ok"] and result["readback"], result
        assert [r["kind"] for r in result["receipts"]] == kinds
        assert not current.exists() and destination.is_dir()
        snap = readback_runtime(destination)
        assert snap["state"]["revision"] == index
        assert snap["events"][-1]["event_type"] == "REPARENTED"
        assert snap["events"][-1]["payload"]["request_id"] == doc["request_id"]
        assert result["receipts"][0] in snap["receipts"]
        assert not result["root_indexes_stale"] and (tmp_path / "TASKS.md").is_file()
        before = files(tmp_path)
        assert apply(current, tmp_path, doc)["receipts"] == result["receipts"]
        assert apply(current, tmp_path, dict(doc, reason="other"))["code"] == "REPLAY_CONFLICT"
        assert files(tmp_path) == before
        current = destination
    assert "parent_link_id" not in readback_runtime(child)["contract"]
    assert (child / "runtime/state/events.jsonl").read_bytes().startswith(original)
    for parent in (a, b):
        assert [e["event_type"] for e in readback_runtime(parent)["events"]][-2:] == ["CHILD_ATTACHED", "CHILD_DETACHED"]
    log = tmp_path / ".reparent-journal.jsonl"
    assert [json.loads(line)["request_id"] for line in log.read_text().splitlines()
            if json.loads(line)["phase"] == "committed"] == ["req-1", "move", "promote"]
    with log.open("a") as stream:
        stream.write('{"phase":')
    assert query(child, tmp_path, dict(document(), request_id="again", expected_child_revision=4,
                                       expected_target_parent_revision=3))["code"] == "BLOCKED"


def test_subtree_round_trip(tmp_path):
    parent = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    leaf = attach(tmp_path, child, "leaf")
    doc = dict(document(), expected_child_revision=2, subtree_confirmation=1)
    result = apply(child, tmp_path, doc)
    assert result["ok"], result
    moved = parent / "subtasks/item"
    leaf_snap = readback_runtime(moved / "subtasks" / leaf.name)
    assert leaf_snap["contract"]["depth"] == 2
    assert leaf_snap["contract"]["parent_root_relpath"] == "target/subtasks/item"
    assert leaf_snap["events"][-1]["event_type"] == "SUBTREE_RELOCATED"
    result = apply(moved, tmp_path, dict(document("child-promote"), request_id="again",
                                         expected_child_revision=3, subtree_confirmation=1))
    assert result["ok"], result
    assert readback_runtime(leaf)["contract"]["depth"] == 1


def test_index_failure_is_not_migration_failure(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(); dst.mkdir()
    child = bootstrap(src, "item")
    (src / "README.md").symlink_to(tmp_path / "not-owned")
    result = apply(child, src, relocation(), dst)
    assert result["ok"] and result["root_indexes_stale"], result
    assert result["indexes"][str(dst)]["ok"] and not result["indexes"][str(src)]["ok"]
    assert not (tmp_path / "not-owned").exists()
    assert readback_runtime(dst / "item")["events"][-1]["event_type"] == "SUBTREE_RELOCATED"
    assert apply(dst / "item", dst, relocation("reverse", 2), src)["ok"]
    assert readback_runtime(child)["state"]["revision"] == 3

def test_depth_and_count_are_separate(tmp_path):
    target = attach(tmp_path, bootstrap(tmp_path, "parent"), "target")
    child = bootstrap(tmp_path, "item")
    attach(tmp_path, child, "leaf")
    doc = dict(document(), expected_child_revision=2, subtree_confirmation=1)
    before = files(tmp_path)
    assert apply(child, tmp_path, doc)["code"] == "CONFIRMATION_REQUIRED"
    marker = dict(schema="child-depth-confirmation", version="v1", confirmed=True,
                  kind="explicit-current-confirmation", parent_task_id="target",
                  parent_epoch=0, parent_revision=1, confirmed_depth=2,
                  confirmation_id="both", authorized_input_id="input-depth")
    doc = dict(doc, depth_confirmation=marker)
    assert apply(child, tmp_path, doc)["code"] == "AUTHORIZATION_UNAVAILABLE"
    assert apply(child, tmp_path, doc, verifier=lambda m: False)["code"] == "AUTHORIZATION_REQUIRED"
    assert files(tmp_path) == before
    response = apply(child, tmp_path, doc, verifier=lambda m: m == marker)
    assert response["ok"], response
    assert readback_runtime(target / "subtasks/item")["contract"]["depth"] == 2


def test_in_place_no_rename(tmp_path, monkeypatch):
    from phase2 import transfer
    target = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    (target / "subtasks").mkdir(exist_ok=True)
    moved = child.rename(target / "subtasks/item")
    monkeypatch.setattr(transfer, "_rename_noreplace", lambda *args: pytest.fail("unexpected move"))
    assert apply(moved, tmp_path, document())["ok"]
    assert readback_runtime(moved)["contract"]["parent_task_id"] == "target"


def test_pre_event_failure_restores_bytes(tmp_path, monkeypatch):
    from phase2 import placement_journal as journal
    target = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    before = {k: v[1] for k, v in files(child).items()}
    original = journal.append_line
    def fail(path, row, **opts):
        if path.name == "events.jsonl":
            raise OSError("cannot append")
        return original(path, row, **opts)
    monkeypatch.setattr(journal, "append_line", fail)
    assert apply(child, tmp_path, document())["code"] == "BLOCKED"
    assert {k: v[1] for k, v in files(child).items()} == before
    assert not (target / "subtasks/item").exists()
    assert readback_runtime(child)["state"]["revision"] == 1


def recover(src, child, key, command, dst=None, approve=True):
    from phase2.validator import content_digest
    svc = GuardedMutationService(child, authorized_root=src)
    options = dict(request_id=key, target_authorized_root=dst)
    preview = invoke(svc, "reparent-recovery-plan", action=command, **options)
    assert preview["ok"], preview
    plan = preview["plan"]
    identity = dict(actor("recover"), task_root=str(child))
    approval = dict(approved=approve, plan_digest=plan["plan_digest"], authorized_root=str(src),
                    actor_identity_digest=content_digest(identity), scope=plan["scope"])
    return invoke(svc, command, actor=identity, plan=plan, approval=approval, **options)


@pytest.mark.parametrize("action", ["reparent-resume", "reparent-rollback"])
def test_interrupt_after_event(tmp_path, monkeypatch, action):
    from phase2 import placement
    parent = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    moved = parent / "subtasks/item"
    with monkeypatch.context() as patch:
        patch.setattr(placement.ReceiptStore, "write", lambda *a: (_ for _ in ()).throw(OSError("disk")))
        result = apply(child, tmp_path, document())
    assert result["code"] == "RECOVERY_REQUIRED" and result["mutation_applied"]
    for path in (parent, moved):
        assert (path / "needs_recovery.json").is_file()
    before = files(tmp_path)
    assert not recover(tmp_path, child, "req-1", action, approve=False)["ok"]
    assert files(tmp_path) == before
    result = recover(tmp_path, child, "req-1", action)
    assert result["ok"], result
    current = moved if action == "reparent-resume" else child
    events = readback_runtime(current)["events"]
    assert len([e for e in events if e["payload"].get("request_id") == "req-1"]) == 1
    assert len(events) == (2 if action == "reparent-resume" else 3)
    for path in (parent, current):
        assert not (path / "needs_recovery.json").exists()
        readback_runtime(path)


@pytest.fixture
def mounts(tmp_path):
    import tempfile
    other = Path("/dev/shm")
    if not other.is_dir() or other.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("requires another Linux mount")
    with tempfile.TemporaryDirectory(dir=other, prefix="tf-placement-") as second:
        yield tmp_path, Path(second)


def test_real_mounts(mounts):
    src, dst = mounts
    child = bootstrap(src, "item")
    assert apply(child, src, relocation(), dst)["ok"]
    assert not child.exists()
    assert apply(dst / "item", dst, relocation("back", 2), src)["ok"]
    assert not (dst / "item").exists()
    old, new = bootstrap(src, "old"), bootstrap(dst, "target")
    sub = attach(src, old, "sub")
    result = apply(sub, src, document("child-move", name="sub"), dst)
    assert result["ok"], result
    result = apply(new / "subtasks" / sub.name, dst, dict(document("child-move", "sub", "old"),
                   request_id="return", expected_child_revision=2, expected_target_parent_revision=3), src)
    assert result["ok"], result
    assert readback_runtime(sub)["contract"]["parent_task_id"] == "old"


@pytest.mark.parametrize("error", [28, 4])
def test_failed_copy_preserves_source(mounts, monkeypatch, error):
    from phase2 import transfer
    src, dst = mounts
    child = bootstrap(src, "item")
    before = files(child)
    def fail(source, stage):
        stage.mkdir()
        (stage / "partial").write_bytes(b"partial")
        raise OSError(error, "copy interrupted")
    monkeypatch.setattr(transfer, "_copy_archive", fail)
    assert apply(child, src, relocation(), dst)["code"] == "BLOCKED"
    assert files(child) == before and not (dst / "item").exists()


def test_cross_device_cleanup_recovery(mounts, monkeypatch):
    from phase2 import placement
    from phase2.runtime import file_lock, RuntimeIntegrityError
    src, dst = mounts
    child = bootstrap(src, "item")
    with monkeypatch.context() as patch:
        patch.setattr(placement, "_discard_source", lambda *a: (_ for _ in ()).throw(OSError("interrupted")))
        assert apply(child, src, relocation(), dst)["code"] == "RECOVERY_REQUIRED"
    for path in (child, dst / "item"):
        with pytest.raises(RuntimeIntegrityError), file_lock(path):
            pytest.fail("duplicate writer")
    assert recover(src, child, "relocate", "reparent-resume", dst)["ok"]
    assert not child.exists()
    assert len(readback_runtime(dst / "item")["events"]) == 2

def test_racing_directory_is_never_rolled_back(mounts, monkeypatch):
    from phase2 import transfer
    import shutil
    src, dst = mounts
    child = bootstrap(src, "item")
    def raced(stage, destination, *, expected_digest):
        shutil.copytree(child, destination)
        raise FileExistsError("someone else owns this tree")
    monkeypatch.setattr(transfer, "publish_stage", raced)
    assert not apply(child, src, relocation(), dst)["ok"]
    assert (dst / "item").is_dir() and child.is_dir()
    assert not (dst / "item/needs_recovery.json").exists()


def test_unexpected_index_exception_does_not_negate_success(tmp_path, monkeypatch):
    from phase2 import placement
    target = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    monkeypatch.setattr(placement, "_indexes", lambda *a: (_ for _ in ()).throw(OSError("index")))
    result = apply(child, tmp_path, document())
    assert result["ok"] and result["root_indexes_stale"]
    assert readback_runtime(target / "subtasks/item")["state"]["revision"] == 2


def test_pending_journal_on_participant_blocks_preflight(tmp_path):
    bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    (child / ".reparent-journal.jsonl").write_text("{bad")
    assert query(child, tmp_path, document())["code"] == "BLOCKED"


def test_separate_or_combined_answers_are_scope_bound():
    from phase2.reparent import confirmation_facts
    question = dict(descendant_count=15, parent_task_id="project", target_depth=2)
    assert confirmation_facts(question, "都同意") == question
    assert confirmation_facts(question, "数量可以") == {"descendant_count": 15}
    assert confirmation_facts({"descendant_count": 15}, "都同意") == {"descendant_count": 15}
    assert confirmation_facts(question, "数量可以，深度不同意") == {"descendant_count": 15}
    assert confirmation_facts(question, "深度可以") == dict(parent_task_id="project", target_depth=2)
    assert confirmation_facts(question, "不都同意") == {}
    assert confirmation_facts(question, "再看看") == {}
    assert confirmation_facts({"target_depth": 2}, "都同意") == {}

def test_relocation_identity_conflict_is_zero_write(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir(); dst.mkdir()
    child = bootstrap(src, "item")
    bootstrap(dst, "item").rename(dst / "other-name")
    before = files(tmp_path)
    assert apply(child, src, relocation(), dst)["code"] == "CHILD_DESTINATION_CONFLICT"
    assert files(tmp_path) == before


def test_cross_mount_crash_after_source_quarantine(mounts, monkeypatch):
    from phase2 import placement
    src, dst = mounts
    child = bootstrap(src, "item")
    original = placement.shutil.rmtree
    def failure(path, *args, **kwargs):
        if Path(path).name.startswith(".reparent-cleanup-"):
            raise OSError("interrupted cleanup")
        return original(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(placement.shutil, "rmtree", failure)
        assert apply(child, src, relocation(), dst)["code"] == "RECOVERY_REQUIRED"
    assert recover(src, child, "relocate", "reparent-resume", dst)["ok"]
    assert not list(src.glob(".reparent-cleanup-*"))
    assert len(readback_runtime(dst / "item")["events"]) == 2


def test_cross_mount_receipt_inventory_and_audit(mounts):
    src, dst = mounts
    child = bootstrap(src, "item")
    before = (child / "runtime/state/events.jsonl").read_bytes()
    response = apply(child, src, relocation(), dst)
    assert response["ok"], response
    receipt = response["receipts"][0]
    assert receipt["kind"] == "reparent"
    data = receipt["result"]
    assert data["before_files"] == data["after_files"]
    assert data["readback"]["contract_digest"]
    assert (dst / "item/runtime/state/events.jsonl").read_bytes().startswith(before)

def test_rolled_back_move_returns_to_original_parent(tmp_path, monkeypatch):
    from phase2 import placement
    parent = bootstrap(tmp_path, "old")
    target = bootstrap(tmp_path, "target")
    child = attach(tmp_path, parent)
    with monkeypatch.context() as patch:
        patch.setattr(placement.ReceiptStore, "write", lambda *a: (_ for _ in ()).throw(OSError("receipt")))
        assert apply(child, tmp_path, document("child-move"))["code"] == "RECOVERY_REQUIRED"
    result = recover(tmp_path, child, "req-1", "reparent-rollback")
    assert result["ok"], result
    assert readback_runtime(child)["contract"]["parent_task_id"] == "old"
    assert readback_runtime(target)["events"][-1]["event_type"] == "CHILD_DETACHED"
    assert readback_runtime(parent)["events"][-1]["event_type"] == "CHILD_ATTACHED"


def test_missing_receipt_is_replay_conflict(tmp_path):
    target = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    receipt = apply(child, tmp_path, document())["receipts"][0]
    (target / "subtasks/item/runtime/receipts" / (receipt["receipt_id"] + ".json")).unlink()
    before = files(tmp_path)
    assert apply(child, tmp_path, document())["code"] == "REPLAY_CONFLICT"
    assert files(tmp_path) == before


def test_crash_before_publication_can_resume(tmp_path, monkeypatch):
    from phase2 import transfer
    target = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    def stop(*args):
        raise SystemExit(86)
    with monkeypatch.context() as patch:
        patch.setattr(transfer, "_rename_noreplace", stop)
        with pytest.raises(SystemExit):
            apply(child, tmp_path, document())
    assert child.exists()
    assert recover(tmp_path, child, "req-1", "reparent-resume")["ok"]
    assert readback_runtime(target / "subtasks/item")["contract"]["parent_task_id"] == "target"

def test_receipts_precede_indexes_and_verified_readback(tmp_path, monkeypatch):
    from phase2 import placement as p
    bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    order = []
    def instrument(obj, method):
        real = getattr(obj, method)
        def trace(*args, **kwargs):
            result = real(*args, **kwargs)
            order.append(args[2] if method == "advance" else method)
            return result
        monkeypatch.setattr(obj, method, trace)
    for obj, method in [(p.rt, "reduce_events"), (p.ReceiptStore, "write"), (p.rt, "_write_index"),
                        (p.rt, "readback_runtime"), (p.journal, "advance"), (p, "_indexes")]:
        instrument(obj, method)
    assert apply(child, tmp_path, document())["ok"]
    publication = order.index("published")
    receipt = order.index("write")
    index = order.index("_write_index")
    verified = order.index("verified")
    assert "reduce_events" in order[publication:receipt]
    assert order[receipt:index].count("write") == 2
    assert order[index:verified].count("_write_index") == 2
    assert order[index:verified].count("readback_runtime") >= 2
    assert verified < order.index("committed") < order.index("_indexes")


def test_recovery_refuses_forbidden_inverse_without_advancing(tmp_path, monkeypatch):
    from phase2 import placement as p
    old = bootstrap(tmp_path, "old")
    child = attach(tmp_path, old)
    service = GuardedMutationService(old, authorized_root=tmp_path)
    assert invoke(service, "status", new_status="cancelled", actor=actor("abandon"), reason="retired")["mutation_applied"]
    bootstrap(tmp_path, "target")
    doc = dict(document("child-move"), expected_source_parent_revision=3)
    with monkeypatch.context() as patch:
        patch.setattr(p.ReceiptStore, "write", lambda *a: (_ for _ in ()).throw(OSError("receipt")))
        assert apply(child, tmp_path, doc)["code"] == "RECOVERY_REQUIRED"
    before = files(tmp_path)
    rollback = recover(tmp_path, child, "req-1", "reparent-rollback")
    assert not rollback["ok"] and files(tmp_path) == before
    assert recover(tmp_path, child, "req-1", "reparent-resume")["ok"]

@pytest.mark.parametrize("op", ["child-move", "child-promote"])
def test_prepositioned_old_parent_recovery(tmp_path, monkeypatch, op):
    from phase2 import placement as p
    old = bootstrap(tmp_path, "old")
    child = attach(tmp_path, old)
    target = bootstrap(tmp_path, "target")
    dest = tmp_path / child.name if op == "child-promote" else target / "subtasks" / child.name
    dest.parent.mkdir(exist_ok=True)
    child.rename(dest)
    with monkeypatch.context() as patch:
        patch.setattr(p.ReceiptStore, "write", lambda *a: (_ for _ in ()).throw(OSError("receipt")))
        assert apply(dest, tmp_path, document(op))["code"] == "RECOVERY_REQUIRED"
    result = recover(tmp_path, dest, "req-1", "reparent-resume")
    assert result["ok"] and result["receipts"][0]["result"]["old_location"] == str(child)
    assert readback_runtime(old)["events"][-1]["event_type"] == "CHILD_DETACHED"


def test_resume_must_recheck_unverified_transport(mounts, monkeypatch):
    from phase2 import placement as p
    src, dst = mounts
    child = bootstrap(src, "item")
    real = p.transfer.publish_stage
    def crash(*args, **kwargs):
        real(*args, **kwargs)
        raise SystemExit(97)
    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(p.transfer, "publish_stage", crash)
        apply(child, src, relocation(), dst)
    (dst / "item/unexpected").write_text("not copied from source")
    before = files(src), files(dst)
    result = recover(src, child, "relocate", "reparent-resume", dst)
    assert not result["ok"] and (files(src), files(dst)) == before


def test_subtree_receipt_resolves_descendant_paths(tmp_path):
    parent = bootstrap(tmp_path, "target")
    child = bootstrap(tmp_path, "item")
    leaf = attach(tmp_path, child, "leaf")
    result = apply(child, tmp_path, dict(document(), expected_child_revision=2, subtree_confirmation=1))
    receipt = next(r for r in result["receipts"] if r["kind"] == "subtree-relocate")
    assert receipt["result"]["old_location"] == str(leaf)
    assert receipt["result"]["new_location"] == str(parent / "subtasks/item/subtasks" / leaf.name)

def test_resume_preserves_source_on_payload_drift_after_event(mounts, monkeypatch):
    from phase2 import placement as p
    src, dst = mounts
    child = bootstrap(src, "item")
    assert (child / "runtime/INDEX.md").is_file()
    with monkeypatch.context() as patch:
        patch.setattr(p.ReceiptStore, "write", lambda *a: (_ for _ in ()).throw(OSError("receipt")))
        assert apply(child, src, relocation(), dst)["code"] == "RECOVERY_REQUIRED"
    (dst / "item/runtime/INDEX.md").unlink()
    before = files(src), files(dst)
    assert not recover(src, child, "relocate", "reparent-resume", dst)["ok"]
    assert (files(src), files(dst)) == before

def test_index_retry_respects_collection_lease(tmp_path):
    import subprocess
    import sys
    from phase2.runtime import _collection_write_lock
    from test_reparent_check import FRAMEWORK
    root = tmp_path / "tasks"
    root.mkdir()
    bootstrap(root, "item")
    cmd = [sys.executable, str(FRAMEWORK / "scripts/update-index.py"), "--tasks-dir", str(root)]
    with _collection_write_lock(root):
        before = files(root)
        busy = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        assert busy.returncode != 0 and files(root) == before
    subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=True)
    assert all((root / name).is_file() for name in ("README.md", "TASKS.md"))


@pytest.mark.parametrize("phase", ["publishing", "published", "verified", "committed"])
def test_split_journal_resume_and_replay(mounts, monkeypatch, phase):
    from phase2 import placement_journal as journal
    src, dst = mounts
    child = bootstrap(src, "item")
    advance = journal.advance
    def split(root, plan, step, **details):
        advance(root, plan, step, **details)
        if step == phase:
            raise SystemExit(92)
    with monkeypatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(journal, "advance", split)
        apply(child, src, relocation(), dst)
    result = recover(src, child, "relocate", "reparent-resume", dst)
    assert result["ok"], result
    snap = readback_runtime(dst / "item")
    assert not child.exists() and len(snap["events"]) == 2
    before = files(src), files(dst)
    assert apply(child, src, relocation(), dst)["receipts"] == result["receipts"]
    assert (files(src), files(dst)) == before


def test_post_commit_refresh_respects_existing_sync_lease(tmp_path):
    from scripts.task_write_lock import task_writer_lock
    root = tmp_path / "collection"
    root.mkdir()
    child = bootstrap(root, "item")
    target = bootstrap(root, "target")
    with task_writer_lock(root):
        result = apply(child, root, document())
        assert result["ok"] and result["stale_roots"] == [str(root)]
        assert not (root / "README.md").exists() and not (root / "TASKS.md").exists()
    assert readback_runtime(target / "subtasks/item")["state"]["revision"] == 2


def test_standalone_refresh_leaves_legacy_tree_free_of_lockfiles(tmp_path):
    import subprocess
    import sys
    from test_reparent_check import FRAMEWORK
    root = tmp_path / "legacy"
    root.mkdir()
    subprocess.run([sys.executable, str(FRAMEWORK / "scripts/update-index.py"), "--tasks-dir", str(root)],
                   capture_output=True, text=True, timeout=8, check=True)
    assert {p.name for p in root.iterdir()} == {"README.md", "TASKS.md"}
