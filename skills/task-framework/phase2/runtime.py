"""Phase 2 runtime skeleton, append-only events, and deterministic state replay.

The task contract, step briefs, and event log are canonical sources.  Markdown,
metadata, INDEX, and ``runtime/state.yaml`` are projections and are only written
from canonical data by this module.  This leaf intentionally contains no receipt
or guarded-service behavior.
"""
from __future__ import annotations

import copy
import base64
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .validator import canonicalize, content_digest, validate_document
from scope import is_canonical_task_path, iter_scoped_paths, read_volatile_paths
from symlink_policy import (
    QUESTION, check_operation, enforce, is_control_path, link_note, links_on_paths, note_write, summarize_paths,
)
try:  # Imported as ``schema`` when skills/task-framework is on sys.path.
    from schema.core import volatile_glob_matches
except ImportError:  # pragma: no cover - package-style imports.
    from ..schema.core import volatile_glob_matches


class RuntimeErrorBase(RuntimeError):
    """Base class for runtime integrity and concurrency failures."""


class RuntimeIntegrityError(RuntimeErrorBase):
    pass


class _SourceDriftError(RuntimeIntegrityError):
    def __init__(self, root: Path) -> None:
        self.root = root
        super().__init__("canonical source drift detected")


class _IndexRecoveryCapability:
    """Opaque capability used only by the guarded abandon transaction."""


_INDEX_RECOVERY_CAPABILITY = _IndexRecoveryCapability()
_INDEX_RECOVERY_REASON = "INDEX entries are stale"
_INDEX_DETAIL_LIMIT = 8


def _is_index_stale_reason(value: object) -> bool:
    """Whether a message, marker or journal error names the stale-INDEX reason.

    The reason may carry the differing paths after it (``INDEX entries are
    stale: ...``), so recovery authorization compares the prefix, never the
    exact text; a marker recorded by an older version carries the exact reason.
    """
    return isinstance(value, str) and value.startswith(_INDEX_RECOVERY_REASON)


def _index_stale_error(missing: list[str], extra: list[str], changed: list[str]) -> RuntimeIntegrityError:
    """The stale-INDEX failure with the first few differing paths of each kind.

    Three kinds: entries missing from the INDEX, entries the INDEX lists that
    the tree no longer has, and entries whose digest no longer matches.  The
    paths go into the message (so the operator sees which file a concurrent
    writer touched) and into the ``index_stale_details`` attribute (so the
    recovery marker can carry them in its ``details``).
    """

    def segment(name: str, items: list[str]) -> str | None:
        if not items:
            return None
        shown = ", ".join(items[:_INDEX_DETAIL_LIMIT])
        more = "" if len(items) <= _INDEX_DETAIL_LIMIT else f"; and {len(items) - _INDEX_DETAIL_LIMIT} more"
        return f"{name}: {shown}{more}"

    parts = [segment("missing from INDEX", missing),
             segment("in INDEX but not on the tree", extra),
             segment("digest mismatch", changed)]
    detail = "; ".join(part for part in parts if part)
    message = f"{_INDEX_RECOVERY_REASON}: {detail}" if detail else _INDEX_RECOVERY_REASON
    error = RuntimeIntegrityError(message)
    error.index_stale_details = {  # type: ignore[attr-defined]
        "missing_from_index": missing[:_INDEX_DETAIL_LIMIT],
        "in_index_not_on_tree": extra[:_INDEX_DETAIL_LIMIT],
        "digest_mismatch": changed[:_INDEX_DETAIL_LIMIT],
    }
    return error


def _contract_volatile_patterns(contract: Mapping[str, Any]) -> tuple[str, ...]:
    value = contract.get("volatile_paths") if isinstance(contract, Mapping) else None
    if not isinstance(value, list):
        return ()
    return tuple(pattern for pattern in value if isinstance(pattern, str) and pattern)


def _volatile_path_patterns(root: Path, contract: Mapping[str, Any]) -> tuple[str, ...]:
    """The task's effective volatile globs: the contract's list plus the runtime declaration.

    A task declares files that change on their own in
    ``runtime/volatile-paths.json`` (``scope.read_volatile_paths``).  The
    contract's own ``volatile_paths`` field is honoured too, but the contract is
    a canonical source pinned by ``runtime/state/source-manifest.json``, so only
    a list fixed at bootstrap can live there; the declaration below ``runtime/``
    is an ordinary INDEX-covered file whose change the guarded
    ``reindex-apply`` repairs.  A malformed declaration raises
    ``PathSecurityError``: the declaration removes files from the INDEX, so it
    refuses the traversal instead of being ignored.
    """
    return _contract_volatile_patterns(contract) + read_volatile_paths(root)


def _volatile_patterns_for_listing(root: Path) -> tuple[str, ...]:
    """Volatile globs for a plain file listing (the repair report and its root digest).

    A declared volatile file takes no part in a repair plan's root digest, so a
    writer that rewrites it between the plan and the apply cannot turn a guarded
    reindex-apply into a ``CAS_CONFLICT``.  An unreadable contract or declaration
    is not silently trusted here: the strict readback that follows every repair
    step reports it in full.
    """
    try:
        contract = _read_contract(root)
    except (OSError, RuntimeError, ValueError):
        contract = {}
    try:
        return _volatile_path_patterns(root, contract)
    except (OSError, RuntimeError, ValueError):
        return _contract_volatile_patterns(contract)


def _is_volatile_task_path(relative: str, patterns: Iterable[str]) -> bool:
    """Whether the declared volatile globs cover this task-relative path.

    A declared volatile file changes on its own (a heartbeat, a queue ledger)
    and leaves the INDEX exactly like the operation receipts do.
    """
    return any(volatile_glob_matches(pattern, relative) for pattern in patterns)


class MetadataIntegrityError(RuntimeIntegrityError):
    """Metadata projection is unreadable and must remain blocked."""


class MalformedEventError(RuntimeIntegrityError):
    pass


class DuplicateEventError(RuntimeIntegrityError):
    pass


class StaleEpochError(RuntimeIntegrityError):
    pass


class ResultConflictError(RuntimeIntegrityError):
    pass


class CASConflictError(RuntimeIntegrityError):
    pass


class ImmutableEventStoreError(RuntimeErrorBase):
    pass


_BINDING_FIELDS = ("parent_task_id", "parent_root_relpath", "parent_link_id",
                   "parent_epoch", "parent_revision", "depth")
_EVENT_TYPES = {
    "CREATED", "CHILD_CREATED", "REPARENTED", "CHILD_ATTACHED", "CHILD_DETACHED", "SUBTREE_RELOCATED", "DISPATCHED", "ACCEPTED", "EXECUTION_RECORDED", "REVIEW_RECORDED",
    "REVISION_REQUESTED", "FINAL_REVIEW_RECORDED", "BLOCKED", "REOPENED",
    "CONTINUED", "ABANDONED", "SUPERSEDED", "RECOVERY",
}
_EXECUTION_STATES = {"PENDING", "READY", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}
_ACCEPTANCE_STATES = {"PENDING", "IN_REVIEW", "ACCEPTED", "REJECTED", "BLOCKED"}
_LOCK_STATE = threading.local()
_SOURCE_MANIFEST = Path("runtime/state/source-manifest.json")
_PROJECTION_MANIFEST = Path("runtime/state/projection-manifest.json")
_MUTATION_JOURNAL = ".mutation-journal.json"
_CHILD_CREATE_JOURNAL = ".child-create-journal.json"
_RECOVERY = "needs_recovery.json"
_RECOVERY_HISTORY = ".mutation-recovery-history.jsonl"

# Recovery-history lines written by the 2026-12-08 writer.  When the receipt of
# a guarded apply collided with a same-named receipt, that writer preserved the
# prior receipt bytes under stage ``receipt-collision`` before refusing.  The
# current writer has no such stage, so without this table every strict readback
# of such a task is refused at its first history line and no guarded writer
# runs.  The table is closed like ``_LEGACY_REPAIR_OPERATIONS``: one stage,
# one exact receipt-path shape (repair-apply / reindex-apply, 20 hex digits).
# Every other check (schema, version, sequence, base64, raw and record digests,
# unknown keys) applies to these lines unchanged; any other stage or path is
# still refused.  Nothing is migrated and no history file is rewritten.
# The child-create resume preserves the interrupted create's journal under the
# same stages, so its exact path is allowed here too: without it the resumed
# task's first strict readback would refuse its own fresh history line.
_LEGACY_RECOVERY_HISTORY_STAGES: dict[str, str] = {
    "receipt-collision": r"^runtime/receipts/receipt-(repair-apply|reindex-apply)-[0-9a-f]{20}\.json$",
}
_RECOVERY_HISTORY_ALLOWED_PATHS = frozenset({_RECOVERY, _MUTATION_JOURNAL, _CHILD_CREATE_JOURNAL})
_RECOVERY_HISTORY_ALLOWED_STAGES = frozenset({"before-apply", "before-failure-marker", "before-failure-journal", "before-clear"})


def _recovery_history_stage_path_ok(stage: Any, relative: Any) -> bool:
    """Accept a current-writer stage with its two record paths, or one closed legacy pair."""
    if not isinstance(stage, str) or not isinstance(relative, str):
        return False
    if stage in _RECOVERY_HISTORY_ALLOWED_STAGES:
        return relative in _RECOVERY_HISTORY_ALLOWED_PATHS
    pattern = _LEGACY_RECOVERY_HISTORY_STAGES.get(stage)
    return pattern is not None and re.fullmatch(pattern, relative) is not None


def _recovery_history_readback(root: Path) -> dict[str, Any]:
    """Read and validate the append-only recovery history as guarded evidence."""
    path = root / _RECOVERY_HISTORY
    _guarded_path(path, root=root, allow_missing=True, require_regular=True)
    if not path.exists():
        return {"path": _RECOVERY_HISTORY, "exists": False, "digest": content_digest(b""), "entries": []}
    _guarded_path(path, root=root, allow_missing=False, require_regular=True)
    if not path.is_file():
        raise RuntimeIntegrityError(f"recovery history is not a regular file: {path}")
    _guarded_path(path, root=root, allow_missing=False, require_regular=True)
    raw = path.read_bytes()
    entries: list[dict[str, Any]] = []
    for number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            raise RuntimeIntegrityError(f"blank recovery history line {number}")
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeIntegrityError(f"invalid recovery history line {number}: {exc}") from exc
        if not isinstance(value, dict):
            raise RuntimeIntegrityError(f"recovery history line {number} is not an object")
        required = {"schema", "version", "sequence", "stage", "path", "raw_base64", "raw_digest"}
        optional = {"record", "record_digest"}
        if set(value) - required - optional or not required.issubset(value):
            raise RuntimeIntegrityError(f"recovery history line {number} has an invalid schema")
        if value["schema"] != "mutation-recovery-history" or value["version"] != "v1":
            raise RuntimeIntegrityError(f"recovery history line {number} has an invalid version")
        if value["sequence"] != number or not isinstance(value["sequence"], int) or isinstance(value["sequence"], bool):
            raise RuntimeIntegrityError(f"recovery history sequence is not contiguous at line {number}")
        if not _recovery_history_stage_path_ok(value["stage"], value["path"]):
            raise RuntimeIntegrityError(f"recovery history line {number} has an invalid stage/path")
        if not isinstance(value["raw_base64"], str) or not isinstance(value["raw_digest"], str):
            raise RuntimeIntegrityError(f"recovery history line {number} has invalid raw evidence")
        try:
            prior = base64.b64decode(value["raw_base64"], validate=True)
        except (ValueError, TypeError) as exc:
            raise RuntimeIntegrityError(f"recovery history line {number} has invalid base64 evidence") from exc
        if content_digest(prior) != value["raw_digest"]:
            raise RuntimeIntegrityError(f"recovery history raw digest mismatch at line {number}")
        try:
            parsed = json.loads(prior.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            if value.get("record") != parsed or value.get("record_digest") != content_digest(parsed):
                raise RuntimeIntegrityError(f"recovery history record mismatch at line {number}")
        elif "record" in value or "record_digest" in value:
            raise RuntimeIntegrityError(f"recovery history line {number} claims a non-JSON record")
        entries.append(copy.deepcopy(value))
    return {"path": _RECOVERY_HISTORY, "exists": True, "digest": content_digest(raw), "entries": entries}


# Pre-attempt-id repair receipts are accepted only for these guarded
# operations, each with its exact plan scope and receipt-id prefix.  The
# table is closed: an operation outside it has no legacy acceptance path.
_LEGACY_REPAIR_OPERATIONS: dict[str, tuple[str, str]] = {
    "repair-apply": ("task-root", "receipt-repair-apply-"),
    "reindex-apply": ("canonical-index", "receipt-reindex-apply-"),
}


def _legacy_repair_receipt_context(
    root: Path, history: Mapping[str, Any],
) -> dict[str, Any]:
    """Preserve complete source-bound recovery tuples for legacy replay."""
    context: dict[str, Any] = {
        "contexts": [],
        # A pre-attempt-id writer did not persist receipt_context.  Its
        # append-only history still records the exact guarded operation and
        # plan digest; retain that tuple as a narrow, read-only attestation.
        "legacy_plan_contexts": [],
    }

    def add_record(record: Any) -> None:
        if not isinstance(record, Mapping):
            return
        receipt_context = record.get("receipt_context")
        if not isinstance(receipt_context, Mapping):
            return
        required = {
            "source_digest", "attempt_id", "actor", "plan_digest",
            "canonical_snapshot_digest", "pre_receipt_snapshot_id",
            "write_set", "evidence",
        }
        if set(receipt_context) != required:
            return
        if (not isinstance(receipt_context["source_digest"], str)
                or not isinstance(receipt_context["attempt_id"], str)
                or not receipt_context["attempt_id"]
                or not isinstance(receipt_context["actor"], dict)
                or any(
                    not isinstance(receipt_context[field], str)
                    for field in (
                        "plan_digest", "canonical_snapshot_digest",
                        "pre_receipt_snapshot_id",
                    )
                )
                or not isinstance(receipt_context["write_set"], list)
                or not isinstance(receipt_context["evidence"], list)
                or any(not isinstance(action, Mapping)
                       for action in receipt_context["write_set"])):
            return
        context["contexts"].append(copy.deepcopy(dict(receipt_context)))

    for name in (_MUTATION_JOURNAL, _RECOVERY):
        path = root / name
        _guarded_path(path, root=root, allow_missing=True, require_regular=True)
        if path.is_file():
            try:
                add_record(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
    entries = history.get("entries", [])
    if not isinstance(entries, list):
        return context
    # Raw digests of every preserved before-apply journal/marker record with
    # the sequence that preserved it.  The writer records these immediately
    # before a guarded apply; the written-phase journal of a failed apply
    # chains to the pair that preceded it, at whatever sequence earlier
    # failures left them.
    prior_digests: dict[str, list[tuple[Any, str]]] = {}
    for entry in entries:
        if (isinstance(entry, Mapping) and entry.get("stage") == "before-apply"
                and isinstance(entry.get("path"), str)
                and isinstance(entry.get("raw_digest"), str)):
            prior_digests.setdefault(entry["path"], []).append(
                (entry.get("sequence"), entry["raw_digest"]))

    def chained_to(path: str, digest: Any, sequence: Any) -> bool:
        return isinstance(digest, str) and isinstance(sequence, int) and any(
            isinstance(seq, int) and seq < sequence and raw == digest
            for seq, raw in prior_digests.get(path, ()))

    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        record = entry.get("record")
        add_record(record)
        # Historical receipts from the pre-attempt-id writer can only be
        # attested by the append-only journal record.  Do not infer any
        # receipt fields from this record; retain only its exact operation,
        # root, phase, and plan binding for a later strict adapter check.
        # Two writer layouts are attested, both fail-closed:
        #   chained: a prior journal and marker existed, preserved as
        #            before-apply records, and the written-phase journal
        #            chains to their exact raw digests;
        #   fresh:   no prior journal or marker existed (both previous
        #            digests are null).
        if not (isinstance(record, Mapping)
                and record.get("schema") == "mutation-journal"
                and record.get("version") == "v1"
                and isinstance(record.get("operation"), str)
                and record.get("operation") in _LEGACY_REPAIR_OPERATIONS
                and record.get("phase") == "written"
                and record.get("root") == str(root)
                and isinstance(record.get("plan_digest"), str)
                and re.fullmatch(r"[0-9a-f]{64}", record["plan_digest"])
                and set(record) == {
                    "before_digest", "operation", "phase", "plan_digest",
                    "previous_journal_digest", "previous_recovery_digest",
                    "root", "schema", "version",
                }
                and entry.get("path") == _MUTATION_JOURNAL
                and entry.get("stage") == "before-failure-journal"):
            continue
        sequence = entry.get("sequence")
        chained = (
                chained_to(_MUTATION_JOURNAL, record.get("previous_journal_digest"), sequence)
                and chained_to(_RECOVERY, record.get("previous_recovery_digest"), sequence))
        fresh = (
                record.get("previous_journal_digest") is None
                and record.get("previous_recovery_digest") is None)
        if not (chained or fresh):
            continue
        context["legacy_plan_contexts"].append({
            "chain": "chained" if chained else "fresh",
            "operation": record["operation"], "phase": "written", "root": str(root),
            "plan_digest": record["plan_digest"],
            "before_digest": record["before_digest"],
            "previous_journal_digest": record["previous_journal_digest"],
            "previous_recovery_digest": record["previous_recovery_digest"],
        })
    return context


def _held_locks() -> dict[str, Any]:
    held = getattr(_LOCK_STATE, "held", None)
    if held is None:
        held = {}
        _LOCK_STATE.held = held
    return held


def _held_reads() -> set[str]:
    held = getattr(_LOCK_STATE, "reads", None)
    if held is None:
        held = set()
        _LOCK_STATE.reads = held
    return held


def _binding_snapshot(value: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value[key] for key in _BINDING_FIELDS if key in value}


PLACEMENT_EVENTS = frozenset({"REPARENTED", "CHILD_ATTACHED", "CHILD_DETACHED", "SUBTREE_RELOCATED"})


def active_edges(events):
    """Fold edges by identity, never by the historical directory name."""
    active = {}
    for event in events:
        kind = event["event_type"]
        if kind not in {"CHILD_CREATED", "CHILD_ATTACHED", "CHILD_DETACHED"}:
            continue
        payload = event["payload"]
        key = payload["child"]["task_id"]
        if kind == "CHILD_DETACHED":
            if key not in active or active[key]["payload"]["parent_link_id"] != payload["parent_link_id"]:
                raise RuntimeIntegrityError("detach does not match an active edge")
            del active[key]
        elif key in active:
            raise RuntimeIntegrityError("multiple active edges to the same child")
        else:
            active[key] = event
    return active


def _normalize_event(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize aliases and derive the complete source binding."""
    value = dict(raw)
    event_type = value.get("event_type")
    value["event_type"] = "ACCEPTED" if event_type == "ACCEPT" else event_type
    if event_type in PLACEMENT_EVENTS and "source_digest" not in value:
        raise MalformedEventError(f"{event_type} requires its recorded source_digest")
    expected = content_digest(_replay_identity(value))
    if "source_digest" in value and value["source_digest"] != expected:
        raise MalformedEventError("event source_digest does not match canonical event content")
    value.setdefault("source_digest", expected)
    return value


def _replay_identity(event: Mapping[str, Any]) -> dict[str, Any]:
    """Identity used for replay; timestamps are deliberately excluded."""
    payload = dict(event.get("payload") or {})
    return {
        "task_id": event.get("task_id"), "step_id": event.get("step_id"),
        "epoch": event.get("epoch"),
        "attempt_id": event.get("attempt_id", payload.get("attempt_id")),
        "event_type": event.get("event_type"), "actor": event.get("actor", {}),
        "identity": event.get("identity", event.get("actor", {})),
        "evidence": event.get("evidence", payload.get("evidence", [])),
        "payload": payload,
    }


def _path(value: str | Path) -> Path:
    return Path(value).expanduser()


class PathSecurityError(RuntimeIntegrityError):
    """A path contains a symlink or is not safely contained."""


_PATH_KEYS = frozenset({
    "path", "target_path", "read_path", "write_path", "artifact_path",
    "final_artifact_path", "read_paths", "write_paths",
})


def _lexical_absolute(value: str | Path) -> Path:
    """Make an absolute path without resolving any symlink or ``..`` entry."""
    path = _path(value)
    return path if path.is_absolute() else Path.cwd() / path


def _raw_components(path: Path) -> Iterator[Path]:
    current = Path(path.anchor)
    for component in path.parts[1:]:
        if component in {"", "."}:
            continue
        if component == "..":
            current = current.parent
            continue
        current = current / component
        yield current


def assert_safe_path(
    value: str | Path,
    *,
    root: str | Path | None = None,
    allow_missing: bool = True,
    require_regular: bool = False,
) -> Path:
    """Validate a raw path before containment or filesystem access.

    Every existing component is inspected with ``lstat`` semantics.  This is
    intentionally stricter than resolving and checking containment: a symlink
    leaf or parent is rejected even when it resolves back inside the task.
    """
    raw = _lexical_absolute(value)
    for component in _raw_components(raw):
        if component.is_symlink():
            raise PathSecurityError(f"symlink path component refused: {value}")
    if root is not None:
        root_raw = _lexical_absolute(root)
        for component in _raw_components(root_raw):
            if component.is_symlink():
                raise PathSecurityError(f"symlink path component refused: {root}")
        try:
            raw.resolve(strict=False).relative_to(root_raw.resolve(strict=False))
        except ValueError as exc:
            raise PathSecurityError(f"path escapes task root: {value}") from exc
    try:
        mode = os.lstat(raw).st_mode
    except FileNotFoundError:
        if not allow_missing:
            raise PathSecurityError(f"path does not exist: {value}")
        return raw
    if stat.S_ISLNK(mode):
        raise PathSecurityError(f"symlink path refused: {value}")
    if require_regular and not stat.S_ISREG(mode):
        raise PathSecurityError(f"path must be a regular file: {value}")
    return raw


def _guarded_path(
    value: str | Path,
    *,
    root: str | Path | None = None,
    allow_missing: bool = True,
    require_regular: bool = False,
) -> Path:
    """Reject a symlink before any consumer performs filesystem metadata I/O.

    The explicit leaf check documents the ordering required by canonical
    readers. ``assert_safe_path`` then applies the same lstat-style check to
    every parent component and enforces containment without resolving an
    untrusted alias first.
    """
    path = _path(value)
    if path.is_symlink():
        raise PathSecurityError(f"symlink path refused: {value}")
    return assert_safe_path(
        path, root=root, allow_missing=allow_missing, require_regular=require_regular
    )


def _assert_task_root(root: Path) -> None:
    """Refuse a symlinked or non-directory task root; never scan the tree.

    A symlink elsewhere in the task is not a reason to refuse a lock.  Writes
    are guarded per target (``assert_safe_path`` before ``_atomic_write``) and
    reads only report links, so the whole-tree check lives only in the explicit
    ``symlink-check`` command (``symlink_policy.audit_task``), never in a lock.
    """
    root = assert_safe_path(root, allow_missing=True)
    _guarded_path(root, allow_missing=True)
    if not root.exists():
        return
    _guarded_path(root, allow_missing=False)
    if not root.is_dir():
        raise PathSecurityError(f"task root must be a directory: {root}")


def _is_scoped_regular_file(path: Path, root: Path) -> bool:
    """Check a traversed file only after the consumer-local path guard."""
    if path.is_symlink():
        return False
    _guarded_path(path, root=root, allow_missing=False)
    return path.is_file()


def _path_has_link(candidate: str | Path, root: Path) -> bool:
    """Return whether any component of *candidate* below *root* is a symlink."""
    candidate = Path(candidate)
    try:
        relative = _lexical_absolute(candidate).relative_to(_lexical_absolute(root))
    except ValueError:
        return False
    current = _lexical_absolute(root)
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _iter_raw_paths(value: Any) -> Iterator[str | Path]:
    """Yield every path-bearing value of an event or a receipt (the keys ``_validate_raw_paths`` judges)."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            # Runtime/model provenance may name external configuration or a
            # resolver executable. Those are evidence metadata, not task write
            # targets, and must not be interpreted as scoped task paths.
            if key == "provenance":
                continue
            if isinstance(key, str) and isinstance(item, (str, Path)) and (
                key in _PATH_KEYS or key.endswith("_path")
            ):
                yield item
            elif isinstance(key, str) and key in {"read_paths", "write_paths"} and isinstance(item, list):
                for entry in item:
                    if isinstance(entry, (str, Path)):
                        yield entry
            yield from _iter_raw_paths(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_raw_paths(item)


def _raw_path_candidate(raw: str | Path, root: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else root / path


def _validate_raw_paths(value: Any, root: Path, *, allow_links: bool = False) -> None:
    """Validate path-bearing event/receipt/artifact values against *root*.

    ``allow_links`` is for replay and readback: a path that runs through a
    link is not refused there; the readback records the link instead
    (``_linked_raw_paths``, reported under ``symlinks`` with the question).
    A write keeps refusing it.
    """
    for raw in _iter_raw_paths(value):
        candidate = _raw_path_candidate(raw, root)
        if not (allow_links and _path_has_link(candidate, root)):
            assert_safe_path(candidate, root=root, allow_missing=True)


def _linked_raw_paths(value: Any, root: Path) -> list[Path]:
    """Return the path-bearing values of *value* that run through a link below *root*.

    Replay and readback allow them and only record them: the target behind the
    link is not read and no digest of it is compared; the readback names the
    links under ``symlinks`` with a note and the question.
    """
    found: list[Path] = []
    for raw in _iter_raw_paths(value):
        candidate = _raw_path_candidate(raw, root)
        if _path_has_link(candidate, root):
            found.append(candidate)
    return found


def _lock_path(root: Path) -> Path:
    # Canonical and compatibility writers use one lease. Nested tasks share
    # their top-level task-root scope instead of creating a second lease.
    scope = root
    while scope.parent.name == "subtasks":
        scope = scope.parent.parent
    return _collection_lock_path(scope.parent)


def _collection_lock_path(collection: Path) -> Path:
    return collection / ".task-framework-runtime.lock"


def _assert_regular_lock(path: Path) -> None:
    try:
        assert_safe_path(path, allow_missing=True, require_regular=True)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    _guarded_path(path, allow_missing=True, require_regular=True)
    if path.exists():
        _guarded_path(path, allow_missing=False, require_regular=True)
        if path.stat().st_nlink != 1:
            raise RuntimeIntegrityError(f"writer lock must be a regular unlinked file: {path}")


@contextmanager
def file_lock(root: str | Path) -> Iterator[None]:
    """Acquire the runtime's process-safe exclusive lock."""
    requested = _path(root)
    assert_safe_path(requested, allow_missing=True)
    root_path = requested
    _assert_task_root(root_path if not root_path.is_file() else root_path.parent)
    if root_path.suffix == ".jsonl" or root_path.is_file():
        root_path = root_path.parent
    root_path.parent.mkdir(parents=True, exist_ok=True)
    with _collection_write_lock(_lock_path(root_path).parent):
        from .placement_journal import fence
        fence(_lock_path(root_path).parent, root_path)
        yield


@contextmanager
def _collection_write_lock(collection: Path) -> Iterator[None]:
    """Share the existing task lease even when a destination task does not exist."""
    lock = _collection_lock_path(collection)
    _assert_regular_lock(lock)
    held = _held_locks()
    key = str(lock)
    if key in held:
        yield
        return
    if key in _held_reads():
        raise RuntimeIntegrityError("cannot upgrade a shared task lease to a writer")
    with lock.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        held[key] = handle
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            held.pop(key, None)


@contextmanager
def file_read_lock(root: str | Path) -> Iterator[None]:
    """Acquire a shared read lease; Q-mode must not take the writer lock."""
    requested = _path(root)
    assert_safe_path(requested, allow_missing=True)
    root_path = requested
    _assert_task_root(root_path if not root_path.is_file() else root_path.parent)
    if root_path.suffix == ".jsonl" or root_path.is_file():
        root_path = root_path.parent
    lock = _lock_path(root_path)
    if not lock.exists():
        yield
        return
    held = _held_locks()
    key = str(lock)
    reads = _held_reads()
    if key in held or key in reads:
        yield
        return
    _assert_regular_lock(lock)
    with lock.open("r", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        reads.add(key)
        try:
            yield
        finally:
            reads.discard(key)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _fd_landing(fd: int) -> str | None:
    """Return where an open descriptor really lands (Linux ``/proc``), or None when unknown."""
    try:
        return os.path.realpath(f"/proc/self/fd/{fd}")
    except OSError:
        return None


def _lands_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _absolute_under(path: str | Path, root: Path) -> Path:
    """Make *path* absolute below *root* before it is judged or written.

    A relative path with ``root`` means the same path whatever the working
    directory is: judged and written below the task, never below the cwd.
    """
    root_path = Path(root).expanduser()
    target = Path(path).expanduser()
    return target if target.is_absolute() else root_path / target


def _write_judged(path: Path, text: str, root: Path) -> list[dict[str, Any]]:
    """Write a non-control target under *root* after the per-operation decision.

    The decision names the landing.  The write is then anchored to that
    directory instead of to the path: the directory is opened first and its
    descriptor must land inside the task before anything is created; the final
    component is opened with ``O_NOFOLLOW`` relative to that descriptor; and
    the descriptor of what was opened is checked again before a byte is
    written.  A symlink leaf that resolves inside the task is followed: the
    target file is rewritten in place (same inode) and the link stays.  The
    path arrives absolute below the task (``_atomic_write`` makes it so
    before judging it), so a relative leaf link is seen as a link whatever
    the working directory is.
    """
    decision = check_operation("write", root, [path])
    enforce(decision)
    entry = decision["paths"][0]
    links = list(decision["links"])
    root_resolved = Path(root).expanduser().resolve(strict=False)
    landing = Path(entry["resolved"])
    if not _lands_under(landing, root_resolved):
        raise PathSecurityError(f"path escapes task root: {path}")
    if landing.exists() and not landing.is_file():
        raise PathSecurityError(f"path must be a regular file: {path}")
    landing.parent.mkdir(parents=True, exist_ok=True)
    through_leaf_link = path.is_symlink()
    dir_fd = os.open(landing.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        real_dir = _fd_landing(dir_fd)
        if real_dir is None or not _lands_under(Path(real_dir), root_resolved):
            raise PathSecurityError(f"write directory escapes task root after open: {path}")
        if through_leaf_link:
            flags = os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW
            fd = os.open(landing.name, flags, dir_fd=dir_fd)
            try:
                real_file = _fd_landing(fd)
                if real_file is None or Path(real_file) != landing:
                    raise PathSecurityError(f"write target moved after open: {path}")
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    fd = -1
                    _write_all(handle, text)
            finally:
                if fd >= 0:
                    os.close(fd)
        else:
            temporary = f".{landing.name}.{uuid.uuid4().hex}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd)
            try:
                real_file = _fd_landing(fd)
                if real_file is None or not _lands_under(Path(real_file), root_resolved):
                    raise PathSecurityError(f"write target escapes task root after open: {path}")
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    fd = -1
                    _write_all(handle, text)
            except BaseException:
                if fd >= 0:
                    os.close(fd)
                try:
                    os.unlink(temporary, dir_fd=dir_fd)
                except FileNotFoundError:
                    pass
                raise
            os.replace(temporary, landing.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    if links:
        note_write(links)
    return links


def _write_all(handle: Any, text: str) -> None:
    handle.write(text)
    handle.flush()
    os.fsync(handle.fileno())


def _atomic_write(path: Path, text: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    """Write *text* after the per-operation write decision.

    Without *root*, or for a control file (contract, INDEX, state, events,
    receipts, projections, judged on the lexical path and again on the path
    with its links resolved), the per-path guard applies: any symlink component
    is refused, even one that resolves back inside the task.  With *root* and
    a non-control target the write is judged per operation: a target that
    lands inside the task through in-task links is written and the links it
    crossed are returned and recorded for the operation result; a symlink leaf
    resolving inside the task is followed (target rewritten in place, link
    kept); a target that resolves outside the task or crosses a dangling link
    is refused before anything is written, naming the path, every link of the
    chain, and the landing.  With *root* a relative path is made absolute
    below the task first, so the control-file judgment and the write see the
    same path whatever the working directory is.  See ``_write_judged`` for
    how the write itself is anchored to the verified directory.
    """
    if root is not None:
        path = _absolute_under(path, root)
    if root is None or is_control_path(path, root):
        assert_safe_path(path, allow_missing=True, require_regular=True)
    else:
        return _write_judged(Path(path), text, Path(root))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            _write_all(handle, text)
        os.replace(name, path)
    except BaseException:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
        raise
    return []


def _json_scalar(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _yaml_dump(value: Mapping[str, Any], indent: int = 0) -> str:
    """Emit the small deterministic YAML subset accepted by the Phase 1 parser."""
    lines: list[str] = []
    pad = " " * indent
    for key, item in value.items():
        if isinstance(item, dict) and item:
            lines.append(f"{pad}{key}:")
            lines.extend(_yaml_dump(item, indent + 2).splitlines())
        else:
            lines.append(f"{pad}{key}: {_json_scalar(item)}")
    return "\n".join(lines) + "\n"


def _read_contract(root: Path) -> dict[str, Any]:
    path = root / "task-contract.yaml"
    try:
        assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    try:
        return validate_document("task-contract", path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeIntegrityError(f"invalid canonical contract: {exc}") from exc


def _state_document(state: Mapping[str, Any]) -> dict[str, Any]:
    value = dict(state)
    value.setdefault("schema", "runtime-state")
    value.setdefault("version", "v1")
    value.setdefault("blockers", [])
    value.setdefault("open_todos", [])
    return validate_document("runtime-state", value)


def _initial_state(task_id: str, epoch: int = 0, step_id: str | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema": "runtime-state", "version": "v1", "task_id": task_id,
        "epoch": epoch, "execution_state": "PENDING", "acceptance_state": "PENDING",
        "revision": 0, "blockers": [], "open_todos": [],
    }
    if step_id is not None:
        value["step_id"] = step_id
    return value


def _source_manifest_value(root: Path) -> dict[str, Any]:
    contract = root / "task-contract.yaml"
    assert_safe_path(contract, root=root, allow_missing=False, require_regular=True)
    contract_value = _read_contract(root)
    _guarded_path(contract, root=root, allow_missing=False, require_regular=True)
    sources: dict[str, str] = {"task-contract.yaml": content_digest(contract.read_bytes())}
    for step_id in contract_value.get("steps", []):
        path = root / "runtime" / "steps" / step_id / "BRIEF.yaml"
        try:
            assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
        except PathSecurityError as exc:
            raise RuntimeIntegrityError(str(exc)) from exc
        _guarded_path(path, root=root, allow_missing=False, require_regular=True)
        sources[f"runtime/steps/{step_id}/BRIEF.yaml"] = content_digest(path.read_bytes())
    return {"schema": "source-manifest", "version": "v1", "task_id": contract_value["task_id"], "sources": sources}


def _write_source_manifest(root: Path) -> dict[str, Any]:
    value = _source_manifest_value(root)
    value["manifest_digest"] = content_digest(value)
    _atomic_write(root / _SOURCE_MANIFEST, canonicalize(value) + "\n")
    return value


def _read_source_manifest(root: Path, contract: Mapping[str, Any]) -> dict[str, Any]:
    path = root / _SOURCE_MANIFEST
    assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
    try:
        _guarded_path(path, root=root, allow_missing=False, require_regular=True)
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeIntegrityError(f"invalid canonical source manifest: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema") != "source-manifest" or value.get("version") != "v1":
        raise RuntimeIntegrityError("invalid canonical source manifest schema")
    digest = value.get("manifest_digest")
    candidate = dict(value)
    candidate.pop("manifest_digest", None)
    if not isinstance(digest, str) or content_digest(candidate) != digest:
        raise RuntimeIntegrityError("canonical source manifest digest mismatch")
    expected = _source_manifest_value(root)
    if value.get("task_id") != contract.get("task_id") or value.get("sources") != expected["sources"]:
        raise _SourceDriftError(root)
    return value


def _projection_paths(root: Path, contract: Mapping[str, Any]) -> tuple[str, ...]:
    paths = ["TASK.md", "metadata", "runtime/state.yaml", "runtime/INDEX.md"]
    legacy = _guarded_path(root / ".hermes-task.json", root=root, allow_missing=True, require_regular=True)
    if legacy.is_file():
        paths.append(".hermes-task.json")
    for step_id in contract.get("steps", []):
        for name in ("TODO.md", "LOG.md", "MEMORY.md"):
            paths.append(f"runtime/steps/{step_id}/{name}")
    for name in paths:
        _guarded_path(root / name, root=root, allow_missing=True, require_regular=True)
    return tuple(paths)


def _projection_source_digest(root: Path, contract: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> str:
    """Digest canonical contract/reducer state, never projection bytes."""
    if state is None:
        state_path = root / "runtime" / "state.yaml"
        _guarded_path(state_path, root=root, allow_missing=False, require_regular=True)
        _guarded_path(state_path, root=root, allow_missing=False, require_regular=True)
        state = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
    return content_digest({"contract": dict(contract), "state": dict(state)})


def _write_projection_manifest(root: Path, contract: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    value = _projection_manifest_value(root, contract, state)
    _atomic_write(root / _PROJECTION_MANIFEST, canonicalize(value) + "\n")
    return value


def _projection_manifest_value(root: Path, contract: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the reducer-owned manifest without writing it."""
    files = _projection_paths(root, contract)
    def digest_projection(name: str) -> str:
        path = _guarded_path(root / name, root=root, allow_missing=False, require_regular=True)
        return content_digest(path.read_bytes())

    value = {"schema": "projection-manifest", "version": "v1", "owner": "runtime-reducer",
             "reversible": False, "task_id": contract["task_id"],
             "source_digest": _projection_source_digest(root, contract, state),
             "files": {name: digest_projection(name) for name in files
                       if _guarded_path(root / name, root=root, allow_missing=True, require_regular=True).is_file()}}
    value["manifest_digest"] = content_digest(value)
    return value


def _read_projection_manifest(root: Path, contract: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> dict[str, Any]:
    path = root / _PROJECTION_MANIFEST
    assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
    try:
        _guarded_path(path, root=root, allow_missing=False, require_regular=True)
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeIntegrityError(f"invalid projection manifest: {exc}") from exc
    if value.get("schema") != "projection-manifest" or value.get("version") != "v1" or value.get("owner") != "runtime-reducer" or value.get("reversible") is not False:
        raise RuntimeIntegrityError("projection manifest is not explicit and non-reversible")
    if value.get("source_digest") != _projection_source_digest(root, contract, state):
        raise RuntimeIntegrityError("projection manifest is not bound to canonical replay")
    candidate = dict(value)
    manifest_digest = candidate.pop("manifest_digest", None)
    if not isinstance(manifest_digest, str) or content_digest(candidate) != manifest_digest:
        raise RuntimeIntegrityError("projection manifest digest mismatch")
    expected_paths = _projection_paths(root, contract)
    files = value.get("files")
    expected_files = {
        name: content_digest(_guarded_path(root / name, root=root, allow_missing=False, require_regular=True).read_bytes())
        for name in expected_paths
        if _guarded_path(root / name, root=root, allow_missing=True, require_regular=True).is_file()
    }
    if value.get("task_id") != contract.get("task_id") or files != expected_files:
        raise RuntimeIntegrityError("projection manifest drift detected")
    return value


def _event_result_id(event: Mapping[str, Any]) -> str | None:
    payload = event.get("payload")
    if isinstance(payload, Mapping):
        value = payload.get("result_id")
        return value if isinstance(value, str) and value else None
    return None


def _event_digest(event: Mapping[str, Any]) -> str:
    # ``occurred_at`` is transport metadata, not replay content.  Retries
    # rebuild events with a fresh timestamp; idempotency is still strict over
    # the complete canonical payload, identity, and evidence binding.
    return content_digest({"event_id": event.get("event_id"), "canonical": _replay_identity(event)})


def _event_epoch_check(events: list[dict[str, Any]], event: Mapping[str, Any], initial_epoch: int = 0,
                       initial: Mapping[str, Any] | None = None) -> None:
    if not events:
        if event["event_type"] != "CREATED" or event["epoch"] != initial_epoch:
            raise StaleEpochError(f"the first runtime event must be CREATED at epoch {initial_epoch}")
        return
    current = reduce_events(events, initial=initial)["epoch"] if initial is not None else reduce_events(events)["epoch"]
    event_epoch = event["epoch"]
    if event["event_type"] in {"REOPENED", "CONTINUED"}:
        if event_epoch != current + 1:
            raise StaleEpochError(f"{event['event_type']} must advance epoch from {current} to {current + 1}")
    elif event_epoch != current:
        raise StaleEpochError(f"event epoch {event_epoch} does not match current epoch {current}")


class StateReducer:
    """Pure reducer deriving durable execution and acceptance state from events."""

    def __init__(self, initial: Mapping[str, Any] | None = None) -> None:
        self._state = copy.deepcopy(dict(initial)) if initial is not None else None
        # Binding history is not a lifecycle projection. An initial state alone
        # cannot establish a predecessor, even for a top-level task.
        self._binding: dict[str, Any] | None = None

    @property
    def state(self) -> dict[str, Any]:
        if self._state is None:
            raise RuntimeIntegrityError("cannot read an empty reduction")
        return copy.deepcopy(self._state)

    def apply(self, event: Mapping[str, Any]) -> dict[str, Any]:
        value = validate_document("runtime-event", _normalize_event(event))
        if value["event_type"] not in _EVENT_TYPES:
            raise RuntimeIntegrityError(f"unsupported event type: {value['event_type']}")
        if self._state is None:
            if value["event_type"] != "CREATED" or value["epoch"] != 0:
                raise StaleEpochError("the first runtime event must be CREATED at epoch 0")
            self._state = _initial_state(value["task_id"], 0, value.get("step_id"))
        if self._state["task_id"] != value["task_id"]:
            raise RuntimeIntegrityError("event task_id differs from reducer task_id")
        current_epoch = int(self._state["epoch"])
        kind = value["event_type"]
        if kind in {"REOPENED", "CONTINUED"}:
            if value["epoch"] != current_epoch + 1:
                raise StaleEpochError("REOPENED must advance exactly one epoch")
        elif value["epoch"] != current_epoch:
            raise StaleEpochError(f"event epoch {value['epoch']} does not match {current_epoch}")

        payload = value.get("payload") or {}
        if not isinstance(payload, dict):
            raise RuntimeIntegrityError("event payload must be an object")
        state = self._state
        if value.get("step_id") is not None:
            state["step_id"] = value["step_id"]
        if kind == "CREATED":
            if int(state.get("revision", 0)) > 0:
                raise DuplicateEventError("CREATED may only be recorded once")
            state["execution_state"] = payload.get("execution_state", "PENDING")
            state["acceptance_state"] = payload.get("acceptance_state", "PENDING")
            self._binding = _binding_snapshot(payload)
        elif kind in {"REPARENTED", "SUBTREE_RELOCATED"}:
            if self._binding is None or canonicalize(payload["old_binding"]) != canonicalize(self._binding):
                raise RuntimeIntegrityError("REPARENTED old binding differs from event history")
            self._binding = dict(payload["new_binding"])
        elif kind in {"CHILD_ATTACHED", "CHILD_DETACHED"}:
            if payload["parent"]["revision_before"] != state["revision"]:
                raise CASConflictError("parent edge revision changed")
        elif kind == "CHILD_CREATED":
            parent = payload.get("parent")
            child = payload.get("child")
            if not isinstance(parent, Mapping) or not isinstance(child, Mapping):
                raise RuntimeIntegrityError("CHILD_CREATED is missing parent/child binding")
            if parent.get("task_id") != state["task_id"] or parent.get("epoch") != current_epoch:
                raise RuntimeIntegrityError("CHILD_CREATED parent binding does not match reducer state")
            if parent.get("revision_before") != int(state.get("revision", 0)):
                raise CASConflictError("CHILD_CREATED revision precondition does not match reducer state")
            if parent.get("revision_after") != parent["revision_before"] + 1:
                raise RuntimeIntegrityError("CHILD_CREATED revision must advance exactly once")
            for key in ("task_id", "root_relpath", "epoch", "depth", "contract_digest",
                        "created_event_digest", "created_event_source_digest"):
                if child.get(key) in (None, ""):
                    raise RuntimeIntegrityError(f"CHILD_CREATED child binding is missing {key}")
        elif kind == "DISPATCHED":
            if state["execution_state"] not in {"PENDING", "READY"}:
                raise RuntimeIntegrityError("DISPATCHED requires execution_state=PENDING or READY")
            state["execution_state"] = "RUNNING"
            if payload.get("dispatch_id"):
                state["dispatch_id"] = payload["dispatch_id"]
            if payload.get("attempt_id"):
                state["attempt_id"] = payload["attempt_id"]
            if payload.get("attempt"):
                state["attempt"] = copy.deepcopy(payload["attempt"])
        elif kind == "EXECUTION_RECORDED":
            status = payload.get("execution_state", payload.get("status", "SUCCEEDED"))
            if status == "OK":
                status = "SUCCEEDED"
            if status not in _EXECUTION_STATES:
                raise RuntimeIntegrityError(f"invalid execution status: {status!r}")
            state["execution_state"] = status
            if payload.get("attempt_id"):
                state["attempt_id"] = payload["attempt_id"]
            if status == "BLOCKED":
                state["acceptance_state"] = "BLOCKED"
        elif kind == "REVIEW_RECORDED":
            decision = payload.get("acceptance_state", payload.get("decision", payload.get("status")))
            if decision == "ACCEPT":
                decision = "ACCEPTED"
            if decision == "ACCEPTED" and state["execution_state"] != "SUCCEEDED":
                raise RuntimeIntegrityError("ACCEPTED review requires execution_state=SUCCEEDED")
            if decision == "REWORK_REQUIRED":
                # This is deliberately a review event semantic, not a durable enum.
                state["execution_state"] = "READY"
                state["acceptance_state"] = "PENDING"
                if payload.get("next_attempt_id"):
                    state["attempt_id"] = payload["next_attempt_id"]
                    state["attempt"] = {
                        "attempt_id": payload["next_attempt_id"],
                        "task_id": state["task_id"], "epoch": state["epoch"],
                        "step_id": payload.get("step_id"),
                        "source_attempt_id": payload.get("attempt_id"),
                        "brief_sha": payload.get("brief_sha"),
                        "source_artifact_digest": payload.get("source_artifact_digest"),
                        "reviewer_identity": copy.deepcopy(payload.get("reviewer_identity")),
                        "revision": payload.get("revision", int(state.get("revision", 0)) + 1),
                    }
                    state["revision"] = payload.get("revision", int(state.get("revision", 0)) + 1)
            elif decision in {"ACCEPTED", "REJECTED", "BLOCKED", "PENDING", "IN_REVIEW"}:
                state["acceptance_state"] = decision
            elif decision is not None:
                raise RuntimeIntegrityError(f"invalid review decision: {decision!r}")
        elif kind == "REVISION_REQUESTED":
            required = ("task_id", "step_id", "epoch", "attempt_id", "brief_sha",
                        "source_artifact_digest", "review_identity")
            if any(payload.get(key) in (None, "") for key in required if key != "task_id"):
                raise RuntimeIntegrityError("REVISION_REQUESTED is missing its immutable binding")
            if payload.get("task_id") not in (None, state["task_id"]):
                raise RuntimeIntegrityError("revision task_id does not match reducer task")
            state["execution_state"] = "READY"
            state["acceptance_state"] = "PENDING"
            state["attempt_id"] = payload["attempt_id"]
        elif kind == "FINAL_REVIEW_RECORDED":
            if any(payload.get(key) in (None, "") for key in ("final_artifact_digest", "final_artifact_path", "final_artifact_readback_digest", "scope", "review_receipt_id", "reviewer_identity")):
                raise RuntimeIntegrityError("FINAL_REVIEW_RECORDED is missing artifact/scope/receipt/identity binding")
            if payload.get("final_artifact_digest") != payload.get("final_artifact_readback_digest"):
                raise RuntimeIntegrityError("FINAL_REVIEW_RECORDED artifact readback digest mismatch")
            decision = payload.get("decision", "ACCEPTED")
            if decision == "ACCEPTED" and state["execution_state"] != "SUCCEEDED":
                raise RuntimeIntegrityError("final acceptance requires SUCCEEDED execution")
            state["acceptance_state"] = decision
        elif kind == "ACCEPTED":
            if state["execution_state"] != "SUCCEEDED":
                raise RuntimeIntegrityError("ACCEPTED requires execution_state=SUCCEEDED")
            state["acceptance_state"] = "ACCEPTED"
        elif kind == "BLOCKED":
            state["execution_state"] = "BLOCKED"
            state["acceptance_state"] = payload.get("acceptance_state", "BLOCKED")
            if state["acceptance_state"] not in _ACCEPTANCE_STATES:
                raise RuntimeIntegrityError("invalid blocked acceptance state")
        elif kind in {"REOPENED", "CONTINUED"}:
            if state["execution_state"] not in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}:
                raise RuntimeIntegrityError(f"{kind} requires a terminal execution state")
            if payload.get("continues_from") != state["task_id"]:
                raise RuntimeIntegrityError(f"{kind} requires continues_from to bind the current task")
            state["epoch"] = value["epoch"]
            state.pop("attempt_id", None)
            state.pop("attempt", None)
            state.pop("dispatch_id", None)
            state["execution_state"] = "READY"
            state["acceptance_state"] = "PENDING"
            state["blockers"] = []
        elif kind == "RECOVERY":
            state["execution_state"] = "BLOCKED"
            state["acceptance_state"] = "BLOCKED"
        elif kind in {"ABANDONED", "SUPERSEDED"}:
            if kind == "ABANDONED" and state["execution_state"] in {"SUCCEEDED", "CANCELLED"}:
                raise RuntimeIntegrityError("ABANDONED cannot close a succeeded or already cancelled task")
            if kind == "SUPERSEDED":
                if state["execution_state"] not in {"FAILED", "BLOCKED", "CANCELLED"}:
                    raise RuntimeIntegrityError("SUPERSEDED requires FAILED, BLOCKED, or CANCELLED")
                if payload.get("supersedes") != state["task_id"]:
                    raise RuntimeIntegrityError("SUPERSEDED requires supersedes to bind the current task")
                if any(payload.get(key) in (None, "") for key in ("successor_task_id", "successor_root", "source_artifact_digest")):
                    raise RuntimeIntegrityError("SUPERSEDED requires successor binding")
            state["execution_state"] = "CANCELLED"
            state["acceptance_state"] = "BLOCKED"
        if "blockers" in payload:
            state["blockers"] = list(payload["blockers"])
        if "open_todos" in payload:
            state["open_todos"] = list(payload["open_todos"])
        if value.get("actor"):
            state["identity"] = copy.deepcopy(value["actor"])
        state["revision"] = int(state.get("revision", 0)) + 1
        _state_document(state)
        return self.state

    def reduce(self, events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        """Apply a sequence using this reducer instance and return its state."""
        seen: set[str] = set()
        for raw in events:
            event = validate_document("runtime-event", _normalize_event(raw))
            if event["event_id"] in seen:
                raise DuplicateEventError(f"duplicate event_id: {event['event_id']}")
            seen.add(event["event_id"])
            self.apply(event)
        return self.state


def reduce_events(events: Iterable[Mapping[str, Any]], initial: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Apply events in log order and return a detached durable state snapshot."""
    reducer = StateReducer(initial)
    seen: set[str] = set()
    count = 0
    for raw in events:
        event = validate_document("runtime-event", _normalize_event(raw))
        if event["event_id"] in seen:
            raise DuplicateEventError(f"duplicate event_id: {event['event_id']}")
        seen.add(event["event_id"])
        reducer.apply(event)
        count += 1
    if count == 0:
        if initial is None:
            raise RuntimeIntegrityError("cannot reduce an empty event stream")
        return _state_document(initial)
    return reducer.state


def replay_events(source: EventStore | str | Path | Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Read and validate events deterministically without mutating the source."""
    if isinstance(source, EventStore):
        return source.read_events()
    if isinstance(source, (str, Path)):
        return EventStore(source).read_events()
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in source:
        try:
            event = validate_document("runtime-event", _normalize_event(raw))
        except Exception as exc:
            raise MalformedEventError(str(exc)) from exc
        if event["event_id"] in seen:
            raise DuplicateEventError(f"duplicate event_id: {event['event_id']}")
        seen.add(event["event_id"])
        result.append(copy.deepcopy(event))
    return result


class EventStore:
    """Append-only JSONL event store with epoch and result-idempotency guards."""

    def __init__(self, root: str | Path) -> None:
        path = _path(root)
        assert_safe_path(path, allow_missing=True)
        if path.suffix == ".jsonl":
            self.path = path
            self.root = path.parent.parent.parent
        else:
            self.root = path
            self.path = path / "runtime" / "state" / "events.jsonl"

    def _read_events_unlocked(self) -> list[dict[str, Any]]:
        _guarded_path(self.path, root=self.root, allow_missing=True, require_regular=True)
        if not self.path.exists():
            return []
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        _guarded_path(self.path, root=self.root, allow_missing=False, require_regular=True)
        with self.path.open("r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, 1):
                if not line.strip():
                    raise MalformedEventError(f"blank event line at {number}")
                try:
                    event = validate_document("runtime-event", line)
                    # Replay is a read: a path that runs through a link is
                    # recorded by the readback, not refused here.
                    _validate_raw_paths(event, self.root, allow_links=True)
                except Exception as exc:
                    raise MalformedEventError(f"invalid event line {number}: {exc}") from exc
                if event["event_id"] in seen:
                    raise DuplicateEventError(f"duplicate event_id at line {number}: {event['event_id']}")
                seen.add(event["event_id"])
                result.append(event)
        return result

    def read_events(self) -> list[dict[str, Any]]:
        with file_read_lock(self.root):
            return copy.deepcopy(self._read_events_unlocked())

    replay = read_events

    def append(self, event: Mapping[str, Any] | None = None, *, result_id: str | None = None,
               expected_revision: int | None = None, **fields: Any) -> dict[str, Any]:
        if "allow_stale_index" in fields:
            raise RuntimeIntegrityError(
                "allow_stale_index is not a public EventStore capability"
            )
        return self._append_internal(
            event, result_id=result_id, expected_revision=expected_revision,
            check_index=True, **fields,
        )

    def _append_with_capability(self, event: Mapping[str, Any] | None = None, *,
                                capability: object, result_id: str | None = None,
                                expected_revision: int | None = None,
                                **fields: Any) -> dict[str, Any]:
        """Append through the private, marker-authorized abandon capability."""
        if capability is not _INDEX_RECOVERY_CAPABILITY:
            raise RuntimeIntegrityError("invalid stale INDEX recovery capability")
        return self._append_internal(
            event, result_id=result_id, expected_revision=expected_revision,
            check_index=False, **fields,
        )

    def _append_internal(self, event: Mapping[str, Any] | None = None, *,
                         result_id: str | None = None,
                         expected_revision: int | None = None,
                         check_index: bool = True, **fields: Any) -> dict[str, Any]:
        candidate = dict(event or {})
        candidate.update(fields)
        if result_id is not None:
            payload = dict(candidate.get("payload") or {})
            payload["result_id"] = result_id
            candidate["payload"] = payload
        try:
            candidate = validate_document("runtime-event", _normalize_event(candidate))
            _validate_raw_paths(candidate, self.root)
        except Exception as exc:
            raise MalformedEventError(str(exc)) from exc
        # Schema/replay support does not authorize changing one tree in isolation.
        if candidate["event_type"] in PLACEMENT_EVENTS:
            raise RuntimeIntegrityError(f"{candidate['event_type']} requires a guarded placement transaction")
        if not check_index and candidate["event_type"] != "ABANDONED":
            raise RuntimeIntegrityError(
                "stale INDEX tolerance is restricted to ABANDONED events"
            )
        # Guarded mutation transactions already hold the task lease.  Their
        # receipt-bound INDEX refresh belongs to phase2.mutation after the
        # receipt write.  Preserve the standalone leaf API's historical
        # projection completion only when this append owns the lease itself.
        defer_index = str(_lock_path(self.root)) in _held_locks()
        with file_lock(self.root):
            existing = self._read_events_unlocked()
            candidate_result = _event_result_id(candidate)
            if candidate_result is not None:
                for prior in existing:
                    if _event_result_id(prior) == candidate_result:
                        if _event_digest(prior) == _event_digest(candidate):
                            return copy.deepcopy(prior)
                        raise ResultConflictError(f"result_id already committed with different content: {candidate_result}")
            if any(prior["event_id"] == candidate["event_id"] for prior in existing):
                raise DuplicateEventError(f"duplicate event_id: {candidate['event_id']}")
            initial = None
            baseline = None
            contract_path = self.root / "task-contract.yaml"
            _guarded_path(contract_path, root=self.root, allow_missing=True, require_regular=True)
            if contract_path.is_file():
                contract = _read_contract(self.root)
                baseline = _initial_state(contract["task_id"], int(contract["epoch"]))
            if not existing:
                state_path = self.root / "runtime" / "state.yaml"
                _guarded_path(state_path, root=self.root, allow_missing=True, require_regular=True)
                if state_path.is_file():
                    try:
                        _guarded_path(state_path, root=self.root, allow_missing=False, require_regular=True)
                        initial = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
                    except Exception as exc:
                        raise RuntimeIntegrityError(f"invalid initial state projection: {exc}") from exc
            if baseline is None and existing:
                baseline = _initial_state(existing[0]["task_id"], int(existing[0]["epoch"]))
            _event_epoch_check(existing, candidate, int(initial["epoch"]) if initial else (int(baseline["epoch"]) if baseline else 0), baseline)
            if not check_index:
                _assert_index_recovery_authorized(
                    self.root, _read_contract(self.root)
                )
            # Replay the candidate before touching the append-only log. This
            # rejects duplicate CREATED and all truth-table violations without
            # manufacturing a recovery marker for a rejected request.
            prospective = reduce_events(existing + [candidate], initial=initial if initial is not None else baseline)
            # A guarded ABANDONED append may repair an INDEX-only projection
            # drift after the canonical event/state/receipt facts have passed
            # every other integrity check.  The normal path remains strict.
            _validate_state_projections(self.root, prospective,
                                        check_index=check_index)
            # Final CAS immediately before the append: the state projection
            # must still equal the snapshot used to derive ``prospective``.
            base_state = initial if initial is not None else baseline
            if base_state is None:
                raise RuntimeIntegrityError("cannot establish runtime-state CAS baseline")
            expected_state = _state_document(base_state) if not existing else reduce_events(existing, initial=base_state)
            if expected_revision is not None:
                if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 0:
                    raise CASConflictError("expected_revision must be a non-negative integer")
                if int(expected_state.get("revision", 0)) != expected_revision:
                    raise CASConflictError(f"expected revision {expected_revision}, current {expected_state.get('revision')}")
            state_path = self.root / "runtime" / "state.yaml"
            try:
                _guarded_path(state_path, root=self.root, allow_missing=False, require_regular=True)
                observed_state = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                raise CASConflictError(f"runtime state changed or became unreadable before commit: {exc}") from exc
            if observed_state != expected_state:
                raise CASConflictError("runtime state changed before final commit")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            assert_safe_path(self.path, root=self.root, allow_missing=True, require_regular=True)
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            _guarded_path(self.path, root=self.root, allow_missing=True, require_regular=True)
            fd = os.open(self.path, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise PathSecurityError(f"event log must be a regular file: {self.path}")
                handle_fd = fd
                fd = -1
                with os.fdopen(handle_fd, "a", encoding="utf-8", newline="\n") as handle:
                    handle.write(canonicalize(candidate) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                if fd != -1:
                    os.close(fd)
            try:
                new_state = prospective
                _atomic_write(self.root / "runtime" / "state.yaml", _yaml_dump(new_state))
                _write_state_projections(self.root, new_state)
                if not defer_index:
                    _write_index(self.root, _read_contract(self.root))
            except BaseException as exc:
                # The append-only fact is never deleted after its fsync.  Mark
                # the tree blocked so a guarded repair can reconcile projections.
                _atomic_write(self.root / "needs_recovery.json", json.dumps({
                    "schema": "recovery", "version": "v1", "needs_recovery": True,
                    "event_id": candidate["event_id"], "error": str(exc),
                }, sort_keys=True) + "\n")
                raise RuntimeIntegrityError(f"event committed but projection recovery is required: {exc}") from exc
            return copy.deepcopy(candidate)

    append_event = append

    def append_result(self, event: Mapping[str, Any], result_id: str) -> dict[str, Any]:
        return self.append(event, result_id=result_id)

    def rewrite(self, *_: Any, **__: Any) -> None:
        raise ImmutableEventStoreError("event logs are append-only; rewrite is prohibited")

    def delete(self, *_: Any, **__: Any) -> None:
        raise ImmutableEventStoreError("event logs are append-only; delete is prohibited")

    def truncate(self, *_: Any, **__: Any) -> None:
        raise ImmutableEventStoreError("event logs are append-only; truncate is prohibited")


def _normalize_contract(contract: Mapping[str, Any] | None, *, task_id: str | None, title: str | None,
                        description: str, steps: Iterable[Any] | None) -> dict[str, Any]:
    value = dict(contract or {})
    value.setdefault("schema", "task-contract")
    value.setdefault("version", "v1")
    value.setdefault("task_id", task_id or "task")
    value.setdefault("title", title or value["task_id"])
    value.setdefault("description", description)
    value.setdefault("execution_state", "PENDING")
    value.setdefault("acceptance_state", "PENDING")
    value.setdefault("epoch", 0)
    value.setdefault("auto_complete", False)
    value.setdefault("execution_profile", "fast")
    value.setdefault("review_rounds", 0)
    value.setdefault("final_review", True)
    value.setdefault("metadata", {})
    if steps is not None:
        steps = list(steps)
        value["steps"] = [x if isinstance(x, str) else x["step_id"] for x in steps]
    value.setdefault("steps", [])
    return validate_document("task-contract", value)


def _validated_step_briefs(contract: Mapping[str, Any], step_entries: list[Any] | None) -> dict[str, dict[str, Any]]:
    """Validate all executable step briefs before creating any task files."""
    step_ids = list(contract.get("steps", []))
    if step_ids and step_entries is None:
        raise RuntimeIntegrityError("structured step entries are required; description cannot define executable steps")
    if not step_ids:
        if step_entries:
            raise RuntimeIntegrityError("structured step entries do not match an executable step list")
        return {}
    details: dict[str, Mapping[str, Any]] = {}
    for entry in step_entries or []:
        if not isinstance(entry, Mapping):
            raise RuntimeIntegrityError("each executable step must be a structured object")
        step_id = entry.get("step_id")
        if not isinstance(step_id, str) or step_id not in step_ids or step_id in details:
            raise RuntimeIntegrityError(f"structured step entry is not bound to the contract: {step_id!r}")
        details[step_id] = entry
    missing = [step_id for step_id in step_ids if step_id not in details]
    if missing:
        raise RuntimeIntegrityError(f"structured step entries are missing: {', '.join(missing)}")
    result: dict[str, dict[str, Any]] = {}
    for step_id in step_ids:
        detail = details[step_id]
        brief = {"schema": "step-brief", "version": "v1", "task_id": contract["task_id"],
                 "step_id": step_id, "title": detail.get("title", step_id),
                 "objective": detail.get("objective"), "execution_mode": detail.get("execution_mode"),
                 "brief_role": detail.get("brief_role"), "work_type": detail.get("work_type"),
                 "assigned_level": detail.get("assigned_level"), "inputs": detail.get("inputs"),
                 "outputs": detail.get("outputs"), "acceptance": detail.get("acceptance"),
                 "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": contract["epoch"]}
        for key in ("budget", "target"):
            if key in detail:
                brief[key] = detail[key]
        try:
            result[step_id] = validate_document("step-brief", brief)
        except (TypeError, ValueError, KeyError) as exc:
            raise RuntimeIntegrityError(f"invalid structured step {step_id!r}: {exc}") from exc
    return result


def _write_index(root: Path, contract: Mapping[str, Any]) -> None:
    index = _index_value(root, contract)
    _atomic_write(root / "INDEX", canonicalize(index) + "\n")


def _index_value(root: Path, contract: Mapping[str, Any]) -> dict[str, Any]:
    """Build the canonical task INDEX without trusting its old contents."""
    volatile = _volatile_path_patterns(root, contract)
    files = sorted(relative for relative in
                   (str(p.relative_to(root)) for p in iter_scoped_paths(root)
                    if _is_scoped_regular_file(p, root) and p.name != "INDEX"
                    and p.name not in {"INDEX", ".mutation-journal.json", ".child-create-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"}
                    and not p.name.endswith(".lock") and "subtasks" not in p.relative_to(root).parts
                    and not _is_repair_receipt(p, root))
                   if not _is_volatile_task_path(relative, volatile))
    return {"contract_digest": content_digest(contract), "entries": files,
            "digests": {
                entry: content_digest(_guarded_path(
                    root / entry, root=root, allow_missing=False, require_regular=True,
                ).read_bytes())
                for entry in files
            }}


def _is_repair_receipt(path: Path, root: Path) -> bool:
    """Keep operation receipts as evidence, not task projection facts."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    return (len(relative.parts) == 3 and relative.parts[:2] == ("runtime", "receipts")
            and (relative.name.startswith("repair-") or relative.name.startswith("receipt-repair-")
                 or relative.name.startswith("receipt-reindex-apply-")
                 or relative.name.startswith("receipt-source-rebaseline-")))


def _validate_index_projection(root: Path, contract: Mapping[str, Any]) -> None:
    """Require INDEX to be the exact owned-file manifest.

    Evidence is owned by the runtime and is therefore part of the manifest;
    allowing it to be omitted made a reverse write or missing readback
    indistinguishable from a valid projection.
    """
    path = root / "INDEX"
    try:
        _guarded_path(path, root=root, allow_missing=False, require_regular=True)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeIntegrityError(f"invalid INDEX projection: {exc}") from exc
    if not isinstance(index, Mapping):
        raise RuntimeIntegrityError("INDEX must be a JSON object")
    entries = index.get("entries")
    if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
        raise RuntimeIntegrityError("INDEX entries must be an array of strings")
    digests = index.get("digests")
    if not isinstance(digests, Mapping):
        raise RuntimeIntegrityError("INDEX digests must be an object")
    volatile = _volatile_path_patterns(root, contract)
    expected = sorted(relative for relative in
                      (str(p.relative_to(root)) for p in iter_scoped_paths(root)
                       if _is_scoped_regular_file(p, root)
                       and p.name not in {"INDEX", ".mutation-journal.json", ".child-create-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"}
                       and not p.name.endswith(".lock") and "subtasks" not in p.relative_to(root).parts
                       and not _is_repair_receipt(p, root))
                      if not _is_volatile_task_path(relative, volatile))
    if index.get("contract_digest") != content_digest(contract):
        raise RuntimeIntegrityError("INDEX contract digest mismatch")
    expected_digests = {
        entry: content_digest(_guarded_path(
            root / entry, root=root, allow_missing=False, require_regular=True,
        ).read_bytes())
        for entry in expected
    }
    indexed_entries = [entry for entry in entries
                       if is_canonical_task_path(root / entry, root)]
    indexed_digests = {entry: digest for entry, digest in digests.items()
                       if is_canonical_task_path(root / entry, root)}
    if indexed_entries != expected or indexed_digests != expected_digests:
        raise _index_stale_error(
            sorted(set(expected) - set(indexed_entries)),
            sorted(set(indexed_entries) - set(expected)),
            sorted(entry for entry, digest in indexed_digests.items()
                   if entry in expected_digests and digest != expected_digests[entry]))


def _recovery_evidence_authorized(root: Path) -> bool:
    """Return whether either durable recovery artifact authorizes INDEX drift."""
    marker_path = root / "needs_recovery.json"
    if marker_path.is_file():
        try:
            assert_safe_path(marker_path, root=root, allow_missing=False, require_regular=True)
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, RuntimeError, json.JSONDecodeError):
            marker = None
        if (isinstance(marker, Mapping)
                and marker.get("schema") == "recovery"
                and marker.get("version") == "v1"
                and marker.get("needs_recovery") is True
                and _is_index_stale_reason(marker.get("error"))):
            return True
    journal_path = root / ".mutation-journal.json"
    if journal_path.is_file():
        try:
            assert_safe_path(journal_path, root=root, allow_missing=False, require_regular=True)
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, RuntimeError, json.JSONDecodeError):
            journal = None
        if (isinstance(journal, Mapping)
                and journal.get("schema") == "mutation-journal"
                and journal.get("version") == "v1"
                and journal.get("phase") == "needs_recovery"
                and _is_index_stale_reason(journal.get("error"))):
            return True
    return False


def _assert_index_recovery_authorized(root: Path, contract: Mapping[str, Any]) -> None:
    """Re-run the projection and evidence authorization at the append boundary."""
    try:
        _validate_index_projection(root, contract)
    except RuntimeIntegrityError as exc:
        if not _is_index_stale_reason(str(exc)):
            raise
    else:
        return
    if not _recovery_evidence_authorized(root):
        raise RuntimeIntegrityError(
            "INDEX recovery requires an exact recovery marker or journal"
        )


def _validate_state_projections(root: Path, state: Mapping[str, Any], *, check_index: bool = True, check_projection_manifest: bool = True) -> None:
    """Validate every projection and immutable source before any write."""
    contract = _read_contract(root)
    _read_source_manifest(root, contract)
    if check_projection_manifest:
        _read_projection_manifest(root, contract)
    task_path = root / "TASK.md"
    _guarded_path(task_path, root=root, allow_missing=True, require_regular=True)
    if task_path.is_file():
        _guarded_path(task_path, root=root, allow_missing=False, require_regular=True)
        text = task_path.read_text(encoding="utf-8")
        import re
        if not re.search(r"^## Status\s*$", text, re.MULTILINE):
            raise RuntimeIntegrityError("TASK.md status projection is malformed")
    metadata_path = root / "metadata"
    _guarded_path(metadata_path, root=root, allow_missing=True, require_regular=True)
    if metadata_path.is_file():
        _guarded_path(metadata_path, root=root, allow_missing=False, require_regular=True)
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MetadataIntegrityError(f"metadata parse failed; recovery required: {exc}") from exc
        if not isinstance(metadata, dict):
            raise MetadataIntegrityError("metadata projection must be a JSON object; recovery required")
    if check_index:
        _validate_index_projection(root, contract)
    for step_id in contract.get("steps", []):
        brief = root / "runtime" / "steps" / step_id / "BRIEF.yaml"
        try:
            _guarded_path(brief, root=root, allow_missing=False, require_regular=True)
        except PathSecurityError as exc:
            raise RuntimeIntegrityError(str(exc)) from exc
        _guarded_path(brief, root=root, allow_missing=False, require_regular=True)
        validate_document("step-brief", brief.read_text(encoding="utf-8"))


def _write_state_projections(root: Path, state: Mapping[str, Any], *, placement: bool = False) -> None:
    """Refresh reducer/state projections after an event commit.

    INDEX is intentionally excluded here.  It is a receipt-bound derived
    projection and is refreshed by the guarded mutation transaction only
    after the corresponding receipt has been durably written.
    """
    # state.yaml has already advanced when this function runs.  INDEX remains
    # at its pre-transaction snapshot until the receipt-bound refresh.
    _validate_state_projections(root, state, check_index=False, check_projection_manifest=False)
    task_path = root / "TASK.md"
    task_text: str | None = None
    _guarded_path(task_path, root=root, allow_missing=True, require_regular=True)
    if task_path.is_file():
        _guarded_path(task_path, root=root, allow_missing=False, require_regular=True)
        text = task_path.read_text(encoding="utf-8")
        status = str(state.get("execution_state", "PENDING")).lower()
        import re
        replacement = f"## Status\n\n{status}"
        if re.search(r"^## Status\s*$.*?(?=^## |\Z)", text, re.MULTILINE | re.DOTALL):
            task_text = re.sub(r"^## Status\s*$.*?(?=^## |\Z)", replacement + "\n\n", text, count=1, flags=re.MULTILINE | re.DOTALL)
    metadata_path = root / "metadata"
    metadata_text: str | None = None
    _guarded_path(metadata_path, root=root, allow_missing=True, require_regular=True)
    if metadata_path.is_file():
        _guarded_path(metadata_path, root=root, allow_missing=False, require_regular=True)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["execution_state"] = state.get("execution_state")
        metadata["acceptance_state"] = state.get("acceptance_state")
        metadata["epoch"] = state.get("epoch")
        if placement:
            metadata["contract_digest"] = content_digest(_read_contract(root))
        metadata_text = canonicalize(metadata) + "\n"
    # Only after all source and projection inputs have passed validation may
    # the derived files be replaced.
    if task_text is not None:
        _atomic_write(task_path, task_text)
    if metadata_text is not None:
        _atomic_write(metadata_path, metadata_text)
    _write_projection_manifest(root, _read_contract(root), state)


def task_directory_name(task_id: str, hash6: str, moment: dt.datetime | None = None) -> str:
    """The one directory-name rule shared by top-level ``create`` and ``child-create``.

    ``YYYYmmdd-HHMMSS`` is the local wall clock at creation -- a navigation
    projection, never lifecycle time -- followed by the task id with ``/`` and
    ``\\`` replaced, then ``-<hash6>`` so ``task_discovery.hash6`` and
    ``ref:<hash6>`` lookups keep working.  ``moment`` is injectable so tests
    can pin the stamp; production callers let it default to ``now()``.
    """
    stamp = (moment or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}.{str(task_id).replace('/', '-').replace('\\\\', '-')}-{hash6}"


def bootstrap_task(root: str | Path, contract: Mapping[str, Any] | None = None, *, task_id: str | None = None,
                   title: str | None = None, description: str = "", steps: Iterable[Any] | None = None,
                   auxiliary_dirs: Iterable[str] | None = None, auxiliary_files: Mapping[str, str] | None = None,
                   inbox_source: str | Path | None = None) -> dict[str, Any]:
    """Create a new task artifact tree and return its read-only-style snapshot."""
    root_path = _path(root)
    assert_safe_path(root_path, allow_missing=True)
    if root_path.is_symlink():
        raise RuntimeIntegrityError(f"task root symlink refused: {root_path}")
    if root_path.exists() and any(p.name not in {".mutation-journal.json", ".child-create-journal.json", "needs_recovery.json", ".git", ".gitignore"} for p in root_path.iterdir()):
        raise RuntimeIntegrityError(f"task root is not empty: {root_path}")
    step_entries = list(steps) if steps is not None else None
    contract_value = _normalize_contract(contract, task_id=task_id, title=title, description=description, steps=step_entries)
    validated_briefs = _validated_step_briefs(contract_value, step_entries)
    _validate_raw_paths(contract_value, root_path)
    for entry in contract_value.get("steps", []):
        step_id = entry if isinstance(entry, str) else entry["step_id"]
        if not step_id or any(part in {".", ".."} for part in step_id.replace("\\", "/").split("/")) or "/" in step_id or "\\" in step_id:
            raise RuntimeIntegrityError(f"invalid step_id: {step_id!r}")
    for relative in auxiliary_dirs or ("input", "output/docs", "output/logs", "cache", "scripts", "tmp"):
        try:
            candidate = root_path / relative
            assert_safe_path(candidate, root=root_path, allow_missing=True)
        except (OSError, PathSecurityError) as exc:
            raise RuntimeIntegrityError(f"auxiliary directory is not a safe task path: {relative}") from exc
    for relative in (auxiliary_files or {}):
        try:
            candidate = root_path / relative
            assert_safe_path(candidate, root=root_path, allow_missing=True, require_regular=True)
        except (OSError, PathSecurityError) as exc:
            raise RuntimeIntegrityError(f"auxiliary file is not a safe task path: {relative}") from exc
    root_path.mkdir(parents=True, exist_ok=True)
    with file_lock(root_path):
        _atomic_write(root_path / "task-contract.yaml", _yaml_dump(contract_value))
        md = "# Task: " + str(contract_value.get("title", contract_value["task_id"])) + "\n\n"
        md += "## Status\n\n" + str(contract_value.get("execution_state", "PENDING")).lower() + "\n\n"
        md += "## Goal\n\n" + str(contract_value.get("description", "")) + "\n\n"
        md += "Projection of `task-contract.yaml`; edit the canonical contract or use the guarded API.\n"
        if contract_value.get("steps"):
            md += "\n## Checklist\n\n"
            md += "\n".join(f"- [ ] {step_id}" for step_id in contract_value["steps"]) + "\n"
        _atomic_write(root_path / "TASK.md", md)
        metadata = {"task_id": contract_value["task_id"], "title": contract_value.get("title", ""),
                    "contract_digest": content_digest(contract_value), "projection_of": "task-contract.yaml"}
        _atomic_write(root_path / "metadata", canonicalize(metadata) + "\n")
        legacy = contract_value.get("metadata", {})
        if isinstance(legacy, Mapping) and legacy.get("legacy_hash") and legacy.get("legacy_name"):
            legacy_projection = {
                "hash": legacy["legacy_hash"], "name": legacy["legacy_name"],
                "created_at": contract_value.get("created_at", ""), "outputs": {},
                "dependencies": [], "related": [], "supersedes": [], "affinity": "any",
                "claimed_by": None, "requires": [], "required_by": [], "priority": 2,
            }
            if legacy.get("model") or legacy.get("provider"):
                legacy_projection["extensions"] = {"remote_execution": {
                    "model": legacy.get("model"), "model_source": legacy.get("model_source"),
                    "provider": legacy.get("provider"), "provider_source": legacy.get("provider_source"),
                }}
            if legacy.get("parent_hash"):
                legacy_projection["parent_hash"] = legacy["parent_hash"]
                for key in ("parent_path", "is_subtask", "depth"):
                    if legacy.get(key) is not None:
                        legacy_projection[key] = legacy[key]
            _atomic_write(root_path / ".hermes-task.json", canonicalize(legacy_projection) + "\n")
        state = _initial_state(contract_value["task_id"], contract_value["epoch"])
        _atomic_write(root_path / "runtime" / "state.yaml", _yaml_dump(state))
        _atomic_write(root_path / "runtime" / "state" / "events.jsonl", "")
        (root_path / "runtime" / "receipts").mkdir(parents=True, exist_ok=True)
        (root_path / "runtime" / "evidence").mkdir(parents=True, exist_ok=True)
        _atomic_write(root_path / "runtime" / "INDEX.md", "# runtime/ execution state index\n\n")
        for entry in contract_value.get("steps", []):
            step_id = entry if isinstance(entry, str) else entry["step_id"]
            if not step_id or any(part in {".", ".."} for part in step_id.replace("\\", "/").split("/")) or "/" in step_id or "\\" in step_id:
                raise RuntimeIntegrityError(f"invalid step_id: {step_id!r}")
            step_dir = root_path / "runtime" / "steps" / step_id
            step_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write(step_dir / "BRIEF.yaml", _yaml_dump(validated_briefs[step_id]))
            _atomic_write(step_dir / "TODO.md", "# TODO\n\nProjection; canonical execution state is in runtime/state.yaml.\n")
            _atomic_write(step_dir / "LOG.md", "# LOG\n\n")
            _atomic_write(step_dir / "MEMORY.md", "# MEMORY\n\n")
        _write_source_manifest(root_path)
        for relative in auxiliary_dirs or ("input", "output/docs", "output/logs", "cache", "scripts", "tmp"):
            destination = root_path / relative
            assert_safe_path(destination, root=root_path, allow_missing=True)
            destination.mkdir(parents=True, exist_ok=True)
        for relative, text in (auxiliary_files or {}).items():
            # Not a control file: the per-operation write decision in
            # _atomic_write judges this one target (in-task links allowed and
            # noted, escaping or dangling links refused before writing).
            _atomic_write(root_path / relative, text, root=root_path)
        if inbox_source is not None:
            source = Path(inbox_source).expanduser()
            assert_safe_path(source, allow_missing=True)
            source = source.resolve()
            if source.exists():
                destination = root_path / "input" / source.name
                if source.is_file():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, destination)
                elif source.is_dir():
                    shutil.copytree(source, destination, dirs_exist_ok=True)
        _write_projection_manifest(root_path, contract_value, state)
        _write_index(root_path, contract_value)
    return readback_runtime(root_path)


def compare_and_swap(path: str | Path, expected: Any, replacement: Any) -> bool:
    """Atomically replace a file when its expected value still matches.

    A task root (or its ``runtime/state.yaml``) uses the Phase 1 runtime-state
    schema and integer ``expected`` values compare the revision.  Other files
    use deterministic JSON values, making this helper useful for small lock/CAS
    metadata without adding another persistence format.
    """
    target = _path(path)
    # Classify only after the caller-local guard.  In particular, do not let
    # is_dir/exists/read_text follow a task-tree symlink before the guard or
    # rely on file_lock's later, unrelated tree validation.
    _guarded_path(target, allow_missing=True)
    is_root = target.is_dir() or target.suffix == ""
    if is_root:
        root = target
        target = target / "runtime" / "state.yaml"
        runtime_state = True
    else:
        runtime_state = target.name == "state.yaml"
        root = target.parent.parent.parent if runtime_state else target.parent
    _guarded_path(root, allow_missing=False)
    _guarded_path(target, allow_missing=False, require_regular=True)
    if runtime_state:
        raise ImmutableEventStoreError("canonical runtime state may only change through event append/reducer")
    with file_lock(root):
        _guarded_path(target, root=root, allow_missing=False, require_regular=True)
        current_text = target.read_text(encoding="utf-8")
        if runtime_state:
            try:
                current = validate_document("runtime-state", current_text)
            except Exception as exc:
                raise RuntimeIntegrityError(f"invalid CAS state: {exc}") from exc
            matches = (current.get("revision") == expected
                       if isinstance(expected, int) and not isinstance(expected, bool)
                       else canonicalize(current) == canonicalize(expected))
            if not matches:
                raise CASConflictError("compare-and-swap expectation does not match current state")
            try:
                new_value = validate_document("runtime-state", dict(replacement))
            except Exception as exc:
                raise RuntimeIntegrityError(f"invalid replacement state: {exc}") from exc
            _atomic_write(target, _yaml_dump(new_value))
        else:
            try:
                current = json.loads(current_text)
            except json.JSONDecodeError as exc:
                raise RuntimeIntegrityError(f"CAS target is not JSON: {exc}") from exc
            if canonicalize(current) != canonicalize(expected):
                raise CASConflictError("compare-and-swap expectation does not match current value")
            _guarded_path(target, root=root, allow_missing=False, require_regular=True)
            _atomic_write(target, canonicalize(replacement) + "\n")
    return True


def _legacy_repair_receipt_binding(
    receipt: Mapping[str, Any], *, source_event: Mapping[str, Any],
    attempt_id: str, task_id: str, state: Mapping[str, Any],
    replay_context: Mapping[str, Any], root: Path | None = None,
) -> bool:
    """Accept only a legacy receipt bound to one complete recovery tuple."""
    if (receipt.get("kind") != "repair" or "attempt_id" in receipt
            or source_event.get("event_type") != "DISPATCHED"
            or not isinstance(attempt_id, str) or not attempt_id):
        return False
    result_head = receipt.get("result")
    operation = result_head.get("operation") if isinstance(result_head, Mapping) else None
    operation_shape = _LEGACY_REPAIR_OPERATIONS.get(operation) if isinstance(operation, str) else None
    if operation_shape is None:
        return False
    scope, receipt_prefix = operation_shape
    source_digest = content_digest(source_event)
    if (receipt.get("task_id") != task_id
            or receipt.get("source_digest") != source_digest
            or source_event.get("task_id") != task_id
            or receipt.get("epoch") != source_event.get("epoch")
            or receipt.get("identity") != source_event.get("actor", {})
            or receipt.get("step_id") != source_event.get("step_id")):
        return False
    if state.get("attempt_id") != attempt_id:
        return False
    result = receipt.get("result")
    if not isinstance(result, Mapping):
        return False
    # The pre-attempt-id writers recorded the invoking operator in
    # ``result.actor``: the oldest writer copied the dispatch actor, later
    # ones recorded the CLI operator identity.  The canonical binding is the
    # top-level ``identity`` checked above; here only a well-formed operator
    # identity object is accepted.
    result_actor = result.get("actor")
    if not isinstance(result_actor, Mapping):
        return False
    if result_actor != source_event.get("actor", {}) and not any(
            isinstance(result_actor.get(key), str) and result_actor[key]
            for key in ("identity_id", "session_id")):
        return False
    if receipt.get("receipt_id") != f"{receipt_prefix}{source_digest[:20]}":
        return False
    if set(result) != {
        "actor", "canonical_snapshot_digest", "evidence", "mode",
        "ok", "operation", "plan_digest", "pre_receipt_snapshot_id",
        "scope", "write_set",
    }:
        return False
    if (result.get("ok") is not True
            or result.get("operation") != operation
            or result.get("mode") != "W"
            or result.get("scope") != scope
            or not isinstance(result.get("actor"), Mapping)):
        return False
    contexts = replay_context.get("contexts") if isinstance(replay_context, Mapping) else None
    if not isinstance(contexts, (list, tuple)):
        return False

    def write_shape(value: Any) -> list[dict[str, Any]] | None:
        if not isinstance(value, list):
            return None
        shape: list[dict[str, Any]] = []
        for action in value:
            if not isinstance(action, Mapping):
                return None
            normalized = copy.deepcopy(dict(action))
            normalized.pop("expected_digest", None)
            shape.append(normalized)
        return shape

    receipt_write_set = result.get("write_set")
    receipt_shape = write_shape(receipt_write_set)
    if (receipt_shape is None or not isinstance(receipt_write_set, list)
            or not isinstance(result.get("evidence"), list)):
        return False
    # Exact historical compatibility: the old writer persisted no
    # receipt_context, so only the append-only ``phase=written`` journal
    # record can attest the plan.  Everything else remains independently
    # bound to the canonical DISPATCHED event and the live INDEX readback.
    legacy_contexts = replay_context.get("legacy_plan_contexts") \
        if isinstance(replay_context, Mapping) else None
    if isinstance(legacy_contexts, (list, tuple)):
        matching = [
            item for item in legacy_contexts
            if isinstance(item, Mapping)
            and item.get("operation") == operation
            and item.get("phase") == "written"
            and item.get("root") == (str(root) if root is not None else item.get("root"))
            and item.get("plan_digest") == result.get("plan_digest")
        ]
        if len(matching) == 1:
            # The historical plan digest is the authoritative adapter binding.
            # A newly generated plan may have a different digest when this
            # receipt is replayed from an isolated copy whose absolute root
            # differs, while its guarded action and live CAS facts still bind
            # the operation below.
            digest_fields = (
                "plan_digest", "canonical_snapshot_digest",
                "pre_receipt_snapshot_id",
            )
            if (any(not isinstance(result.get(field), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", result[field])
                    for field in digest_fields)):
                return False
            actions = result.get("write_set")
            evidence = result.get("evidence")
            if (not isinstance(actions, list) or len(actions) != 1
                    or not isinstance(actions[0], Mapping)
                    or set(actions[0]) != {
                        "schema", "version", "action", "path", "operation",
                        "owner", "scope", "expected_digest",
                    }
                    or actions[0].get("schema") != "repair-write"
                    or actions[0].get("version") != "v1"
                    or actions[0].get("action") != "rebuild-index"
                    or actions[0].get("path") != "INDEX"
                    or actions[0].get("operation") != "update"
                    or actions[0].get("owner") != "runtime-reducer"
                    or actions[0].get("scope") != scope
                    or not isinstance(actions[0].get("expected_digest"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", actions[0]["expected_digest"])
                    or not isinstance(evidence, list) or len(evidence) != 1
                    or not isinstance(evidence[0], Mapping)
                    or set(evidence[0]) != {"path", "digest", "readback_digest", "kind"}
                    or evidence[0].get("path") != "INDEX"
                    or evidence[0].get("kind") != "readback"
                    or evidence[0].get("digest") != evidence[0].get("readback_digest")
                    or not isinstance(evidence[0].get("digest"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", evidence[0]["digest"])):
                return False
            if root is not None:
                try:
                    index_path = _guarded_path(
                        root / "INDEX", root=root, allow_missing=False,
                        require_regular=True,
                    )
                    live_index_digest = content_digest(index_path.read_bytes())
                    if live_index_digest != evidence[0]["digest"]:
                        # A later canonical execution record legitimately
                        # changes INDEX, and so does the repair that rebuilds
                        # the stale INDEX before its own readback.  Once the
                        # before-failure journal attestation matches the
                        # legacy tuple, do not require the old repair evidence
                        # to equal that newer INDEX.  Either attestation
                        # suffices: a complete receipt_context for the same
                        # tuple (a writer that persisted one), or the matching
                        # journal record itself in either chain layout.
                        # ``matching`` only ever carries the two fail-closed
                        # layouts of ``_legacy_repair_receipt_context``:
                        # ``fresh`` (no prior journal or marker existed, both
                        # previous digests null) and ``chained`` (the written
                        # journal chains to the exact raw digests of two
                        # before-apply records preserved at earlier sequences).
                        # Chained is the stronger witness, not the weaker: it
                        # proves everything fresh does about the record's shape
                        # and additionally binds it to preserved predecessor
                        # bytes.  A pre-attempt-id writer that failed over an
                        # older journal and marker -- the usual layout after an
                        # earlier failed repair -- left exactly this record,
                        # and refusing it rejected the task's own
                        # create-or-replay receipt right after the repair had
                        # rebuilt INDEX.
                        historical_attestation = any(
                            isinstance(context, Mapping)
                            and context.get("source_digest") == source_digest
                            and context.get("attempt_id") == attempt_id
                            and context.get("actor") == source_event.get("actor", {})
                            and context.get("plan_digest") == result.get("plan_digest")
                            and context.get("canonical_snapshot_digest") == result.get("canonical_snapshot_digest")
                            and context.get("pre_receipt_snapshot_id") == result.get("pre_receipt_snapshot_id")
                            and write_shape(context.get("write_set")) == receipt_shape
                            and content_digest(context.get("evidence")) == content_digest(evidence)
                            for context in contexts
                        ) or any(
                            isinstance(item, Mapping) and item.get("chain") in {"fresh", "chained"}
                            for item in matching
                        )
                        if not historical_attestation:
                            return False
                except (OSError, PathSecurityError):
                    return False
            return True

    for context in contexts:
        if not isinstance(context, Mapping):
            continue
        required = {
            "source_digest", "attempt_id", "actor", "plan_digest",
            "canonical_snapshot_digest", "pre_receipt_snapshot_id",
            "write_set", "evidence",
        }
        if set(context) != required:
            continue
        if (context.get("source_digest") != source_digest
                or context.get("attempt_id") != attempt_id
                or context.get("actor") != source_event.get("actor", {})):
            continue
        if (context.get("plan_digest") != result.get("plan_digest")
                or context.get("canonical_snapshot_digest") != result.get("canonical_snapshot_digest")
                or context.get("pre_receipt_snapshot_id") != result.get("pre_receipt_snapshot_id")
                or content_digest(context.get("evidence")) != content_digest(result["evidence"])):
            continue
        context_shape = write_shape(context.get("write_set"))
        if context_shape != receipt_shape:
            continue
        context_actions = context.get("write_set")
        if not isinstance(context_actions, list) or len(context_actions) != len(receipt_write_set):
            continue
        if all(
            isinstance(receipt_action, Mapping)
            and isinstance(context_action, Mapping)
            and receipt_action.get("expected_digest") == context_action.get("expected_digest")
            for receipt_action, context_action in zip(receipt_write_set, context_actions)
        ):
            return True
    return False


def _dispatch_attempt_binding(
    events: Iterable[Mapping[str, Any]], *, task_id: str, state: Mapping[str, Any],
) -> tuple[Mapping[str, Any], str]:
    dispatched = [event for event in events if event.get("event_type") == "DISPATCHED"]
    if len(dispatched) != 1:
        raise RuntimeIntegrityError(
            "legacy repair receipt requires exactly one canonical DISPATCHED event"
        )
    event = dispatched[0]
    payload = event.get("payload") or {}
    if not isinstance(payload, Mapping):
        raise RuntimeIntegrityError("canonical DISPATCHED payload is not an object")
    has_nested_attempt = "attempt" in payload
    attempt = payload.get("attempt")
    if has_nested_attempt:
        if not isinstance(attempt, Mapping):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt data is not an object")
        if "attempt_id" not in attempt:
            raise RuntimeIntegrityError("canonical DISPATCHED attempt data is missing attempt_id")
    candidates: list[str] = []
    for value in (event.get("attempt_id"), payload.get("attempt_id"),
                  attempt.get("attempt_id") if isinstance(attempt, Mapping) else None):
        if value is None:
            continue
        if not isinstance(value, str) or not value:
            raise RuntimeIntegrityError("canonical DISPATCHED attempt_id is invalid")
        candidates.append(value)
    if not candidates or len(set(candidates)) != 1:
        raise RuntimeIntegrityError("canonical DISPATCHED attempt data mismatches")
    attempt_id = candidates[0]
    if event.get("task_id") != task_id:
        raise RuntimeIntegrityError("canonical DISPATCHED task_id mismatches task")
    if isinstance(attempt, Mapping):
        if attempt.get("task_id") not in (None, task_id):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt task_id mismatches task")
        if attempt.get("epoch") not in (None, event.get("epoch")):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt epoch mismatches event")
        # The dispatch id is bound when the payload top level and the nested
        # attempt agree.  Either one alone is a complete binding: the legacy
        # ``status`` writer recorded it only inside ``attempt`` (and in the
        # event identity), the ``dispatch`` writer records it in both places.
        # Two present values that differ are a real binding conflict.
        attempt_dispatch_id = attempt.get("dispatch_id")
        if attempt_dispatch_id is not None and (
                not isinstance(attempt_dispatch_id, str) or not attempt_dispatch_id):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt dispatch_id is invalid")
        payload_dispatch_id = payload.get("dispatch_id")
        if (attempt_dispatch_id is not None and payload_dispatch_id is not None
                and attempt_dispatch_id != payload_dispatch_id):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt dispatch_id mismatches event")
        if attempt.get("actor") not in (None, event.get("actor", {})):
            raise RuntimeIntegrityError("canonical DISPATCHED attempt actor mismatches event")
    if state.get("attempt_id") != attempt_id:
        raise RuntimeIntegrityError("canonical DISPATCHED attempt_id mismatches current reducer state")
    return event, attempt_id


def _readback_runtime_unlocked(
    root: str | Path,
    *,
    check_index: bool = True,
    check_projection_manifest: bool = True,
    allow_stale_index: bool = False,
) -> dict[str, Any]:
    """Read and verify the runtime tree without changing any file.

    Repair planning may inspect canonical facts while a derived projection is
    stale.  The opt-outs are deliberately narrow: canonical contract, source
    manifest, event replay, receipts, evidence, task projection, and metadata
    remain checked.  ``allow_stale_index`` is the legacy guarded-abandon
    capability and skips only INDEX validation.
    """
    root_path = _path(root)
    if allow_stale_index:
        check_index = False
    # Links are reported on the paths this readback reads (manifests, state,
    # contract, briefs, projections, receipts, evidence) and on the paths it
    # only records (evidence reached through a link, paths named by events and
    # receipts that run through a link, INDEX entries that became links), never
    # from the tree walk that feeds the INDEX check.  One note per link.
    touched: list[Path] = [root_path / "task-contract.yaml", root_path / _SOURCE_MANIFEST,
                           root_path / "runtime" / "state" / "events.jsonl"]
    contract = _read_contract(root_path)
    manifest = _read_source_manifest(root_path, contract)
    store = EventStore(root_path)
    events = store.read_events()
    # A path an event names that runs through a link is recorded, never read.
    raw_linked: list[Path] = []
    for event in events:
        raw_linked.extend(_linked_raw_paths(event, root_path))
    state_path = root_path / "runtime" / "state.yaml"
    touched.append(state_path)
    try:
        _guarded_path(state_path, root=root_path, allow_missing=False, require_regular=True)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    _guarded_path(state_path, root=root_path, allow_missing=False, require_regular=True)
    state = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
    expected = _initial_state(contract["task_id"], contract["epoch"])
    derived = _state_document(expected) if not events else reduce_events(events, initial=expected)
    active_edges(events)
    last_move = next((e for e in reversed(events) if e["event_type"] in {"REPARENTED", "SUBTREE_RELOCATED"}), None)
    if last_move is not None and _binding_snapshot(contract) != last_move["payload"]["new_binding"]:
        raise RuntimeIntegrityError("contract binding differs from latest REPARENTED event")
    if state != derived:
        raise RuntimeIntegrityError("state projection differs from deterministic event replay")
    steps: dict[str, dict[str, Any]] = {}
    for step_id in contract.get("steps", []):
        path = root_path / "runtime" / "steps" / step_id / "BRIEF.yaml"
        _guarded_path(path, root=root_path, allow_missing=True, require_regular=True)
        if not path.is_file():
            raise RuntimeIntegrityError(f"missing step brief: {path}")
        _guarded_path(path, root=root_path, allow_missing=False, require_regular=True)
        brief = validate_document("step-brief", path.read_text(encoding="utf-8"))
        if brief.get("task_id") != contract["task_id"] or brief.get("step_id") != step_id:
            raise RuntimeIntegrityError(f"step brief binding mismatch: {step_id}")
        steps[step_id] = brief
    scoped_entries = list(iter_scoped_paths(root_path))
    volatile = _volatile_path_patterns(root_path, contract)
    files = sorted(relative for relative in
                   (str(p.relative_to(root_path)) for p in scoped_entries
                    if _is_scoped_regular_file(p, root_path)
                    and p.name not in {"INDEX", ".mutation-journal.json", ".child-create-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"}
                    and not p.name.endswith(".lock")
                    and "subtasks" not in p.relative_to(root_path).parts
                    and not _is_repair_receipt(p, root_path))
                   if not _is_volatile_task_path(relative, volatile))
    task_path = root_path / "TASK.md"
    metadata_path = root_path / "metadata"
    index_path = root_path / "INDEX"
    try:
        _guarded_path(task_path, root=root_path, allow_missing=False, require_regular=True)
        _guarded_path(metadata_path, root=root_path, allow_missing=False, require_regular=True)
        _guarded_path(index_path, root=root_path, allow_missing=not check_index, require_regular=True)
    except PathSecurityError as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    try:
        _guarded_path(metadata_path, root=root_path, allow_missing=False, require_regular=True)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MetadataIntegrityError(f"metadata parse failed; recovery required: {exc}") from exc
    if not isinstance(metadata, dict) or metadata.get("task_id") != contract["task_id"] or metadata.get("contract_digest") != content_digest(contract):
        raise MetadataIntegrityError("metadata projection is stale or not bound to contract")
    projection_manifest = (
        _read_projection_manifest(root_path, contract, state)
        if check_projection_manifest else None
    )
    index_error: str | None = None
    link_entries: set[str] = set()
    _guarded_path(index_path, root=root_path, allow_missing=True, require_regular=True)
    try:
        _guarded_path(index_path, root=root_path, allow_missing=False, require_regular=True)
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if not isinstance(index, Mapping):
            raise RuntimeIntegrityError("INDEX must be a JSON object")
        entries = index.get("entries")
        if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
            raise RuntimeIntegrityError("INDEX entries must be an array of strings")
        digests = index.get("digests")
        if not isinstance(digests, Mapping):
            raise RuntimeIntegrityError("INDEX digests must be an object")
        if index.get("contract_digest") != content_digest(contract):
            raise RuntimeIntegrityError("INDEX contract digest mismatch")
        indexed = {entry for entry in entries
                   if is_canonical_task_path(root_path / entry, root_path)}
        file_set = set(files)
        # An indexed entry reached through a link (its leaf, or any directory
        # above it) is neither stale nor digested: the readback reports the
        # link under ``symlinks`` with the question instead, and the next
        # reindex drops the entry from INDEX (which lists regular files only).
        link_entries = {entry for entry in indexed if _path_has_link(root_path / entry, root_path)}
        missing_from_index = file_set - indexed
        stale_index_entries = indexed - file_set - link_entries
        expected_digests = {entry: content_digest((root_path / entry).read_bytes()) for entry in files}
        indexed_digests = {entry: digest for entry, digest in digests.items()
                           if is_canonical_task_path(root_path / entry, root_path) and entry not in link_entries}
        if stale_index_entries or missing_from_index or indexed_digests != expected_digests:
            raise _index_stale_error(
                sorted(missing_from_index), sorted(stale_index_entries),
                sorted(entry for entry, digest in indexed_digests.items()
                       if entry in expected_digests and digest != expected_digests[entry]))
    except (OSError, json.JSONDecodeError, RuntimeIntegrityError) as exc:
        if check_index:
            raise
        index_error = str(exc)
        index = {}
    touched.extend(root_path / entry for entry in link_entries)
    import re
    _guarded_path(task_path, root=root_path, allow_missing=False, require_regular=True)
    task_text = task_path.read_text(encoding="utf-8")
    title_match = re.search(r"^# Task:\s*(.+)$", task_text, re.MULTILINE)
    status_match = re.search(r"^## Status\s*$\n\s*([^\n]+)", task_text, re.MULTILINE)
    goal_match = re.search(r"^## Goal[ \t]*\n(?:[ \t]*\n)?[ \t]*([^\n]*)", task_text, re.MULTILINE)
    if (not title_match or title_match.group(1).strip() != str(contract.get("title", contract["task_id"]))
            or not status_match or status_match.group(1).strip().lower() != str(state["execution_state"]).lower()
            or not goal_match or goal_match.group(1).strip() != str(contract.get("description", ""))):
        raise RuntimeIntegrityError("TASK.md status projection is stale")
    receipts_dir = root_path / "runtime" / "receipts"
    receipt_values: list[dict[str, Any]] = []
    recovery_history = _recovery_history_readback(root_path)
    legacy_replay_context = _legacy_repair_receipt_context(root_path, recovery_history)
    _guarded_path(receipts_dir, root=root_path, allow_missing=True)
    if receipts_dir.is_dir():
        from .receipts import _check as _check_receipt
        events_by_digest = {content_digest(event): event for event in events}
        for receipt_path in sorted(receipts_dir.glob("*.json")):
            touched.append(receipt_path)
            _guarded_path(receipt_path, root=root_path, allow_missing=True, require_regular=True)
            try:
                _guarded_path(receipt_path, root=root_path, allow_missing=False, require_regular=True)
                receipt = _check_receipt(json.loads(receipt_path.read_text(encoding="utf-8")))
                _validate_raw_paths(receipt, root_path, allow_links=True)
                # A path the receipt names that runs through a link is recorded, never read.
                raw_linked.extend(_linked_raw_paths(receipt, root_path))
            except (OSError, ValueError, TypeError) as exc:
                raise RuntimeIntegrityError(f"invalid receipt {receipt_path.name}: {exc}") from exc
            source_event = events_by_digest.get(receipt["source_digest"])
            if receipt["task_id"] != contract["task_id"] or receipt["epoch"] > state["epoch"]:
                raise RuntimeIntegrityError(f"receipt binding mismatch: {receipt_path.name}")
            if source_event is None or receipt.get("identity") != source_event.get("actor", {}):
                raise RuntimeIntegrityError(f"receipt source binding mismatch: {receipt_path.name}")
            if receipt.get("step_id") != source_event.get("step_id"):
                raise RuntimeIntegrityError(f"receipt step binding mismatch: {receipt_path.name}")
            event_attempt = source_event.get("attempt_id", (source_event.get("payload") or {}).get("attempt_id"))
            if receipt.get("attempt_id") != event_attempt:
                if receipt.get("attempt_id") is None and receipt.get("kind") == "repair":
                    dispatch_event, dispatch_attempt = _dispatch_attempt_binding(
                        events, task_id=contract["task_id"], state=state,
                    )
                    if (source_event is not dispatch_event
                            or not _legacy_repair_receipt_binding(
                                receipt, source_event=dispatch_event,
                                attempt_id=dispatch_attempt,
                                task_id=contract["task_id"], state=state,
                                replay_context=legacy_replay_context,
                                root=root_path,
                            )):
                        raise RuntimeIntegrityError(
                            f"legacy receipt binding mismatch: {receipt_path.name}"
                        )
                else:
                    raise RuntimeIntegrityError(f"receipt attempt binding mismatch: {receipt_path.name}")
            receipt_values.append(copy.deepcopy(receipt))
    evidence_links: list[dict[str, Any]] = []
    # What the readback did about one link is appended to that link's own note
    # (keyed by link path), so every link is named exactly once.
    suffixes: dict[str, list[str]] = {}
    touched_links: dict[str, dict[str, Any]] = {}
    for event in events:
        evidence_values = list(event.get("evidence") or [])
        payload = event.get("payload") or {}
        if isinstance(payload, Mapping):
            evidence_values.extend(payload.get("evidence") or [])
        for evidence in evidence_values:
            try:
                evidence_document = dict(evidence)
                evidence_document.setdefault("schema", "evidence")
                evidence_document.setdefault("version", "v1")
                checked = validate_document("evidence", evidence_document)
                evidence_path = Path(checked["path"])
                candidate = evidence_path if evidence_path.is_absolute() else root_path / evidence_path
                touched.append(candidate)
                # Evidence reached through a link is recorded, never refused
                # (the maintainer's ruling on link evidence): the link and its
                # target are named, the target is not read, and its digest is
                # not compared.  A link to outside the task is recorded only.
                read_verdict = check_operation("read", root_path, [candidate])
                if read_verdict["links"]:
                    record = summarize_paths(root_path, [candidate])[0]
                    try:
                        record["path"] = candidate.relative_to(root_path).as_posix()
                    except ValueError:
                        record["path"] = str(candidate)
                    record["evidence_id"] = checked.get("evidence_id")
                    record["digest_verified"] = False
                    evidence_links.append(record)
                    for link in read_verdict["links"]:
                        suffixes.setdefault(link["path"], []).append(
                            f"；证据摘要记为 {record['summary']}（证据 {record['path']}），未摘要目标内容，digest 未校验")
                    continue
                assert_safe_path(candidate, root=root_path, allow_missing=False, require_regular=True)
                _guarded_path(candidate, root=root_path, allow_missing=False, require_regular=True)
                observed_digest = content_digest(candidate.read_bytes())
            except Exception as exc:
                raise RuntimeIntegrityError(f"invalid evidence binding: {exc}") from exc
            if checked["task_id"] != contract["task_id"] or checked["digest"] != observed_digest or checked["readback_digest"] != observed_digest:
                raise RuntimeIntegrityError(f"evidence readback digest mismatch: {checked.get('evidence_id')}")
    brief_digests = {
        step_id: content_digest(_guarded_path(
            root_path / "runtime" / "steps" / step_id / "BRIEF.yaml",
            root=root_path, allow_missing=False, require_regular=True,
        ).read_bytes())
        for step_id in steps
    }
    contract_source_digest = content_digest(_guarded_path(
        root_path / "task-contract.yaml", root=root_path,
        allow_missing=False, require_regular=True,
    ).read_bytes())
    touched.extend(root_path / "runtime" / "steps" / step_id / "BRIEF.yaml" for step_id in steps)
    touched.extend((task_path, metadata_path, index_path, root_path / _PROJECTION_MANIFEST,
                    root_path / ".mutation-journal.json", root_path / _RECOVERY, root_path / _RECOVERY_HISTORY))
    touched.extend(raw_linked)
    for link in links_on_paths(root_path, touched):
        touched_links.setdefault(link["path"], link)
    scoped_links = list(touched_links.values())

    def _named(value: Path) -> str:
        try:
            return value.relative_to(root_path).as_posix()
        except ValueError:
            return str(value)

    raw_names: dict[str, set[str]] = {}
    for candidate in raw_linked:
        for link in links_on_paths(root_path, [candidate]):
            raw_names.setdefault(link["path"], set()).add(_named(candidate))
    for link_path, names in raw_names.items():
        suffixes.setdefault(link_path, []).append(
            "；事件或收据里的路径 " + "、".join(sorted(names)) + " 经过它，重放与读回只记录，没有读它、没有比 digest")
    index_names: dict[str, set[str]] = {}
    for entry in sorted(link_entries):
        for link in links_on_paths(root_path, [root_path / entry]):
            index_names.setdefault(link["path"], set()).add(entry)
    for link_path, names in index_names.items():
        suffixes.setdefault(link_path, []).append(
            "；INDEX 里仍列着 " + "、".join(sorted(names)) + "，本次没有读、没有比 digest，下一次 reindex 会把它们从 INDEX 去掉")
    scoped_notes = [link_note("read", link) + "".join(suffixes.get(link["path"], [])) for link in scoped_links]
    result = {"root": str(root_path), "contract": copy.deepcopy(contract), "state": copy.deepcopy(state),
              "events": copy.deepcopy(events), "steps": copy.deepcopy(steps), "files": files,
              "symlinks": scoped_links, "symlink_notes": scoped_notes,
              "symlink_question": QUESTION if scoped_links else None,
              "evidence_links": evidence_links,
              "canonical": {"task-contract.yaml": copy.deepcopy(contract), "runtime/state/events.jsonl": copy.deepcopy(events),
                            "runtime/steps/BRIEF.yaml": copy.deepcopy(brief_digests)},
              "canonical_source_digests": {"task-contract.yaml": contract_source_digest,
                                           "runtime/steps/BRIEF.yaml": copy.deepcopy(brief_digests),
                                           "runtime/state/source-manifest.json": content_digest(manifest)},
              "projections": {"TASK.md": task_text,
                              "metadata": metadata,
                              "INDEX": index},
              "index_valid": index_error is None,
              "index_error": index_error}
    result["receipts"] = receipt_values
    result["recovery_history"] = recovery_history
    result["projection_manifest"] = copy.deepcopy(projection_manifest)
    # The effective volatile declaration is reported, never trusted: it is read
    # from the contract plus runtime/volatile-paths.json (its own digest is an
    # ordinary INDEX entry), so a reader sees which paths this readback left
    # out of the INDEX comparison.
    result["volatile_paths"] = list(volatile)
    result["snapshot_id"] = content_digest({
        "contract": contract, "state": state, "events": events,
        "receipts": receipt_values, "source_manifest": manifest,
        "projection_manifest": projection_manifest, "index": index,
        "recovery_history": recovery_history,
    })
    result["runtime"] = {"state": copy.deepcopy(state), "events": copy.deepcopy(events)}
    journal_path = _guarded_path(
        root_path / ".mutation-journal.json", root=root_path,
        allow_missing=True, require_regular=True,
    )
    journal_needs_recovery = False
    if journal_path.is_file():
        try:
            journal_value = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            journal_needs_recovery = True
        else:
            journal_needs_recovery = not (
                isinstance(journal_value, Mapping)
                and journal_value.get("schema") == "mutation-journal"
                and journal_value.get("version") == "v1"
                and journal_value.get("phase") == "prepared"
            )
    recovery_path = _guarded_path(
        root_path / _RECOVERY, root=root_path, allow_missing=True,
        require_regular=True,
    )
    _guarded_path(recovery_path, root=root_path, allow_missing=True, require_regular=True)
    result["needs_recovery"] = recovery_path.is_file() or journal_needs_recovery
    return result


def readback_runtime(root: str | Path, *, allow_stale_index: bool = False) -> dict[str, Any]:
    """Return one coherent shared-lock snapshot of the canonical tree."""
    with file_read_lock(root):
        return _readback_runtime_unlocked(root, allow_stale_index=allow_stale_index)


def readback_child_binding(parent_root: str | Path, child_root: str | Path,
                           parent_event: Mapping[str, Any], *,
                           authorized_root: str | Path | None = None,
                           allow_stale_index: bool = False) -> dict[str, Any]:
    """Verify an active creation or attachment edge without discovery.

    The caller supplies the already-authoritative parent event and child root;
    this helper never scans compatibility metadata or follows symlinks.
    """
    parent = assert_safe_path(parent_root, allow_missing=False)
    child = assert_safe_path(child_root, allow_missing=False)
    authorized = None
    if authorized_root is not None:
        authorized = assert_safe_path(authorized_root, allow_missing=False)
        parent = assert_safe_path(parent, root=authorized, allow_missing=False)
        child = assert_safe_path(child, root=authorized, allow_missing=False)
    _guarded_path(parent, allow_missing=False)
    _guarded_path(child, allow_missing=False)
    if not parent.is_dir() or not child.is_dir() or child.parent != parent / "subtasks":
        raise PathSecurityError("child root is not a direct parent/subtasks descendant")
    if not isinstance(parent_event, Mapping):
        raise RuntimeIntegrityError("parent event is not a mapping")
    payload = parent_event.get("payload")
    if parent_event.get("event_type") not in {"CHILD_CREATED", "CHILD_ATTACHED"} or not isinstance(payload, Mapping):
        raise RuntimeIntegrityError("parent event is not CHILD_CREATED or CHILD_ATTACHED")
    child_binding = payload.get("child")
    parent_binding = payload.get("parent")
    if not isinstance(child_binding, Mapping) or not isinstance(parent_binding, Mapping):
        raise RuntimeIntegrityError("parent event has no canonical child binding")
    parent_snapshot = readback_runtime(parent, allow_stale_index=allow_stale_index)
    parent_contract = parent_snapshot["contract"]
    if parent_event.get("task_id") != parent_contract.get("task_id"):
        raise RuntimeIntegrityError("parent event identity does not match actual parent contract")
    if parent_binding.get("task_id") != parent_contract.get("task_id"):
        raise RuntimeIntegrityError("parent binding identity does not match actual parent contract")
    if sum(content_digest(event) == content_digest(parent_event)
           for event in parent_snapshot.get("events", [])) != 1:
        raise RuntimeIntegrityError("parent event is not the unique canonical event in the parent root")
    if parent_event.get("epoch") != parent_binding.get("epoch"):
        raise RuntimeIntegrityError("parent event epoch does not match its binding")
    if parent_binding.get("revision_after") != parent_binding.get("revision_before", -1) + 1:
        raise RuntimeIntegrityError("parent event revision binding is not a single CAS step")
    if active_edges(parent_snapshot["events"]).get(child_binding["task_id"]) != parent_event:
        raise RuntimeIntegrityError("not the current child edge")
    child_snapshot = readback_runtime(child)
    if authorized is not None:
        parent_relpath = parent.relative_to(authorized).as_posix()
        child_relpath = child.relative_to(authorized).as_posix()
        current = child_snapshot["contract"]
        moves = [e for e in child_snapshot["events"] if e["event_type"] in {"REPARENTED", "SUBTREE_RELOCATED"}]
        last = moves[-1] if moves else None
        recorded = (last["payload"]["new_root_relpath"] if last and last["event_type"] == "SUBTREE_RELOCATED"
                    else child_binding["root_relpath"])
        if current.get("parent_root_relpath") != parent_relpath or recorded != child_relpath:
            raise RuntimeIntegrityError("edge does not match current task locations")
    return _verify_child_creation_facts(child, parent_event, child_snapshot)


def _verify_child_creation_facts(child: Path, parent_event: Mapping[str, Any],
                                 child_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Compare immutable creation facts only. Caller must separately verify placement."""
    payload = parent_event["payload"]
    parent_binding = payload["parent"]
    child_binding = payload["child"]
    contract = child_snapshot["contract"]
    if contract.get("task_id") != child_binding.get("task_id"):
        raise RuntimeIntegrityError("child task identity does not match parent event")
    history = child_snapshot["events"]
    link = payload["parent_link_id"]
    if contract.get("parent_link_id") != link:
        raise RuntimeIntegrityError("child link is no longer current")
    if parent_event["event_type"] == "CHILD_ATTACHED":
        move = next((e for e in reversed(history) if e["event_type"] == "REPARENTED"), None)
        expected = dict(parent_task_id=parent_binding["task_id"], parent_epoch=parent_binding["epoch"],
                        parent_revision=parent_binding["revision_before"], depth=child_binding["depth"],
                        parent_root_relpath=parent_binding["root_relpath"], parent_link_id=link)
        if (not move or content_digest(move) != payload["child_event_digest"]
                or move["payload"]["new_binding"] != expected or move["actor"] != parent_event["actor"]
                or move["payload"]["to"]["root_relpath"] != child_binding["root_relpath"]
                or any(move["payload"][k] != payload[k] for k in ("operation", "request_id", "reason"))):
            raise RuntimeIntegrityError("attachment differs from child event")
        return {"binding_verified": True, "parent_link_id": link, "parent_event": dict(parent_event),
                "parent_snapshot_id": content_digest(parent_event), "child_snapshot_id": child_snapshot["snapshot_id"],
                "contract_digest": content_digest((child / "task-contract.yaml").read_bytes()),
                "created_event_digest": content_digest(history[0])}
    relocated = any(e["event_type"] == "SUBTREE_RELOCATED" for e in history)
    if relocated:
        # Compare the original edge with CREATED, not the descendant's new location.
        contract = {**contract, **_binding_snapshot(history[0]["payload"])}
    if child_binding.get("epoch") != contract.get("epoch"):
        raise RuntimeIntegrityError("child event epoch does not match child contract")
    for key in ("parent_task_id", "parent_root_relpath", "parent_link_id", "parent_epoch", "parent_revision", "depth"):
        expected = {
            "parent_task_id": parent_binding.get("task_id"),
            "parent_root_relpath": parent_binding.get("root_relpath"),
            "parent_link_id": payload.get("parent_link_id"),
            "parent_epoch": parent_binding.get("epoch"),
            "parent_revision": parent_binding.get("revision_before"),
            "depth": child_binding.get("depth"),
        }[key]
        if contract.get(key) != expected:
            raise RuntimeIntegrityError(f"child contract binding mismatch: {key}")
    child_contract_path = child / "task-contract.yaml"
    _guarded_path(child_contract_path, root=child, allow_missing=False, require_regular=True)
    contract_digest = content_digest(child_contract_path.read_bytes())
    if ((not relocated and contract_digest != child_binding.get("contract_digest"))
            or payload.get("child_contract_digest") != child_binding.get("contract_digest")):
        raise RuntimeIntegrityError("child contract digest does not match parent event")
    events = child_snapshot.get("events", [])
    if not events or events[0].get("event_type") != "CREATED":
        raise RuntimeIntegrityError("child event stream must start with CREATED")
    created = events[0]
    if created.get("task_id") != contract.get("task_id") or created.get("epoch") != contract.get("epoch"):
        raise RuntimeIntegrityError("child CREATED identity does not match child contract")
    created_payload = created.get("payload") or {}
    for key, expected in (("parent_root_relpath", parent_binding.get("root_relpath")),
                          ("parent_link_id", payload.get("parent_link_id")),
                          ("parent_task_id", parent_binding.get("task_id")),
                          ("parent_epoch", parent_binding.get("epoch")),
                          ("parent_revision", parent_binding.get("revision_before")),
                          ("depth", child_binding.get("depth"))):
        if created_payload.get(key) != expected:
            raise RuntimeIntegrityError(f"child CREATED binding mismatch: {key}")
    if created.get("actor", {}) != parent_event.get("actor", {}):
        raise RuntimeIntegrityError("parent and child actors do not agree")
    created_digest = content_digest(created)
    if created_digest != child_binding.get("created_event_digest") or created.get("source_digest") != child_binding.get("created_event_source_digest"):
        raise RuntimeIntegrityError("child CREATED digest does not match parent event")
    return {"binding_verified": True, "parent_event": copy.deepcopy(dict(parent_event)),
            "parent_link_id": payload["parent_link_id"], "parent_snapshot_id": content_digest(parent_event),
            "child_snapshot_id": child_snapshot["snapshot_id"], "contract_digest": contract_digest,
            "created_event_digest": created_digest}


snapshot_runtime = readback_runtime


__all__ = [
    "CASConflictError",
    "DuplicateEventError",
    "EventStore",
    "ImmutableEventStoreError",
    "MalformedEventError",
    "PathSecurityError",
    "ResultConflictError",
    "RuntimeErrorBase",
    "RuntimeIntegrityError",
    "StaleEpochError",
    "StateReducer",
    "assert_safe_path",
    "bootstrap_task",
    "compare_and_swap",
    "file_lock",
    "file_read_lock",
    "readback_runtime",
    "readback_child_binding",
    "reduce_events",
    "replay_events",
    "snapshot_runtime",
    "task_directory_name",
]
