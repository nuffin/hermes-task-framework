from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService, _refresh_index
from phase2.runtime import readback_runtime


ACTOR = {"session_id": "session", "dispatch_id": "dispatch"}


def contract(task_id: str) -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": task_id, "description": task_id, "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "execution_profile": "fast", "review_rounds": 0, "final_review": True,
        "steps": [], "metadata": {},
    }


def request(parent: str, child: str, revision: int, *, request_id: str | None = None) -> dict:
    return {
        "schema": "child-create-request", "version": "v1",
        "request_id": request_id or f"request-{child}",
        "parent_task_id": parent, "expected_parent_epoch": 0,
        "expected_parent_revision": revision, "child_contract": contract(child),
        "child_step_briefs": [],
    }


def test_refresh_index_excludes_lock_files_and_readback_passes(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    (root / "desk").mkdir()
    (root / "desk" / "x.lock").write_bytes(b"held\n")
    (root / "desk" / "y.txt").write_bytes(b"fact\n")

    _refresh_index(root)

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    assert "desk/y.txt" in index["entries"]
    assert "desk/x.lock" not in index["entries"]
    # The committed manifest is exactly what the readback side expects, so the
    # very next readback -- the step that used to fail on lock entries -- passes.
    readback_runtime(root)


def test_refresh_index_manifest_matches_runtime_generator(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    (root / "desk").mkdir()
    (root / "desk" / "ledger.lock").write_bytes(b"")
    (root / "runtime" / "scratch").mkdir(parents=True)
    (root / "runtime" / "scratch" / "uv.lock").write_bytes(b"dependency lock\n")

    from phase2.runtime import _index_value

    _refresh_index(root)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    expected = _index_value(root, service.validate()["contract"])
    assert index == expected


def test_child_create_commit_survives_transient_lock_files(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    (root / "desk").mkdir()
    (root / "desk" / "queue.lock").write_bytes(b"")

    result = service.child_create(request("parent", "child", 1), actor=ACTOR)

    # The commit's own readback (the production failure site) sees no stale
    # lock entries in INDEX and the guarded create completes without leaving
    # recovery state behind.
    assert result["event"]["event_type"] == "CHILD_CREATED"
    assert not (root / ".child-create-journal.json").exists()
    assert not (root / "needs_recovery.json").exists()
    readback_runtime(root)
