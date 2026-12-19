"""Per-operation symlink scope checks for task-framework.

A symlink is not a reason to refuse a task operation.  The only refusal is a
write whose target, once the links on its path are resolved, lands outside the
task root or is dangling.  Reads never refuse: links inside the task are
followed, other links are recorded, and the result ends with one question
(default: nothing is excluded).  The whole-tree check remains available as the
explicit ``symlink-check`` command; locks no longer run it on every operation.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Iterable

from scope import iter_scoped_paths

CANONICAL_TASK_FILES = frozenset({"TASK.md", "README.md", "MEMORY.md", "CHANGELOG.md", ".hermes-task.json"})
OPERATIONS = frozenset({"write", "create", "read"})
WRITE_OPERATIONS = frozenset({"write", "create"})
SCOPE_IN_TASK = "in-task"
SCOPE_OUTSIDE = "outside"
SCOPE_DANGLING = "dangling"
QUESTION = "以上文件是符号链接：要不要纳入进来读取，或者排除后重新收集证据？默认不排除。"
UNCOVERED_WARNING = "脚本未覆盖的场景：按默认执行，不排除链接，只在结果里说明。"


def _lexical_absolute(value: str | os.PathLike[str]) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else Path.cwd() / path


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _link_scope(path: Path, root: Path) -> str:
    """Classify one symlink: dangling, inside the task, or outside it."""
    if not path.exists():
        return SCOPE_DANGLING
    return SCOPE_IN_TASK if _is_under(path.resolve(strict=False), root) else SCOPE_OUTSIDE


def classify_link(path: Path, root: Path) -> dict[str, Any]:
    """Return the target, resolved target, and scope of one symlink."""
    raw = os.readlink(path)
    return {
        "path": path.relative_to(root).as_posix(),
        "target": raw,
        "resolved": str(path.resolve(strict=False)),
        "scope": _link_scope(path, root),
    }


def list_task_links(root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """List every symlink in canonical scope in one traversal; never follow them."""
    resolved_root = Path(root).expanduser().resolve(strict=True)
    links: list[dict[str, Any]] = []
    for path in iter_scoped_paths(resolved_root):
        if path.is_symlink() and _is_under(path, resolved_root):
            links.append(classify_link(path, resolved_root))
    return links


def _contained(path: Path, root: Path) -> bool:
    return _is_under(path, root)


def _entry(path: Path, task_root: Path) -> dict[str, Any]:
    relative = path.relative_to(task_root).as_posix()
    raw_target = os.readlink(path)
    raw_path = Path(raw_target)
    resolved = (path.parent / raw_path).resolve(strict=False)
    result = {
        "path": relative,
        "target": raw_target,
        "resolved": str(resolved),
        "scope": _link_scope(path, task_root),
        "allowed": False,
        "reason": "",
    }
    if raw_path.is_absolute():
        result["reason"] = "absolute target"
    elif not resolved.exists():
        result["reason"] = "missing target"
    elif not _contained(resolved, task_root):
        result["reason"] = "target escapes task root"
    elif len(path.relative_to(task_root).parts) == 1 and path.name in CANONICAL_TASK_FILES:
        result["reason"] = "canonical task file must be regular"
    else:
        result["allowed"] = True
        result["reason"] = "relative contained target"
    return result


def audit_task(task_root: str | os.PathLike[str]) -> dict[str, Any]:
    """Whole-tree audit: list every scoped symlink and the rejected ones."""
    root = Path(task_root).expanduser().resolve(strict=True)
    entries = [_entry(path, root) for path in iter_scoped_paths(root) if path.is_symlink()]
    rejected = [entry for entry in entries if not entry["allowed"]]
    return {"scope": "task", "root": str(root), "ok": not rejected, "symlinks": entries, "rejected": rejected}


# Kept as the historical name used by scripts/task_symlink_policy.py and tests.
inspect_task = audit_task


def _absolute(value: str | os.PathLike[str], root: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path


def _path_links(target: Path, root: Path, root_resolved: Path) -> list[dict[str, Any]]:
    """Return every symlink component between *root* and *target*."""
    links: list[dict[str, Any]] = []
    try:
        relative = target.relative_to(root)
    except ValueError:
        return links
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            entry = classify_link(current, root_resolved) if _is_under(current, root_resolved) else {
                "path": current.relative_to(root).as_posix(),
                "target": os.readlink(current),
                "resolved": str(current.resolve(strict=False)),
                "scope": _link_scope(current, root_resolved),
            }
            entry["path"] = current.relative_to(root).as_posix()
            entry["absolute"] = str(current)
            links.append(entry)
    return links


def _check_path(operation: str, value: str | os.PathLike[str], root: Path, root_resolved: Path, covered: bool) -> dict[str, Any]:
    target = _absolute(value, root)
    entry: dict[str, Any] = {
        "path": str(target),
        "exists": target.exists(),
        "links": [],
        "resolved": str(target.resolve(strict=False)),
        "scope": None,
        "outcome": "allow",
        "reasons": [],
    }
    lexical = _is_under(_lexical_absolute(target), _lexical_absolute(root))
    if not lexical:
        entry["scope"] = SCOPE_OUTSIDE
        if covered and operation in WRITE_OPERATIONS:
            entry["outcome"] = "refuse"
            entry["reasons"].append("path is outside the task root")
        return entry
    entry["links"] = _path_links(target, root, root_resolved)
    resolved = target.resolve(strict=False)
    entry["resolved"] = str(resolved)
    if entry["links"]:
        scopes = {link["scope"] for link in entry["links"]}
        if SCOPE_DANGLING in scopes:
            entry["scope"] = SCOPE_DANGLING
        elif resolved.exists() and _is_under(resolved, root_resolved):
            entry["scope"] = SCOPE_IN_TASK
        else:
            entry["scope"] = SCOPE_OUTSIDE
        if covered and operation in WRITE_OPERATIONS:
            if entry["scope"] == SCOPE_DANGLING:
                entry["outcome"] = "refuse"
                entry["reasons"].append("dangling link on the write path")
            elif entry["scope"] == SCOPE_OUTSIDE:
                entry["outcome"] = "refuse"
                entry["reasons"].append("target escapes task root")
    if covered and operation == "create" and target.exists():
        entry["outcome"] = "refuse"
        entry["reasons"].append("target already exists")
    return entry


def _link_note(operation: str, link: dict[str, Any]) -> str:
    where = {SCOPE_IN_TASK: "任务内", SCOPE_OUTSIDE: "任务外", SCOPE_DANGLING: "悬空"}[link["scope"]]
    if operation == "read":
        verb = "已跟随" if link["scope"] == SCOPE_IN_TASK else "未跟随，只记录目标"
    else:
        verb = "经过"
    return f"{link['path']} 是符号链接，指向 {where} {link['target']}（解析为 {link['resolved']}）；{verb}"


def refusal_message(result: dict[str, Any]) -> str:
    """Name the path, every link crossed, and where the write would land."""
    parts: list[str] = []
    for entry in result["paths"]:
        if entry["outcome"] != "refuse":
            continue
        chain = "；".join(f"{link['path']} → {link['target']}" for link in entry["links"])
        detail = f"经过链接 {chain}，" if chain else ""
        parts.append(f"写目标 {entry['path']} {detail}最终落在 {entry['resolved']}：{'；'.join(entry['reasons'])}")
    return "拒绝写入：" + " | ".join(parts)


def check_operation(operation: str, root: str | os.PathLike[str], paths: Iterable[str | os.PathLike[str]] = ()) -> dict[str, Any]:
    """Decide one operation from the paths it touches, never from the whole tree.

    ``write`` and ``create`` refuse a target whose resolved path leaves the
    task root or crosses a dangling link (``create`` also refuses an existing
    target).  ``read`` always allows and records links.  Any other operation is
    uncovered: allowed, with a warning and the same question when links exist.
    """
    root_path = Path(root).expanduser()
    root_resolved = root_path.resolve(strict=False)
    covered = operation in OPERATIONS
    result: dict[str, Any] = {
        "operation": operation,
        "root": str(root_path),
        "covered": covered,
        "decision": "allow",
        "paths": [],
        "links": [],
        "notes": [],
        "question": None,
        "warnings": [],
    }
    if not covered:
        result["warnings"].append(f"{UNCOVERED_WARNING}（操作：{operation}）")
    seen: dict[str, dict[str, Any]] = {}
    for value in paths:
        entry = _check_path(operation, value, root_path, root_resolved, covered)
        result["paths"].append(entry)
        for link in entry["links"]:
            seen.setdefault(link["path"], link)
    result["links"] = list(seen.values())
    if covered and operation in WRITE_OPERATIONS and any(entry["outcome"] == "refuse" for entry in result["paths"]):
        result["decision"] = "refuse"
        result["message"] = refusal_message(result)
    result["notes"] = [_link_note(operation, link) for link in result["links"]]
    if result["links"]:
        result["question"] = QUESTION
    return result


def enforce(result: dict[str, Any]) -> None:
    """Raise ``PathSecurityError`` when ``check_operation`` refused."""
    if result.get("decision") == "refuse":
        from phase2.runtime import PathSecurityError  # lazy: phase2 imports scope, not this module

        raise PathSecurityError(result.get("message") or "symlink scope refused")


def summarize_paths(root: str | os.PathLike[str], paths: Iterable[str | os.PathLike[str]]) -> list[dict[str, Any]]:
    """Summarize evidence paths; a link is recorded as ``链接 → target`` and its target is never read."""
    root_path = Path(root).expanduser()
    root_resolved = root_path.resolve(strict=False)
    summary: list[dict[str, Any]] = []
    for value in paths:
        target = _absolute(value, root_path)
        if target.is_symlink():
            link = classify_link(target, root_resolved) if _is_under(target, root_resolved) else {
                "target": os.readlink(target),
                "resolved": str(target.resolve(strict=False)),
                "scope": _link_scope(target, root_resolved),
            }
            summary.append({
                "path": str(target), "kind": "link", "link": link["target"],
                "resolved": link["resolved"], "scope": link["scope"],
                "summary": f"链接 → {link['target']}", "digest": None,
            })
            continue
        links = _path_links(target, root_path, root_resolved)
        if not target.exists():
            summary.append({"path": str(target), "kind": "missing", "links": links, "summary": "不存在", "digest": None})
            continue
        digest = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
        entry = {"path": str(target), "kind": "file", "links": links, "summary": "文件", "digest": digest}
        if links:
            entry["summary"] = "经链接 " + "、".join(link["path"] for link in links) + " 访问的文件"
        summary.append(entry)
    return summary


__all__ = [
    "CANONICAL_TASK_FILES", "OPERATIONS", "WRITE_OPERATIONS", "QUESTION", "UNCOVERED_WARNING",
    "SCOPE_IN_TASK", "SCOPE_OUTSIDE", "SCOPE_DANGLING", "audit_task", "inspect_task",
    "check_operation", "classify_link", "enforce", "list_task_links", "refusal_message", "summarize_paths",
]
