"""Phase 3 JSON CLI; all mutations route through GuardedMutationService."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from phase2.contracts import result_exit

try:
    from .identity import build_identity
    from .registry import command_contract, list_commands
    from .service import GuardedMutationService, error_result, invoke
except ImportError:  # direct script execution compatibility
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from phase3.identity import build_identity
    from phase3.registry import command_contract, list_commands
    from phase3.service import GuardedMutationService, error_result, invoke


def _actor(args: argparse.Namespace) -> dict[str, Any]:
    """Build the same identity used by manage_task.py and service callers."""
    explicit = (args.session_id, args.dispatch_id, args.process_id,
                args.process_start_time, args.boot_generation,
                args.provider, args.model, args.resolver)
    explicit_non_dispatch = (args.session_id, args.process_id,
                             args.process_start_time, args.boot_generation)
    if any(item is not None for item in explicit_non_dispatch) and not all(item is not None for item in explicit_non_dispatch):
        raise ValueError("explicit session/process identity requires all non-dispatch fields")
    value = build_identity(
        root=args.root,
        session_id=args.session_id,
        dispatch_id=args.dispatch_id,
        process_id=args.process_id,
        process_start_time=args.process_start_time,
        boot_generation=args.boot_generation,
        provider=args.provider,
        model=args.model,
        resolver=args.resolver,
        explicit_authorized=False,
    )
    for author_key, reviewer_key in (("author_process_id", "reviewer_process_id"),
                                     ("author_session_id", "reviewer_session_id"),
                                     ("author_dispatch_id", "reviewer_dispatch_id")):
        author = getattr(args, author_key, None)
        reviewer = getattr(args, reviewer_key, None)
        if author and reviewer and author == reviewer:
            raise ValueError(f"{author_key} and {reviewer_key} must differ")
    return value


def _typed_evidence(values: list[str]) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    for raw in values:
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("CLI evidence must be a typed JSON object") from exc
        if not isinstance(value, dict):
            raise TypeError("CLI evidence must be a typed JSON object")
        evidence.append(value)
    return evidence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="phase3", description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--authorized-root", type=Path, default=os.environ.get("HERMES_TASKS_ROOT"))
    parser.add_argument("--session-id")
    parser.add_argument("--dispatch-id")
    parser.add_argument("--process-id")
    parser.add_argument("--process-start-time", default=os.environ.get("HERMES_PROCESS_START_TIME"))
    parser.add_argument("--boot-generation", default=os.environ.get("HERMES_BOOT_GENERATION"))
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--resolver")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("commands")
    contract = sub.add_parser("contract"); contract.add_argument("name")
    p = sub.add_parser("bootstrap"); p.add_argument("contract_json"); p.add_argument("--result-id", default="bootstrap"); p.add_argument("--repository-policy", default=os.environ.get("HERMES_REPOSITORY_BOOTSTRAP_POLICY"))
    p = sub.add_parser("child-create"); p.add_argument("request_json")
    p = sub.add_parser("status"); p.add_argument("status"); p.add_argument("--reason", default=""); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id")
    sub.add_parser("describe")
    sub.add_parser("symlink-check")
    sub.add_parser("completion-check")
    p = sub.add_parser("reindex"); p.add_argument("--mode", default="Q", choices=("Q",))
    for name in ("repair-check", "repair-fill-plan"):
        sub.add_parser(name)
    p = sub.add_parser("repair-dry-run"); p.add_argument("--plan", required=True); p.add_argument("--plan-digest", required=True)
    p = sub.add_parser("repair-apply"); p.add_argument("--plan", required=True); p.add_argument("--plan-digest", required=True); p.add_argument("--approval", required=True)
    p = sub.add_parser("reindex-apply"); p.add_argument("--plan", required=True); p.add_argument("--plan-digest", required=True); p.add_argument("--approval", required=True)
    p = sub.add_parser("source-rebaseline"); p.add_argument("--apply", action="store_true"); p.add_argument("--plan"); p.add_argument("--plan-digest"); p.add_argument("--approval")
    for name in ("dispatch", "accept", "continue", "abandon", "reopen"):
        p = sub.add_parser(name); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id");
        if name in {"reopen", "continue"}: p.add_argument("--continues-from", required=True)
        if name == "continue": p.add_argument("--new-root", type=Path, required=True)
        if name == "abandon": p.add_argument("--reason", default="")
    p = sub.add_parser("execution-record"); p.add_argument("status"); p.add_argument("--evidence", action="append", default=[]); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id"); p.add_argument("--attempt-id")
    p = sub.add_parser("review-record"); p.add_argument("decision"); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id"); p.add_argument("--attempt-id"); p.add_argument("--continues-from"); p.add_argument("--step-id"); p.add_argument("--brief-sha"); p.add_argument("--source-artifact-digest"); p.add_argument("--reviewer-identity-json")
    p = sub.add_parser("revision-request"); p.add_argument("step_id"); p.add_argument("attempt_id"); p.add_argument("brief_sha"); p.add_argument("source_artifact_digest"); p.add_argument("review_identity_json"); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id")
    p = sub.add_parser("final-review"); p.add_argument("decision"); p.add_argument("--final-artifact-path", type=Path, required=True); p.add_argument("--final-artifact-digest", required=True); p.add_argument("--final-artifact-readback-digest", required=True); p.add_argument("--scope", required=True); p.add_argument("--review-receipt-id", required=True); p.add_argument("--reviewer-identity-json", required=True); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id")
    p = sub.add_parser("supersede"); p.add_argument("--supersedes", required=True); p.add_argument("--successor-task-id", required=True); p.add_argument("--successor-root", type=Path, required=True); p.add_argument("--source-artifact-digest"); p.add_argument("--expected-epoch", type=int); p.add_argument("--result-id")
    p = sub.add_parser("reconcile"); p.add_argument("result_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "commands":
        result: Any = {"commands": list(list_commands()), "exit_code": 0, "mutation_applied": False}
    elif args.command == "contract":
        try: result = command_contract(args.name)
        except KeyError as exc: result = error_result("SCHEMA_INVALID", str(exc))
    else:
        actor_commands = {"bootstrap", "child-create", "status", "dispatch", "accept", "continue",
                          "abandon", "reopen", "execution-record", "review-record",
                          "reconcile", "revision-request", "final-review", "supersede",
                          "repair-apply", "reindex-apply", "source-rebaseline"}
        actor_value = None
        if args.command in actor_commands:
            try:
                actor_value = _actor(args)
            except (TypeError, ValueError, OSError) as exc:
                result = error_result("IDENTITY_MISMATCH", str(exc), mutation_applied=False)
                print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
                return result_exit(result)
        service = GuardedMutationService(args.root, authorized_root=args.authorized_root)
        if args.command == "bootstrap":
            try:
                contract = json.loads(Path(args.contract_json).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "bootstrap", contract=contract, actor=actor_value, result_id=args.result_id, repository_policy=args.repository_policy)
        elif args.command == "child-create":
            try:
                request = json.loads(Path(args.request_json).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "child-create", request=request, actor=actor_value)
        elif args.command == "describe": result = invoke(service, "describe")
        elif args.command == "symlink-check": result = invoke(service, "symlink-check")
        elif args.command == "completion-check": result = invoke(service, "completion-check")
        elif args.command == "reindex":
            result = invoke(service, "reindex", mode=args.mode)
        elif args.command == "source-rebaseline":
            try:
                plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if args.plan else None
                approval = json.loads(Path(args.approval).read_text(encoding="utf-8")) if args.approval else None
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "source-rebaseline", apply=args.apply, plan=plan, plan_digest=args.plan_digest, approval=approval, actor=actor_value)
        elif args.command == "status": result = invoke(service, "status", new_status=args.status, actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, reason=args.reason)
        elif args.command in {"repair-check", "repair-fill-plan", "repair-dry-run", "repair-apply", "reindex-apply"}:
            try:
                plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if getattr(args, "plan", None) else None
                approval = json.loads(Path(args.approval).read_text(encoding="utf-8")) if getattr(args, "approval", None) else None
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                if args.command == "reindex-apply":
                    result = invoke(service, "reindex-apply", plan=plan, plan_digest=getattr(args, "plan_digest", None), approval=approval, actor=actor_value)
                else:
                    mode = args.command.removeprefix("repair-")
                    result = invoke(service, f"repair-{mode}", plan=plan, plan_digest=getattr(args, "plan_digest", None), approval=approval, actor=actor_value)
        elif args.command in {"dispatch", "accept", "continue"}:
            result = invoke(service, args.command, actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, continues_from=getattr(args, "continues_from", None), new_root=getattr(args, "new_root", None))
        elif args.command == "abandon":
            result = invoke(service, "abandon", actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, reason=args.reason)
        elif args.command == "reopen":
            result = invoke(service, "reopen", actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, continues_from=args.continues_from)
        elif args.command == "execution-record":
            try:
                evidence = _typed_evidence(args.evidence)
            except (TypeError, ValueError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "execution-record", status=args.status, actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, evidence=evidence, attempt_id=args.attempt_id)
        elif args.command == "review-record":
            try:
                reviewer_identity = json.loads(args.reviewer_identity_json) if args.reviewer_identity_json else None
            except (TypeError, json.JSONDecodeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "review-record", decision=args.decision, actor=actor_value, expected_epoch=args.expected_epoch, result_id=args.result_id, attempt_id=args.attempt_id, continues_from=args.continues_from, step_id=args.step_id, brief_sha=args.brief_sha, source_artifact_digest=args.source_artifact_digest, reviewer_identity=reviewer_identity)
        elif args.command == "revision-request":
            try:
                review_identity = json.loads(args.review_identity_json)
            except (TypeError, json.JSONDecodeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "revision-request", actor=actor_value, step_id=args.step_id, attempt_id=args.attempt_id, brief_sha=args.brief_sha, source_artifact_digest=args.source_artifact_digest, review_identity=review_identity, epoch=args.expected_epoch, result_id=args.result_id)
        elif args.command == "final-review":
            try:
                scope = json.loads(args.scope)
            except (TypeError, json.JSONDecodeError):
                scope = args.scope
            try:
                reviewer_identity = json.loads(args.reviewer_identity_json)
            except (TypeError, json.JSONDecodeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "final-review", decision=args.decision, actor=actor_value, final_artifact_path=args.final_artifact_path, final_artifact_digest=args.final_artifact_digest, final_artifact_readback_digest=args.final_artifact_readback_digest, scope=scope, review_receipt_id=args.review_receipt_id, reviewer_identity=reviewer_identity, expected_epoch=args.expected_epoch, result_id=args.result_id)
        elif args.command == "supersede":
            result = invoke(service, "supersede", actor=actor_value, supersedes=args.supersedes, successor_task_id=args.successor_task_id, successor_root=args.successor_root, source_artifact_digest=args.source_artifact_digest, expected_epoch=args.expected_epoch, result_id=args.result_id)
        else:
            try:
                payload = json.loads(args.result_json)
            except (json.JSONDecodeError, TypeError) as exc:
                result = error_result("SCHEMA_INVALID", str(exc))
            else:
                result = invoke(service, "reconcile", result=payload, actor=actor_value)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    return result_exit(result)


if __name__ == "__main__":
    raise SystemExit(main())
