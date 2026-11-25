"""Importable Phase 2 validation and policy primitives.

The module is deliberately read-only: it validates values and computes canonical
content digests, but never touches task artifacts, adapters, or external state.
"""
from .validator import (
    DEFAULT_TARGET_REGISTRY,
    RESULT_ERROR_CODES,
    VALIDATION_ERROR_CODES,
    ResultErrorCode,
    TargetRule,
    TypedTargetRegistry,
    ValidationError,
    ValidationErrorCode,
    ValidationResult,
    canonicalize,
    content_digest,
    validate_document,
    validate_policy,
    validate_typed_target,
)

__all__ = [
    "DEFAULT_TARGET_REGISTRY",
    "RESULT_ERROR_CODES",
    "VALIDATION_ERROR_CODES",
    "EventStore",
    "MutationRejected",
    "MutationService",
    "ReceiptStore",
    "ResultErrorCode",
    "TargetRule",
    "TypedTargetRegistry",
    "ValidationError",
    "ValidationErrorCode",
    "ValidationResult",
    "bootstrap_task",
    "build_receipt",
    "canonicalize",
    "content_digest",
    "readback_runtime",
    "reduce_events",
    "reindex",
    "reindex_query",
    "repair_check",
    "repair_dry_run",
    "repair_fill_plan",
    "replay_events",
    "validate_document",
    "validate_policy",
    "validate_typed_target",
]

from .mutation import MutationRejected, MutationService
from .receipts import ReceiptStore, build_receipt
from .repair import (
    reindex,
    reindex_query,
    repair_check,
    repair_dry_run,
    repair_fill_plan,
)
from .runtime import (
    EventStore,
    bootstrap_task,
    readback_runtime,
    reduce_events,
    replay_events,
)
