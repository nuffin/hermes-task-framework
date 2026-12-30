"""Explicitly approved continuation, or compensation without erasing historical facts."""
from contextlib import ExitStack
from pathlib import Path

from . import placement as move
from . import placement_journal as journal
from . import runtime as rt
from .mutation import MutationRejected
from .repair import _approval_ok
from .validator import canonicalize, content_digest


def _check_paths(service, target, plan):
    src = service.authorized_root
    old, new = move._locations(plan)
    roots = sorted({str(src), str(target)})
    rename = plan["changes"]["operation"] == "child-rename"
    if (plan["source_root"] != str(src) or plan["target_root"] != str(target)
            or roots != plan["roots"] or old != service.root or (old.name != new.name and not rename)
            or plan["parts"][0]["role"] != "child"):
        raise MutationRejected("TARGET_NOT_AUTHORIZED", "journal roots do not match explicit authorization")
    for part in plan["parts"]:
        before, after = Path(part["before"]), Path(part["after"])
        if part["role"] == "descendant":
            if before == old or before.relative_to(old) != after.relative_to(new):
                raise ValueError("descendant path diverged")
        elif part["role"] != "child":
            # The physical source may already be under the *new* parent.
            expected = (src / plan["changes"]["old_binding"]["parent_root_relpath"]
                        if part["role"] == "source_parent" else new.parent.parent)
            if before != after or before != expected:
                raise ValueError("parent path diverged")
        elif before != old or after != new:
            raise ValueError("multiple child records")
        for path, root in ((before, target if part["role"] == "target_parent" else src),
                           (after, src if part["role"] == "source_parent" else target)):
            rt.assert_safe_path(path, root=root)
            names = path.relative_to(root).parts
            if not names or len(names) % 2 != 1 or any(x != "subtasks" for x in names[1::2]):
                raise ValueError("non-task recovery path")


def _observe(service, target, request_id, action):
    if action not in {"reparent-resume", "reparent-rollback"}:
        raise ValueError("invalid placement recovery action")
    records = {str(r): journal.history(r)[0].get(request_id) for r in {service.authorized_root, target}}
    record = next((r for r in records.values() if r), None)
    if not record or any(r and r["transaction"] != record["transaction"] for r in records.values()):
        raise MutationRejected("REPLAY_CONFLICT", "transaction missing or inconsistent")
    plan = record["plan"]
    _check_paths(service, target, plan)
    phases = {k: v["phase"] if v else None for k, v in records.items()}
    if all(value in journal.FINAL for value in phases.values()):
        raise MutationRejected("REPLAY_CONFLICT", "already finalized")
    src, dst = move._locations(plan)
    locations = {Path(p["after"]) for p in plan["parts"]} | {src}
    observed = {str(path): move.transfer.inventory(path).digest if path.exists() else None
                for path in sorted(locations)}
    decision: dict = dict(schema="placement-recovery-plan", version="v1", request_id=request_id,
                    operation=action, scope="placement-recovery", root=str(src),
                    authorized_root=str(service.authorized_root), target_authorized_root=str(target),
                    transaction=record["transaction"], phases=phases, observed=observed,
                    destination=str(dst), changes=plan["changes"])
    decision["plan_digest"] = content_digest(decision)
    return decision, plan


def preview(service, request_id, action, target_authorized_root=None):
    target = rt.assert_safe_path(target_authorized_root or service.authorized_root, allow_missing=False)
    with ExitStack() as stack:
        for root in sorted({service.authorized_root, target}):
            stack.enter_context(rt.file_read_lock(root / "placement-observer"))
        decision, _ = _observe(service, target, request_id, action)
    return dict(ok=True, code="OK", command="reparent-recovery-plan", mode="Q", plan=decision,
                mutation_applied=False, readback=True, exit_code=0, write_set=[])


def _validate_inverse(plan):
    original, destination = move._locations(plan)
    if original != destination and original.exists() and plan["transport"] != "copy-verify-publish":
        raise MutationRejected("CHILD_DESTINATION_CONFLICT", "original directory is occupied")
    for part in plan["parts"]:
        if part["role"] == "source_parent":
            if part["state"]["execution_state"] in {"CANCELLED", "FAILED", "BLOCKED"}:
                raise MutationRejected("PARENT_STATE_INELIGIBLE", "old parent cannot receive an inverse transfer")
            if plan["changes"]["old_binding"]["depth"] > 1:
                raise MutationRejected("CONFIRMATION_REQUIRED", "resume then authorize the deep inverse separately")
    if plan["changes"]["operation"] == "task-relocate" and original == destination:
        raise MutationRejected("REPARENT_PRECONDITION", "inverse requires a different collection")
    if plan["changes"]["operation"] == "child-rename":
        # The new basename is derived, so "rename back" is not expressible as a
        # request; only rollback before the rename is committed is allowed (an
        # uncommitted transaction, published or not, is undone before this check).
        raise MutationRejected("REPARENT_PRECONDITION", "a derived child-rename has no inverse placement; roll back only before the rename is committed")


def _inverse(plan, actor, verify):
    src, dst = move._locations(plan)
    operation = {"child-adopt": "child-promote", "child-promote": "child-adopt",
                 "child-move": "child-move", "task-relocate": "task-relocate"}[plan["changes"]["operation"]]
    req = dict(schema=operation + "-request", version="v1", reason="compensate " + plan["request"]["request_id"],
               request_id="rollback-" + content_digest(plan)[:24], child_task_id=plan["request"]["child_task_id"],
               subtree_confirmation=plan["changes"]["subtree"]["count"])
    for part in plan["parts"]:
        role = {"child": "child", "target_parent": "source_parent", "source_parent": "target_parent"}.get(part["role"])
        if role:
            for field in ("epoch", "revision"):
                req[f"expected_{role}_{field}"] = part["state"][field]
            if role == "target_parent":
                req["target_parent_task_id"] = part["event"]["task_id"]
    with move._locked_binding(dst, Path(plan["target_root"]), req,
                              target_authorized_root=Path(plan["source_root"]), actor=actor) as prepared:
        move._authorize_depth(prepared["report"], req, verify)
        reverse = move._prepare(prepared, req, actor)
        result = move._commit(reverse)
        result["command"] = "reparent-rollback"
        return result


def _markers(plan):
    expected = canonicalize({"schema": "placement-recovery", "transaction": content_digest(plan)}) + "\n"
    for part in plan["parts"]:
        path = Path(part["after"])
        marker = rt.assert_safe_path(path / "needs_recovery.json", root=path, require_regular=True)
        if marker.exists():
            if marker.read_bytes() != expected.encode():
                raise RuntimeError("unrelated recovery marker")
            yield marker


def recover(service, action, *, request_id, plan, actor, approval, target_authorized_root=None):
    identity = service._identity(actor)
    target = rt.assert_safe_path(target_authorized_root or service.authorized_root, allow_missing=False)
    if not isinstance(plan, dict) or not _approval_ok(approval, content_digest({k: v for k, v in plan.items() if k != "plan_digest"}),
                        identity, str(service.authorized_root), "placement-recovery"):
        raise MutationRejected("APPROVAL_REQUIRED", "approval must bind this plan, executor and scope")
    with ExitStack() as locks:
        for root in sorted({service.authorized_root, target}):
            locks.enter_context(rt._collection_write_lock(root))
        decision, data = _observe(service, target, request_id, action)
        if decision != plan:
            raise MutationRejected("CAS_CONFLICT", "placement recovery inputs changed")
        locks.enter_context(journal.owning(data))
        src, dst = move._locations(data)
        phases = decision["phases"]
        if action == "reparent-rollback" and (not move._ours(data) or not move._event_present(dst, data["parts"][0])):
            move._undo_uncommitted(data)
            return dict(ok=True, code="OK", command=action, mutation_applied=True, readback=True, exit_code=0)
        if None in phases.values() or "aborted" in phases.values():
            raise MutationRejected("BLOCKED", "incomplete prepare; use reparent-rollback")
        if action == "reparent-rollback":
            _validate_inverse(data)
        markers = list(_markers(data))
        if move._ours(data):
            if "publishing" in phases.values() and move.transfer.inventory(dst).digest != data["inventory"]:
                raise MutationRejected("CAS_CONFLICT", "unverified publication differs from source")
            move._verify_payload(data)
        try:
            if not dst.exists():
                if (not set(phases.values()) <= {"prepared", "publishing"}
                        or move._identity(src) != data["source_identity"]
                        or move.transfer.inventory(src).digest != data["inventory"]):
                    raise RuntimeError("missing publication or changed source")
                move._publish(data)
            if not move._ours(data):
                raise RuntimeError("destination inode is not the published task")
            for root, phase in phases.items():
                if phase in {"prepared", "publishing"}:
                    journal.advance(Path(root), data, "published")
            receipts = move._finish(data)
            for root, phase in phases.items():
                if phase in {"prepared", "publishing", "published"}:
                    journal.advance(Path(root), data, "verified", receipts=[r["digest"] for r in receipts])
            move._discard_source(data)
            for marker in markers:
                marker.unlink()
            for root, phase in phases.items():
                if phase != "committed":
                    journal.advance(Path(root), data, "committed", recovery=plan["plan_digest"], actor=identity)
        except Exception as exc:
            return move._pending(data, exc)
        if action == "reparent-rollback":
            from phase3.service import error_result
            try:
                result = _inverse(data, identity, service.core.authorization_verifier)
                if result["ok"]:
                    return result
                failure = result
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                failure = {"message": str(exc)}
            return error_result("RECOVERY_REQUIRED", "forward placement committed; compensation incomplete",
                                mutation_applied=True, details={"forward_committed": True, "inverse": failure})
        result = move._result(data, receipts)
        result["command"] = action
        return result
