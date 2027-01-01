"""Authoritative Phase 3 command registry and machine-readable contracts."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from phase2.contracts import (
    EXIT_DOMAIN,
    EXIT_INTERNAL,
    EXIT_INVALID_REQUEST,
    EXIT_NOT_IMPLEMENTED,
)
from phase2.validator import TypedTargetRegistry, validate_typed_target
from phase2.validator import ValidationError as TargetValidationError
from schema import ValidationError as SchemaValidationError
from schema import validate

# Phase 2's default target registry intentionally exposes the complete generic
# CRUD vocabulary.  Phase 3 is a narrower service boundary: callers must name
# a capability and a task-local scope, and deletion is never inherited from
# that broad default.
PHASE3_TARGET_REGISTRY = TypedTargetRegistry({
    "file": {
        "operations": ("read", "create", "update", "append"),
        "capabilities": ("artifact.read", "artifact.write", "task.read", "task.write"),
        "scopes": ("task", "task-root", "task-runtime", "task-steps", "task-evidence"),
    },
    "directory": {
        "operations": ("read", "create", "update", "append"),
        "capabilities": ("artifact.read", "artifact.write", "task.read", "task.write"),
        "scopes": ("task", "task-root", "task-runtime", "task-steps", "task-evidence", "task-subtasks"),
    },
    "task": {
        "operations": ("read", "create", "update", "append"),
        "capabilities": ("artifact.read", "artifact.write", "task.read", "task.write"),
        "scopes": ("task", "task-root"),
    },
    "step": {
        "operations": ("read", "create", "update", "append"),
        "capabilities": ("artifact.read", "artifact.write", "task.read", "task.write"),
        "scopes": ("task", "task-root", "task-steps"),
    },
})

PHASE3_DESTRUCTIVE_OPERATIONS = frozenset({"delete"})
PHASE3_WRITE_OPERATIONS = frozenset({"create", "update", "append"})


def validate_phase3_target(target: Any) -> dict[str, Any]:
    """Validate one explicitly scoped, least-privilege service target."""
    value = validate_typed_target(target, PHASE3_TARGET_REGISTRY)
    operation = value.get("operation")
    capability = value.get("capability")
    if operation in PHASE3_DESTRUCTIVE_OPERATIONS:
        raise TargetValidationError(
            "destructive target operations require an explicit Phase 3 policy",
            "TARGET_UNAUTHORIZED",
        )
    if operation == "read" and capability not in {"artifact.read", "task.read"}:
        raise TargetValidationError(
            "read target requires a read capability", "TARGET_UNAUTHORIZED"
        )
    if operation in PHASE3_WRITE_OPERATIONS and capability not in {"artifact.write", "task.write"}:
        raise TargetValidationError(
            "mutating target requires a write capability", "TARGET_UNAUTHORIZED"
        )
    return value


@dataclass(frozen=True)
class CommandSpec:
    name: str
    args: tuple[str, ...]
    cwd: str
    mode: str
    read_paths: tuple[str, ...]
    write_paths: tuple[str, ...]
    event_type: str = ""
    receipt_kind: str = ""
    errors: tuple[str, ...] = ()
    legacy: str = "forward"
    implemented: bool = True
    query_exit_code: int | None = None
    aliases: tuple[str, ...] = ()
    cli_available: bool = True
    status: str = "IMPLEMENTED"
    idempotency: str = "result_id + canonical payload"
    projection_only: bool = False

    def contract(self) -> dict[str, Any]:
        return {
            "schema": "command-contract", "version": "v1", "command": self.name,
            "name": self.name, "aliases": list(self.aliases),
            "planned": True, "implemented": self.implemented,
            "cli_available": self.cli_available,
            "implementation": self.status,
            "args": {"positional": list(self.args), "cwd": self.cwd},
            "read_paths": list(self.read_paths), "write_paths": list(self.write_paths),
            "mode": self.mode, "errors": list(self.errors),
            "receipt_kind": self.receipt_kind, "event_type": self.event_type,
            "projection_only": self.projection_only,
            "canonical_event": not self.projection_only,
            "idempotency": self.idempotency,
            "legacy": self.legacy, "lock": self.mode == "W",
            "cas": self.mode == "W", "readback": self.implemented,
            "pre_digest": self.mode == "W", "post_digest": self.mode == "W",
            "mutation_applied": self.mode == "W" and self.implemented,
            "allowlist": [self.name],
            "input": {"args": list(self.args), "cwd": self.cwd},
            "output": {"schema": "error-result" if not self.implemented else "runtime-result", "readback": self.implemented},
            "exit_codes": {"success": 0, "domain": EXIT_DOMAIN,
                           "blocked": EXIT_DOMAIN,
                           "error": EXIT_INTERNAL,
                           "invalid_request": EXIT_INVALID_REQUEST,
                           "internal": EXIT_INTERNAL,
                           "not_implemented": EXIT_NOT_IMPLEMENTED},
            "pipeline": (["parse", "validator", "canonical_digest", "lock/CAS", "receipt", "projection", "readback"]
                         if self.mode == "W" and self.projection_only
                         else (["parse", "validator", "canonical_digest", "lock/CAS", "event", "reducer", "receipt", "projection", "readback"]
                               if self.mode == "W" else ["parse", "validator", "canonical_digest", "readback"])),
        }


_COMMON_ERRORS = (
    "SCHEMA_INVALID", "DIGEST_MISMATCH", "IDENTITY_MISMATCH", "EPOCH_CONFLICT",
    "CAS_CONFLICT", "TARGET_NOT_AUTHORIZED", "PATH_ESCAPE", "REWORK_REQUIRED",
    "BLOCKED", "RECOVERY_REQUIRED", "REPLAY_IDEMPOTENT", "REPLAY_CONFLICT", "PROVIDER_UNAVAILABLE",
    "LEGACY_ONLY", "NOT_IMPLEMENTED", "CONFIRMATION_REQUIRED", "CONFIRMATION_STALE",
    "AUTHORIZATION_UNAVAILABLE", "AUTHORIZATION_REQUIRED", "REPOSITORY_POLICY_INVALID",
    "REPOSITORY_POLICY_REQUIRED", "REPOSITORY_REQUIRED", "REPOSITORY_DETECTION_FAILED",
    "REPOSITORY_BOOTSTRAP_FAILED", "REPOSITORY_BOOTSTRAP_READBACK_FAILED",
    "REPOSITORY_IGNORE_UNREADABLE", "REPOSITORY_IGNORE_UPDATE_FAILED",
    "REPOSITORY_IGNORE_READBACK_FAILED",
    "CHILD_BINDING_CONFLICT", "CHILD_DESTINATION_CONFLICT", "APPROVAL_REQUIRED",
    "REPARENT_CYCLE", "REPARENT_PRECONDITION", "PARENT_STATE_INELIGIBLE",
)


def _spec(name: str, *, args: tuple[str, ...], mode: str, reads: tuple[str, ...], writes: tuple[str, ...] = (), event: str = "", receipt: str = "", legacy: str = "forward", implemented: bool = True, query_exit_code: int | None = None, aliases: tuple[str, ...] = (), projection_only: bool = False,
          idempotency: str = "result_id + canonical payload") -> CommandSpec:
    return CommandSpec(name, args, "task-root", mode, reads, writes, event, receipt,
                       _COMMON_ERRORS, legacy, implemented, query_exit_code, aliases,
                       implemented, "IMPLEMENTED" if implemented else "NOT_IMPLEMENTED",
                       idempotency, projection_only)


COMMANDS: dict[str, CommandSpec] = {
    # Meta commands are included so the registry and argparse surface have one
    # authoritative owner table rather than an undocumented second registry.
    "commands": _spec("commands", args=(), mode="Q", reads=(), query_exit_code=0),
    "contract": _spec("contract", args=("name",), mode="Q", reads=(), query_exit_code=0),
    "bootstrap": _spec("bootstrap", args=("task-contract", "repository-policy"), mode="W", reads=("task-contract.yaml", ".gitignore"), writes=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "TASK.md", "metadata", "INDEX", ".gitignore"), event="CREATED", receipt="bootstrap"),
    "child-create": _spec("child-create", args=("request",), mode="W", reads=("task-contract.yaml", "runtime/state.yaml", "runtime/state/events.jsonl", "subtasks/"), writes=("runtime/state/events.jsonl", "runtime/receipts/*", "runtime/state.yaml", "subtasks/<child>/"), event="CHILD_CREATED", receipt="child-create", legacy="refuse"),
    "child-create-resume": _spec("child-create-resume", args=("request",), mode="W", reads=("task-contract.yaml", "runtime/state.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "INDEX", ".child-create-journal.json", "needs_recovery.json", ".mutation-journal.json", ".mutation-recovery-history.jsonl", "subtasks/"), writes=("INDEX", ".child-create-journal.json", "needs_recovery.json", ".mutation-journal.json", ".mutation-recovery-history.jsonl", "subtasks/"), event="", receipt="", legacy="refuse", idempotency="request_digest + child-create journal"),
    "status": _spec("status", args=("task", "status"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*", "runtime/state.yaml", "TASK.md", "metadata", "INDEX"), event="DISPATCHED", receipt="execution"),
    "accept": _spec("accept", args=("task",), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="ACCEPTED", receipt="completion"),
    "reopen": _spec("reopen", args=("task",), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="REOPENED", receipt="execution"),
    "continue": _spec("continue", args=("task", "new-root", "continues-from"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("new-root/task-contract.yaml", "new-root/runtime/state/events.jsonl", "new-root/runtime/receipts/*"), event="CREATED", receipt="bootstrap"),
    "abandon": _spec("abandon", args=("task",), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="ABANDONED", receipt="execution"),
    "dispatch": _spec("dispatch", args=("task",), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="DISPATCHED", receipt="dispatch"),
    "execution-record": _spec("execution-record", args=("task", "status"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="EXECUTION_RECORDED", receipt="execution"),
    "review-record": _spec("review-record", args=("task", "decision"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="REVIEW_RECORDED", receipt="review"),
    "revision-request": _spec("revision-request", args=("task", "step", "attempt", "brief-sha", "source-artifact-digest", "review-identity"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/steps/*/BRIEF.yaml"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="REVISION_REQUESTED", receipt="revision-request"),
    "final-review": _spec("final-review", args=("task", "decision", "artifact-path", "artifact-digest", "artifact-readback-digest", "scope", "review-receipt", "reviewer-identity"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "artifact-path"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="FINAL_REVIEW_RECORDED", receipt="final-review"),
    "supersede": _spec("supersede", args=("task", "supersedes", "successor-task-id", "successor-root", "source-artifact-digest"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl", "successor/task-contract.yaml"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="SUPERSEDED", receipt="supersede"),
    "reconcile": _spec("reconcile", args=("task", "result"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), event="", receipt=""),
    "completion-check": _spec("completion-check", args=("task",), mode="Q", reads=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "runtime/state.yaml"), legacy="forward", query_exit_code=0),
    "repair-check": _spec("repair-check", args=("task",), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "repair-fill-plan": _spec("repair-fill-plan", args=("task", "operation"), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "repair-dry-run": _spec("repair-dry-run", args=("task", "plan", "digest"), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "repair-apply": _spec("repair-apply", args=("task", "plan", "plan-digest", "approval", "actor"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "INDEX", "runtime/state/projection-manifest.json", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl", "**"), writes=("INDEX", "runtime/state/projection-manifest.json", "runtime/receipts/*", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"), legacy="forward", receipt="repair", implemented=True, projection_only=True),
    "reindex": _spec("reindex", args=("task", "Q"), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "reindex-apply": _spec("reindex-apply", args=("task", "plan", "plan-digest", "approval", "actor"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*", "INDEX", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl", "**"), writes=("INDEX", "runtime/receipts/*", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"), legacy="forward", receipt="repair", implemented=True, projection_only=True),
    **{op: _spec(op, args=("request",), mode="W", reads=("**",), legacy="refuse",
                 writes=(".reparent-journal.jsonl", ".hermes-task.json", "metadata", "TASK.md", "task-contract.yaml", "runtime/state/events.jsonl",
                         "runtime/state.yaml", "runtime/receipts/*", "runtime/state/*", "INDEX", "subtasks/",
                         "README.md", "TASKS.md", "needs_recovery.json"),
                 idempotency="request_id + canonical request + source and target roots",
                 event="SUBTREE_RELOCATED" if op == "task-relocate" else "REPARENTED", receipt="reparent")
       for op in ("child-adopt", "child-move", "child-promote", "task-relocate")},
    "child-rename": _spec("child-rename", args=("request",), mode="W", reads=("**",), legacy="refuse",
                          writes=(".reparent-journal.jsonl", ".hermes-task.json", "metadata", "TASK.md", "task-contract.yaml", "runtime/state/events.jsonl",
                                  "runtime/state.yaml", "runtime/receipts/*", "runtime/state/*", "INDEX", "subtasks/",
                                  "README.md", "TASKS.md", "needs_recovery.json"),
                          idempotency="request_id + canonical request + source root",
                          event="SUBTREE_RELOCATED", receipt="child-rename"),
    "reference-migration-plan": _spec("reference-migration-plan", args=("receipt-id", "external-root"),
                                      mode="Q", reads=("runtime/receipts/*", "external-root"), query_exit_code=0),
    "reference-migrate": _spec("reference-migrate", args=("receipt-id", "external-root", "plan", "plan-digest",
                               "approval", "actor"), mode="W", reads=("runtime/receipts/*", "external-root"),
                               writes=("approved-external-targets",), legacy="refuse", projection_only=True,
                               idempotency="approved plan digest; rescan after changes"),
    "reparent-recovery-plan": _spec("reparent-recovery-plan", args=("request-id", "action"), mode="Q",
                                    reads=("**",), query_exit_code=0),
    **{op: _spec(op, args=("request-id", "plan", "plan-digest", "approval", "actor"), mode="W",
                 reads=("**",), writes=(".reparent-journal.jsonl", ".hermes-task.json", "metadata", "TASK.md", "needs_recovery.json", "task-contract.yaml",
                 "runtime/state/events.jsonl", "runtime/state.yaml", "runtime/receipts/*", "runtime/state/*",
                 "INDEX", "README.md", "TASKS.md", "subtasks/"), legacy="refuse", receipt="reparent",
                 idempotency="request_id + approved recovery observations; reject finalized transactions")
       for op in ("reparent-resume", "reparent-rollback")},
    "reparent-check": _spec("reparent-check", args=("request",), mode="Q", reads=("**",),
                             legacy="forward", query_exit_code=0),
    "describe": _spec("describe", args=("task",), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "symlink-check": _spec("symlink-check", args=("task",), mode="Q", reads=("**",), legacy="forward", query_exit_code=0),
    "source-rebaseline": _spec("source-rebaseline", args=("task", "apply", "plan", "plan-digest", "approval", "actor"), mode="W", reads=("task-contract.yaml", "runtime/state/source-manifest.json", "runtime/steps/*/BRIEF.yaml", "runtime/state/events.jsonl", "runtime/state.yaml", "runtime/receipts/*", "INDEX", "runtime/state/projection-manifest.json", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl", "**"), writes=("runtime/state/source-manifest.json", "INDEX", "runtime/receipts/*", ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl"), legacy="forward", receipt="repair", implemented=True, projection_only=True),
    "set-extension": _spec("set-extension", args=("task", "namespace", "key", "value"), mode="W", reads=(".hermes-task.json", "task-contract.yaml"), writes=("task-contract.yaml", "runtime/state/events.jsonl", "runtime/receipts/*"), legacy="refuse", implemented=False),
    "reset": _spec("reset", args=("task",), mode="W", reads=("**",), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), legacy="refuse", implemented=False),
    "run": _spec("run", args=("task", "phase"), mode="W", reads=("task-contract.yaml", "runtime/state/events.jsonl"), writes=("runtime/state/events.jsonl", "runtime/receipts/*"), legacy="refuse", implemented=False),
}


def get_command(name: str) -> CommandSpec:
    try:
        return COMMANDS[name]
    except KeyError as exc:
        raise KeyError(f"unknown Phase 3 command: {name}") from exc


def list_commands() -> tuple[str, ...]:
    return tuple(sorted(COMMANDS))


def command_contract(name: str) -> dict[str, Any]:
    return get_command(name).contract()


def validate_registry() -> tuple[str, ...]:
    """Validate every registry record against the authoritative v1 schema."""
    errors: list[str] = []
    for name in list_commands():
        try:
            validate(command_contract(name), "command-contract")
        except (TypeError, ValueError, SchemaValidationError) as exc:  # surfaced as one deterministic registry error
            errors.append(f"{name}: {exc}")
    return tuple(errors)


__all__ = [
    "COMMANDS",
    "PHASE3_DESTRUCTIVE_OPERATIONS",
    "PHASE3_TARGET_REGISTRY",
    "PHASE3_WRITE_OPERATIONS",
    "CommandSpec",
    "command_contract",
    "get_command",
    "list_commands",
    "validate_phase3_target",
    "validate_registry",
]
