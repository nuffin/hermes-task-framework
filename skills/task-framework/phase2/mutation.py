"""Guarded Phase 2 mutation service.

This service is additive and intentionally does not replace legacy task entry
points.  It performs all validation before taking the runtime writer lock and
uses the runtime event store as the state mutation boundary.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from .contracts import exit_code_for, result_exit
from .receipts import ReceiptStore, build_receipt, error_result
from .runtime import (
    CASConflictError,
    EventStore,
    MetadataIntegrityError,
    StaleEpochError,
    _atomic_write,
    assert_safe_path,
    _guarded_path,
    bootstrap_task,
    content_digest,
    file_lock,
    readback_runtime,
    readback_child_binding,
    RuntimeIntegrityError,
    task_directory_name,
    _INDEX_RECOVERY_CAPABILITY,
    _INDEX_RECOVERY_REASON,
    _is_index_stale_reason,
    _recovery_evidence_authorized,
)
from .validator import (
    validate_document,
    validate_policy,
    validate_typed_target,
)
from .source_rebaseline import source_drift, source_drift_details
from scope import iter_scoped_paths


class EventCommittedError(OSError):
    """An append succeeded but transaction finalization did not."""


class MutationRejected(RuntimeError):
    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


def _target_gate(root: Path, target: Mapping[str, Any] | None) -> None:
    if target is None:
        return
    try:
        value = validate_typed_target(target)
    except Exception as exc:
        raise MutationRejected("TARGET_NOT_AUTHORIZED", str(exc)) from exc
    path = value.get("path")
    if path:
        raw = Path(path).expanduser()
        candidate = (raw if raw.is_absolute() else root / raw).resolve()
        cursor = raw if raw.is_absolute() else root / raw
        while cursor != cursor.parent:
            if cursor.is_symlink():
                raise MutationRejected("TARGET_NOT_AUTHORIZED", "typed target symlink is not writable")
            cursor = cursor.parent
        try:
            candidate.relative_to(root.resolve())
        except ValueError as exc:
            raise MutationRejected("PATH_ESCAPE", "typed target escapes task root") from exc


def _now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _reject_scoped_symlink(path: Path, *, operation: str) -> bool:
    """Reject opaque scope entries before any metadata or byte operation."""
    if path.is_symlink():
        raise RuntimeIntegrityError(f"symlink {operation} entry refused: {path}")
    return True


def _actor(value: Mapping[str, Any] | None) -> dict[str, Any]:
    actor = dict(value or {})
    if not actor.get("session_id"):
        raise MutationRejected("IDENTITY_MISMATCH", "session_id is required")
    if actor.get("dispatch_id") is not None and not isinstance(actor.get("dispatch_id"), str):
        raise MutationRejected("IDENTITY_MISMATCH", "optional dispatch_id must be a string")
    return actor


# The only actor fields a later process can present unchanged: the executor's
# model and provider.  Everything else an actor carries is bound to one
# invocation -- process_id, process_start_time, boot_generation, session_id,
# invocation_provenance_id, the identity_id hashed over all of them, and the
# per-invocation identity_source / provenance / budget_snapshot labels -- so
# it can never match again from another process, session or reboot.
_STABLE_ACTOR_FIELDS = ("model", "provider")


def _stable_actor_identity(actor: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project an actor onto its stable fields; a missing field reads as None."""
    value = dict(actor or {})
    return {key: value.get(key) for key in _STABLE_ACTOR_FIELDS}


def _resume_executor_mismatch(event_actor: Mapping[str, Any] | None, resume_actor: Mapping[str, Any] | None, *, event_label: str) -> MutationRejected:
    """The refusal every resume path raises when the resume actor is not the executor that wrote the event.

    Only the stable fields (``model`` / ``provider``) can differ here, so the
    refusal names both fields on both sides and the exact flags that present
    the original executor again.
    """
    origin = _stable_actor_identity(event_actor)
    resume = _stable_actor_identity(resume_actor)
    flags = f"--model {origin['model']} --provider {origin['provider']}"
    return MutationRejected(
        "REPLAY_CONFLICT",
        f"model/provider mismatch: the {event_label} was written by model={origin['model']} provider={origin['provider']}, "
        f"this resume presents model={resume['model']} provider={resume['provider']}; "
        f"next: rerun child-create-resume <request.json> with {flags}",
        details={"event_model": origin["model"], "event_provider": origin["provider"],
                 "resume_model": resume["model"], "resume_provider": resume["provider"],
                 "next": f"child-create-resume <request.json> {flags}"},
    )


def dispatch_attempt_binding(task_id: str, epoch: int, actor: Mapping[str, Any]) -> dict[str, Any]:
    """The attempt binding phase2 freezes into a DISPATCHED payload that arrives without one.

    Deterministic in task / epoch / executor.  The Phase 3 replay candidate
    derives the same binding for its comparison (``_transition``) so a same
    actor retry of a legacy ``status`` write compares equal to the stored
    event; the ``dispatch`` writer supplies its own binding before the call
    and is not affected.
    """
    attempt_id = "attempt-" + content_digest({
        "task_id": task_id, "epoch": epoch,
        "session_id": actor.get("session_id"),
        "process_id": actor.get("process_id"),
    })[:24]
    attempt = {"attempt_id": attempt_id, "task_id": task_id,
               "epoch": epoch, "session_id": actor.get("session_id"),
               "process_id": actor.get("process_id"),
               "actor": dict(actor)}
    if actor.get("dispatch_id") is not None:
        attempt["dispatch_id"] = actor["dispatch_id"]
    return attempt


def _event(task_id: str, epoch: int, kind: str, payload: Mapping[str, Any], actor: Mapping[str, Any], *, step_id: str | None = None, attempt_id: str | None = None, evidence: list[Any] | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema": "runtime-event", "version": "v1",
        "event_id": f"event-{content_digest({'task_id': task_id, 'epoch': epoch, 'kind': kind, 'payload': payload, 'actor': actor})[:24]}",
        "task_id": task_id, "epoch": epoch, "event_type": kind,
        "occurred_at": _now(), "actor": dict(actor), "payload": dict(payload),
        "identity": dict(actor),
    }
    if step_id is not None:
        value["step_id"] = step_id
    if attempt_id is not None:
        value["attempt_id"] = attempt_id
    if evidence is not None:
        value["evidence"] = list(evidence)
    value["source_digest"] = content_digest(_replay_identity(value))
    return value


def _replay_identity(event: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical identity/result payload used for event digests."""
    return {
        "task_id": event.get("task_id"), "step_id": event.get("step_id"),
        "epoch": event.get("epoch"), "attempt_id": event.get("attempt_id", (event.get("payload") or {}).get("attempt_id")),
        "event_type": event.get("event_type"), "actor": event.get("actor", {}),
        "identity": event.get("identity", event.get("actor", {})),
        "evidence": event.get("evidence", (event.get("payload") or {}).get("evidence", [])),
        "payload": event.get("payload", {}),
    }


def _replay_comparison_identity(event: Mapping[str, Any]) -> dict[str, Any]:
    """Compare retries without treating optional dispatch metadata as identity."""
    def strip_dispatch(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {key: strip_dispatch(item) for key, item in value.items() if key != "dispatch_id"}
        if isinstance(value, list):
            return [strip_dispatch(item) for item in value]
        return value
    value = _replay_identity(event)
    return strip_dispatch(value)


def _refresh_index(root: Path) -> None:
    if root.is_symlink():
        raise RuntimeIntegrityError(f"symlink index root refused: {root}")
    contract_path = root / "task-contract.yaml"
    assert_safe_path(contract_path, root=root, allow_missing=False, require_regular=True)
    contract = validate_document("task-contract", contract_path.read_text(encoding="utf-8"))
    # One manifest for every INDEX writer: the runtime generator is the same
    # one the readback side and the guarded rebuild derive their expectations
    # from, so a committed INDEX can never carry an entry -- for example a
    # transient ``*.lock`` file, which the runtime manifest excludes by name --
    # that this writer's own next readback rejects as stale.  Receipt families
    # stay excluded by the one predicate the reader knows
    # (``runtime._is_repair_receipt``), never by a prefix list copied here.
    from .runtime import _write_index
    _write_index(root, contract)


_JOURNAL = ".mutation-journal.json"
_RECOVERY = "needs_recovery.json"
_CHILD_JOURNAL = ".child-create-journal.json"


def _scope_root(root: Path) -> Path:
    """Return the top-level canonical task tree shared by nested children."""
    scope = root
    while scope.parent.name == "subtasks":
        scope = scope.parent.parent
    return scope


def _child_journal_path(root: Path) -> Path:
    return _scope_root(root) / _CHILD_JOURNAL


def _read_child_journal(root: Path) -> dict[str, Any] | None:
    path = _child_journal_path(root)
    if path.is_symlink():
        raise MutationRejected("PATH_ESCAPE", "child-create recovery journal symlink refused")
    if not path.exists():
        return None
    assert_safe_path(path, root=_scope_root(root), allow_missing=False, require_regular=True)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MutationRejected("BLOCKED", f"child-create recovery journal is unreadable: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema") != "child-create-journal" or value.get("version") != "v1":
        raise MutationRejected("BLOCKED", "child-create recovery journal is invalid")
    return value


def _read_json_object_or_none(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_child_journal(root: Path, value: Mapping[str, Any]) -> None:
    path = _child_journal_path(root)
    _atomic_write(path, json.dumps(dict(value), sort_keys=True, separators=(",", ":")) + "\n")


# What the child side of a child-create commit may have written while its
# journal still reads ``prepared``: the output of ``bootstrap_task`` with its
# INDEX / manifest refresh, and at most the child ``CREATED`` event.  The
# bootstrap receipt is written only after the ``child_committed`` rewrite.
_PREPARED_CHILD_FILES = frozenset({
    "task-contract.yaml", "TASK.md", "metadata", ".hermes-task.json", "INDEX",
    "runtime/INDEX.md", "runtime/state.yaml", "runtime/state/events.jsonl",
    "runtime/state/projection-manifest.json", "runtime/state/source-manifest.json",
})
_PREPARED_CHILD_DIRS = frozenset({
    "runtime", "runtime/state", "runtime/receipts", "runtime/evidence", "runtime/steps",
    "input", "output", "output/docs", "output/logs", "cache", "scripts", "tmp",
})


def _assert_no_child_recovery(root: Path) -> None:
    journal = _read_child_journal(root)
    if journal is not None:
        # Name the one command that finishes the journal: every guarded
        # writer on the parent refuses through this check.
        raise MutationRejected(
            "BLOCKED",
            "child-create has unresolved multi-tree recovery; next: child-create-resume "
            f"<the original request.json> (journal phase {journal.get('phase')!r})",
        )


def _remove_uncommitted_child_tree(child_root: Path) -> None:
    """Delete an uncommitted child tree for the ``prepared`` rollback.

    Scoped entries only, deepest first, and a symlink anywhere refuses before
    anything is touched; then the empty volatile directories the scoped walk
    prunes (``tmp/``, ``cache/``) and the root itself go.  A directory that is
    not empty by then raises, so nothing outside the verified scope is ever
    emptied blind.
    """
    if not child_root.exists():
        return
    for path in sorted(iter_scoped_paths(child_root), reverse=True):
        _reject_scoped_symlink(path, operation="child rollback")
        if path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()
    for name in ("tmp", "cache"):
        volatile = child_root / name
        if volatile.exists() or volatile.is_symlink():
            _reject_scoped_symlink(volatile, operation="child rollback")
            volatile.rmdir()
    child_root.rmdir()


def _canonical_child_task_id_exists(parent: Mapping[str, Any], root: Path,
                                    child_task_id: str) -> bool:
    """Reject an identity already attached, even when the request key changes."""
    from .runtime import active_edges
    if child_task_id in active_edges(parent.get("events", [])):
        return True
    subtasks = root / "subtasks"
    _guarded_path(subtasks, root=root, allow_missing=True)
    if not subtasks.exists():
        return False
    _guarded_path(subtasks, root=root, allow_missing=False)
    if not subtasks.is_dir():
        return False
    for candidate in subtasks.iterdir():
        _guarded_path(candidate, root=root, allow_missing=False)
        if not candidate.is_dir():
            continue
        contract_path = candidate / "task-contract.yaml"
        _guarded_path(contract_path, root=root, allow_missing=True)
        if not contract_path.is_file():
            continue
        _guarded_path(contract_path, root=root, allow_missing=False, require_regular=True)
        try:
            value = validate_document("task-contract", contract_path.read_text(encoding="utf-8"))
        except (OSError, RuntimeError, ValueError, TypeError):
            continue
        if value.get("task_id") == child_task_id:
            return True
    return False


def _verify_child_receipt(receipt: Mapping[str, Any], parent_event: Mapping[str, Any],
                          child_binding: Mapping[str, Any], binding_readback: Mapping[str, Any], *,
                          allow_relocated: bool = False,
                          child_snapshot: Mapping[str, Any] | None = None) -> None:
    result = receipt.get("result") or {}
    payload = parent_event.get("payload") or {}
    parent = payload.get("parent") or {}
    child = payload.get("child") or {}
    if receipt.get("kind") != "child-create" or receipt.get("task_id") != parent.get("task_id"):
        raise MutationRejected("BLOCKED", "child-create receipt is not bound to the parent event")
    if receipt.get("source_digest") != content_digest(parent_event):
        raise MutationRejected("BLOCKED", "child-create receipt source digest does not match parent event")
    if result.get("parent_link_id") != payload.get("parent_link_id") or result.get("request_id") != payload.get("request_id"):
        raise MutationRejected("BLOCKED", "child-create receipt link or request binding mismatch")
    if result.get("parent", {}).get("event_digest") != content_digest(parent_event):
        raise MutationRejected("BLOCKED", "child-create receipt parent event digest mismatch")
    if result.get("parent", {}).get("event_source_digest") != parent_event.get("source_digest"):
        raise MutationRejected("BLOCKED", "child-create receipt parent source digest mismatch")
    receipt_child = result.get("child") or {}
    for key in ("task_id", "root_relpath", "epoch", "depth", "contract_digest", "created_event_digest", "created_event_source_digest"):
        if receipt_child.get(key) != child.get(key) or child_binding.get(key) != child.get(key):
            raise MutationRejected("BLOCKED", f"child-create receipt child binding mismatch: {key}")
    if result.get("readback", {}).get("binding_verified") is not True:
        raise MutationRejected("BLOCKED", "child-create receipt does not attest verified readback")
    if result.get("readback", {}).get("parent_snapshot_id") != binding_readback.get("parent_snapshot_id"):
        raise MutationRejected("BLOCKED", "child-create receipt readback digest mismatch")
    # A child renamed by the guarded child-rename legitimately gained exactly
    # one SUBTREE_RELOCATED event and one child-rename receipt after creation,
    # so its whole-tree snapshot no longer equals the creation-time
    # attestation. Only that delta is tolerated (_verify_rename_only): any
    # other event, receipt, recovery mark or state change stays BLOCKED, as it
    # is for a child that was never renamed and no longer equals its snapshot.
    if allow_relocated:
        _verify_rename_only(child_snapshot, binding_readback)
    elif result.get("readback", {}).get("child_snapshot_id") != binding_readback.get("child_snapshot_id"):
        raise MutationRejected("BLOCKED", "child-create receipt readback digest mismatch")


def _verify_rename_only(child_snapshot: Mapping[str, Any] | None, binding_readback: Mapping[str, Any]) -> None:
    """A relocated child may differ from its creation snapshot by exactly its rename."""
    if not isinstance(child_snapshot, Mapping):
        raise MutationRejected("BLOCKED", "relocated child snapshot is unavailable")
    events, receipts = child_snapshot.get("events") or [], child_snapshot.get("receipts") or []
    created, move = (list(events) + [None, None])[:2]
    payload = (move or {}).get("payload") or {}
    if (len(events) != 2 or created.get("event_type") != "CREATED"
            or move.get("event_type") != "SUBTREE_RELOCATED" or payload.get("operation") != "child-rename"):
        raise MutationRejected("BLOCKED", "relocated child stream is not CREATED plus its rename")
    # Receipts are listed by id, not by time: match on kind, not on position.
    rename = next((item for item in receipts if item.get("kind") == "child-rename"), {})
    if (len(receipts) != 2 or sorted(item.get("kind") for item in receipts) != ["bootstrap", "child-rename"]
            or rename.get("source_digest") != content_digest(move)
            or (rename.get("result") or {}).get("request_id") != payload.get("request_id")):
        raise MutationRejected("BLOCKED", "relocated child receipts are not bootstrap plus its rename")
    recorded = rename["result"].get("readback") or {}
    recovery = child_snapshot.get("recovery_history") or {}
    if (child_snapshot.get("needs_recovery") or recovery.get("exists") or recovery.get("entries")
            or recorded.get("state_digest") != content_digest(child_snapshot.get("state"))
            or recorded.get("contract_digest") != binding_readback.get("contract_digest")):
        raise MutationRejected("BLOCKED", "relocated child changed after its rename")


def _parent_committed_refused(fact: str, detail: str) -> MutationRejected:
    return MutationRejected("BLOCKED", f"parent_committed journal refused, {fact}: {detail}")


def _verify_parent_committed_facts(journal: Mapping[str, Any], request: Mapping[str, Any],
                                   parent: Mapping[str, Any], *, parent_root: Path,
                                   authorized_root: Path) -> None:
    """Check, by name, every durable fact a ``parent_committed`` journal claims.

    ``child_create`` writes that phase only after the CHILD_CREATED event is
    durable and then lands the child-create receipt, the INDEX refresh and its
    final readback with nothing left to mark either tree if the process is
    killed: a journal found there has no recovery mark to attest what landed.
    So the resume trusts the phase for nothing and looks for each fact on
    disk -- the CHILD_CREATED event for this request and child, the child-create
    receipt (as read back from the receipts directory) bound to the same
    request and child, the child tree whose runtime state and contract bind it
    to this parent, and the parent's active edge to that child (the parent
    runtime state carries no children field; ``active_edges`` over the event
    stream is the canonical binding).  The request digest is checked by the
    caller.  The shared resume path re-verifies all of them in full afterwards.
    """
    from .runtime import active_edges
    child_task_id = journal.get("child_task_id")
    request_id = request["request_id"]
    events = []
    for candidate in parent.get("events", []):
        payload = candidate.get("payload") or {}
        if (candidate.get("event_type") == "CHILD_CREATED" and payload.get("request_id") == request_id
                and (payload.get("child") or {}).get("task_id") == child_task_id):
            events.append(candidate)
    if len(events) != 1:
        raise _parent_committed_refused(
            "fact 3/5 CHILD_CREATED event",
            f"expected exactly one CHILD_CREATED event for request {request_id!r} and child {child_task_id!r}, found {len(events)}")
    event = events[0]
    if active_edges(parent.get("events", [])).get(child_task_id) != event:
        raise _parent_committed_refused(
            "fact 5/5 parent children binding",
            f"child {child_task_id!r} is not the active edge bound to that CHILD_CREATED event")
    receipts = []
    for item in parent.get("receipts", []):
        if item.get("kind") == "child-create" and (item.get("result") or {}).get("request_id") == request_id:
            receipts.append(item)
    if len(receipts) != 1:
        raise _parent_committed_refused(
            "fact 2/5 child-create receipt",
            f"expected exactly one child-create receipt for request {request_id!r}, found {len(receipts)}")
    receipt_child = (receipts[0].get("result") or {}).get("child") or {}
    if (receipt_child.get("task_id") != child_task_id
            or receipts[0].get("task_id") != journal.get("parent_task_id")):
        raise _parent_committed_refused(
            "fact 2/5 child-create receipt",
            f"receipt child {receipt_child.get('task_id')!r} / parent {receipts[0].get('task_id')!r} does not match the journal")
    child_relpath = ((event.get("payload") or {}).get("child") or {}).get("root_relpath")
    if not isinstance(child_relpath, str) or not child_relpath:
        raise _parent_committed_refused("fact 4/5 child tree", "the CHILD_CREATED event carries no child root_relpath")
    child_root = authorized_root / child_relpath
    if journal.get("child_root") not in (None, str(child_root)):
        raise _parent_committed_refused(
            "fact 4/5 child tree",
            f"journal child_root {journal.get('child_root')!r} contradicts the event location {str(child_root)!r}")
    try:
        _guarded_path(child_root, root=authorized_root, allow_missing=True)
    except Exception as exc:
        raise _parent_committed_refused("fact 4/5 child tree", f"child location is unsafe: {exc}") from exc
    if not child_root.is_dir():
        raise _parent_committed_refused("fact 4/5 child tree", f"child directory {str(child_root)!r} does not exist")
    try:
        child = readback_runtime(child_root, allow_stale_index=True)
    except Exception as exc:
        raise _parent_committed_refused("fact 4/5 child tree", f"child runtime state does not read back: {exc}") from exc
    if (child.get("state", {}).get("task_id") != child_task_id
            or child.get("contract", {}).get("task_id") != child_task_id):
        raise _parent_committed_refused(
            "fact 4/5 child tree", "child runtime state / contract task_id does not match the journal child_task_id")
    child_contract = child.get("contract", {})
    if (child_contract.get("parent_task_id") != journal.get("parent_task_id")
            or child_contract.get("parent_root_relpath") != parent_root.relative_to(authorized_root).as_posix()
            or child_contract.get("parent_link_id") != journal.get("parent_link_id")):
        raise _parent_committed_refused(
            "fact 4/5 child tree", "child parent binding does not point at this parent task")


def _child_committed_refused(fact: str, detail: str) -> MutationRejected:
    return MutationRejected("BLOCKED", f"child_committed journal refused, {fact}: {detail}")


def _prepared_refused(fact: str, detail: str) -> MutationRejected:
    return MutationRejected("BLOCKED", f"prepared journal refused, {fact}: {detail}")


def _verify_child_committed_facts(journal: Mapping[str, Any], request: Mapping[str, Any],
                                  parent: Mapping[str, Any], *, parent_root: Path,
                                  authorized_root: Path, actor_value: Mapping[str, Any],
                                  authorization_verifier: Any = None) -> dict[str, Any]:
    """Check, by name, every durable fact a ``child_committed`` journal claims.

    ``child_create`` writes that phase right after the child ``CREATED`` event
    is durable and before the child bootstrap receipt, the child INDEX refresh
    and the whole parent side.  A process killed in that window ran no handler,
    so no recovery mark attests what landed and the phase is trusted for
    nothing.  The child side is looked up on disk -- the child tree under the
    authorized root, a direct ``subtasks/`` member of this parent, bound to the
    request and the journal, with exactly one ``CREATED`` event by the same
    executor and exactly one bootstrap receipt for that event, and a clean
    repair-check -- and the parent side must still be untouched: no
    CHILD_CREATED event for this request or child, no active edge, and the
    parent exactly at the expected epoch and revision.  Any one missing
    rejects BLOCKED naming it (another executor or changed child content is
    REPLAY_CONFLICT).  Returns what the parent-side commit needs.
    """
    from .runtime import active_edges
    from .repair import repair_check
    child_task_id = journal.get("child_task_id")
    request_id = request["request_id"]
    expected_epoch = request["expected_parent_epoch"]
    expected_revision = request["expected_parent_revision"]
    if (journal.get("parent_task_id") != request["parent_task_id"]
            or journal.get("expected_parent_epoch") != expected_epoch
            or journal.get("expected_parent_revision") != expected_revision
            or child_task_id != request["child_contract"].get("task_id")
            or journal.get("parent_root") != str(parent_root)):
        raise _child_committed_refused(
            "fact 1/7 journal bindings",
            "journal parent_root / parent_task_id / child_task_id / epoch / revision do not match the resume request and parent root")
    events = parent.get("events", [])
    landed = [event for event in events if event.get("event_type") == "CHILD_CREATED"
              and ((event.get("payload") or {}).get("child") or {}).get("task_id") == child_task_id]
    if landed or any((event.get("payload") or {}).get("request_id") == request_id for event in events):
        raise _child_committed_refused(
            "fact 2/7 parent side not applied",
            f"the parent already carries a CHILD_CREATED event for request {request_id!r} / child {child_task_id!r} ({len(landed)} found)")
    if child_task_id in active_edges(events):
        raise _child_committed_refused(
            "fact 2/7 parent side not applied", f"child {child_task_id!r} is already an active edge of the parent")
    state = parent.get("state") or {}
    if state.get("epoch") != expected_epoch or state.get("revision") != expected_revision:
        raise _child_committed_refused(
            "fact 3/7 parent revision",
            f"parent is at epoch {state.get('epoch')!r} revision {state.get('revision')!r}, "
            f"the journal expects epoch {expected_epoch!r} revision {expected_revision!r}")
    child_root_value = journal.get("child_root")
    if not isinstance(child_root_value, str) or not child_root_value:
        raise _child_committed_refused("fact 4/7 child tree", "the journal carries no child_root")
    child_root = Path(child_root_value)
    try:
        child_root.relative_to(authorized_root)
        _guarded_path(child_root, root=authorized_root, allow_missing=True)
    except Exception as exc:
        raise _child_committed_refused("fact 4/7 child tree", f"child location is unsafe: {exc}") from exc
    if child_root.parent != parent_root / "subtasks" or not child_root.is_dir():
        raise _child_committed_refused(
            "fact 4/7 child tree",
            f"child directory {child_root_value!r} is not a direct subtasks member of {str(parent_root)!r}")
    try:
        child = readback_runtime(child_root, allow_stale_index=True)
    except Exception as exc:
        raise _child_committed_refused("fact 4/7 child tree", f"child runtime state does not read back: {exc}") from exc
    child_contract = child.get("contract") or {}
    parent_relpath = parent_root.relative_to(authorized_root).as_posix()
    binding = {"parent_task_id": journal.get("parent_task_id"), "parent_root_relpath": parent_relpath,
               "parent_link_id": journal.get("parent_link_id"), "parent_epoch": expected_epoch,
               "parent_revision": expected_revision, "depth": child_contract.get("depth")}
    if (child.get("state", {}).get("task_id") != child_task_id
            or child_contract.get("task_id") != child_task_id
            or any(child_contract.get(key) != value for key, value in binding.items())):
        raise _child_committed_refused(
            "fact 4/7 child tree",
            "child runtime state / contract identity or parent binding does not match the journal and this parent")
    child_events = child.get("events", [])
    created = [event for event in child_events if event.get("event_type") == "CREATED"]
    if (len(child_events) != 1 or len(created) != 1 or created[0].get("task_id") != child_task_id
            or created[0].get("epoch") != 0):
        raise _child_committed_refused(
            "fact 5/7 child CREATED event",
            f"expected the child stream to be exactly one CREATED event for {child_task_id!r}, "
            f"found {[event.get('event_type') for event in child_events]}")
    child_event = created[0]
    # The frozen actor carries the creating process's own identity, which no
    # later process can present again: only the stable actor identity is
    # compared here, as the shared resume path does for the parent event.
    if _stable_actor_identity(child_event.get("actor")) != _stable_actor_identity(actor_value):
        raise _resume_executor_mismatch(child_event.get("actor"), actor_value, event_label="child CREATED event")
    payload = child_event.get("payload") or {}
    if (payload.get("parent_task_id") != binding["parent_task_id"]
            or payload.get("parent_root_relpath") != parent_relpath
            or payload.get("parent_link_id") != binding["parent_link_id"]
            or payload.get("parent_epoch") != expected_epoch
            or payload.get("parent_revision") != expected_revision):
        raise _child_committed_refused("fact 5/7 child CREATED event", "the CREATED event's parent binding does not match the journal")
    receipts = child.get("receipts", [])
    bootstrap = [item for item in receipts if item.get("kind") == "bootstrap"]
    bootstrap_result = (bootstrap[0].get("result") or {}) if bootstrap else {}
    if (len(receipts) != 1 or len(bootstrap) != 1 or bootstrap[0].get("task_id") != child_task_id
            or bootstrap[0].get("source_digest") != content_digest(child_event)
            or bootstrap_result.get("event_type") != "CREATED" or bootstrap_result.get("ok") is not True
            or bootstrap_result.get("payload") != payload):
        raise _child_committed_refused(
            "fact 6/7 child bootstrap receipt",
            f"expected exactly one bootstrap receipt bound to the child CREATED event, found {[item.get('kind') for item in receipts]}")
    try:
        report = repair_check(child_root)
    except Exception as exc:
        raise _child_committed_refused("fact 7/7 child tree repair-check", f"repair-check failed: {exc}") from exc
    findings = list(report.get("findings") or [])
    if findings:
        raise _child_committed_refused(
            "fact 7/7 child tree repair-check", "child tree has repair findings: " + "; ".join(str(item) for item in findings))
    if not _request_matches_child(request, child_root, binding):
        raise MutationRejected("REPLAY_CONFLICT", "the committed child content differs from the resume request")
    depth = int(child_contract.get("depth") or 1)
    if depth > 1:
        if authorization_verifier is None:
            raise MutationRejected("AUTHORIZATION_UNAVAILABLE", "no external authorization verifier is configured")
        try:
            authorized = authorization_verifier(dict(request.get("depth_confirmation") or {}))
        except Exception as exc:
            raise MutationRejected("AUTHORIZATION_REQUIRED", f"depth authorization could not be verified: {exc}") from exc
        if authorized is not True:
            raise MutationRejected("AUTHORIZATION_REQUIRED", "depth authorization was not accepted by the caller boundary")
    return {"child_root": child_root, "child_contract": dict(child_contract),
            "child_event": child_event, "child_receipt": bootstrap[0], "depth": depth}


def _snapshot_bytes(root: Path) -> dict[str, bytes]:
    if root.is_symlink():
        raise RuntimeIntegrityError(f"symlink snapshot root refused: {root}")
    if not root.exists():
        return {}
    # Links are never snapshotted (and so never restored): a link elsewhere in
    # the task is not a transaction write target and must not block one.
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in iter_scoped_paths(root)
        if not path.is_symlink() and path.is_file()
        and path.name not in {_JOURNAL, _CHILD_JOURNAL, _RECOVERY}
    }


def _restore_bytes(root: Path, snapshot: Mapping[str, bytes]) -> None:
    if root.is_symlink():
        raise RuntimeIntegrityError(f"symlink restore root refused: {root}")
    if root.exists():
        for path in sorted(iter_scoped_paths(root), reverse=True):
            if path.is_symlink():
                continue  # never followed, never removed: it was not snapshotted
            if path.is_file() and path.name not in {_JOURNAL, _CHILD_JOURNAL, _RECOVERY}:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    for relative, content in snapshot.items():
        destination = root / relative
        assert_safe_path(destination, root=root, allow_missing=True, require_regular=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        assert_safe_path(destination, root=root, allow_missing=True, require_regular=True)
        destination.write_bytes(content)


def _journal(root: Path, state: Mapping[str, Any]) -> None:
    path = root / _JOURNAL
    assert_safe_path(path, root=root, allow_missing=True, require_regular=True)
    root.mkdir(parents=True, exist_ok=True)
    assert_safe_path(path, root=root, allow_missing=True, require_regular=True)
    path.write_text(json.dumps(dict(state), sort_keys=True) + "\n", encoding="utf-8")


def _cleanup_new_empty_root(root: Path, *, existed_before: bool) -> None:
    """Remove only a newly-created, now-empty task root after pre-commit failure."""
    if existed_before or root.is_symlink() or not root.is_dir():
        return
    try:
        if not any(root.iterdir()):
            root.rmdir()
    except OSError:
        # Cleanup is best effort; the original mutation error and recovery
        # semantics must remain authoritative.
        return


def _cleanup_recovery_evidence(root: Path) -> None:
    """Remove transaction evidence only after strict readback succeeds."""
    (root / _JOURNAL).unlink(missing_ok=True)
    (root / _RECOVERY).unlink(missing_ok=True)


def _request_matches_child(request: Mapping[str, Any], child_root: Path,
                           binding: Mapping[str, Any]) -> bool:
    """Compare every caller-controlled child fact with canonical readback.

    A readable canonical child whose content differs from the request is a
    replay conflict.  An unreadable or internally inconsistent child is a
    blocked integrity failure, not merely a different replay payload.
    """
    try:
        snapshot = readback_runtime(child_root)
        expected_contract = dict(request["child_contract"])
        for key, expected in binding.items():
            if key in expected_contract and expected_contract[key] != expected:
                return False
        expected_contract.update(binding)
        expected_contract = validate_document("task-contract", expected_contract)
        if snapshot["contract"] != expected_contract:
            return False
        for entry in request["child_step_briefs"]:
            step_id = entry["step_id"]
            path = child_root / "runtime" / "steps" / step_id / "BRIEF.yaml"
            actual = validate_document("step-brief", path.read_text(encoding="utf-8"))
            for key in ("title", "objective", "inputs", "outputs", "acceptance", "budget", "target"):
                if key in entry and actual.get(key) != entry[key]:
                    return False
                if key in {"budget", "target"} and key not in entry and key in actual:
                    return False
        return True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise MutationRejected("BLOCKED", f"replay child canonical readback failed: {exc}") from exc


def _transaction(root: Path, action, *, allow_child_journal: bool = False,
                 allow_recovery: bool = False):
    """Run a write-set with durable recovery metadata and no false success."""
    # The lease covers discovery, preflight, CAS, append, receipt, projection,
    # index refresh, and readback.  Taking it only around the final append lets
    # two writers prepare against the same snapshot and violates the single
    # task-writer contract.
    if root.is_symlink():
        raise MutationRejected("PATH_ESCAPE", "transaction root symlink refused")
    root_existed_before = root.exists()
    with file_lock(root):
        if not allow_child_journal:
            _assert_no_child_recovery(root)
        journal_path = root / _JOURNAL
        recovery_path = root / _RECOVERY
        assert_safe_path(journal_path, root=root, allow_missing=True, require_regular=True)
        assert_safe_path(recovery_path, root=root, allow_missing=True, require_regular=True)
        preexisting_recovery = journal_path.is_file() or recovery_path.is_file()
        if preexisting_recovery and not allow_recovery:
            raise MutationRejected("BLOCKED", "task has unresolved mutation recovery state")
        before = _snapshot_bytes(root)
        event_path = root / "runtime" / "state" / "events.jsonl"
        assert_safe_path(event_path, root=root, allow_missing=True, require_regular=True)
        event_before = event_path.read_bytes() if event_path.exists() else b""
        before_digest = content_digest({relative: content_digest(content) for relative, content in before.items()})
        if not (preexisting_recovery and allow_recovery):
            _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(root), "before_digest": before_digest})
        try:
            result = action()
            _cleanup_recovery_evidence(root)
            return result
        except BaseException as exc:
            assert_safe_path(event_path, root=root, allow_missing=True, require_regular=True)
            event_after = event_path.read_bytes() if event_path.exists() else b""
            # A child-create action can have durably committed a child event
            # while the parent event is still unchanged.  Do not let the
            # ordinary single-tree rollback erase that evidence or the
            # multi-tree journal; preserve both facts and block the scope.
            child_journal_path = _child_journal_path(root)
            if child_journal_path.is_file():
                _journal(root, {
                    "schema": "mutation-journal", "version": "v1",
                    "phase": "needs_recovery", "root": str(root),
                    "before_digest": before_digest, "error": str(exc),
                    "child_create_journal": str(child_journal_path),
                })
                _atomic_write(root / _RECOVERY, json.dumps({
                    "schema": "recovery", "version": "v1", "needs_recovery": True,
                    "error": str(exc), "child_create_journal": str(child_journal_path),
                }, sort_keys=True) + "\n")
            elif event_after.startswith(event_before) and event_after != event_before:
                # Decide under the transaction lock, never from a later marker:
                # another caller may have created that marker. Never truncate events.
                try:
                    _journal(root, {"schema": "mutation-journal", "version": "v1",
                                    "phase": "needs_recovery", "root": str(root),
                                    "before_digest": before_digest, "error": str(exc)})
                    _atomic_write(recovery_path, json.dumps({
                        "schema": "recovery", "version": "v1", "needs_recovery": True,
                        "error": str(exc)}, sort_keys=True) + "\n")
                except (OSError, RuntimeIntegrityError) as marker_error:
                    raise EventCommittedError(f"{exc}; recovery marker failed: {marker_error}") from exc
                if isinstance(exc, Exception):
                    raise EventCommittedError(str(exc)) from exc
            elif isinstance(exc, MetadataIntegrityError):
                # A malformed projection is itself durable evidence that the
                # tree cannot be trusted. Preserve every original byte, then
                # block all subsequent writes until an explicit recovery path
                # resolves the corruption.
                _restore_bytes(root, before)
                _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root), "before_digest": before_digest, "error": str(exc)})
                (root / _RECOVERY).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": str(exc)}, sort_keys=True) + "\n", encoding="utf-8")
            elif event_after == event_before:
                _restore_bytes(root, before)
                if not preexisting_recovery:
                    (root / _JOURNAL).unlink(missing_ok=True)
                _cleanup_new_empty_root(root, existed_before=root_existed_before)
            else:
                _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root), "before_digest": before_digest, "error": str(exc)})
                (root / _RECOVERY).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": str(exc)}, sort_keys=True) + "\n", encoding="utf-8")
            raise


class MutationService:
    def __init__(self, root: str | Path, *, authorized_root: str | Path | None = None,
                 authorization_verifier: Callable[[Mapping[str, Any]], bool] | None = None) -> None:
        self.root = Path(root).expanduser()
        self.authorized_root = Path(authorized_root).expanduser() if authorized_root is not None else self.root.parent
        self.authorization_verifier = authorization_verifier
        self.events = EventStore(self.root)
        self.receipts = ReceiptStore(self.root)

    def bootstrap(self, contract: Mapping[str, Any], *, steps: list[Any] | None = None,
                  actor: Mapping[str, Any] | None = None, result_id: str = "bootstrap",
                  auxiliary_dirs: list[str] | None = None, auxiliary_files: Mapping[str, str] | None = None,
                  inbox_source: str | Path | None = None) -> dict[str, Any]:
        value = validate_document("task-contract", dict(contract))
        validate_policy(value)
        actor_value = _actor(actor)
        def commit():
            if self.root.exists() and any(p.name not in {_JOURNAL, _RECOVERY, ".git", ".gitignore"} for p in self.root.iterdir()):
                raise MutationRejected("CAS_CONFLICT", "task root is not empty")
            event = _event(value["task_id"], value["epoch"], "CREATED", {"execution_state": value["execution_state"], "acceptance_state": value["acceptance_state"], "result_id": result_id}, actor_value)
            receipt = build_receipt(
                task_id=value["task_id"], epoch=value["epoch"], kind="bootstrap",
                result={"ok": True, "result_id": result_id, "payload": event["payload"]},
                source_digest=content_digest(event), identity=actor_value)
            self.receipts.preflight(receipt)
            try:
                bootstrap_task(self.root, value, steps=steps, auxiliary_dirs=auxiliary_dirs,
                               auxiliary_files=auxiliary_files, inbox_source=inbox_source)
            except (RuntimeIntegrityError, OSError, TypeError, ValueError, KeyError) as exc:
                raise MutationRejected("SCHEMA_INVALID", f"bootstrap validation failed: {exc}") from exc
            committed_event = self.events.append(event, result_id=result_id)
            committed_receipt = self.receipts.write(receipt)
            _refresh_index(self.root)
            snapshot = readback_runtime(self.root)
            snapshot.update({"event": committed_event, "receipt": committed_receipt})
            return snapshot
        return _transaction(self.root, commit)

    def _canonical_parent_depth(self, contract: Mapping[str, Any], root: Path,
                                seen: set[str] | None = None) -> int:
        """Derive depth from the canonical parent edge, never from layout text."""
        keys = ("parent_task_id", "parent_root_relpath", "parent_link_id",
                "parent_epoch", "parent_revision", "depth")
        present = {key for key in keys if key in contract}
        if not present:
            return 0
        if present != set(keys):
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical parent binding is incomplete")
        seen = set() if seen is None else set(seen)
        task_id = str(contract["task_id"])
        if task_id in seen:
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical parent binding contains a cycle")
        seen.add(task_id)
        try:
            parent_root = self.authorized_root / str(contract["parent_root_relpath"])
            assert_safe_path(parent_root, root=self.authorized_root, allow_missing=False)
            assert_safe_path(root, root=self.authorized_root, allow_missing=False)
        except Exception as exc:
            raise MutationRejected("PATH_ESCAPE", f"canonical parent path is unsafe: {exc}") from exc
        if root.parent != parent_root / "subtasks":
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical child is not directly under parent/subtasks")
        try:
            parent_snapshot = readback_runtime(parent_root)
        except Exception as exc:
            raise MutationRejected("CHILD_BINDING_CONFLICT", f"canonical parent readback failed: {exc}") from exc
        from .runtime import active_edges
        candidates = [event for event in active_edges(parent_snapshot["events"]).values()
                      if event.get("event_type") in {"CHILD_CREATED", "CHILD_ATTACHED"}
                      and (event.get("payload") or {}).get("parent_link_id") == contract["parent_link_id"]
                      and ((event.get("payload") or {}).get("child") or {}).get("task_id") == task_id]
        if len(candidates) != 1:
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical parent edge is missing or ambiguous")
        event = candidates[0]
        # Cross-tree readback accounts for intervening descendant relocations.
        try:
            readback_child_binding(
                parent_root, root, event, authorized_root=self.authorized_root
            )
        except Exception as exc:
            raise MutationRejected("CHILD_BINDING_CONFLICT", f"canonical parent/child readback failed: {exc}") from exc
        parent_depth = self._canonical_parent_depth(parent_snapshot["contract"], parent_root, seen)
        if contract["depth"] != parent_depth + 1:
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical child depth is not derived from its parent")
        parent_binding = (event.get("payload") or {}).get("parent") or {}
        if (contract["parent_task_id"] != parent_binding.get("task_id")
                or contract["parent_epoch"] != parent_binding.get("epoch")
                or contract["parent_revision"] != parent_binding.get("revision_before")):
            raise MutationRejected("CHILD_BINDING_CONFLICT", "canonical child CAS binding does not match parent event")
        return int(contract["depth"])

    def _derive_child_create(self, request_value: Mapping[str, Any], contract: Mapping[str, Any],
                             state: Mapping[str, Any], depth: int) -> tuple[dict[str, Any], str, str, dict[str, Any]]:
        """Derive what a child-create commits for ``request_value`` against
        ``contract`` at ``state`` (epoch / revision) and ``depth``: the child
        contract with its canonical binding, the parent relpath, the link id
        and the binding itself.  ``child_create`` and the ``prepared`` resume
        verification share it, so both derive the same facts from the same
        request (extracted from ``child_create`` without behavior change)."""
        child_contract = dict(request_value["child_contract"])
        parent_relpath = self.root.relative_to(self.authorized_root).as_posix()
        if not parent_relpath or "\\" in parent_relpath or "\x00" in parent_relpath or any(part in {".", ".."} for part in parent_relpath.split("/")):
            raise MutationRejected("PATH_ESCAPE", "derived parent relative path is unsafe")
        link_id = "child-link-" + content_digest({"request_id": request_value["request_id"], "parent_task_id": contract["task_id"], "child_task_id": child_contract["task_id"]})[:24]
        binding = {"parent_task_id": contract["task_id"], "parent_root_relpath": parent_relpath,
                   "parent_link_id": link_id, "parent_epoch": state["epoch"],
                   "parent_revision": state["revision"], "depth": depth}
        supplied = {key: child_contract[key] for key in binding if key in child_contract}
        if supplied and supplied != binding:
            raise MutationRejected("CHILD_BINDING_CONFLICT", "child binding contradicts canonical derivation")
        child_contract.update(binding)
        try:
            child_contract = validate_document("task-contract", child_contract)
        except Exception as exc:
            raise MutationRejected("SCHEMA_INVALID", f"derived child contract is invalid: {exc}") from exc
        return child_contract, parent_relpath, link_id, binding

    def _commit_child_create_parent_side(self, *, request_value: Mapping[str, Any], state: Mapping[str, Any],
                                         contract: Mapping[str, Any], child_root: Path, child_contract: Mapping[str, Any],
                                         child_event: Mapping[str, Any], child_receipt: Mapping[str, Any],
                                         journal: dict[str, Any], parent_relpath: str, link_id: str, depth: int,
                                         confirmation: Any, actor_value: Mapping[str, Any],
                                         progress: dict[str, bool], preserve_journal: bool = False) -> dict[str, Any]:
        """The second half of a child-create commit, from the child INDEX refresh
        to the journal's deletion: the parent CHILD_CREATED event, the journal's
        ``parent_committed`` rewrite, the child-create receipt, the parent INDEX
        refresh, the strict final readback and the ``committed`` finalization.
        ``child_create`` runs it inside its own transaction right after its
        child side; ``child_create_resume`` runs the same code for a
        ``child_committed`` journal once the child side was found on disk.
        ``journal`` is rewritten in place; ``progress["parent_fact"]`` turns
        True once the parent event is durable.
        """
        _refresh_index(child_root)
        contract_digest = content_digest((child_root / "task-contract.yaml").read_bytes())
        child_binding = {"task_id": child_contract["task_id"], "root_relpath": child_root.relative_to(self.authorized_root).as_posix(), "epoch": 0, "depth": depth, "contract_digest": contract_digest, "created_event_digest": content_digest(child_event), "created_event_source_digest": child_event["source_digest"]}
        parent_payload = {"operation": "child-create", "request_id": request_value["request_id"], "parent_link_id": link_id,
            "parent": {"task_id": contract["task_id"], "root_relpath": parent_relpath, "epoch": state["epoch"], "revision_before": state["revision"], "revision_after": state["revision"] + 1},
            "child": child_binding, "child_contract_digest": contract_digest, "depth_confirmation": dict(confirmation) if confirmation is not None else None}
        parent_event = _event(contract["task_id"], state["epoch"], "CHILD_CREATED", parent_payload, actor_value)
        parent_event = self.events.append(parent_event, expected_revision=state["revision"])
        progress["parent_fact"] = True
        journal["phase"] = "parent_committed"
        _write_child_journal(self.root, journal)
        binding_readback = readback_child_binding(
            self.root, child_root, parent_event,
            authorized_root=self.authorized_root, allow_stale_index=True
        )
        receipt_result = {"ok": True, "operation": "child-create", "event_type": "CHILD_CREATED", "request_id": request_value["request_id"],
            "parent": {**parent_payload["parent"], "event_digest": content_digest(parent_event), "event_source_digest": parent_event["source_digest"]},
            "child": {**child_binding, "bootstrap_receipt_id": child_receipt["receipt_id"]}, "parent_link_id": link_id,
            "parent_cas": {"expected_epoch": state["epoch"], "expected_revision": state["revision"], "observed_epoch": state["epoch"], "observed_revision": state["revision"]},
            "depth_confirmation": dict(confirmation) if confirmation is not None else None,
            "readback": {"parent_snapshot_id": content_digest(parent_event), "child_snapshot_id": binding_readback["child_snapshot_id"], "binding_verified": True}}
        receipt = build_receipt(task_id=contract["task_id"], epoch=state["epoch"], kind="child-create", result=receipt_result, source_digest=content_digest(parent_event), identity=actor_value)
        receipt = self.receipts.write(receipt)
        _verify_child_receipt(receipt, parent_event, child_binding, binding_readback)
        _refresh_index(self.root)
        result = {**self.readback(), "event": parent_event, "receipt": receipt, "child": readback_runtime(child_root), "binding": binding_readback}
        journal["phase"] = "committed"
        _write_child_journal(self.root, journal)
        if preserve_journal:
            # A resume finalizes an interrupted create: keep the committed
            # bytes in the recovery history, as every other phase does.
            from .repair import _preserve_recovery_record
            _preserve_recovery_record(self.root, _CHILD_JOURNAL, stage="before-clear")
        _child_journal_path(self.root).unlink(missing_ok=True)
        return result

    def _finalize_child_committed(self, journal: Mapping[str, Any], request_value: Mapping[str, Any],
                                  child_side: Mapping[str, Any], actor_value: Mapping[str, Any]) -> dict[str, Any]:
        """Land the parent side of a ``child_committed`` journal and finalize it.

        Every child-side fact was found on disk by name and the parent side
        was found untouched.  Under the lease the journal is re-read and the
        parent CAS re-checked, then the same parent-side commit ``child_create``
        runs after its child side lands the CHILD_CREATED event, the
        child-create receipt, the parent INDEX and the journal's ``committed``
        finalization.  The killed transaction's recovery marks on the parent
        are cleared only after that strict readback passed, each preserved
        first.  A failure marks the parent: a journal still in
        ``child_committed`` retries this path, one the commit already moved to
        ``parent_committed`` is resumed by the existing path.  The parent event
        carries the child CREATED event's frozen actor -- the binding readback
        requires both to agree -- while the resume process itself was admitted
        by the stable actor comparison in the verification.
        """
        from .repair import _preserve_recovery_record
        expected_epoch = request_value["expected_parent_epoch"]
        expected_revision = request_value["expected_parent_revision"]
        try:
            with file_lock(self.root):
                if _read_child_journal(self.root) != journal:
                    raise MutationRejected("BLOCKED", "the child-create journal changed while the resume was verified")
                current = readback_runtime(self.root, allow_stale_index=True)
                if current["state"]["epoch"] != expected_epoch or current["state"]["revision"] != expected_revision:
                    raise _child_committed_refused(
                        "fact 3/7 parent revision",
                        f"parent is at epoch {current['state']['epoch']!r} revision {current['state']['revision']!r}, "
                        f"the journal expects epoch {expected_epoch!r} revision {expected_revision!r}")
                result = self._commit_child_create_parent_side(
                    request_value=request_value, state=current["state"], contract=current["contract"],
                    child_root=child_side["child_root"], child_contract=child_side["child_contract"],
                    child_event=child_side["child_event"], child_receipt=child_side["child_receipt"],
                    journal=journal, parent_relpath=self.root.relative_to(self.authorized_root).as_posix(),
                    link_id=journal["parent_link_id"], depth=child_side["depth"],
                    confirmation=request_value.get("depth_confirmation"), actor_value=dict(child_side["child_event"]["actor"]),
                    progress={"parent_fact": False}, preserve_journal=True,
                )
                for recovery_name in (_RECOVERY, _JOURNAL):
                    recovery_path = self.root / recovery_name
                    assert_safe_path(recovery_path, root=self.root, allow_missing=True, require_regular=True)
                    if recovery_path.exists():
                        _preserve_recovery_record(self.root, recovery_name, stage="before-clear")
                        recovery_path.unlink()
                final = readback_runtime(self.root)
        except MutationRejected:
            raise
        except BaseException as exc:
            try:
                self.mark_recovery(exc)
            except BaseException:
                pass
            raise
        return {**final, "event": result["event"], "receipt": result["receipt"],
                "child": result["child"], "binding": result["binding"], "resumed": True}

    def _verify_prepared_child_create(self, journal: Mapping[str, Any], request_value: Mapping[str, Any],
                                      parent: Mapping[str, Any], actor_value: Mapping[str, Any]) -> dict[str, Any]:
        """Check, by name, every fact a ``prepared`` journal claims before its rollback.

        ``child_create`` writes that phase before its first child-side write
        and rewrites it to ``child_committed`` once the child ``CREATED``
        event is durable.  A process killed inside that window ran no
        handler, so no mark attests what landed and the phase is trusted for
        nothing.  With zero writes at stake: the journal binds to the request
        and to this parent root (fact 1), the parent side is untouched (fact
        2), the journal's ``child_root`` is a direct ``subtasks/`` member of
        this parent under a safe path (fact 3), whatever is on disk there is
        exactly what that window writes -- only bootstrap output and at most
        the one child ``CREATED`` event, no symlink, no receipt, no recovery
        mark, no other file, a readable ``task-contract.yaml`` equal to the
        contract the request derives (fact 4) -- and a present event is the
        derived ``CREATED`` event by the same executor (fact 5).  Any miss
        rejects BLOCKED naming the fact (another executor is
        REPLAY_CONFLICT) and writes nothing.  Returns what the rollback needs.
        """
        from .runtime import active_edges, _read_contract
        contract = parent["contract"]
        request_id = request_value["request_id"]
        child_task_id = request_value["child_contract"]["task_id"]
        expected_epoch = request_value["expected_parent_epoch"]
        expected_revision = request_value["expected_parent_revision"]
        if (journal.get("parent_root") != str(self.root)
                or journal.get("parent_task_id") != request_value["parent_task_id"]
                or journal.get("child_task_id") != child_task_id
                or journal.get("expected_parent_epoch") != expected_epoch
                or journal.get("expected_parent_revision") != expected_revision):
            raise _prepared_refused(
                "fact 1/5 journal bindings",
                "journal parent_root / parent_task_id / child_task_id / epoch / revision do not match the resume request and parent root")
        # The create derived these from the parent as it was when the journal
        # was written: the request's own CAS values, not the current state.
        child_contract, parent_relpath, link_id, binding = self._derive_child_create(
            request_value, contract, {"epoch": expected_epoch, "revision": expected_revision},
            self._canonical_parent_depth(contract, self.root) + 1)
        if journal.get("parent_link_id") != link_id:
            raise _prepared_refused(
                "fact 1/5 journal bindings",
                f"journal parent_link_id {journal.get('parent_link_id')!r} is not the link the request derives ({link_id!r})")
        events = parent.get("events", [])
        landed = [event for event in events if event.get("event_type") in {"CHILD_CREATED", "CHILD_ATTACHED"}
                  and ((event.get("payload") or {}).get("child") or {}).get("task_id") == child_task_id]
        if landed or any((event.get("payload") or {}).get("request_id") == request_id for event in events):
            raise _prepared_refused(
                "fact 2/5 parent side not applied",
                f"the parent already carries an event for request {request_id!r} / child {child_task_id!r} "
                f"({len(landed)} CHILD_CREATED / CHILD_ATTACHED found): this is not a prepared create")
        if child_task_id in active_edges(events):
            raise _prepared_refused(
                "fact 2/5 parent side not applied", f"child {child_task_id!r} is already an active edge of the parent")
        child_root_value = journal.get("child_root")
        if not isinstance(child_root_value, str) or not child_root_value:
            raise _prepared_refused("fact 3/5 child location", "the journal carries no child_root")
        child_root = Path(child_root_value)
        try:
            child_root.relative_to(self.authorized_root)
            assert_safe_path(child_root, root=self.root, allow_missing=True)
        except Exception as exc:
            raise _prepared_refused("fact 3/5 child location", f"child location is unsafe: {exc}") from exc
        if child_root.parent != self.root / "subtasks":
            raise _prepared_refused(
                "fact 3/5 child location",
                f"child directory {child_root_value!r} is not a direct subtasks member of {str(self.root)!r}")
        child_present = child_root.exists()
        child_event_present = False
        if child_present:
            if child_root.is_symlink() or not child_root.is_dir():
                raise _prepared_refused(
                    "fact 3/5 child location", f"child path {child_root_value!r} is not a real directory")
            step_ids = {str(entry.get("step_id")) for entry in request_value.get("child_step_briefs") or []}
            # os.walk, not the scoped iterator: the volatile directories the
            # scoped walk prunes (tmp/, cache/) must be seen empty here.
            for current, dirnames, filenames in os.walk(child_root, followlinks=False):
                for name in dirnames + filenames:
                    path = Path(current) / name
                    if path.is_symlink():
                        raise MutationRejected("PATH_ESCAPE", f"symlink in the uncommitted child tree refused: {path}")
                    relative = path.relative_to(child_root).as_posix()
                    if relative in {_JOURNAL, _RECOVERY}:
                        raise _prepared_refused(
                            "fact 4/5 child tree",
                            f"{relative} is present in the child tree: the create was marked, this is not a prepared create")
                    if path.is_file() and relative.startswith("runtime/receipts/"):
                        raise _prepared_refused(
                            "fact 4/5 child tree",
                            f"{relative} is a receipt: receipts are written after the child_committed rewrite, this is not a prepared create")
                    parts = relative.split("/")
                    in_step_area = relative.startswith("runtime/steps/") and len(parts) >= 4 and parts[2] in step_ids
                    if relative in {"tmp", "cache"}:
                        continue
                    if relative.startswith("tmp/") or relative.startswith("cache/"):
                        allowed = False  # the bootstrap leaves both empty
                    elif path.is_dir():
                        allowed = (relative in _PREPARED_CHILD_DIRS
                                   or (relative.startswith("runtime/steps/") and len(parts) >= 3 and parts[2] in step_ids))
                    else:
                        allowed = (relative in _PREPARED_CHILD_FILES
                                   or (in_step_area and parts[-1] == "BRIEF.yaml")
                                   or relative.endswith(".lock"))
                    if not allowed:
                        raise _prepared_refused(
                            "fact 4/5 child tree", f"unexpected entry {relative!r} in the uncommitted child tree")
            contract_path = child_root / "task-contract.yaml"
            if contract_path.exists():
                try:
                    actual_contract = _read_contract(child_root)
                except Exception as exc:
                    raise _prepared_refused(
                        "fact 4/5 child tree", f"child task-contract.yaml does not read as a task contract: {exc}") from exc
                if actual_contract != child_contract:
                    raise _prepared_refused(
                        "fact 4/5 child tree", "child task-contract.yaml differs from the contract the request derives")
            event_path = child_root / "runtime" / "state" / "events.jsonl"
            if event_path.exists() and event_path.read_bytes().strip():
                lines = [line for line in event_path.read_text(encoding="utf-8").splitlines() if line.strip()]
                if len(lines) != 1:
                    raise _prepared_refused(
                        "fact 5/5 child event",
                        f"{len(lines)} events in the child tree: the prepared window writes at most the CREATED event")
                try:
                    event = json.loads(lines[0])
                except json.JSONDecodeError as exc:
                    raise _prepared_refused("fact 5/5 child event", f"child event is not readable JSON: {exc}") from exc
                expected_payload = {"execution_state": "PENDING", "acceptance_state": "PENDING",
                                    "result_id": "child-create:" + request_id,
                                    "parent_root_relpath": parent_relpath, **binding}
                payload = event.get("payload") or {}
                if (not isinstance(event, dict) or event.get("event_type") != "CREATED"
                        or event.get("task_id") != child_task_id or event.get("epoch") != 0
                        or any(payload.get(key) != value for key, value in expected_payload.items())):
                    raise _prepared_refused(
                        "fact 5/5 child event", "the child event is not the CREATED event the request derives")
                if _stable_actor_identity(event.get("actor") or {}) != _stable_actor_identity(actor_value):
                    raise _resume_executor_mismatch(event.get("actor"), actor_value, event_label="uncommitted child CREATED event")
                child_event_present = True
        return {"child_root": child_root, "child_present": child_present, "child_event_present": child_event_present}

    def _rollback_prepared_child_create(self, journal: Mapping[str, Any], request_value: Mapping[str, Any],
                                        facts: Mapping[str, Any]) -> dict[str, Any]:
        """Roll back a verified ``prepared`` journal.

        Under the lease, with the journal re-read first, the uncommitted child
        tree is deleted entry by entry (the create's own, now empty
        ``subtasks/`` directory with it), then the journal and the killed
        transaction's own ``prepared`` ``.mutation-journal.json`` on the parent
        are preserved byte-for-byte in the recovery history (stage
        ``before-clear``) and deleted.  Nothing else changes: no
        event, no receipt, no recovery mark is written or cleared -- a marker
        another failure left stays for ``repair-apply``.  A failure after the
        first deletion marks the parent, as every resume path does.
        """
        from .repair import _preserve_recovery_record
        child_root = facts["child_root"]
        try:
            with file_lock(self.root):
                if _read_child_journal(self.root) != journal:
                    raise MutationRejected("BLOCKED", "the child-create journal changed while the resume was verified")
                if child_root.exists():
                    _remove_uncommitted_child_tree(child_root)
                subtasks = child_root.parent
                try:
                    subtasks.rmdir()
                except OSError:
                    pass
                _preserve_recovery_record(self.root, _CHILD_JOURNAL, stage="before-clear")
                _child_journal_path(self.root).unlink(missing_ok=True)
                mutation_journal = self.root / _JOURNAL
                assert_safe_path(mutation_journal, root=self.root, allow_missing=True, require_regular=True)
                if mutation_journal.exists():
                    value = _read_json_object_or_none(mutation_journal)
                    if (isinstance(value, dict) and value.get("schema") == "mutation-journal"
                            and value.get("version") == "v1" and value.get("phase") == "prepared"
                            and value.get("root") in (None, str(self.root))):
                        _preserve_recovery_record(self.root, _JOURNAL, stage="before-clear")
                        mutation_journal.unlink()
                final = readback_runtime(self.root)
        except MutationRejected:
            raise
        except BaseException as exc:
            try:
                self.mark_recovery(exc)
            except BaseException:
                pass
            raise
        return {**final, "event": None, "receipt": None, "child": None, "binding": None,
                "resumed": True, "rolled_back": True,
                "child_task_id": request_value["child_contract"]["task_id"],
                "child_root": str(child_root), "child_removed": facts["child_present"],
                "child_event_removed": facts["child_event_present"]}

    def child_create(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Canonical guarded child writer; no compatibility fallback is used."""
        try:
            request_value = validate_document("child-create-request", dict(request))
            actor_value = _actor(actor)
        except MutationRejected:
            raise
        except Exception as exc:
            raise MutationRejected("SCHEMA_INVALID", f"invalid child-create request: {exc}") from exc
        try:
            assert_safe_path(self.authorized_root, allow_missing=False)
            assert_safe_path(self.root, root=self.authorized_root, allow_missing=False)
            _assert_no_child_recovery(self.root)
        except MutationRejected:
            raise
        except Exception as exc:
            raise MutationRejected("PATH_ESCAPE", f"authorized parent path is unsafe: {exc}") from exc
        target = {
            "schema": "typed-target", "version": "v1", "target_type": "directory",
            "path": str(self.root / "subtasks"), "operation": "create",
            "capability": "task.write", "scope": "task-subtasks",
        }
        try:
            target_value = validate_typed_target(target)
        except Exception as exc:
            raise MutationRejected("TARGET_NOT_AUTHORIZED", str(exc)) from exc
        if any(target_value.get(key) != target[key] for key in ("target_type", "operation", "capability", "scope")):
            raise MutationRejected("TARGET_NOT_AUTHORIZED", "child-create target is not task-subtasks directory create")
        parent = self._mutation_readback()
        contract = parent["contract"]
        state = parent["state"]
        if request_value["parent_task_id"] != contract["task_id"]:
            raise MutationRejected("IDENTITY_MISMATCH", "request parent_task_id does not match canonical parent")
        prior = [event for event in parent["events"] if (event.get("payload") or {}).get("request_id") == request_value["request_id"]]
        if prior:
            event = prior[0]
            event_payload = event.get("payload") or {}
            event_parent = event_payload.get("parent") or {}
            event_child = event_payload.get("child") or {}
            child_id = event_child.get("task_id")
            requested_id = request_value["child_contract"].get("task_id")
            if (len(prior) != 1 or child_id != requested_id
                    or event.get("actor", {}) != actor_value
                    or request_value["expected_parent_epoch"] != event_parent.get("epoch")
                    or request_value["expected_parent_revision"] != event_parent.get("revision_before")
                    or request_value.get("depth_confirmation") != event_payload.get("depth_confirmation")):
                raise MutationRejected("REPLAY_CONFLICT", "request_id was committed with different content")
            if int(event_child.get("depth", 1)) > 1:
                if self.authorization_verifier is None:
                    raise MutationRejected("AUTHORIZATION_UNAVAILABLE", "no external authorization verifier is configured")
                try:
                    authorized = self.authorization_verifier(dict(event_payload.get("depth_confirmation") or {}))
                except Exception as exc:
                    raise MutationRejected("AUTHORIZATION_REQUIRED", f"depth authorization could not be verified: {exc}") from exc
                if authorized is not True:
                    raise MutationRejected("AUTHORIZATION_REQUIRED", "depth authorization was not accepted by the caller boundary")
            child_relpath = event_child.get("root_relpath")
            child_root = self.authorized_root / str(child_relpath)
            relocated = False
            if not child_root.exists():
                # A guarded child-rename keeps the identity and changes only the
                # basename: locate by identity, then let readback_child_binding
                # verify the SUBTREE_RELOCATED chain before anything is trusted.
                from .reparent import _matching_tasks
                found = _matching_tasks(self.authorized_root, {child_id})
                if len(found) == 1:
                    child_root, relocated = found[0], True
            binding = {
                "parent_task_id": event_parent.get("task_id"),
                "parent_root_relpath": event_parent.get("root_relpath"),
                "parent_link_id": event_payload.get("parent_link_id"),
                "parent_epoch": event_parent.get("epoch"),
                "parent_revision": event_parent.get("revision_before"),
                "depth": event_child.get("depth"),
            }
            if not _request_matches_child(request_value, child_root, binding):
                raise MutationRejected("REPLAY_CONFLICT", "request_id was committed with different child content")
            try:
                binding_readback = readback_child_binding(
                    self.root, child_root, event, authorized_root=self.authorized_root
                )
            except Exception as exc:
                raise MutationRejected("BLOCKED", f"replay child readback failed: {exc}") from exc
            receipt = next((item for item in parent.get("receipts", []) if item.get("kind") == "child-create" and item.get("result", {}).get("request_id") == request_value["request_id"]), None)
            if receipt is None:
                raise MutationRejected("BLOCKED", "replay receipt is missing")
            child_snapshot = readback_runtime(child_root)
            _verify_child_receipt(receipt, event, event_child, binding_readback,
                                  allow_relocated=relocated, child_snapshot=child_snapshot)
            return {**parent, "event": event, "receipt": receipt, "child": child_snapshot, "binding": binding_readback, "replay": True}
        if request_value["expected_parent_epoch"] != state["epoch"]:
            raise MutationRejected("EPOCH_CONFLICT", "expected parent epoch is stale")
        if request_value["expected_parent_revision"] != state["revision"]:
            raise MutationRejected("CAS_CONFLICT", "expected parent revision is stale")
        child_task_id = request_value["child_contract"]["task_id"]
        try:
            duplicate_child = _canonical_child_task_id_exists(parent, self.root, child_task_id)
        except Exception as exc:
            raise MutationRejected("PATH_ESCAPE", f"child destination is unsafe: {exc}") from exc
        if duplicate_child:
            raise MutationRejected("CHILD_DESTINATION_CONFLICT", "canonical child task_id already exists")
        parent_depth = self._canonical_parent_depth(contract, self.root)
        depth = parent_depth + 1
        confirmation = request_value.get("depth_confirmation")
        if depth > 1:
            if not isinstance(confirmation, Mapping):
                raise MutationRejected("CONFIRMATION_REQUIRED", "explicit current depth confirmation is required")
            if any(confirmation.get(key) != expected for key, expected in {
                "parent_task_id": contract["task_id"], "parent_epoch": state["epoch"],
                "parent_revision": state["revision"], "confirmed_depth": depth}.items()):
                raise MutationRejected("CONFIRMATION_STALE", "depth confirmation is not current")
            if self.authorization_verifier is None:
                raise MutationRejected("AUTHORIZATION_UNAVAILABLE", "no external authorization verifier is configured")
            try:
                authorized = self.authorization_verifier(dict(confirmation))
            except Exception as exc:
                raise MutationRejected("AUTHORIZATION_REQUIRED", f"depth authorization could not be verified: {exc}") from exc
            if authorized is not True:
                raise MutationRejected("AUTHORIZATION_REQUIRED", "depth authorization was not accepted by the caller boundary")
        elif confirmation is not None:
            raise MutationRejected("CONFIRMATION_STALE", "depth confirmation is invalid at depth one")
        child_contract, parent_relpath, link_id, binding = self._derive_child_create(request_value, contract, state, depth)
        child_name = task_directory_name(child_contract["task_id"], link_id[-6:])
        child_root = self.root / "subtasks" / child_name
        try:
            assert_safe_path(self.root / "subtasks", root=self.root, allow_missing=True)
            assert_safe_path(child_root, root=self.root, allow_missing=True)
        except Exception as exc:
            raise MutationRejected("PATH_ESCAPE", str(exc)) from exc

        def commit() -> dict[str, Any]:
            current = self._mutation_readback()
            if current["state"]["epoch"] != state["epoch"] or current["state"]["revision"] != state["revision"]:
                raise MutationRejected("CAS_CONFLICT", "parent changed before child commit")
            if child_root.exists():
                raise MutationRejected("CHILD_DESTINATION_CONFLICT", "child destination already exists")
            journal_written = False
            child_fact = False
            progress = {"parent_fact": False}
            journal = {
                "schema": "child-create-journal", "version": "v1", "operation": "child-create",
                "phase": "prepared", "parent_root": str(self.root), "child_root": str(child_root),
                "parent_task_id": contract["task_id"], "child_task_id": child_contract["task_id"],
                "request_digest": content_digest(request_value), "parent_link_id": link_id,
                "expected_parent_epoch": state["epoch"], "expected_parent_revision": state["revision"],
            }
            try:
                _write_child_journal(self.root, journal)
                journal_written = True
                child_root.parent.mkdir(parents=True, exist_ok=True)
                bootstrap_task(child_root, child_contract, steps=request_value["child_step_briefs"])
                child_payload = {"execution_state": "PENDING", "acceptance_state": "PENDING", "result_id": "child-create:" + request_value["request_id"], "parent_root_relpath": parent_relpath, **binding}
                child_event = _event(child_contract["task_id"], 0, "CREATED", child_payload, actor_value)
                child_event = EventStore(child_root).append(child_event, result_id=child_payload["result_id"], expected_revision=0)
                child_fact = True
                journal["phase"] = "child_committed"
                _write_child_journal(self.root, journal)
                child_receipt = build_receipt(task_id=child_contract["task_id"], epoch=0, kind="bootstrap", result={"ok": True, "event_type": "CREATED", "result_id": child_payload["result_id"], "payload": child_payload}, source_digest=content_digest(child_event), identity=actor_value)
                ReceiptStore(child_root).write(child_receipt)
                # A process killed from here on leaves the journal in
                # child_committed: child_create_resume verifies the child side
                # by name and runs this same parent-side commit.
                return self._commit_child_create_parent_side(
                    request_value=request_value, state=state, contract=contract, child_root=child_root,
                    child_contract=child_contract, child_event=child_event, child_receipt=child_receipt,
                    journal=journal, parent_relpath=parent_relpath, link_id=link_id, depth=depth,
                    confirmation=confirmation, actor_value=actor_value, progress=progress,
                )
            except BaseException as exc:
                child_event_path = child_root / "runtime" / "state" / "events.jsonl"
                assert_safe_path(child_event_path, root=child_root, allow_missing=True, require_regular=True)
                child_fact = child_fact or (child_event_path.exists() and bool(child_event_path.read_bytes()))
                if journal_written and (child_fact or progress["parent_fact"]):
                    journal["phase"] = "needs_recovery"
                    journal["error"] = str(exc)
                    try:
                        _write_child_journal(self.root, journal)
                    except BaseException:
                        pass
                    try:
                        if child_fact:
                            MutationService(child_root, authorized_root=self.authorized_root).mark_recovery(exc)
                        if progress["parent_fact"]:
                            self.mark_recovery(exc)
                    except BaseException:
                        pass
                else:
                    if journal_written:
                        _child_journal_path(self.root).unlink(missing_ok=True)
                    if child_root.exists():
                        for path in sorted(iter_scoped_paths(child_root), reverse=True):
                            _reject_scoped_symlink(path, operation="child cleanup")
                            if path.is_file(): path.unlink()
                            elif path.is_dir(): path.rmdir()
                        child_root.rmdir()
                raise
        return _transaction(self.root, commit, allow_child_journal=True)

    def child_create_resume(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Finish an interrupted child-create whose facts are already on disk.

        A child-create commit that fails after its durable facts landed leaves
        ``.child-create-journal.json`` behind in ``needs_recovery``, and no
        ordinary writer or repair ever clears it: every later guarded write
        stays refused by ``_assert_no_child_recovery`` and a retry of
        ``child_create`` is refused at its own preflight.  This is that
        journal's own resume command -- repair-apply never takes over another
        guarded writer's journal -- so the caller re-presents the original
        request and this method verifies every landed fact against it before
        anything is written: the committed CHILD_CREATED event, the canonical
        child tree, the child binding readback, the child-create receipt, and
        the journal's own request digest and bindings.  Only after the INDEX
        rebuild passes a strict readback is the journal marked committed,
        preserved byte-for-byte in the recovery history, and deleted together
        with the two recovery marks.  Any failed verification, rebuild, or
        readback rejects with the pre-existing recovery state untouched.

        A journal left in ``parent_committed`` is resumed by the same path:
        the process died after the CHILD_CREATED event and the child-create
        receipt landed but before the commit finalized, so no handler marked
        either tree.  Nothing about the phase is trusted -- each fact it
        claims must be found on disk by name (``_verify_parent_committed_facts``:
        request digest, receipt, event, child tree with its parent binding,
        parent active edge); any one missing rejects BLOCKED naming it, with
        nothing written.

        A journal left in ``child_committed`` is the window before that one:
        the child side landed (child tree, child CREATED event, bootstrap
        receipt) and the journal was rewritten to that phase, but the process
        died before the parent CHILD_CREATED event, so no handler ran and the
        parent side is untouched.  Each child-side fact is looked up on disk
        by name (``_verify_child_committed_facts``, 7 facts: journal
        bindings, parent side not applied, parent revision, child tree, child
        CREATED event frozen to the resume actor's stable identity, child
        bootstrap receipt, child repair-check); any one missing rejects
        BLOCKED naming it, with nothing written.  The parent side then lands
        through the same commit ``child_create`` runs after its child side.

        A journal left in ``prepared`` (the process was killed after the
        journal was written and before the child ``CREATED`` event was
        durable: nothing landed on the parent side, no handler ran, and the
        parent's own ``.mutation-journal.json`` is the killed transaction's
        ``prepared`` document) is rolled back, not resumed forward
        (``_verify_prepared_child_create`` then ``_rollback_prepared_child_create``):
        the journal must bind to the request and this parent root, the parent
        side must be untouched, the journal's ``child_root`` must be a direct
        ``subtasks/`` member of this parent holding exactly what that window
        writes (bootstrap output and at most the one child ``CREATED`` event
        by the same executor), and only then is the uncommitted child tree
        deleted and the journal -- preserved in the recovery history --
        removed, with no event, receipt or mark written or cleared.
        """
        try:
            request_value = validate_document("child-create-request", dict(request))
            actor_value = _actor(actor)
        except MutationRejected:
            raise
        except Exception as exc:
            raise MutationRejected("SCHEMA_INVALID", f"invalid child-create request: {exc}") from exc
        try:
            assert_safe_path(self.authorized_root, allow_missing=False)
            assert_safe_path(self.root, root=self.authorized_root, allow_missing=False)
        except MutationRejected:
            raise
        except Exception as exc:
            raise MutationRejected("PATH_ESCAPE", f"authorized parent path is unsafe: {exc}") from exc
        journal = _read_child_journal(self.root)
        if journal is None:
            raise MutationRejected("BLOCKED", "no child-create recovery journal is open to resume")
        phase = journal.get("phase")
        if journal.get("operation") != "child-create" or phase not in {"prepared", "needs_recovery", "committed", "parent_committed", "child_committed"}:
            raise MutationRejected(
                "BLOCKED",
                "the open child-create journal is not an interrupted create: "
                f"operation={journal.get('operation')!r} phase={phase!r} (accepted: operation child-create "
                "in phases prepared, needs_recovery, child_committed, parent_committed, committed); "
                "next: no guarded command resumes this document, inspect it by hand before any cleanup")
        parent_committed = phase == "parent_committed"
        child_committed = phase == "child_committed"
        if journal.get("request_digest") != content_digest(request_value):
            if parent_committed:
                raise _parent_committed_refused(
                    "fact 1/5 request digest", "the journal request_digest does not match the resume request")
            if child_committed:
                raise _child_committed_refused(
                    "fact 1/7 request digest", "the journal request_digest does not match the resume request")
            raise MutationRejected("DIGEST_MISMATCH", "resume request does not match the journaled child-create request")
        # Canonical facts stay fully verified; only the possibly stale INDEX is
        # skipped here, the same narrow opt-out repair planning uses.
        try:
            parent = readback_runtime(self.root, allow_stale_index=True)
        except Exception as exc:
            raise MutationRejected("BLOCKED", f"resume parent canonical readback failed: {exc}") from exc
        if request_value["parent_task_id"] != parent["contract"]["task_id"]:
            raise MutationRejected("IDENTITY_MISMATCH", "request parent_task_id does not match canonical parent")
        if phase == "prepared":
            # Killed before the child CREATED event was durable: nothing
            # landed on the parent side, so the create is rolled back after
            # every fact the journal claims was found on disk by name.
            facts = self._verify_prepared_child_create(journal, request_value, parent, actor_value)
            return self._rollback_prepared_child_create(journal, request_value, facts)
        if parent_committed:
            # No handler marked either tree after that phase, so each fact it
            # claims is looked up on disk by name before the shared
            # verification and the zero-write finalization run.
            _verify_parent_committed_facts(journal, request_value, parent,
                                           parent_root=self.root, authorized_root=self.authorized_root)
        if child_committed:
            # Killed between the child_committed rewrite and the parent event:
            # no handler ran, so the child side is looked up on disk by name
            # and the parent side must still be untouched; then the same
            # parent-side commit child_create runs lands under the lease.
            child_side = _verify_child_committed_facts(
                journal, request_value, parent, parent_root=self.root,
                authorized_root=self.authorized_root, actor_value=actor_value,
                authorization_verifier=self.authorization_verifier)
            return self._finalize_child_committed(journal, request_value, child_side, actor_value)
        prior = [event for event in parent["events"]
                 if (event.get("payload") or {}).get("request_id") == request_value["request_id"]]
        if not prior:
            raise MutationRejected("BLOCKED", "child-create facts are incomplete: no committed CHILD_CREATED event for this request")
        if len(prior) != 1 or prior[0].get("event_type") != "CHILD_CREATED":
            raise MutationRejected("BLOCKED", "child-create facts are incomplete: ambiguous request events")
        event = prior[0]
        event_payload = event.get("payload") or {}
        event_parent = event_payload.get("parent") or {}
        event_child = event_payload.get("child") or {}
        child_id = event_child.get("task_id")
        requested_id = request_value["child_contract"].get("task_id")
        # The frozen actor carries the creating process's own identity, which
        # no later process, session or reboot can present again: only the
        # stable actor identity is compared here (the child_create replay path
        # still compares the whole actor).  Its refusal names the two fields
        # and the flags that present the original executor again.
        if _stable_actor_identity(event.get("actor")) != _stable_actor_identity(actor_value):
            raise _resume_executor_mismatch(event.get("actor"), actor_value, event_label="committed CHILD_CREATED event")
        if (child_id != requested_id
                or request_value["expected_parent_epoch"] != event_parent.get("epoch")
                or request_value["expected_parent_revision"] != event_parent.get("revision_before")
                or request_value.get("depth_confirmation") != event_payload.get("depth_confirmation")):
            raise MutationRejected("REPLAY_CONFLICT", "the committed CHILD_CREATED event does not match the resume request")
        if int(event_child.get("depth", 1)) > 1:
            if self.authorization_verifier is None:
                raise MutationRejected("AUTHORIZATION_UNAVAILABLE", "no external authorization verifier is configured")
            try:
                authorized = self.authorization_verifier(dict(event_payload.get("depth_confirmation") or {}))
            except Exception as exc:
                raise MutationRejected("AUTHORIZATION_REQUIRED", f"depth authorization could not be verified: {exc}") from exc
            if authorized is not True:
                raise MutationRejected("AUTHORIZATION_REQUIRED", "depth authorization was not accepted by the caller boundary")
        child_relpath = event_child.get("root_relpath")
        if not isinstance(child_relpath, str) or not child_relpath:
            raise MutationRejected("BLOCKED", "child-create facts are incomplete: the child root_relpath is missing")
        if (journal.get("parent_task_id") != event_parent.get("task_id")
                or journal.get("child_task_id") != child_id
                or journal.get("parent_link_id") != event_payload.get("parent_link_id")
                or journal.get("expected_parent_epoch") != event_parent.get("epoch")
                or journal.get("expected_parent_revision") != event_parent.get("revision_before")):
            raise MutationRejected("BLOCKED", "the child-create journal contradicts the committed CHILD_CREATED event")
        child_root = self.authorized_root / child_relpath
        if journal.get("child_root") not in (None, str(child_root)):
            raise MutationRejected("BLOCKED", "the child-create journal child_root contradicts the committed event")
        binding = {
            "parent_task_id": event_parent.get("task_id"),
            "parent_root_relpath": event_parent.get("root_relpath"),
            "parent_link_id": event_payload.get("parent_link_id"),
            "parent_epoch": event_parent.get("epoch"),
            "parent_revision": event_parent.get("revision_before"),
            "depth": event_child.get("depth"),
        }
        if not _request_matches_child(request_value, child_root, binding):
            raise MutationRejected("REPLAY_CONFLICT", "the committed child content differs from the resume request")
        try:
            binding_readback = readback_child_binding(
                self.root, child_root, event, authorized_root=self.authorized_root,
                allow_stale_index=True,
            )
        except Exception as exc:
            raise MutationRejected("BLOCKED", f"resume child binding readback failed: {exc}") from exc
        receipt = next((item for item in parent.get("receipts", []) if item.get("kind") == "child-create" and item.get("result", {}).get("request_id") == request_value["request_id"]), None)
        if receipt is None:
            raise MutationRejected("BLOCKED", "child-create facts are incomplete: the child-create receipt is missing")
        _verify_child_receipt(receipt, event, event_child, binding_readback)
        from .repair import _preserve_recovery_record
        try:
            with file_lock(self.root):
                if _read_child_journal(self.root) != journal:
                    raise MutationRejected("BLOCKED", "the child-create journal changed while the resume was verified")
                # The INDEX is rebuilt with the one runtime manifest first, and
                # the strict readback must pass before any recovery evidence is
                # cleared; a failure here leaves journal and marks untouched.
                _refresh_index(self.root)
                readback_runtime(self.root)
                for recovery_name in (_RECOVERY, _JOURNAL):
                    recovery_path = self.root / recovery_name
                    assert_safe_path(recovery_path, root=self.root, allow_missing=True, require_regular=True)
                    if recovery_path.exists():
                        _preserve_recovery_record(self.root, recovery_name, stage="before-clear")
                        recovery_path.unlink()
                committed = dict(journal)
                committed.pop("error", None)
                committed["phase"] = "committed"
                _write_child_journal(self.root, committed)
                _preserve_recovery_record(self.root, _CHILD_JOURNAL, stage="before-clear")
                _child_journal_path(self.root).unlink(missing_ok=True)
                final = readback_runtime(self.root)
        except MutationRejected:
            raise
        except BaseException as exc:
            # Fail closed: a cleared journal stays cleared and the rebuilt
            # INDEX stays rebuilt (both are the canonical state a retry or an
            # ordinary repair would write), but the tree is never left without
            # a durable outcome marker.
            try:
                self.mark_recovery(exc)
            except BaseException:
                pass
            raise
        return {**final, "event": event, "receipt": receipt,
                "child": readback_runtime(child_root), "binding": binding_readback,
                "resumed": True}

    def validate(self) -> dict[str, Any]:
        return readback_runtime(self.root)

    def readback(self) -> dict[str, Any]:
        return readback_runtime(self.root)

    def project(self) -> dict[str, Any]:
        return self.readback()

    def mark_recovery(self, error: BaseException) -> None:
        """Durably block a tree whose canonical projection cannot be read."""
        marker = self.root / _RECOVERY
        value = {"schema": "recovery", "version": "v1", "needs_recovery": True, "error": str(error)}
        try:
            with file_lock(self.root):
                _journal(self.root, {"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(self.root), "error": str(error)})
                assert_safe_path(marker, root=self.root, allow_missing=True, require_regular=True)
                _atomic_write(marker, json.dumps(value, sort_keys=True) + "\n")
                observed = json.loads(marker.read_text(encoding="utf-8"))
                if observed != value or not marker.is_file() or marker.is_symlink():
                    raise OSError("recovery marker readback is not durable")
        except MutationRejected:
            raise
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            raise MutationRejected("RECOVERY_MARKER_UNAVAILABLE", f"recovery marker unavailable: {exc}") from exc

    def _mutation_readback(self, *, recovery_capability: object | None = None) -> dict[str, Any]:
        try:
            allow_stale_index = recovery_capability is _INDEX_RECOVERY_CAPABILITY
            if recovery_capability is not None and not allow_stale_index:
                raise MutationRejected("SCHEMA_INVALID", "invalid stale INDEX recovery capability")
            return readback_runtime(self.root, allow_stale_index=allow_stale_index)
        except MetadataIntegrityError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, RuntimeIntegrityError) and "canonical source drift" in str(exc):
                # The drift refusal was raised before anything was written: it is
                # an actionable refusal, not a recovery condition, so it carries
                # the drifted files and the guarded re-record command like the
                # Phase 3 readback instead of a bare code.
                raise MutationRejected("BLOCKED", str(exc), details=source_drift_details(source_drift(self.root))) from exc
            raise MutationRejected("BLOCKED", f"canonical readback failed; recovery required: {exc}") from exc

    @staticmethod
    def _recovery_evidence_present(root: Path) -> bool:
        if (root / _RECOVERY).is_file():
            return True
        journal = root / _JOURNAL
        if not journal.is_file():
            return False
        try:
            value = json.loads(journal.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return True
        return not (
            isinstance(value, Mapping)
            and value.get("schema") == "mutation-journal"
            and value.get("version") == "v1"
            and value.get("phase") == "prepared"
        )

    @staticmethod
    def _index_recovery_is_authorized(root: Path, snapshot: Mapping[str, Any]) -> bool:
        """Recognize only the framework's INDEX-only recovery marker.

        The marker is not canonical authority.  It is accepted here only when
        tolerant readback independently proves that the contract, event log,
        reducer state, projection manifest, receipts, and evidence are sound,
        and the durable recovery metadata names exactly the INDEX drift.
        """
        if (snapshot.get("index_valid")
                or not _is_index_stale_reason(snapshot.get("index_error"))):
            return False
        return _recovery_evidence_authorized(root)

    def _mutate(self, kind: str, payload: Mapping[str, Any], *, actor: Mapping[str, Any] | None,
                expected_epoch: int | None, result_id: str | None, step_id: str | None = None,
                receipt_kind: str, attempt_id: str | None = None, target: Mapping[str, Any] | None = None,
                recovery_capability: object | None = None) -> dict[str, Any]:
        allow_stale_index_recovery = recovery_capability is _INDEX_RECOVERY_CAPABILITY
        if recovery_capability is not None and not allow_stale_index_recovery:
            raise MutationRejected("SCHEMA_INVALID", "invalid stale INDEX recovery capability")
        if allow_stale_index_recovery and kind != "ABANDONED":
            raise MutationRejected(
                "SCHEMA_INVALID",
                "stale INDEX recovery is restricted to ABANDONED",
            )
        _target_gate(self.root, target)
        try:
            actor_value = _actor(actor)
        except MutationRejected as identity_error:
            # Preserve deterministic stale-epoch diagnostics without entering a
            # writer transaction.  Readback is shared/read-only and cannot
            # create the lock, journal, cache, or recovery markers.
            if expected_epoch is not None:
                try:
                    current_epoch = readback_runtime(self.root)["state"]["epoch"]
                except (OSError, RuntimeError, ValueError, KeyError):
                    raise identity_error
                if expected_epoch != current_epoch:
                    raise MutationRejected("EPOCH_CONFLICT", f"expected epoch {expected_epoch}, current {current_epoch}")
            raise
        def commit():
            # Preparation and preflight intentionally happen inside the same
            # lease as the commit.  This is the snapshot/CAS boundary.
            current = self._mutation_readback(
                recovery_capability=recovery_capability
            )
            if current.get("needs_recovery") and not (
                    allow_stale_index_recovery
                    and self._index_recovery_is_authorized(self.root, current)):
                if (allow_stale_index_recovery
                        and not self._recovery_evidence_present(self.root)):
                    self.mark_recovery(
                        RuntimeIntegrityError(
                            current.get("index_error") or "INDEX recovery authorization failed"
                        )
                    )
                raise MutationRejected("BLOCKED", "task has needs_recovery state; repair must resolve the journal")
            if (allow_stale_index_recovery
                    and not current.get("index_valid")
                    and not self._index_recovery_is_authorized(self.root, current)):
                if not self._recovery_evidence_present(self.root):
                    self.mark_recovery(
                        RuntimeIntegrityError(
                            current.get("index_error") or "INDEX recovery authorization failed"
                        )
                    )
                raise MutationRejected(
                    "BLOCKED",
                    "stale INDEX requires an exact recovery marker or journal",
                )
            contract = current["contract"]
            epoch = current["state"]["epoch"]
            if expected_epoch is not None and expected_epoch != epoch:
                raise MutationRejected("EPOCH_CONFLICT", f"expected epoch {expected_epoch}, current {epoch}")
            payload_value = dict(payload)
            if kind == "DISPATCHED" and not payload_value.get("attempt_id"):
                attempt = dispatch_attempt_binding(contract["task_id"], epoch, actor_value)
                payload_value["attempt_id"] = attempt["attempt_id"]
                payload_value["attempt"] = attempt
                if actor_value.get("dispatch_id") is not None:
                    # Bind the dispatch id at the payload top level as well as
                    # in the nested attempt (the ``dispatch`` writer already
                    # does), so the reader's top-level/attempt agreement rule
                    # holds for every DISPATCHED event the framework writes.
                    payload_value["dispatch_id"] = actor_value["dispatch_id"]
            if kind in {"EXECUTION_RECORDED", "REVIEW_RECORDED"} and not payload_value.get("attempt_id") and current["state"].get("attempt_id"):
                payload_value["attempt_id"] = current["state"]["attempt_id"]
            if result_id:
                payload_value["result_id"] = result_id
            if kind == "EXECUTION_RECORDED" and str(payload_value.get("status", payload_value.get("execution_state", ""))).upper() in {"SUCCEEDED", "OK"} and not payload_value.get("evidence"):
                raise MutationRejected("BLOCKED", "completion evidence is required", details={"read_only": True})
            if kind == "REVIEW_RECORDED" and str(payload_value.get("decision", "")).upper() == "REWORK_REQUIRED":
                required_rework = ("attempt_id", "continues_from", "step_id", "brief_sha",
                                   "source_artifact_digest", "reviewer_identity", "next_attempt_id")
                if any(not payload_value.get(key) for key in required_rework):
                    raise MutationRejected("SCHEMA_INVALID", "REWORK_REQUIRED requires its current attempt and immutable binding")
                if payload_value["continues_from"] != contract["task_id"]:
                    raise MutationRejected("IDENTITY_MISMATCH", "REWORK_REQUIRED must bind continues_from to the current task")
                if payload_value["attempt_id"] != current["state"].get("attempt_id"):
                    raise MutationRejected("IDENTITY_MISMATCH", "REWORK_REQUIRED attempt is not current")
            event = _event(contract["task_id"], epoch, kind, payload_value, actor_value, step_id=step_id)
            validate_document("runtime-event", event)
            if result_id:
                for prior in current["events"]:
                    prior_payload = prior.get("payload", {})
                    if isinstance(prior_payload, Mapping) and prior_payload.get("result_id") == result_id:
                        if content_digest(_replay_comparison_identity(prior)) == content_digest(_replay_comparison_identity(event)):
                            return current
                        raise MutationRejected("REPLAY_CONFLICT", f"result_id already committed: {result_id}")
            state = current["state"]
            if kind == "DISPATCHED" and state["execution_state"] not in {"PENDING", "READY"}:
                raise MutationRejected("BLOCKED", "dispatch requires PENDING or READY execution")
            if kind == "ACCEPTED":
                if state["execution_state"] != "SUCCEEDED":
                    raise MutationRejected("BLOCKED", "accept requires SUCCEEDED execution")
                if state["acceptance_state"] == "ACCEPTED":
                    raise MutationRejected("BLOCKED", "task has already been accepted")
            if kind == "SUPERSEDED" and state["execution_state"] not in {"FAILED", "BLOCKED", "CANCELLED"}:
                raise MutationRejected("BLOCKED", "supersede requires FAILED, BLOCKED, or CANCELLED; passed tasks are immutable")
            if kind == "SUPERSEDED" and any(payload_value.get(key) in (None, "") for key in ("successor_task_id", "successor_root", "source_artifact_digest")):
                raise MutationRejected("SCHEMA_INVALID", "supersede requires successor binding")
            if kind == "BLOCKED" and state["execution_state"] in {"SUCCEEDED", "CANCELLED"}:
                raise MutationRejected("BLOCKED", "terminal task cannot be blocked")
            if kind == "REVISION_REQUESTED":
                required = ("task_id", "step_id", "epoch", "attempt_id", "brief_sha",
                            "source_artifact_digest", "review_identity")
                if any(payload_value.get(key) in (None, "") for key in required):
                    raise MutationRejected("SCHEMA_INVALID", "REVISION_REQUESTED requires its immutable binding")
                if payload_value["task_id"] != contract["task_id"] or payload_value["epoch"] != epoch:
                    raise MutationRejected("EPOCH_CONFLICT", "revision request task/epoch is not current")
                review_identity = payload_value["review_identity"]
                if not isinstance(review_identity, Mapping):
                    raise MutationRejected("IDENTITY_MISMATCH", "review_identity must be an object")
                for author_key, reviewer_key in (("author_process_id", "reviewer_process_id"),
                                                 ("author_session_id", "reviewer_session_id"),
                                                 ("author_dispatch_id", "reviewer_dispatch_id")):
                    if review_identity.get(author_key) == review_identity.get(reviewer_key):
                        raise MutationRejected("IDENTITY_MISMATCH", f"{author_key} and {reviewer_key} must differ")
            if kind == "FINAL_REVIEW_RECORDED" and any(payload_value.get(key) in (None, "") for key in ("final_artifact_digest", "scope", "review_receipt_id")):
                raise MutationRejected("SCHEMA_INVALID", "FINAL_REVIEW_RECORDED requires artifact, scope, and review receipt")
            receipt = build_receipt(
                task_id=contract["task_id"], epoch=epoch, kind=receipt_kind,
                result={"ok": True, "event_type": kind, "result_id": result_id,
                        "payload": payload_value},
                source_digest=content_digest(event), step_id=step_id,
                attempt_id=attempt_id or payload_value.get("attempt_id"), identity=actor_value)
            self.receipts.preflight(receipt)
            try:
                if allow_stale_index_recovery:
                    committed_event = self.events._append_with_capability(
                        event,
                        capability=_INDEX_RECOVERY_CAPABILITY,
                        result_id=result_id,
                    )
                else:
                    committed_event = self.events.append(
                        event, result_id=result_id,
                    )
            except StaleEpochError as exc:
                raise MutationRejected("EPOCH_CONFLICT", str(exc)) from exc
            except CASConflictError as exc:
                raise MutationRejected("CAS_CONFLICT", str(exc)) from exc
            committed_receipt = self.receipts.write(receipt)
            _refresh_index(self.root)
            snapshot = self.readback()
            snapshot.update({"event": committed_event, "receipt": committed_receipt})
            return snapshot
        return _transaction(
            self.root, commit,
            allow_recovery=(
                allow_stale_index_recovery
                and self._recovery_evidence_present(self.root)
            ),
        )

    def transition(self, event_type: str, payload: Mapping[str, Any] | None = None, *, actor: Mapping[str, Any] | None = None,
                   expected_epoch: int | None = None, result_id: str | None = None, step_id: str | None = None,
                   target: Mapping[str, Any] | None = None,
                   recovery_capability: object | None = None) -> dict[str, Any]:
        allowed = {"DISPATCHED", "ACCEPTED", "BLOCKED", "REOPENED", "CONTINUED", "ABANDONED", "SUPERSEDED"}
        if event_type not in allowed:
            raise MutationRejected("SCHEMA_INVALID", f"unsupported transition: {event_type}")
        if event_type in {"REOPENED", "CONTINUED"}:
            _actor(actor)
            current = self.readback()["state"]["epoch"]
            reopen_epoch: int = current if expected_epoch is None else expected_epoch
            # EventStore applies REOPENED at current+1; the public expected epoch is old epoch.
            _target_gate(self.root, target)
            reopen_payload = dict(payload or {})
            reopen_payload.setdefault("continues_from", self.readback()["contract"]["task_id"])
            result = self._mutate_reopen(reopen_payload, actor=actor, expected_epoch=reopen_epoch, result_id=result_id, step_id=step_id, event_type=event_type)
            return result
        receipt_kind = "completion" if event_type == "ACCEPTED" else ("review" if event_type == "BLOCKED" else ("supersede" if event_type == "SUPERSEDED" else "execution"))
        return self._mutate(
            event_type, payload or {}, actor=actor, expected_epoch=expected_epoch,
            result_id=result_id, step_id=step_id, receipt_kind=receipt_kind,
            target=target,
            recovery_capability=recovery_capability,
        )

    def _mutate_reopen(self, payload: Mapping[str, Any], *, actor: Mapping[str, Any] | None,
                       expected_epoch: int, result_id: str | None, step_id: str | None, event_type: str = "REOPENED") -> dict[str, Any]:
        actor_value = _actor(actor)
        def commit():
            current = self._mutation_readback()
            if current["state"]["epoch"] != expected_epoch:
                raise MutationRejected("EPOCH_CONFLICT", "reopen epoch mismatch")
            epoch = expected_epoch + 1
            contract = current["contract"]
            value_payload = dict(payload)
            if result_id:
                value_payload["result_id"] = result_id
            event = _event(contract["task_id"], epoch, event_type, value_payload, actor_value, step_id=step_id)
            if result_id:
                for prior in current["events"]:
                    if (prior.get("payload") or {}).get("result_id") == result_id:
                        if content_digest(_replay_comparison_identity(prior)) == content_digest(_replay_comparison_identity(event)):
                            return current
                        raise MutationRejected("REPLAY_CONFLICT", f"result_id already committed: {result_id}")
            receipt = build_receipt(
                task_id=contract["task_id"], epoch=epoch, kind="execution",
                result={"ok": True, "event_type": event_type, "result_id": result_id,
                        "payload": value_payload},
                source_digest=content_digest(event), identity=actor_value)
            self.receipts.preflight(receipt)
            committed_event = self.events.append(event, result_id=result_id)
            committed_receipt = self.receipts.write(receipt)
            _refresh_index(self.root)
            snapshot = self.readback()
            snapshot.update({"event": committed_event, "receipt": committed_receipt})
            return snapshot
        return _transaction(self.root, commit)

    def record_execution(self, status: str, *, actor: Mapping[str, Any] | None = None, expected_epoch: int | None = None,
                         result_id: str | None = None, step_id: str | None = None, evidence: list[Any] | None = None,
                         attempt_id: str | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload = {"status": status, "evidence": list(evidence or [])}
        if attempt_id:
            payload["attempt_id"] = attempt_id
        return self._mutate("EXECUTION_RECORDED", payload, actor=actor, expected_epoch=expected_epoch, result_id=result_id, step_id=step_id, receipt_kind="execution", attempt_id=attempt_id, target=target)

    def record_review(self, decision: str, *, actor: Mapping[str, Any] | None = None, expected_epoch: int | None = None,
                      result_id: str | None = None, step_id: str | None = None,
                      payload: Mapping[str, Any] | None = None, attempt_id: str | None = None) -> dict[str, Any]:
        value = {"decision": decision, **dict(payload or {})}
        return self._mutate("REVIEW_RECORDED", value, actor=actor, expected_epoch=expected_epoch, result_id=result_id, step_id=step_id, receipt_kind="review", attempt_id=attempt_id)

    def completion_check(self, *, snapshot: Mapping[str, Any] | None = None) -> dict[str, Any]:
        snapshot = dict(snapshot or self.readback())
        state = snapshot["state"]
        receipts = list(snapshot["receipts"]) if "receipts" in snapshot else self.receipts.list()
        current_epoch = state["epoch"]
        current_receipts = [receipt for receipt in receipts if receipt["task_id"] == snapshot["contract"]["task_id"] and receipt["epoch"] == current_epoch]
        final_receipts = [r for r in current_receipts if r["kind"] == "final-review" and r["result"].get("ok") and r["result"].get("payload", {}).get("decision") == "ACCEPTED"]
        ordinary_reviews = [r for r in current_receipts if r["kind"] == "review" and r["result"].get("ok")]
        final_required = snapshot["contract"].get("final_review", True)
        final_ok = bool(final_receipts) if final_required else True
        eligible = (not snapshot.get("needs_recovery") and state["execution_state"] == "SUCCEEDED" and state["acceptance_state"] == "ACCEPTED" and not state.get("blockers") and not state.get("open_todos") and bool(current_receipts) and final_ok)
        profile_minimum = {"fast": 0, "standard": 1, "strict": 2}.get(snapshot["contract"].get("execution_profile", "fast"), 0)
        minimum_reviews = max(profile_minimum, int(snapshot["contract"].get("review_rounds", 0) or 0))
        review_count = len(ordinary_reviews)
        eligible = eligible and review_count >= minimum_reviews
        auto_complete = bool(snapshot["contract"].get("auto_complete", False))
        completion_state = "DONE" if eligible and auto_complete else ("AWAITING_CONFIRMATION" if eligible or (state["execution_state"] == "SUCCEEDED" and state["acceptance_state"] == "ACCEPTED") else "ACCEPTED")
        return {"eligible": eligible, "completion_state": completion_state, "auto_complete": auto_complete,
                "execution_state": state["execution_state"], "acceptance_state": state["acceptance_state"],
                "epoch": state["epoch"], "receipt_count": len(receipts), "review_count": review_count,
                "minimum_reviews": minimum_reviews, "final_review_required": final_required,
                "final_review_recorded": bool(final_receipts), "mutation_applied": False,
                "code": "OK" if eligible else "BLOCKED", "exit_code": exit_code_for("OK" if eligible else "BLOCKED", eligible=eligible)}

    def status_request(self, **kwargs: Any) -> dict[str, Any]:
        return self.transition(**kwargs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phase2-mutation")
    parser.add_argument("command", choices=("validate", "status", "completion-check", "readback"))
    parser.add_argument("root", type=Path)
    args = parser.parse_args(argv)
    service = MutationService(args.root)
    if args.command in {"validate", "readback"}:
        result = service.readback()
    else:
        result = service.completion_check() if args.command == "completion-check" else service.readback()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    return result_exit(result)


__all__ = ["MutationRejected", "MutationService", "error_result", "main"]
