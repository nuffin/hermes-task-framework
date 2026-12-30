"""Placement checks and locked binding preparation. A preview is never write authority."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
import datetime as dt
import os
import re
import stat
from pathlib import Path

from schema import parse_json
from scripts.relocate_relative_symlinks import scan
from .mutation import MutationRejected, MutationService, _actor, _event, _scope_root
from .runtime import (PathSecurityError, _SourceDriftError, _BINDING_FIELDS, _binding_snapshot, _collection_write_lock, active_edges,
                      _initial_state, _read_contract, _verify_child_creation_facts, assert_safe_path,
                      file_read_lock, readback_runtime, reduce_events)
from .source_rebaseline import source_drift, source_drift_details
from .validator import TypedTargetRegistry, content_digest, validate_document, validate_typed_target


_PLACEMENT = TypedTargetRegistry({"directory": {"operations": ("reparent",),
    "capabilities": ("task.write",), "scopes": ("task-subtasks",)}})


def _required_targets(paths):
    return [validate_typed_target({"target_type": "directory", "operation": "reparent",
                                   "capability": "task.write", "scope": "task-subtasks",
                                   "path": str(path)}, _PLACEMENT) for path in sorted(set(paths))]


def _hardlinks(root):
    """Do not follow links or silently split inode groups at a device boundary."""
    groups = {}
    todo = [root]
    visited = set()
    while todo:
        folder = todo.pop()
        info = folder.stat(follow_symlinks=False)
        identity = (info.st_dev, info.st_ino)
        if identity in visited or not stat.S_ISDIR(info.st_mode):
            raise PathSecurityError(f"unsafe directory during link audit: {folder}")
        visited.add(identity)
        for entry in folder.iterdir():
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                todo.append(entry)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                paths, expected = groups.setdefault((info.st_dev, info.st_ino), ([], info.st_nlink))
                if expected != info.st_nlink:
                    raise MutationRejected("BLOCKED", "hard link group changed during inspection")
                paths.append(entry.relative_to(root).as_posix())
    return sorted((dict(paths=sorted(paths), external_count=n - len(paths))
                   for paths, n in groups.values()), key=lambda group: group["paths"])


SCHEMAS = {"child-adopt-request", "child-move-request", "child-promote-request", "task-relocate-request",
           "child-rename-request"}
MARKERS = ("needs_recovery.json", ".mutation-journal.json", ".child-create-journal.json",
           ".reparent-journal.json")


def _location(path: Path, root: Path) -> Path:
    if ".." in path.parts:
        raise PathSecurityError("untrusted parent traversal")
    path = assert_safe_path(path, root=root, allow_missing=False)
    parts = path.relative_to(root).parts
    if (not path.is_dir() or not parts or len(parts) % 2 != 1 or _scope_root(path).parent != root
            or any(component != "subtasks" for component in parts[1::2])):
        raise PathSecurityError(f"not a task location under {root}: {path}")
    return path


def _children(path: Path):
    folder = assert_safe_path(path / "subtasks", root=path)
    if folder.exists():
        for child in sorted(folder.iterdir()):
            if child.is_symlink():
                raise PathSecurityError(f"linked child: {child}")
            if child.is_dir():
                yield child


def _matching_tasks(root: Path, task_ids: set[str]) -> list[Path]:
    # Only inspect contracts in the explicitly named root, never arbitrary
    # output, checkout or work directories. No mutation or repair on read.
    todo = [p for p in root.iterdir() if not p.is_symlink() and p.is_dir()]
    found = []
    visited = set()
    while todo:
        path = todo.pop()
        contract = path / "task-contract.yaml"
        if contract.is_symlink() or not contract.is_file():
            continue
        stat = path.stat()
        key = (stat.st_dev, stat.st_ino)
        if key in visited:
            raise PathSecurityError("duplicate task directory identity")
        visited.add(key)
        try:
            value = validate_document("task-contract", contract.read_bytes())
        except ValueError:
            continue  # a damaged unrelated task is not a valid lookup candidate
        if value["task_id"] in task_ids:
            found.append(path)
        children = path / "subtasks"
        if not children.is_symlink() and children.is_dir():
            todo.extend(p for p in children.iterdir() if not p.is_symlink() and p.is_dir())
    return found


def _locate(root: Path, task_id: str) -> Path:
    found = _matching_tasks(root, {task_id})
    if len(found) != 1:
        raise MutationRejected("REPARENT_PRECONDITION", f"expected one target parent, found {len(found)}")
    return found[0]


@contextmanager
def _placement_drift(report):
    try:
        yield
    except (_SourceDriftError, MutationRejected) as exc:
        drift = exc if isinstance(exc, _SourceDriftError) else exc.__cause__
        if not isinstance(drift, _SourceDriftError):
            raise
        details = {k: v for k, v in report.items() if k not in ("ok", "code", "readback", "exit_code")}
        details.update(preflight_command=report["command"], drift_root=str(drift.root),
                       checks={**report["checks"], "P2": "FAIL"})
        details.update(source_drift_details(source_drift(drift.root)))
        raise MutationRejected("BLOCKED", str(drift), details=details) from exc


def _snapshot(path, root):
    from .placement_journal import fence
    _location(path, root)
    fence(root, path)
    parent = path
    while True:
        if any(os.path.lexists(parent / marker) for marker in MARKERS):
            raise MutationRejected("BLOCKED", f"unresolved journal or recovery: {parent}")
        if parent.parent == root:
            break
        parent = parent.parent.parent
    for name in ("task-contract.yaml", "runtime/state/events.jsonl"):
        if not assert_safe_path(path / name, root=root, require_regular=True).is_file():
            raise MutationRejected("LEGACY_ONLY", f"missing canonical source: {path / name}")
    return readback_runtime(path)


def _check_versions(request, role, snapshot):
    for field, code in (("epoch", "EPOCH_CONFLICT"), ("revision", "CAS_CONFLICT")):
        if request[f"expected_{role}_{field}"] != snapshot["state"][field]:
            raise MutationRejected(code, f"stale {role} {field}")


def _describe(path, root, snapshot, role):
    state = snapshot["state"]
    return {"task_id": snapshot["contract"]["task_id"], "role": role,
            "path": path.relative_to(root).as_posix(), "epoch": state["epoch"],
            "revision": state["revision"], "snapshot_id": snapshot["snapshot_id"],
            "execution_state": state["execution_state"], "acceptance_state": state["acceptance_state"]}


def _event_preview(operation, trees):
    """Summarize affected streams. These are not appendable events or receipts."""
    kinds = {"child": "SUBTREE_RELOCATED" if operation in {"task-relocate", "child-rename"} else "REPARENTED",
             "source_parent": "CHILD_DETACHED", "target_parent": "CHILD_ATTACHED",
             "descendant": "SUBTREE_RELOCATED"}
    return [{"task_id": item["task_id"], "event_type": kinds[item["role"]], "epoch": item["epoch"],
             "revision_before": item["revision"], "revision_after": item["revision"] + 1,
             "execution_state": item["execution_state"], "acceptance_state": item["acceptance_state"]}
            for item in trees]


def _verify_edge(path, root, snap):
    depth = MutationService(path, authorized_root=root)._canonical_parent_depth(snap["contract"], path)
    if len(path.relative_to(root).parts) != depth * 2 + 1:
        raise MutationRejected("CHILD_BINDING_CONFLICT", "physical and canonical depths differ")
    return depth


def _old_edge(root, child, snap, destination, report):
    contract = snap["contract"]
    if not contract.get("parent_link_id"):
        raise MutationRejected("REPARENT_PRECONDITION", "not a canonical child")
    previous = _location(root / contract["parent_root_relpath"], root)
    historical_path = previous / "subtasks" / child.name
    report["previous_location"] = historical_path.relative_to(root).as_posix()
    prior = _snapshot(previous, root)
    if child == historical_path:
        _verify_edge(child, root, snap)
        return previous, prior
    # An out-of-band rename is not a second valid edge. Only preflight
    # checks this narrowly defined case; ordinary readback stays strict.
    if child != destination:
        raise MutationRejected("CHILD_BINDING_CONFLICT", "neither old nor proposed location")
    assert_safe_path(historical_path, root=root)
    if os.path.lexists(historical_path):
        raise MutationRejected("CHILD_DESTINATION_CONFLICT", "old location is still occupied")
    matches = [event for event in active_edges(prior["events"]).values()
               if event["payload"]["parent_link_id"] == contract["parent_link_id"]]
    if len(matches) != 1:
        raise MutationRejected("CHILD_BINDING_CONFLICT", "missing or ambiguous original edge")
    event = matches[0]
    binding = event["payload"]["parent"]
    if (binding["task_id"] != prior["contract"]["task_id"] or binding["epoch"] != event["epoch"]
            or event["payload"]["child"]["root_relpath"] != report["previous_location"]
            or contract["depth"] != _verify_edge(previous, root, prior) + 1):
        raise MutationRejected("CHILD_BINDING_CONFLICT", "old edge facts do not match")
    _verify_child_creation_facts(child, event, snap)
    return previous, prior


def _descendants(path, root, snapshot):
    todo = [(path, snapshot)]
    seen = {snapshot["contract"]["task_id"]}
    while todo:
        parent, parent_snapshot = todo.pop()
        expected = set(active_edges(parent_snapshot["events"]))
        for child in _children(parent):
            snap = _snapshot(child, root)
            key = snap["contract"]["task_id"]
            if key in seen:
                raise MutationRejected("REPARENT_CYCLE", f"repeated descendant {key}")
            if key not in expected:
                raise MutationRejected("CHILD_BINDING_CONFLICT", f"unbound descendant {key}")
            _verify_edge(child, root, snap)
            expected.remove(key)
            seen.add(key)
            yield _describe(child, root, snap, "descendant")
            todo.append((child, snap))
        if expected:
            raise MutationRejected("CHILD_BINDING_CONFLICT", f"missing descendants: {sorted(expected)}")


def _history_payload(req, report, contract, candidate):
    """Describe the canonical edge, not a possibly prepositioned directory."""
    old = _binding_snapshot(contract)
    new = _binding_snapshot(candidate)
    source = report.get("previous_location", Path(report["source"]).name)
    destination = report["destination"]
    descendants = []
    for tree in report["trees"]:
        if tree["role"] == "descendant":
            suffix = Path(tree["path"]).relative_to(report["source"])
            descendants.append({"task_id": tree["task_id"],
                                "old_root_relpath": (Path(source) / suffix).as_posix(),
                                "new_root_relpath": (Path(destination) / suffix).as_posix()})
    return {"operation": report["operation"], "request_id": req["request_id"], "reason": req["reason"],
            "from": {"parent_task_id": old.get("parent_task_id"), "root_relpath": source},
            "to": {"parent_task_id": new.get("parent_task_id"), "root_relpath": destination},
            "old_parent_link_id": old.get("parent_link_id"), "new_parent_link_id": new.get("parent_link_id"),
            "old_binding": old, "new_binding": new,
            "subtree": {"count": len(descendants), "descendants": descendants}}


def confirmation_facts(question, answer, *, interpreted=None):
    """Scope a conversational interpretation; never mint a depth credential.

    The caller can supply the meanings established from the actual dialogue.
    With raw text only, handle unambiguous short answers and fail closed otherwise.
    """
    allowed = {}
    count = question.get("descendant_count")
    if type(count) is int and count >= 0:
        allowed["count"] = {"descendant_count": count}
    depth, parent = question.get("target_depth"), question.get("parent_task_id")
    if type(depth) is int and depth > 1 and isinstance(parent, str) and parent.strip():
        allowed["depth"] = dict(target_depth=depth, parent_task_id=parent)
    if not isinstance(answer, str) or not answer.strip():
        return {}
    if interpreted is None:
        text = answer.strip().rstrip("。！!")
        interpreted = {"都同意": set(allowed), "全部同意": set(allowed), "数量可以": {"count"},
                       "数量可以，深度不同意": {"count"}, "深度可以": {"depth"}}.get(text, set())
    return {key: value for item in interpreted if item in allowed for key, value in allowed[item].items()}


def _request(request):
    try:
        raw = parse_json(request) if isinstance(request, str) else request
        if not isinstance(raw, Mapping) or not isinstance(raw.get("schema"), str) or raw["schema"] not in SCHEMAS:
            raise ValueError("expected an adoption, move, promotion, relocation or rename request")
        return validate_document(raw["schema"], raw)
    except (TypeError, ValueError) as exc:
        raise MutationRejected("SCHEMA_INVALID", str(exc)) from exc


def _derive_binding(req, parent, parent_path, depth):
    if parent is None:
        return {}  # Promotion and top-level relocation have no parent edge.
    identity = {"operation": req["schema"].removesuffix("-request"),
                "request_id": req["request_id"], "parent_task_id": parent["contract"]["task_id"],
                "child_task_id": req["child_task_id"]}
    return {"parent_task_id": identity["parent_task_id"], "parent_root_relpath": parent_path,
            "parent_link_id": "child-link-" + content_digest(identity)[:24],
            "parent_epoch": parent["state"]["epoch"], "parent_revision": parent["state"]["revision"],
            "depth": depth}


def _bound_contract(contract, binding):
    # Never mutate the snapshot shared with integrity checks and replay.
    candidate = {k: v for k, v in contract.items() if k not in _BINDING_FIELDS}
    candidate.update(binding)
    return validate_document("task-contract", candidate)


@contextmanager
def _locked_binding(child, source_root, request, *, target_authorized_root=None, target_parent=None, actor=None):
    """Prepare a contract and, with an actor, a child relationship event under both leases.

    No event or contract is published. A root-only move has no REPARENTED fact.
    The transaction owner must check authority and journal before installation.
    No caller-supplied report, binding, contract or result is accepted here.
    """
    req = _request(request)
    options = {"target_authorized_root": target_authorized_root, "target_parent": target_parent}
    initial = reparent_check(child, source_root, req, **options)
    roots = {Path(initial[key]) for key in ("authorized_root", "target_authorized_root")}
    with ExitStack() as leases:
        for collection in sorted(roots):
            leases.enter_context(_collection_write_lock(collection))
        # Fresh lookup, full CAS, ancestor/binding validation and descendant
        # checks under the exclusive locks, including a root-only destination.
        current, candidate, snapshot = _prepare_placement(child, source_root, req, **options)
        if current != initial:
            raise MutationRejected("CAS_CONFLICT", "placement changed while acquiring writer leases")
        prepared = {"contract": candidate, "report": current}
        if actor is not None and current["operation"] not in {"task-relocate", "child-rename"}:
            contract = snapshot["contract"]
            payload = _history_payload(req, current, contract, candidate)
            event = _event(contract["task_id"], snapshot["state"]["epoch"], "REPARENTED", payload, _actor(actor))
            try:
                baseline = _initial_state(contract["task_id"], contract["epoch"])
                reduce_events([*snapshot["events"], event], initial=baseline)
            except (ValueError, RuntimeError) as exc:
                raise MutationRejected("CHILD_BINDING_CONFLICT", str(exc)) from exc
            prepared["event"] = event
        yield prepared


def reparent_check(child, source_root, request, *, target_authorized_root=None, target_parent=None):
    report, _, _ = _prepare_placement(child, source_root, _request(request),
                                      target_authorized_root=target_authorized_root, target_parent=target_parent)
    return report


def _prepare_placement(child, source_root, req, *, target_authorized_root, target_parent):
    report = {"mode": "Q", "command": "reparent-check", "operation": req["schema"].removesuffix("-request"),
              "request_digest": content_digest(req), "mutation_applied": False,
              "write_set": [], "checks": {f"P{i}": "NOT_CHECKED" for i in range(1, 10)}}
    try:
        source_root = assert_safe_path(source_root, allow_missing=False)
        dest_root = (source_root if target_authorized_root is None
                     else assert_safe_path(target_authorized_root, allow_missing=False))
        if not dest_root.is_dir() or ".." in dest_root.parts or dest_root.name == "subtasks":
            raise PathSecurityError("invalid target root")
        if req["schema"] == "task-relocate-request" and source_root == dest_root:
            raise MutationRejected("REPARENT_PRECONDITION", "relocation needs a distinct target root")
        if source_root != dest_root and (source_root.is_relative_to(dest_root)
                                         or dest_root.is_relative_to(source_root)):
            raise PathSecurityError("overlapping authorization roots")
        child = _location(child, source_root)
        target = None
        if "target_parent_task_id" in req:
            target = (_location(Path(target_parent), dest_root) if target_parent is not None
                      else _locate(dest_root, req["target_parent_task_id"]))
        elif target_parent is not None:
            raise MutationRejected("SCHEMA_INVALID", "top-level placement takes no target parent")
        # Shared leases only; the write path must repeat all checks under exclusive leases.
        with ExitStack() as locks:
            for path in sorted({child, target} if target else {child}, key=lambda p: _scope_root(p).parent):
                locks.enter_context(file_read_lock(path))
            locks.enter_context(_placement_drift(report))
            candidate, snapshot = _inspect(child, source_root, dest_root, target, req, report)
    except (PathSecurityError, PermissionError) as exc:
        report["checks"]["P3"] = "FAIL"
        raise MutationRejected("TARGET_NOT_AUTHORIZED", str(exc), details=report) from exc
    except MutationRejected as exc:
        if exc.code == "BLOCKED" and exc.details.get("reason") == "SOURCE_DRIFT":
            raise
        point = {"LEGACY_ONLY": 1, "BLOCKED": 2, "REPARENT_CYCLE": 4, "REPARENT_PRECONDITION": 4,
                 "CHILD_BINDING_CONFLICT": 4, "CHILD_DESTINATION_CONFLICT": 5,
                 "EPOCH_CONFLICT": 6, "CAS_CONFLICT": 6, "PARENT_STATE_INELIGIBLE": 7}.get(exc.code)
        if point and "FAIL" not in report["checks"].values() and report["checks"][f"P{point}"] != "PASS":
            report["checks"][f"P{point}"] = "FAIL"
        raise MutationRejected(exc.code, str(exc), details=report) from exc
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise MutationRejected("BLOCKED", str(exc), details=report) from exc
    return {**report, "ok": True, "code": "OK", "readback": True, "exit_code": 0}, candidate, snapshot


_RENAME_NAME = re.compile(r"\d{8}-\d{6}\..+-[0-9a-f]{6}\Z")
_TAIL_HASH = re.compile(r"-([a-z0-9]{6})\Z")
_ACTIVE_PROCESS_MARKER = "tmp/.task-framework-active-process.json"


def _rename_target_name(child, snap, report):
    """Derive the new basename server-side: CREATED time (local), task id, same hash6.

    The stamp is the child's CREATED wall clock, never the rename moment, so the
    name reads as if the child had been created under the current rule; the
    trailing hash6 is kept so ``ref:<hash6>`` and discovery stay stable.
    """
    from .runtime import task_directory_name
    tail = _TAIL_HASH.search(child.name)
    created = snap["events"][0] if snap.get("events") else None
    if not tail:
        raise MutationRejected("REPARENT_PRECONDITION", "current directory name carries no hash6")
    if not created or created.get("event_type") != "CREATED":
        raise MutationRejected("REPARENT_PRECONDITION", "child stream does not start with CREATED")
    # "Already follows the rule" is a shape fact, not a recomputed second: a
    # child created under the rule may carry a stamp one second off its CREATED
    # time (the directory is named before the event is sampled), and that is
    # not a reason to rename it.
    if _RENAME_NAME.fullmatch(child.name):
        raise MutationRejected("REPARENT_PRECONDITION", "directory already follows the current naming rule")
    try:
        moment = dt.datetime.fromisoformat(str(created["occurred_at"]).replace("Z", "+00:00")).astimezone()
    except ValueError as exc:
        raise MutationRejected("BLOCKED", f"CREATED.occurred_at is not parseable: {exc}") from exc
    name = task_directory_name(snap["contract"]["task_id"], tail.group(1), moment)
    if not _RENAME_NAME.fullmatch(name):
        raise MutationRejected("BLOCKED", "derived directory name is not well-formed")
    # Unreachable while task_directory_name keeps its shape: a derived name
    # always matches _RENAME_NAME, and the current name that failed the shape
    # check above cannot equal it. Kept as a defensive guard only.
    if name == child.name:
        raise MutationRejected("REPARENT_PRECONDITION", "directory already follows the current naming rule")
    report["rename"] = {"old_name": child.name, "new_name": name, "created_at": created["occurred_at"]}
    return name


def _rename_guards(child, snap):
    """Refuse while a process or attempt could still write through the old path."""
    if os.path.lexists(child / _ACTIVE_PROCESS_MARKER):
        raise MutationRejected("BLOCKED", "active process marker present")
    if snap["state"]["execution_state"] == "RUNNING":
        raise MutationRejected("BLOCKED", "attempt in flight")


def _inspect(child, source_root, dest_root, target, req, report):
    snap = _snapshot(child, source_root)
    contract = snap["contract"]
    if contract["task_id"] != req["child_task_id"]:
        raise MutationRejected("REPARENT_PRECONDITION", "child identity differs from request")
    if target and (target.is_relative_to(child) or req["target_parent_task_id"] == req["child_task_id"]):
        raise MutationRejected("REPARENT_CYCLE", "target is inside the moving subtree")
    trees = [_describe(child, source_root, snap, "child")]
    report.update(trees=trees, source=child.relative_to(source_root).as_posix(),
                  authorized_root=str(source_root), target_authorized_root=str(dest_root))
    rename = req["schema"] == "child-rename-request"
    destination = (child.parent / _rename_target_name(child, snap, report) if rename
                   else (target / "subtasks" if target else dest_root) / child.name)
    old = None
    if "expected_source_parent_epoch" in req:
        old, prior = _old_edge(source_root, child, snap, destination, report)
        if old == target:
            raise MutationRejected("REPARENT_PRECONDITION", "source and target parent are identical")
        trees.append(_describe(old, source_root, prior, "source_parent"))
        _check_versions(req, "source_parent", prior)
    elif rename:
        # Same parent, new basename, no edge change. The parent is a CAS
        # participant but never an event stream for this operation (D86 ⑨).
        if not contract.get("parent_link_id"):
            raise MutationRejected("REPARENT_PRECONDITION", "not a canonical child")
        _rename_guards(child, snap)
        old = _location(source_root / contract["parent_root_relpath"], source_root)
        prior = _snapshot(old, source_root)
        _verify_edge(child, source_root, snap)
        _check_versions(req, "parent", prior)
        report.update(previous_location=child.relative_to(source_root).as_posix(),
                      parent_cas=_describe(old, source_root, prior, "parent"))
    elif any(key in contract for key in ("parent_task_id", "parent_link_id", "depth")):
        raise MutationRejected("REPARENT_PRECONDITION", "a top-level source is required")
    _check_versions(req, "child", snap)
    depth = 0
    new = None
    if target:
        new = _snapshot(target, dest_root)
        if new["contract"]["task_id"] != req["target_parent_task_id"]:
            raise MutationRejected("REPARENT_PRECONDITION", "target identity differs from request")
        trees.append(_describe(target, dest_root, new, "target_parent"))
        _check_versions(req, "target_parent", new)
        depth = _verify_edge(target, dest_root, new) + 1
        if new["state"]["execution_state"] in {"CANCELLED", "FAILED", "BLOCKED"}:
            raise MutationRejected("PARENT_STATE_INELIGIBLE", "target is not eligible for attachment")
        if req["child_task_id"] in active_edges(new["events"]):
            raise MutationRejected("CHILD_DESTINATION_CONFLICT", "target already contains this identity")
        for sibling in _children(target):
            if sibling == child:
                continue
            contract_path = assert_safe_path(sibling / "task-contract.yaml", root=target, require_regular=True)
            if contract_path.is_file() and _read_contract(sibling)["task_id"] == req["child_task_id"]:
                raise MutationRejected("CHILD_DESTINATION_CONFLICT", "sibling has the moving task identity")
    from .placement_journal import fence
    assert_safe_path(destination, root=dest_root)
    fence(dest_root, destination)
    if child != destination and not old and child.parent != source_root:
        raise MutationRejected("REPARENT_PRECONDITION", "unbound task outside source root level")
    report.update(destination=destination.relative_to(dest_root).as_posix(), already_in_place=child == destination,
                  target_depth=depth, root_indexes_stale=True)
    if child != destination and os.path.lexists(destination):
        report["checks"]["P9"] = "FAIL"
        raise MutationRejected("CHILD_DESTINATION_CONFLICT", "destination exists")
    trees.extend(_descendants(child, source_root, snap))
    moving = {tree["task_id"] for tree in trees if tree["role"] in {"child", "descendant"}}
    if source_root != dest_root and _matching_tasks(dest_root, moving):
        raise MutationRejected("CHILD_DESTINATION_CONFLICT", "duplicate task identity in destination root")
    count = sum(item["role"] == "descendant" for item in trees)
    report["descendant_count"] = count
    question = {"descendant_count": count} if count else {}
    if depth > 1:
        question.update(parent_task_id=req["target_parent_task_id"], target_depth=depth)
    report["confirmation_question"] = question
    if any(item["role"] == "descendant" and item["task_id"] == req.get("target_parent_task_id") for item in trees):
        raise MutationRejected("REPARENT_CYCLE", "target identity in subtree")
    parent = destination.parent if destination.parent.exists() else destination.parent.parent
    report["transport"] = ("in-place" if child == destination else "rename" if child.stat().st_dev == parent.stat().st_dev
                           else "copy-verify-publish")
    for point in report["checks"]:
        report["checks"][point] = "PASS"
    if count and "subtree_confirmation" not in req:
        raise MutationRejected("CONFIRMATION_REQUIRED", "confirm descendant count")
    if req.get("subtree_confirmation", 0) != count:
        raise MutationRejected("CONFIRMATION_STALE", "descendant count changed")
    if rename:
        # The edge is untouched: the candidate contract is the current one.
        binding, candidate = _binding_snapshot(contract), dict(contract)
    else:
        binding = _derive_binding(req, new, target.relative_to(dest_root).as_posix() if target else None, depth)
        candidate = _bound_contract(contract, binding)
    report["binding_preview"] = binding
    report["event_preview"] = _event_preview(report["operation"], trees)
    report["required_targets"] = _required_targets([
        *(source_root / tree["path"] for tree in trees if tree["role"] != "target_parent"),
        *([target] if target else []), destination])
    report["hardlinks"] = _hardlinks(child) if report["transport"] == "copy-verify-publish" else []
    if any(group["external_count"] for group in report["hardlinks"]):
        report["checks"]["P8"] = "FAIL"
        raise MutationRejected("BLOCKED", "external hard link would be split by cross-device copy")
    report["links"] = [] if child == destination else scan(
        child, destination, planned_parent=not destination.parent.exists())
    if any(link["action"] != "keep" for link in report["links"]):
        raise MutationRejected("BLOCKED", "link target would change or cannot be verified")
    if report["operation"] != "task-relocate":
        old_binding = _binding_snapshot(contract)
        report["event_preview"][0].update(old_binding=old_binding, new_binding=dict(binding))
    return candidate, snap
