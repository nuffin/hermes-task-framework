"""Recursive discovery must not expand the search into arbitrary task files."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_child_create_integration import ACTOR, child_dir, contract, request
from phase2.mutation import MutationService

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/task-framework/scripts"
sys.path.insert(0, str(SCRIPTS))
import manage_task
import task_ref


@pytest.fixture
def tree(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    for module in (manage_task, task_ref):
        monkeypatch.setattr(module, "TASKS_ROOT", str(tmp_path))
    root = tmp_path / "20261221-000001.root-aaa111"
    MutationService(root, authorized_root=tmp_path).bootstrap(contract("root-aaa111"), actor=ACTOR)
    current = root
    parent = "root-aaa111"
    for depth in (1, 2, 3):
        child = f"node-{depth}"
        confirmation = None if depth == 1 else {
            "schema": "child-depth-confirmation", "version": "v1", "confirmed": True,
            "kind": "explicit-current-confirmation", "parent_task_id": parent,
            "parent_epoch": 0, "parent_revision": 1, "confirmed_depth": depth,
            "confirmation_id": f"confirm-{depth}", "authorized_input_id": f"input-{depth}",
        }
        service = MutationService(current, authorized_root=tmp_path,
                                  authorization_verifier=lambda value: value == confirmation)
        result = service.child_create(request(parent, child, 1, confirmation=confirmation), actor=ACTOR)
        assert result["binding"]["binding_verified"]
        current = child_dir(current)
        parent = child
    return current


def test_real_deep_task_discovery(tree):
    key = tree.name[-6:]
    assert manage_task._find_task_dir_by_hash(key) == str(tree)
    # A task whose slug happens to contain the key must not shadow the hash.
    decoy = Path(manage_task.TASKS_ROOT) / ("20261221-000002.decoy-" + key + "-fff999")
    MutationService(decoy, authorized_root=decoy.parent).bootstrap(contract("decoy"), actor=ACTOR)
    assert Path(task_ref.resolve_ref("ref:" + key)) == tree
    for identifier in (key, "node-3"):
        result = subprocess.run([sys.executable, str(SCRIPTS / "task_api.py"), "describe", identifier],
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        view = json.loads(result.stdout)
        assert view["path"] == str(tree) and view["parent"]["path"] == str(tree.parent.parent)
        assert view["parent"]["hash"] == tree.parent.parent.name[-6:]
    result = subprocess.run([sys.executable, str(SCRIPTS / "manage_task.py"), "view", key],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "node-3" in result.stdout


def legacy(path, key, dependencies=()):
    directory = path / ("20261221-000000.task-" + key)
    directory.mkdir(parents=True)
    (directory / ".hermes-task.json").write_text(json.dumps({
        "hash": key, "dependencies": list(dependencies), "outputs": {"data": "output/data"}}))
    return directory


def test_dependencies_follow_actual_path_not_global_visited(tmp_path, monkeypatch):
    monkeypatch.setattr(task_ref, "TASKS_ROOT", str(tmp_path))
    a = legacy(tmp_path, "aaa111")
    b = legacy(a / "subtasks", "bbb222", ["ddd444"])
    legacy(tmp_path, "ccc333", ["ddd444"])
    d = legacy(b / "subtasks", "ddd444")
    graph = {"hash": "aaa111", "dependencies": ["bbb222", "ccc333"]}
    assert task_ref.check_cycles(graph)
    (d / ".hermes-task.json").write_text(json.dumps({"hash": "ddd444", "dependencies": ["aaa111"]}))
    with pytest.raises(ValueError, match="Cycle detected"):
        task_ref.check_cycles(graph)


def test_reference_lookup_obeys_boundaries(tmp_path, monkeypatch):
    root = tmp_path / "tasks"
    monkeypatch.setattr(task_ref, "TASKS_ROOT", str(root))
    a = legacy(root, "aaa111")
    b = legacy(a / "subtasks", "bbb222")
    c = legacy(b / "subtasks", "ccc333")
    assert task_ref.resolve_ref("ref:ccc333/data") == str(c / "output/data")
    legacy(a / "output", "ddd444")
    outside = legacy(tmp_path / "external", "eee555")
    (c / "subtasks").symlink_to(outside.parent, target_is_directory=True)
    (a / "subtasks" / outside.name).symlink_to(outside, target_is_directory=True)
    for key in ("ddd444", "eee555", "*", "", "ccc"):
        with pytest.raises((FileNotFoundError, ValueError)):
            task_ref.resolve_ref("ref:" + key)
    (c / "output").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes"):
        task_ref.resolve_ref("ref:ccc333/data")
    legacy(a / "subtasks", "ccc333")
    with pytest.raises(ValueError, match="ambiguous"):
        task_ref.resolve_ref("ref:ccc333")


def test_metadata_and_hash_never_resolve_an_alias(tmp_path, monkeypatch):
    monkeypatch.setattr(task_ref, "TASKS_ROOT", str(tmp_path))
    task = legacy(tmp_path, "aaabbb")
    metadata = task / ".hermes-task.json"
    metadata.write_text(json.dumps({"hash": "cccccc"}))
    with pytest.raises(ValueError, match="mismatch"):
        task_ref.resolve_ref("ref:aaabbb")
    other = legacy(tmp_path, "cccccc")
    metadata.unlink()
    metadata.symlink_to(other / metadata.name)
    with pytest.raises(FileNotFoundError):
        task_ref.resolve_ref("ref:aaabbb")


def test_shared_dependency_is_not_a_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(task_ref, "TASKS_ROOT", str(tmp_path))
    legacy(tmp_path, "bbb222", ["ddd444"])
    legacy(tmp_path, "ccc333", ["ddd444"])
    legacy(tmp_path, "ddd444")
    assert task_ref.check_cycles({"hash": "aaa111", "dependencies": ["bbb222", "ccc333"]})
