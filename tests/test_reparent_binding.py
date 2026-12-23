"""D2.1: bind only to observed task facts; do not publish an isolated contract."""
import json
import subprocess
import sys

import pytest

from test_reparent_check import attach, bootstrap, document, files, query
from phase2 import reparent
from phase2.mutation import MutationRejected
from phase2.runtime import readback_runtime
from phase2.validator import content_digest, validate_document

FIELDS = {"parent_task_id", "parent_root_relpath", "parent_link_id", "parent_epoch", "parent_revision", "depth"}


def held_by_another_process(root):
    probe = """import fcntl,sys
with open(sys.argv[1], 'r') as lock:
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(9)
"""
    proc = subprocess.run([sys.executable, "-c", probe, str(root / ".task-framework-runtime.lock")],
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode in (0, 9), proc.stderr
    return proc.returncode == 9


@pytest.mark.parametrize("operation", ["child-adopt", "child-move", "child-promote", "task-relocate"])
@pytest.mark.parametrize("same_root", [False, True])
def test_candidate_from_locked_facts(tmp_path, operation, same_root):
    src = tmp_path / "source"
    dst = src if same_root else tmp_path / "destination"
    src.mkdir()
    dst.mkdir(exist_ok=True)
    nested = operation in {"child-move", "child-promote"}
    item = attach(src, bootstrap(src, "previous")) if nested else bootstrap(src, "item")
    target = bootstrap(dst, "target")
    doc = document(operation)
    if operation == "task-relocate":
        doc = {k: v for k, v in doc.items() if "parent" not in k}
        if same_root:
            with pytest.raises(MutationRejected, match="distinct"):
                with reparent._locked_binding(item, src, doc, target_authorized_root=dst):
                    pytest.fail("same-root relocation is not a move")
            return
    original = readback_runtime(item)["contract"]
    before = files(tmp_path)
    preview = query(item, src, doc, target_authorized_root=dst)
    assert preview["ok"]
    # A caller's copy of the read-only result cannot control the write path.
    preview["binding_preview"]["parent_task_id"] = "forged"
    with reparent._locked_binding(item, src, doc, target_authorized_root=dst) as prepared:
        assert held_by_another_process(src) and held_by_another_process(dst)
        candidate = prepared["contract"]
        assert validate_document("task-contract", candidate) == candidate
        assert {k: v for k, v in candidate.items() if k not in FIELDS} == {
            k: v for k, v in original.items() if k not in FIELDS}
        actual = {k: candidate[k] for k in FIELDS if k in candidate}
        if operation in {"child-adopt", "child-move"}:
            state = readback_runtime(target)["state"]
            expected_id = "child-link-" + content_digest({"operation": operation,
                "request_id": doc["request_id"], "parent_task_id": "target", "child_task_id": "item"})[:24]
            assert actual == dict(parent_task_id="target", parent_root_relpath="target",
                                  parent_link_id=expected_id, parent_epoch=state["epoch"],
                                  parent_revision=state["revision"], depth=1)
            assert actual["parent_link_id"] != original.get("parent_link_id")
        else:
            assert not actual
        assert prepared["report"]["binding_preview"] == actual
    assert not held_by_another_process(src) and not held_by_another_process(dst)
    assert files(tmp_path) == before


def test_nested_target_uses_real_relative_path_and_contract_identity(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    parent = attach(root, bootstrap(root, "folder"), "nested")
    doc = document(target="nested")
    with reparent._locked_binding(child, root, json.dumps(doc), target_parent=parent) as prepared:
        candidate = prepared["contract"]
        assert candidate["depth"] == 2
        assert candidate["parent_task_id"] == "nested"
        assert candidate["parent_root_relpath"] == parent.relative_to(root).as_posix()
    with reparent._locked_binding(child, root, doc) as repeated:
        assert repeated["contract"] == candidate


def test_supplied_binding_or_contract_is_never_accepted(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    item = bootstrap(root, "item")
    bootstrap(root, "target")
    before = files(tmp_path)
    for key in FIELDS | {"binding_preview", "contract", "new_binding", "old_binding"}:
        bad = dict(document(), **{key: 1 if key in {"parent_revision", "parent_epoch", "depth"} else "target"})
        assert query(item, root, bad)["code"] == "SCHEMA_INVALID"
        with pytest.raises(MutationRejected) as exc:
            with reparent._locked_binding(item, root, bad):
                pytest.fail("forged binding reached transaction")
        assert exc.value.code == "SCHEMA_INVALID"
    assert files(tmp_path) == before


def test_existing_parent_revision_and_cli_match_locked_contract(tmp_path):
    from test_reparent_check import FRAMEWORK
    root = tmp_path / "tasks"
    root.mkdir()
    item = bootstrap(root, "item")
    parent = bootstrap(root, "target")
    attach(root, parent, "another-item")
    doc = dict(document(), expected_target_parent_revision=2)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(doc))
    result = subprocess.run([sys.executable, "-m", "phase3.cli", "--root", str(item),
                             "--authorized-root", str(root), "reparent-check", str(path)],
                            cwd=FRAMEWORK, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout
    preview = json.loads(result.stdout)["binding_preview"]
    assert preview["parent_revision"] == 2
    with reparent._locked_binding(item, root, doc) as prepared:
        assert {key: prepared["contract"][key] for key in FIELDS} == preview
        prepared["report"]["binding_preview"]["parent_revision"] = 99
        assert prepared["contract"]["parent_revision"] == 2


def test_lease_failure_releases_first_root(tmp_path):
    from phase2.runtime import RuntimeIntegrityError, file_read_lock
    source = tmp_path / "a"
    target = tmp_path / "z"
    source.mkdir()
    target.mkdir()
    child = bootstrap(source, "item")
    parent = bootstrap(target, "target")
    with file_read_lock(parent):
        with pytest.raises(RuntimeIntegrityError, match="upgrade"):
            with reparent._locked_binding(child, source, document(), target_authorized_root=target):
                pytest.fail("upgrade should not enter writer section")
        assert not held_by_another_process(source)


def test_change_between_preflight_and_writer_lease_is_refused(tmp_path, monkeypatch):
    from contextlib import contextmanager
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    parent = bootstrap(root, "target")
    before = files(child)
    real = reparent._collection_write_lock
    changed = []

    @contextmanager
    def concurrent_change(collection):
        if not changed:
            attach(root, parent, "competing")
            changed.append(files(parent))
        with real(collection):
            yield

    monkeypatch.setattr(reparent, "_collection_write_lock", concurrent_change)
    with pytest.raises(MutationRejected) as exc:
        with reparent._locked_binding(child, root, document()):
            pytest.fail("stale parent accepted")
    assert exc.value.code == "CAS_CONFLICT"
    assert changed == [files(parent)] and files(child) == before
    assert not held_by_another_process(root)
