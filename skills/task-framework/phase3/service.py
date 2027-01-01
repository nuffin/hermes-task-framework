"""Phase 3 guarded mutation service.

The service is deliberately small: Phase 2 owns canonical parsing, event
replay, locking, receipts, and projections.  This layer is the only public
mutation dispatcher and enforces Phase 3 result semantics before delegation.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from phase2.contracts import EXIT_DOMAIN, exit_code_for
from phase2.mutation import EventCommittedError, MutationRejected, MutationService, _refresh_index, dispatch_attempt_binding
from phase2.repair import _canonical_snapshot, repair_apply as phase2_repair_apply, reindex as phase2_reindex
from phase2.repair import _reindex_apply_guarded, _repair_apply_guarded
from phase2.repair import repair_apply, repair_check, repair_dry_run, repair_fill_plan, reindex_query
from phase2.source_rebaseline import source_rebaseline as phase2_source_rebaseline
from phase2.source_rebaseline import source_drift, source_drift_details as _source_drift_details
from phase2.runtime import (
    MetadataIntegrityError,
    PathSecurityError,
    RuntimeIntegrityError,
    _INDEX_RECOVERY_CAPABILITY,
    _validated_step_briefs,
    _guarded_path,
    readback_runtime,
)
from phase2.repository import RepositoryPolicyError, prepare_repository
from scope import iter_scoped_paths
from symlink_policy import QUESTION, audit_task, drain_write_notes, link_note
from phase2.validator import content_digest, validate_document, validate_policy

from .identity import build_identity, record_active_process
from .registry import (
    PHASE3_DESTRUCTIVE_OPERATIONS,
    get_command,
    validate_phase3_target,
)


class Phase3Error(RuntimeError):
    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None, exit_code: int | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        self.exit_code = exit_code_for(code, requested=exit_code)
        super().__init__(message)


_REPOSITORY_POLICY_UNSET = object()


def error_result(code: str, message: str, *, mutation_applied: bool = False, exit_code: int | None = None, details: Mapping[str, Any] | None = None, artifact_refs: list[str] | None = None) -> dict[str, Any]:
    return {"schema": "error-result", "version": "v1", "ok": False, "code": code, "error_code": code, "message": message, "details": dict(details or {}), "artifact_refs": list(artifact_refs or []), "evidence": [], "write_set": [], "mutation_applied": mutation_applied, "readback": False, "exit_code": exit_code_for(code, requested=exit_code)}


def _snapshot_files(root: Path) -> dict[str, str]:
    if root.is_symlink():
        raise Phase3Error("PATH_ESCAPE", f"symlink snapshot root refused: {root}")
    if not root.exists():
        return {}
    values: dict[str, str] = {}
    for path in iter_scoped_paths(root):  # the root-level subtasks tree is pruned: child tasks snapshot themselves
        if path.is_symlink():
            continue  # links are never read here; the readback lists only the links it touched
        if path.is_file() and ".runtime.lock" not in str(path):
            values[str(path.relative_to(root))] = content_digest(path.read_bytes())
    return values


# The source-drift BLOCKED payload is built once, in
# phase2.source_rebaseline.source_drift_details, and shared with the Phase 2
# readback the child-create writer uses; _read attaches it below.
def _actor(actor: Mapping[str, Any] | None) -> dict[str, Any]:
    value = dict(actor or {})
    if not value.get("session_id"):
        raise Phase3Error("IDENTITY_MISMATCH", "session_id is required; local callers must use a local invocation provenance ID")
    required = ("process_id", "process_start_time", "boot_generation", "budget_snapshot")
    if any(not value.get(field) for field in required):
        raise Phase3Error("IDENTITY_MISMATCH", "complete process identity and budget provenance are required")
    string_fields = ("session_id", "process_id", "process_start_time", "boot_generation")
    if any(not isinstance(value.get(field), str) for field in string_fields):
        raise Phase3Error("IDENTITY_MISMATCH", "identity fields must be strings")
    if value.get("dispatch_id") is not None and not isinstance(value.get("dispatch_id"), str):
        raise Phase3Error("IDENTITY_MISMATCH", "optional dispatch_id must be a string")
    if not isinstance(value.get("budget_snapshot"), Mapping):
        raise Phase3Error("IDENTITY_MISMATCH", "budget_snapshot must be an object")
    value.setdefault("identity_source", "explicit")
    if value.get("identity_source") not in {"explicit", "manual-authorized", "resolver", "resolver-script", "config-env", "runtime-default"}:
        raise Phase3Error("IDENTITY_MISMATCH", "identity_source is invalid")
    if value.get("process_id") and value.get("reviewer_process_id") == value.get("process_id"):
        raise Phase3Error("IDENTITY_MISMATCH", "author and reviewer process identities must differ")
    for author_key, reviewer_key in (("author_process_id", "reviewer_process_id"),
                                     ("author_session_id", "reviewer_session_id"),
                                     ("author_dispatch_id", "reviewer_dispatch_id")):
        if value.get(author_key) and value.get(author_key) == value.get(reviewer_key):
            raise Phase3Error("IDENTITY_MISMATCH", f"{author_key} and {reviewer_key} must differ")
    return value


def _reviewer_identity(value: Mapping[str, Any] | None, author: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise Phase3Error("IDENTITY_MISMATCH", "reviewer identity is required")
    reviewer = dict(value)
    required = ("process_id", "process_start_time", "boot_generation", "session_id", "budget_snapshot")
    if any(not reviewer.get(field) for field in required):
        raise Phase3Error("IDENTITY_MISMATCH", "reviewer identity is incomplete")
    for field in ("process_id", "session_id", "dispatch_id"):
        if reviewer.get(field) == author.get(field):
            raise Phase3Error("IDENTITY_MISMATCH", "author and reviewer identities must differ")
    reviewer.setdefault("identity_source", "explicit")
    if reviewer["identity_source"] not in {"explicit", "manual-authorized", "resolver", "resolver-script", "config-env", "runtime-default"}:
        raise Phase3Error("IDENTITY_MISMATCH", "reviewer identity source is invalid")
    return reviewer


def _attempt_id(task_id: str, epoch: int, actor: Mapping[str, Any]) -> str:
    """Derive the immutable attempt identity at dispatch time."""
    return "attempt-" + content_digest({
        "task_id": task_id, "epoch": epoch,
        "session_id": actor.get("session_id"),
        "process_id": actor.get("process_id"),
    })[:24]


def _attempt_binding(task_id: str, epoch: int, actor: Mapping[str, Any], step_id: str | None, attempt_id: str) -> dict[str, Any]:
    return {
        "attempt_id": attempt_id, "task_id": task_id, "step_id": step_id,
        "epoch": epoch, "dispatch_id": actor.get("dispatch_id"),
        "session_id": actor.get("session_id"), "process_id": actor.get("process_id"),
        "process_start_time": actor.get("process_start_time"),
        "boot_generation": actor.get("boot_generation"), "provider": actor.get("provider"),
        "model": actor.get("model"), "actor": copy.deepcopy(dict(actor)),
    }


def _replay_matches(existing: Mapping[str, Any], *, task_id: str, epoch: int,
                    event_type: str, actor: Mapping[str, Any],
                    payload: Mapping[str, Any], step_id: str | None = None) -> bool:
    """Compare the complete canonical replay identity, not only result_id."""
    def strip_dispatch(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {key: strip_dispatch(item) for key, item in value.items() if key != "dispatch_id"}
        if isinstance(value, list):
            return [strip_dispatch(item) for item in value]
        return value

    candidate_payload = strip_dispatch(dict(payload))
    candidate = {"task_id": task_id, "step_id": step_id, "epoch": epoch,
                 "attempt_id": candidate_payload.get("attempt_id"),
                 "event_type": event_type, "actor": strip_dispatch(dict(actor)),
                 "identity": strip_dispatch(dict(actor)), "evidence": candidate_payload.get("evidence", []),
                 "payload": candidate_payload}
    prior_payload = strip_dispatch(existing.get("payload", {}))
    prior = {"task_id": existing.get("task_id"), "step_id": existing.get("step_id"),
             "epoch": existing.get("epoch"), "attempt_id": existing.get("attempt_id", prior_payload.get("attempt_id")),
             "event_type": existing.get("event_type"), "actor": strip_dispatch(existing.get("actor", {})),
             "identity": strip_dispatch(existing.get("identity", existing.get("actor", {}))),
             "evidence": existing.get("evidence", prior_payload.get("evidence", [])),
             "payload": prior_payload}
    return content_digest(prior) == content_digest(candidate)


def _validate_evidence(root: Path, evidence: list[Any], *, task_id: str, epoch: int, step_ids: tuple[str, ...] = (), attempt_id: str | None = None, identity: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Validate real, bound readback evidence before an execution commit."""
    if not evidence:
        raise Phase3Error("BLOCKED", "completion evidence is required")
    checked: list[dict[str, Any]] = []
    for item in evidence:
        if not isinstance(item, Mapping):
            raise Phase3Error("SCHEMA_INVALID", "evidence must be typed objects")
        value = dict(item)
        value.setdefault("schema", "evidence")
        value.setdefault("version", "v1")
        value.setdefault("readback_digest", value.get("digest"))
        if identity is not None:
            value.setdefault("identity", dict(identity))
        try:
            value = validate_document("evidence", value)
        except Exception as exc:
            raise Phase3Error("SCHEMA_INVALID", str(exc)) from exc
        if value["task_id"] != task_id or value["epoch"] != epoch:
            raise Phase3Error("EPOCH_CONFLICT", "evidence task/epoch does not match current execution")
        if not value.get("step_id") or (step_ids and value["step_id"] not in step_ids):
            raise Phase3Error("IDENTITY_MISMATCH", "evidence step_id is not bound to the task")
        if attempt_id is not None and value.get("attempt_id") != attempt_id:
            raise Phase3Error("IDENTITY_MISMATCH", "evidence attempt_id does not match execution attempt")
        raw_path = Path(value["path"])
        candidate = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
        cursor = raw_path if raw_path.is_absolute() else root / raw_path
        while cursor != cursor.parent:
            if cursor.is_symlink():
                raise Phase3Error("PATH_ESCAPE", "evidence symlink is not accepted")
            cursor = cursor.parent
        try:
            candidate.relative_to(root.resolve())
        except ValueError as exc:
            raise Phase3Error("PATH_ESCAPE", "evidence path escapes task root") from exc
        _guarded_path(candidate, root=root, allow_missing=True, require_regular=True)
        if not candidate.is_file():
            raise Phase3Error("BLOCKED", f"evidence path does not exist: {value['path']}")
        _guarded_path(candidate, root=root, allow_missing=False, require_regular=True)
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if digest != value["digest"] or value["readback_digest"] != digest:
            raise Phase3Error("DIGEST_MISMATCH", f"evidence digest mismatch: {value['path']}")
        if identity is not None and value.get("identity") != dict(identity):
            raise Phase3Error("IDENTITY_MISMATCH", "evidence identity does not match execution actor")
        checked.append(value)
    return checked


def _validate_target(root: Path, target: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Apply the Phase 3 target allowlist before any Phase 2 dispatch."""
    if target is None:
        return None
    try:
        value = validate_phase3_target(target)
    except ValueError as exc:
        raise Phase3Error("TARGET_NOT_AUTHORIZED", str(exc)) from exc
    raw_path = Path(value["path"]).expanduser()
    candidate = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
    cursor = raw_path if raw_path.is_absolute() else root / raw_path
    while cursor != cursor.parent:
        if cursor.is_symlink():
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "typed target symlink is not writable")
        cursor = cursor.parent
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise Phase3Error("PATH_ESCAPE", "typed target escapes task root") from exc
    if value.get("operation") in PHASE3_DESTRUCTIVE_OPERATIONS:
        raise Phase3Error("TARGET_NOT_AUTHORIZED", "destructive target operation is not allowlisted")
    return value


def _quarantine(code: str, message: str, *, value: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any]:
    """Return a read-only late-result diagnostic with no durable mutation."""
    identity = {key: value.get(key) for key in (
        "task_id", "step_id", "epoch", "attempt_id", "dispatch_id",
        "session_id", "process_id", "process_start_time", "boot_generation",
        "provider", "model", "resolver", "budget_snapshot", "task_root", "result_id")}
    return error_result(code, message, mutation_applied=False,
                        details={"quarantined": True, "read_only": True,
                                 "identity": identity, "current_state": dict(state),
                                 "diagnostic_receipt": {
                                     "schema": "receipt", "version": "v1",
                                     "kind": "recovery", "result": {
                                         "quarantined": True, "identity": identity,
                                         "reason": code,
                                     }, "durable": False}})


_BOOTSTRAP_IGNORED = frozenset({".mutation-journal.json", "needs_recovery.json", ".git", ".gitignore"})


def _root_occupied(root: Path) -> bool:
    """``bootstrap``'s emptiness rule: a root is occupied when it holds anything but
    the two recovery markers and Git's own files.  ``bootstrap`` and the
    ``continue`` replay ask the same question, so they share the one rule."""
    return root.exists() and any(p.name not in _BOOTSTRAP_IGNORED for p in root.iterdir())


class GuardedMutationService:
    """Single guarded API for canonical task mutations and read-only queries."""

    def __init__(self, root: str | Path, *, authorized_root: str | Path | None = None,
                 authorization_verifier: Callable[[Mapping[str, Any]], bool] | None = None) -> None:
        raw_root = Path(root).expanduser()
        if raw_root.is_symlink() or any(parent.is_symlink() for parent in (raw_root, *raw_root.parents)):
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "task root path contains a symlink")
        self.root = raw_root.resolve()
        if authorized_root is not None:
            raw_authorized = Path(authorized_root).expanduser()
            if raw_authorized.is_symlink() or any(parent.is_symlink() for parent in (raw_authorized, *raw_authorized.parents)):
                raise Phase3Error("TARGET_NOT_AUTHORIZED", "authorized root path contains a symlink")
            self.authorized_root = raw_authorized.resolve()
        else:
            self.authorized_root = self.root.parent
        try:
            self.root.relative_to(self.authorized_root)
        except ValueError as exc:
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "task root is outside the authorized root") from exc
        self.core = MutationService(
            self.root, authorized_root=self.authorized_root,
            authorization_verifier=authorization_verifier,
        )

    def _identity(self, actor: Mapping[str, Any] | None) -> dict[str, Any]:
        value = build_identity(root=self.root) if actor is None else _actor(actor)
        value = dict(value)
        value.setdefault("task_root", str(self.root))
        if not isinstance(value.get("task_root"), str) or not value["task_root"]:
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "actor task_root must be a non-empty path")
        raw_task_root = Path(value["task_root"]).expanduser()
        if raw_task_root.is_symlink() or any(parent.is_symlink() for parent in (raw_task_root, *raw_task_root.parents)):
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "actor task_root contains a symlink")
        if raw_task_root.resolve() != self.root:
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "actor task_root does not match service root")
        tuple_fields = ("process_id", "process_start_time", "boot_generation")
        if not all(value.get(field) for field in tuple_fields):
            raise Phase3Error("IDENTITY_MISMATCH", "complete process identity tuple is required")
        if not isinstance(value.get("budget_snapshot"), Mapping):
            raise Phase3Error("IDENTITY_MISMATCH", "budget_snapshot provenance must be an object")
        return value

    @property
    def canonical(self) -> bool:
        contract = self.root / "task-contract.yaml"
        events = self.root / "runtime" / "state" / "events.jsonl"
        try:
            _guarded_path(contract, root=self.root, allow_missing=True, require_regular=True)
            contract_is_file = contract.is_file()
            _guarded_path(events, root=self.root, allow_missing=True, require_regular=True)
            events_is_file = events.is_file()
        except PathSecurityError:
            return False
        return contract_is_file and events_is_file

    def _require_canonical(self) -> None:
        if not self.canonical:
            raise Phase3Error("LEGACY_ONLY", "legacy artifact has no Phase 3 canonical source; mutation refused")

    def _read(self, *, recovery_capability: object | None = None) -> dict[str, Any]:
        self._require_canonical()
        # This marker is under pruned task/tmp and is advisory only.
        record_active_process(self.root, {})
        allow_stale_index = recovery_capability is _INDEX_RECOVERY_CAPABILITY
        if recovery_capability is not None and not allow_stale_index:
            raise Phase3Error("SCHEMA_INVALID", "invalid stale INDEX recovery capability")
        try:
            return readback_runtime(self.root, allow_stale_index=allow_stale_index)
        except RuntimeIntegrityError as exc:
            if "canonical source drift" not in str(exc):
                raise
            # A drifted source is not a bare code: name the files, the recorded
            # and current digests, and the guarded command that re-records them.
            raise Phase3Error("BLOCKED", str(exc), details=_source_drift_details(source_drift(self.root))) from exc

    def _mark_recovery(self, error: BaseException) -> None:
        try:
            self.core.mark_recovery(error)
        except (MutationRejected, OSError, RuntimeError, ValueError, TypeError) as marker_error:
            raise Phase3Error("RECOVERY_MARKER_UNAVAILABLE", f"recovery marker unavailable: {marker_error}",
                              details={"original_error": str(error)}) from marker_error

    @staticmethod
    def _is_stale_index_error(error: BaseException) -> bool:
        # readback_runtime raises exactly this message when the INDEX projection
        # lags the task tree.
        return isinstance(error, RuntimeError) and "INDEX entries are stale" in str(error)

    def _is_drift_only(self) -> bool:
        """Canonical facts (events, receipts, contract, state, briefs) verify.

        Only then is a stale INDEX routine projection drift that a guarded
        reindex repairs.  A tampered receipt or event also surfaces as a stale
        INDEX and must still be recorded as recovery state.
        """
        try:
            _canonical_snapshot(self.root)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            return False
        return True

    def _mutation_read(self, *, recovery_capability: object | None = None) -> dict[str, Any]:
        try:
            snapshot = self._read(recovery_capability=recovery_capability)
            events = {content_digest(event): event for event in snapshot.get("events", ())}
            for receipt in snapshot.get("receipts", ()):
                source_digest = receipt.get("source_digest")
                event = events.get(source_digest) if isinstance(source_digest, str) else None
                if event is None or receipt.get("task_id") != snapshot["contract"]["task_id"]:
                    raise MetadataIntegrityError("receipt is not bound to the canonical event stream")
                if receipt.get("epoch") != event.get("epoch") or receipt.get("identity") != event.get("actor", {}):
                    raise MetadataIntegrityError("receipt identity does not match its canonical event")
            return snapshot
        except MetadataIntegrityError as exc:
            self._mark_recovery(exc)
            raise Phase3Error("BLOCKED", f"canonical readback failed; recovery required: {exc}") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, Phase3Error) and exc.details.get("reason") == "SOURCE_DRIFT":
                # The drift refusal was raised before anything was written and
                # already names the files, both digests, and the guarded
                # command that re-records them: it is an actionable refusal,
                # not a recovery condition, so no recovery facts are left
                # behind and the re-record can run at once.
                raise
            if self._is_stale_index_error(exc) and self._is_drift_only():
                # Routine drift: nothing was written and a guarded reindex
                # repairs it, so no recovery facts are left behind.
                raise Phase3Error("BLOCKED", f"canonical readback failed; INDEX entries are stale: {exc}") from exc
            self._mark_recovery(exc)
            raise Phase3Error("BLOCKED", f"canonical readback failed; recovery required: {exc}") from exc

    def _result(self, command: str, before: dict[str, str], value: Mapping[str, Any], *, mutation: bool) -> dict[str, Any]:
        result = copy.deepcopy(dict(value))
        if not mutation:
            post = _snapshot_files(self.root)
        else:
            try:
                post = _snapshot_files(self.root)
                readback = self._read()
                event = result.get("event")
                receipt = result.get("receipt")
                if result.get("rolled_back") is True:
                    # A rolled-back ``prepared`` child-create lands no event and
                    # no receipt: the strict readback above and the journal's
                    # absence are its verification.
                    if (self.root / ".child-create-journal.json").exists():
                        raise Phase3Error("BLOCKED", "rolled-back child-create journal is still open after the resume")
                else:
                    if not isinstance(event, Mapping) or not isinstance(receipt, Mapping):
                        raise Phase3Error("BLOCKED", "mutation result is missing canonical event or receipt")
                    receipt_id = receipt.get("receipt_id")
                    if not isinstance(receipt_id, str) or not receipt_id:
                        raise Phase3Error("BLOCKED", "mutation result is missing receipt identity")
                    stored = self.core.receipts.read(receipt_id)
                    if content_digest(stored) != content_digest(receipt):
                        raise Phase3Error("BLOCKED", "receipt readback does not match mutation result")
                    if (stored.get("task_id") != readback["contract"]["task_id"]
                            or stored.get("epoch") != event.get("epoch")
                            or stored.get("source_digest") != content_digest(event)
                            or stored.get("identity") != event.get("actor", {})):
                        raise Phase3Error("BLOCKED", "receipt is not bound to the canonical event")
                    if stored.get("readback_digest") != stored.get("digest"):
                        raise Phase3Error("BLOCKED", "receipt readback digest is invalid")
            except (Phase3Error, OSError, RuntimeError, ValueError, KeyError) as exc:
                try:
                    self._mark_recovery(exc)
                except Phase3Error as marker_error:
                    raise EventCommittedError(f"{exc}; {marker_error}") from exc
                raise EventCommittedError(f"mutation readback failed: {exc}") from exc
        result.update({"command": command, "pre_digest": content_digest(before), "post_digest": content_digest(post), "mutation_applied": mutation, "readback": True})
        # Links this operation really crossed: the ones the writes went through
        # (recorded by _atomic_write), not a census of the task tree.
        links = drain_write_notes()
        result.update({"symlinks": links, "symlink_notes": [link_note("write", link) for link in links],
                       "symlink_question": QUESTION if links else None})
        return result

    def bootstrap(self, contract: Mapping[str, Any], *, actor: Mapping[str, Any], steps: list[Any] | None = None, result_id: str = "bootstrap", auxiliary_dirs: list[str] | None = None, auxiliary_files: Mapping[str, str] | None = None, inbox_source: str | Path | None = None, repository_policy: str | None | object = _REPOSITORY_POLICY_UNSET) -> dict[str, Any]:
        spec = get_command("bootstrap")
        if inbox_source is not None:
            source = Path(inbox_source).expanduser()
            if source.is_symlink():
                raise Phase3Error("TARGET_NOT_AUTHORIZED", "inbox source symlink is not accepted")
            try:
                source.resolve().relative_to(self.authorized_root)
            except ValueError as exc:
                raise Phase3Error("TARGET_NOT_AUTHORIZED", "inbox source is outside the authorized root") from exc
        if _root_occupied(self.root):
            raise Phase3Error("CAS_CONFLICT", "task root is not empty")
        try:
            contract_value = validate_document("task-contract", dict(contract))
            validate_policy(contract_value)
            _validated_step_briefs(contract_value, steps)
            self._identity(actor)
        except (RuntimeError, TypeError, ValueError, KeyError) as exc:
            message = f"bootstrap validation failed: {exc}"
            code = "INVALID_BRIEF" if "INVALID_BRIEF:" in str(exc) else "SCHEMA_INVALID"
            raise Phase3Error(code, message) from exc
        if repository_policy is _REPOSITORY_POLICY_UNSET:
            repository_policy = os.environ.get("HERMES_REPOSITORY_BOOTSTRAP_POLICY")
        try:
            repository = prepare_repository(
                self.root,
                policy=repository_policy if isinstance(repository_policy, str) else None,
            )
        except RepositoryPolicyError as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        before = _snapshot_files(self.root)
        try:
            value = self.core.bootstrap(contract, steps=steps, actor=self._identity(actor), result_id=result_id, auxiliary_dirs=auxiliary_dirs, auxiliary_files=auxiliary_files, inbox_source=inbox_source)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        result = self._result(spec.name, before, value, mutation=True)
        if repository is not None:
            result["repository"] = repository.as_dict()
        return result

    def child_create(self, request: Mapping[str, Any], *, actor: Mapping[str, Any]) -> dict[str, Any]:
        """Public guarded dispatch for the canonical child-create operation."""
        spec = get_command("child-create")
        actor_value = self._identity(actor)
        self._require_canonical()
        before = _snapshot_files(self.root)
        try:
            request_value = validate_document("child-create-request", dict(request))
            value = self.core.child_create(request_value, actor=actor_value)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result(spec.name, before, value, mutation=True)

    def child_create_resume(self, request: Mapping[str, Any], *, actor: Mapping[str, Any]) -> dict[str, Any]:
        """Public guarded dispatch for the child-create journal resume."""
        spec = get_command("child-create-resume")
        actor_value = self._identity(actor)
        self._require_canonical()
        before = _snapshot_files(self.root)
        try:
            request_value = validate_document("child-create-request", dict(request))
            value = self.core.child_create_resume(request_value, actor=actor_value)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result(spec.name, before, value, mutation=True)

    def completion_check(self) -> dict[str, Any]:
        self._require_canonical()
        snapshot = self._read()
        result = self.core.completion_check(snapshot=snapshot)
        execution_events = [event for event in snapshot["events"] if event["event_type"] == "EXECUTION_RECORDED" and event.get("payload", {}).get("status", event.get("payload", {}).get("execution_state")) == "SUCCEEDED"]
        receipts = list(snapshot.get("receipts", ()))
        evidence_ok = False
        for event in execution_events:
            evidence = event.get("payload", {}).get("evidence")
            if not evidence:
                continue
            source_digest = content_digest(event)
            matching = [receipt for receipt in receipts
                        if receipt["kind"] == "execution"
                        and receipt["task_id"] == snapshot["contract"]["task_id"]
                        and receipt["epoch"] == event["epoch"]
                        and receipt["source_digest"] == source_digest
                        and receipt["result"].get("payload", {}).get("evidence") == evidence
                        and receipt.get("identity") == event.get("actor", {})]
            if matching:
                evidence_ok = True
                break
        result["eligible"] = bool(result.get("eligible") and evidence_ok)
        result["evidence_required"] = True
        result["snapshot_id"] = snapshot["snapshot_id"]
        # Query status is data-only: it never acquires a writer lock or creates
        # artifacts, but an ineligible result must still return a non-zero
        # status so shell callers cannot mistake it for completion.
        result.update({"command": "completion-check", "mode": "Q", "exit_code": 0 if result["eligible"] else EXIT_DOMAIN, "readback": True, "mutation_applied": False})
        return result

    def child_adopt(self, request, *, actor, target_authorized_root=None, target_parent=None):
        from phase2.placement import place
        return place(self, "child-adopt", request, self._identity(actor),
                     target_authorized_root=target_authorized_root, target_parent=target_parent)

    def child_move(self, request, *, actor, target_authorized_root=None, target_parent=None):
        from phase2.placement import place
        return place(self, "child-move", request, self._identity(actor),
                     target_authorized_root=target_authorized_root, target_parent=target_parent)

    def child_promote(self, request, *, actor, target_authorized_root=None, target_parent=None):
        from phase2.placement import place
        return place(self, "child-promote", request, self._identity(actor),
                     target_authorized_root=target_authorized_root, target_parent=target_parent)

    def task_relocate(self, request, *, actor, target_authorized_root=None, target_parent=None):
        from phase2.placement import place
        return place(self, "task-relocate", request, self._identity(actor),
                     target_authorized_root=target_authorized_root, target_parent=target_parent)

    def child_rename(self, request, *, actor, target_authorized_root=None, target_parent=None):
        """Guarded same-parent basename change; the edge is untouched (D46/D87)."""
        from phase2.placement import place
        return place(self, "child-rename", request, self._identity(actor),
                     target_authorized_root=target_authorized_root, target_parent=target_parent)

    def reference_migration_plan(self, **kwargs):
        from phase2.placement_references import preview
        return preview(self, **kwargs)

    def reference_migrate(self, **kwargs):
        from phase2.placement_references import apply
        return apply(self, **kwargs)

    def reparent_recovery_plan(self, **kwargs):
        from phase2.placement_recovery import preview
        return preview(self, **kwargs)

    def reparent_resume(self, **kwargs):
        from phase2.placement_recovery import recover
        return recover(self, "reparent-resume", **kwargs)

    def reparent_rollback(self, **kwargs):
        from phase2.placement_recovery import recover
        return recover(self, "reparent-rollback", **kwargs)

    def reparent_check(self, request, *, target_authorized_root=None, target_parent=None):
        from phase2.reparent import reparent_check
        return reparent_check(self.root, self.authorized_root, request,
                              target_authorized_root=target_authorized_root, target_parent=target_parent)

    def describe(self) -> dict[str, Any]:
        snapshot = self._read()
        links = list(snapshot.get("symlinks", []))
        return {"command": "describe", "code": "OK", "mode": "Q", "snapshot": snapshot,
                "symlinks": links, "symlink_notes": list(snapshot.get("symlink_notes", [])),
                "symlink_question": snapshot.get("symlink_question"),
                "evidence_links": list(snapshot.get("evidence_links", [])),
                "pre_digest": content_digest(_snapshot_files(self.root)), "post_digest": content_digest(_snapshot_files(self.root)),
                "mutation_applied": False, "readback": True, "exit_code": 0}

    def symlink_check(self) -> dict[str, Any]:
        """Explicit whole-tree symlink audit (Q): reports links, never mutates."""
        report = audit_task(self.root)
        ok = bool(report["ok"])
        return {"command": "symlink-check", "code": "OK" if ok else "PATH_ESCAPE", "mode": "Q", "ok": ok,
                "report": report, "symlinks": report["symlinks"], "rejected": report["rejected"],
                "counts": report["counts"], "scanned": report["scanned"],
                "symlink_question": QUESTION if report["symlinks"] else None,
                "mutation_applied": False, "readback": True, "write_set": [],
                "exit_code": 0 if ok else exit_code_for("PATH_ESCAPE")}

    def dispatch(self, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, payload: Mapping[str, Any] | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor)
        current = self._mutation_read()
        epoch = current["state"]["epoch"]
        supplied = (payload or {}).get("attempt_id")
        attempt_id = _attempt_id(current["contract"]["task_id"], epoch, actor_value)
        if supplied is not None and supplied != attempt_id:
            raise Phase3Error("IDENTITY_MISMATCH", "dispatch attempt_id is not derived from dispatch identity")
        author_identity = (payload or {}).get("author_identity")
        reviewer_identity = (payload or {}).get("reviewer_identity")
        if author_identity is not None and not isinstance(author_identity, Mapping):
            raise Phase3Error("IDENTITY_MISMATCH", "author_identity must be an object")
        if reviewer_identity is not None and not isinstance(reviewer_identity, Mapping):
            raise Phase3Error("IDENTITY_MISMATCH", "reviewer_identity must be an object")
        if bool(author_identity) != bool(reviewer_identity):
            raise Phase3Error("IDENTITY_MISMATCH", "author and reviewer identities must both be complete")
        if author_identity and reviewer_identity:
            _reviewer_identity(reviewer_identity, author_identity)
        step_id = (payload or {}).get("step_id")
        dispatch_payload = {**dict(payload or {}),
                            "attempt_id": attempt_id,
                            "attempt": _attempt_binding(current["contract"]["task_id"], epoch, actor_value, step_id, attempt_id)}
        if actor_value.get("dispatch_id") is not None:
            dispatch_payload["dispatch_id"] = actor_value["dispatch_id"]
        return self._transition("dispatch", "DISPATCHED", dispatch_payload, actor=actor_value, expected_epoch=expected_epoch, result_id=result_id, target=target)

    def accept(self, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self._transition("accept", "ACCEPTED", {"accepted": True}, actor=actor, expected_epoch=expected_epoch, result_id=result_id, target=target)

    def continue_task(self, *, actor: Mapping[str, Any], expected_epoch: int,
                      result_id: str | None = None, continues_from: str | None = None,
                      new_root: str | Path | None = None,
                      new_contract: Mapping[str, Any] | None = None,
                      steps: list[Any] | None = None) -> dict[str, Any]:
        """Create an independent continuation without appending to the source.

        A continuation is a new canonical task.  The source task is read once
        and never receives a CONTINUED event, receipt, projection, or state
        update.  ``reopen`` remains the explicit same-task/new-epoch operation.
        """
        actor_value = self._identity(actor)
        current = self._mutation_read()
        source = current["contract"]
        state = current["state"]
        if not new_root:
            raise Phase3Error("SCHEMA_INVALID", "continue requires a new_root; use reopen for an explicit new epoch")
        if continues_from != source["task_id"]:
            raise Phase3Error("IDENTITY_MISMATCH", "continue must bind continues_from to the source task")
        if expected_epoch != state["epoch"]:
            raise Phase3Error("EPOCH_CONFLICT", f"expected epoch {expected_epoch}, current {state['epoch']}")
        if state["execution_state"] not in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", "continue requires a terminal source task")
        if state["execution_state"] == "SUCCEEDED" and state["acceptance_state"] != "ACCEPTED":
            raise Phase3Error("BLOCKED", "a succeeded source must pass acceptance before continuation")
        if not source.get("auto_complete", False):
            raise Phase3Error("BLOCKED", "auto_complete=false requires an explicit reopen in a new epoch")
        destination = Path(new_root).expanduser().resolve()
        if destination == self.root:
            raise Phase3Error("TARGET_NOT_AUTHORIZED", "continuation root must differ from source root")
        source_digest = content_digest({"contract": source, "events": current["events"]})
        value = dict(new_contract or {})
        value.setdefault("schema", "task-contract")
        value.setdefault("version", "v1")
        value.setdefault("task_id", f"{source['task_id']}-continuation-{source_digest[:12]}")
        value.setdefault("title", f"{source.get('title', source['task_id'])} continuation")
        value.setdefault("description", source.get("description", ""))
        value["execution_state"] = "PENDING"
        value["acceptance_state"] = "PENDING"
        value["epoch"] = 0
        value.setdefault("auto_complete", bool(source.get("auto_complete", False)))
        value.setdefault("steps", list(source.get("steps", [])))
        value["continues_from"] = source["task_id"]
        value["source_task_id"] = source["task_id"]
        value["source_epoch"] = state["epoch"]
        value["source_artifact_digest"] = source_digest
        metadata = dict(value.get("metadata") or source.get("metadata") or {})
        metadata.update({"continues_from": source["task_id"], "source_epoch": state["epoch"],
                         "source_artifact_digest": source_digest})
        value["metadata"] = metadata
        if steps is None:
            source_steps = current.get("steps", {})
            if not isinstance(source_steps, Mapping):
                raise Phase3Error("SCHEMA_INVALID", "continuation requires readable structured step briefs")
            steps = [dict(brief) for brief in source_steps.values()]
        destination_service = GuardedMutationService(destination, authorized_root=self.authorized_root)
        destination_actor = dict(actor_value)
        destination_actor["task_root"] = str(destination)
        if _root_occupied(destination):
            # The continuation already landed (or something else occupies the
            # root): answer the retry from what is on disk, writing nothing.
            return self._continue_replay(destination_service, destination_actor, value=value,
                                         source_epoch=state["epoch"], source_digest=source_digest,
                                         result_id=result_id or "continuation")
        return destination_service.bootstrap(value, actor=destination_actor, steps=steps, result_id=result_id or "continuation") | {
            "command": "continue", "source_task": str(self.root), "new_root": str(destination),
            "continues_from": source["task_id"], "source_epoch": state["epoch"],
        }

    def _continue_replay(self, destination_service: "GuardedMutationService", destination_actor: Mapping[str, Any], *,
                         value: Mapping[str, Any], source_epoch: int, source_digest: str, result_id: str) -> dict[str, Any]:
        """Answer a ``continue`` whose destination root is already occupied, writing nothing.

        ``continue`` never goes through ``_transition`` (the source gets no
        event; the write is the destination's ``bootstrap``), so the retry is
        compared here with ``_transition``'s comparator (v1.7.7): the
        destination's stored ``CREATED`` event must equal the candidate this
        retry would write -- task, epoch, whole destination actor and payload
        -- and the destination contract must bind it to this source at this
        epoch with this digest.  The same continuation by the same actor under
        the same ``result_id`` is ``REPLAY_IDEMPOTENT`` (exit 0).  The same
        ``result_id`` with another actor or another binding is
        ``REPLAY_CONFLICT``; a destination that is not this continuation is
        ``CAS_CONFLICT`` naming the occupant (both exit 2).  Until v1.7.8
        every retry answered ``CAS_CONFLICT task root is not empty`` (exit 70).
        """
        destination = destination_service.root
        binding = {"continues_from": value["continues_from"], "source_task_id": value["source_task_id"],
                   "source_epoch": source_epoch, "source_artifact_digest": source_digest,
                   "task_id": value["task_id"]}
        details = {"result_id": result_id, "new_root": str(destination),
                   "continues_from": value["continues_from"], "source_epoch": source_epoch}
        try:
            snapshot = destination_service._read()
        except (Phase3Error, RuntimeError, OSError, ValueError) as exc:
            raise Phase3Error(
                "CAS_CONFLICT",
                f"continuation root is not empty and is not a canonical task: {exc}; "
                "next: repair it (repair-check), or choose another --new-root",
                details=details) from exc
        contract = snapshot["contract"]
        differing = [key for key, item in binding.items() if contract.get(key) != item]
        created = [event for event in snapshot["events"]
                   if event.get("event_type") == "CREATED"
                   and (event.get("payload") or {}).get("result_id") == result_id]
        if not created:
            if differing:
                raise Phase3Error(
                    "CAS_CONFLICT",
                    f"continuation root already holds another task (task_id {contract.get('task_id')!r}; "
                    f"differs: {', '.join(differing)}); next: choose another --new-root",
                    details={**details, "occupied_by": contract.get("task_id")})
            occupant = next(((event.get("payload") or {}).get("result_id") for event in snapshot["events"]
                             if event.get("event_type") == "CREATED"), None)
            raise Phase3Error(
                "CAS_CONFLICT",
                f"continuation root already holds the continuation created under result_id {occupant!r} "
                f"(this retry carries {result_id!r}); next: rerun with --result-id {occupant} to replay it, "
                "or choose another --new-root",
                details={**details, "occupied_by_result_id": occupant})
        envelope = {"command": "continue", "source_task": str(self.root), "new_root": str(destination),
                    "continues_from": value["continues_from"], "source_epoch": source_epoch}
        payload = {"execution_state": value["execution_state"], "acceptance_state": value["acceptance_state"],
                   "result_id": result_id}
        if not differing and len(created) == 1 and _replay_matches(
                created[0], task_id=contract["task_id"], epoch=value["epoch"], event_type="CREATED",
                actor=destination_service._identity(destination_actor), payload=payload):
            return error_result("REPLAY_IDEMPOTENT", "result_id was already committed", mutation_applied=False,
                                exit_code=0, details={**details, "task_id": contract["task_id"]}) | envelope
        raise Phase3Error(
            "REPLAY_CONFLICT",
            f"result_id already committed: {result_id} (the continuation at {destination} was created "
            "by another actor or with another binding; treat it as done, or choose another --new-root)",
            details={**details, "task_id": contract.get("task_id")})

    def supersede(self, *, actor: Mapping[str, Any], expected_epoch: int, result_id: str | None = None,
                  supersedes: str | None = None, successor_task_id: str | None = None,
                  successor_root: str | Path | None = None,
                  source_artifact_digest: str | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor)
        current = self._mutation_read()
        current_id = current["contract"]["task_id"]
        if supersedes != current_id:
            raise Phase3Error("IDENTITY_MISMATCH", "supersede must bind the replaced task")
        state = current["state"]
        if state["execution_state"] not in {"FAILED", "BLOCKED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", "supersede is prohibited for running, succeeded, or passed tasks")
        if not successor_task_id or not successor_root:
            raise Phase3Error("SCHEMA_INVALID", "supersede requires successor_task_id and successor_root")
        successor_path = Path(successor_root).expanduser()
        source_digest = content_digest({"contract": current["contract"], "events": current["events"]})
        # The successor is only inspected here, never written.  Refuse before
        # the guarded reader runs: on a root that is not a task it would leave
        # a journal and a recovery marker behind under mutation_applied=false.
        next_step = (f"bootstrap the successor at {successor_path} with a contract carrying continues_from={current_id}, "
                     f"source_task_id={current_id} and source_artifact_digest={source_digest}, "
                     "then rerun supersede with the same --result-id")
        refusal_details = {"supersedes": current_id, "successor_task_id": successor_task_id,
                           "successor_root": str(successor_path), "source_artifact_digest": source_digest,
                           "next": next_step}
        if not successor_path.is_dir():
            raise Phase3Error("BLOCKED", f"successor root does not exist: {successor_path}; supersede refused before any "
                                        f"write; next: {next_step}", details=refusal_details)
        successor_service = GuardedMutationService(successor_path, authorized_root=self.authorized_root)
        try:
            successor_service._require_canonical()
        except Phase3Error as exc:
            raise Phase3Error("BLOCKED", f"successor root has no Phase 3 canonical task: {successor_path} ({exc}); "
                                          f"supersede refused before any write; next: {next_step}",
                              details=refusal_details) from exc
        successor = successor_service._mutation_read()
        if successor["contract"].get("task_id") != successor_task_id:
            raise Phase3Error("IDENTITY_MISMATCH", "successor_task_id does not match successor contract")
        if successor["contract"].get("source_task_id") != current_id or successor["contract"].get("continues_from") != current_id:
            raise Phase3Error("IDENTITY_MISMATCH", "successor is not bound to the superseded task")
        if successor["contract"].get("source_artifact_digest") != source_digest:
            raise Phase3Error("DIGEST_MISMATCH", "successor source artifact digest does not match source task")
        if source_artifact_digest is not None and source_artifact_digest != source_digest:
            raise Phase3Error("DIGEST_MISMATCH", "source_artifact_digest does not match source task")
        payload = {"supersedes": supersedes, "successor_task_id": successor_task_id,
                   "successor_root": str(Path(successor_root).expanduser().resolve()),
                   "source_artifact_digest": source_digest}
        return self._transition("supersede", "SUPERSEDED", payload, actor=actor_value,
                                expected_epoch=expected_epoch, result_id=result_id)

    def abandon(self, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, reason: str = "", target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self._transition(
            "abandon", "ABANDONED", {"reason": reason}, actor=actor,
            expected_epoch=expected_epoch, result_id=result_id, target=target,
            recovery_capability=_INDEX_RECOVERY_CAPABILITY,
        )

    def status(self, new_status: str, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, reason: str = "", target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Compatibility status transition; TASK.md is never edited here."""
        normalized = str(new_status).lower()
        if normalized in {"active", "claimed", "in_progress", "pending_review", "pending"}:
            return self._transition("status", "DISPATCHED", {"legacy_status": normalized, "reason": reason}, actor=actor, expected_epoch=expected_epoch, result_id=result_id, target=target)
        if normalized in {"failed", "cancelled"}:
            return self._transition("status", "ABANDONED", {"legacy_status": normalized, "reason": reason}, actor=actor, expected_epoch=expected_epoch, result_id=result_id, target=target)
        if normalized == "paused":
            return self._transition("status", "BLOCKED", {"legacy_status": normalized, "reason": reason}, actor=actor, expected_epoch=expected_epoch, result_id=result_id, target=target)
        raise Phase3Error("BLOCKED", "completed/done cannot be inferred from a legacy status write")

    def reopen(self, *, actor: Mapping[str, Any], expected_epoch: int, result_id: str | None = None, continues_from: str | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not continues_from:
            raise Phase3Error("SCHEMA_INVALID", "reopen requires continues_from identity")
        payload: dict[str, Any] = {"continues_from": continues_from}
        return self._transition("reopen", "REOPENED", payload, actor=actor, expected_epoch=expected_epoch, result_id=result_id, target=target)

    def _transition(self, command: str, event_type: str, payload: Mapping[str, Any], *, actor: Mapping[str, Any], expected_epoch: int | None, result_id: str | None, target: Mapping[str, Any] | None = None, recovery_capability: object | None = None) -> dict[str, Any]:
        self._require_canonical()
        actor_value = self._identity(actor)
        target_value = _validate_target(self.root, target)
        allow_stale_index = recovery_capability is _INDEX_RECOVERY_CAPABILITY
        if recovery_capability is not None and (
                not allow_stale_index or command != "abandon" or event_type != "ABANDONED"):
            raise Phase3Error("SCHEMA_INVALID", "stale INDEX recovery is restricted to guarded abandon")
        snapshot = self._mutation_read(recovery_capability=recovery_capability)
        state = snapshot["state"]
        current = self.core.completion_check(snapshot=snapshot)
        existing = next((event for event in snapshot["events"] if event.get("payload", {}).get("result_id") == result_id), None) if result_id else None
        if existing is not None:
            contract = snapshot["contract"]
            actor_value = self._identity(actor)
            # The stored event carries the epoch it was written at.  A
            # REOPENED / CONTINUED event lands at the then-current epoch + 1
            # and is itself the write that advances the state to that epoch,
            # so once it is committed ``state["epoch"]`` already equals the
            # event's epoch (adding one again turned every same-actor reopen
            # retry into REPLAY_CONFLICT).
            event_epoch = state["epoch"]
            replay_payload = {**dict(payload), "result_id": result_id}
            if event_type == "DISPATCHED" and not replay_payload.get("attempt_id"):
                # The legacy ``status`` writers reach the DISPATCHED commit
                # without a binding and phase2 freezes its own -- deterministic
                # in task / epoch / executor -- into the stored payload.  Derive
                # the same binding for the candidate so the comparison stays
                # exact (``dispatch`` supplies its own before this call;
                # ``dispatch_id`` is excluded from the comparison on both sides
                # by ``strip_dispatch``).
                attempt = dispatch_attempt_binding(contract["task_id"], event_epoch, actor_value)
                replay_payload = {**replay_payload, "attempt_id": attempt["attempt_id"], "attempt": attempt}
            if _replay_matches(existing, task_id=contract["task_id"], epoch=event_epoch,
                               event_type=event_type, actor=actor_value, payload=replay_payload):
                return error_result("REPLAY_IDEMPOTENT", "result_id was already committed", mutation_applied=False, exit_code=0, details={"result_id": result_id})
            raise Phase3Error("REPLAY_CONFLICT", f"result_id already committed: {result_id}")
        if event_type == "DISPATCHED" and state["execution_state"] not in {"PENDING", "READY"}:
            raise Phase3Error("BLOCKED", "dispatch requires PENDING or READY execution")
        if event_type == "ABANDONED" and state["execution_state"] in {"SUCCEEDED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", "terminal task cannot be abandoned")
        if event_type == "BLOCKED" and state["execution_state"] in {"SUCCEEDED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", "terminal task cannot be blocked")
        if event_type in {"REOPENED", "CONTINUED"} and state["execution_state"] not in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", f"{command} requires a terminal execution state")
        if event_type == "CONTINUED" and payload.get("continues_from") != snapshot["contract"]["task_id"]:
            raise Phase3Error("IDENTITY_MISMATCH", "continue must bind continues_from to the current task")
        if event_type == "SUPERSEDED":
            if state["execution_state"] not in {"FAILED", "BLOCKED", "CANCELLED"}:
                raise Phase3Error("BLOCKED", "supersede is prohibited for running, succeeded, or passed tasks")
            if payload.get("supersedes") != snapshot["contract"]["task_id"]:
                raise Phase3Error("IDENTITY_MISMATCH", "supersede target does not match current task")
        if event_type == "ACCEPTED" and state["execution_state"] != "SUCCEEDED":
            raise Phase3Error("BLOCKED", "accept requires SUCCEEDED execution")
        if event_type == "ACCEPTED" and state["acceptance_state"] == "ACCEPTED":
            raise Phase3Error("BLOCKED", "task has already been accepted")
        if current.get("eligible") and snapshot["contract"].get("auto_complete", False):
            raise Phase3Error("BLOCKED", "auto-complete task is read-only; create a continuation task")
        if current.get("eligible") and event_type in {"REOPENED", "CONTINUED"} and snapshot["contract"].get("auto_complete", False):
            raise Phase3Error("BLOCKED", "auto-complete task is read-only; create a continuation task")
        if current.get("eligible") and event_type in {"DISPATCHED", "ACCEPTED"}:
            raise Phase3Error("BLOCKED", "completed task is read-only; reopen or create a continuation")
        before = _snapshot_files(self.root)
        try:
            value = self.core.transition(
                event_type, payload, actor=self._identity(actor),
                expected_epoch=expected_epoch, result_id=result_id,
                target=target_value,
                recovery_capability=recovery_capability,
            )
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result(command, before, value, mutation=True)

    def execution_record(self, status: str, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, evidence: list[Any] | None = None, attempt_id: str | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self._require_canonical()
        actor_value = self._identity(actor)
        target_value = _validate_target(self.root, target)
        status = str(status).upper()
        if status not in {"PENDING", "READY", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED", "SKIPPED", "TIMEOUT", "MAX_LOOP", "NO_MATCH", "UPSTREAM_MISSING", "NOT_IMPLEMENTED"}:
            raise Phase3Error("SCHEMA_INVALID", f"unsupported execution status: {status}")
        # Evidence is captured by the worker before this API call. Materialize
        # only those newly-created evidence files into INDEX; arbitrary
        # projection drift remains fail-closed and is never repaired here.
        try:
            current = self._read()
        except (OSError, ValueError, RuntimeError):
            if status != "SUCCEEDED" or not evidence:
                current = self._mutation_read()
            else:
                try:
                    index_path = self.root / "INDEX"
                    if index_path.is_symlink() or not index_path.is_file():
                        raise Phase3Error("PATH_ESCAPE", "INDEX snapshot path is not a regular file")
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                    indexed = set(index.get("entries", []))
                    actual = set()
                    for path in iter_scoped_paths(self.root):
                        if path.is_symlink():
                            raise Phase3Error("PATH_ESCAPE", f"symlink evidence entry refused: {path}")
                        if path.is_file() and path.name != "INDEX" and path.name not in {".mutation-journal.json", "needs_recovery.json"} and not path.name.endswith(".lock"):
                            actual.add(str(path.relative_to(self.root)))
                    missing = actual - indexed
                    evidence_paths = {str(item.get("path")) for item in evidence if isinstance(item, Mapping) and item.get("path")}
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    current = self._mutation_read()
                else:
                    if not missing or not missing.issubset(evidence_paths) or any(not item.startswith("runtime/evidence/") for item in missing):
                        current = self._mutation_read()
                    else:
                        _refresh_index(self.root)
                        try:
                            current = self._read()
                        except (OSError, ValueError, RuntimeError):
                            current = self._mutation_read()
        checked_evidence = list(evidence or [])
        current_attempt = current["state"].get("attempt_id")
        if current_attempt is None and status in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}:
            raise Phase3Error("BLOCKED", "execution result has no dispatch-bound attempt")
        if current_attempt is not None and attempt_id is None:
            attempt_id = str(current_attempt)
        if current_attempt is not None and attempt_id != current_attempt:
            raise Phase3Error("IDENTITY_MISMATCH", "execution result attempt_id is not the current dispatch attempt")
        if attempt_id is not None:
            checked_evidence = [
                ({**dict(item), "attempt_id": attempt_id} if isinstance(item, Mapping) and not item.get("attempt_id") else item)
                for item in checked_evidence
            ]
        if status == "SUCCEEDED":
            checked_evidence = _validate_evidence(self.root, checked_evidence, task_id=current["contract"]["task_id"], epoch=current["state"]["epoch"], step_ids=tuple(current["contract"].get("steps", ())), attempt_id=attempt_id, identity=actor_value)
        if result_id:
            existing = next((event for event in current["events"] if event.get("payload", {}).get("result_id") == result_id), None)
            if existing is not None:
                replay_payload = {"status": status, "evidence": checked_evidence, "result_id": result_id}
                if attempt_id:
                    replay_payload["attempt_id"] = attempt_id
                if _replay_matches(existing, task_id=current["contract"]["task_id"], epoch=current["state"]["epoch"],
                                   event_type="EXECUTION_RECORDED", actor=actor_value, payload=replay_payload):
                    return error_result("REPLAY_IDEMPOTENT", "result_id was already committed", mutation_applied=False, exit_code=0, details={"result_id": result_id})
                raise Phase3Error("REPLAY_CONFLICT", f"result_id already committed: {result_id}")
        evidence = checked_evidence
        if status in {"SKIPPED", "TIMEOUT", "MAX_LOOP", "NO_MATCH", "UPSTREAM_MISSING", "NOT_IMPLEMENTED"}:
            raise Phase3Error("BLOCKED", f"{status} cannot produce SUCCEEDED or DONE")
        execution_state = current["state"]["execution_state"]
        if status == "RUNNING" and execution_state not in {"PENDING", "READY", "RUNNING"}:
            raise Phase3Error("BLOCKED", f"RUNNING is not allowed from {execution_state}")
        if status in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"} and execution_state not in {"RUNNING", "READY"}:
            raise Phase3Error("BLOCKED", f"{status} requires a dispatched or ready execution")
        before = _snapshot_files(self.root)
        payload_evidence = list(evidence or [])
        try:
            value = self.core.record_execution(status, actor=actor_value, expected_epoch=expected_epoch, result_id=result_id, evidence=payload_evidence, attempt_id=attempt_id, target=target_value)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result("execution-record", before, value, mutation=True)

    def review_record(self, decision: str, *, actor: Mapping[str, Any], expected_epoch: int | None = None, result_id: str | None = None, attempt_id: str | None = None, continues_from: str | None = None, step_id: str | None = None, brief_sha: str | None = None, source_artifact_digest: str | None = None, reviewer_identity: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self._require_canonical()
        actor_value = self._identity(actor)
        decision = str(decision).upper()
        if decision not in {"ACCEPTED", "REJECTED", "REWORK_REQUIRED", "IN_REVIEW", "BLOCKED"}:
            raise Phase3Error("SCHEMA_INVALID", f"unsupported review decision: {decision}")
        if decision == "REWORK_REQUIRED" and not attempt_id:
            raise Phase3Error("SCHEMA_INVALID", "REWORK_REQUIRED requires attempt_id")
        if decision == "REWORK_REQUIRED" and not continues_from:
            raise Phase3Error("SCHEMA_INVALID", "REWORK_REQUIRED requires continues_from")
        snapshot = self._mutation_read()
        current_attempt = snapshot["state"].get("attempt_id")
        if current_attempt is not None and attempt_id is None:
            attempt_id = str(current_attempt)
        if current_attempt is not None and attempt_id != current_attempt:
            raise Phase3Error("IDENTITY_MISMATCH", "review attempt_id is not the current dispatch attempt")
        execution_state = snapshot["state"]["execution_state"]
        if decision == "REWORK_REQUIRED" and continues_from != snapshot["contract"]["task_id"]:
            raise Phase3Error("IDENTITY_MISMATCH", "REWORK_REQUIRED must bind continues_from to the current task")
        reviewer_value = None
        if decision == "REWORK_REQUIRED":
            if expected_epoch is None or step_id is None or not brief_sha or not source_artifact_digest:
                raise Phase3Error("SCHEMA_INVALID", "REWORK_REQUIRED requires current epoch, step, brief digest, and source artifact digest")
            if expected_epoch != snapshot["state"]["epoch"] or step_id not in snapshot["contract"].get("steps", ()):
                raise Phase3Error("EPOCH_CONFLICT", "REWORK_REQUIRED binding is not current")
            brief = self.root / "runtime" / "steps" / step_id / "BRIEF.yaml"
            try:
                _guarded_path(brief, root=self.root, allow_missing=False, require_regular=True)
            except PathSecurityError as exc:
                raise Phase3Error("DIGEST_MISMATCH", "REWORK_REQUIRED brief is not a safe regular file") from exc
            if hashlib.sha256(brief.read_bytes()).hexdigest() != brief_sha:
                raise Phase3Error("DIGEST_MISMATCH", "REWORK_REQUIRED brief digest does not match source")
            self._digest(source_artifact_digest, "source_artifact_digest")
            attempt = snapshot["state"].get("attempt", {})
            attempt_author = attempt.get("actor") or {
                key: attempt.get(key) for key in ("process_id", "session_id", "dispatch_id",
                                                   "process_start_time", "boot_generation",
                                                   "provider", "model") if attempt.get(key)
            }
            reviewer_value = _reviewer_identity(reviewer_identity, attempt_author or actor_value)
            for field in ("process_id", "session_id", "dispatch_id", "provider", "model", "resolver"):
                if reviewer_value.get(field) != actor_value.get(field):
                    raise Phase3Error("IDENTITY_MISMATCH", "reviewer identity does not match the acting reviewer")
            next_attempt_id = "attempt-" + content_digest({"prior": current_attempt, "epoch": expected_epoch, "step_id": step_id, "brief_sha": brief_sha, "source_artifact_digest": source_artifact_digest, "reviewer": reviewer_value})[:24]
        else:
            next_attempt_id = None
        if decision == "ACCEPTED" and execution_state != "SUCCEEDED":
            raise Phase3Error("BLOCKED", "ACCEPTED review requires SUCCEEDED execution")
        if decision in {"REJECTED", "REWORK_REQUIRED", "IN_REVIEW"} and execution_state not in {"PENDING", "RUNNING", "READY", "SUCCEEDED", "FAILED", "BLOCKED"}:
            raise Phase3Error("BLOCKED", f"{decision} review is not allowed from {execution_state}")
        payload: dict[str, Any] = {"decision": decision}
        if attempt_id:
            payload["attempt_id"] = attempt_id
        if continues_from:
            payload["continues_from"] = continues_from
        if reviewer_value is not None:
            payload.update({"step_id": step_id, "brief_sha": brief_sha,
                            "source_artifact_digest": source_artifact_digest,
                            "reviewer_identity": reviewer_value,
                            "next_attempt_id": next_attempt_id,
                            "revision": int(snapshot["state"].get("revision", 0)) + 1})
        if result_id:
            existing = next((event for event in self._read()["events"] if event.get("payload", {}).get("result_id") == result_id), None)
            if existing is not None:
                actor_value = self._identity(actor)
                replay_payload = {"decision": decision, **payload, "result_id": result_id}
                if attempt_id:
                    replay_payload.setdefault("attempt_id", attempt_id)
                current = self._read()
                if _replay_matches(existing, task_id=current["contract"]["task_id"], epoch=current["state"]["epoch"],
                                   event_type="REVIEW_RECORDED", actor=actor_value, payload=replay_payload):
                    return error_result("REPLAY_IDEMPOTENT", "result_id was already committed", mutation_applied=False, exit_code=0, details={"result_id": result_id})
                raise Phase3Error("REPLAY_CONFLICT", f"result_id already committed: {result_id}")
        before = _snapshot_files(self.root)
        try:
            value = self.core.record_review(decision, actor=actor_value, expected_epoch=expected_epoch, result_id=result_id, payload=payload, attempt_id=attempt_id)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result("review-record", before, value, mutation=True)

    @staticmethod
    def _digest(value: Any, field: str) -> str:
        if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise Phase3Error("SCHEMA_INVALID", f"{field} must be a lowercase SHA-256 digest")
        return value

    def revision_request(self, *, actor: Mapping[str, Any], step_id: str,
                         attempt_id: str, brief_sha: str,
                         source_artifact_digest: str,
                         review_identity: Mapping[str, Any], epoch: int | None = None,
                         result_id: str | None = None,
                         target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor)
        target_value = _validate_target(self.root, target)
        current = self._mutation_read()
        if not isinstance(review_identity, Mapping) or not review_identity:
            raise Phase3Error("IDENTITY_MISMATCH", "review_identity is required")
        review_value = dict(review_identity)
        identity_fields = ("author_process_id", "reviewer_process_id",
                           "author_session_id", "reviewer_session_id",
                           "author_dispatch_id", "reviewer_dispatch_id")
        if any(not review_value.get(field) for field in identity_fields):
            raise Phase3Error("IDENTITY_MISMATCH", "review_identity is incomplete")
        for author_key, reviewer_key in (("author_process_id", "reviewer_process_id"),
                                         ("author_session_id", "reviewer_session_id"),
                                         ("author_dispatch_id", "reviewer_dispatch_id")):
            if review_value.get(author_key) and review_value.get(author_key) == review_value.get(reviewer_key):
                raise Phase3Error("IDENTITY_MISMATCH", f"{author_key} and {reviewer_key} must differ")
        if step_id not in current["contract"].get("steps", []):
            raise Phase3Error("IDENTITY_MISMATCH", "revision step_id is not bound to the task")
        expected_epoch = current["state"]["epoch"] if epoch is None else epoch
        if expected_epoch != current["state"]["epoch"]:
            raise Phase3Error("EPOCH_CONFLICT", "revision request epoch is stale")
        if attempt_id != current["state"].get("attempt_id"):
            raise Phase3Error("IDENTITY_MISMATCH", "revision request attempt is not current")
        brief = self.root / "runtime" / "steps" / step_id / "BRIEF.yaml"
        try:
            _guarded_path(brief, root=self.root, allow_missing=False, require_regular=True)
        except PathSecurityError as exc:
            raise Phase3Error("DIGEST_MISMATCH", "revision BRIEF.yaml is not a safe regular file") from exc
        actual_brief = hashlib.sha256(brief.read_bytes()).hexdigest()
        if brief_sha != actual_brief:
            raise Phase3Error("DIGEST_MISMATCH", "brief_sha does not match immutable BRIEF.yaml")
        payload = {"task_id": current["contract"]["task_id"], "step_id": step_id,
                   "epoch": expected_epoch, "attempt_id": attempt_id,
                   "brief_sha": self._digest(brief_sha, "brief_sha"),
                   "source_artifact_digest": self._digest(source_artifact_digest, "source_artifact_digest"),
                   "review_identity": review_value}
        before = _snapshot_files(self.root)
        try:
            value = self.core._mutate("REVISION_REQUESTED", payload, actor=actor_value,
                                      expected_epoch=expected_epoch, result_id=result_id,
                                      step_id=step_id, receipt_kind="revision-request",
                                      attempt_id=attempt_id, target=target_value)
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result("revision-request", before, value, mutation=True)

    def final_review(self, decision: str, *, actor: Mapping[str, Any],
                     final_artifact_digest: str, scope: Any,
                     review_receipt_id: str, final_artifact_path: str | Path | None = None,
                     final_artifact_readback_digest: str | None = None,
                     artifact_path: str | Path | None = None,
                     readback_digest: str | None = None,
                     reviewer_identity: Mapping[str, Any] | None = None,
                     expected_epoch: int | None = None,
                     result_id: str | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor)
        current = self._mutation_read()
        decision = str(decision).upper()
        if decision not in {"ACCEPTED", "REJECTED", "BLOCKED"}:
            raise Phase3Error("SCHEMA_INVALID", f"unsupported final review decision: {decision}")
        if not review_receipt_id or not isinstance(scope, (str, list, tuple, dict)) or not scope:
            raise Phase3Error("SCHEMA_INVALID", "final review requires scope and review receipt")
        self._digest(final_artifact_digest, "final_artifact_digest")
        final_artifact_path = final_artifact_path or artifact_path
        final_artifact_readback_digest = final_artifact_readback_digest or readback_digest
        if final_artifact_path is None:
            raise Phase3Error("SCHEMA_INVALID", "final review requires final_artifact_path")
        raw_path = Path(final_artifact_path)
        candidate = (raw_path if raw_path.is_absolute() else self.root / raw_path).resolve()
        cursor = raw_path if raw_path.is_absolute() else self.root / raw_path
        while cursor != cursor.parent:
            if cursor.is_symlink():
                raise Phase3Error("PATH_ESCAPE", "final artifact symlink is not accepted")
            cursor = cursor.parent
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise Phase3Error("PATH_ESCAPE", "final artifact escapes task root") from exc
        if not candidate.is_file():
            raise Phase3Error("BLOCKED", "final artifact does not exist")
        canonical_artifact_digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        actual_readback_digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if final_artifact_digest != canonical_artifact_digest:
            raise Phase3Error("DIGEST_MISMATCH", "final artifact digest does not match canonical bytes")
        if final_artifact_readback_digest != actual_readback_digest:
            raise Phase3Error("DIGEST_MISMATCH", "final artifact readback digest does not match actual bytes")
        attempt_author = current["state"].get("attempt", {}).get("actor")
        reviewer_value = _reviewer_identity(reviewer_identity, attempt_author or actor_value)
        for field in ("process_id", "session_id", "dispatch_id", "provider", "model", "resolver"):
            if reviewer_value.get(field) != actor_value.get(field):
                raise Phase3Error("IDENTITY_MISMATCH", "reviewer identity does not match the acting reviewer")
        if isinstance(scope, Mapping):
            scope_value = dict(scope)
            if scope_value.get("task_id") not in (None, current["contract"]["task_id"]):
                raise Phase3Error("IDENTITY_MISMATCH", "final review scope task_id is not current")
            if scope_value.get("epoch") not in (None, current["state"]["epoch"]):
                raise Phase3Error("EPOCH_CONFLICT", "final review scope epoch is stale")
            scoped_steps = scope_value.get("step_ids", scope_value.get("steps"))
            if scoped_steps is not None and (not isinstance(scoped_steps, (list, tuple)) or any(step not in current["contract"].get("steps", ()) for step in scoped_steps)):
                raise Phase3Error("IDENTITY_MISMATCH", "final review scope contains an unbound step")
            if scope_value.get("review_receipt_id") not in (None, review_receipt_id):
                raise Phase3Error("IDENTITY_MISMATCH", "final review scope receipt identity mismatch")
            scope_value.setdefault("task_id", current["contract"]["task_id"])
            scope_value.setdefault("epoch", current["state"]["epoch"])
            scope_value.setdefault("review_receipt_id", review_receipt_id)
        else:
            if isinstance(scope, (list, tuple)) and any(step not in current["contract"].get("steps", ()) for step in scope):
                raise Phase3Error("IDENTITY_MISMATCH", "final review scope contains an unbound step")
            scope_value = {"task_id": current["contract"]["task_id"], "epoch": current["state"]["epoch"], "scope": copy.deepcopy(scope), "review_receipt_id": review_receipt_id}
        if not any(receipt.get("receipt_id") == review_receipt_id
                   and receipt.get("kind") == "review"
                   and receipt.get("result", {}).get("event_type") == "REVIEW_RECORDED"
                   and receipt.get("task_id") == current["contract"]["task_id"]
                   and receipt.get("epoch") == current["state"]["epoch"]
                   for receipt in self.core.receipts.list()):
            raise Phase3Error("BLOCKED", "review_receipt_id is not a current bound review receipt")
        if decision == "ACCEPTED" and current["state"]["execution_state"] != "SUCCEEDED":
            raise Phase3Error("BLOCKED", "final acceptance requires SUCCEEDED execution")
        payload = {"decision": decision, "final_artifact_digest": final_artifact_digest,
                   "final_artifact_path": str(candidate.relative_to(self.root)),
                   "final_artifact_readback_digest": actual_readback_digest,
                   "scope": scope_value, "review_receipt_id": review_receipt_id,
                   "reviewer_identity": copy.deepcopy(reviewer_value)}
        before = _snapshot_files(self.root)
        try:
            value = self.core._mutate("FINAL_REVIEW_RECORDED", payload, actor=actor_value,
                                      expected_epoch=expected_epoch, result_id=result_id,
                                      receipt_kind="final-review")
        except MutationRejected as exc:
            raise Phase3Error(exc.code, str(exc), details=exc.details) from exc
        return self._result("final-review", before, value, mutation=True)

    def reconcile(self, result: Mapping[str, Any], *, actor: Mapping[str, Any]) -> dict[str, Any]:
        self._require_canonical()
        value = dict(result)
        current = self._read()
        result_id = value.get("result_id")
        if not result_id:
            return _quarantine("SCHEMA_INVALID", "late result is missing result_id", value=value, state=current["state"])
        if "epoch" not in value:
            return _quarantine("IDENTITY_MISMATCH", "late result is missing identity: epoch", value=value, state=current["state"])
        try:
            result_epoch = int(value["epoch"])
        except (TypeError, ValueError):
            return _quarantine("EPOCH_CONFLICT", "late result epoch is not an integer", value=value, state=current["state"])
        if value.get("task_id") != current["contract"]["task_id"] or result_epoch != int(current["state"]["epoch"]):
            return _quarantine("EPOCH_CONFLICT", "late result quarantined: task or epoch is not current", value=value, state=current["state"])
        if (current["state"]["execution_state"] in {"SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}
                or current["state"]["acceptance_state"] == "ACCEPTED"):
            return _quarantine("CLOSED_TASK", "late result arrived after the task was closed", value=value, state=current["state"])
        required = ("task_id", "step_id", "attempt_id", "session_id", "process_id",
                    "process_start_time", "boot_generation", "budget_snapshot", "task_root")
        missing = [key for key in required if key not in value or value[key] is None or value[key] == ""]
        if missing:
            return _quarantine("IDENTITY_MISMATCH", f"late result is missing identity: {', '.join(missing)}", value=value, state=current["state"])
        if value["task_root"] != str(self.root):
            return _quarantine("TARGET_NOT_AUTHORIZED", "late result task_root is not canonical", value=value, state=current["state"])
        if value["step_id"] not in current["contract"].get("steps", []):
            return _quarantine("IDENTITY_MISMATCH", "late result step_id is not bound to the task", value=value, state=current["state"])
        try:
            actor_value = self._identity(actor)
        except Phase3Error as exc:
            return _quarantine(exc.code, str(exc), value=value, state=current["state"])
        for key in ("session_id", "process_id", "process_start_time", "boot_generation",
                    "budget_snapshot", "task_root"):
            if value[key] != actor_value.get(key):
                return _quarantine("IDENTITY_MISMATCH", f"late result {key} does not match actor", value=value, state=current["state"])
        current_attempt = current["state"].get("attempt_id")
        if current_attempt is not None and value["attempt_id"] != current_attempt:
            return _quarantine("IDENTITY_MISMATCH", "late result attempt_id does not match current attempt", value=value, state=current["state"])
        status = str(value.get("status", "")).upper()
        if status in {"SKIPPED", "TIMEOUT", "MAX_LOOP", "NO_MATCH", "UPSTREAM_MISSING"}:
            return _quarantine("BLOCKED", f"{status} is not successful", value=value, state=current["state"])
        try:
            if status in {"SUCCEEDED", "COMPLETED", "OK"}:
                return self.execution_record("SUCCEEDED", actor=actor, expected_epoch=result_epoch, result_id=str(result_id), evidence=list(value.get("evidence", [])), attempt_id=value.get("attempt_id"))
            if status in {"REWORK_REQUIRED", "REJECTED"}:
                return self.review_record("REWORK_REQUIRED", actor=actor, expected_epoch=result_epoch, result_id=str(result_id), attempt_id=value.get("attempt_id"), continues_from=value.get("continues_from"))
        except Phase3Error as exc:
            return _quarantine(exc.code, str(exc), value=value, state=current["state"])
        return _quarantine("BLOCKED", f"unrecognized reconcile result status: {status}", value=value, state=current["state"])

    def repair_apply(self, *, plan: Mapping[str, Any] | None = None,
                     plan_digest: str | None = None,
                     approval: Mapping[str, Any] | None = None,
                     actor: Mapping[str, Any] | None = None,
                     target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor or {})
        _validate_target(self.root, target)
        return phase2_repair_apply(
            self.root, plan=plan, plan_digest=plan_digest, approval=approval,
            actor=actor_value, authorized_root=self.authorized_root,
        )

    def reindex_apply(self, *, plan: Mapping[str, Any] | None = None,
                      plan_digest: str | None = None,
                      approval: Mapping[str, Any] | None = None,
                      actor: Mapping[str, Any] | None = None,
                      target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        actor_value = self._identity(actor or {})
        _validate_target(self.root, target)
        return phase2_reindex(
            self.root, mode="W", apply=True, plan=plan, plan_digest=plan_digest,
            approval=approval, actor=actor_value,
            authorized_root=self.authorized_root,
        )

    def repair(self, mode: str, *, operation: str = "repair-apply", plan: Mapping[str, Any] | None = None, plan_digest: str | None = None, approval: Mapping[str, Any] | None = None, actor: Mapping[str, Any] | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        def finish(value: Mapping[str, Any], command: str, mode_name: str) -> dict[str, Any]:
            result = dict(value)
            if result.get("ok") is False and result.get("code") != "OK":
                return error_result(
                    str(result.get("code", "BLOCKED")),
                    str(result.get("message", f"{command} failed")),
                    mutation_applied=False,
                    details={"command": command, "mode": mode_name, **{key: item for key, item in result.items() if key not in {"ok", "code", "message", "mutation_applied", "write_set"}}},
                )
            result.update({"command": command, "mode": mode_name,
                           "exit_code": 0 if result.get("valid", result.get("source_valid", True)) else 1})
            return result
        if mode == "check":
            report = repair_check(self.root)
            return finish(report, "repair --check", "Q")
        if mode == "fill-plan":
            if operation not in ("repair-apply", "reindex-apply"):
                raise Phase3Error("SCHEMA_INVALID", "unknown repair plan operation")
            value = repair_fill_plan(self.root, authorized_root=self.authorized_root, operation=operation)
            if value.get("ok") is False:
                return finish(value, "repair --fill-plan", "Q")
            # The plan itself is the wire payload. A query envelope would invalidate its digest.
            return value
        if mode == "dry-run":
            if plan is None or plan_digest is None:
                raise Phase3Error("SCHEMA_INVALID", "dry-run requires plan and plan_digest")
            if not isinstance(plan, Mapping):
                raise Phase3Error("SCHEMA_INVALID", "dry-run requires a plan object")
            if plan.get("authorized_root") != str(self.authorized_root):
                raise Phase3Error("TARGET_NOT_AUTHORIZED", "plan authorization root differs from service root")
            return finish(repair_dry_run(self.root, plan, plan_digest), "repair --dry-run", "Q")
        if mode == "apply":
            return self.repair_apply(
                plan=plan, plan_digest=plan_digest, approval=approval,
                actor=actor, target=target,
            )
        raise Phase3Error("SCHEMA_INVALID", f"unknown repair mode: {mode}")

    def reindex(self, *, mode: str = "Q", plan: Mapping[str, Any] | None = None, plan_digest: str | None = None, approval: Mapping[str, Any] | None = None, actor: Mapping[str, Any] | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if mode.upper() != "Q":
            return self.reindex_apply(
                plan=plan, plan_digest=plan_digest, approval=approval,
                actor=actor, target=target,
            )
        result = reindex_query(self.root)
        result.update({"command": "reindex", "mode": "Q", "exit_code": 0 if result.get("ok") else 1})
        return result

    def source_rebaseline(self, *, apply: bool = False, plan: Mapping[str, Any] | None = None,
                          plan_digest: str | None = None, approval: Mapping[str, Any] | None = None,
                          actor: Mapping[str, Any] | None = None,
                          target: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Re-record drifted step briefs into the source manifest: dry run by default, apply only with an approved plan."""
        spec = get_command("source-rebaseline")
        _validate_target(self.root, target)
        actor_value = self._identity(actor or {}) if apply else None
        result = phase2_source_rebaseline(
            self.root, apply=apply, plan=plan, plan_digest=plan_digest, approval=approval,
            actor=actor_value, authorized_root=self.authorized_root,
        )
        result.setdefault("command", spec.name)
        return result

    def legacy_refusal(self, command: str, message: str | None = None) -> dict[str, Any]:
        spec = get_command(command)
        result = error_result("NOT_IMPLEMENTED" if not spec.implemented else "LEGACY_ONLY", message or f"legacy {command} is not an independent writer; use the guarded Phase 3 API", mutation_applied=False, exit_code=1, details={"command": command, "legacy": spec.legacy})
        result["evidence"] = [f"{command} NOT_RUN"]
        return result


def invoke(service: GuardedMutationService, command: str, **kwargs: Any) -> dict[str, Any]:
    """Invoke an API method and turn all failures into unified error JSON."""
    try:
        method_name = {"execution-record": "execution_record", "review-record": "review_record", "completion-check": "completion_check", "repair-check": "repair", "repair-fill-plan": "repair", "repair-dry-run": "repair", "repair-apply": "repair_apply", "reindex-apply": "reindex_apply", "continue": "continue_task"}.get(command, command.replace("-", "_"))
        method: Callable[..., Any] = getattr(service, method_name)
        if command in {"repair-check", "repair-fill-plan", "repair-dry-run"}:
            kwargs["mode"] = command.removeprefix("repair-")
        result = method(**kwargs)
        return result
    except EventCommittedError as exc:
        return error_result("RECOVERY_REQUIRED", f"event appended; recover before retry: {exc}",
                            mutation_applied=True, details={"event_appended": True, "command": command})
    except Phase3Error as exc:
        return error_result(exc.code, str(exc), mutation_applied=False, exit_code=exc.exit_code, details=exc.details)
    except MutationRejected as exc:
        return error_result(exc.code, str(exc), mutation_applied=False, details=exc.details)
    except RepositoryPolicyError as exc:
        return error_result(exc.code, str(exc), mutation_applied=False, details=exc.details)
    except RuntimeError as exc:
        return error_result("BLOCKED", str(exc), mutation_applied=False)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return error_result("SCHEMA_INVALID", str(exc), mutation_applied=False)


__all__ = ["GuardedMutationService", "Phase3Error", "error_result", "invoke"]
