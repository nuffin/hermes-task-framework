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


def legacy_repair_receipt_equivalent(prior: Mapping[str, Any], expected: Mapping[str, Any]) -> bool:
    """Match the one pre-attempt-id repair receipt shape without rewriting it.

    The compatibility path is intentionally narrower than ordinary receipt
    replay: only a repair receipt that omitted the newly-required top-level
    attempt_id may match, and the immutable operation envelope must otherwise
    be identical.  Digests are excluded because the old digest was computed
    over the old envelope; created_at is historical metadata rather than an
    operation binding.  The caller still verifies the canonical dispatch.
    """
    if (prior.get("kind") != "repair" or expected.get("kind") != "repair"
            or "attempt_id" in prior or not expected.get("attempt_id")):
        return False

    def envelope(value: Mapping[str, Any]) -> dict[str, Any]:
        normalized = {
            key: copy.deepcopy(item)
            for key, item in value.items()
            if key not in {"attempt_id", "digest", "readback_digest", "created_at"}
        }
        # These values describe the historical pre-receipt transaction.  They
        # necessarily differ when an interrupted operation is replayed with
        # the already-persisted legacy receipt in the snapshot.  The current
        # plan/CAS is validated independently; compare the rest of the
        # immutable operation envelope here.
        result = normalized.get("result")
        if isinstance(result, dict):
            result.pop("pre_receipt_snapshot_id", None)
            # The repair actor is historical operation metadata.  Recovery
            # may be retried by a different guarded process; the canonical
            # binding remains the receipt identity and dispatch source.
            result.pop("actor", None)
            result.pop("canonical_snapshot_digest", None)
            result.pop("plan_digest", None)
            write_set = result.get("write_set")
            if isinstance(write_set, list):
                for action in write_set:
                    if isinstance(action, dict):
                        # The expected CAS digest is historical input.  The
                        # replay validates the current CAS independently.
                        action.pop("expected_digest", None)
        return normalized

    return content_digest(envelope(prior)) == content_digest(envelope(expected))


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
                 artifact_refs: list[str] | None = None) -> dict[str, Any]:
    return {
        "schema": "error-result", "version": "v1", "ok": False,
        "code": code, "error_code": code, "message": message,
        "details": dict(details or {}), "artifact_refs": list(artifact_refs or []),
        "evidence": [], "write_set": [], "mutation_applied": mutation_applied,
        "readback": False, "exit_code": exit_code_for(code, requested=exit_code),
    }


__all__ = ["RECEIPT_KINDS", "ReceiptConflictError", "ReceiptError", "ReceiptIntegrityError", "ReceiptStore", "build_receipt", "error_result", "legacy_repair_receipt_equivalent"]
