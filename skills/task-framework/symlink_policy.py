"""Per-operation symlink scope checks for task-framework.

A symlink is not a reason to refuse a task operation.  The only refusal is a
write whose target, once the links on its path are resolved, lands outside the
task root or is dangling.  Reads never refuse: links inside the task are
followed, other links are recorded, and the result ends with one question
(default: nothing is excluded).  Every result names only the links the
operation really touched, never a census of the tree; the whole-tree check is
the explicit ``symlink-check`` command and locks no longer run it.  That audit
keeps the stricter historical classification: an absolute link is rejected there
even when its target lies inside the task, which the per-operation decision
lets through (the old check is kept as is, as a named command).
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

from scope import RUNTIME_CONTROL_DIR_NAMES, iter_scoped_paths_unsorted

CANONICAL_TASK_FILES = frozenset({"TASK.md", "README.md", "MEMORY.md", "CHANGELOG.md", ".hermes-task.json"})
OPERATIONS = frozenset({"write", "create", "read"})
WRITE_OPERATIONS = frozenset({"write", "create"})
SCOPE_IN_TASK = "in-task"
SCOPE_OUTSIDE = "outside"
SCOPE_DANGLING = "dangling"
QUESTION = "以上文件是符号链接：要不要纳入进来读取，或者排除后重新收集证据？默认不排除。"
UNCOVERED_WARNING = "脚本未覆盖的场景：按默认执行，不排除链接，只在结果里说明。"
# Control files are the control plane itself; a write to them keeps the per-path
# rule (any symlink component refused, even one resolving back inside the task).
CONTROL_FILES = frozenset({
    "task-contract.yaml", "INDEX", "TASK.md", "metadata", ".hermes-task.json",
    ".mutation-journal.json", ".child-create-journal.json", "needs_recovery.json",
    ".mutation-recovery-history.jsonl", "runtime/INDEX.md",
})
AUDIT_PROGRESS_EVERY = 100_000


def _is_control_relative(relative: Path) -> bool:
    if not relative.parts:
        return True
    if relative.as_posix() in CONTROL_FILES:
        return True
    parts = relative.parts
    return len(parts) >= 3 and parts[0] == "runtime" and parts[1] in RUNTIME_CONTROL_DIR_NAMES


def is_control_path(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """Return whether *path* is a runtime control file or lives under a control directory.

    Judged twice: on the lexical path, and on the path with every link on it
    resolved.  A directory link elsewhere in the task that lands on a control
    directory (``output/state-link -> ../runtime/state``) therefore makes a
    write below it a control-file write, which keeps the per-path guard.
    """
    root_path = Path(root).expanduser()
    try:
        lexical = Path(path).expanduser().absolute().relative_to(root_path.absolute())
    except ValueError:
        lexical = None
    if lexical is not None and _is_control_relative(lexical):
        return True
    root_resolved = root_path.resolve(strict=False)
    try:
        resolved = Path(path).expanduser().resolve(strict=False).relative_to(root_resolved)
    except ValueError:
        return False
    return _is_control_relative(resolved)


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
    """List every symlink in canonical scope in one streaming walk; never follow them."""
    resolved_root = Path(root).expanduser().resolve(strict=True)
    links: list[dict[str, Any]] = []
    for path in iter_scoped_paths_unsorted(resolved_root):
        if path.is_symlink() and _is_under(path, resolved_root):
            links.append(classify_link(path, resolved_root))
    links.sort(key=lambda entry: entry["path"])
    return links


def links_on_paths(root: str | os.PathLike[str], paths: Iterable[str | os.PathLike[str]]) -> list[dict[str, Any]]:
    """Return the links met on the paths one operation really touched.

    This is what a read or a write reports: the links on the files it read or
    wrote (manifests, state, contract, control files, written files) and on the
    paths it only recorded without reading (INDEX entries reached through a
    link, paths named by events and receipts that run through a link), not a
    walk of the whole task tree.
    """
    root_path = Path(root).expanduser()
    root_resolved = root_path.resolve(strict=False)
    seen: dict[str, dict[str, Any]] = {}
    for value in paths:
        for link in _path_links(Path(value), root_path, root_resolved):
            seen.setdefault(link["path"], link)
    return list(seen.values())


_WRITE_NOTES: list[dict[str, Any]] = []


def note_write(links: Iterable[dict[str, Any]]) -> None:
    """Record the links a runtime write went through, for the operation result."""
    for link in links:
        _WRITE_NOTES.append(dict(link))


def drain_write_notes() -> list[dict[str, Any]]:
    """Return and clear the links recorded by ``note_write`` since the last drain."""
    notes = list(_WRITE_NOTES)
    _WRITE_NOTES.clear()
    return notes


def _contained(path: Path, root: Path) -> bool:
    return _is_under(path, root)


# Historical classifier of the whole-tree audit (``audit_task``, the
# ``symlink-check`` command): an absolute target is rejected even when it lies
# inside the task, which the per-operation ``check_operation`` lets through.
# Kept stricter on purpose (the old whole-tree check stays as it was); do not
# align it with ``check_operation``.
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


def _default_progress(scanned: int) -> None:
    print(f"symlink-check: {scanned} entries scanned", file=sys.stderr, flush=True)


def audit_task(
    task_root: str | os.PathLike[str],
    *,
    progress: Callable[[int], None] | None = _default_progress,
    progress_every: int = AUDIT_PROGRESS_EVERY,
) -> dict[str, Any]:
    """Whole-tree audit: classify every scoped symlink as the walk meets it.

    This is the one explicit whole-tree check (``symlink-check``); it is slow
    on a large task by design.  Entries are classified while walking, never
    buffered as a tree first; ``progress`` (stderr by default) reports every
    ``progress_every`` entries; ``counts`` gives the in-task, outside, and
    dangling totals.
    """
    root = Path(task_root).expanduser().resolve(strict=True)
    entries: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    counts = {SCOPE_IN_TASK: 0, SCOPE_OUTSIDE: 0, SCOPE_DANGLING: 0}
    scanned = 0
    for path in iter_scoped_paths_unsorted(root):
        scanned += 1
        if progress is not None and progress_every and scanned % progress_every == 0:
            progress(scanned)
        if not path.is_symlink():
            continue
        entry = _entry(path, root)
        entries.append(entry)
        counts[entry["scope"]] += 1
        if not entry["allowed"]:
            rejected.append(entry)
    entries.sort(key=lambda entry: entry["path"])
    rejected.sort(key=lambda entry: entry["path"])
    return {"scope": "task", "root": str(root), "ok": not rejected, "symlinks": entries,
            "rejected": rejected, "counts": counts, "scanned": scanned}


# Kept as the historical name used by scripts/task_symlink_policy.py and tests.
inspect_task = audit_task


def _absolute(value: str | os.PathLike[str], root: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path


_MAX_LINK_HOPS = 40


def _path_links(target: Path, root: Path, root_resolved: Path) -> list[dict[str, Any]]:
    """Return every symlink the kernel would follow between *root* and *target*.

    The chain is walked hop by hop: after the first link the remaining
    components are looked up again below its target, so a second link that is
    only reachable through the first one is named too, in resolution order.
    """
    links: list[dict[str, Any]] = []
    try:
        relative = _lexical_absolute(target).relative_to(_lexical_absolute(root))
    except ValueError:
        return links
    current = root_resolved.joinpath(*relative.parts)
    seen: set[str] = set()
    for _ in range(_MAX_LINK_HOPS):
        try:
            parts = current.relative_to(root_resolved).parts
        except ValueError:
            break
        hit: Path | None = None
        rest: tuple[str, ...] = ()
        walked = root_resolved
        for index, part in enumerate(parts):
            walked = walked / part
            if walked.is_symlink():
                hit = walked
                rest = parts[index + 1:]
                break
        if hit is None or str(hit) in seen:
            break
        seen.add(str(hit))
        raw_target = os.readlink(hit)
        try:
            entry = classify_link(hit, root_resolved)
        except ValueError:
            entry = {
                "path": str(hit), "target": raw_target,
                "resolved": str(hit.resolve(strict=False)), "scope": _link_scope(hit, root_resolved),
            }
        entry["absolute"] = str(hit)
        links.append(entry)
        # Continue from the link's own target (one hop), not from the fully
        # resolved landing, so a second link below that target is visited too.
        immediate = Path(raw_target) if Path(raw_target).is_absolute() else hit.parent / raw_target
        current = Path(os.path.normpath(str(immediate))).joinpath(*rest)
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
    # Scope comes from where the path lands, not from whether the leaf exists
    # yet: a new file written through an in-task link lands inside the task.
    scopes = {link["scope"] for link in entry["links"]}
    if SCOPE_DANGLING in scopes:
        entry["scope"] = SCOPE_DANGLING
    elif _is_under(resolved, root_resolved):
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


link_note = _link_note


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
        "symlink_question": None,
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
        result["symlink_question"] = QUESTION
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
    "CANONICAL_TASK_FILES", "CONTROL_FILES", "OPERATIONS", "WRITE_OPERATIONS", "QUESTION", "UNCOVERED_WARNING",
    "SCOPE_IN_TASK", "SCOPE_OUTSIDE", "SCOPE_DANGLING", "audit_task", "inspect_task",
    "check_operation", "classify_link", "drain_write_notes", "enforce", "is_control_path", "links_on_paths",
    "list_task_links", "link_note", "note_write", "refusal_message", "summarize_paths",
]
