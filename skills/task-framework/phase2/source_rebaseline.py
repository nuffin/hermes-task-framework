"""Guarded source-manifest rebaseline (``source-rebaseline``).

``runtime/state/source-manifest.json`` records the digest of every canonical
source: the contract and one brief per contract step.  When a maintainer rules
that a later edit to a step brief is authoritative, the manifest has to be
re-recorded from the current bytes; until then every canonical readback is
refused with ``canonical source drift detected`` and no guarded writer runs.
This module is the one guarded path for that re-record.  It follows the guarded
repair sequence (preflight, dry-run plan, approval, journal, write, strict
readback, cleanup) in a single process and never touches ``task-contract.yaml``:
contract drift is refused because a contract change has a different owner.

An apply that stops between its first journal write and its journal cleanup
leaves that journal open.  The dry run then answers ``PENDING_JOURNAL`` and
``--apply --plan-digest <the journal's digest>`` finishes the same plan instead
of planning again: a ``prepared`` journal re-runs the writes from the sources it
recorded, a ``written`` journal (or a failed one that already carries the
readback evidence) verifies the tree against that evidence and only writes the
receipt.  ``repair-apply`` never takes such a journal over.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .receipts import ReceiptStore, build_receipt
from .repair import (
    _JOURNAL,
    _RECOVERY,
    _actor_complete,
    _approval_ok,
    _digest_path,
    _plan_receipt_path,
    _prepare_authorized_paths,
    _preserve_recovery_record,
    _read_json_object,
    _record_apply_failure,
    _repair_receipt_source,
    _repair_receipt_stem,
    _recovery_value,
    _validate_root,
)
from .runtime import (
    _SOURCE_MANIFEST,
    EventStore,
    PathSecurityError,
    RuntimeIntegrityError,
    _INDEX_RECOVERY_REASON,
    _atomic_write,
    _index_value,
    _initial_state,
    _read_contract,
    _read_projection_manifest,
    _readback_runtime_unlocked,
    _source_manifest_value,
    _state_document,
    file_lock,
    reduce_events,
)
from .validator import canonicalize, content_digest, validate_document

OPERATION = "source-rebaseline"
SCOPE = "canonical-sources"
MANIFEST_PATH = "runtime/state/source-manifest.json"
CONTRACT_PATH = "task-contract.yaml"
REBASELINABLE_PREFIX = "runtime/steps/"
REBASELINABLE_SUFFIX = "/BRIEF.yaml"
NEXT_COMMAND = "source-rebaseline"
PENDING_JOURNAL = "PENDING_JOURNAL"
# The journal phases of this command that ``--apply`` resumes.  ``needs_recovery``
# is what a failed apply leaves behind; its journal still records what was written.
_RESUME_PHASES = ("prepared", "written", "needs_recovery")
# The two projections an apply writes, in the order the journal's readback evidence lists them.
_EVIDENCE_PATHS = ("runtime/state/source-manifest.json", "INDEX")
_BLOCKED = {"ok": False, "code": "BLOCKED", "mutation_applied": False, "readback": False, "write_set": []}
# A strict readback that finds the INDEX stale gets this many rounds before the
# apply fails: the first round is the ordinary readback, each further round
# re-runs the plan's own rebuild-index (or, without it, only re-reads) after a
# short pause that lets a concurrent writer settle.
_INDEX_RETRY_ROUNDS = 3
_INDEX_RETRY_DELAY_S = 0.5


def _plan_rebuilds_index(write_set: list[dict[str, Any]]) -> bool:
    """Whether the plan's write_set contains the rebuild-index action.

    Only then does the apply own the INDEX: rebuilding it from the current tree
    on a stale strict readback is finishing the plan's own action, not a new
    write.  A plan without rebuild-index never gets the INDEX rewritten here.
    """
    return any(isinstance(item, Mapping) and item.get("action") == "rebuild-index"
               for item in write_set)


def _is_index_stale_error(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeIntegrityError) and str(exc).startswith(_INDEX_RECOVERY_REASON)


def _strict_readback_with_index_retry(
    path: Path, contract: Mapping[str, Any], *, may_rebuild: bool,
    on_rebuild: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Strict readback that outlives one concurrent write instead of failing.

    Between the INDEX write and the readback another process may rewrite an
    INDEXed file (a queue heartbeat, a ledger), which made every strict readback
    of a task with a long-running writer a lottery.  When rebuild-index is in
    the plan's write_set, each stale round rebuilds the INDEX from the current
    tree — the plan's own action — and re-reads, up to ``_INDEX_RETRY_ROUNDS``
    rounds with ``_INDEX_RETRY_DELAY_S`` between them; ``on_rebuild`` receives
    the new INDEX digest so the journal's evidence stays truthful.  Without
    rebuild-index nothing is written here: only entry-set differences (a writer
    settling, an entry appearing or vanishing) are waited out; a pure digest
    mismatch fails at once because waiting cannot repair bytes this plan does
    not own.  The final failure still carries the differing paths in its
    message, and fail-closed semantics are unchanged: no rollback, no evidence
    deleted.
    """
    for attempt in range(_INDEX_RETRY_ROUNDS):
        try:
            return _readback_runtime_unlocked(path)
        except RuntimeIntegrityError as exc:
            if not _is_index_stale_error(exc) or attempt == _INDEX_RETRY_ROUNDS - 1:
                raise
            if not may_rebuild:
                details = getattr(exc, "index_stale_details", None)
                if (isinstance(details, dict) and not details.get("missing_from_index")
                        and not details.get("in_index_not_on_tree")):
                    raise
            time.sleep(_INDEX_RETRY_DELAY_S)
            if may_rebuild:
                index = canonicalize(_index_value(path, contract)) + "\n"
                _atomic_write(path / "INDEX", index)
                if on_rebuild is not None:
                    on_rebuild(content_digest(index.encode("utf-8")))
    raise AssertionError("unreachable: the last round always raises")  # pragma: no cover


def _checkpoint(_stage: str) -> None:
    """Process checkpoint between guarded write steps; tests replace it to interrupt an apply."""
    return None


def _blocked(message: str, **extra: Any) -> dict[str, Any]:
    value = dict(_BLOCKED)
    value["message"] = message
    value.update(extra)
    return value


def _refusal(code: str, message: str, **extra: Any) -> dict[str, Any]:
    value = dict(_BLOCKED)
    value.update({"code": code, "message": message})
    value.update(extra)
    return value


def _modified(path: Path) -> str | None:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        return None


def _is_rebaselined_source(relative: str) -> bool:
    """Only step briefs are re-recorded; the contract and unknown keys are refused."""
    return relative.startswith(REBASELINABLE_PREFIX) and relative.endswith(REBASELINABLE_SUFFIX) and len(Path(relative).parts) == 4


def source_drift(root: str | Path) -> dict[str, Any]:
    """Compare the recorded manifest with the current source bytes.

    Never raises for a readable manifest: the result is also attached to a
    refused readback, so a missing brief or an unreadable manifest is reported
    as ``error`` instead of hiding the drift list.
    """
    path = Path(root).expanduser()
    report: dict[str, Any] = {"manifest_path": MANIFEST_PATH, "drift": [], "refused": [],
                              "error": None, "manifest_digest": None, "manifest_modified": None}
    manifest_path = path / _SOURCE_MANIFEST
    try:
        raw = manifest_path.read_bytes()
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("schema") != "source-manifest" or value.get("version") != "v1":
            raise ValueError("invalid canonical source manifest schema")
        report["manifest_digest"] = content_digest(raw)
        report["manifest_modified"] = _modified(manifest_path)
        recorded = value.get("sources") if isinstance(value.get("sources"), dict) else {}
        current = _source_manifest_value(path)["sources"]
    except (OSError, ValueError, RuntimeError) as exc:
        report["error"] = str(exc)
        return report
    for relative in sorted(set(recorded) | set(current)):
        old, new = recorded.get(relative), current.get(relative)
        if old == new:
            continue
        entry: dict[str, Any] = {"path": relative, "recorded_digest": old, "current_digest": new}
        full = path / relative
        if full.is_file():
            entry.update({"modified": _modified(full), "bytes": full.stat().st_size})
        else:
            entry.update({"modified": None, "bytes": None})
        (report["drift"] if _is_rebaselined_source(relative) else report["refused"]).append(entry)
    return report


def source_drift_details(report: Mapping[str, Any]) -> dict[str, Any]:
    """Turn a refused canonical readback into an actionable BLOCKED payload.

    One builder for every readback that can be refused for source drift (the
    Phase 3 ``_read``/``_mutation_read`` and the Phase 2 ``_mutation_readback``
    the child-create writer reads the parent through), so every refusal names
    the same files, digests, and the guarded command that re-records them.
    """
    drifted = [item["path"] for item in report.get("drift", [])]
    refused = [item["path"] for item in report.get("refused", [])]
    if drifted:
        hint = (f"run `{NEXT_COMMAND}` on this task to list the drifted sources (dry run, writes nothing), then "
                f"`{NEXT_COMMAND} --apply` with the dry-run plan and an approval carrying its plan_digest to re-record them")
    else:
        hint = (f"`{NEXT_COMMAND}` re-records step briefs only; "
                + ("the contract drift must be resolved by its owner (restore the recorded bytes or use the guarded lifecycle)" if refused
                   else "no re-recordable source differs, so the manifest itself must be inspected"))
    return {"reason": "SOURCE_DRIFT", "command": NEXT_COMMAND, "next_command": NEXT_COMMAND,
            "manifest_path": report.get("manifest_path"), "manifest_modified": report.get("manifest_modified"),
            "source_drift": list(report.get("drift", [])), "refused": list(report.get("refused", [])),
            "manifest_error": report.get("error"), "hint": hint}


def _action(action: str, path: str, expected_digest: str | None) -> dict[str, Any]:
    return {"schema": "repair-write", "version": "v1", "action": action, "path": path,
            "operation": "update", "owner": "runtime-reducer" if action == "rebuild-index" else "source-rebaseline",
            "scope": SCOPE, "expected_digest": expected_digest}


def _build_plan(root: Path, authorized: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    contract_path = root / CONTRACT_PATH
    contract_digest = content_digest(contract_path.read_bytes())
    try:
        sources_after = _source_manifest_value(root)["sources"]
    except (RuntimeIntegrityError, PathSecurityError, OSError) as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    drift = list(report.get("drift", []))
    write_set: list[dict[str, Any]] = []
    if drift:
        write_set.append(_action("rebaseline-source-manifest", MANIFEST_PATH, report.get("manifest_digest")))
        write_set.append(_action("rebuild-index", "INDEX", _digest_path(root, "INDEX")))
    plan: dict[str, Any] = {
        "schema": "source-rebaseline-plan", "version": "v1", "operation": OPERATION, "mode": "PLAN",
        "root": str(root), "authorized_root": str(authorized), "scope": SCOPE,
        "source_digest": contract_digest, "manifest_path": MANIFEST_PATH,
        "manifest_digest_before": report.get("manifest_digest"),
        "sources_after": sources_after, "drift": drift, "refused": list(report.get("refused", [])),
        "write_set": write_set, "read_only": True, "mutation_applied": False,
    }
    plan["plan_digest"] = content_digest(plan)
    return plan


def _supplied_plan_digest(plan: Mapping[str, Any] | None, supplied: str | None) -> str | None:
    if not isinstance(supplied, str) or re.fullmatch(r"[0-9a-f]{64}", supplied) is None:
        return "SCHEMA_INVALID"
    if plan is None:
        # A resume names the journal's plan_digest only: the journal is the record of that plan.
        return None
    candidate = dict(plan)
    if candidate.pop("plan_digest", None) != supplied or content_digest(candidate) != supplied:
        return "DIGEST_MISMATCH"
    if candidate.get("schema") != "source-rebaseline-plan" or candidate.get("operation") != OPERATION:
        return "SCHEMA_INVALID"
    return None


def _preflight_facts(root: Path) -> dict[str, Any]:
    """Read the canonical facts a receipt must bind to, without the drifted manifest."""
    contract = _read_contract(root)
    events = EventStore(root).read_events()
    state_path = root / "runtime" / "state.yaml"
    state = _state_document(validate_document("runtime-state", state_path.read_text(encoding="utf-8")))
    derived = reduce_events(events, initial=_initial_state(contract["task_id"], contract["epoch"])) if events else _initial_state(contract["task_id"], contract["epoch"])
    if state != derived:
        raise RuntimeIntegrityError("state projection differs from deterministic event replay")
    _read_projection_manifest(root, contract, state)
    return {"contract": contract, "events": events, "state": state}


def _journal_is_ours(value: Mapping[str, Any] | None, plan_digest: str, phases: tuple[str, ...] = ("prepared",)) -> bool:
    return bool(isinstance(value, Mapping) and value.get("operation") == OPERATION
                and value.get("phase") in phases and value.get("plan_digest") == plan_digest)


def _resume_command(plan_digest: Any) -> str:
    return (f"source-rebaseline --apply --plan-digest {plan_digest} --approval <approval file: approved, plan_digest, "
            f"actor_identity_digest, authorized_root, scope={SCOPE}; sign it anew for this plan_digest>")


def _journal_summary(journal: Mapping[str, Any]) -> dict[str, Any]:
    """The journal facts a dry run or a refusal reports: operation, plan digest, phase, evidence."""
    context = journal.get("receipt_context") if isinstance(journal.get("receipt_context"), Mapping) else {}
    evidence = context.get("evidence") if isinstance(context.get("evidence"), list) else []
    return {
        "operation": journal.get("operation"), "plan_digest": journal.get("plan_digest"), "phase": journal.get("phase"),
        "root": journal.get("root"), "error": journal.get("error"), "before_digest": journal.get("before_digest"),
        "receipt_context": {
            "source_digest": context.get("source_digest"), "attempt_id": context.get("attempt_id"),
            "plan_digest": context.get("plan_digest"),
            "write_set": copy.deepcopy(context.get("write_set")), "evidence": copy.deepcopy(evidence),
        },
    }


def _pending_journal(path: Path, plan_digest: str | None = None) -> dict[str, Any] | None:
    """This command's own open journal, for any plan or for one plan digest; None when there is none."""
    journal, _error = _recovery_value(path, _JOURNAL)
    if journal is None or journal.get("operation") != OPERATION:
        return None
    if plan_digest is not None and journal.get("plan_digest") != plan_digest:
        return None
    return journal


def _recorded_evidence(value: Any) -> list[dict[str, Any]] | None:
    """The two readback records a ``written`` journal carries, or None when absent or malformed."""
    if not isinstance(value, list) or len(value) != len(_EVIDENCE_PATHS):
        return None
    items: list[dict[str, Any]] = []
    for item, expected in zip(value, _EVIDENCE_PATHS):
        digest = item.get("digest") if isinstance(item, Mapping) else None
        if (not isinstance(item, Mapping) or item.get("path") != expected or item.get("kind") != "readback"
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or item.get("readback_digest") != digest):
            return None
        items.append(copy.deepcopy(dict(item)))
    return items


def source_rebaseline(
    root: str | Path,
    *,
    apply: bool = False,
    plan: Mapping[str, Any] | None = None,
    plan_digest: str | None = None,
    approval: Mapping[str, Any] | None = None,
    actor: Mapping[str, Any] | None = None,
    authorized_root: str | Path | None = None,
) -> dict[str, Any]:
    """Dry-run (default) or apply the guarded source-manifest rebaseline."""
    raw_path = Path(root).expanduser()
    raw_authorized = Path(authorized_root).expanduser() if authorized_root is not None else raw_path.parent
    try:
        _, _, path, authorized = _prepare_authorized_paths(raw_path, raw_authorized)
    except (PathSecurityError, RuntimeIntegrityError, ValueError) as exc:
        return _refusal("TARGET_NOT_AUTHORIZED", str(exc), root=str(raw_path), authorized_root=str(raw_authorized))
    if not apply:
        try:
            pending = _pending_journal(path)
        except (OSError, RuntimeIntegrityError, ValueError):
            pending = None  # an unreadable journal is reported by --apply; the dry run lists the drift
        if pending is not None:
            return _pending_journal_result(path, authorized, pending)
        report = source_drift(path)
        return _dry_run(path, authorized, report)
    if not _actor_complete(actor):
        return _refusal("NOT_IMPLEMENTED", "source-rebaseline --apply requires the guarded service actor identity", mode="W")
    error = _supplied_plan_digest(plan, plan_digest)
    if error:
        return _refusal(error, "source-rebaseline --apply requires the dry-run plan and its plan_digest "
                               "(the plan may be omitted only to resume this command's own open journal)", mode="W")
    try:
        return _apply(path, authorized, plan=plan, plan_digest=plan_digest, approval=approval, actor=dict(actor or {}))
    except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
        return _blocked(str(exc), mode="W", plan_digest=plan_digest, operation=OPERATION)


def _dry_run(path: Path, authorized: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    drift = list(report["drift"])
    refused = list(report["refused"])
    result: dict[str, Any] = {
        "command": OPERATION, "operation": OPERATION, "mode": "Q", "root": str(path), "authorized_root": str(authorized),
        "manifest_path": MANIFEST_PATH, "manifest_digest": report["manifest_digest"], "manifest_modified": report["manifest_modified"],
        "drift_detected": bool(drift), "drift": drift, "refused": refused, "write_set": [], "plan": None, "plan_digest": None,
        "approval_template": None, "mutation_applied": False, "readback": True, "exit_code": 0,
    }
    if report["error"]:
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source manifest cannot be compared: {report['error']}"})
        return result
    try:
        plan_value = _build_plan(path, authorized, report)
    except (RuntimeIntegrityError, PathSecurityError, OSError, ValueError) as exc:
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source manifest cannot be compared: {exc}"})
        return result
    result.update({"plan": plan_value, "plan_digest": plan_value["plan_digest"], "write_set": list(plan_value["write_set"])})
    if refused:
        names = ", ".join(item["path"] for item in refused)
        result.update({"ok": False, "code": "BLOCKED", "exit_code": 1,
                       "message": f"canonical source drift detected for {names}; source-rebaseline re-records step briefs only: "
                                  "the contract is the canonical source of task intent and a changed task-contract.yaml belongs to "
                                  "its owner (restore the recorded bytes or go through the guarded lifecycle); nothing was written"})
        return result
    if not drift:
        result.update({"ok": True, "code": "OK", "message": "no canonical source drift: every canonical source matches runtime/state/source-manifest.json"})
        return result
    result.update({"ok": True, "code": "OK",
                   "message": f"canonical source drift detected for {len(drift)} source file(s); re-record them with source-rebaseline --apply "
                              "and an approval carrying this plan_digest",
                   "approval_template": {"approved": True, "plan_digest": plan_value["plan_digest"],
                                         "authorized_root": str(authorized), "scope": SCOPE}})
    return result


def _pending_journal_result(path: Path, authorized: Path, journal: Mapping[str, Any]) -> dict[str, Any]:
    """The dry run over this command's own open journal: no plan, the resume command instead."""
    digest = journal.get("plan_digest")
    summary = _journal_summary(journal)
    try:
        drift = source_drift(path)["drift"]
    except (OSError, RuntimeIntegrityError, ValueError):
        drift = None
    return {
        "command": OPERATION, "operation": OPERATION, "mode": "Q", "root": str(path), "authorized_root": str(authorized),
        "ok": False, "code": PENDING_JOURNAL, "exit_code": 1,
        "message": (f"an interrupted source-rebaseline apply is still open (journal phase {journal.get('phase')}, plan_digest {digest}): "
                    "finish that apply with the same plan_digest and an approval newly signed for it; the dry run plans nothing over an "
                    "open journal; nothing was written"),
        "journal": summary, "journal_phase": journal.get("phase"), "plan_digest": digest,
        "receipt_context": summary["receipt_context"],
        "manifest_path": MANIFEST_PATH, "drift": drift, "drift_detected": bool(drift), "refused": [],
        "write_set": [], "plan": None,
        "approval_template": {"approved": True, "plan_digest": digest, "authorized_root": str(authorized), "scope": SCOPE},
        "next_command": _resume_command(digest),
        "mutation_applied": False, "readback": True,
    }


def _apply(
    path: Path, authorized: Path, *, plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any],
    plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    _validate_root(path)
    with file_lock(path):
        marker, marker_error = _recovery_value(path, _RECOVERY)
        journal, journal_error = _recovery_value(path, _JOURNAL)
        if journal is not None and _journal_is_ours(journal, plan_digest, phases=_RESUME_PHASES):
            # This command's own interrupted apply for this very plan: finish it
            # instead of planning again (the dry run cannot rebuild that plan).
            if not _approval_ok(approval, plan_digest, actor, str(authorized), SCOPE):
                return _refusal("TARGET_NOT_AUTHORIZED", "approval does not match the plan digest, the actor identity, the authorized root, or the scope", mode="W", plan_digest=plan_digest)
            return _resume(path, journal, marker=marker, plan=plan, plan_digest=plan_digest, approval=approval, actor=actor)
        if journal is not None and journal.get("operation") == OPERATION:
            # This command's journal for another plan (or an unknown phase): the
            # dry run cannot rebuild that plan, so name the digest to resume.
            return _refusal("RECOVERY_REQUIRED",
                            f"the open journal is this command's own apply for plan_digest {journal.get('plan_digest')} (phase {journal.get('phase')}); "
                            "resume that plan with its plan_digest, nothing was written",
                            mode="W", plan_digest=plan_digest, journal=_journal_summary(journal),
                            next_command=_resume_command(journal.get("plan_digest")))
        if plan is None:
            return _refusal("SCHEMA_INVALID", "source-rebaseline --apply requires the dry-run plan and its plan_digest "
                                               "(the plan may be omitted only to resume this command's own open journal)", mode="W")
        report = source_drift(path)
        if report["error"]:
            raise RuntimeIntegrityError(f"canonical source manifest cannot be compared: {report['error']}")
        current = _build_plan(path, authorized, report)
        if current["plan_digest"] != plan_digest:
            return _refusal("CAS_CONFLICT", "the dry-run plan is stale: the manifest, the contract, or a drifted source changed since the dry run; run source-rebaseline again",
                            mode="W", plan_digest=plan_digest, drift=current["drift"], refused=current["refused"])
        if current["refused"]:
            names = ", ".join(item["path"] for item in current["refused"])
            return _blocked(f"canonical source drift detected for {names}; source-rebaseline re-records step briefs only, nothing was written",
                            mode="W", plan_digest=plan_digest, refused=current["refused"])
        if not _approval_ok(approval, plan_digest, actor, str(authorized), SCOPE):
            return _refusal("TARGET_NOT_AUTHORIZED", "approval does not match the plan digest, the actor identity, the authorized root, or the scope", mode="W", plan_digest=plan_digest)
        if marker_error or journal_error or journal is not None:
            # This command's own journal was handled above: what is left is an
            # unreadable fact or another guarded write's journal.
            extra: dict[str, Any] = {"mode": "W", "plan_digest": plan_digest}
            if journal is not None:
                extra["journal"] = _journal_summary(journal)
            return _refusal("RECOVERY_REQUIRED", "recovery facts are open (a recovery marker or another guarded write's journal); finish it with repair-apply first, nothing was written", **extra)
        if not current["drift"]:
            checked = _readback_runtime_unlocked(path)
            return {"ok": True, "code": "OK", "command": OPERATION, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
                    "write_set": [], "receipt": None, "evidence": [], "drift": [], "snapshot_id": checked["snapshot_id"],
                    "mutation_applied": False, "readback": True, "exit_code": 0,
                    "message": "no canonical source drift: nothing to re-record"}
        facts = _preflight_facts(path)
        source_event, attempt_id = _repair_receipt_source(facts)
        if source_event is None:
            raise RuntimeIntegrityError("canonical event stream is empty")
        source_digest = content_digest(source_event)
        journal_value: dict[str, Any] = {
            "schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(path),
            "operation": OPERATION, "plan_digest": plan_digest, "before_digest": current["manifest_digest_before"],
            "previous_journal_digest": _digest_path(path, _JOURNAL), "previous_recovery_digest": _digest_path(path, _RECOVERY),
            # What the approved plan re-records, kept with the journal so a resume never has to rebuild the plan.
            "sources_after": copy.deepcopy(current["sources_after"]), "drift": copy.deepcopy(current["drift"]),
            "receipt_context": {"source_digest": source_digest, "attempt_id": attempt_id,
                                "actor": copy.deepcopy(dict(source_event.get("actor", {}))), "plan_digest": plan_digest,
                                "write_set": copy.deepcopy(current["write_set"])},
        }
        return _run_apply(
            path, facts=facts, source_event=source_event, source_digest=source_digest, attempt_id=attempt_id,
            plan_digest=plan_digest, approval=approval, actor=actor, journal_value=journal_value,
            expected_sources=current["sources_after"], drift=current["drift"], write_set=current["write_set"],
            manifest_digest_before=current["manifest_digest_before"], recheck_drift=True, marker=marker,
        )


def _bound_facts(
    path: Path, context: Mapping[str, Any], plan_digest: str,
) -> tuple[dict[str, Any], Mapping[str, Any], str, str | None] | dict[str, Any]:
    """The canonical facts a resumed receipt binds to, checked against the journal's receipt context."""
    facts = _preflight_facts(path)
    source_event, attempt_id = _repair_receipt_source(facts)
    if source_event is None:
        raise RuntimeIntegrityError("canonical event stream is empty")
    source_digest = content_digest(source_event)
    if (context.get("source_digest") != source_digest or context.get("attempt_id") != attempt_id
            or context.get("plan_digest") != plan_digest):
        return _refusal("CAS_CONFLICT", "the canonical event stream changed since the journal was written (its source event or dispatch "
                                        "attempt differs from the journal's receipt context); nothing was written",
                        mode="W", plan_digest=plan_digest)
    write_set = context.get("write_set")
    if not isinstance(write_set, list) or not write_set or any(not isinstance(item, Mapping) for item in write_set):
        return _refusal("RECOVERY_REQUIRED", "the open journal records no write set, so no receipt can be bound to it; nothing was written",
                        mode="W", plan_digest=plan_digest)
    return facts, source_event, source_digest, attempt_id


def _resume(
    path: Path, journal: Mapping[str, Any], *, marker: Mapping[str, Any] | None, plan: Mapping[str, Any] | None,
    plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any],
) -> dict[str, Any]:
    """Finish this command's own interrupted apply for ``plan_digest``."""
    context = journal.get("receipt_context")
    if not isinstance(context, Mapping):
        return _refusal("RECOVERY_REQUIRED", "the open journal carries no receipt context, so the interrupted apply cannot be verified; nothing was written",
                        mode="W", plan_digest=plan_digest)
    phase = journal.get("phase")
    evidence = _recorded_evidence(context.get("evidence"))
    if phase == "written" and evidence is None:
        return _refusal("RECOVERY_REQUIRED", "the open journal is in phase written but records no usable readback evidence; nothing was written",
                        mode="W", plan_digest=plan_digest)
    if evidence is not None:
        # The manifest and INDEX were written and their digests recorded: never
        # write them again, verify the tree against that evidence, write the receipt.
        return _resume_written(path, journal, context, evidence, marker=marker, plan_digest=plan_digest, approval=approval, actor=actor)
    # Nothing durable was written yet (or the failure came before the manifest write): re-run the writes.
    return _resume_prepared(path, journal, context, marker=marker, plan=plan, plan_digest=plan_digest, approval=approval, actor=actor)


def _resume_written(
    path: Path, journal: Mapping[str, Any], context: Mapping[str, Any], evidence: list[dict[str, Any]], *,
    marker: Mapping[str, Any] | None, plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any],
) -> dict[str, Any]:
    phase = journal.get("phase")
    # 1. The tree must still be the one the journal recorded before the interruption.
    mismatched = [item["path"] for item in evidence if _digest_path(path, item["path"]) != item["digest"]]
    if mismatched:
        return _refusal("CAS_CONFLICT", f"the task no longer matches the readback evidence recorded in the journal ({', '.join(mismatched)}); "
                                        "the interrupted apply can only be finished on the tree it left behind; nothing was written",
                        mode="W", plan_digest=plan_digest, journal_phase=phase, evidence=copy.deepcopy(evidence))
    bound = _bound_facts(path, context, plan_digest)
    if isinstance(bound, dict):
        return bound
    facts, source_event, source_digest, attempt_id = bound
    # 2. No canonical source may have been edited after the interruption: the
    #    strict readback below would refuse that drift, and the approved plan
    #    does not re-record it.  Refused here, before anything is written.
    recorded = _read_json_object(path / _SOURCE_MANIFEST)
    recorded_sources = recorded.get("sources") if isinstance(recorded, dict) and isinstance(recorded.get("sources"), dict) else {}
    current_sources = _source_manifest_value(path)["sources"]
    if recorded_sources != current_sources:
        changed = sorted(name for name in set(current_sources) | set(recorded_sources)
                         if recorded_sources.get(name) != current_sources.get(name))
        return _refusal("CAS_CONFLICT", f"canonical sources changed since the journal was written ({', '.join(changed)}); the interrupted "
                                        "apply can only be finished on the tree it left behind; nothing was written",
                        mode="W", plan_digest=plan_digest, journal_phase=phase)
    contract = facts["contract"]
    write_set = list(context["write_set"])
    # A journal written before 1.6.11 carries no drift list: the receipt then records none rather than an empty one.
    drift = copy.deepcopy(journal.get("drift")) if isinstance(journal.get("drift"), list) else None
    journal_path = path / _JOURNAL
    evidence = copy.deepcopy(evidence)
    try:
        # The interrupted journal is evidence: preserve it before anything below touches the task.
        _preserve_recovery_record(path, _JOURNAL, stage="before-apply")
        expected_index = canonicalize(_index_value(path, contract)) + "\n"
        index_rebuilt = False
        if content_digest(expected_index.encode("utf-8")) != evidence[1]["digest"]:
            # Files changed after the journal was written, so the recorded INDEX, bytes intact, is stale for the
            # current tree.  rebuild-index is this plan's own action: finish it from the current tree and let the
            # receipt attest the INDEX it leaves behind.
            _atomic_write(path / "INDEX", expected_index)
            digest = content_digest(expected_index.encode("utf-8"))
            evidence[1].update({"digest": digest, "readback_digest": digest})
            index_rebuilt = True
        rebuilt = {"index_rebuilt": index_rebuilt}

        def _note_resume_rebuild(digest: str) -> None:
            evidence[1].update({"digest": digest, "readback_digest": digest})
            rebuilt["index_rebuilt"] = True

        # rebuild-index is this plan's own action, so a strict readback that runs
        # into a concurrent write re-runs it from the current tree (up to three
        # rounds) instead of failing; the receipt then attests the confirmed INDEX.
        checked_before_receipt = _strict_readback_with_index_retry(
            path, contract, may_rebuild=True, on_rebuild=_note_resume_rebuild)
        index_rebuilt = rebuilt["index_rebuilt"]
        writer = {"pid": os.getpid(), "process_id": actor.get("process_id"),
                  "process_start_time": actor.get("process_start_time"), "boot_generation": actor.get("boot_generation")}
        receipt_result: dict[str, Any] = {
            "ok": True, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
            "actor": copy.deepcopy(dict(actor)), "scope": SCOPE, "write_set": copy.deepcopy(write_set),
            "evidence": evidence, "approval": copy.deepcopy(dict(approval)), "writer": writer,
            "drift": drift, "manifest_digest_before": journal.get("before_digest"),
            "manifest_digest_after": evidence[0]["digest"], "pre_receipt_snapshot_id": checked_before_receipt["snapshot_id"],
            "resumed_from_phase": phase, "index_rebuilt": index_rebuilt,
        }
        receipt = _plan_receipt(path, facts, source_event, source_digest, attempt_id, plan_digest, receipt_result)
        _checkpoint("receipt-written")
        new_manifest = _read_json_object(path / _SOURCE_MANIFEST)
        if not isinstance(new_manifest, dict):
            raise RuntimeIntegrityError("source rebaseline readback did not find the re-recorded manifest")
        return _finish(
            path, journal_path, plan_digest=plan_digest, write_set=write_set, receipt=receipt, evidence=evidence,
            writer=writer, drift=drift or [], manifest_digest_before=journal.get("before_digest"), new_manifest=new_manifest,
            contract=contract, resumed_from=phase, index_rebuilt=index_rebuilt, own_marker=marker if _marker_is_own(marker, plan_digest) else None,
            journal_phases=(str(phase),), drift_known=drift is not None,
        )
    except BaseException as exc:
        failed = dict(journal)
        failed["receipt_context"] = {**(dict(context) if isinstance(context, Mapping) else {}), "evidence": copy.deepcopy(evidence)}
        _record_apply_failure(path, journal_path, failed, operation=OPERATION, plan_digest=plan_digest, error=exc)
        raise


def _marker_is_own(marker: Mapping[str, Any] | None, plan_digest: str) -> bool:
    """A recovery marker names this very plan: same operation, same plan_digest."""
    return bool(isinstance(marker, Mapping) and marker.get("operation") == OPERATION
                and marker.get("plan_digest") == plan_digest and marker.get("needs_recovery") is True)


def _clear_own_marker(path: Path, marker: Mapping[str, Any]) -> None:
    """After a strict readback, remove the recovery marker this very plan's failed apply left.

    Its bytes are preserved in the recovery history first.  The caller has
    established that the marker is this plan's own (``_marker_is_own``).
    """
    _preserve_recovery_record(path, _RECOVERY, stage="before-clear")
    target = path / _RECOVERY
    if target.exists():
        target.unlink()


def _resume_prepared(
    path: Path, journal: Mapping[str, Any], context: Mapping[str, Any], *, marker: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None, plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any],
) -> dict[str, Any]:
    phase = journal.get("phase")
    bound = _bound_facts(path, context, plan_digest)
    if isinstance(bound, dict):
        return bound
    facts, source_event, source_digest, attempt_id = bound
    sources_after, drift = journal.get("sources_after"), journal.get("drift")
    if not isinstance(sources_after, dict) or not isinstance(drift, list):
        # A journal written before these were recorded: the plan it was made from carries them.
        if isinstance(plan, Mapping):
            sources_after, drift = plan.get("sources_after"), plan.get("drift")
        if not isinstance(sources_after, dict) or not isinstance(drift, list):
            return _refusal("SCHEMA_INVALID", "the open journal predates the sources_after record; pass the original dry-run plan with "
                                               "--plan so the resume can verify the canonical sources; nothing was written",
                            mode="W", plan_digest=plan_digest)
    try:
        current_sources = _source_manifest_value(path)["sources"]
    except (RuntimeIntegrityError, PathSecurityError, OSError) as exc:
        raise RuntimeIntegrityError(str(exc)) from exc
    if current_sources != sources_after:
        changed = sorted(name for name in set(current_sources) | set(sources_after) if current_sources.get(name) != sources_after.get(name))
        return _refusal("CAS_CONFLICT", f"canonical sources changed since the journal was written ({', '.join(changed)}); the approved "
                                        "plan no longer describes them; nothing was written",
                        mode="W", plan_digest=plan_digest, journal_phase=phase)
    journal_value: dict[str, Any] = {
        "schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(path),
        "operation": OPERATION, "plan_digest": plan_digest, "before_digest": journal.get("before_digest"),
        "previous_journal_digest": _digest_path(path, _JOURNAL), "previous_recovery_digest": _digest_path(path, _RECOVERY),
        "sources_after": copy.deepcopy(sources_after), "drift": copy.deepcopy(drift),
        "receipt_context": {"source_digest": source_digest, "attempt_id": attempt_id,
                            "actor": copy.deepcopy(dict(source_event.get("actor", {}))), "plan_digest": plan_digest,
                            "write_set": copy.deepcopy(context["write_set"])},
    }
    return _run_apply(
        path, facts=facts, source_event=source_event, source_digest=source_digest, attempt_id=attempt_id,
        plan_digest=plan_digest, approval=approval, actor=actor, journal_value=journal_value,
        expected_sources=sources_after, drift=drift, write_set=list(context["write_set"]),
        manifest_digest_before=journal.get("before_digest"), recheck_drift=False, resumed_from=phase, marker=marker,
    )


def _plan_receipt(
    path: Path, facts: Mapping[str, Any], source_event: Mapping[str, Any], source_digest: str, attempt_id: str | None,
    plan_digest: str, receipt_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Write this plan's repair receipt, or reuse the one an earlier resume already wrote for it."""
    base = _repair_receipt_stem(OPERATION, source_digest)
    prior = _read_json_object(path / "runtime" / "receipts" / f"{base}.json")
    if isinstance(prior, Mapping) and prior.get("kind") == "repair" and prior.get("source_digest") == source_digest:
        result = prior.get("result")
        if isinstance(result, Mapping) and result.get("operation") == OPERATION and result.get("plan_digest") == plan_digest:
            return copy.deepcopy(dict(prior))
    receipt_name = _plan_receipt_path(path, OPERATION, source_digest, attempt_id=attempt_id)
    receipt = build_receipt(task_id=facts["contract"]["task_id"], epoch=facts["state"]["epoch"], kind="repair",
                            result=receipt_result, source_digest=source_digest, receipt_id=Path(receipt_name).stem,
                            attempt_id=attempt_id, identity=source_event.get("actor", {}))
    receipt_store = ReceiptStore(path)
    receipt_store.preflight(receipt)
    return receipt_store.write(receipt)


def _run_apply(
    path: Path, *, facts: Mapping[str, Any], source_event: Mapping[str, Any], source_digest: str, attempt_id: str | None,
    plan_digest: str, approval: Mapping[str, Any] | None, actor: dict[str, Any], journal_value: dict[str, Any],
    expected_sources: Mapping[str, Any], drift: list[dict[str, Any]], write_set: list[dict[str, Any]],
    manifest_digest_before: str | None, recheck_drift: bool, resumed_from: str | None = None,
    marker: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Journal, manifest + INDEX write, readback evidence, receipt, strict readback, cleanup.

    Shared by the fresh apply (which re-checks the drift list it planned from) and
    the resume of a ``prepared`` journal (whose sources were verified against the
    journal instead; its manifest may already be the new one).
    """
    contract = facts["contract"]
    journal_path = path / _JOURNAL
    own_marker = marker if _marker_is_own(marker, plan_digest) else None
    try:
        _preserve_recovery_record(path, _JOURNAL, stage="before-apply")
        if own_marker is None:
            # Another write's marker is preserved and left in place (repair-apply
            # clears it); this plan's own is preserved when it is cleared below.
            _preserve_recovery_record(path, _RECOVERY, stage="before-apply")
        _atomic_write(journal_path, canonicalize(journal_value) + "\n")
        _checkpoint("journal-prepared")
        if recheck_drift and source_drift(path)["drift"] != drift:
            raise RuntimeIntegrityError("a drifted source changed between the plan and the write")
        new_manifest = _source_manifest_value(path)
        if new_manifest["sources"] != expected_sources:
            raise RuntimeIntegrityError("canonical sources changed between the plan and the write")
        new_manifest["manifest_digest"] = content_digest(new_manifest)
        _atomic_write(path / _SOURCE_MANIFEST, canonicalize(new_manifest) + "\n")
        _checkpoint("manifest-written")
        _atomic_write(path / "INDEX", canonicalize(_index_value(path, contract)) + "\n")
        _checkpoint("index-written")
        evidence = []
        for relative in _EVIDENCE_PATHS:
            digest = content_digest((path / relative).read_bytes())
            evidence.append({"path": relative, "digest": digest, "readback_digest": digest, "kind": "readback"})
        writer = {"pid": os.getpid(), "process_id": actor.get("process_id"),
                  "process_start_time": actor.get("process_start_time"), "boot_generation": actor.get("boot_generation")}
        journal_value["receipt_context"]["evidence"] = copy.deepcopy(evidence)
        journal_value["phase"] = "written"
        _atomic_write(journal_path, canonicalize(journal_value) + "\n")
        _checkpoint("journal-written")

        def _note_apply_rebuild(digest: str) -> None:
            # The journal already carries the evidence list: keep it truthful
            # about the INDEX this readback confirmed.
            evidence[1]["digest"] = digest
            evidence[1]["readback_digest"] = digest
            stored = journal_value.get("receipt_context", {}).get("evidence")
            if isinstance(stored, list) and len(stored) > 1 and isinstance(stored[1], dict):
                stored[1]["digest"] = digest
                stored[1]["readback_digest"] = digest
                _atomic_write(journal_path, canonicalize(journal_value) + "\n")

        checked_before_receipt = _strict_readback_with_index_retry(
            path, contract, may_rebuild=_plan_rebuilds_index(write_set), on_rebuild=_note_apply_rebuild)
        receipt_result: dict[str, Any] = {
            "ok": True, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
            "actor": copy.deepcopy(dict(actor)), "scope": SCOPE, "write_set": copy.deepcopy(write_set),
            "evidence": evidence, "approval": copy.deepcopy(dict(approval)), "writer": writer,
            "drift": copy.deepcopy(drift), "manifest_digest_before": manifest_digest_before,
            "manifest_digest_after": new_manifest["manifest_digest"], "pre_receipt_snapshot_id": checked_before_receipt["snapshot_id"],
        }
        if resumed_from is not None:
            receipt_result["resumed_from_phase"] = resumed_from
        receipt = _plan_receipt(path, facts, source_event, source_digest, attempt_id, plan_digest, receipt_result)
        _checkpoint("receipt-written")
        return _finish(
            path, journal_path, plan_digest=plan_digest, write_set=write_set, receipt=receipt, evidence=evidence,
            writer=writer, drift=drift, manifest_digest_before=manifest_digest_before, new_manifest=new_manifest,
            contract=contract, resumed_from=resumed_from, own_marker=own_marker,
        )
    except BaseException as exc:
        # Never roll back or delete evidence: the marker and journal are the
        # durable fail-closed outcome, written even when their preservation fails.
        _record_apply_failure(path, journal_path, journal_value, operation=OPERATION, plan_digest=plan_digest, error=exc)
        raise


def _finish(
    path: Path, journal_path: Path, *, plan_digest: str, write_set: list[dict[str, Any]], receipt: Mapping[str, Any],
    evidence: list[dict[str, Any]], writer: dict[str, Any], drift: list[dict[str, Any]],
    manifest_digest_before: str | None, new_manifest: Mapping[str, Any], contract: Mapping[str, Any],
    resumed_from: str | None = None,
    index_rebuilt: bool = False, own_marker: Mapping[str, Any] | None = None,
    journal_phases: tuple[str, ...] = ("written",), drift_known: bool = True,
) -> dict[str, Any]:
    """Strict readback, journal cleanup, final readback; shared by the fresh apply and both resumes.

    ``journal_phases`` is the phase the journal must still carry at cleanup: the
    fresh apply and the ``prepared`` resume leave ``written``; the ``written``
    resume never rewrites the journal, so it keeps the phase it was found in.
    ``drift_known`` is False when that journal predates the drift record.  Both
    strict readbacks may re-run the plan's own rebuild-index when a concurrent
    writer made the INDEX stale mid-finish (``_strict_readback_with_index_retry``);
    the plan's write_set decides whether the INDEX may be rewritten here.
    """
    may_rebuild = _plan_rebuilds_index(write_set)
    final = _strict_readback_with_index_retry(path, contract, may_rebuild=may_rebuild)
    if final.get("snapshot_id") is None or final["canonical_source_digests"].get(_SOURCE_MANIFEST.as_posix()) != content_digest(new_manifest):
        raise RuntimeIntegrityError("source rebaseline readback did not confirm the re-recorded manifest")
    if not _journal_is_ours(_read_json_object(journal_path), plan_digest, phases=journal_phases):
        raise RuntimeIntegrityError("journal changed during the rebaseline")
    if own_marker is not None:
        # The strict readback above passed: the recovery this plan's failed apply
        # asked for is complete, so its own marker goes (preserved) with the journal.
        _clear_own_marker(path, own_marker)
    journal_path.unlink()
    final = _strict_readback_with_index_retry(path, contract, may_rebuild=may_rebuild)
    result: dict[str, Any] = {
        "ok": True, "code": "OK", "command": OPERATION, "operation": OPERATION, "mode": "W", "plan_digest": plan_digest,
        "write_set": copy.deepcopy(write_set), "receipt": receipt, "evidence": evidence, "writer": writer,
        "drift": copy.deepcopy(drift), "snapshot_id": final["snapshot_id"], "mutation_applied": True,
        "readback": True, "pre_digest": manifest_digest_before, "post_digest": new_manifest["manifest_digest"],
        "needs_recovery": final["needs_recovery"], "exit_code": 0,
        "message": f"re-recorded {len(drift)} source file(s) into runtime/state/source-manifest.json; strict readback passed",
    }
    if resumed_from is not None:
        result["resumed_from_phase"] = resumed_from
        result["index_rebuilt"] = index_rebuilt
        if drift_known:
            result["message"] = (f"finished the interrupted re-record of {len(drift)} source file(s) (journal phase {resumed_from}); "
                                 "strict readback passed")
        else:
            result["drift"] = None  # the journal predates the drift record: name no count
            result["message"] = (f"finished the interrupted re-record (journal phase {resumed_from}; its drift list predates 1.6.11); "
                                 "strict readback passed")
    return result


__all__ = ["MANIFEST_PATH", "NEXT_COMMAND", "OPERATION", "PENDING_JOURNAL", "SCOPE", "source_drift", "source_rebaseline"]
