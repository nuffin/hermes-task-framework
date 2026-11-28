"""Explicit canonical task-tree scope rules."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

EXTERNAL_CHECKOUT_DIRS = frozenset({"worktrees", "repos", "repositories"})
GIT_METADATA_DIR = ".git"


def relative_parts(path: Path, root: Path) -> tuple[str, ...]:
    return path.relative_to(root).parts


def is_external_checkout_path(path: Path, root: Path) -> bool:
    return bool(EXTERNAL_CHECKOUT_DIRS.intersection(relative_parts(path, root)))


def is_git_metadata_path(path: Path, root: Path) -> bool:
    return GIT_METADATA_DIR in relative_parts(path, root)


def is_canonical_task_path(path: Path, root: Path) -> bool:
    return not is_external_checkout_path(path, root) and not is_git_metadata_path(path, root)


def iter_scoped_paths(root: Path) -> Iterable[Path]:
    root = root.resolve(strict=True)
    for path in sorted(root.rglob("*")):
        if is_canonical_task_path(path, root):
            yield path


__all__ = [
    "EXTERNAL_CHECKOUT_DIRS", "GIT_METADATA_DIR", "is_external_checkout_path",
    "is_git_metadata_path", "is_canonical_task_path", "iter_scoped_paths",
]
