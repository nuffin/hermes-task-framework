"""Shared runtime contracts used by Phase 2, Phase 3, and legacy adapters."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# 11 was used by an early prototype but is intentionally not part of the
# public contract.  Keep the values stable and central so every entrypoint
# reports the same process status for the same result code.
EXIT_SUCCESS = 0
EXIT_INVALID_REQUEST = 2
EXIT_DOMAIN = 13
EXIT_NOT_IMPLEMENTED = 69
EXIT_INTERNAL = 70

_INVALID_CODES = frozenset({
    "SCHEMA_INVALID", "IDENTITY_MISMATCH", "DIGEST_MISMATCH", "PATH_ESCAPE",
    "TARGET_NOT_AUTHORIZED", "REPLAY_CONFLICT", "EPOCH_CONFLICT", "CAS_CONFLICT",
    "REPOSITORY_POLICY_INVALID", "REPOSITORY_POLICY_REQUIRED", "REPOSITORY_REQUIRED",
})
_DOMAIN_CODES = frozenset({
    "BLOCKED", "REWORK_REQUIRED", "CLOSED_TASK", "QUARANTINED",
    "PROVIDER_UNAVAILABLE", "REPARENT_CYCLE", "REPARENT_PRECONDITION", "PARENT_STATE_INELIGIBLE",
})
_NOT_IMPLEMENTED_CODES = frozenset({"NOT_IMPLEMENTED", "LEGACY_ONLY", "LEGACY_BYPASS"})
# ``CAS_CONFLICT`` is the request's own stale expectation (expected epoch /
# revision / content / empty root versus the current state), the same class as
# ``EPOCH_CONFLICT`` and ``REPLAY_CONFLICT``: the caller re-reads and retries.
# It was grouped with the internal errors (exit 70) until v1.7.8 (TF-G13).
_INTERNAL_CODES = frozenset({"RECOVERY", "INTERNAL_ERROR"})


def exit_code_for(code: str | None, *, eligible: bool | None = None,
                  requested: int | None = None) -> int:
    """Map a result code to the one public exit-code contract.

    ``requested`` is accepted only for compatibility with old callers; the
    prototype's 11 is never propagated.
    """
    normalized = str(code or "").upper()
    if eligible is True or normalized in {"OK", "SUCCESS", "REPLAY_IDEMPOTENT"}:
        return EXIT_SUCCESS
    if normalized in _INVALID_CODES:
        return EXIT_INVALID_REQUEST
    if normalized in _NOT_IMPLEMENTED_CODES:
        return EXIT_NOT_IMPLEMENTED
    if normalized in _INTERNAL_CODES:
        return EXIT_INTERNAL
    if normalized in _DOMAIN_CODES:
        return EXIT_DOMAIN
    if requested is not None and requested not in {11}:
        return int(requested)
    return EXIT_INTERNAL


def result_exit(result: Mapping[str, Any]) -> int:
    """Return the contract exit code for a structured result."""
    if result.get("ok") is True or (result.get("error_code") is None
                                    and result.get("mutation_applied") is True):
        return EXIT_SUCCESS
    # Read-only query payloads are successful when they carry no error marker;
    # they intentionally omit mutation_applied and ok because no write ran.
    if result.get("error_code") is None and result.get("code") is None \
            and result.get("ok") is not False:
        # ... unless the report itself says otherwise: ``repair-check`` with
        # ``valid: false`` carries ``exit_code: 1`` and no ``code`` (no write
        # was refused, the tree is simply not healthy).  The report's own exit
        # code is the process status, so a shell guard (``repair-check &&
        # <writer>``) does not take an unrecoverable task for a healthy one
        # (TF-G5, v1.7.8).
        requested = result.get("exit_code")
        if isinstance(requested, int) and not isinstance(requested, bool) and requested != 11:
            return int(requested)
        return EXIT_SUCCESS
    return exit_code_for(result.get("code") or result.get("error_code"),
                         eligible=result.get("eligible"),
                         requested=result.get("exit_code"))


__all__ = [
    "EXIT_DOMAIN", "EXIT_INTERNAL", "EXIT_INVALID_REQUEST", "EXIT_NOT_IMPLEMENTED",
    "EXIT_SUCCESS", "exit_code_for", "result_exit",
]
