"""Legacy upgrade source-capture primitives (source-capture design 02D).

This module implements the function-level split of the legacy upgrade
source-capture pipeline.  Each leaf of the design adds exactly one function
to this module; this commit carries only Leaf 01.

Leaf 01 — ``normalize_relative_path``
    Pure normalization of exactly one caller-supplied path value into a
    task-root-relative POSIX path, refusing every unsafe form.  No
    filesystem access, no writes, no orchestration.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

_NUL = "\x00"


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
