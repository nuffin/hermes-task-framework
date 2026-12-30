"""Journalled canonical placement. All paths and candidate events are service-derived."""
from contextlib import ExitStack
import os
from pathlib import Path
import runpy
import shutil

from . import placement_journal as journal
from . import runtime as rt
from . import transfer
from .mutation import MutationRejected, _event
from .receipts import ReceiptStore, build_receipt
from .reparent import (_bound_contract, _history_payload, _locked_binding, _placement_drift, _request, _verify_edge)
from .validator import canonicalize, content_digest

LOG = "runtime/state/events.jsonl"
KINDS = {"REPARENTED": "reparent", "CHILD_ATTACHED": "child-attach",
         "CHILD_DETACHED": "child-detach", "SUBTREE_RELOCATED": "subtree-relocate"}


def _authorize_depth(report, req, verify):
    marker = req.get("depth_confirmation")
    if report["target_depth"] <= 1:
        if marker is not None:
            raise MutationRejected("CONFIRMATION_STALE", "depth marker not applicable")
        return
    if not marker:
        raise MutationRejected("CONFIRMATION_REQUIRED", "separate current depth authorization required")
    expected = {"parent_task_id": req["target_parent_task_id"], "confirmed_depth": report["target_depth"],
                "parent_epoch": req["expected_target_parent_epoch"],
                "parent_revision": req["expected_target_parent_revision"]}
    if any(marker[k] != value for k, value in expected.items()):
        raise MutationRejected("CONFIRMATION_STALE", "depth or parent changed")
    if verify is None:
        raise MutationRejected("AUTHORIZATION_UNAVAILABLE", "no external depth verifier")
    try:
        accepted = verify(dict(marker))
    except Exception as exc:
        raise MutationRejected("AUTHORIZATION_REQUIRED", str(exc)) from exc
    if accepted is not True:
        raise MutationRejected("AUTHORIZATION_REQUIRED", "depth not authorized")


def _manifest(path):
    result = {}
    for entry in sorted(path.rglob("*")):
        if entry.is_symlink():
            result[str(entry.relative_to(path))] = {"link": os.readlink(entry)}
        elif entry.is_file():
            result[str(entry.relative_to(path))] = transfer._file_digest(entry, entry.lstat())
    return result


def _legacy_plan(path, contract):
    from schema import parse_json
    from scripts.task_discovery import hash6
    legacy = rt.assert_safe_path(path / ".hermes-task.json", root=path, require_regular=True)
    if not legacy.exists():
        return None
    value = parse_json(legacy.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or legacy.stat().st_nlink != 1:
        raise MutationRejected("BLOCKED", "unsafe legacy projection")
    original = content_digest(legacy.read_bytes())
    for key in ("parent_hash", "parent_path"):
        value.pop(key, None)
    parent = contract.get("parent_root_relpath")
    value.update(is_subtask=bool(parent), depth=contract.get("depth", 0))
    if parent:
        value.update(parent_path=parent, parent_hash=hash6(Path(parent)))
    return {"original": original, "updated": canonicalize(value) + "\n"}


def _write_legacy(path, plan):
    if plan is None:
        return
    projection = rt.assert_safe_path(path / ".hermes-task.json", root=path, allow_missing=False, require_regular=True)
    current = projection.read_bytes()
    if current != plan["updated"].encode():
        if content_digest(current) != plan["original"]:
            raise RuntimeError("legacy projection changed during placement")
        rt._atomic_write(projection, plan["updated"])
    if projection.read_bytes() != plan["updated"].encode():
        raise RuntimeError("legacy projection readback mismatch")


def _prepare(prepared, req, actor):
    report = prepared["report"]
    src, dst = (Path(report[k]) for k in ("authorized_root", "target_authorized_root"))
    source, target = src / report["source"], dst / report["destination"]
    common = dict(operation=report["operation"], request_id=req["request_id"],
                  moving_task_id=req["child_task_id"], reason=req["reason"])
    parts = []
    changes = _history_payload(req, report, rt._read_contract(source), prepared["contract"])
    rename = report["operation"] == "child-rename"
    if report.get("parent_cas") is not None:
        # child-rename: the parent is a CAS participant without an event stream.
        parent_tree = report["parent_cas"]
        if rt.readback_runtime(src / parent_tree["path"])["snapshot_id"] != parent_tree["snapshot_id"]:
            raise MutationRejected("CAS_CONFLICT", "participant changed")
    for tree, preview in zip(report["trees"], report["event_preview"], strict=True):
        role = tree["role"]
        path = (dst if role == "target_parent" else src) / tree["path"]
        after = path
        snap = rt.readback_runtime(path)
        if snap["snapshot_id"] != tree["snapshot_id"]:
            raise MutationRejected("CAS_CONFLICT", "participant changed")
        contract = snap["contract"]
        candidate = contract
        kind = preview["event_type"]
        if role == "child":
            after = target
            candidate = prepared["contract"]
            payload = changes
            if kind == "SUBTREE_RELOCATED":
                # task-relocate has no parent edge; child-rename keeps its full
                # binding on both sides because only the basename changes.
                edge = rt._binding_snapshot(contract) if rename else {}
                payload = dict(common, old_binding=edge, new_binding=dict(edge), old_root_relpath=tree["path"],
                               new_root_relpath=report["destination"])
        elif role == "descendant":
            after = target / path.relative_to(source)
            rel = after.relative_to(dst)
            old = rt._binding_snapshot(contract)
            new = dict(old, parent_root_relpath=str(rel.parent.parent), depth=len(rel.parts) // 2)
            candidate = _bound_contract(contract, new)
            payload = dict(common, old_binding=old, new_binding=new, old_root_relpath=tree["path"],
                           new_root_relpath=str(rel))
        else:
            attaching = role == "target_parent"
            edge = changes["new_binding" if attaching else "old_binding"]
            endpoint = changes["to" if attaching else "from"]
            payload = dict(common, parent_link_id=edge["parent_link_id"],
                           parent=dict(task_id=tree["task_id"], epoch=tree["epoch"], root_relpath=tree["path"],
                                       revision_before=tree["revision"], revision_after=tree["revision"] + 1),
                           child=dict(task_id=req["child_task_id"], depth=edge["depth"],
                                      root_relpath=endpoint["root_relpath"]),
                           child_event_digest=content_digest(parts[0]["event"]))
        event = (prepared["event"] if kind == "REPARENTED" else
                 _event(tree["task_id"], tree["epoch"], kind, payload, actor))
        state = rt.reduce_events([*snap["events"], event], initial=rt._initial_state(tree["task_id"], contract["epoch"]))
        if state["revision"] != tree["revision"] + 1 or any(state[k] != tree[k] for k in (
                "execution_state", "acceptance_state", "epoch")):
            raise MutationRejected("CAS_CONFLICT", "placement would change lifecycle")
        prior = (path / "task-contract.yaml").read_bytes().decode()
        text = prior if candidate == contract else rt._yaml_dump(candidate)
        stream = (path / LOG).read_bytes()
        if (path / LOG).stat().st_nlink != 1:
            raise MutationRejected("BLOCKED", "event stream has multiple links")
        if not stream.endswith(b"\n"):
            raise MutationRejected("BLOCKED", "event stream has no terminating newline")
        legacy = _legacy_plan(path, candidate) if role in {"child", "descendant"} else None
        parts.append(dict(role=role, before=str(path), after=str(after), original=prior, contract=text, legacy=legacy,
                          event=event, state=state, revision=tree["revision"], prefix=content_digest(stream),
                          sources=rt._read_source_manifest(path, contract)["sources"]))
    portable = transfer.inventory(source)
    plan = dict(request=req, roots=sorted({str(src), str(dst)}), source_root=str(src), target_root=str(dst),
                parts=parts, transport=report["transport"], inventory=portable.digest, source_identity=_identity(source),
                mkdir=not target.parent.exists(), manifest=_manifest(source), changes=changes,
                parent_cas=report.get("parent_cas"))
    for part in parts:
        ReceiptStore(part["before"]).preflight(_receipt(plan, part))
    return plan


def _receipt(plan, part, published=None):
    event = part["event"]
    data = dict(request_id=plan["request"]["request_id"], operation=plan["changes"]["operation"],
                request_digest=content_digest(plan["request"]), event_type=event["event_type"],
                event_digest=content_digest(event), payload=event["payload"],
                expected_revision=part["revision"], observed_revision=part["state"]["revision"],
                readback=dict(contract_digest=content_digest(part["contract"].encode()),
                              state_digest=content_digest(part["state"])))
    if part["role"] in {"child", "descendant"}:
        old = Path(plan["source_root"]) / plan["changes"]["from"]["root_relpath"]
        suffix = Path(part["before"]).relative_to(_locations(plan)[0])
        data.update(old_location=str(old / suffix), new_location=part["after"])
    operation = plan["changes"]["operation"]
    if part["role"] == "child":
        data.update(changes=plan["changes"],
                    transport=plan["transport"], before_files=plan["manifest"], after_files=plan["manifest"] if published is None else published,
                    confirmations={k: v for k, v in plan["request"].items() if k.endswith("_confirmation")})
        if operation == "child-rename":
            # The parent stream gets no event (D86 ⑨); its CAS readback rides
            # on the child-side receipt instead.
            observed = plan.get("parent_cas") or {}
            data["parent_cas"] = {"parent_task_id": observed.get("task_id"),
                                  "expected_epoch": plan["request"]["expected_parent_epoch"],
                                  "expected_revision": plan["request"]["expected_parent_revision"],
                                  "observed_epoch": observed.get("epoch"), "observed_revision": observed.get("revision"),
                                  "parent_snapshot_id": observed.get("snapshot_id")}
    kind = ("child-rename" if operation == "child-rename" else "reparent") if part["role"] == "child" else KINDS[event["event_type"]]
    return build_receipt(task_id=event["task_id"], epoch=event["epoch"], kind=kind,
                         result=data, source_digest=content_digest(event), identity=event["actor"],
                         created_at=event["occurred_at"])


def _locations(plan):
    return Path(plan["parts"][0]["before"]), Path(plan["parts"][0]["after"])


def _identity(path):
    info = rt.assert_safe_path(path, allow_missing=False).lstat()
    return [info.st_dev, info.st_ino]


def _ours(plan):
    _, dst = _locations(plan)
    if not dst.is_dir() or dst.is_symlink():
        return False
    identity = _identity(dst)
    key = plan["request"]["request_id"]
    return all(journal.history(Path(root))[0].get(key, {}).get("identity") == identity
               for root in plan["roots"])


def _publish(plan):
    src, dst = _locations(plan)
    if _identity(src) != plan["source_identity"] or transfer.inventory(src).digest != plan["inventory"]:
        raise RuntimeError("source changed before publication")
    rt.assert_safe_path(dst, root=Path(plan["target_root"]))
    if plan["mkdir"] and not dst.parent.exists():
        dst.parent.mkdir()
        transfer._flush(dst.parent.parent)
    if plan["transport"] != "copy-verify-publish":
        _phase(plan, "publishing", identity=plan["source_identity"])
    if plan["transport"] == "rename":
        transfer._rename_noreplace(src, dst)
        transfer._flush(src.parent)
        transfer._flush(dst.parent)
    elif plan["transport"] == "copy-verify-publish":
        with transfer.staged_copy(src, dst, expected_digest=plan["inventory"]) as stage:
            _phase(plan, "publishing", identity=_identity(stage.path))
            transfer.publish_stage(stage, dst, expected_digest=plan["inventory"])
    published = _manifest(dst)
    if not _ours(plan) or transfer.inventory(dst).digest != plan["inventory"] or published != plan["manifest"]:
        raise RuntimeError("published task differs from captured inventory")
    return published


def _event_present(path, part):
    stream = rt.assert_safe_path(path / LOG, root=path, allow_missing=False, require_regular=True).read_bytes()
    if content_digest(stream) == part["prefix"]:
        return False
    tail = (canonicalize(part["event"]) + "\n").encode()
    if not stream.endswith(tail) or content_digest(stream[:-len(tail)]) != part["prefix"]:
        raise RuntimeError("event stream differs from planned append")
    return True


def _install(part):
    path = Path(part["after"])
    target = rt.assert_safe_path(path / "task-contract.yaml", root=path, require_regular=True, allow_missing=False)
    actual = target.read_bytes().decode()
    if actual not in {part["original"], part["contract"]}:
        raise RuntimeError("contract changed during placement")
    if actual != part["contract"]:
        rt._atomic_write(target, part["contract"])
    sources = dict(part["sources"])
    sources["task-contract.yaml"] = content_digest(part["contract"].encode())
    if rt._source_manifest_value(path)["sources"] != sources:
        raise RuntimeError("immutable sources changed during placement")
    if part["original"] != part["contract"]:
        rt._write_source_manifest(path)
    if not _event_present(path, part):
        journal.append_line(path / LOG, part["event"])
    if not _event_present(path, part):
        raise RuntimeError("event append readback failed")
    contract = rt._read_contract(path)
    replay = rt.reduce_events(rt.EventStore(path).read_events(), initial=rt._initial_state(contract["task_id"], contract["epoch"]))
    if replay != part["state"]:
        raise RuntimeError("event replay differs from planned state")
    rt._atomic_write(path / "runtime/state.yaml", rt._yaml_dump(replay))


def _finish(plan, published=None):
    if not _ours(plan):
        raise RuntimeError("unverified publication")
    for part in plan["parts"]:
        path = Path(part["after"])
        _event_present(path, part)
        if rt._read_contract(path)["task_id"] != part["event"]["task_id"]:
            raise RuntimeError("participant identity mismatch")
        ReceiptStore(path).preflight(_receipt(plan, part))
    for part in plan["parts"]:
        _install(part)
    receipts = [ReceiptStore(part["after"]).write(_receipt(plan, part, published)) for part in plan["parts"]]
    for part in plan["parts"]:
        path = Path(part["after"])
        _write_legacy(path, part["legacy"])
        rt._write_state_projections(path, part["state"], placement=True)
        rt._write_index(path, rt._read_contract(path))
    for part, receipt in zip(plan["parts"], receipts, strict=True):
        path = Path(part["after"])
        snap = rt.readback_runtime(path)
        if snap["events"][-1] != part["event"] or receipt not in snap["receipts"] or snap["state"] != part["state"]:
            raise RuntimeError("placement readback failed")
        if part["role"] in {"child", "descendant"}:
            _verify_edge(path, Path(plan["target_root"]), snap)
    return receipts


def _indexes(plan):
    results = {}
    for root in plan["roots"]:
        try:
            api = runpy.run_path(str(Path(__file__).parents[1] / "scripts/update-index.py"))
            lease = rt._held_locks()[str(rt._collection_lock_path(Path(root)))]
            api["refresh_collection"](root, lease.fileno())
            results[root] = {"ok": True}
        except Exception as exc:
            results[root] = {"ok": False, "error": str(exc), "retry": "update-index.py --tasks-dir " + root}
    return results


def _result(plan, receipts, *, replay=False):
    try:
        indexes = {} if replay else _indexes(plan)
    except Exception as exc:
        indexes = {root: {"ok": False, "error": str(exc), "retry": "update-index.py --tasks-dir " + root}
                   for root in plan["roots"]}
    return dict(ok=True, code="OK", exit_code=0, command=plan["changes"]["operation"], mode="W",
                mutation_applied=not replay, replayed=replay, readback=True, destination=str(_locations(plan)[1]),
                receipts=receipts, indexes=indexes, invalidated_roots=[] if replay else plan["roots"],
                stale_roots=[root for root, status in indexes.items() if not status["ok"]],
                root_indexes_stale=None if replay else not all(
                    index["ok"] for index in indexes.values()),
                write_set=[] if replay else [part["after"] for part in plan["parts"]])


def _phase(plan, phase, **details):
    for name in plan["roots"]:
        journal.advance(Path(name), plan, phase, **details)


def _verify_payload(plan):
    """An inode match alone is not evidence that copied user data survived."""
    _, dst = _locations(plan)
    mutable = set()
    for part in plan["parts"]:
        if part["role"] not in {"child", "descendant"}:
            continue
        prefix = Path(part["after"]).relative_to(dst)
        receipt_id = _receipt(plan, part)["receipt_id"]
        names = {LOG, "runtime/state.yaml", "runtime/state/projection-manifest.json", "INDEX",
                 "TASK.md", "metadata", "needs_recovery.json", f"runtime/receipts/{receipt_id}.json"}
        if part["contract"] != part["original"]:
            names.update({"task-contract.yaml", "runtime/state/source-manifest.json"})
        if part["legacy"] is not None:
            names.add(".hermes-task.json")
        mutable.update(str(prefix / name) for name in names)
    def immutable(entries):
        return {k: v for k, v in entries.items() if k not in mutable}
    if immutable(_manifest(dst)) != immutable(plan["manifest"]):
        raise MutationRejected("CAS_CONFLICT", "transport payload changed; preserve both locations")


def _discard_source(plan):
    if plan["transport"] != "copy-verify-publish":
        return
    src, _ = _locations(plan)
    if not _ours(plan):
        raise RuntimeError("destination no longer belongs to this transaction")
    _verify_payload(plan)
    quarantine = src.parent / (".reparent-cleanup-" + content_digest(plan))
    if os.path.lexists(src):
        if _identity(src) != plan["source_identity"] or transfer.inventory(src).digest != plan["inventory"]:
            raise RuntimeError("refusing cleanup of changed source")
        transfer._rename_noreplace(src, quarantine)
        transfer._flush(src.parent)
    if os.path.lexists(quarantine):
        if _identity(quarantine) != plan["source_identity"]:
            raise RuntimeError("quarantine identity mismatch")
        # Retrying interrupted removal may encounter a subset, never new bytes.
        remaining = _manifest(quarantine)
        if any(plan["manifest"].get(name) != value for name, value in remaining.items()):
            raise RuntimeError("quarantined files changed")
        shutil.rmtree(quarantine)
        transfer._flush(src.parent)


def _undo_uncommitted(plan):
    src, dst = _locations(plan)
    if _ours(plan):
        rt.assert_safe_path(dst, root=Path(plan["target_root"]))
        first = plan["parts"][0]
        if _event_present(dst, first):
            raise RuntimeError("event already committed")
        if plan["transport"] == "copy-verify-publish" and transfer.inventory(src).digest != plan["inventory"]:
            raise RuntimeError("source drift before rollback")
        contract = rt.assert_safe_path(dst / "task-contract.yaml", root=dst, require_regular=True)
        if contract.read_bytes() != first["original"].encode():
            if contract.read_bytes() != first["contract"].encode():
                raise RuntimeError("contract drift before rollback")
            rt._atomic_write(contract, first["original"])
        if first["original"] != first["contract"]:
            rt._write_source_manifest(dst)
        if _manifest(dst) != plan["manifest"]:
            raise RuntimeError("destination drift before rollback")
        if plan["transport"] == "rename":
            transfer._rename_noreplace(dst, src)
        elif plan["transport"] == "copy-verify-publish":
            shutil.rmtree(dst)
    elif not src.is_dir():
        raise RuntimeError("cannot prove ownership of published directory")
    if plan["mkdir"] and dst.parent.is_dir() and not dst.parent.is_symlink() and not any(dst.parent.iterdir()):
        dst.parent.rmdir()
    rt.readback_runtime(src)
    for root in map(Path, plan["roots"]):
        record = journal.history(root)[0].get(plan["request"]["request_id"])
        if record and record["phase"] != "aborted":
            journal.advance(root, plan, "aborted")


def _pending(plan, exc):
    from phase3.service import error_result
    key = content_digest(plan)
    marker = canonicalize({"schema": "placement-recovery", "transaction": key}) + "\n"
    errors = []
    for part in plan["parts"]:
        path = Path(part["after"])
        try:
            if not path.is_symlink() and path.is_dir() and (part["role"] in {"source_parent", "target_parent"} or _ours(plan)):
                location = rt.assert_safe_path(path / "needs_recovery.json", root=path, require_regular=True)
                if not location.exists():
                    rt._atomic_write(location, marker)
        except (OSError, RuntimeError) as fail:
            errors.append(str(fail))
    return error_result("RECOVERY_REQUIRED", str(exc), mutation_applied=True,
                        details={"transaction": key, "request_id": plan["request"]["request_id"],
                                 "marker_errors": errors, "command": "reparent-resume"})


def _commit(plan):
    with journal.owning(plan):
        try:
            _phase(plan, "prepared")
            published = _publish(plan)
            _phase(plan, "published", manifest_digest=content_digest(published))
            receipts = _finish(plan, published)
            _phase(plan, "verified", receipts=[r["digest"] for r in receipts])
            _discard_source(plan)
            _phase(plan, "committed")
        except Exception as exc:
            try:
                _undo_uncommitted(plan)
            except Exception:
                return _pending(plan, exc)
            raise MutationRejected("BLOCKED", f"placement aborted: {exc}") from exc
    return _result(plan, receipts)


def place(service, command, request, actor, *, target_authorized_root=None, target_parent=None):
    req = _request(request)
    if req["schema"] != command + "-request":
        raise MutationRejected("SCHEMA_INVALID", "operation mismatch")
    src = service.authorized_root
    dst = src if target_authorized_root is None else rt.assert_safe_path(target_authorized_root, allow_missing=False)
    options = dict(target_authorized_root=dst, target_parent=target_parent)
    key = req["request_id"]
    record = journal.history(src)[0].get(key)
    if record:
        plan = record["plan"]
        locations = _locations(plan)
        # A committed child-rename is replayed from the renamed (after) address.
        accepted = {locations[0], locations[1]} if plan["changes"]["operation"] == "child-rename" else {locations[0]}
        if (plan["request"] != req or str(src) != plan["source_root"] or str(dst) != plan["target_root"]
                or service.root not in accepted or (target_parent is not None
                and Path(target_parent) != _locations(plan)[1].parent.parent)):
            raise MutationRejected("REPLAY_CONFLICT", "request already used for another placement")
        if record["phase"] != "committed":
            raise MutationRejected("BLOCKED", "placement not committed; inspect journal")
        with ExitStack() as locks:
            for root in sorted({src, dst}):
                locks.enter_context(rt._collection_write_lock(root))
                if journal.history(root)[0].get(key) != record:
                    raise MutationRejected("REPLAY_CONFLICT", "participant journal mismatch")
            receipts = []
            for part in plan["parts"]:
                expected = _receipt(plan, part)
                try:
                    path = Path(part["after"])
                    snap = rt.readback_runtime(path)
                    if expected not in snap["receipts"] or part["event"] not in snap["events"]:
                        raise RuntimeError("missing original event or receipt")
                    if part["role"] in {"child", "descendant"}:
                        _verify_edge(path, dst, snap)
                except (OSError, ValueError, RuntimeError, KeyError) as exc:
                    raise MutationRejected("REPLAY_CONFLICT", f"cannot verify original result: {exc}") from exc
                receipts.append(expected)
            if record["receipts"] != [r["digest"] for r in receipts]:
                raise MutationRejected("REPLAY_CONFLICT", "receipt inventory differs from journal")
            return _result(plan, receipts, replay=True)
    with _locked_binding(service.root, src, req, actor=actor, **options) as prepared:
        _authorize_depth(prepared["report"], req, service.core.authorization_verifier)
        if any(key in journal.history(root)[0] for root in {src, dst}):
            raise MutationRejected("REPLAY_CONFLICT", "request already used")
        with _placement_drift(prepared["report"]):
            plan = _prepare(prepared, req, actor)
        return _commit(plan)
