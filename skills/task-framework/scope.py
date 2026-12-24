"""Explicit canonical task-tree scope rules."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Iterable, Iterator, NoReturn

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
# shape elsewhere (``input/``, ``output/``, beside the contract) stays in scope:
# its links are refused only as write targets and are listed by the explicit
# ``symlink-check`` audit.
TOOL_ENVIRONMENT_PARENT_DIR = "runtime"
TOOL_ENVIRONMENT_MARKER_FILE = "pyvenv.cfg"
TOOL_ENVIRONMENT_DIR_NAMES = frozenset({"node_modules"})
# Framework-owned directories below ``runtime/`` never host the exemption, so a
# planted marker cannot hide state, briefs, evidence, or receipts from the
# manifest, INDEX, or readback checks.
RUNTIME_CONTROL_DIR_NAMES = frozenset({"state", "steps", "evidence", "receipts"})

# ``subtasks/`` directly below the task root holds child tasks.  Every child is
# its own task root with its own traversal, manifest, INDEX, snapshot, and link
# audit, so the parent's canonical scope stops at that one directory: it is not
# traversed, read, digested, snapshotted, or symlink-checked from the parent.
# Only the root-level real directory of this name is pruned; a link of that
# name is the parent's own entry and stays in scope for the link audit (it is
# never followed).  The same name at a deeper level is an ordinary directory
# and stays in scope.  The INDEX result is unchanged because INDEX already
# listed no path with a ``subtasks`` component.
ROOT_PRUNED_DIR_NAMES = frozenset({"subtasks"})

# A task may declare directories directly below its ``runtime/`` as process
# workspaces that take no part in the parent's traversal, digests, or
# snapshots (checkout copies, drafts, scratch trees that are not tool
# environments).  The declaration is the regular file
# ``runtime/scan-exclusions.json``:
# ``{"schema": "task-scan-exclusions", "version": "v1", "runtime_dirs": ["name", ...]}``.
# Absent file means nothing is excluded and behaviour is unchanged.  A declared
# directory is not protected: nothing below it is indexed, snapshotted,
# repaired, or audited, so evidence must never live there.
SCAN_EXCLUSIONS_PARENT_DIR = "runtime"
SCAN_EXCLUSIONS_FILE = "scan-exclusions.json"
SCAN_EXCLUSIONS_SCHEMA = "task-scan-exclusions"

# Files that change on their own (a queue heartbeat, a ledger a long-running
# writer rewrites every few seconds) stay in scope and leave only the INDEX.  A
# task declares them in the regular file ``runtime/volatile-paths.json``:
# ``{"schema": "task-volatile-paths", "version": "v1", "paths": ["glob", ...]}``.
# The declaration lives below ``runtime/`` rather than in the contract because
# the contract is a canonical source pinned by
# ``runtime/state/source-manifest.json``: a contract edited after bootstrap is
# source drift no guarded command re-records, while this file is an ordinary
# INDEX-covered declaration whose change the guarded ``reindex-apply`` repairs
# (the same shape as ``runtime/scan-exclusions.json``).  Absent file means no
# declaration and behaviour is unchanged.
VOLATILE_PATHS_PARENT_DIR = "runtime"
VOLATILE_PATHS_FILE = "volatile-paths.json"
VOLATILE_PATHS_SCHEMA = "task-volatile-paths"
VOLATILE_PATHS_KEY = "paths"


def relative_parts(path: Path, root: Path) -> tuple[str, ...]:
    return path.relative_to(root).parts


def _relative_parts_or_none(path: Path, root: Path) -> tuple[str, ...] | None:
    try:
        return relative_parts(path, root)
    except ValueError:
        return None


def _first_index(parts: tuple[str, ...], value: str) -> int:
    for index, part in enumerate(parts):
        if part == value:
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
        or _volatile_runtime_entry(parts, root)
        or path.name.endswith(tuple(TRANSIENT_FILE_SUFFIXES))
    )


def _volatile_runtime_entry(parts: tuple[str, ...], root: Path) -> bool:
    """Exclude volatile bytes, not symlinks that the explicit audit must see."""
    if ".." in parts or not (parts[:2] == ("runtime", "scratch") or (
            len(parts) == 4 and parts[:2] == ("runtime", "lanes") and parts[3] == "lane.log")):
        return False
    entry = root
    for part in parts:
        entry /= part
        try:
            if stat.S_ISLNK(os.lstat(entry).st_mode):
                return False
        except FileNotFoundError:
            return True  # an obsolete INDEX entry for removed volatile material
    return True


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _is_real_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def is_tool_environment_root(path: Path, root: Path) -> bool:
    """Return whether *path* is the top directory of a tool environment.

    *path* must be a real directory below the first ``runtime/`` component of
    its relative path, with no framework-owned runtime control directory name
    anywhere after that component, and either carry a
    ``TOOL_ENVIRONMENT_DIR_NAMES`` name or contain the marker file.  Both the
    directory and the marker are inspected with ``lstat`` semantics: a symlink
    pointing at an environment directory is not an environment, and a missing,
    dangling, or non-regular marker never grants the exemption.  A path
    carrying a ``..`` component never qualifies.
    """
    parts = _relative_parts_or_none(path, root)
    if parts is None or len(parts) < 2 or ".." in parts:
        return False
    runtime_index = _first_index(parts[:-1], TOOL_ENVIRONMENT_PARENT_DIR)
    if runtime_index < 0:
        return False
    if RUNTIME_CONTROL_DIR_NAMES.intersection(parts[runtime_index + 1:]):
        return False
    if not _is_real_directory(path):
        return False
    if path.name in TOOL_ENVIRONMENT_DIR_NAMES:
        return True
    return _is_regular_file(path / TOOL_ENVIRONMENT_MARKER_FILE)


def is_tool_environment_path(path: Path, root: Path) -> bool:
    """Return whether *path* lies inside a tool environment below ``runtime/``.

    A path carrying a ``..`` component is never inside an environment: it
    stays in scope so that the drift check reports it instead of a filter
    dropping it silently.
    """
    parts = _relative_parts_or_none(path, root)
    if parts is None or ".." in parts or TOOL_ENVIRONMENT_PARENT_DIR not in parts:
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


def read_scan_exclusions(root: Path) -> frozenset[str]:
    """Return the ``runtime/`` directory names the task declares out of scope.

    An absent declaration is an empty set.  A malformed declaration, a name that
    is not a plain directory name (padded, NUL-carrying, path-like), or a
    framework-owned control name (``state``, ``steps``, ``evidence``,
    ``receipts``) is refused: the declaration removes directories from every
    integrity check, so it must be exact and can never hide framework state.
    The declaration itself must be a regular file like the contract and the
    source manifest: a link in its place is refused, never followed.
    """
    path = root / SCAN_EXCLUSIONS_PARENT_DIR / SCAN_EXCLUSIONS_FILE
    # Import lazily because phase2.runtime imports this module's traversal API.
    from phase2.runtime import assert_safe_path

    assert_safe_path(path, root=root, allow_missing=True, require_regular=True)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return frozenset()
    except OSError as exc:
        _raise_path_security(f"unable to read scan exclusions declaration: {exc}")
    try:
        value = json.loads(raw)
    except ValueError as exc:
        _raise_path_security(f"invalid scan exclusions declaration: {exc}")
    if not isinstance(value, dict) or value.get("schema") != SCAN_EXCLUSIONS_SCHEMA or value.get("version") != "v1":
        _raise_path_security("scan exclusions declaration is not a v1 task-scan-exclusions document")
    names = value.get("runtime_dirs")
    if not isinstance(names, list) or any(
        not isinstance(name, str) or not name or name in {".", ".."} or "/" in name or "\\" in name
        or name.strip() != name or "\0" in name
        or name in RUNTIME_CONTROL_DIR_NAMES or name == SCAN_EXCLUSIONS_FILE
        for name in names
    ):
        _raise_path_security("scan exclusions runtime_dirs must list plain directory names below runtime/, never a framework control directory")
    return frozenset(names)


def read_volatile_paths(root: Path) -> tuple[str, ...]:
    """Return the task-relative globs the task declares as volatile.

    An absent declaration is an empty tuple.  A malformed declaration, an
    unexpected key, or a glob the contract would also refuse is refused: the
    declaration removes files from the INDEX, so it must be exact and can never
    reach a canonical source, projection, receipt, recovery fact, or declaration
    file.  The declaration itself must be a regular file: a link in its place is
    refused, never followed.
    """
    path = root / VOLATILE_PATHS_PARENT_DIR / VOLATILE_PATHS_FILE
    # Import lazily because phase2.runtime imports this module's traversal API.
    from phase2.runtime import assert_safe_path
    from schema.core import volatile_path_error

    assert_safe_path(path, root=root, allow_missing=True, require_regular=True)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ()
    except OSError as exc:
        _raise_path_security(f"unable to read volatile paths declaration: {exc}")
    try:
        value = json.loads(raw)
    except ValueError as exc:
        _raise_path_security(f"invalid volatile paths declaration: {exc}")
    if not isinstance(value, dict) or value.get("schema") != VOLATILE_PATHS_SCHEMA or value.get("version") != "v1":
        _raise_path_security("volatile paths declaration is not a v1 task-volatile-paths document")
    if set(value) != {"schema", "version", VOLATILE_PATHS_KEY}:
        _raise_path_security("volatile paths declaration must carry exactly schema, version and paths")
    patterns = value.get(VOLATILE_PATHS_KEY)
    if not isinstance(patterns, list) or any(not isinstance(pattern, str) for pattern in patterns):
        _raise_path_security("volatile paths declaration paths must be an array of globs")
    for pattern in patterns:
        error = volatile_path_error(pattern)
        if error:
            _raise_path_security(f"volatile paths declaration: {error}")
    return tuple(patterns)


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
    symlinks therefore remain visible to the integrity checks (the per-operation
    write decision and the explicit ``symlink-check`` audit).
    Tool environments below ``runtime/`` are pruned the same way, so their
    interpreter links are never yielded as canonical symlinks.  The root-level
    ``subtasks`` directory (``ROOT_PRUNED_DIR_NAMES``) is pruned too: child
    tasks are independent task roots and are never traversed from the parent.
    Only a real directory is pruned; a link of that name stays in scope like
    any other link and is audited.
    """
    yield from sorted(iter_scoped_paths_unsorted(root))


def iter_scoped_paths_unsorted(root: Path) -> Iterator[Path]:
    """Yield canonical entries as the walk meets them, never collecting the tree.

    Same pruning as ``iter_scoped_paths``; the order is the walk order.  The
    explicit whole-tree symlink audit uses this so a task with millions of
    entries is classified entry by entry instead of being buffered first.
    """
    raw_root = _reject_symlinked_root_components(root)
    root = raw_root.resolve(strict=True)
    excluded_runtime_dirs = read_scan_exclusions(root)
    runtime_dir = root / SCAN_EXCLUSIONS_PARENT_DIR
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        at_root = Path(current) == root
        at_runtime = excluded_runtime_dirs and Path(current) == runtime_dir
        dirnames[:] = sorted(
            name for name in dirnames
            # The root-level subtasks directory is pruned only when it is a
            # real directory; a link of that name is the parent's own entry and
            # stays in scope for the link audit like any other link.
            if not (at_root and name in ROOT_PRUNED_DIR_NAMES and _is_real_directory(Path(current) / name))
            # A declared workspace is pruned only when it is a real directory;
            # a link of that name stays in scope like any other link.
            and not (at_runtime and name in excluded_runtime_dirs and _is_real_directory(Path(current) / name))
            and not _is_pruned_directory_name(name)
            and not is_tool_environment_root(Path(current) / name, root)
        )
        entries = (Path(current) / name for name in (*dirnames, *sorted(filenames)))
        yield from (path for path in entries if is_canonical_task_path(path, root))


__all__ = [
    "EXTERNAL_CHECKOUT_DIRS", "GIT_METADATA_DIR", "TRANSIENT_DIRECTORY_NAMES",
    "TRANSIENT_FILE_SUFFIXES", "TOOL_ENVIRONMENT_PARENT_DIR",
    "TOOL_ENVIRONMENT_MARKER_FILE", "TOOL_ENVIRONMENT_DIR_NAMES",
    "RUNTIME_CONTROL_DIR_NAMES", "ROOT_PRUNED_DIR_NAMES", "SCAN_EXCLUSIONS_PARENT_DIR",
    "SCAN_EXCLUSIONS_FILE", "SCAN_EXCLUSIONS_SCHEMA", "read_scan_exclusions",
    "VOLATILE_PATHS_PARENT_DIR", "VOLATILE_PATHS_FILE", "VOLATILE_PATHS_SCHEMA",
    "VOLATILE_PATHS_KEY", "read_volatile_paths",
    "is_external_checkout_path", "is_git_metadata_path",
    "is_transient_path", "is_tool_environment_root", "is_tool_environment_path",
    "is_canonical_task_path", "iter_scoped_paths", "iter_scoped_paths_unsorted",
]
