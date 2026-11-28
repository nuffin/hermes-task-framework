"""Explicit canonical task-tree scope rules."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterable, NoReturn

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


def _raise_path_security(message: str) -> NoReturn:
    # Import lazily because phase2.runtime imports this module's traversal API.
    from phase2.runtime import PathSecurityError

    raise PathSecurityError(message)


def _reject_symlinked_root_components(root: Path) -> Path:
    """Reject root aliases using raw component metadata before resolution."""
    raw = root.expanduser()
    absolute = raw if raw.is_absolute() else Path.cwd() / raw
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        if component in {"", "."}:
            continue
        if component == "..":
            current = current.parent
            continue
        current /= component
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            continue
        except OSError:
            _raise_path_security(f"unable to inspect scoped root component: {current}")
        if stat.S_ISLNK(mode):
            _raise_path_security(f"symlink scoped root component refused: {root}")
    return absolute


def iter_scoped_paths(root: Path) -> Iterable[Path]:
    """Yield task-scope entries without following links or entering boundaries.

    ``Path.rglob`` enumerates before callers can prune a directory and its
    ``is_file``/``is_dir`` helpers follow symlinks.  Use ``scandir`` so the
    boundary decision is made from the directory entry itself, and yield a
    symlink as an opaque entry without ever descending through it.  Callers
    that consume file bytes must reject such entries before asking for file
    metadata or opening them.
    """
    raw_root = _reject_symlinked_root_components(root)
    root = raw_root.resolve(strict=True)
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(Path(entry.path) for entry in os.scandir(current)
                             if entry.name not in {GIT_METADATA_DIR, *EXTERNAL_CHECKOUT_DIRS})
        except OSError:
            raise
        for path in entries:
            if path.is_symlink():
                yield path
                continue
            if path.is_dir():
                if is_canonical_task_path(path, root):
                    yield path
                    stack.append(path)
                continue
            if is_canonical_task_path(path, root):
                yield path


__all__ = [
    "EXTERNAL_CHECKOUT_DIRS", "GIT_METADATA_DIR", "is_external_checkout_path",
    "is_git_metadata_path", "is_canonical_task_path", "iter_scoped_paths",
]
