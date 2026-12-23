#!/usr/bin/env python3
"""Stable JSON interface for task-framework consumers and adapters."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import manage_task

_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
if str(_FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(_FRAMEWORK_ROOT))
from phase2.contracts import result_exit
from phase2.runtime import active_edges, readback_child_binding, readback_runtime
from scope import is_canonical_task_path, is_external_checkout_path, iter_scoped_paths
from phase3 import error_result


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def section(text: str, heading: str) -> str:
    match = re.search(
        rf"^## {re.escape(heading)}\s*\n+(.*?)(?=^## |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    return match.group(1).strip() if match else ""


def title(text: str) -> str:
    match = re.search(r"^# Task:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _authorized_root_for(task_dir: Path, root_relpath: str | None) -> Path | None:
    """Infer the configured root only when the canonical relative path agrees."""
    if not isinstance(root_relpath, str) or not root_relpath or root_relpath.startswith("/") or "\\" in root_relpath:
        return None
    for candidate in (task_dir, *task_dir.parents):
        if (candidate / root_relpath).resolve() == task_dir.resolve():
            return candidate
    return None


def _child_dirs(task_dir: Path) -> list[Path]:
    """Discover canonical and legacy direct children without following links."""
    values: set[Path] = set()
    for raw in manage_task._find_child_task_dirs(task_dir):
        value = Path(raw)
        if value.is_dir() and not value.is_symlink():
            values.add(value.resolve())
    directory = task_dir / "subtasks"
    if directory.is_dir() and not directory.is_symlink():
        for value in directory.iterdir():
            if value.is_dir() and not value.is_symlink():
                values.add(value.resolve())
    return sorted(values)


def parse_checklist(text: str) -> list[dict]:
    items: list[dict] = []
    for line in section(text, "Checklist").splitlines():
        match = re.match(r"^- \[([ xX])\]\s*(.+)$", line.strip())
        if not match:
            continue
        item_text = match.group(2).strip()
        phase_match = re.search(r"\b(Phase\s+[A-Za-z0-9_.-]+)", item_text, re.IGNORECASE)
        skill_match = re.search(r"\(([^)]+)\)", item_text)
        phase = phase_match.group(1) if phase_match else None
        dependencies = sorted(set(re.findall(r"Phase\s+[A-Za-z0-9_.-]+", item_text, re.IGNORECASE)))
        dependencies = [value for value in dependencies if value.lower() != str(phase).lower()]
        upper = item_text.upper()
        items.append({
            "index": len(items),
            "checked": match.group(1).lower() == "x",
            "kind": "break" if upper.startswith(("BREAK:", "DONE:")) else "phase",
            "text": item_text,
            "phase": phase,
            "skill": skill_match.group(1) if skill_match else None,
            "depends_on": dependencies,
        })
    return items


def resolve(identifier: str) -> Path:
    def canonical(path: Path) -> bool:
        return (path / "task-contract.yaml").is_file() and (path / "runtime" / "state" / "events.jsonl").is_file()

    candidate = Path(identifier).expanduser()
    if candidate.is_dir() and manage_task._is_contained_task_dir(str(candidate)):
        path = candidate.resolve()
        if not canonical(path):
            raise ValueError(f"legacy task has no canonical source: {identifier}")
        return path
    all_paths = [Path(value).resolve() for value in manage_task._find_discovered_task_dirs()]
    exact = [path for path in all_paths if path.name == identifier and canonical(path)]
    if not exact and re.fullmatch(r"[a-z0-9]{6}", identifier):
        matches = [path for path in all_paths
                   if manage_task._task_hash_from_dir(path) == identifier and canonical(path)]
        if matches:
            nested = [path for path in matches if path.parent.name == "subtasks"]
            exact = nested or matches
    if not exact:
        for path in all_paths:
            if not canonical(path):
                continue
            try:
                contract = readback_runtime(path)["contract"]
            except (OSError, ValueError, RuntimeError):
                continue
            if identifier in {contract.get("task_id"), contract.get("title")}:
                exact.append(path)
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError(f"ambiguous task identifier {identifier!r}: {', '.join(path.name for path in exact)}")
    fuzzy = [path for path in all_paths if canonical(path) and identifier.lower() in path.name.lower()]
    if len(fuzzy) == 1:
        return fuzzy[0]
    if len(fuzzy) > 1:
        raise ValueError(f"ambiguous task identifier {identifier!r}: {', '.join(path.name for path in fuzzy)}")
    raise FileNotFoundError(f"task not found: {identifier}")


def describe_path(task_dir: Path) -> dict:
    try:
        snapshot = readback_runtime(task_dir)
    except Exception as exc:
        raise ValueError(f"canonical readback failed for {task_dir}: {exc}") from exc
    contract = snapshot["contract"]
    state = snapshot["state"]
    task_text = snapshot["projections"].get("TASK.md", "")
    metadata = contract.get("metadata", {})
    children = []
    for child_path in _child_dirs(task_dir):
        child = str(child_path)
        try:
            child_snapshot = readback_runtime(child_path)
        except Exception as exc:
            raise ValueError(f"canonical child readback failed for {child}: {exc}") from exc
        child_contract = child_snapshot["contract"]
        edge = active_edges(snapshot["events"]).get(child_contract.get("task_id"))
        candidates = [edge] if edge else []
        if len(candidates) != 1:
            # Compatibility-only read: legacy manager-created children may have
            # a parent_task_id projection but no canonical CHILD_CREATED edge.
            # They are never accepted by the child-create writer.
            binding_fields = {"parent_task_id", "parent_root_relpath", "parent_link_id",
                              "parent_epoch", "parent_revision", "depth"}
            if (child_contract.get("parent_task_id") == contract.get("task_id")
                    and not binding_fields.issubset(child_contract)):
                children.append({"hash": manage_task._task_hash_from_dir(child) or child_contract.get("task_id"),
                                 "path": str(child_path), "name": child_path.name,
                                 "canonical": False, "compatibility": True})
            continue
        event = candidates[0]
        # A moved subtree retains the original parent event and its historical path.
        parent_relpath = child_contract.get("parent_root_relpath")
        authorized_root = _authorized_root_for(task_dir, parent_relpath)
        if authorized_root is None or not isinstance(parent_relpath, str):
            continue
        try:
            if (authorized_root / parent_relpath).resolve() != task_dir:
                continue
            readback_child_binding(task_dir, child_path, event, authorized_root=authorized_root)
        except (OSError, RuntimeError, ValueError):
            continue
        children.append({"hash": manage_task._task_hash_from_dir(child) or child_contract.get("task_id"),
                         "path": str(child_path), "name": child_path.name, "canonical": True})
    parent_info = None
    if contract.get("parent_task_id"):
        parent_path = None
        parent_relpath = contract.get("parent_root_relpath")
        if isinstance(parent_relpath, str) and parent_relpath and task_dir.parent.name == "subtasks":
            candidate = task_dir.parent.parent
            authorized_root = _authorized_root_for(candidate, parent_relpath)
            if authorized_root is not None and (authorized_root / parent_relpath).resolve() == candidate.resolve() and candidate.is_dir():
                parent_path = str(candidate)
        parent_info = {
            "hash": ((manage_task._task_hash_from_dir(parent_path) if parent_path else None)
                     or contract.get("parent_task_id", "").rsplit("-", 1)[-1]),
            "path": parent_path,
        }
    return {
        "path": str(task_dir),
        "directory": task_dir.name,
        "hash": manage_task._task_hash_from_dir(str(task_dir)),
        "name": contract.get("title", contract.get("task_id", "")),
        "title": contract.get("title", ""),
        "status": state.get("execution_state", ""),
        "goal": contract.get("description", ""),
        "memory_layout": "flat",
        "memory_root": None,
        "parent": parent_info,
        "children": children,
        "checklist": parse_checklist(task_text),
        "todos": [],
        "todo_validation_errors": [],
        "metadata": metadata,
        "canonical": {"contract": contract, "state": state, "events": snapshot["events"]},
    }


def command_describe(identifier: str) -> dict:
    try:
        return describe_path(resolve(identifier))
    except FileNotFoundError as exc:
        return error_result("LEGACY_ONLY", str(exc), mutation_applied=False,
                            exit_code=1, details={"read_only": True, "canonical": False})
    except (OSError, ValueError, RuntimeError) as exc:
        return error_result("BLOCKED", str(exc), mutation_applied=False,
                            exit_code=1, details={"read_only": True, "canonical": False})


def command_reconcile(identifier: str, result_json: str) -> dict:
    """Reconcile through the guarded Phase 3 service only."""
    try:
        task_dir = resolve(identifier)
    except (ValueError, FileNotFoundError):
        candidate = Path(identifier).expanduser()
        if candidate.is_dir():
            return manage_task._phase3_service(candidate).legacy_refusal("reconcile")
        raise
    service = manage_task._phase3_service(task_dir)
    if not service.canonical:
        return service.legacy_refusal("reconcile")
    from phase3 import error_result, invoke
    try:
        payload = json.loads(result_json)
    except (TypeError, json.JSONDecodeError) as exc:
        return error_result("SCHEMA_INVALID", str(exc), mutation_applied=False)
    try:
        actor = manage_task._phase3_actor()
    except (OSError, TypeError, ValueError) as exc:
        return error_result("IDENTITY_MISMATCH", str(exc), mutation_applied=False)
    return invoke(service, "reconcile", result=payload, actor=actor)


def _legacy_search_item(task_dir: Path, error: Exception | None = None) -> dict:
    """Describe a legacy entry without routing it through a canonical reader."""
    task_text = read_text(task_dir / "TASK.md")
    metadata: dict = {}
    metadata_path = task_dir / ".hermes-task.json"
    if metadata_path.is_file():
        try:
            value = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            value = {}
        if isinstance(value, dict):
            metadata = value
    status_match = re.search(r"^## Status\\s*\\n\\s*([^\\n]+)", task_text, re.MULTILINE)
    goal = section(task_text, "Goal")
    name = metadata.get("name") or title(task_text) or task_dir.name
    code = "BLOCKED" if error is not None else "LEGACY_ONLY"
    message = (f"canonical search readback failed for {task_dir}: {error}"
               if error is not None else "legacy task has no canonical source")
    diagnosis = error_result(code, message, mutation_applied=False, exit_code=1,
                             details={"read_only": True, "canonical": False,
                                      "path": str(task_dir)})
    return {
        "path": str(task_dir), "directory": task_dir.name,
        "hash": manage_task._task_hash_from_dir(str(task_dir)),
        "name": name, "title": name, "goal": goal,
        "status": status_match.group(1).strip() if status_match else "",
        "canonical": False, "diagnosis": diagnosis,
        "error_code": code,
    }


def _search_item(task_dir: Path) -> dict:
    """Return one search diagnosis; one bad/legacy item must not abort search."""
    if not ((task_dir / "task-contract.yaml").is_file()
            and (task_dir / "runtime" / "state" / "events.jsonl").is_file()):
        return _legacy_search_item(task_dir)
    try:
        item = describe_path(task_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        return _legacy_search_item(task_dir, exc)
    item["diagnosis"] = {
        "schema": "diagnostic", "version": "v1", "code": "OK",
        "error_code": None, "message": "canonical readback succeeded",
        "readback": True, "mutation_applied": False, "write_set": [],
    }
    return item


def command_search(query: str) -> list[dict] | dict:
    terms = [item.lower() for item in query.split() if item.strip()]
    results = []
    for raw in manage_task._find_discovered_task_dirs():
        item = _search_item(Path(raw).resolve())
        haystack = " ".join(
            str(item.get(key, "")) for key in ("directory", "hash", "name", "title", "goal", "status")
        ).lower()
        if all(term in haystack for term in terms):
            results.append(item)
    return results


def command_get_meta(identifier: str, key: str | None) -> object:
    described = command_describe(identifier)
    if "error_code" in described:
        return described
    metadata = described["metadata"]
    if key is None:
        return metadata
    if key not in metadata:
        return error_result("SCHEMA_INVALID", f"metadata key not found: {key}", mutation_applied=False)
    return metadata[key]


def command_get_extension(identifier: str, namespace: str, key: str | None) -> object:
    described = command_describe(identifier)
    if "error_code" in described:
        return described
    metadata = described["metadata"]
    extension = metadata.get("extensions", {}).get(namespace, {})
    if key is None:
        return extension
    if key not in extension:
        return error_result("SCHEMA_INVALID", f"extension key not found: {namespace}.{key}", mutation_applied=False)
    return extension[key]


def command_set_extension(identifier: str, namespace: str, key: str, value_json: str) -> dict:
    """Metadata extension writes are refused until a canonical event contract exists."""
    try:
        task_dir = resolve(identifier)
    except (ValueError, FileNotFoundError):
        candidate = Path(identifier).expanduser()
        if candidate.is_dir():
            return manage_task._phase3_service(candidate).legacy_refusal("set-extension")
        raise
    return manage_task._phase3_service(task_dir).legacy_refusal("set-extension")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    describe_parser = commands.add_parser("describe")
    describe_parser.add_argument("identifier")
    search_parser = commands.add_parser("search")
    search_parser.add_argument("query")
    get_parser = commands.add_parser("get-meta")
    get_parser.add_argument("identifier")
    get_parser.add_argument("key", nargs="?")

    reconcile_parser = commands.add_parser("reconcile")
    reconcile_parser.add_argument("identifier")
    reconcile_parser.add_argument("result_json", help="JSON L1 return payload with stable result_id")

    get_extension_parser = commands.add_parser("get-extension")
    get_extension_parser.add_argument("identifier")
    get_extension_parser.add_argument("namespace")
    get_extension_parser.add_argument("key", nargs="?")
    set_extension_parser = commands.add_parser("set-extension")
    set_extension_parser.add_argument("identifier")
    set_extension_parser.add_argument("namespace")
    set_extension_parser.add_argument("key")
    set_extension_parser.add_argument("value_json")
    args = parser.parse_args()
    try:
        if args.command == "describe":
            result = command_describe(args.identifier)
        elif args.command == "search":
            result = command_search(args.query)
        elif args.command == "get-meta":
            result = command_get_meta(args.identifier, args.key)
        elif args.command == "reconcile":
            result = command_reconcile(args.identifier, args.result_json)
        elif args.command == "get-extension":
            result = command_get_extension(args.identifier, args.namespace, args.key)
        else:
            result = command_set_extension(args.identifier, args.namespace, args.key, args.value_json)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict) and result.get("error_code") and args.command == "describe":
            # Preserve the legacy CLI error channel without making the
            # structured canonical response disappear from stdout.
            print(json.dumps({"error": result.get("message", "")}, ensure_ascii=False), file=sys.stderr)
        return result_exit(result) if isinstance(result, dict) else 0
    except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


# Phase 3 owns writer locking and CAS.  Read-only API commands must not acquire
# the legacy root lease, and mutation commands delegate to the guarded service.

if __name__ == "__main__":
    raise SystemExit(main())
