"""Explicit canonical task-tree scope rules."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterable, NoReturn

EXTERNAL_CHECKOUT_DIRS = frozenset({"worktrees", "repos", "repositories"})
GIT_METADATA_DIR = ".git"

# These names are development/runtime workspace material, not task evidence.
# Keep this policy here so every canonical-scope consumer has the same boundary.
TRANSIENT_DIRECTORY_NAMES = frozenset({
    "tmp", "cache", ".cache", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "dist", "build", "coverage", ".venv", "venv",
})
TRANSIENT_FILE_SUFFIXES = frozenset({".pyc", ".pyo", ".pyd", ".swp"})


def relative_parts(path: Path, root: Path) -> tuple[str, ...]:
    return path.relative_to(root).parts


def is_external_checkout_path(path: Path, root: Path) -> bool:
    return bool(EXTERNAL_CHECKOUT_DIRS.intersection(relative_parts(path, root)))


def is_git_metadata_path(path: Path, root: Path) -> bool:
    return GIT_METADATA_DIR in relative_parts(path, root)


def is_transient_path(path: Path, root: Path) -> bool:
    parts = relative_parts(path, root)
    return bool(
        TRANSIENT_DIRECTORY_NAMES.intersection(parts)
        or path.name.endswith(tuple(TRANSIENT_FILE_SUFFIXES))
    )


def is_canonical_task_path(path: Path, root: Path) -> bool:
    return (
        not is_external_checkout_path(path, root)
        and not is_git_metadata_path(path, root)
        and not is_transient_path(path, root)
    )


def _is_pruned_directory_name(name: str) -> bool:
    return (
        name == GIT_METADATA_DIR
        or name in EXTERNAL_CHECKOUT_DIRS
        or name in TRANSIENT_DIRECTORY_NAMES
        or name.endswith(tuple(TRANSIENT_FILE_SUFFIXES))
    )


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
    """Yield canonical entries without traversing development workspaces.

    ``Path.rglob`` does not provide a prune hook and can expose entries below
    package-manager workspaces before scope validation sees them.  ``os.walk``
    with ``followlinks=False`` lets us prune those directories top-down while
    still yielding a symlink located in a canonical directory.  Canonical
    symlinks therefore remain visible to the fail-closed integrity checks.
    """
    raw_root = _reject_symlinked_root_components(root)
    root = raw_root.resolve(strict=True)
    scoped: list[Path] = []
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if not _is_pruned_directory_name(name))
        entries = [Path(current) / name for name in (*dirnames, *sorted(filenames))]
        scoped.extend(path for path in entries if is_canonical_task_path(path, root))
    yield from sorted(scoped)


__all__ = [
    "EXTERNAL_CHECKOUT_DIRS", "GIT_METADATA_DIR", "TRANSIENT_DIRECTORY_NAMES",
    "TRANSIENT_FILE_SUFFIXES", "is_external_checkout_path", "is_git_metadata_path",
    "is_transient_path", "is_canonical_task_path", "iter_scoped_paths",
]
