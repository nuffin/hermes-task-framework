from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.runtime import (  # noqa: E402
    _index_value,
    _read_contract,
    _validate_index_projection,
    bootstrap_task,
    readback_runtime,
)
from phase2.validator import canonicalize  # noqa: E402
from scope import (  # noqa: E402
    RUNTIME_CONTROL_DIR_NAMES,
    is_canonical_task_path,
    is_tool_environment_path,
    is_tool_environment_root,
    iter_scoped_paths,
)
from symlink_policy import SCOPE_OUTSIDE, audit_task, list_task_links  # noqa: E402


def scoped_paths(root: Path) -> dict:
    """Links and scopes from the explicit whole-tree listing, keyed by path."""
    return {entry["path"]: entry["scope"] for entry in list_task_links(root)}


def rejected_paths(root: Path) -> set[str]:
    return {entry["path"] for entry in audit_task(root)["rejected"]}


def scoped_names(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in iter_scoped_paths(root)}


def make_tool_env(env: Path) -> Path:
    """Create a virtual-environment shaped directory with absolute interpreter links."""
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (env / "bin" / "python").symlink_to("/usr/bin/python3")
    (env / "lib64").symlink_to("lib", target_is_directory=True)
    (env / "lib").mkdir()
    (env / "lib" / "site.py").write_text("SITE = True\n", encoding="utf-8")
    return env


def bootstrapped(tmp_path: Path, task_id: str = "tool-env-task") -> Path:
    root = tmp_path / "task"
    bootstrap_task(root, task_id=task_id)
    return root


def link_to_outside(root: Path, relative: str, outside: Path) -> Path:
    link = root / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    return link


@pytest.mark.parametrize("relative", [
    "runtime/uv-env",
    "runtime/scratch/review/src-head/pack-env",
    "subtasks/child/runtime/venv-pr61",
    "subtasks/child/runtime/pr-checkout/node_modules",
])
def test_runtime_tool_environments_are_out_of_scope_and_do_not_block_readback(tmp_path: Path, relative: str):
    root = bootstrapped(tmp_path)
    env = make_tool_env(root / relative)

    names = scoped_names(root)

    assert not any(name == relative or name.startswith(relative + "/") for name in names)
    assert is_tool_environment_root(env, root)
    assert is_tool_environment_path(env / "bin" / "python", root)
    assert not is_canonical_task_path(env / "bin" / "python", root)
    assert is_canonical_task_path(root / "runtime" / "state" / "events.jsonl", root)
    # The interpreter links are tooling, not a path escape: the read lease and
    # readback must succeed exactly as they do for a task without a tool env.
    readback_runtime(root)


@pytest.mark.parametrize("relative", [
    "input/absolute-link",
    "output/output-link",
    "contract-side-link",
    "runtime/receipts/receipt-link",
    "runtime/scratch/plain-link",
    "runtime/venv-pr61/bin/python",
    "runtime/state/env-link",
])
def test_links_outside_tool_environments_remain_visible_are_listed_and_audited(tmp_path: Path, relative: str):
    # No exemption: the link stays in scope.  It does not block readback, and
    # readback (which never touched it) reports no link; the whole-tree listing
    # names it as outside and the audit rejects it.
    root = bootstrapped(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    link_to_outside(root, relative, outside)

    assert relative in scoped_names(root)
    assert not is_tool_environment_path(root / relative, root)
    snapshot = readback_runtime(root)
    assert relative not in snapshot["files"]
    assert snapshot["symlinks"] == [] and snapshot["symlink_question"] is None
    assert scoped_paths(root) == {relative: SCOPE_OUTSIDE}
    assert rejected_paths(root) == {relative}


@pytest.mark.parametrize("relative", [
    "output/pack-env",
    "tools/pack-env",
    "input/pack-env",
    # ``subtasks/<child>/...`` is not a case here any more: the root-level
    # ``subtasks`` tree is pruned as a whole (see
    # test_scan_scope_and_source_rebaseline.py), not exempted as an environment.
])
def test_tool_environments_outside_runtime_gain_no_exemption_and_are_audited(tmp_path: Path, relative: str):
    root = bootstrapped(tmp_path)
    env = make_tool_env(root / relative)

    assert not is_tool_environment_root(env, root)
    assert relative + "/bin/python" in scoped_names(root)
    links = {entry["path"] for entry in list_task_links(root)}
    assert {relative + "/bin/python", relative + "/lib64"} <= links
    # The absolute interpreter link is rejected by the audit; the relative
    # contained lib64 alias is allowed, exactly as for any other link.
    assert relative + "/bin/python" in rejected_paths(root)
    assert relative + "/lib64" not in rejected_paths(root)


@pytest.mark.parametrize("control", sorted(RUNTIME_CONTROL_DIR_NAMES))
def test_runtime_control_directories_cannot_host_a_tool_environment_exemption(tmp_path: Path, control: str):
    root = bootstrapped(tmp_path)
    planted = make_tool_env(root / "runtime" / control / "planted-env")

    assert not is_tool_environment_root(planted, root)
    link = f"runtime/{control}/planted-env/bin/python"
    assert link in scoped_names(root)
    assert link in {entry["path"] for entry in list_task_links(root)}
    assert link in rejected_paths(root)


def test_planted_marker_directly_inside_a_runtime_control_directory_is_not_an_exemption(tmp_path: Path):
    root = bootstrapped(tmp_path)
    (root / "runtime" / "state" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

    assert not is_tool_environment_root(root / "runtime" / "state", root)
    assert is_canonical_task_path(root / "runtime" / "state" / "events.jsonl", root)
    # The marker itself stays a canonical in-scope file; nothing below state/ is hidden.
    assert "runtime/state/pyvenv.cfg" in scoped_names(root)
    assert "runtime/state/events.jsonl" in scoped_names(root)


def test_symlinked_tool_environment_directory_stays_in_scope_like_other_directory_links(tmp_path: Path):
    root = bootstrapped(tmp_path)
    external_env = make_tool_env(tmp_path / "external-env")
    (root / "runtime" / "shared-venv").symlink_to(external_env, target_is_directory=True)

    # A symlink is not a directory: the marker behind the link is never read,
    # so the link stays in the manifest, is listed as outside, and is audited;
    # readback, which never touches it, reports no link.
    assert "runtime/shared-venv" in scoped_names(root)
    assert not is_tool_environment_root(root / "runtime" / "shared-venv", root)
    assert not is_tool_environment_path(root / "runtime" / "shared-venv" / "bin" / "python", root)
    assert is_canonical_task_path(root / "runtime" / "shared-venv", root)
    assert readback_runtime(root)["symlinks"] == []
    assert scoped_paths(root) == {"runtime/shared-venv": SCOPE_OUTSIDE}
    assert rejected_paths(root) == {"runtime/shared-venv"}

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "file.txt").write_text("plain\n", encoding="utf-8")
    (root / "runtime" / "checkout-link").symlink_to(plain, target_is_directory=True)
    assert "runtime/checkout-link" in scoped_names(root)
    assert set(scoped_paths(root)) == {"runtime/shared-venv", "runtime/checkout-link"}


def test_symlink_to_another_tasks_tool_environment_stays_in_scope_and_is_audited(tmp_path: Path):
    root = bootstrapped(tmp_path)
    other_env = make_tool_env(tmp_path / "other-task" / "runtime" / "venv-pr61")
    link = link_to_outside(root, "runtime/scratch/other-venv", other_env)

    assert "runtime/scratch/other-venv" in scoped_names(root)
    assert not is_tool_environment_root(link, root)
    assert not is_tool_environment_path(link / "bin" / "python", root)
    assert readback_runtime(root)["symlinks"] == []
    assert scoped_paths(root) == {"runtime/scratch/other-venv": SCOPE_OUTSIDE}
    assert rejected_paths(root) == {"runtime/scratch/other-venv"}


@pytest.mark.parametrize("control", sorted(RUNTIME_CONTROL_DIR_NAMES))
def test_nested_runtime_component_inside_a_control_directory_grants_no_exemption(tmp_path: Path, control: str):
    root = bootstrapped(tmp_path)
    planted = make_tool_env(root / "runtime" / control / "x" / "runtime" / "env")

    assert not is_tool_environment_root(planted, root)
    assert not is_tool_environment_path(planted / "bin" / "python", root)
    assert "runtime/" + control + "/x/runtime/env/bin/python" in scoped_names(root)
    link = "runtime/" + control + "/x/runtime/env/bin/python"
    assert link in {entry["path"] for entry in list_task_links(root)}
    assert link in rejected_paths(root)


def test_dotdot_component_never_grants_a_tool_environment_exemption(tmp_path: Path):
    root = bootstrapped(tmp_path)
    (root / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    probe = root / "runtime" / ".." / "output" / "x.txt"

    assert not is_tool_environment_root(root / "runtime" / "..", root)
    assert not is_tool_environment_path(probe, root)
    assert is_canonical_task_path(probe, root)


def test_stale_index_entries_inside_tool_environments_are_out_of_scope_not_drift(tmp_path: Path):
    root = bootstrapped(tmp_path)
    make_tool_env(root / "runtime" / "uv-env")
    contract = _read_contract(root)
    index = _index_value(root, contract)
    stale = "runtime/uv-env/lib/site.py"

    assert stale not in index["entries"]
    index["entries"].append(stale)
    index["digests"][stale] = "0" * 64
    (root / "INDEX").write_text(canonicalize(index) + "\n", encoding="utf-8")

    _validate_index_projection(root, contract)


def test_contained_relative_input_alias_is_still_allowed(tmp_path: Path):
    root = bootstrapped(tmp_path)
    (root / "input").mkdir(exist_ok=True)
    (root / "input" / "alias.txt").symlink_to("../TASK.md")

    assert "input/alias.txt" in scoped_names(root)
    readback_runtime(root)
