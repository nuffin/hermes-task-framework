"""Legacy upgrade source-capture primitives (source-capture design 02D).

This module implements the function-level split of the legacy upgrade
source-capture pipeline.  Each leaf of the design adds exactly one function
to this module; this commit carries Leaf 01 and Leaf 02.

Leaf 01 — ``normalize_relative_path``
    Pure normalization of exactly one caller-supplied path value into a
    task-root-relative POSIX path, refusing every unsafe form.  No
    filesystem access, no writes, no orchestration.

Leaf 02 — ``resolve_authorized_task_root``
    Read-only resolution of exactly one task root against an explicit,
    non-empty authorized-root allowlist: root lstat, symlink refusal,
    symlink-ancestor refusal, and authorized-root containment.  This leaf
    also introduces the closed ``Failure`` dict shape and the ``ROOT_*``
    reason-code family shared by all later leaves.  No source-file
    inspection, no input scan, no generation creation, no writes of any
    kind.
"""
from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

_NUL = "\x00"

# Closed ``Failure`` dict shape shared by every leaf of the source-capture
# design (design §2): {"code": str, "message": str, "context": dict | None}.
# Failures are constructed only through ``_failure`` so the shape stays
# closed; no leaf may invent another error shape.
Failure = dict[str, Any]

# Leaf 02 owns the complete ``ROOT_*`` reason-code family (design §2,
# reason-code ownership rule).  No other leaf defines or emits these codes.
ROOT_MISSING = "ROOT_MISSING"
ROOT_UNREADABLE = "ROOT_UNREADABLE"
ROOT_IS_SYMLINK = "ROOT_IS_SYMLINK"
ROOT_NOT_DIRECTORY = "ROOT_NOT_DIRECTORY"
ROOT_SYMLINK_ANCESTOR = "ROOT_SYMLINK_ANCESTOR"
ROOT_AUTHORIZATION_MISSING = "ROOT_AUTHORIZATION_MISSING"
ROOT_OUTSIDE_AUTHORIZED = "ROOT_OUTSIDE_AUTHORIZED"

_ROOT_FAILURE_CODES: frozenset[str] = frozenset(
    (
        ROOT_MISSING,
        ROOT_UNREADABLE,
        ROOT_IS_SYMLINK,
        ROOT_NOT_DIRECTORY,
        ROOT_SYMLINK_ANCESTOR,
        ROOT_AUTHORIZATION_MISSING,
        ROOT_OUTSIDE_AUTHORIZED,
    )
)


def _failure(
    code: str,
    message: str,
    context: dict[str, Any] | None = None,
) -> Failure:
    """Build the one closed ``Failure`` dict shape used by every leaf."""
    return {"code": code, "message": message, "context": context}


def normalize_relative_path(value: Any) -> str | None:
    """Return ``value`` normalized to a task-root-relative POSIX path.

    Accepted input: a non-empty ``str`` that is not absolute, contains no
    NUL byte, and has no ``..`` path component.  ``.`` components are
    dropped and duplicate/trailing separators are collapsed into a
    canonical ``/``-joined relative path (``"./a//b.md"`` -> ``"a/b.md"``).

    Refused input returns ``None``: non-``str`` values, empty or
    whitespace-only strings, NUL-containing strings, absolute paths, any
    path containing a ``..`` component, paths made only of ``.``
    components, and anything that cannot yield a non-empty relative POSIX
    path.

    The function is pure: it performs no filesystem access of any kind (no
    stat, lstat, resolve, exists, open, readlink, or mkdir), so ``None`` is
    the complete refusal signal.  Per the source-capture design's
    reason-code ownership rule, the only reason code a caller may emit for
    a ``None`` return is ``PATH_ESCAPE`` with the raw offending value in
    the message.
    """
    if not isinstance(value, str):
        return None
    if not value.strip():
        return None
    if _NUL in value:
        return None
    parsed = PurePosixPath(value)
    if parsed.is_absolute():
        return None
    parts = parsed.parts
    if not parts:
        # "." / "./" / "./." style dot-only input collapses to nothing.
        return None
    if any(part == ".." for part in parts):
        return None
    normalized = "/".join(parts)
    if not normalized:
        # Defensive: never hand back an empty relative path.
        return None
    return normalized


def resolve_authorized_task_root(
    task_root: str | Path,
    authorized_roots: Sequence[str | Path],
) -> tuple[Path | None, Failure | None]:
    """Resolve ``task_root`` against an explicit authorized-root allowlist.

    The check order is fail-closed:

    1. ``authorized_roots`` must be a non-empty sequence of path values.
       An empty, scalar, or otherwise unusable allowlist refuses with
       ``ROOT_AUTHORIZATION_MISSING``; it never means unrestricted access
       (Step 02A correction, design §6).
    2. ``task_root`` is lstat-verified: it must exist (``ROOT_MISSING``),
       be inspectable (``ROOT_UNREADABLE`` on permission or resolution
       errors), and be a real directory rather than a symlink
       (``ROOT_IS_SYMLINK`` / ``ROOT_NOT_DIRECTORY``).  Non-path-like
       ``task_root`` values are refused as ``ROOT_MISSING``: they can
       never name an existing root.
    3. No ancestor of the task root may be a symlink.  Every ancestor is
       checked with lstat; links are never followed
       (``ROOT_SYMLINK_ANCESTOR``).
    4. At least one authorized root must itself exist as a real,
       non-symlink directory.  Unusable entries (missing, unreadable,
       symlinked, non-directory, non-path-like) are skipped; an allowlist
       with no usable entry left refuses with ``ROOT_AUTHORIZATION_MISSING``.
    5. The task root must be equal to or inside a usable authorized root
       (``ROOT_OUTSIDE_AUTHORIZED`` otherwise).

    On success the returned path is absolute and textually normalized
    (``os.path.abspath``).  Symlinked path components are never resolved
    through; they are refused instead.  The function is strictly
    read-only: it performs only ``lstat`` probes plus pure path-string
    normalization, and never inspects source files, scans input paths,
    creates a generation directory, or writes anything.

    Returns ``(abs_root, None)`` on success, or ``(None, Failure)`` with
    a ``ROOT_*`` code on refusal.
    """
    # 1. The authorization boundary is explicit, non-empty, and a sequence.
    if authorized_roots is None or isinstance(authorized_roots, (str, bytes)):
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots must be a non-empty sequence of path values",
        )
    try:
        root_values = list(authorized_roots)
    except TypeError:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots must be an iterable of path values",
        )
    if not root_values:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots is empty; an empty allowlist never means"
            " unrestricted access",
        )

    # 2. Root lstat: exists, inspectable, real directory, not a symlink.
    try:
        abs_task = Path(os.path.abspath(task_root))
    except (TypeError, ValueError):
        return None, _failure(
            ROOT_MISSING,
            "task_root is not a usable path value",
        )
    try:
        task_mode = os.lstat(abs_task).st_mode
    except FileNotFoundError:
        return None, _failure(
            ROOT_MISSING,
            "task_root does not exist",
            {"task_root": str(abs_task)},
        )
    except NotADirectoryError:
        return None, _failure(
            ROOT_NOT_DIRECTORY,
            "a component of task_root is not a directory",
            {"task_root": str(abs_task)},
        )
    except (OSError, ValueError):
        return None, _failure(
            ROOT_UNREADABLE,
            "task_root cannot be inspected",
            {"task_root": str(abs_task)},
        )
    if stat.S_ISLNK(task_mode):
        return None, _failure(
            ROOT_IS_SYMLINK,
            "task_root is a symlink; symlinked roots are refused",
            {"task_root": str(abs_task)},
        )
    if not stat.S_ISDIR(task_mode):
        return None, _failure(
            ROOT_NOT_DIRECTORY,
            "task_root is not a directory",
            {"task_root": str(abs_task)},
        )

    # 3. Symlink-ancestor refusal (lstat only; links are never followed).
    ancestor = abs_task.parent
    while True:
        try:
            ancestor_mode = os.lstat(ancestor).st_mode
        except (OSError, ValueError):
            return None, _failure(
                ROOT_UNREADABLE,
                "an ancestor of task_root cannot be inspected",
                {"task_root": str(abs_task), "ancestor": str(ancestor)},
            )
        if stat.S_ISLNK(ancestor_mode):
            return None, _failure(
                ROOT_SYMLINK_ANCESTOR,
                "an ancestor of task_root is a symlink",
                {"task_root": str(abs_task), "ancestor": str(ancestor)},
            )
        if ancestor.parent == ancestor:
            break
        ancestor = ancestor.parent

    # 4. Usable authorized roots: existing, real, non-symlink directories.
    usable: list[Path] = []
    for value in root_values:
        try:
            candidate = Path(os.path.abspath(value))
            candidate_mode = os.lstat(candidate).st_mode
        except (OSError, TypeError, ValueError):
            continue
        if stat.S_ISLNK(candidate_mode):
            continue
        if not stat.S_ISDIR(candidate_mode):
            continue
        usable.append(candidate)
    if not usable:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "no authorized root is a usable real non-symlink directory",
            {"authorized_roots": [str(value) for value in root_values]},
        )

    # 5. Containment in at least one usable authorized root.
    for authorized in usable:
        if abs_task == authorized or authorized in abs_task.parents:
            return abs_task, None
    return None, _failure(
        ROOT_OUTSIDE_AUTHORIZED,
        "task_root is not inside any usable authorized root",
        {
            "task_root": str(abs_task),
            "authorized_roots": [str(path) for path in usable],
        },
    )
