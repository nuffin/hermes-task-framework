"""Portable, task-scoped symlink policy for task-framework."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Standalone consumers add scripts/ alone; resolve the shared policy and
# its scope rules from this checkout, not the caller's working directory.
_FRAMEWORK_ROOT = str(Path(__file__).resolve().parents[1])
if _FRAMEWORK_ROOT not in sys.path:
    sys.path.insert(0, _FRAMEWORK_ROOT)

from scope import is_canonical_task_path, iter_scoped_paths
from symlink_policy import _entry, audit_task

ROOT_INDEX_FILES = frozenset({"README.md", "TASKS.md"})


def inspect_task(task_root: Path) -> dict:
    """Whole-tree audit; the classifier lives in ``symlink_policy`` (one implementation)."""
    return audit_task(task_root)


def _eligible_symlinks(tasks_root: Path) -> list[tuple[Path, Path]]:
    """Return task-owned symlinks Git may checkpoint, never ignored runtime trees."""
    root = tasks_root.resolve(strict=True)
    try:
        output = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            text=False,
        )
        candidates = [root / item.decode(errors="surrogateescape") for item in output.split(b"\0") if item]
    except (OSError, subprocess.CalledProcessError):
        candidates = list(iter_scoped_paths(root))
    entries: list[tuple[Path, Path]] = []
    for path in candidates:
        if not path.is_symlink():
            continue
        relative = path.relative_to(root)
        if not relative.parts or not relative.parts[0].startswith("2") or not is_canonical_task_path(path, root):
            continue
        task_root = root / relative.parts[0]
        if task_root.is_dir() and not task_root.is_symlink():
            entries.append((path, task_root))
    return entries


def inspect_tasks_root(tasks_root: Path) -> dict:
    root = tasks_root.resolve(strict=True)
    entries: list[dict] = []
    for name in ROOT_INDEX_FILES:
        candidate = root / name
        if candidate.is_symlink():
            entries.append({
                "path": name,
                "target": os.readlink(candidate),
                "resolved": str((candidate.parent / os.readlink(candidate)).resolve(strict=False)),
                "allowed": False,
                "reason": "root index must be regular",
            })
    for path, task_root in _eligible_symlinks(root):
        entries.append(_entry(path, task_root))
    rejected = [entry for entry in entries if not entry["allowed"]]
    return {"scope": "tasks-root", "root": str(root), "ok": not rejected, "symlinks": entries, "rejected": rejected}


def require_tasks_root(tasks_root: Path) -> dict:
    report = inspect_tasks_root(tasks_root)
    if report["rejected"]:
        details = "; ".join(f"{entry['path']}: {entry['reason']}" for entry in report["rejected"])
        raise ValueError("task symlink policy rejected: " + details)
    return report
