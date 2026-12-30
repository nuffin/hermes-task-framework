"""Strict parsers and versioned structural schemas for task-framework Phase 1.

Only Python's standard library is used. JSON parsing is delegated to the
standard decoder with an object-pairs hook. The YAML reader deliberately
implements the contract subset (maps, sequences, scalars, quoted strings and
JSON flow values) rather than silently accepting an underspecified YAML
library. Unknown keys and duplicate keys are errors in both formats.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any


class SchemaError(ValueError):
    """Base class for parse and validation failures."""


class DuplicateKeyError(SchemaError):
    pass


class UnknownFieldError(SchemaError):
    pass


class ValidationError(SchemaError):
    pass


@dataclass(frozen=True)
class Field:
    type: str
    required: bool = False
    enum: tuple[Any, ...] | None = None
    fields: Mapping[str, Field] | None = None
    items: Field | None = None
    nullable: bool = False


@dataclass(frozen=True)
class SchemaDefinition:
    name: str
    version: str
    fields: Mapping[str, Field]
    validator: Callable[[Mapping[str, Any]], None] | None = None
    description: str = ""

    @property
    def schema_id(self) -> str:
        return f"{self.name}/{self.version}"


_SCHEMA_RE = re.compile(r"^[a-z][a-z0-9-]{1,63}/v[0-9]+$")
_PATH_RE = re.compile(r"(^|/)\.\.?(/|$)|[\\\x00]")


def _field(t: str, required: bool = False, *, enum=None, fields=None,
           items=None, nullable=False) -> Field:
    return Field(t, required, tuple(enum) if enum is not None else None,
                 fields, items, nullable)


def _obj(**fields: Field) -> Field:
    return _field("object", fields=fields)


def _arr(item: Field) -> Field:
    return _field("array", items=item)


def _any() -> Field:
    return _field("any")


def _common(extra: Mapping[str, Field], required: tuple[str, ...]) -> dict[str, Field]:
    result = {
        "schema": _field("string", True),
        "version": _field("string", True, enum=("v1",)),
    }
    result.update(extra)
    for key in required:
        if key in result:
            f = result[key]
            result[key] = _field(f.type, True, enum=f.enum, fields=f.fields,
                                 items=f.items, nullable=f.nullable)
    return result


EXECUTION = ("PENDING", "READY", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED")
ACCEPTANCE = ("PENDING", "IN_REVIEW", "ACCEPTED", "REJECTED", "BLOCKED")
ROLES = ("author", "reviewer")
BRIEF_MODES = ("FLAT", "HIERARCHICAL")
BRIEF_WORK_TYPES = ("code", "research", "document", "operations", "review", "release")
BRIEF_ROLE_COMBINATIONS = {
    ("FLAT", "track", True, "L1"),
    ("FLAT", "deliverable", True, "L1"),
    ("HIERARCHICAL", "track", False, "L1"),
    ("HIERARCHICAL", "track", True, "L1"),
    ("HIERARCHICAL", "deliverable", True, "L2"),
}
# Each work-type extension must declare this support matrix explicitly. The
# current core extensions support every legal role shape; unsupported future
# extensions must remove their pair instead of selecting a fallback.
WORK_TYPE_BRIEF_ROLES = {
    work_type: {(unit_kind, terminal) for _, unit_kind, terminal, _ in BRIEF_ROLE_COMBINATIONS}
    for work_type in BRIEF_WORK_TYPES
}
RECEIPT_KINDS = (
    "bootstrap", "draft", "review", "execution", "completion",
    "repair", "handoff", "recovery", "dispatch", "revision-request",
    "final-review", "supersede", "child-create", "reparent", "child-attach", "child-detach", "subtree-relocate",
    "child-rename",
)


def _state_pair(data: Mapping[str, Any]) -> None:
    execution = data.get("execution_state")
    acceptance = data.get("acceptance_state")
    if execution is None or acceptance is None:
        return
    if acceptance == "ACCEPTED" and execution != "SUCCEEDED":
        raise ValidationError("acceptance_state=ACCEPTED requires execution_state=SUCCEEDED")
    if execution in ("FAILED", "BLOCKED", "CANCELLED") and acceptance == "ACCEPTED":
        raise ValidationError("terminal unsuccessful execution cannot be accepted")


def volatile_glob_matches(pattern: str, relative: str) -> bool:
    """Whether one contract ``volatile_paths`` glob covers one task-relative path.

    ``fnmatch`` semantics, where ``*`` also crosses ``/``, plus directory
    semantics for a trailing ``/``: the glob ``desk/queue.state/`` covers
    everything below that directory.
    """
    if fnmatchcase(relative, pattern):
        return True
    return pattern.endswith("/") and fnmatchcase(relative, pattern + "*")


# Framework files that must stay INDEX-guarded: the canonical sources, the
# projections, the recovery facts and the declarations themselves.  A
# ``volatile_paths`` glob reaching any of them would silence exactly the check
# that guards it, so it is refused.
_PROTECTED_CONTRACT_PATHS = (
    "INDEX", "TASK.md", "metadata",
    "task-contract.yaml", "task-contract.yml", "task-contract.json",
    "runtime/state.yaml", "runtime/state/events.jsonl",
    "runtime/state/source-manifest.json", "runtime/state/projection-manifest.json",
    "runtime/steps/", "runtime/receipts/", "subtasks/",
    "runtime/volatile-paths.json", "runtime/scan-exclusions.json",
    ".mutation-journal.json", ".child-create-journal.json",
    ".mutation-recovery-history.jsonl", "needs_recovery.json", ".hermes-task.json",
)


def volatile_path_error(pattern: Any) -> str | None:
    """Why one ``volatile_paths`` glob is refused, or None when it is acceptable.

    One validator for both declaration carriers (the contract's field and
    ``runtime/volatile-paths.json``): the rules are closed and identical.
    """
    if not isinstance(pattern, str):
        return "volatile_paths must be an array of strings"
    if not pattern or pattern != pattern.strip():
        return f"volatile_paths entries must be non-empty, unpadded globs: {pattern!r}"
    if pattern.startswith("/") or "\\" in pattern or "\x00" in pattern:
        return f"volatile_paths entries must be relative task paths: {pattern!r}"
    if any(part == ".." for part in pattern.split("/")):
        return f"volatile_paths entries must not traverse upwards: {pattern!r}"
    if pattern == "**":
        return "volatile_paths must not declare everything: the glob ** is refused"
    for protected in _PROTECTED_CONTRACT_PATHS:
        if volatile_glob_matches(pattern, protected) or (protected.endswith("/") and pattern.startswith(protected)):
            return f"volatile_paths must not reach the framework file {protected}: {pattern!r}"
    return None


def _check_volatile_paths(value: Any) -> None:
    """The contract's optional ``volatile_paths``: globs for files that change on their own.

    A declared path leaves the INDEX exactly like an operation receipt does, so a
    heartbeat or queue ledger rewritten by a long-running writer cannot make every
    strict readback stale.  Closed refusals: empty or whitespace-padded entries,
    absolute paths, backslashes, ``..`` traversal, the bare ``**``, and any glob
    that reaches a protected framework file.  The field is optional; absent means
    empty and keeps the old behaviour unchanged.  A list fixed at bootstrap lives
    here; a declaration a live task edits lives in ``runtime/volatile-paths.json``
    (``scope.read_volatile_paths``), validated by the same rules.
    """
    if not isinstance(value, list) or any(not isinstance(pattern, str) for pattern in value):
        raise ValidationError("volatile_paths must be an array of strings")
    for pattern in value:
        error = volatile_path_error(pattern)
        if error:
            raise ValidationError(error)


def _task(data: Mapping[str, Any]) -> None:
    _state_pair(data)
    if data.get("volatile_paths") is not None:
        _check_volatile_paths(data["volatile_paths"])
    if "execution_mode" in data or any(key in data for key in ("brief_role", "work_type", "assigned_level")):
        if data.get("execution_mode") == "DIRECT":
            raise ValidationError("INVALID_BRIEF:DIRECT_HAS_DELEGATION_FIELDS $.execution_mode: DIRECT task contracts cannot carry delegation brief fields")
        _validate_brief_admission(data)
    if not isinstance(data.get("epoch"), int) or data["epoch"] < 0:
        raise ValidationError("epoch must be a non-negative integer")
    profile = data.get("execution_profile", "fast")
    rounds = data.get("review_rounds", 0)
    if isinstance(rounds, bool) or not isinstance(rounds, int) or not 0 <= rounds <= 5:
        raise ValidationError("review_rounds must be in 0..5")
    minimum = {"fast": 0, "standard": 1, "strict": 2}[profile]
    if rounds < minimum:
        raise ValidationError(f"{profile} execution requires at least {minimum} review round(s)")
    if data.get("auto_complete") is True:
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict) or metadata.get("risk") != "low" or metadata.get("allow_auto_complete") is not True:
            raise ValidationError("auto_complete requires low risk and explicit allow_auto_complete")
    if data.get("final_review") is False:
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict) or metadata.get("risk") != "low" or metadata.get("allow_final_review_skip") is not True:
            raise ValidationError("final_review=false requires low risk and explicit allow_final_review_skip")
    budget = data.get("budget")
    if budget is not None:
        if not isinstance(budget, dict):
            raise ValidationError("budget must be an object")
        for key in ("tokens", "seconds", "rounds"):
            if key in budget and (not isinstance(budget[key], int) or isinstance(budget[key], bool) or budget[key] < 0):
                raise ValidationError(f"budget.{key} must be a non-negative integer")
    handoff = data.get("handoff")
    if handoff is not None:
        if not isinstance(handoff, dict):
            raise ValidationError("handoff must be an object")
        if handoff.get("bounded") is not True:
            raise ValidationError("handoff must be explicitly bounded")
        for key in ("remaining_rounds", "remaining_tokens"):
            if key in handoff and (not isinstance(handoff[key], int)
                                   or isinstance(handoff[key], bool)
                                   or handoff[key] < 0):
                raise ValidationError(f"handoff.{key} must be a non-negative integer")
    present = _BINDING_FIELDS.intersection(data)
    if present and present not in ({"parent_task_id"}, _BINDING_FIELDS):
        raise ValidationError("child binding fields must be supplied together")
    if present == _BINDING_FIELDS:
        _check_binding(data, data["task_id"])


_BINDING_FIELDS = {"parent_task_id", "parent_root_relpath", "parent_link_id",
                   "parent_epoch", "parent_revision", "depth"}


def _check_binding(data: Mapping[str, Any], task_id: str) -> None:
    if data["parent_task_id"] == task_id:
        raise ValidationError("child parent_task_id must differ from task_id")
    if not isinstance(data["parent_root_relpath"], str) or not data["parent_root_relpath"]:
        raise ValidationError("parent_root_relpath must be non-blank")
    relpath = data["parent_root_relpath"]
    if relpath.startswith("/") or "\\" in relpath or "\x00" in relpath or any(part in {".", ".."} for part in relpath.split("/")):
        raise ValidationError("parent_root_relpath must be a safe relative POSIX path")
    if not isinstance(data["parent_link_id"], str) or not data["parent_link_id"]:
        raise ValidationError("parent_link_id must be non-blank")
    for key in ("parent_epoch", "parent_revision", "depth"):
        if isinstance(data[key], bool) or not isinstance(data[key], int) or data[key] < 0:
            raise ValidationError(f"{key} must be a non-negative integer")
    if data["depth"] < 1:
        raise ValidationError("child depth must be at least one")


def _nonblank(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-blank string")


def _depth_confirmation(data: Mapping[str, Any]) -> None:
    allowed = {"schema", "version", "kind", "confirmed", "confirmation_id",
               "authorized_input_id", "parent_task_id", "parent_epoch",
               "parent_revision", "confirmed_depth"}
    if set(data) != allowed:
        raise ValidationError("depth confirmation fields are not exact")
    for key in ("confirmation_id", "authorized_input_id", "parent_task_id"):
        _nonblank(data.get(key), key)
    if data.get("schema") != "child-depth-confirmation" or data.get("version") != "v1":
        raise ValidationError("invalid child depth confirmation schema")
    if data.get("kind") != "explicit-current-confirmation" or data.get("confirmed") is not True:
        raise ValidationError("depth confirmation must be explicit and confirmed")
    for key in ("parent_epoch", "parent_revision", "confirmed_depth"):
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), int) or data[key] < 0:
            raise ValidationError(f"{key} must be a non-negative integer")


def _reparent_request(data: Mapping[str, Any]) -> None:
    """Validate only caller facts; the locked service supplies placement and bindings."""
    _nonblank(data["reason"], "reason")
    if "depth_confirmation" in data:
        _depth_confirmation(data["depth_confirmation"])
    for key, value in data.items():
        if key.endswith("_id"):
            _nonblank(value, key)
            if value in {".", ".."} or any(ch in value for ch in ("/", "\\", "\x00")):
                raise ValidationError(f"{key} must be an identifier, not a path")
        elif key.startswith("expected_") or key == "subtree_confirmation":
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValidationError(f"{key} must be a non-negative integer")


def _child_create_request(data: Mapping[str, Any]) -> None:
    _nonblank(data.get("request_id"), "request_id")
    _nonblank(data.get("parent_task_id"), "parent_task_id")
    if any(char in data["request_id"] for char in ("/", "\\", "\x00")):
        raise ValidationError("request_id contains an unsafe character")
    for key in ("expected_parent_epoch", "expected_parent_revision"):
        if isinstance(data.get(key), bool) or not isinstance(data.get(key), int) or data[key] < 0:
            raise ValidationError(f"{key} must be a non-negative integer")
    child = validate(data["child_contract"], "task-contract")
    if child["execution_state"] != "PENDING" or child["acceptance_state"] != "PENDING" or child["epoch"] != 0:
        raise ValidationError("child contract must start at PENDING/PENDING epoch 0")
    if child["task_id"] == data["parent_task_id"]:
        raise ValidationError("child task_id must differ from parent_task_id")
    if any(char in child["task_id"] for char in ("/", "\\", "\x00")) or child["task_id"] in {".", ".."}:
        raise ValidationError("child task_id contains an unsafe path component")
    entries = data["child_step_briefs"]
    expected = list(child.get("steps", []))
    if len(entries) != len(expected):
        raise ValidationError("child_step_briefs must exactly match child_contract.steps")
    seen: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValidationError("child_step_briefs entries must be objects")
        if set(entry) - {"step_id", "title", "objective", "execution_mode", "brief_role", "work_type", "assigned_level", "inputs", "outputs", "acceptance", "budget", "target"}:
            raise UnknownFieldError("child_step_briefs contains unknown fields")
        for key in ("step_id", "title", "objective", "execution_mode", "brief_role", "work_type", "assigned_level", "inputs", "outputs", "acceptance"):
            if key not in entry:
                raise ValidationError(f"child_step_briefs.{key} is required")
        if entry["step_id"] in seen or entry["step_id"] not in expected:
            raise ValidationError("child_step_briefs step IDs do not match child contract")
        seen.append(entry["step_id"])
        _step_brief_schema({"execution_mode": entry["execution_mode"],
                            "brief_role": entry["brief_role"],
                            "work_type": entry["work_type"],
                            "assigned_level": entry["assigned_level"],
                            "objective": entry["objective"], "inputs": entry["inputs"],
                            "outputs": entry["outputs"], "acceptance": entry["acceptance"]})
    if seen != expected:
        raise ValidationError("child_step_briefs order must match child contract steps")
    marker = data.get("depth_confirmation")
    if marker is not None:
        _depth_confirmation(marker)


def _task_location(path: Any) -> list[str]:
    _nonblank(path, "root_relpath")
    parts = path.split("/")
    if ("\\" in path or "\x00" in path or any(p in {"", ".", ".."} for p in parts)
            or len(parts) % 2 != 1 or any(p != "subtasks" for p in parts[1::2])):
        raise ValidationError("invalid task location in REPARENTED")
    return parts


def _history_endpoint(payload, side, point, task_id, attached):
    edge = payload[side + "_binding"]
    endpoint = payload[point]
    if not isinstance(edge, dict) or set(edge) != (_BINDING_FIELDS if attached else set()):
        raise ValidationError(f"REPARENTED {side}_binding does not match operation")
    if not isinstance(endpoint, dict) or set(endpoint) != {"parent_task_id", "root_relpath"}:
        raise ValidationError(f"REPARENTED {point} must identify a parent and task location")
    parts = _task_location(endpoint["root_relpath"])
    if attached:
        _nonblank(edge["parent_task_id"], "parent_task_id")
        _nonblank(edge["parent_link_id"], "parent_link_id")
        _check_binding(edge, task_id)
    if (endpoint["parent_task_id"] != edge.get("parent_task_id")
            or payload[side + "_parent_link_id"] != edge.get("parent_link_id")
            or len(parts) != 2 * edge.get("depth", 0) + 1
            or "/".join(parts[:-2]) != edge.get("parent_root_relpath", "")):
        raise ValidationError(f"REPARENTED {point} contradicts {side}_binding")
    return endpoint["root_relpath"]


def _reparented_event(data: Mapping[str, Any]) -> None:
    payload = data["payload"]
    required = {"operation", "request_id", "reason", "from", "to", "old_parent_link_id",
                "new_parent_link_id", "old_binding", "new_binding", "subtree"}
    if set(payload) != required or "step_id" in data or "attempt_id" in data:
        raise ValidationError("REPARENTED must be a task-level event with exact payload keys")
    operation = payload["operation"]
    if operation not in ("child-adopt", "child-move", "child-promote"):
        raise ValidationError("invalid REPARENTED operation")
    _reparent_request({"request_id": payload["request_id"], "child_task_id": data["task_id"],
                       "reason": payload["reason"]})
    source = _history_endpoint(payload, "old", "from", data["task_id"], operation != "child-adopt")
    target = _history_endpoint(payload, "new", "to", data["task_id"], operation != "child-promote")
    actor = data.get("actor")
    if not actor or data.get("identity") != actor:
        raise ValidationError("REPARENTED requires matching actor and identity")
    _nonblank(actor.get("session_id"), "actor.session_id")
    if payload["new_binding"]:
        identity = {"operation": operation, "request_id": payload["request_id"],
                    "child_task_id": data["task_id"], "parent_task_id": payload["to"]["parent_task_id"]}
        if (payload["new_parent_link_id"] != "child-link-" + canonical_digest(identity)[:24]
                or payload["new_parent_link_id"] == payload["old_parent_link_id"]):
            raise ValidationError("REPARENTED must bind a fresh link to the request")
    subtree = payload["subtree"]
    if (not isinstance(subtree, dict) or set(subtree) != {"count", "descendants"}
            or not isinstance(subtree["descendants"], list) or type(subtree["count"]) is not int
            or subtree["count"] != len(subtree["descendants"])):
        raise ValidationError("invalid REPARENTED subtree inventory")
    seen_ids = {data["task_id"]}
    seen_paths = set()
    for item in subtree["descendants"]:
        if not isinstance(item, dict) or set(item) != {"task_id", "old_root_relpath", "new_root_relpath"}:
            raise ValidationError("invalid REPARENTED descendant")
        _nonblank(item["task_id"], "descendant.task_id")
        old = item["old_root_relpath"]
        _task_location(old)
        if (not old.startswith(source + "/subtasks/") or item["new_root_relpath"] != target + old[len(source):]
                or old in seen_paths or item["task_id"] in seen_ids):
            raise ValidationError("inconsistent REPARENTED descendant")
        seen_paths.add(old)
        seen_ids.add(item["task_id"])


def _placement_event(data):
    body = data["payload"]
    kind = data["event_type"]
    if not data.get("actor") or data.get("actor") != data.get("identity") or {"step_id", "attempt_id"} & data.keys():
        raise ValidationError("invalid placement identity")
    _nonblank(data["actor"].get("session_id"), "actor.session_id")
    common = {"operation", "request_id", "reason", "moving_task_id"}
    if not common <= body.keys() or body["operation"] not in ("child-adopt", "child-move", "child-promote", "task-relocate", "child-rename"):
        raise ValidationError("invalid placement operation")
    _reparent_request({key: body[key] for key in common})
    if kind == "SUBTREE_RELOCATED":
        if set(body) != common | {"old_binding", "new_binding", "old_root_relpath", "new_root_relpath"}:
            raise ValidationError("invalid relocation payload")
        top = body["moving_task_id"] == data["task_id"]
        rename = body["operation"] == "child-rename"
        if top and body["operation"] != "task-relocate" and not rename:
            raise ValidationError("top-level relocation cannot change parent")
        if rename and body["old_root_relpath"] == body["new_root_relpath"]:
            raise ValidationError("child-rename must change the task location")
        bound = not top or rename
        for side in ("old", "new"):
            edge = body[side + "_binding"]
            parts = _task_location(body[side + "_root_relpath"])
            if not isinstance(edge, dict) or set(edge) != (_BINDING_FIELDS if bound else set()):
                raise ValidationError("invalid relocation binding")
            if bound:
                _check_binding(edge, data["task_id"])
            if len(parts) != 2 * edge.get("depth", 0) + 1 or "/".join(parts[:-2]) != edge.get("parent_root_relpath", ""):
                raise ValidationError("inconsistent relocation depth or parent")
        if rename and top and body["old_binding"] != body["new_binding"]:
            raise ValidationError("child-rename keeps the edge and changes only the location")
        if any(body["old_binding"].get(k) != body["new_binding"].get(k)
               for k in _BINDING_FIELDS - {"depth", "parent_root_relpath"}):
            raise ValidationError("relocation cannot change an existing edge")
        return
    attaching = kind == "CHILD_ATTACHED"
    if (set(body) != common | {"parent", "child", "parent_link_id", "child_event_digest"}
            or body["operation"] not in ("child-move", "child-adopt" if attaching else "child-promote")):
        raise ValidationError("invalid change of edge")
    parent, child = body["parent"], body["child"]
    if (not isinstance(parent, dict) or not isinstance(child, dict)
            or set(parent) != {"task_id", "root_relpath", "epoch", "revision_before", "revision_after"}
            or set(child) != {"task_id", "root_relpath", "depth"}
            or child["task_id"] != body["moving_task_id"] or child["task_id"] == data["task_id"]
            or parent["task_id"] != data["task_id"] or parent["epoch"] != data["epoch"]
            or any(type(parent[k]) is not int or parent[k] < 0 for k in ("epoch", "revision_before", "revision_after"))
            or parent["revision_after"] != parent["revision_before"] + 1
            or type(child["depth"]) is not int or len(_task_location(child["root_relpath"])) != 2 * child["depth"] + 1
            or _task_location(child["root_relpath"])[:-2] != _task_location(parent["root_relpath"])):
        raise ValidationError("invalid placement edge or CAS")
    _nonblank(body["parent_link_id"], "parent_link_id")
    if not isinstance(body["child_event_digest"], str) or len(body["child_event_digest"]) != 64:
        raise ValidationError("invalid child event digest")


def _runtime_event(data: Mapping[str, Any]) -> None:
    if data["event_type"] in {"CHILD_ATTACHED", "CHILD_DETACHED", "SUBTREE_RELOCATED"}:
        return _placement_event(data)
    if data["event_type"] == "REPARENTED":
        _reparented_event(data)
    elif data["event_type"] == "CHILD_CREATED":
        _child_created_event(data)


def _child_created_event(data: Mapping[str, Any]) -> None:
    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise ValidationError("CHILD_CREATED payload must be an object")
    required = {"operation", "request_id", "parent_link_id", "parent", "child",
                "child_contract_digest", "depth_confirmation"}
    if set(payload) != required:
        raise ValidationError("CHILD_CREATED payload keys are not exact")
    if payload["operation"] != "child-create":
        raise ValidationError("CHILD_CREATED operation must be child-create")
    _nonblank(payload["request_id"], "request_id")
    _nonblank(payload["parent_link_id"], "parent_link_id")
    for name in ("parent", "child"):
        if not isinstance(payload[name], dict):
            raise ValidationError(f"CHILD_CREATED {name} must be an object")
    parent_keys = {"task_id", "root_relpath", "epoch", "revision_before", "revision_after"}
    child_keys = {"task_id", "root_relpath", "epoch", "depth", "contract_digest",
                  "created_event_digest", "created_event_source_digest"}
    if set(payload["parent"]) != parent_keys or set(payload["child"]) != child_keys:
        raise ValidationError("CHILD_CREATED binding keys are not exact")
    _nonblank(payload["request_id"], "request_id")
    for value, field in ((payload["parent"]["task_id"], "parent.task_id"),
                         (payload["parent"]["root_relpath"], "parent.root_relpath"),
                         (payload["child"]["task_id"], "child.task_id"),
                         (payload["child"]["root_relpath"], "child.root_relpath")):
        _nonblank(value, field)
    for value, field in ((payload["parent"]["epoch"], "parent.epoch"),
                         (payload["parent"]["revision_before"], "parent.revision_before"),
                         (payload["parent"]["revision_after"], "parent.revision_after"),
                         (payload["child"]["epoch"], "child.epoch"),
                         (payload["child"]["depth"], "child.depth")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValidationError(f"{field} must be a non-negative integer")
    for value, field in ((payload["child"]["contract_digest"], "child.contract_digest"),
                         (payload["child"]["created_event_digest"], "child.created_event_digest"),
                         (payload["child"]["created_event_source_digest"], "child.created_event_source_digest"),
                         (payload["child_contract_digest"], "child_contract_digest")):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValidationError(f"{field} must be a lowercase SHA-256 digest")
    if payload["child"]["depth"] < 1:
        raise ValidationError("CHILD_CREATED child depth must be at least one")
    if payload["parent"]["revision_after"] != payload["parent"]["revision_before"] + 1:
        raise ValidationError("CHILD_CREATED revision must advance exactly once")
    if payload["depth_confirmation"] is not None:
        _depth_confirmation(payload["depth_confirmation"])


def _receipt(data: Mapping[str, Any]) -> None:
    if data.get("kind") != "child-create":
        return
    result = data.get("result")
    if not isinstance(result, dict):
        raise ValidationError("child-create receipt result must be an object")
    required = {"ok", "operation", "event_type", "request_id", "parent", "child",
                "parent_link_id", "parent_cas", "depth_confirmation", "readback"}
    if (set(result) != required or result.get("ok") is not True
            or result.get("operation") != "child-create"
            or result.get("event_type") != "CHILD_CREATED"):
        raise ValidationError("child-create receipt result keys or operation are invalid")
    parent = result["parent"]
    child = result["child"]
    cas = result["parent_cas"]
    readback = result["readback"]
    if not all(isinstance(value, dict) for value in (parent, child, cas, readback)):
        raise ValidationError("child-create receipt bindings must be objects")
    if set(parent) != {"task_id", "root_relpath", "epoch", "revision_before", "revision_after", "event_digest", "event_source_digest"}:
        raise ValidationError("child-create receipt parent binding keys are not exact")
    if set(child) != {"task_id", "root_relpath", "epoch", "depth", "contract_digest", "created_event_digest", "created_event_source_digest", "bootstrap_receipt_id"}:
        raise ValidationError("child-create receipt child binding keys are not exact")
    if set(cas) != {"expected_epoch", "expected_revision", "observed_epoch", "observed_revision"}:
        raise ValidationError("child-create receipt CAS keys are not exact")
    if set(readback) != {"parent_snapshot_id", "child_snapshot_id", "binding_verified"} or readback["binding_verified"] is not True:
        raise ValidationError("child-create receipt readback binding is invalid")
    if data.get("task_id") != parent.get("task_id") or data.get("epoch") != parent.get("epoch"):
        raise ValidationError("child-create receipt envelope must bind the parent")
    for value, field in ((result["request_id"], "request_id"), (result["parent_link_id"], "parent_link_id"),
                         (parent["task_id"], "parent.task_id"), (child["task_id"], "child.task_id"),
                         (child["bootstrap_receipt_id"], "child.bootstrap_receipt_id")):
        _nonblank(value, field)
    for value, field in ((parent["epoch"], "parent.epoch"), (parent["revision_before"], "parent.revision_before"),
                         (parent["revision_after"], "parent.revision_after"), (child["epoch"], "child.epoch"),
                         (child["depth"], "child.depth"), (cas["expected_epoch"], "parent_cas.expected_epoch"),
                         (cas["expected_revision"], "parent_cas.expected_revision"), (cas["observed_epoch"], "parent_cas.observed_epoch"),
                         (cas["observed_revision"], "parent_cas.observed_revision")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValidationError(f"{field} must be a non-negative integer")
    if parent["revision_after"] != parent["revision_before"] + 1:
        raise ValidationError("child-create receipt parent revision must advance exactly once")
    if (cas["expected_epoch"], cas["expected_revision"]) != (cas["observed_epoch"], cas["observed_revision"]):
        raise ValidationError("child-create receipt CAS readback differs from expected snapshot")
    for value, field in ((parent["event_digest"], "parent.event_digest"), (parent["event_source_digest"], "parent.event_source_digest"),
                         (child["contract_digest"], "child.contract_digest"), (child["created_event_digest"], "child.created_event_digest"),
                         (child["created_event_source_digest"], "child.created_event_source_digest"),
                         (readback["parent_snapshot_id"], "readback.parent_snapshot_id"), (readback["child_snapshot_id"], "readback.child_snapshot_id")):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValidationError(f"{field} must be a lowercase SHA-256 digest")
    if result["depth_confirmation"] is not None:
        _depth_confirmation(result["depth_confirmation"])


def _brief_item(value: Any, path: str) -> None:
    """Reject values that carry no executable input/output meaning."""
    if value is None:
        raise ValidationError(f"{path}: empty item is not allowed")
    if isinstance(value, str) and not value.strip():
        raise ValidationError(f"{path}: blank item is not allowed")
    if isinstance(value, (list, dict)) and not value:
        raise ValidationError(f"{path}: empty item is not allowed")


def _step_brief(data: Mapping[str, Any]) -> None:
    """Require a semantically executable, non-placeholder step brief."""
    objective = data.get("objective")
    if not isinstance(objective, str) or not objective.strip():
        raise ValidationError("$.objective: a non-blank objective is required")
    for key in ("inputs", "outputs", "acceptance"):
        values = data.get(key)
        if not isinstance(values, list) or not values:
            raise ValidationError(f"$.{key}: at least one non-empty item is required")
        for index, value in enumerate(values):
            _brief_item(value, f"$.{key}[{index}]")


def _validate_brief_admission(data: Mapping[str, Any]) -> None:
    """Validate the bounded mode/role/level contract before runtime writes."""
    mode = data.get("execution_mode")
    role = data.get("brief_role")
    work_type = data.get("work_type")
    level = data.get("assigned_level")
    if mode not in BRIEF_MODES:
        raise ValidationError(
            f"INVALID_BRIEF:EXECUTION_MODE_REQUIRED $.execution_mode: expected FLAT or HIERARCHICAL"
        )
    if not isinstance(role, dict):
        raise ValidationError("INVALID_BRIEF:BRIEF_ROLE_SHAPE $.brief_role: expected an object")
    unit_kind = role.get("unit_kind")
    terminal = role.get("terminal")
    if unit_kind not in ("track", "deliverable"):
        raise ValidationError("INVALID_BRIEF:BRIEF_ROLE_UNIT_KIND $.brief_role.unit_kind: expected track or deliverable")
    if not isinstance(terminal, bool):
        raise ValidationError("INVALID_BRIEF:BRIEF_ROLE_TERMINAL $.brief_role.terminal: expected boolean")
    if work_type not in BRIEF_WORK_TYPES:
        raise ValidationError("INVALID_BRIEF:WORK_TYPE_UNSUPPORTED $.work_type: unsupported work type")
    if level not in ("L1", "L2"):
        raise ValidationError("INVALID_BRIEF:ASSIGNED_LEVEL_INVALID $.assigned_level: expected L1 or L2")
    combination = (mode, unit_kind, terminal, level)
    if combination not in BRIEF_ROLE_COMBINATIONS:
        raise ValidationError(
            "INVALID_BRIEF:EXECUTION_COMBINATION "
            "$.execution_mode, $.brief_role, $.assigned_level: unsupported combination"
        )
    if (unit_kind, terminal) not in WORK_TYPE_BRIEF_ROLES[work_type]:
        raise ValidationError(
            f"INVALID_BRIEF:WORK_TYPE_BRIEF_ROLE_UNSUPPORTED $.work_type, $.brief_role: "
            f"{work_type} does not support {unit_kind}/{terminal}"
        )


def _step_brief_schema(data: Mapping[str, Any]) -> None:
    _validate_brief_admission(data)
    _state_pair(data)
    _step_brief(data)


def _handoff(data: Mapping[str, Any]) -> None:
    for key in ("remaining_rounds", "remaining_tokens"):
        if not isinstance(data.get(key), int) or isinstance(data.get(key), bool) or data[key] < 0:
            raise ValidationError(f"{key} must be a non-negative integer")
    if data.get("bounded") is not True:
        raise ValidationError("handoff-budget records must be bounded")


def _path(data: Mapping[str, Any]) -> None:
    for key in ("path", "target_path", "read_path", "write_path"):
        value = data.get(key)
        if isinstance(value, str) and _PATH_RE.search(value):
            raise ValidationError(f"{key}: path escape or NUL is not allowed")
    for key in ("read_paths", "write_paths"):
        values = data.get(key)
        if values is not None:
            for value in values:
                if _PATH_RE.search(value):
                    raise ValidationError(f"{key}: path escape or NUL is not allowed")


def _typed_target(data: Mapping[str, Any]) -> None:
    _path(data)
    if data.get("operation") == "reparent" and (
            data.get("target_type") != "directory" or data.get("capability") != "task.write"
            or data.get("scope") != "task-subtasks" or not data.get("path", "").startswith("/")):
        raise ValidationError("reparent requires an absolute task-subtasks directory and task.write")
    if data.get("target_type") == "file" and not data.get("path", "").startswith("/"):
        raise ValidationError("file target path must be absolute")


def _dispatch(data: Mapping[str, Any]) -> None:
    if data.get("role") not in ROLES:
        raise ValidationError("role must be author or reviewer")
    if not 0 <= data.get("review_round", 0) <= 5:
        raise ValidationError("review_round must be in 0..5")
    pairs = (("author_process_id", "reviewer_process_id"),
             ("author_session_id", "reviewer_session_id"),
             ("author_dispatch_id", "reviewer_dispatch_id"))
    for author_key, reviewer_key in pairs:
        if data.get(author_key) and data.get(author_key) == data.get(reviewer_key):
            raise ValidationError(f"{author_key} and {reviewer_key} must differ")


def _command(data: Mapping[str, Any]) -> None:
    # Every registry row is a planned structural contract.  Runtime
    # availability is a separate fact; it must never be encoded by inverting
    # the meaning of ``planned``.
    if data.get("planned") is not True:
        raise ValidationError("command contracts must be planned structural records")
    if data.get("implemented") is not data.get("cli_available"):
        raise ValidationError("implemented and cli_available are inconsistent")
    if "implementation" in data:
        expected = "IMPLEMENTED" if data.get("implemented") else "NOT_IMPLEMENTED"
        if data.get("implementation") != expected:
            raise ValidationError("implementation status does not match implemented")
    receipt_kind = data.get("receipt_kind", "")
    if receipt_kind and receipt_kind not in RECEIPT_KINDS:
        raise ValidationError(f"unsupported receipt kind: {receipt_kind}")
    _path(data)


def _result(data: Mapping[str, Any]) -> None:
    if data.get("ok") is True and data.get("error_code") is not None:
        raise ValidationError("successful result cannot carry error_code")
    if data.get("ok") is False and not data.get("error_code"):
        raise ValidationError("failed result requires error_code")
    if data.get("code") == "INVALID_BRIEF":
        if not isinstance(data.get("reason_code"), str) or not data["reason_code"].strip():
            raise ValidationError("INVALID_BRIEF requires a stable reason_code")
        paths = data.get("conflicting_paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(path, str) and path for path in paths):
            raise ValidationError("INVALID_BRIEF requires non-empty conflicting_paths")


_TEXT = _field("string")
_ID = _field("string")
_DIGEST = _field("string")


def _definitions() -> tuple[SchemaDefinition, ...]:
    defs: list[SchemaDefinition] = []
    defs.append(SchemaDefinition("task-contract", "v1", _common({
        "task_id": _ID, "title": _TEXT, "description": _TEXT,
        "execution_mode": _field("string"),
        "brief_role": _field("object", fields={
            "unit_kind": _field("string"),
            "terminal": _field("boolean"),
        }),
        "work_type": _field("string"),
        "assigned_level": _field("string"),
        "execution_state": _field("string", enum=EXECUTION),
        "acceptance_state": _field("string", enum=ACCEPTANCE),
        "epoch": _field("integer"), "auto_complete": _field("boolean"),
        "execution_profile": _field("string", enum=("fast", "standard", "strict")),
        "review_rounds": _field("integer"), "final_review": _field("boolean"),
        "parent_task_id": _ID, "parent_root_relpath": _TEXT, "parent_link_id": _ID,
        "parent_epoch": _field("integer"), "parent_revision": _field("integer"),
        "depth": _field("integer"), "continues_from": _ID, "source_task_id": _ID,
        "source_epoch": _field("integer"), "source_artifact_digest": _DIGEST,
        "steps": _arr(_ID),
        "metadata": _field("object"), "budget": _field("object"),
        "handoff": _field("object"),
        "volatile_paths": _arr(_TEXT),
    }, ("task_id", "execution_state", "acceptance_state", "epoch", "auto_complete")), _task))
    defs.append(SchemaDefinition("step-brief", "v1", _common({
        "task_id": _ID, "step_id": _ID, "title": _TEXT,
        "objective": _field("string", True),
        "execution_mode": _field("string", True),
        "brief_role": _field("object", True, fields={
            "unit_kind": _field("string", True),
            "terminal": _field("boolean", True),
        }),
        "work_type": _field("string", True),
        "assigned_level": _field("string", True),
        "inputs": _field("array", True, items=_any()),
        "outputs": _field("array", True, items=_any()),
        "acceptance": _field("array", True, items=_TEXT),
        "execution_state": _field("string", enum=EXECUTION),
        "acceptance_state": _field("string", enum=ACCEPTANCE), "epoch": _field("integer"),
        "budget": _field("object"), "target": _field("object"),
    }, ("task_id", "step_id", "title", "epoch")), _step_brief_schema))
    defs.append(SchemaDefinition("runtime-state", "v1", _common({
        "task_id": _ID, "step_id": _ID, "epoch": _field("integer"),
        "execution_state": _field("string", enum=EXECUTION),
        "acceptance_state": _field("string", enum=ACCEPTANCE),
        "revision": _field("integer"), "blockers": _arr(_TEXT), "open_todos": _arr(_TEXT),
        "attempt_id": _ID, "dispatch_id": _ID, "attempt": _field("object"), "identity": _field("object"),
    }, ("task_id", "epoch", "execution_state", "acceptance_state")), _state_pair))
    defs.append(SchemaDefinition("runtime-event", "v1", _common({
        "event_id": _ID, "task_id": _ID, "step_id": _ID, "epoch": _field("integer"),
        "event_type": _field("string", enum=("CREATED", "CHILD_CREATED", "REPARENTED", "CHILD_ATTACHED", "CHILD_DETACHED", "SUBTREE_RELOCATED", "DISPATCHED", "ACCEPTED", "EXECUTION_RECORDED", "REVIEW_RECORDED", "REVISION_REQUESTED", "FINAL_REVIEW_RECORDED", "BLOCKED", "REOPENED", "CONTINUED", "ABANDONED", "SUPERSEDED", "RECOVERY")),
        "occurred_at": _TEXT, "actor": _field("object"), "payload": _field("object"),
        "source_digest": _DIGEST, "attempt_id": _ID, "identity": _field("object"),
        "evidence": _arr(_any()),
    }, ("event_id", "task_id", "epoch", "event_type", "occurred_at", "payload", "source_digest")), _runtime_event))
    defs.append(SchemaDefinition("receipt", "v1", _common({
        "receipt_id": _ID, "task_id": _ID, "step_id": _ID, "epoch": _field("integer"),
        "kind": _field("string", enum=RECEIPT_KINDS),
        "result": _field("object"), "digest": _DIGEST, "source_digest": _DIGEST,
        "readback_digest": _DIGEST, "created_at": _TEXT, "attempt_id": _ID,
        "identity": _field("object"),
    }, ("receipt_id", "task_id", "epoch", "kind", "result", "digest", "source_digest", "created_at")), _receipt))
    defs.append(SchemaDefinition("child-create-request", "v1", _common({
        "request_id": _ID, "parent_task_id": _ID,
        "expected_parent_epoch": _field("integer"), "expected_parent_revision": _field("integer"),
        "child_contract": _field("object", True), "child_step_briefs": _arr(_field("object", True)),
        "depth_confirmation": _field("object", nullable=True),
    }, ("request_id", "parent_task_id", "expected_parent_epoch", "expected_parent_revision",
        "child_contract", "child_step_briefs")), _child_create_request))
    for operation in ("child-adopt", "child-move", "child-promote", "task-relocate"):
        fields = {
            "request_id": _ID, "child_task_id": _ID, "reason": _TEXT,
            "expected_child_epoch": _field("integer"), "expected_child_revision": _field("integer"),
        }
        if operation in ("child-move", "child-promote"):
            fields.update(expected_source_parent_epoch=_field("integer"),
                          expected_source_parent_revision=_field("integer"))
        if operation in ("child-adopt", "child-move"):
            fields.update(target_parent_task_id=_ID, expected_target_parent_epoch=_field("integer"),
                          expected_target_parent_revision=_field("integer"))
        required = tuple(fields)
        fields["subtree_confirmation"] = _field("integer")
        if operation in ("child-adopt", "child-move"):
            fields["depth_confirmation"] = _field("object")
        defs.append(SchemaDefinition(f"{operation}-request", "v1", _common(fields, required),
                                     _reparent_request))
    # child-rename derives the new basename server-side: the request carries
    # caller facts only (identity, reason, child and parent CAS, subtree count).
    defs.append(SchemaDefinition("child-rename-request", "v1", _common({
        "request_id": _ID, "child_task_id": _ID, "reason": _TEXT,
        "expected_child_epoch": _field("integer"), "expected_child_revision": _field("integer"),
        "expected_parent_epoch": _field("integer"), "expected_parent_revision": _field("integer"),
        "subtree_confirmation": _field("integer"),
    }, ("request_id", "child_task_id", "reason", "expected_child_epoch", "expected_child_revision",
        "expected_parent_epoch", "expected_parent_revision")), _reparent_request))
    defs.append(SchemaDefinition("evidence", "v1", _common({
        "evidence_id": _ID, "task_id": _ID, "step_id": _ID, "epoch": _field("integer"),
        "kind": _field("string", enum=("artifact", "readback", "test", "review", "command")),
        "path": _field("string"), "digest": _DIGEST, "readback_digest": _DIGEST,
        "attempt_id": _ID, "receipt_id": _ID, "media_type": _TEXT, "description": _TEXT, "captured_at": _TEXT,
        "identity": _field("object"),
    }, ("evidence_id", "task_id", "epoch", "kind", "path", "digest", "readback_digest")), _path))
    defs.append(SchemaDefinition("typed-target", "v1", _common({
        "target_type": _field("string", enum=("file", "directory", "task", "step", "external")),
        "path": _field("string"), "operation": _field("string", enum=("read", "create", "update", "append", "delete", "reparent")),
        "capability": _TEXT, "scope": _field("string"), "canonicalization": _TEXT,
    }, ("target_type", "path", "operation")), _typed_target))
    defs.append(SchemaDefinition("yolo-dispatch", "v1", _common({
        "dispatch_id": _ID, "task_id": _ID, "step_id": _ID, "epoch": _field("integer"),
        "role": _field("string", enum=ROLES), "session_id": _ID, "process_id": _ID,
        "author_process_id": _ID, "reviewer_process_id": _ID,
        "author_session_id": _ID, "reviewer_session_id": _ID,
        "author_dispatch_id": _ID, "reviewer_dispatch_id": _ID,
        "provider": _TEXT, "model": _TEXT, "budget": _field("object"),
        "review_round": _field("integer"), "source_digest": _DIGEST,
        "handoff_id": _ID,
    }, ("task_id", "epoch", "role", "session_id", "process_id", "provider", "model", "budget")), _dispatch))
    defs.append(SchemaDefinition("handoff-budget", "v1", _common({
        "handoff_id": _ID, "task_id": _ID, "epoch": _field("integer"),
        "reason": _field("string", enum=("TIMEOUT", "BUDGET_EXHAUSTED", "BLOCKED", "REVIEW_PENDING")),
        "remaining_rounds": _field("integer"), "remaining_tokens": _field("integer"),
        "deadline": _TEXT, "next_action": _TEXT, "bounded": _field("boolean"),
    }, ("handoff_id", "task_id", "epoch", "reason", "bounded")), _handoff))
    defs.append(SchemaDefinition("error-result", "v1", _common({
        "ok": _field("boolean"), "code": _field("string"), "error_code": _field("string", nullable=True),
        "reason_code": _field("string", nullable=True), "conflicting_paths": _arr(_TEXT),
        "message": _TEXT, "details": _field("object"), "artifact_refs": _arr(_TEXT), "evidence": _arr(_any()),
        "write_set": _arr(_any()), "mutation_applied": _field("boolean"), "readback": _field("boolean"),
        "exit_code": _field("integer"),
    }, ("ok", "message", "details", "artifact_refs", "mutation_applied", "exit_code")), _result))
    defs.append(SchemaDefinition("command-contract", "v1", _common({
        "command": _TEXT, "name": _TEXT, "aliases": _arr(_TEXT),
        "implementation": _field("string", enum=("IMPLEMENTED", "NOT_IMPLEMENTED")),
        "planned": _field("boolean"), "implemented": _field("boolean"),
        "cli_available": _field("boolean"),
        "args": _field("object"), "read_paths": _arr(_TEXT), "write_paths": _arr(_TEXT),
        "mode": _field("string", enum=("Q", "W", "P")), "errors": _arr(_TEXT),
        "receipt_kind": _TEXT, "event_type": _TEXT,
        "projection_only": _field("boolean"), "canonical_event": _field("boolean"),
        "idempotency": _TEXT,
        "lock": _field("boolean"), "cas": _field("boolean"), "readback": _field("boolean"),
        "pre_digest": _field("boolean"), "post_digest": _field("boolean"),
        "mutation_applied": _field("boolean"), "allowlist": _arr(_TEXT),
        "legacy": _TEXT,
        "input": _field("object"), "output": _field("object"),
        "exit_codes": _field("object"), "pipeline": _arr(_TEXT),
    }, ("command", "planned", "implemented", "cli_available", "args", "read_paths", "write_paths", "mode", "errors")), _command))
    defs.append(SchemaDefinition("runtime-result", "v1", _common({
        "ok": _field("boolean"), "command": _TEXT, "mode": _field("string", enum=("Q", "W", "P")),
        "code": _TEXT, "error_code": _field("string", nullable=True), "message": _TEXT,
        "mutation_applied": _field("boolean"), "readback": _field("boolean"),
        "exit_code": _field("integer"), "write_set": _arr(_any()),
        "pre_digest": _DIGEST, "post_digest": _DIGEST, "details": _field("object"),
        "artifact_refs": _arr(_TEXT), "evidence": _arr(_any()), "snapshot": _field("object"),
        "state": _field("object"), "event": _field("object"), "receipt": _field("object"),
        "eligible": _field("boolean"), "report": _field("object"), "reports": _arr(_any()),
    }, ("ok", "command", "mutation_applied", "readback", "exit_code")), _result))
    return tuple(defs)


_ALL_DEFINITIONS = _definitions()
_RUNTIME_RESULT = next(d for d in _ALL_DEFINITIONS if d.schema_id == "runtime-result/v1")
# Keep the public Phase 1 registry stable for existing fixture consumers. The
# generated runtime result is still available through get_schema/validate, but
# is not a source-authority artifact schema.
SCHEMA_REGISTRY: dict[str, SchemaDefinition] = {
    d.schema_id: d for d in _ALL_DEFINITIONS if d.schema_id != "runtime-result/v1"
}


def register_schema(schema: SchemaDefinition) -> None:
    if not _SCHEMA_RE.match(schema.schema_id):
        raise SchemaError(f"invalid schema id: {schema.schema_id}")
    if schema.schema_id in SCHEMA_REGISTRY:
        raise SchemaError(f"schema already registered: {schema.schema_id}")
    SCHEMA_REGISTRY[schema.schema_id] = schema


def list_schemas() -> tuple[str, ...]:
    return tuple(sorted(SCHEMA_REGISTRY))


def get_schema(name: str, version: str = "v1") -> SchemaDefinition:
    key = name if "/" in name else f"{name}/{version}"
    if key == "runtime-result/v1":
        return _RUNTIME_RESULT
    try:
        return SCHEMA_REGISTRY[key]
    except KeyError as exc:
        raise SchemaError(f"unknown schema: {key}") from exc


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate key: {key}")
        result[key] = value
    return result


def parse_json(text: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=lambda x: (_ for _ in ()).throw(SchemaError(f"invalid constant: {x}")))
    except SchemaError:
        raise
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SchemaError(f"invalid JSON: {exc}") from exc


def _scalar(text: str) -> Any:
    value = text.strip()
    if not value:
        return None
    if value.startswith(("{", "[")):
        return parse_json(value)
    if value[0:1] in ("'", '"'):
        try:
            return json.loads(value) if value[0] == '"' else value[1:-1].replace("''", "'")
        except Exception as exc:
            raise SchemaError(f"invalid quoted scalar: {value}") from exc
    low = value.lower()
    if low in ("null", "~"): return None
    if low in ("true", "false"): return low == "true"
    if re.fullmatch(r"[-+]?\d+", value): return int(value)
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?", value): return float(value)
    if " #" in value: value = value.split(" #", 1)[0].rstrip()
    return value


def parse_yaml(text: str) -> Any:
    """Parse the contract YAML subset with duplicate-key detection."""
    lines = []
    for number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[:len(raw)-len(raw.lstrip())]:
            raise SchemaError(f"YAML line {number}: tabs are not valid indentation")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped == "---": continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, stripped, number))
    if not lines: return None

    def parse_block(index: int, indent: int):
        if index >= len(lines) or lines[index][0] != indent:
            raise SchemaError(f"YAML indentation near line {lines[index][2] if index < len(lines) else '?'}")
        is_list = lines[index][1].startswith("-")
        obj: Any = [] if is_list else {}
        while index < len(lines) and lines[index][0] == indent:
            _, content, number = lines[index]
            if is_list:
                if not content.startswith("-"):
                    raise SchemaError(f"YAML line {number}: mixed map/list")
                rest = content[1:].strip(); index += 1
                if not rest:
                    if index >= len(lines) or lines[index][0] <= indent: raise SchemaError(f"YAML line {number}: missing list value")
                    value, index = parse_block(index, lines[index][0]); obj.append(value); continue
                if ":" in rest and not rest.startswith(("'", '"')):
                    key, tail = rest.split(":", 1); key = key.strip()
                    if not key: raise SchemaError(f"YAML line {number}: empty key")
                    item = {key: _scalar(tail)} if tail.strip() else {key: None}
                    if index < len(lines) and lines[index][0] > indent:
                        child, index = parse_block(index, lines[index][0])
                        if item[key] is None: item[key] = child
                        elif isinstance(child, dict):
                            overlap = set(item) & set(child)
                            if overlap:
                                raise DuplicateKeyError(
                                    f"duplicate key: {min(overlap)}"
                                )
                            item.update(child)
                        else: raise SchemaError(f"YAML line {number}: invalid continuation")
                    obj.append(item)
                else: obj.append(_scalar(rest))
            else:
                if content.startswith("-") or ":" not in content:
                    raise SchemaError(f"YAML line {number}: expected key")
                key, tail = content.split(":", 1); key = key.strip()
                if not key or key in obj: raise DuplicateKeyError(f"duplicate key: {key}")
                tail = tail.strip(); index += 1
                if tail: obj[key] = _scalar(tail)
                elif index < len(lines) and lines[index][0] > indent:
                    obj[key], index = parse_block(index, lines[index][0])
                else: obj[key] = None
        return obj, index
    value, index = parse_block(0, lines[0][0])
    if index != len(lines): raise SchemaError(f"YAML unexpected indentation near line {lines[index][2]}")
    return value


def _validate(value: Any, field: Field, path: str) -> None:
    if value is None:
        if field.nullable: return
        raise ValidationError(f"{path}: null is not allowed")
    expected = field.type
    okay = (expected == "any" or (expected == "string" and isinstance(value, str)) or
            (expected == "integer" and isinstance(value, int) and not isinstance(value, bool)) or
            (expected == "number" and isinstance(value, (int, float)) and not isinstance(value, bool)) or
            (expected == "boolean" and isinstance(value, bool)) or
            (expected == "object" and isinstance(value, dict)) or
            (expected == "array" and isinstance(value, list)))
    if not okay: raise ValidationError(f"{path}: expected {expected}")
    if field.enum is not None and value not in field.enum: raise ValidationError(f"{path}: invalid enum value {value!r}")
    if expected == "object" and field.fields is not None:
        unknown = set(value) - set(field.fields)
        if unknown: raise UnknownFieldError(f"{path}: unknown field(s): {', '.join(sorted(unknown))}")
        for key, subfield in field.fields.items():
            if subfield.required and key not in value: raise ValidationError(f"{path}.{key}: required")
            if key in value: _validate(value[key], subfield, f"{path}.{key}")
    if expected == "array" and field.items is not None:
        for i, item in enumerate(value): _validate(item, field.items, f"{path}[{i}]")


def validate(data: Any, schema: str | SchemaDefinition, version: str = "v1") -> dict[str, Any]:
    definition = schema if isinstance(schema, SchemaDefinition) else get_schema(schema, version)
    if not isinstance(data, dict): raise ValidationError("$: expected object")
    if definition.name == "task-contract":
        data = dict(data)
        data.setdefault("execution_profile", "fast")
        data.setdefault("review_rounds", 0)
        data.setdefault("final_review", True)
        data.setdefault("auto_complete", False)
    _validate(data, _field("object", fields=definition.fields), "$" )
    expected_id = definition.name
    if data.get("schema") != expected_id: raise ValidationError(f"$.schema: expected {expected_id!r}")
    if data.get("version") != definition.version: raise ValidationError(f"$.version: expected {definition.version!r}")
    if definition.validator: definition.validator(data)
    return data


def parse_document(text: str, schema: str | SchemaDefinition, *, format: str | None = None,
                   source_path: str | None = None, version: str = "v1") -> dict[str, Any]:
    fmt = (format or ("json" if (source_path or "").lower().endswith(".json") else "yaml")).lower()
    if fmt not in ("json", "yaml", "yml"): raise SchemaError(f"unsupported format: {fmt}")
    data = parse_json(text) if fmt == "json" else parse_yaml(text)
    return validate(data, schema, version)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    payload = value if isinstance(value, (bytes, bytearray)) else canonical_json(value).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
