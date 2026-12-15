"""Durable, immutable Phase 2 receipts.

Receipts are a separate durable record from events.  The writer is deliberately
small and fail-closed: a repeated identical receipt is idempotent, while a
re-used identity with different content is a conflict.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from schema import RECEIPT_KINDS as _RECEIPT_KINDS, validate as _validate_schema

from .contracts import exit_code_for
from .runtime import _guarded_path, file_lock, file_read_lock
from .validator import canonicalize, content_digest

RECEIPT_KINDS = frozenset(_RECEIPT_KINDS)


class ReceiptError(RuntimeError):
    pass


class ReceiptConflictError(ReceiptError):
    pass


class ReceiptIntegrityError(ReceiptError):
    pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_receipt(*, task_id: str, epoch: int, kind: str, result: Mapping[str, Any],
                  source_digest: str, receipt_id: str | None = None,
                  step_id: str | None = None, attempt_id: str | None = None,
                  identity: Mapping[str, Any] | None = None,
                  created_at: str | None = None) -> dict[str, Any]:
    if kind not in RECEIPT_KINDS:
        raise ReceiptError(f"unsupported receipt kind: {kind}")
    if not isinstance(epoch, int) or epoch < 0:
        raise ReceiptError("epoch must be a non-negative integer")
    value: dict[str, Any] = {
        "schema": "receipt", "version": "v1",
        "receipt_id": receipt_id or f"receipt-{content_digest({'task_id': task_id, 'kind': kind, 'source_digest': source_digest})[:20]}",
        "task_id": task_id, "epoch": epoch, "kind": kind,
        "result": copy.deepcopy(dict(result)), "source_digest": source_digest,
        "created_at": created_at or _now(),
    }
    if step_id is not None:
        value["step_id"] = step_id
    if attempt_id is not None:
        value["attempt_id"] = attempt_id
    if identity is not None:
        value["identity"] = copy.deepcopy(dict(identity))
    value["digest"] = content_digest(value)
    value["readback_digest"] = value["digest"]
    return value


def _legacy_replay_contexts(replay_context: Mapping[str, Any] | None) -> tuple[Mapping[str, Any], ...]:
    """Return complete, source-bound legacy recovery contexts only."""
    if not isinstance(replay_context, Mapping):
        return ()
    contexts = replay_context.get("contexts")
    if not isinstance(contexts, (list, tuple)):
        return ()
    result: list[Mapping[str, Any]] = []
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
        if (not isinstance(context["source_digest"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", context["source_digest"])
                or not isinstance(context["attempt_id"], str)
                or not context["attempt_id"]
                or not isinstance(context["actor"], dict)
                or any(
                    not isinstance(context[field], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", context[field])
                    for field in (
                        "plan_digest", "canonical_snapshot_digest",
                        "pre_receipt_snapshot_id",
                    )
                )
                or not isinstance(context["write_set"], list)
                or not isinstance(context["evidence"], list)):
            continue
        if any(not isinstance(action, Mapping) for action in context["write_set"]):
            continue
        result.append(context)
    return tuple(result)


def _legacy_write_set_without_expected(write_set: Any) -> list[dict[str, Any]] | None:
    if not isinstance(write_set, list):
        return None
    normalized: list[dict[str, Any]] = []
    for action in write_set:
        if not isinstance(action, Mapping):
            return None
        value = copy.deepcopy(dict(action))
        value.pop("expected_digest", None)
        normalized.append(value)
    return normalized


def legacy_repair_receipt_equivalent(
    prior: Mapping[str, Any], expected: Mapping[str, Any], *,
    replay_context: Mapping[str, Any] | None = None,
) -> bool:
    """Match a pre-attempt-id receipt against one complete recovery tuple.

    Legacy replay may vary plan/snapshot identifiers, evidence, and write
    expected digests, but those values must all come from the same durable
    recovery context bound to this source event, attempt, and actor.
    """
    if (prior.get("kind") != "repair" or expected.get("kind") != "repair"
            or "attempt_id" in prior or not expected.get("attempt_id")):
        return False

    contexts = _legacy_replay_contexts(replay_context)

    def envelope(value: Mapping[str, Any]) -> dict[str, Any]:
        normalized = {
            key: copy.deepcopy(item)
            for key, item in value.items()
            if key not in {"attempt_id", "digest", "readback_digest", "created_at"}
        }
        result = normalized.get("result")
        if not isinstance(result, dict):
            return {}
        for key in (
            "plan_digest", "canonical_snapshot_digest",
            "pre_receipt_snapshot_id", "evidence",
        ):
            result.pop(key, None)
        write_set = result.get("write_set")
        normalized_write_set = _legacy_write_set_without_expected(write_set)
        if normalized_write_set is None:
            return {}
        result["write_set"] = normalized_write_set
        return normalized

    if content_digest(envelope(prior)) != content_digest(envelope(expected)):
        return False
    prior_result = prior.get("result")
    expected_result = expected.get("result")
    if not isinstance(prior_result, Mapping) or not isinstance(expected_result, Mapping):
        return False
    prior_actions = prior_result.get("write_set")
    expected_actions = expected_result.get("write_set")
    if not isinstance(prior_actions, list) or not isinstance(expected_actions, list):
        return False
    if len(prior_actions) != len(expected_actions):
        return False
    prior_shape = _legacy_write_set_without_expected(prior_actions)
    expected_shape = _legacy_write_set_without_expected(expected_actions)
    if prior_shape is None or expected_shape is None or prior_shape != expected_shape:
        return False

    expected_source = expected.get("source_digest")
    expected_attempt = expected.get("attempt_id")
    expected_actor = expected.get("identity")
    if (not isinstance(expected_source, str) or not isinstance(expected_attempt, str)
            or not isinstance(expected_actor, dict)):
        return False

    for context in contexts:
        if (context["source_digest"] != expected_source
                or context["attempt_id"] != expected_attempt
                or context["actor"] != expected_actor):
            continue
        if context["actor"] != prior_result.get("actor"):
            continue
        if (context["plan_digest"] not in {prior_result.get("plan_digest"), expected_result.get("plan_digest")}
                or context["canonical_snapshot_digest"] not in {
                    prior_result.get("canonical_snapshot_digest"),
                    expected_result.get("canonical_snapshot_digest"),
                }
                or context["pre_receipt_snapshot_id"] not in {
                    prior_result.get("pre_receipt_snapshot_id"),
                    expected_result.get("pre_receipt_snapshot_id"),
                }):
            continue
        context_shape = _legacy_write_set_without_expected(context["write_set"])
        if context_shape != expected_shape:
            continue
        prior_evidence = prior_result.get("evidence")
        expected_evidence = expected_result.get("evidence")
        if not isinstance(prior_evidence, list) or not isinstance(expected_evidence, list):
            continue
        if (prior_evidence != expected_evidence
                and prior_evidence != context["evidence"]
                and content_digest(prior_evidence) != content_digest(context["evidence"])):
            continue
        matched = True
        for prior_action, expected_action, context_action in zip(
            prior_actions, expected_actions, context["write_set"]
        ):
            if (not isinstance(prior_action, Mapping)
                    or not isinstance(expected_action, Mapping)
                    or not isinstance(context_action, Mapping)):
                matched = False
                break
            prior_digest = prior_action.get("expected_digest")
            if prior_digest not in {
                expected_action.get("expected_digest"),
                context_action.get("expected_digest"),
            }:
                matched = False
                break
        if matched:
            return True
    return False


def _check(value: Mapping[str, Any]) -> dict[str, Any]:
    required = {"schema", "version", "receipt_id", "task_id", "epoch", "kind", "result", "digest", "source_digest", "created_at"}
    missing = required - set(value)
    if missing:
        raise ReceiptIntegrityError(f"receipt missing fields: {sorted(missing)}")
    if value["schema"] != "receipt" or value["version"] != "v1":
        raise ReceiptIntegrityError("unsupported receipt schema")
    if value["kind"] not in RECEIPT_KINDS:
        raise ReceiptIntegrityError(f"unsupported receipt kind: {value['kind']}")
    try:
        _validate_schema(dict(value), "receipt")
    except (TypeError, ValueError) as exc:
        raise ReceiptIntegrityError(f"receipt schema validation failed: {exc}") from exc
    if not isinstance(value["receipt_id"], str) or not value["receipt_id"]:
        raise ReceiptIntegrityError("receipt_id must be a non-empty string")
    if not isinstance(value["task_id"], str) or not value["task_id"]:
        raise ReceiptIntegrityError("task_id must be a non-empty string")
    if not isinstance(value["epoch"], int) or isinstance(value["epoch"], bool) or value["epoch"] < 0:
        raise ReceiptIntegrityError("epoch must be a non-negative integer")
    if not isinstance(value["result"], dict):
        raise ReceiptIntegrityError("result must be an object")
    for field in ("digest", "source_digest"):
        if not isinstance(value[field], str) or not re.fullmatch(r"[0-9a-f]{64}", value[field]):
            raise ReceiptIntegrityError(f"{field} must be a lowercase SHA-256 digest")
    candidate = dict(value)
    digest_value = candidate.pop("digest")
    readback = candidate.pop("readback_digest", None)
    if content_digest(candidate) != digest_value:
        raise ReceiptIntegrityError("receipt digest mismatch")
    if readback is not None and readback != digest_value:
        raise ReceiptIntegrityError("receipt readback digest mismatch")
    if "identity" in value and not isinstance(value["identity"], dict):
        raise ReceiptIntegrityError("identity must be an object")
    result = dict(value)
    result["readback_digest"] = digest_value
    return result


class ReceiptStore:
    """Immutable receipt directory rooted at ``<task>/runtime/receipts``."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser()
        self.directory = self.root / "runtime" / "receipts"

    def _path(self, receipt_id: str) -> Path:
        if not receipt_id or "/" in receipt_id or "\\" in receipt_id or receipt_id in {".", ".."}:
            raise ReceiptError("invalid receipt_id")
        return self.directory / f"{receipt_id}.json"

    def _read_unlocked(self, receipt_id: str) -> dict[str, Any]:
        path = self._path(receipt_id)
        try:
            _guarded_path(path, root=self.root, allow_missing=False, require_regular=True)
            value = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise ReceiptIntegrityError(f"cannot read receipt {receipt_id}: {exc}") from exc
        return _check(value)

    def preflight(self, receipt: Mapping[str, Any]) -> None:
        checked = _check(receipt)
        path = self._path(str(checked["receipt_id"]))
        _guarded_path(path, root=self.root, allow_missing=True, require_regular=True)
        if path.exists():
            prior = self._read_unlocked(str(checked["receipt_id"]))
            if content_digest(prior) != content_digest(checked):
                raise ReceiptConflictError(f"receipt already exists with different content: {checked['receipt_id']}")

    def write(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        checked = _check(receipt)
        path = self._path(str(checked["receipt_id"]))
        with file_lock(self.root):
            _guarded_path(path, root=self.root, allow_missing=True, require_regular=True)
            if path.exists():
                prior = self._read_unlocked(str(checked["receipt_id"]))
                if content_digest(prior) == content_digest(checked):
                    return prior
                raise ReceiptConflictError(f"receipt already exists with different content: {checked['receipt_id']}")
            _guarded_path(path, root=self.root, allow_missing=True, require_regular=True)
            _atomic_write(path, canonicalize(checked) + "\n")
            return self._read_unlocked(str(checked["receipt_id"]))

    def read(self, receipt_id: str) -> dict[str, Any]:
        path = self._path(receipt_id)
        with file_read_lock(self.root):
            try:
                _guarded_path(path, root=self.root, allow_missing=False, require_regular=True)
                value = json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError) as exc:
                raise ReceiptIntegrityError(f"cannot read receipt {receipt_id}: {exc}") from exc
            return _check(value)

    def list(self) -> list[dict[str, Any]]:
        _guarded_path(self.directory, root=self.root, allow_missing=True)
        if not self.directory.exists():
            return []
        with file_read_lock(self.root):
            values = []
            for path in sorted(self.directory.glob("*.json")):
                try:
                    _guarded_path(path, root=self.root, allow_missing=False, require_regular=True)
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ReceiptIntegrityError(f"cannot read receipt {path.stem}: {exc}") from exc
                values.append(_check(value))
            return values



def error_result(code: str, message: str, *, mutation_applied: bool = False,
                 exit_code: int | None = None, details: Mapping[str, Any] | None = None,
                 artifact_refs: list[str] | None = None,
                 reason_code: str | None = None,
                 conflicting_paths: list[str] | None = None) -> dict[str, Any]:
    detail_value = dict(details or {})
    if code == "INVALID_BRIEF":
        reason_code = reason_code or detail_value.get("reason_code")
        conflicting_paths = conflicting_paths or detail_value.get("conflicting_paths")
        if not isinstance(reason_code, str) or not reason_code.strip():
            raise ValueError("INVALID_BRIEF requires reason_code")
        if not isinstance(conflicting_paths, list) or not conflicting_paths:
            raise ValueError("INVALID_BRIEF requires conflicting_paths")
    return {
        "schema": "error-result", "version": "v1", "ok": False,
        "code": code, "error_code": code, "reason_code": reason_code,
        "conflicting_paths": list(conflicting_paths or []), "message": message,
        "details": detail_value, "artifact_refs": list(artifact_refs or []),
        "evidence": [], "write_set": [], "mutation_applied": mutation_applied,
        "readback": False, "exit_code": exit_code_for(code, requested=exit_code),
    }


__all__ = ["RECEIPT_KINDS", "ReceiptConflictError", "ReceiptError", "ReceiptIntegrityError", "ReceiptStore", "build_receipt", "error_result", "legacy_repair_receipt_equivalent"]
