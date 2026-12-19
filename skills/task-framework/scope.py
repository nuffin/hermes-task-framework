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

# Tool environments are interpreter or package-manager workspaces that a lane
# creates below ``runtime/`` while executing a step (virtual environments and
# ``node_modules``).  Their absolute interpreter links and nested links are
# tooling, not task evidence, so the environment directory and everything below
# it is out of canonical scope: not traversed, not digested, not
# symlink-checked, and not a task deliverable.  A directory below ``runtime/``
# is a tool environment when it is named in ``TOOL_ENVIRONMENT_DIR_NAMES`` or
# contains the regular marker file ``TOOL_ENVIRONMENT_MARKER_FILE``.  The same
# shape elsewhere (``input/``, ``output/``, beside the contract) stays in scope
# and keeps the fail-closed symlink refusal.
TOOL_ENVIRONMENT_PARENT_DIR = "runtime"
TOOL_ENVIRONMENT_MARKER_FILE = "pyvenv.cfg"
TOOL_ENVIRONMENT_DIR_NAMES = frozenset({"node_modules"})
# Framework-owned directories below ``runtime/`` never host the exemption, so a
# planted marker cannot hide state, briefs, evidence, or receipts from the
# manifest, INDEX, or readback checks.
RUNTIME_CONTROL_DIR_NAMES = frozenset({"state", "steps", "evidence", "receipts"})


def relative_parts(path: Path, root: Path) -> tuple[str, ...]:
    return path.relative_to(root).parts


def _relative_parts_or_none(path: Path, root: Path) -> tuple[str, ...] | None:
    try:
        return relative_parts(path, root)
    except ValueError:
        return None


def _last_index(parts: tuple[str, ...], value: str) -> int:
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == value:
            return index
    return -1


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


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def is_tool_environment_root(path: Path, root: Path) -> bool:
    """Return whether *path* is the top directory of a tool environment.

    The directory must sit below a ``runtime/`` component, outside every
    framework-owned runtime control directory, and either carry a
    ``TOOL_ENVIRONMENT_DIR_NAMES`` name or contain the marker file.  The marker
    is inspected with ``lstat`` semantics; a missing, dangling, or non-regular
    marker never grants the exemption.
    """
    parts = _relative_parts_or_none(path, root)
    if parts is None or len(parts) < 2:
        return False
    runtime_index = _last_index(parts[:-1], TOOL_ENVIRONMENT_PARENT_DIR)
    if runtime_index < 0:
        return False
    if RUNTIME_CONTROL_DIR_NAMES.intersection(parts[runtime_index + 1:]):
        return False
    if path.name in TOOL_ENVIRONMENT_DIR_NAMES:
        return True
    return _is_regular_file(path / TOOL_ENVIRONMENT_MARKER_FILE)


def is_tool_environment_path(path: Path, root: Path) -> bool:
    """Return whether *path* lies inside a tool environment below ``runtime/``."""
    parts = _relative_parts_or_none(path, root)
    if parts is None or TOOL_ENVIRONMENT_PARENT_DIR not in parts:
        return False
    current = root
    for part in parts:
        current = current / part
        if is_tool_environment_root(current, root):
            return True
    return False


def is_canonical_task_path(path: Path, root: Path) -> bool:
    """Return whether *path* belongs to the canonical task scope.

    External checkouts, Git metadata, and transient names are decided from the
    path components alone.  Tool environments additionally require the marker
    file to exist on disk, because an old INDEX may still list files below an
    environment that was created after the index was written; those entries are
    out of scope rather than drift.
    """
    return (
        not is_external_checkout_path(path, root)
        and not is_git_metadata_path(path, root)
        and not is_transient_path(path, root)
        and not is_tool_environment_path(path, root)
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
    Tool environments below ``runtime/`` are pruned the same way, so their
    interpreter links are never yielded as canonical symlinks.
    """
    raw_root = _reject_symlinked_root_components(root)
    root = raw_root.resolve(strict=True)
    scoped: list[Path] = []
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(
            name for name in dirnames
            if not _is_pruned_directory_name(name)
            and not is_tool_environment_root(Path(current) / name, root)
        )
        entries = [Path(current) / name for name in (*dirnames, *sorted(filenames))]
        scoped.extend(path for path in entries if is_canonical_task_path(path, root))
    yield from sorted(scoped)


__all__ = [
    "EXTERNAL_CHECKOUT_DIRS", "GIT_METADATA_DIR", "TRANSIENT_DIRECTORY_NAMES",
    "TRANSIENT_FILE_SUFFIXES", "TOOL_ENVIRONMENT_PARENT_DIR",
    "TOOL_ENVIRONMENT_MARKER_FILE", "TOOL_ENVIRONMENT_DIR_NAMES",
    "RUNTIME_CONTROL_DIR_NAMES", "is_external_checkout_path", "is_git_metadata_path",
    "is_transient_path", "is_tool_environment_root", "is_tool_environment_path",
    "is_canonical_task_path", "iter_scoped_paths",
]
