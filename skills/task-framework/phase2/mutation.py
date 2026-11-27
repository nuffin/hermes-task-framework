"""Guarded Phase 2 mutation service.

This service is additive and intentionally does not replace legacy task entry
points.  It performs all validation before taking the runtime writer lock and
uses the runtime event store as the state mutation boundary.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts import exit_code_for, result_exit
from .receipts import ReceiptStore, build_receipt, error_result
from .runtime import (
    CASConflictError,
    EventStore,
    MetadataIntegrityError,
    StaleEpochError,
    _atomic_write,
    assert_safe_path,
    bootstrap_task,
    content_digest,
    file_lock,
    readback_runtime,
    RuntimeIntegrityError,
)
from .validator import (
    validate_document,
    validate_policy,
    validate_typed_target,
)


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


def _actor(value: Mapping[str, Any] | None) -> dict[str, Any]:
    actor = dict(value or {})
    if not actor.get("session_id") or not actor.get("dispatch_id"):
        raise MutationRejected("IDENTITY_MISMATCH", "session_id and dispatch_id are required")
    if actor["session_id"] == actor["dispatch_id"]:
        raise MutationRejected("IDENTITY_MISMATCH", "session_id and dispatch_id must be distinct")
    return actor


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
    """Return the canonical identity/result payload used for replay checks."""
    return {
        "task_id": event.get("task_id"), "step_id": event.get("step_id"),
        "epoch": event.get("epoch"), "attempt_id": event.get("attempt_id", (event.get("payload") or {}).get("attempt_id")),
        "event_type": event.get("event_type"), "actor": event.get("actor", {}),
        "identity": event.get("identity", event.get("actor", {})),
        "evidence": event.get("evidence", (event.get("payload") or {}).get("evidence", [])),
        "payload": event.get("payload", {}),
    }


def _refresh_index(root: Path) -> None:
    entries = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p.name != "INDEX" and p.name != ".mutation-journal.json" and p.name != "needs_recovery.json" and ".runtime.lock" not in str(p) and "subtasks" not in p.relative_to(root).parts)
    contract = validate_document("task-contract", (root / "task-contract.yaml").read_text(encoding="utf-8"))
    value = {"contract_digest": content_digest(contract), "entries": entries,
             "digests": {entry: content_digest((root / entry).read_bytes()) for entry in entries}}
    from .runtime import _atomic_write
    _atomic_write(root / "INDEX", json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")


_JOURNAL = ".mutation-journal.json"
_RECOVERY = "needs_recovery.json"


def _snapshot_bytes(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.name not in {_JOURNAL, _RECOVERY}
    }


def _restore_bytes(root: Path, snapshot: Mapping[str, bytes]) -> None:
    if root.exists():
        for path in sorted(root.rglob("*"), reverse=True):
            if path.is_file() and path.name not in {_JOURNAL, _RECOVERY}:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    for relative, content in snapshot.items():
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)


def _journal(root: Path, state: Mapping[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / _JOURNAL).write_text(json.dumps(dict(state), sort_keys=True) + "\n", encoding="utf-8")


def _cleanup_new_empty_root(root: Path, *, existed_before: bool) -> None:
    """Remove only a newly-created, now-empty task root after pre-commit failure."""
    if existed_before or not root.is_dir() or root.is_symlink():
        return
    try:
        if not any(root.iterdir()):
            root.rmdir()
    except OSError:
        # Cleanup is best effort; the original mutation error and recovery
        # semantics must remain authoritative.
        return


def _transaction(root: Path, action):
    """Run a write-set with durable recovery metadata and no false success."""
    # The lease covers discovery, preflight, CAS, append, receipt, projection,
    # index refresh, and readback.  Taking it only around the final append lets
    # two writers prepare against the same snapshot and violates the single
    # task-writer contract.
    root_existed_before = root.exists()
    with file_lock(root):
        if (root / _JOURNAL).is_file() or (root / _RECOVERY).is_file():
            raise MutationRejected("BLOCKED", "task has unresolved mutation recovery state")
        before = _snapshot_bytes(root)
        event_path = root / "runtime" / "state" / "events.jsonl"
        event_before = event_path.read_bytes() if event_path.is_file() else b""
        before_digest = content_digest({relative: content_digest(content) for relative, content in before.items()})
        _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(root), "before_digest": before_digest})
        try:
            result = action()
            (root / _JOURNAL).unlink(missing_ok=True)
            (root / _RECOVERY).unlink(missing_ok=True)
            return result
        except BaseException as exc:
            event_after = event_path.read_bytes() if event_path.is_file() else b""
            if isinstance(exc, MetadataIntegrityError):
                # A malformed projection is itself durable evidence that the
                # tree cannot be trusted. Preserve every original byte, then
                # block all subsequent writes until an explicit recovery path
                # resolves the corruption.
                _restore_bytes(root, before)
                _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root), "before_digest": before_digest, "error": str(exc)})
                (root / _RECOVERY).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": str(exc)}, sort_keys=True) + "\n", encoding="utf-8")
            elif event_after == event_before:
                _restore_bytes(root, before)
                (root / _JOURNAL).unlink(missing_ok=True)
                _cleanup_new_empty_root(root, existed_before=root_existed_before)
            else:
                _journal(root, {"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root), "before_digest": before_digest, "error": str(exc)})
                (root / _RECOVERY).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": str(exc)}, sort_keys=True) + "\n", encoding="utf-8")
            raise


class MutationService:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser()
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
            if self.root.exists() and any(p.name not in {_JOURNAL, _RECOVERY} for p in self.root.iterdir()):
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

    def _mutation_readback(self) -> dict[str, Any]:
        try:
            return self.readback()
        except MetadataIntegrityError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise MutationRejected("BLOCKED", f"canonical readback failed; recovery required: {exc}") from exc

    def _mutate(self, kind: str, payload: Mapping[str, Any], *, actor: Mapping[str, Any] | None,
                expected_epoch: int | None, result_id: str | None, step_id: str | None = None,
                receipt_kind: str, attempt_id: str | None = None, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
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
            current = self._mutation_readback()
            if current.get("needs_recovery"):
                raise MutationRejected("BLOCKED", "task has needs_recovery state; repair must resolve the journal")
            contract = current["contract"]
            epoch = current["state"]["epoch"]
            if expected_epoch is not None and expected_epoch != epoch:
                raise MutationRejected("EPOCH_CONFLICT", f"expected epoch {expected_epoch}, current {epoch}")
            payload_value = dict(payload)
            if kind == "DISPATCHED" and not payload_value.get("attempt_id"):
                payload_value["attempt_id"] = "attempt-" + content_digest({
                    "task_id": contract["task_id"], "epoch": epoch,
                    "dispatch_id": actor_value.get("dispatch_id"), "session_id": actor_value.get("session_id"),
                    "process_id": actor_value.get("process_id"),
                })[:24]
                payload_value["attempt"] = {"attempt_id": payload_value["attempt_id"], "task_id": contract["task_id"],
                                             "epoch": epoch, "dispatch_id": actor_value.get("dispatch_id"),
                                             "session_id": actor_value.get("session_id"), "process_id": actor_value.get("process_id"),
                                             "actor": dict(actor_value)}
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
                        if content_digest(_replay_identity(prior)) == content_digest(_replay_identity(event)):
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
                committed_event = self.events.append(event, result_id=result_id)
            except StaleEpochError as exc:
                raise MutationRejected("EPOCH_CONFLICT", str(exc)) from exc
            except CASConflictError as exc:
                raise MutationRejected("CAS_CONFLICT", str(exc)) from exc
            committed_receipt = self.receipts.write(receipt)
            _refresh_index(self.root)
            snapshot = self.readback()
            snapshot.update({"event": committed_event, "receipt": committed_receipt})
            return snapshot
        return _transaction(self.root, commit)

    def transition(self, event_type: str, payload: Mapping[str, Any] | None = None, *, actor: Mapping[str, Any] | None = None,
                   expected_epoch: int | None = None, result_id: str | None = None, step_id: str | None = None,
                   target: Mapping[str, Any] | None = None) -> dict[str, Any]:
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
        return self._mutate(event_type, payload or {}, actor=actor, expected_epoch=expected_epoch, result_id=result_id, step_id=step_id, receipt_kind=receipt_kind, target=target)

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
                        if content_digest(_replay_identity(prior)) == content_digest(_replay_identity(event)):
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
