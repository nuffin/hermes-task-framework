from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

import scope as scope_module
from phase2.runtime import PathSecurityError
from scope import iter_scoped_paths


@pytest.mark.parametrize("alias_kind", ["root", "parent"])
def test_iter_scoped_paths_rejects_symlink_root_before_enumeration_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias_kind: str
):
    real_root = tmp_path / "real-parent" / "task"
    real_root.mkdir(parents=True)
    outside = real_root / "outside-visible.txt"
    outside.write_text("must not be read through an alias\n", encoding="utf-8")

    if alias_kind == "root":
        scoped_root = tmp_path / "root-alias"
        scoped_root.symlink_to(real_root, target_is_directory=True)
    else:
        parent_alias = tmp_path / "parent-alias"
        parent_alias.symlink_to(real_root.parent, target_is_directory=True)
        scoped_root = parent_alias / "task"

    before_entries = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))
    before_bytes = outside.read_bytes()

    def fail_if_enumerated(*args: object, **kwargs: object) -> None:
        raise AssertionError("scoped traversal reached the aliased root")

    with monkeypatch.context() as isolated:
        isolated.setattr(scope_module.os, "scandir", fail_if_enumerated)
        with pytest.raises(PathSecurityError, match="symlink scoped root component refused"):
            list(iter_scoped_paths(scoped_root))

    assert outside.read_bytes() == before_bytes
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before_entries
    assert not (tmp_path / "ordinary-write").exists()
