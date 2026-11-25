#!/usr/bin/env python3
"""TASK.md TODO intake and deterministic scope routing.

TODOs are intentionally not checklist items: they are discovered requirements
which must be decomposed, routed, cancelled, or blocked before a task can be
considered complete.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
if str(_FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(_FRAMEWORK_ROOT))
from phase2.contracts import result_exit

STATUSES = {"open", "decomposed", "routed", "cancelled", "blocked"}
SCOPES = {"open", "continuous", "nested", "top-level", "cancelled", "blocked"}
_TABLE_HEADER = "| ID | Requirement | Source | Timestamp | Status | Scope decision | Routed task / checklist |"
_TABLE_SEPARATOR = "|---|---|---|---|---|---|---|"


def _legacy_bypass(command: str, task_dir: str | Path) -> dict:
    """Return a zero-mutation result for the old TASK.md writer API."""
    return {
        "schema": "error-result", "version": "v1", "ok": False,
        "code": "NOT_IMPLEMENTED", "error_code": "NOT_IMPLEMENTED",
        "message": f"legacy {command} writer is refused; use the guarded Phase 3 API (LEGACY_BYPASS)",
        "details": {"command": command, "task_dir": str(task_dir), "legacy": True, "refusal": "LEGACY_BYPASS"},
        "artifact_refs": [], "evidence": [f"{command} NOT_RUN"],
        "write_set": [], "mutation_applied": False, "exit_code": 69,
    }


def _section(text: str) -> tuple[int, int, list[str]]:
    match = re.search(r"^## TODO\s*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        return -1, -1, []
    return match.start(1), match.end(1), match.group(1).splitlines()


def _split_row(line: str) -> list[str]:
    cells, current = [], []
    raw = line.strip().strip("|")
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw) and raw[index + 1] == "|":
            current.append("|"); index += 2; continue
        if char == "|":
            cells.append("".join(current).strip()); current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def parse_todos(text: str) -> list[dict]:
    """Parse TODO table rows, tolerating omitted optional trailing cells."""
    _, _, lines = _section(text)
    result = []
    for line in lines:
        if not line.strip().startswith("|") or "---" in line:
            continue
        cells = _split_row(line)
        if len(cells) < 6 or cells[0].lower() in {"id", "#"}:
            continue
        result.append({
            "id": cells[0], "requirement": cells[1], "source": cells[2],
            "timestamp": cells[3], "status": cells[4].lower(),
            "scope": cells[5].lower(), "route": cells[6] if len(cells) > 6 else "",
        })
    return result


def validate_todos(text: str) -> list[str]:
    """Return validation errors; unresolved TODOs are valid, silently completed are not."""
    errors = []
    start, _end, _ = _section(text)
    if start < 0:
        return errors
    todos = parse_todos(text)
    _, _, raw_lines = _section(text)
    for line in raw_lines:
        if line.strip().startswith("|") and "---" not in line and len(_split_row(line)) < 7:
            errors.append("malformed TODO table row: " + line.strip())
    seen = set()
    for item in todos:
        if not item["id"] or item["id"] in seen:
            errors.append(f"duplicate or empty TODO id: {item['id']!r}")
        seen.add(item["id"])
        for key in ("requirement", "source", "timestamp"):
            if not item[key]:
                errors.append(f"TODO {item['id']} missing {key}")
        if item["status"] not in STATUSES:
            errors.append(f"TODO {item['id']} has invalid status: {item['status']}")
        if item["scope"] not in SCOPES:
            errors.append(f"TODO {item['id']} has invalid scope decision: {item['scope']}")
        if item["status"] in {"decomposed", "routed", "cancelled", "blocked"} and not item["route"]:
            errors.append(f"TODO {item['id']} finalized without route/outcome")
        if item["status"] == "open" and item["scope"] != "open":
            errors.append(f"TODO {item['id']} open status requires scope decision open")
    return errors


def _render_row(item: dict) -> str:
    values = [item[k].replace("|", "\\|") for k in ("id", "requirement", "source", "timestamp", "status", "scope", "route")]
    return "| " + " | ".join(values) + " |"


def _ensure_section(text: str) -> str:
    if re.search(r"^## TODO\s*$", text, re.MULTILINE):
        return text
    marker = re.search(r"^## Checklist\s*$", text, re.MULTILINE)
    block = "## TODO\n\n" + _TABLE_HEADER + "\n" + _TABLE_SEPARATOR + "\n\n"
    return text[:marker.start()] + block + text[marker.start():] if marker else text.rstrip() + "\n\n" + block


def _replace_rows(text: str, todos: list[dict]) -> str:
    text = _ensure_section(text)
    start, end, _lines = _section(text)
    body = "\n" + _TABLE_HEADER + "\n" + _TABLE_SEPARATOR
    if todos:
        body += "\n" + "\n".join(_render_row(item) for item in todos)
    body += "\n\n"
    return text[:start] + body + text[end:]


def add_todo(task_dir: str | Path, requirement: str, source: str) -> dict:
    return _legacy_bypass("todo-add", task_dir)


def update_todo(task_dir: str | Path, todo_id: str, scope: str, outcome: str) -> dict:
    return _legacy_bypass("todo-route", task_dir)


def set_terminal(task_dir: str | Path, todo_id: str, status: str, outcome: str) -> dict:
    return _legacy_bypass("todo-terminal", task_dir)


def _has_unfinished_checklist(text: str) -> bool:
    """Return true when a non-BREAK checklist item is still pending."""
    return any(
        re.match(r"^\s*- \[ \]", line) and not line.strip().startswith("- [ ] BREAK:")
        for line in text.splitlines()
    )


def reconcile_return(task_dir: str | Path, result: dict, classifier=None) -> dict:
    """Forward reconciliation to Phase 3; legacy TASK.md continuation writes are refused."""
    root = Path(task_dir)
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase3 import GuardedMutationService, invoke
    service = GuardedMutationService(root)
    if not service.canonical:
        return service.legacy_refusal("reconcile")
    actor = {"session_id": "todo-lifecycle", "dispatch_id": str(result.get("result_id", "reconcile")), "process_id": str(__import__("os").getpid())}
    return invoke(service, "reconcile", result=result, actor=actor)


def _legacy_reconcile_return_disabled(task_dir: str | Path, result: dict, classifier=None) -> dict:
    return _legacy_bypass("todo-reconcile", task_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_dir")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add"); add.add_argument("requirement"); add.add_argument("--source", required=True)
    route = sub.add_parser("route"); route.add_argument("todo_id"); route.add_argument("scope", choices=("continuous", "nested", "top-level")); route.add_argument("outcome")
    terminal = sub.add_parser("terminal"); terminal.add_argument("todo_id"); terminal.add_argument("status", choices=("cancelled", "blocked")); terminal.add_argument("outcome")
    args = parser.parse_args()
    try:
        if args.command == "add": result = add_todo(args.task_dir, args.requirement, args.source)
        elif args.command == "route": result = update_todo(args.task_dir, args.todo_id, args.scope, args.outcome)
        else: result = set_terminal(args.task_dir, args.todo_id, args.status, args.outcome)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return result_exit(result) if isinstance(result, dict) else 0
    except (OSError, KeyError, ValueError) as exc:
        result = {"schema": "error-result", "version": "v1", "ok": False,
                  "code": "SCHEMA_INVALID", "error_code": "SCHEMA_INVALID",
                  "message": str(exc), "details": {}, "artifact_refs": [], "evidence": [],
                  "write_set": [], "mutation_applied": False, "readback": False, "exit_code": 69}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
