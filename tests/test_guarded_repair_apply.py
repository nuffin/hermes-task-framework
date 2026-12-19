from __future__ import annotations

import base64
import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService, _event, _refresh_index, _restore_bytes, _snapshot_bytes
import phase2.repair as repair_module
from phase2.repair import _read_json_object, _repair_receipt_source, repair_apply, repair_check, repair_dry_run, repair_fill_plan, reindex
from phase2.receipts import ReceiptStore, build_receipt, legacy_repair_receipt_equivalent
from phase3.service import GuardedMutationService, invoke
from phase3.registry import command_contract
from phase2.runtime import EventStore, PathSecurityError, RuntimeIntegrityError, _dispatch_attempt_binding, _projection_manifest_value, readback_runtime
from phase2.validator import canonicalize, content_digest
from schema.artifact import inspect_artifact_tree


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract(task_id: str = "repair-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Repair task", "description": "repair test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"],
    }


def steps() -> list[dict]:
    return [{"step_id": "step-1", "title": "step", "objective": "execute step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["input"], "outputs": ["output"],
             "acceptance": ["output is readable"]}]


def make_service(root: Path) -> GuardedMutationService:
    MutationService(root).bootstrap(contract(), steps=steps(), actor=actor("bootstrap"))
    return GuardedMutationService(root)


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and p.name not in {".task-framework-runtime.lock"}}


def apply(service: GuardedMutationService, plan: dict, *, name: str = "repair") -> dict:
    bound_actor = actor(name)
    bound_actor["task_root"] = str(service.root)
    return service.repair(
        "apply", plan=plan, plan_digest=plan["plan_digest"],
        approval={"approved": True, "plan_digest": plan["plan_digest"],
                  "actor_identity_digest": content_digest(bound_actor),
                  "authorized_root": str(service.authorized_root), "scope": plan["scope"]},
        actor=bound_actor,
    )


def test_fill_plan_distinguishes_stale_index_and_missing_output_entries(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    output = root / "output" / "docs"
    output.mkdir(parents=True, exist_ok=True)
    (output / "new.md").write_text("new\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")

    report = repair_check(root)
    plan = repair_fill_plan(root, report, authorized_root=root.parent)
    assert report["source_valid"] is True
    assert any(item["code"] == "INDEX_DRIFT" for item in report["findings_detail"])
    assert "output/docs/new.md" not in index["entries"]
    assert [item["path"] for item in plan["write_set"]] == ["INDEX"]
    assert all(item["inspect_only"] for item in plan["findings"] if item.get("inspect_only"))


def test_valid_plan_digest_apply_receipt_readback_and_recovery_cleanup(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    (root / "output").mkdir(exist_ok=True)
    (root / "output" / "artifact.txt").write_text("artifact\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"].remove("runtime/steps/step-1/LOG.md")
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": "seeded-marker-fact"}) + "\n", encoding="utf-8")
    (root / ".mutation-journal.json").write_text(json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n", encoding="utf-8")

    plan = repair_fill_plan(root, authorized_root=root.parent)
    assert len(plan["plan_digest"]) == 64
    result = apply(service, plan)
    assert result["code"] == "OK"
    assert result["mutation_applied"] is True
    assert result["readback"] is True
    assert result["receipt"]["kind"] == "repair"
    assert "attempt_id" not in result["receipt"]
    assert result["receipt"]["readback_digest"] == result["receipt"]["digest"]
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    history = [json.loads(line) for line in (root / ".mutation-recovery-history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {entry["record"]["phase"] for entry in history if entry["path"] == ".mutation-journal.json"} == {"needs_recovery"}
    assert any(entry["record"].get("error") == "seeded-marker-fact" for entry in history if entry["path"] == "needs_recovery.json")
    assert all(entry["raw_digest"] == content_digest(base64.b64decode(entry["raw_base64"])) for entry in history)
    assert service.describe()["snapshot"]["state"]["execution_state"] == "PENDING"
    assert readback_runtime(root)["snapshot_id"] == result["snapshot_id"]
    assert result["recovery_history"]["digest"] == result["recovery_history_digest"]
    assert result["recovery_history"]["entries"]


def test_repair_after_dispatch_binds_attempt_and_allows_execution_record(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    evidence_path = root / "runtime" / "evidence" / "result.txt"
    evidence_path.write_text("result\n", encoding="utf-8")
    evidence_digest = content_digest(evidence_path.read_bytes())

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    (root / "INDEX").write_text(
        json.dumps({**index, "entries": [
            entry for entry in index["entries"] if entry != "runtime/evidence/result.txt"
        ]}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (root / "needs_recovery.json").write_text(
        json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True}) + "\n",
        encoding="utf-8",
    )
    (root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n",
        encoding="utf-8",
    )

    plan = repair_fill_plan(root, authorized_root=root.parent)
    result = apply(service, plan)
    attempt_id = dispatch["state"]["attempt_id"]
    assert result["code"] == "OK"
    assert result["receipt"]["attempt_id"] == attempt_id
    assert readback_runtime(root)["state"]["attempt_id"] == attempt_id

    evidence = [{
        "evidence_id": "e1", "task_id": "repair-task", "step_id": "step-1",
        "epoch": 0, "kind": "readback", "path": "runtime/evidence/result.txt",
        "digest": evidence_digest, "readback_digest": evidence_digest,
    }]
    execution = service.execution_record(
        "SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id,
        result_id="execution", evidence=evidence,
    )
    assert execution["state"]["execution_state"] == "SUCCEEDED"
    assert execution["receipt"]["attempt_id"] == attempt_id


def test_guarded_recovery_replays_legacy_receipt_without_overwriting_it(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    attempt_id = dispatch["state"]["attempt_id"]
    evidence_path = root / "runtime" / "evidence" / "result.txt"
    evidence_path.write_text("result\n", encoding="utf-8")

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = [entry for entry in index["entries"] if entry != "runtime/evidence/result.txt"]
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(
        json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True}) + "\n",
        encoding="utf-8",
    )
    (root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n",
        encoding="utf-8",
    )

    original_build_receipt = repair_module.build_receipt
    original_write = repair_module.ReceiptStore.write
    original_readback = repair_module._readback_runtime_unlocked
    receipt_written = False

    def old_build_receipt(**kwargs):
        kwargs.pop("attempt_id", None)
        return original_build_receipt(**kwargs)

    def old_write(store, receipt):
        nonlocal receipt_written
        assert "attempt_id" not in receipt
        value = original_write(store, receipt)
        receipt_written = True
        return value

    def interrupt_after_receipt(root_value, *args, **kwargs):
        if receipt_written:
            raise RuntimeIntegrityError("seeded pre-fix interruption after legacy receipt")
        return original_readback(root_value, *args, **kwargs)

    monkeypatch.setattr(repair_module, "build_receipt", old_build_receipt)
    monkeypatch.setattr(repair_module.ReceiptStore, "write", old_write)
    monkeypatch.setattr(repair_module, "_readback_runtime_unlocked", interrupt_after_receipt)

    first_plan = repair_fill_plan(root, authorized_root=root.parent)
    first = apply(service, first_plan, name="legacy-seed")
    assert first["code"] == "BLOCKED"
    receipt_path = root / next(item["path"] for item in first_plan["system_set"] if item["action"] == "record-receipt")
    legacy_bytes = receipt_path.read_bytes()
    legacy = json.loads(legacy_bytes)
    assert "attempt_id" not in legacy
    assert (root / "needs_recovery.json").exists()
    assert (root / ".mutation-journal.json").exists()

    monkeypatch.undo()
    second_plan = repair_fill_plan(root, authorized_root=root.parent)
    second = apply(service, second_plan)
    assert second["code"] == "OK", second
    assert "attempt_id" not in second["receipt"]
    assert receipt_path.read_bytes() == legacy_bytes
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()

    evidence_digest = content_digest(evidence_path.read_bytes())
    evidence = [{
        "evidence_id": "e1", "task_id": "repair-task", "step_id": "step-1",
        "epoch": 0, "kind": "readback", "path": "runtime/evidence/result.txt",
        "digest": evidence_digest, "readback_digest": evidence_digest,
    }]
    execution = service.execution_record(
        "SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id,
        result_id="execution-after-legacy-recovery", evidence=evidence,
    )
    assert execution["state"]["execution_state"] == "SUCCEEDED"
    assert execution["receipt"]["attempt_id"] == attempt_id


def test_readback_rejects_malformed_legacy_repair_receipt(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    event = dispatch["event"]
    receipt = build_receipt(
        task_id="repair-task", epoch=0, kind="repair",
        result={"operation": "repair-apply"}, source_digest=content_digest(event),
        receipt_id=f"receipt-repair-apply-{content_digest(event)[:20]}",
        identity=event["actor"],
    )
    ReceiptStore(root).write(receipt)

    with pytest.raises(RuntimeIntegrityError, match="legacy receipt binding mismatch"):
        readback_runtime(root)


def test_legacy_binding_rejects_ambiguous_dispatch_attempts():
    events = [
        {"event_type": "DISPATCHED", "task_id": "repair-task", "payload": {"attempt_id": "attempt-1"}},
        {"event_type": "DISPATCHED", "task_id": "repair-task", "payload": {"attempt_id": "attempt-2"}},
    ]
    with pytest.raises(RuntimeIntegrityError, match="exactly one canonical DISPATCHED"):
        _dispatch_attempt_binding(events, task_id="repair-task", state={"attempt_id": "attempt-1"})


def test_repair_after_later_final_review_binds_original_dispatch_attempt(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    attempt_id = dispatch["state"]["attempt_id"]
    artifact = root / "runtime" / "evidence" / "final.txt"
    artifact.write_text("final\n", encoding="utf-8")
    artifact_digest = content_digest(artifact.read_bytes())
    evidence = [{
        "evidence_id": "e1", "task_id": "repair-task", "step_id": "step-1",
        "epoch": 0, "kind": "readback", "path": "runtime/evidence/final.txt",
        "digest": artifact_digest, "readback_digest": artifact_digest,
    }]
    service.execution_record(
        "SUCCEEDED", actor=actor("execution"), attempt_id=attempt_id,
        result_id="execution", evidence=evidence,
    )
    service.review_record(
        "ACCEPTED", actor=actor("review"), attempt_id=attempt_id,
        result_id="review",
    )
    review_receipt = next(item for item in service.core.receipts.list() if item["kind"] == "review")
    final_review = service.final_review(
        "ACCEPTED", actor=actor("final"), reviewer_identity=actor("final"),
        final_artifact_path=artifact, final_artifact_digest=artifact_digest,
        final_artifact_readback_digest=artifact_digest, scope=["step-1"],
        review_receipt_id=review_receipt["receipt_id"], result_id="final-review",
    )
    assert final_review["event"]["event_type"] == "FINAL_REVIEW_RECORDED"
    assert "attempt_id" not in final_review["event"]

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(
        json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True}) + "\n",
        encoding="utf-8",
    )
    (root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n",
        encoding="utf-8",
    )

    plan = repair_fill_plan(root, authorized_root=root.parent)
    result = apply(service, plan)
    assert result["code"] == "OK"
    assert result["receipt"]["attempt_id"] == attempt_id
    assert result["receipt"]["source_digest"] == content_digest(dispatch["event"])
    assert readback_runtime(root)["state"]["attempt_id"] == attempt_id


def test_repair_receipt_source_rejects_multiple_dispatch_events():
    event = {"event_type": "DISPATCHED", "payload": {"attempt_id": "attempt-1"}}
    snapshot_value = {
        "contract": {"task_id": "repair-task"}, "state": {"attempt_id": "attempt-1"},
        "events": [event, {**event, "payload": {"attempt_id": "attempt-2"}}],
    }
    with pytest.raises(RuntimeIntegrityError, match="exactly one canonical DISPATCHED"):
        _repair_receipt_source(snapshot_value)


def test_repair_receipt_source_rejects_mismatched_dispatch_attempt_data():
    snapshot_value = {
        "contract": {"task_id": "repair-task"}, "state": {"attempt_id": "attempt-1"},
        "events": [{
            "event_type": "DISPATCHED", "epoch": 0, "actor": actor("dispatch"),
            "payload": {
                "attempt_id": "attempt-1",
                "attempt": {"attempt_id": "attempt-2", "task_id": "repair-task", "epoch": 0},
            },
        }],
    }
    with pytest.raises(RuntimeIntegrityError, match="attempt data mismatches"):
        _repair_receipt_source(snapshot_value)


@pytest.mark.parametrize(
    "nested_attempt",
    [None, {}, {"attempt_id": ""}, {"attempt_id": 7}],
)
def test_nested_dispatch_attempt_is_strict_and_zero_write(
    tmp_path, nested_attempt,
):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    event = copy.deepcopy(dispatch["event"])
    event["payload"]["attempt"] = nested_attempt
    events = [event]
    state = {"attempt_id": dispatch["state"]["attempt_id"]}
    before = snapshot(root)

    with pytest.raises(RuntimeIntegrityError):
        _dispatch_attempt_binding(events, task_id="repair-task", state=state)
    with pytest.raises(RuntimeIntegrityError):
        _repair_receipt_source({
            "contract": {"task_id": "repair-task"},
            "state": state,
            "events": events,
        })
    assert snapshot(root) == before
    assert readback_runtime(root)["state"]["attempt_id"] == state["attempt_id"]


@pytest.mark.parametrize("field", ["actor", "plan_digest", "canonical_snapshot_digest", "write_expected_digest"])
def test_legacy_receipt_equivalence_rejects_forged_operation_fields(field):
    source_digest = "a" * 64
    result = {
        "ok": True, "operation": "repair-apply", "mode": "W", "scope": "task-root",
        "actor": actor("dispatch"), "plan_digest": "b" * 64,
        "canonical_snapshot_digest": "c" * 64,
        "pre_receipt_snapshot_id": "d" * 64,
        "evidence": [],
        "write_set": [{
            "schema": "repair-write", "version": "v1", "action": "rebuild-index",
            "path": "INDEX", "operation": "update", "owner": "runtime-reducer",
            "scope": "task-root", "expected_digest": "e" * 64,
        }],
    }
    expected = build_receipt(
        task_id="repair-task", epoch=0, kind="repair", result=result,
        source_digest=source_digest, receipt_id="receipt-repair-apply-test",
        attempt_id="attempt-1", created_at="2026-01-01T00:00:00Z",
        identity=result["actor"],
    )
    forged_result = copy.deepcopy(result)
    if field == "actor":
        forged_result["actor"] = actor("forged")
    elif field == "plan_digest":
        forged_result["plan_digest"] = "f" * 64
    elif field == "canonical_snapshot_digest":
        forged_result["canonical_snapshot_digest"] = "f" * 64
    else:
        forged_result["write_set"][0]["expected_digest"] = "f" * 64
    prior = build_receipt(
        task_id="repair-task", epoch=0, kind="repair", result=forged_result,
        source_digest=source_digest, receipt_id="receipt-repair-apply-test",
        created_at="2026-01-01T00:00:00Z", identity=result["actor"],
    )
    context = {
        "plan_digests": {result["plan_digest"]},
        "canonical_snapshot_digests": {result["canonical_snapshot_digest"]},
        "pre_receipt_snapshot_ids": {result["pre_receipt_snapshot_id"]},
        "expected_digests": {"INDEX": {result["write_set"][0]["expected_digest"]}},
    }
    assert not legacy_repair_receipt_equivalent(
        prior, expected, replay_context=context,
    )


def test_mixed_legacy_recovery_contexts_reject_before_any_write(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    event = dispatch["event"]
    source_digest = content_digest(event)
    attempt_id = dispatch["state"]["attempt_id"]
    write_set = [{
        "schema": "repair-write", "version": "v1", "action": "rebuild-index",
        "path": "INDEX", "operation": "update", "owner": "runtime-reducer",
        "scope": "task-root",
    }]

    def context(suffix: str) -> dict:
        return {
            "source_digest": source_digest, "attempt_id": attempt_id,
            "actor": copy.deepcopy(event["actor"]),
            "plan_digest": suffix * 64,
            "canonical_snapshot_digest": (chr(ord(suffix) + 1) * 64),
            "pre_receipt_snapshot_id": (chr(ord(suffix) + 2) * 64),
            "write_set": [{**write_set[0], "expected_digest": (chr(ord(suffix) + 3) * 64)}],
            "evidence": [{"path": f"evidence-{suffix}", "digest": suffix * 64}],
        }

    first = context("a")
    second = context("d")
    mixed_result = {
        "ok": True, "operation": "repair-apply", "mode": "W", "scope": "task-root",
        "actor": copy.deepcopy(event["actor"]),
        "plan_digest": first["plan_digest"],
        "canonical_snapshot_digest": second["canonical_snapshot_digest"],
        "pre_receipt_snapshot_id": first["pre_receipt_snapshot_id"],
        "evidence": second["evidence"],
        "write_set": copy.deepcopy(second["write_set"]),
    }
    receipt = build_receipt(
        task_id="repair-task", epoch=event["epoch"], kind="repair",
        result=mixed_result, source_digest=source_digest,
        receipt_id=f"receipt-repair-apply-{source_digest[:20]}",
        step_id=event.get("step_id"), identity=event["actor"],
        created_at="2026-01-01T00:00:00Z",
    )
    ReceiptStore(root).write(receipt)

    journal = {
        "schema": "mutation-journal", "version": "v1", "phase": "prepared",
        "root": str(root), "receipt_context": first,
    }
    (root / ".mutation-journal.json").write_text(
        canonicalize(journal) + "\n", encoding="utf-8",
    )
    raw_second = (canonicalize({
        **journal, "receipt_context": second,
    }) + "\n").encode("utf-8")
    history_entry = {
        "schema": "mutation-recovery-history", "version": "v1",
        "stage": "before-apply", "path": ".mutation-journal.json",
        "raw_base64": base64.b64encode(raw_second).decode("ascii"),
        "raw_digest": content_digest(raw_second),
        "record": {**journal, "receipt_context": second},
        "record_digest": content_digest({**journal, "receipt_context": second}),
        "sequence": 1,
    }
    (root / ".mutation-recovery-history.jsonl").write_text(
        canonicalize(history_entry) + "\n", encoding="utf-8",
    )

    before = snapshot(root)
    with pytest.raises(RuntimeIntegrityError, match="legacy receipt binding mismatch"):
        readback_runtime(root)
    assert snapshot(root) == before


def test_readback_rejects_repair_receipt_with_arbitrary_attempt_binding(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    event = dispatch["event"]
    bad_receipt = build_receipt(
        task_id="repair-task", epoch=0, kind="repair",
        result={"ok": True}, source_digest=content_digest(event),
        receipt_id="receipt-repair-apply-arbitrary-attempt",
        step_id=event.get("step_id"), attempt_id="attempt-arbitrary",
        identity=event["actor"],
    )
    ReceiptStore(root).write(bad_receipt)

    with pytest.raises(RuntimeIntegrityError, match="receipt attempt binding mismatch"):
        readback_runtime(root)


def _copy_eir_legacy_fixture(tmp_path: Path) -> Path:
    """Copy the isolated EIR artifact and bind only movable root paths."""
    source = ROOT / "tests" / "fixtures" / "eir-legacy-receipt"
    root = tmp_path / "eir-legacy-receipt"
    shutil.copytree(source, root)
    for path in root.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)

    journal_path = root / ".mutation-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["root"] = str(root)
    journal_path.write_text(canonicalize(journal) + "\n", encoding="utf-8")

    history_path = root / ".mutation-recovery-history.jsonl"
    entries = [
        json.loads(line)
        for line in history_path.read_text(encoding="utf-8").splitlines()
    ]
    original_raw = {}
    for entry in entries:
        raw = base64.b64decode(entry["raw_base64"], validate=True)
        assert entry["raw_digest"] == content_digest(raw)
        assert json.loads(raw.decode("utf-8")) == entry["record"]
        assert entry["record_digest"] == content_digest(entry["record"])
        original_raw[entry["sequence"]] = {
            "raw_base64": entry["raw_base64"],
            "raw_digest": entry["raw_digest"],
            "record_digest": entry["record_digest"],
        }

    path_bound_sequences = set()
    for entry in entries:
        record = entry.get("record")
        if isinstance(record, dict) and "root" in record:
            path_bound_sequences.add(entry["sequence"])
            record["root"] = str(root)
            raw = (canonicalize(record) + "\n").encode("utf-8")
            entry["raw_base64"] = base64.b64encode(raw).decode("ascii")
            entry["raw_digest"] = content_digest(raw)
            entry["record_digest"] = content_digest(record)
    assert path_bound_sequences == {1, 4}
    journal_record = next(
        entry["record"] for entry in entries
        if entry["sequence"] == 4 and isinstance(entry.get("record"), dict)
    )
    journal_record["previous_journal_digest"] = next(
        entry["raw_digest"] for entry in entries if entry.get("sequence") == 1
    )
    journal_record["previous_recovery_digest"] = next(
        entry["raw_digest"] for entry in entries if entry.get("sequence") == 2
    )
    raw = (canonicalize(journal_record) + "\n").encode("utf-8")
    written_entry = next(entry for entry in entries if entry.get("sequence") == 4)
    written_entry["raw_base64"] = base64.b64encode(raw).decode("ascii")
    written_entry["raw_digest"] = content_digest(raw)
    written_entry["record_digest"] = content_digest(journal_record)
    for entry in entries:
        if entry["sequence"] not in path_bound_sequences:
            assert {
                key: entry[key]
                for key in ("raw_base64", "raw_digest", "record_digest")
            } == original_raw[entry["sequence"]]
        decoded = base64.b64decode(entry["raw_base64"], validate=True)
        assert entry["raw_digest"] == content_digest(decoded)
        assert json.loads(decoded.decode("utf-8")) == entry["record"]
        assert entry["record_digest"] == content_digest(entry["record"])
    history = [canonicalize(entry) for entry in entries]
    history_path.write_text("\n".join(history) + "\n", encoding="utf-8")
    return root


def test_exact_eir_legacy_receipt_recovery_preserves_bytes_and_continues_execution(tmp_path):
    root = _copy_eir_legacy_fixture(tmp_path)
    receipt_path = root / "runtime" / "receipts" / "receipt-repair-apply-5f2179a85d9f23916907.json"
    legacy_bytes = receipt_path.read_bytes()
    legacy = json.loads(legacy_bytes)
    assert "attempt_id" not in legacy
    assert legacy["receipt_id"] == "receipt-repair-apply-5f2179a85d9f23916907"
    assert legacy["source_digest"] == "5f2179a85d9f23916907f674631cf07b49c136845e8637bef90be5ba67253a02"
    assert legacy["result"]["plan_digest"] == "ce37aa1abaa7854010cebb2e2af5ed041a958bfff975a643f8ca5362482ff19b"

    report = repair_check(root)
    assert report["source_valid"] is True
    plan = repair_fill_plan(root, report, authorized_root=root.parent)
    assert [item["action"] for item in plan["write_set"]] == ["rebuild-index"]
    dry_run = repair_dry_run(root, plan, plan["plan_digest"])
    assert dry_run["code"] == "OK"
    assert dry_run["write_set"] == plan["write_set"]

    # The copied fixture is already a canonical, dispatched recovery state;
    # do not bootstrap over its unresolved journal and marker.
    result = apply(GuardedMutationService(root), plan, name="eir-legacy-repair")
    assert result["code"] == "OK"
    assert result["mutation_applied"] is True
    assert result["readback"] is True
    assert receipt_path.read_bytes() == legacy_bytes
    assert "attempt_id" not in result["receipt"]
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert hashlib.sha256((root / "output" / "analysis.md").read_bytes()).hexdigest() == (
        "91a024fc6f8d1ff55b3f44a9542bd54cd46e00bd23de76fcb7889e6790d6d000"
    )

    runtime = readback_runtime(root)
    attempt_id = runtime["state"]["attempt_id"]
    execution_actor = actor("eir-execution")
    report_digest = content_digest((root / "output" / "analysis.md").read_bytes())
    evidence = [{
        "evidence_id": "eir-legacy-report",
        "task_id": runtime["contract"]["task_id"],
        "step_id": "L2-1-source-contract-analysis",
        "epoch": 0,
        "kind": "readback",
        "path": "output/analysis.md",
        "digest": report_digest,
        "readback_digest": report_digest,
    }]
    execution = GuardedMutationService(root).execution_record(
        "SUCCEEDED", actor=execution_actor, attempt_id=attempt_id,
        result_id="eir-legacy-execution", evidence=evidence,
    )
    assert execution["state"]["execution_state"] == "SUCCEEDED"
    assert execution["receipt"]["attempt_id"] == "attempt-7d3b70c0e2d32efd600a1b5c"
    assert readback_runtime(root)["state"]["execution_state"] == "SUCCEEDED"


@pytest.mark.parametrize("variant", ["receipt", "attempt", "context"])
def test_exact_eir_legacy_changed_binding_is_zero_write(tmp_path, variant):
    root = _copy_eir_legacy_fixture(tmp_path)
    receipt_path = root / "runtime" / "receipts" / "receipt-repair-apply-5f2179a85d9f23916907.json"
    if variant == "receipt":
        value = json.loads(receipt_path.read_text(encoding="utf-8"))
        value["result"]["plan_digest"] = "0" * 64
        unsigned = {key: item for key, item in value.items() if key not in {"digest", "readback_digest"}}
        value["digest"] = content_digest(unsigned)
        value["readback_digest"] = value["digest"]
        receipt_path.write_text(canonicalize(value) + "\n", encoding="utf-8")
    elif variant == "attempt":
        events_path = root / "runtime" / "state" / "events.jsonl"
        event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[1])
        event["payload"]["attempt"]["attempt_id"] = "attempt-forged"
        event["payload"]["attempt_id"] = "attempt-forged"
        events_path.write_text(
            events_path.read_text(encoding="utf-8").splitlines()[0] + "\n"
            + canonicalize(event) + "\n", encoding="utf-8",
        )
    else:
        journal_path = root / ".mutation-journal.json"
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        journal["root"] = str(root.parent / "forged-root")
        journal_path.write_text(canonicalize(journal) + "\n", encoding="utf-8")

    before = snapshot(root)
    plan = repair_fill_plan(root, authorized_root=root.parent)
    assert plan["write_set"] == []
    assert plan["system_set"] == []
    assert snapshot(root) == before


@pytest.mark.parametrize("kind", ["bad-digest", "unknown-action", "external-action", "symlink-action"])
def test_invalid_plan_is_zero_ordinary_writes(tmp_path, kind):
    root = tmp_path / "task"
    service = make_service(root)
    (root / "output").mkdir(exist_ok=True)
    (root / "output" / "artifact.txt").write_text("artifact\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    candidate = copy.deepcopy(plan)
    if kind == "bad-digest":
        supplied = "0" * 64
    else:
        action = candidate["write_set"][0]
        if kind == "unknown-action":
            action["action"] = "delete-task"
        elif kind == "external-action":
            action["path"] = "repos/escape"
        else:
            link = root / "output" / "link"
            link.symlink_to(root / "INDEX")
            action["path"] = "output/link"
        candidate["plan_digest"] = hashlib.sha256(json.dumps({k: candidate[k] for k in candidate if k != "plan_digest"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        supplied = candidate["plan_digest"]
    before = snapshot(root)
    invalid_actor = actor("invalid")
    invalid_actor["task_root"] = str(root)
    result = service.repair("apply", plan=candidate, plan_digest=supplied, approval={"approved": True, "plan_digest": supplied, "actor_identity_digest": content_digest(invalid_actor), "authorized_root": str(root.parent), "scope": candidate["scope"]}, actor=invalid_actor)
    assert result["mutation_applied"] is False
    assert snapshot(root) == before


def test_reindex_apply_only_writes_index_and_excludes_external_boundaries(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    external = root / "repos" / "checkout"
    external.mkdir(parents=True, exist_ok=True)
    external_file = external / "do-not-write.txt"
    external_file.write_text("external\n", encoding="utf-8")
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    reindex_actor = actor("reindex")
    reindex_actor["task_root"] = str(root)
    result = service.reindex(mode="W", plan=plan, plan_digest=plan["plan_digest"], approval={"approved": True, "plan_digest": plan["plan_digest"], "actor_identity_digest": content_digest(reindex_actor), "authorized_root": str(root.parent), "scope": plan["scope"]}, actor=reindex_actor)
    assert result["code"] == "OK"
    assert [item["path"] for item in result["write_set"]] == ["INDEX"]
    assert external_file.read_text(encoding="utf-8") == "external\n"
    assert "repos/checkout/do-not-write.txt" not in json.loads((root / "INDEX").read_text(encoding="utf-8"))["entries"]


def test_recovery_incomplete_is_structured_and_does_not_clear_marker(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    marker = root / "needs_recovery.json"
    marker.write_text("not-json\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)
    result = apply(service, plan)
    assert result["mutation_applied"] is False
    assert result["code"] in {"RECOVERY_REQUIRED", "TARGET_NOT_AUTHORIZED", "BLOCKED"}
    assert marker.exists()


def test_public_apply_entrypoints_match_literal_command_contracts(tmp_path):
    direct_root = tmp_path / "direct"
    direct_service = make_service(direct_root)
    index = json.loads((direct_root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (direct_root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(direct_root, authorized_root=direct_root.parent)
    direct_actor = actor("direct")
    direct_actor["task_root"] = str(direct_root)
    approval = {"approved": True, "plan_digest": plan["plan_digest"],
                "actor_identity_digest": content_digest(direct_actor),
                "authorized_root": str(direct_root.parent), "scope": plan["scope"]}
    direct = repair_apply(direct_root, plan=plan, plan_digest=plan["plan_digest"],
                          approval=approval, actor=direct_actor,
                          authorized_root=direct_root.parent)
    assert direct["code"] == "OK"
    assert (direct["command"], direct["mode"], direct["mutation_applied"]) == ("repair-apply", "W", True)

    reindex_root = tmp_path / "reindex"
    reindex_service = make_service(reindex_root)
    index = json.loads((reindex_root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (reindex_root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    reindex_plan = repair_fill_plan(reindex_root, operation="reindex-apply", authorized_root=reindex_root.parent)
    reindex_actor = actor("reindex-direct")
    reindex_actor["task_root"] = str(reindex_root)
    reindex_approval = {"approved": True, "plan_digest": reindex_plan["plan_digest"],
                        "actor_identity_digest": content_digest(reindex_actor),
                        "authorized_root": str(reindex_root.parent), "scope": reindex_plan["scope"]}
    result = reindex(reindex_root, mode="W", apply=True, plan=reindex_plan,
                     plan_digest=reindex_plan["plan_digest"], approval=reindex_approval,
                     actor=reindex_actor, authorized_root=reindex_root.parent)
    assert result["code"] == "OK"
    assert (result["command"], result["mode"]) == ("reindex-apply", "W")
    assert "event" in result and result["event"] is None
    assert "event" not in command_contract("reindex-apply")["pipeline"]
    assert "reducer" not in command_contract("reindex-apply")["pipeline"]


@pytest.mark.parametrize("operation", ["repair-apply", "reindex-apply"])
def test_direct_w_apply_rejects_symlinked_authorized_root_before_any_write(tmp_path, operation):
    root = tmp_path / "task"
    make_service(root)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")

    real_authorized = root.parent
    valid_plan = repair_fill_plan(
        root, operation=operation, authorized_root=real_authorized,
    )
    bound_actor = actor(f"symlinked-authorized-{operation}")
    bound_actor["task_root"] = str(root)
    approval = {
        "approved": True,
        "plan_digest": valid_plan["plan_digest"],
        "actor_identity_digest": content_digest(bound_actor),
        "authorized_root": str(real_authorized),
        "scope": valid_plan["scope"],
    }
    authorized_alias = tmp_path / "authorized-alias"
    authorized_alias.symlink_to(real_authorized, target_is_directory=True)

    before = _ordinary_bytes(root)
    if operation == "repair-apply":
        result = repair_apply(
            root, plan=valid_plan, plan_digest=valid_plan["plan_digest"],
            approval=approval, actor=bound_actor,
            authorized_root=authorized_alias,
        )
    else:
        result = reindex(
            root, mode="W", apply=True, plan=valid_plan,
            plan_digest=valid_plan["plan_digest"], approval=approval,
            actor=bound_actor, authorized_root=authorized_alias,
        )

    assert result["code"] == "TARGET_NOT_AUTHORIZED"
    assert result["mutation_applied"] is False
    assert result["write_set"] == []
    assert _ordinary_bytes(root) == before


def test_plan_and_dry_run_reject_symlinked_authorized_root(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    authorized_alias = tmp_path / "authorized-alias"
    authorized_alias.symlink_to(root.parent, target_is_directory=True)

    refused_plan = repair_fill_plan(root, authorized_root=authorized_alias)
    assert refused_plan["ok"] is False
    assert refused_plan["code"] == "TARGET_NOT_AUTHORIZED"
    assert refused_plan["mutation_applied"] is False
    assert refused_plan["write_set"] == []

    refused_dry_run = repair_dry_run(root, refused_plan, "0" * 64)
    assert refused_dry_run["ok"] is False
    assert refused_dry_run["code"] == "TARGET_NOT_AUTHORIZED"
    assert refused_dry_run["mutation_applied"] is False
    assert refused_dry_run["write_set"] == []


def test_q_reindex_with_apply_is_rejected_before_any_write(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    q_actor = actor("q-contradiction")
    q_actor["task_root"] = str(root)
    approval = {
        "approved": True,
        "plan_digest": plan["plan_digest"],
        "actor_identity_digest": content_digest(q_actor),
        "authorized_root": str(root.parent),
        "scope": plan["scope"],
    }
    before = snapshot(root)
    result = reindex(
        root, mode="Q", apply=True, plan=plan, plan_digest=plan["plan_digest"],
        approval=approval, actor=q_actor, authorized_root=root.parent,
    )
    assert result["ok"] is False
    assert result["code"] == "SCHEMA_INVALID"
    assert (result["command"], result["mode"]) == ("reindex", "Q")
    assert result["mutation_applied"] is False
    assert result["write_set"] == []
    assert snapshot(root) == before


def test_mutation_scope_consumers_skip_symlinks_without_reading_or_removing_them(tmp_path, monkeypatch):
    # A link elsewhere in the task is not a transaction write target: the
    # snapshot, the INDEX refresh, and the restore skip it (never read, never
    # removed) instead of refusing the whole operation.
    root = tmp_path / "task"
    make_service(root)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("SECRET\n", encoding="utf-8")
    link = root / "output" / "link.txt"
    link.symlink_to(outside)
    _refuse_sentinel_reads(monkeypatch, outside)
    assert "output/link.txt" not in _snapshot_bytes(root)
    _refresh_index(root)
    _restore_bytes(root, {})
    assert link.is_symlink() and outside.read_text(encoding="utf-8") == "SECRET\n"


def test_artifact_inspection_rejects_projection_and_receipt_symlink_without_reading_target(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    outside = tmp_path / "outside-secret.json"
    outside.write_text("SECRET\n", encoding="utf-8")
    (root / "TASK.md").unlink()
    (root / "TASK.md").symlink_to(outside)
    (root / "runtime" / "receipts" / "receipt-secret.json").symlink_to(outside)
    report = inspect_artifact_tree(root)
    assert not report.valid
    assert {finding.code for finding in report.findings} >= {"SYMLINK_REFUSED"}
    assert all("SECRET" not in finding.message for finding in report.findings)


def test_registry_pipeline_and_path_contracts_are_explicit_and_complete():
    reconcile = command_contract("reconcile")
    repair = command_contract("repair-apply")
    reindex_contract = command_contract("reindex-apply")
    assert reconcile["projection_only"] is False
    assert reconcile["canonical_event"] is True
    assert "event" in reconcile["pipeline"] and "reducer" in reconcile["pipeline"]
    for projection in (repair, reindex_contract):
        assert projection["projection_only"] is True
        assert projection["canonical_event"] is False
        assert "event" not in projection["pipeline"] and "reducer" not in projection["pipeline"]
        assert ".mutation-recovery-history.jsonl" in projection["read_paths"]
        assert ".mutation-recovery-history.jsonl" in projection["write_paths"]
    assert set(repair["write_paths"]) == {
        "INDEX", "runtime/state/projection-manifest.json", "runtime/receipts/*",
        ".mutation-journal.json", "needs_recovery.json", ".mutation-recovery-history.jsonl",
    }
    assert set(reindex_contract["write_paths"]) == {
        "INDEX", "runtime/receipts/*", ".mutation-journal.json",
        "needs_recovery.json", ".mutation-recovery-history.jsonl",
    }


def test_guarded_readback_rejects_corrupt_recovery_history(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(
        json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True}) + "\n",
        encoding="utf-8",
    )
    (root / ".mutation-journal.json").write_text(
        json.dumps({"schema": "mutation-journal", "version": "v1", "root": str(root)}) + "\n",
        encoding="utf-8",
    )
    plan = repair_fill_plan(root, authorized_root=root.parent)
    result = apply(service, plan, name="history")
    assert result["code"] == "OK"
    history = root / ".mutation-recovery-history.jsonl"
    history.write_bytes(history.read_bytes() + b"{}\n")
    with pytest.raises(RuntimeIntegrityError, match="recovery history"):
        readback_runtime(root)


def test_failed_apply_preserves_seeded_recovery_facts(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = []
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")
    (root / "needs_recovery.json").write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "seed": "marker-fact"}) + "\n", encoding="utf-8")
    (root / ".mutation-journal.json").write_text(json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "seeded", "seed": "journal-fact", "root": str(root)}) + "\n", encoding="utf-8")
    plan = repair_fill_plan(root, authorized_root=root.parent)

    def fail_write(self, receipt):
        raise RuntimeError("seeded failure")

    monkeypatch.setattr("phase2.repair.ReceiptStore.write", fail_write)
    result = invoke(service, "repair-apply", plan=plan, plan_digest=plan["plan_digest"],
                    approval={"approved": True, "plan_digest": plan["plan_digest"],
                              "actor_identity_digest": content_digest({**actor("failed"), "task_root": str(root)}),
                              "authorized_root": str(root.parent), "scope": plan["scope"]},
                    actor={**actor("failed"), "task_root": str(root)})
    assert result["mutation_applied"] is False
    history = [json.loads(line) for line in (root / ".mutation-recovery-history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(entry.get("record", {}).get("seed") == "marker-fact" for entry in history if entry["path"] == "needs_recovery.json")
    assert any(entry.get("record", {}).get("seed") == "journal-fact" for entry in history if entry["path"] == ".mutation-journal.json")
    assert (root / "needs_recovery.json").is_file() and (root / ".mutation-journal.json").is_file()


def _ordinary_bytes(root: Path) -> dict[str, bytes]:
    """Snapshot only ordinary in-tree files, excluding symlink aliases."""
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if not path.is_symlink() and path.is_file()
    }


def _refuse_sentinel_reads(monkeypatch, sentinel: Path) -> None:
    original_bytes = Path.read_bytes
    original_text = Path.read_text

    def guarded_bytes(path, *args, **kwargs):
        if path.is_symlink() and path.resolve(strict=False) == sentinel:
            raise AssertionError(f"sentinel bytes were read through {path}")
        return original_bytes(path, *args, **kwargs)

    def guarded_text(path, *args, **kwargs):
        if path.is_symlink() and path.resolve(strict=False) == sentinel:
            raise AssertionError(f"sentinel text was read through {path}")
        return original_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded_bytes)
    monkeypatch.setattr(Path, "read_text", guarded_text)


@pytest.mark.parametrize("relative", [
    "TASK.md",
    "metadata",
    "runtime/state.yaml",
    "runtime/steps/step-1/BRIEF.yaml",
    "runtime/state/projection-manifest.json",
    "INDEX",
    "needs_recovery.json",
])
def test_runtime_canonical_and_projection_symlinks_fail_closed_without_reads_or_writes(tmp_path, monkeypatch, relative):
    root = tmp_path / "task"
    make_service(root)
    sentinel = tmp_path / "outside-sentinel.txt"
    sentinel.write_bytes(b"OUTSIDE-SENTINEL-BYTES\n")
    target = root / relative
    target.unlink(missing_ok=True)
    target.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)

    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        readback_runtime(root)

    assert sentinel.read_bytes() == b"OUTSIDE-SENTINEL-BYTES\n"
    assert _ordinary_bytes(root) == before


def test_projection_manifest_legacy_alias_is_rejected_before_manifest_digest_read(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    snapshot_value = service.describe()["snapshot"]
    sentinel = tmp_path / "outside-sentinel.json"
    sentinel.write_bytes(b"{\"outside\":true}\n")
    alias = root / ".hermes-task.json"
    alias.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)

    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        _projection_manifest_value(root, snapshot_value["contract"], snapshot_value["state"])

    assert sentinel.read_bytes() == b"{\"outside\":true}\n"
    assert _ordinary_bytes(root) == before


@pytest.mark.parametrize("relative", ["INDEX", "runtime/state/projection-manifest.json", "needs_recovery.json"])
def test_repair_inspector_rejects_symlink_aliases_without_sentinel_reads_or_writes(tmp_path, monkeypatch, relative):
    root = tmp_path / "task"
    make_service(root)
    sentinel = tmp_path / "outside-inspector-sentinel.json"
    sentinel.write_bytes(b"{\"secret\":\"do-not-read\"}\n")
    target = root / relative
    target.unlink(missing_ok=True)
    target.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)

    report = repair_check(root)
    assert report["valid"] is False
    assert report["mutation_applied"] is False
    assert all("do-not-read" not in finding for finding in report["findings"])
    with pytest.raises(PathSecurityError):
        _read_json_object(target)
    assert sentinel.read_bytes() == b"{\"secret\":\"do-not-read\"}\n"
    assert _ordinary_bytes(root) == before


@pytest.mark.parametrize("relative", [
    "runtime/state/source-manifest.json",
    "runtime/state/events.jsonl",
    ".mutation-recovery-history.jsonl",
])
def test_runtime_source_event_and_recovery_history_paths_guard_before_sentinel_reads(tmp_path, monkeypatch, relative):
    root = tmp_path / "task"
    service = make_service(root)
    sentinel = tmp_path / "outside-runtime-sentinel.bin"
    sentinel.write_bytes(b"RUNTIME-SENTINEL-BYTES\n")
    target = root / relative
    target.unlink(missing_ok=True)
    target.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)

    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        readback_runtime(root)

    assert sentinel.read_bytes() == b"RUNTIME-SENTINEL-BYTES\n"
    assert _ordinary_bytes(root) == before


def test_event_store_append_rejects_state_sentinel_before_initial_or_final_cas_read(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    sentinel = tmp_path / "outside-state-sentinel.yaml"
    sentinel.write_bytes(b"execution_state: OUTSIDE\n")
    state = root / "runtime" / "state.yaml"
    state.unlink()
    state.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)
    event = _event(
        "repair-task", 0, "DISPATCHED",
        {"dispatch_id": "dispatch-append", "attempt_id": "attempt-append"},
        actor("append"),
    )

    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        EventStore(root).append(event, expected_revision=1)

    assert sentinel.read_bytes() == b"execution_state: OUTSIDE\n"
    assert _ordinary_bytes(root) == before


def test_receipt_and_evidence_paths_guard_before_sentinel_reads(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    receipt_path = next((root / "runtime" / "receipts").glob("*.json"))
    receipt_sentinel = tmp_path / "outside-receipt-sentinel.json"
    receipt_sentinel.write_bytes(b"{\"secret\":\"receipt-sentinel\"}\n")
    receipt_path.unlink()
    receipt_path.symlink_to(receipt_sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, receipt_sentinel)

    with pytest.raises((PathSecurityError, RuntimeIntegrityError)):
        readback_runtime(root)

    assert receipt_sentinel.read_bytes() == b"{\"secret\":\"receipt-sentinel\"}\n"
    assert _ordinary_bytes(root) == before

    root = tmp_path / "evidence-task"
    service = make_service(root)
    service.dispatch(actor=actor("evidence"), expected_epoch=0,
                     payload={"step_id": "step-1"})
    evidence_path = root / "runtime" / "evidence" / "evidence.txt"
    evidence_path.write_bytes(b"ordinary-evidence\n")
    _refresh_index(root)
    digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    evidence = {
        "schema": "evidence", "version": "v1", "evidence_id": "evidence-1",
        "task_id": "repair-task", "step_id": "step-1", "epoch": 0,
        "attempt_id": service.describe()["snapshot"]["state"]["attempt_id"],
        "path": "runtime/evidence/evidence.txt", "digest": digest,
        "readback_digest": digest, "kind": "readback",
    }
    service.execution_record("SUCCEEDED", actor=actor("evidence"), evidence=[evidence])
    evidence_sentinel = tmp_path / "outside-evidence-sentinel.bin"
    evidence_sentinel.write_bytes(b"EVIDENCE-SENTINEL-BYTES\n")
    evidence_path.unlink()
    evidence_path.symlink_to(evidence_sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, evidence_sentinel)

    # Evidence reached through a link is no longer refused (maintainer ruling:
    # record the link, never read its target).  The readback names the link
    # with its scope, says the digest was not verified, and asks the question;
    # the sentinel behind it is still never read.
    snapshot = readback_runtime(root)

    assert [(item["path"], item["scope"]) for item in snapshot["symlinks"]] == [
        ("runtime/evidence/evidence.txt", "outside")]
    assert snapshot["symlink_question"] and snapshot["evidence_links"][0]["digest_verified"] is False
    assert any("未跟随" in note and "链接 → " in note for note in snapshot["symlink_notes"])
    assert evidence_sentinel.read_bytes() == b"EVIDENCE-SENTINEL-BYTES\n"
    assert _ordinary_bytes(root) == before


@pytest.mark.parametrize("relative", ["needs_recovery.json", ".mutation-journal.json"])
def test_repair_recovery_metadata_guards_existence_before_sentinel_reads(tmp_path, monkeypatch, relative):
    root = tmp_path / "task"
    make_service(root)
    sentinel = tmp_path / "outside-recovery-sentinel.json"
    sentinel.write_bytes(b"{\"secret\":\"recovery-sentinel\"}\n")
    target = root / relative
    target.unlink(missing_ok=True)
    target.symlink_to(sentinel)
    before = _ordinary_bytes(root)
    _refuse_sentinel_reads(monkeypatch, sentinel)

    report = repair_check(root)
    assert report["valid"] is False
    assert report["mutation_applied"] is False
    assert sentinel.read_bytes() == b"{\"secret\":\"recovery-sentinel\"}\n"
    assert _ordinary_bytes(root) == before
