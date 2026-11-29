"""Phase 3 guarded command surface.

Phase 3 keeps the Phase 2 runtime as the storage/reducer implementation and
adds the single public command registry, compatibility boundary, and CLI/API
contract.  Callers must use :class:`GuardedMutationService`; legacy writers are
never called from this package.
"""
from .registry import (
    COMMANDS,
    PHASE3_DESTRUCTIVE_OPERATIONS,
    PHASE3_TARGET_REGISTRY,
    PHASE3_WRITE_OPERATIONS,
    CommandSpec,
    command_contract,
    get_command,
    list_commands,
    validate_phase3_target,
    validate_registry,
)
from .service import GuardedMutationService, Phase3Error, error_result, invoke
from .integration import (
    AuthorizationVerifier,
    TrustedChildCreateIntegration,
    VerifiedAuthorization,
)

__all__ = [
    "COMMANDS",
    "PHASE3_DESTRUCTIVE_OPERATIONS",
    "PHASE3_TARGET_REGISTRY",
    "PHASE3_WRITE_OPERATIONS",
    "CommandSpec",
    "GuardedMutationService",
    "Phase3Error",
    "AuthorizationVerifier",
    "TrustedChildCreateIntegration",
    "VerifiedAuthorization",
    "command_contract",
    "error_result",
    "get_command",
    "invoke",
    "list_commands",
    "validate_phase3_target",
    "validate_registry",
]
