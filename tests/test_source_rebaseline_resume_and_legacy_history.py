"""A 2026-12-08 recovery history is read (and still verified line by line), a failed
``source-rebaseline`` apply always leaves its marker, the apply finishes its own open
journal, ``repair-apply`` never takes that journal over, and a task without a dispatch
attempt records one receipt per guarded apply.

Before this change every strict readback of a task carrying ``receipt-collision``
history lines was refused at its first line, so no guarded writer ran on it; a failed
apply whose preservation also failed left no marker at all; an apply stopped between
its ``written`` journal and its receipt could be neither resumed (the dry run answered
"no drift") nor repaired (``repair-apply`` was blocked by the same history); and a
second ``reindex-apply`` on a never-dispatched task collided with the first receipt.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

import phase2.repair as repair_module  # noqa: E402
import phase2.source_rebaseline as rebaseline  # noqa: E402
from phase2.receipts import ReceiptStore  # noqa: E402
from phase2.repair import repair_check, repair_fill_plan  # noqa: E402
from phase2.runtime import RuntimeIntegrityError, _recovery_history_readback, readback_runtime  # noqa: E402
from phase2.validator import canonicalize, content_digest  # noqa: E402
from phase3.service import invoke  # noqa: E402
from test_scan_scope_and_source_rebaseline import (  # noqa: E402
    INTERRUPTED_APPLY, actor, apply_rebaseline, approval_for, drift_brief, make_service, snapshot, write,
)

HISTORY = ".mutation-recovery-history.jsonl"
JOURNAL = ".mutation-journal.json"
MARKER = "needs_recovery.json"
MANIFEST = "runtime/state/source-manifest.json"


def read_history(root: Path) -> list[dict]:
    return [json.loads(line) for line in (root / HISTORY).read_text(encoding="utf-8").splitlines()]


def legacy_history_lines(count: int = 12) -> list[dict]:
    """The 2026-12-08 ``receipt-collision`` shape: a prior receipt's bytes preserved under that stage.

    The content is invented for this test; nothing is copied from a real task.
    """
    lines = []
    for index in range(1, count + 1):
        stem = "receipt-repair-apply" if index % 3 else "receipt-reindex-apply"
        receipt = {"schema": "receipt", "version": "v1", "receipt_id": f"{stem}-{index:020x}", "task_id": "legacy-task",
                   "epoch": 0, "kind": "repair",
                   "result": {"operation": stem.removeprefix("receipt-"), "plan_digest": f"{index:064x}"},
                   "source_digest": f"{index + 100:064x}", "created_at": "2026-12-08T10:00:00Z",
                   "digest": "0" * 64, "readback_digest": "0" * 64}
        raw = (canonicalize(receipt) + "\n").encode("utf-8")
        lines.append({"schema": "mutation-recovery-history", "version": "v1", "sequence": index, "stage": "receipt-collision",
                      "path": f"runtime/receipts/{stem}-{index:020x}.json",
                      "raw_base64": base64.b64encode(raw).decode("ascii"), "raw_digest": content_digest(raw),
                      "record": receipt, "record_digest": content_digest(receipt)})
    return lines


def write_history(root: Path, lines: list[dict]) -> None:
    (root / HISTORY).write_text("".join(canonicalize(line) + "\n" for line in lines), encoding="utf-8")


def resume(service, plan_digest: str, *, name: str = "resume", approval: dict | None = None, plan: dict | None = None) -> dict:
    """``source-rebaseline --apply --plan-digest <digest>`` with a newly signed approval for that digest."""
    bound = service._identity(actor(name))
    if approval is None:
        approval = {"approved": True, "plan_digest": plan_digest, "actor_identity_digest": content_digest(bound),
                    "authorized_root": str(service.authorized_root), "scope": rebaseline.SCOPE}
    return invoke(service, "source-rebaseline", apply=True, plan=plan, plan_digest=plan_digest, approval=approval, actor=bound)


def repair_apply(service, root: Path, *, name: str = "repair") -> dict:
    plan = repair_fill_plan(root, authorized_root=root.parent)
    approval, bound = approval_for(service, plan, name=name)
    return invoke(service, "repair-apply", plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)


def reindex(service, root: Path, *, name: str) -> dict:
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    approval, bound = approval_for(service, plan, name=name)
    return invoke(service, "reindex-apply", plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)


def stop_at(monkeypatch, stage: str) -> None:
    """Fail the apply right after ``stage`` (an in-process stand-in for a crash)."""
    def checkpoint(current):
        if current == stage:
            raise RuntimeIntegrityError(f"seeded: stopped at {stage}")
    monkeypatch.setattr(rebaseline, "_checkpoint", checkpoint)


def interrupted_written(root: Path, service, monkeypatch) -> dict:
    """Stop an apply after its ``written`` journal, before its receipt (a failed apply: marker + journal with evidence)."""
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]

    def refuse_write(store, receipt):
        raise RuntimeIntegrityError("seeded: receipt store refused")
    monkeypatch.setattr(ReceiptStore, "write", refuse_write)
    assert apply_rebaseline(service, plan)["code"] == "BLOCKED"
    monkeypatch.undo()
    return plan


def killed_apply(tmp_path: Path, root: Path, plan: dict, stage: str) -> None:
    """Kill an apply in a separate process right after ``stage``: no failure branch runs."""
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    script = tmp_path / "interrupted.py"
    script.write_text(INTERRUPTED_APPLY, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"}}
    proc = subprocess.run([sys.executable, str(script), str(ROOT / "skills" / "task-framework"), str(root), str(plan_path), stage],
                          capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 137, proc.stderr[-2000:]


# --- A: the legacy recovery history is read, and every other check still applies

def test_legacy_receipt_collision_history_is_read_and_still_verified_line_by_line(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    lines = legacy_history_lines(12)
    write_history(root, lines)
    history = _recovery_history_readback(root)
    assert history["exists"] is True and len(history["entries"]) == 12
    assert history["digest"] == content_digest((root / HISTORY).read_bytes())
    assert {entry["stage"] for entry in history["entries"]} == {"receipt-collision"}
    # the strict readback passes again, so the guarded readers run on this task
    assert invoke(service, "describe")["code"] == "OK"
    assert readback_runtime(root)["recovery_history"]["entries"] == history["entries"]
    assert readback_runtime(root)["snapshot_id"]

    def refused(mutate, match: str) -> None:
        changed = copy.deepcopy(lines)
        mutate(changed)
        write_history(root, changed)
        with pytest.raises(RuntimeIntegrityError, match=match):
            _recovery_history_readback(root)
        assert invoke(service, "describe")["code"] == "BLOCKED"  # and the strict readback is refused with it

    refused(lambda values: values[4].__setitem__("raw_digest", "0" * 64), "raw digest mismatch at line 5")
    refused(lambda values: values[6].__setitem__("record_digest", "0" * 64), "record mismatch at line 7")
    refused(lambda values: values[3].pop("record_digest"), "record mismatch at line 4")
    refused(lambda values: values[5].__setitem__("raw_base64", "not*base64"), "invalid base64 evidence")
    refused(lambda values: values[2].__setitem__("stage", "receipt-collision-v2"), "invalid stage/path")
    refused(lambda values: values[2].__setitem__("stage", "before-apply"), "invalid stage/path")  # a current stage never names a receipt
    refused(lambda values: values[9].__setitem__("path", "runtime/receipts/receipt-source-rebaseline-" + "a" * 20 + ".json"), "invalid stage/path")
    refused(lambda values: values[9].__setitem__("path", "runtime/receipts/receipt-repair-apply-short.json"), "invalid stage/path")
    refused(lambda values: values[9].__setitem__("path", "runtime/receipts/receipt-repair-apply-" + "A" * 20 + ".json"), "invalid stage/path")
    refused(lambda values: values[1].__setitem__("sequence", 3), "sequence is not contiguous")
    refused(lambda values: values[8].__setitem__("extra", 1), "invalid schema")
    refused(lambda values: values[0].__setitem__("version", "v2"), "invalid version")


def test_guarded_writes_append_to_a_legacy_history_after_its_last_sequence(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    write_history(root, legacy_history_lines(12))
    plan = interrupted_written(root, service, monkeypatch)
    # the failed apply's preservation appended after line 12 instead of refusing the whole history
    history = read_history(root)
    assert [entry["sequence"] for entry in history] == list(range(1, 14))
    assert history[12]["stage"] == "before-failure-journal"
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    stages = [(entry["sequence"], entry["stage"], entry["path"]) for entry in read_history(root)[12:]]
    assert (14, "before-apply", JOURNAL) in stages and (15, "before-clear", MARKER) in stages
    assert len(read_history(root)) == 15
    assert [entry["sequence"] for entry in read_history(root)] == list(range(1, 16))
    assert invoke(service, "describe")["code"] == "OK"
    assert readback_runtime(root)["recovery_history"]["entries"][0]["stage"] == "receipt-collision"


# --- B: a failed apply never ends with nothing written

def test_failed_apply_leaves_marker_and_needs_recovery_journal_after_the_written_phase(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery" and journal["operation"] == "source-rebaseline"
    assert "receipt store refused" in journal["error"]
    assert [item["path"] for item in journal["receipt_context"]["evidence"]] == [MANIFEST, "INDEX"]
    marker = json.loads((root / MARKER).read_text(encoding="utf-8"))
    assert marker["needs_recovery"] is True and marker["operation"] == "source-rebaseline"
    assert marker["plan_digest"] == plan["plan_digest"] and "receipt store refused" in marker["error"]
    assert "details" not in marker  # preservation succeeded: nothing to record
    assert not list((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))


def test_failed_apply_still_writes_the_marker_when_preservation_itself_fails(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]

    def refuse_write(store, receipt):
        raise RuntimeIntegrityError("seeded: receipt store refused")
    monkeypatch.setattr(ReceiptStore, "write", refuse_write)
    original = repair_module._preserve_recovery_record

    def failing_preserve(path, relative, *, stage):
        if stage.startswith("before-failure"):
            raise RuntimeIntegrityError("seeded: recovery history unreadable")
        return original(path, relative, stage=stage)
    monkeypatch.setattr(repair_module, "_preserve_recovery_record", failing_preserve)
    failed = apply_rebaseline(service, plan)
    assert failed["code"] == "BLOCKED" and "receipt store refused" in failed["message"]
    marker = json.loads((root / MARKER).read_text(encoding="utf-8"))
    assert marker["needs_recovery"] is True and marker["plan_digest"] == plan["plan_digest"]
    assert "recovery history unreadable" in marker["details"]["preserve_error"]
    assert MARKER in marker["details"]["preserve_error"] and JOURNAL in marker["details"]["preserve_error"]
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery" and journal["error"] == failed["message"]
    assert not (root / HISTORY).exists()  # the preservation really did not append anything
    # the journal still carries the evidence of what was written, so the resume can finish the apply
    monkeypatch.undo()
    assert resume(service, plan["plan_digest"])["code"] == "OK"
    assert invoke(service, "describe")["code"] == "OK"


def test_repair_apply_failure_also_writes_its_marker_when_preservation_fails(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    write(root / "runtime" / "evidence" / "late.txt")
    plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=root.parent)
    approval, bound = approval_for(service, plan, name="reindex")
    original = repair_module._readback_runtime_unlocked
    calls = []

    def failing_readback(path, *args, **kwargs):
        calls.append(path)
        if (path / JOURNAL).exists():  # only the readback that follows the journal + INDEX write
            raise RuntimeIntegrityError("seeded: readback refused")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(repair_module, "_readback_runtime_unlocked", failing_readback)

    def failing_preserve(path, relative, *, stage):
        if stage.startswith("before-failure"):
            raise RuntimeIntegrityError("seeded: recovery history unreadable")
        return original_preserve(path, relative, stage=stage)
    original_preserve = repair_module._preserve_recovery_record
    monkeypatch.setattr(repair_module, "_preserve_recovery_record", failing_preserve)
    failed = invoke(service, "reindex-apply", plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)
    assert failed["code"] == "BLOCKED" and "readback refused" in failed["message"]
    marker = json.loads((root / MARKER).read_text(encoding="utf-8"))
    assert marker["needs_recovery"] is True and marker["operation"] == "reindex-apply"
    assert "recovery history unreadable" in marker["details"]["preserve_error"]
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery" and journal["operation"] == "reindex-apply"


# --- C: the apply finishes its own open journal

def test_dry_run_answers_pending_journal_and_apply_without_a_plan_finishes_the_interrupted_apply(tmp_path, monkeypatch, capsys):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    digest = plan["plan_digest"]
    before = snapshot(root)

    dry = invoke(service, "source-rebaseline")
    assert dry["code"] == rebaseline.PENDING_JOURNAL and dry["ok"] is False and dry["exit_code"] == 1
    assert dry["plan"] is None and dry["write_set"] == [] and "no canonical source drift" not in dry["message"]
    assert dry["journal"]["operation"] == "source-rebaseline" and dry["journal"]["plan_digest"] == digest
    assert dry["journal"]["phase"] == "needs_recovery"
    assert [item["path"] for item in dry["receipt_context"]["evidence"]] == [MANIFEST, "INDEX"]
    assert dry["receipt_context"]["write_set"] == plan["write_set"]
    assert dry["next_command"].startswith(f"source-rebaseline --apply --plan-digest {digest}")
    assert dry["approval_template"]["plan_digest"] == digest
    assert snapshot(root) == before
    from phase3.cli import main as cli_main
    assert cli_main(["--root", str(root), "source-rebaseline"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "PENDING_JOURNAL"

    # another plan_digest: refused, zero write, and the message names the journal's own digest
    wrong = resume(service, "f" * 64)
    assert wrong["code"] == "RECOVERY_REQUIRED" and wrong["mutation_applied"] is False
    assert digest in wrong["message"] and wrong["next_command"].startswith(f"source-rebaseline --apply --plan-digest {digest}")
    assert snapshot(root) == before
    # a plan whose digest is not the journal's: likewise
    other_plan = invoke(service, "source-rebaseline")
    assert other_plan["code"] == "PENDING_JOURNAL"  # the dry run still refuses to plan over the journal
    assert snapshot(root) == before

    # repair-apply does not take the journal over: it names the resume command and writes nothing
    refused = repair_apply(service, root)
    assert refused["code"] == "RECOVERY_REQUIRED" and refused["mutation_applied"] is False
    assert "source-rebaseline" in refused["message"] and digest in refused["next_command"]
    assert json.loads((root / JOURNAL).read_text(encoding="utf-8"))["operation"] == "source-rebaseline"
    assert snapshot(root) == before

    # the tree the journal recorded must be intact: a changed INDEX is refused
    index_bytes = (root / "INDEX").read_bytes()
    write(root / "INDEX", "{}\n")
    changed = resume(service, digest)
    assert changed["code"] == "CAS_CONFLICT" and "INDEX" in changed["message"] and "nothing was written" in changed["message"]
    assert (root / "INDEX").read_text(encoding="utf-8") == "{}\n"
    assert json.loads((root / JOURNAL).read_text(encoding="utf-8"))["phase"] == "needs_recovery"
    (root / "INDEX").write_bytes(index_bytes)
    # a brief edited again after the interruption is a new drift the approved plan does not re-record: refused, zero write
    brief = root / "runtime/steps/step-1/BRIEF.yaml"
    drift_brief(root, "execute step v3")
    edited = snapshot(root)
    refused_drift = resume(service, digest)
    assert refused_drift["code"] == "CAS_CONFLICT" and "runtime/steps/step-1/BRIEF.yaml" in refused_drift["message"]
    assert snapshot(root) == edited
    brief.write_bytes(before["runtime/steps/step-1/BRIEF.yaml"])
    assert snapshot(root) == before

    # the approval must be newly signed for this plan_digest by the applying identity
    other = dict(approval_for(service, plan, name="resume")[0], plan_digest="0" * 64)
    denied = resume(service, digest, approval=other)
    assert denied["code"] == "TARGET_NOT_AUTHORIZED" and snapshot(root) == before
    denied = resume(service, digest, approval=approval_for(service, plan, name="someone-else")[0])
    assert denied["code"] == "TARGET_NOT_AUTHORIZED" and snapshot(root) == before

    # --apply with the journal's plan_digest and no plan finishes the interrupted apply
    done = resume(service, digest)
    assert done["code"] == "OK" and done["mutation_applied"] is True and done["readback"] is True
    assert done["resumed_from_phase"] == "needs_recovery"
    assert done["receipt"]["kind"] == "repair" and done["receipt"]["result"]["operation"] == "source-rebaseline"
    assert done["receipt"]["receipt_id"] == f"receipt-source-rebaseline-{done['receipt']['source_digest'][:20]}"
    assert done["receipt"]["result"]["plan_digest"] == digest and done["receipt"]["result"]["resumed_from_phase"] == "needs_recovery"
    assert done["receipt"]["result"]["writer"]["pid"] == os.getpid()
    assert (root / "runtime" / "receipts" / f"{done['receipt']['receipt_id']}.json").is_file()
    assert not (root / JOURNAL).exists()
    assert readback_runtime(root)["snapshot_id"] == done["snapshot_id"]
    described = invoke(service, "describe")
    assert described["code"] == "OK" and described["snapshot"]["needs_recovery"] is False
    assert invoke(service, "source-rebaseline")["code"] == "OK"  # the dry run plans again
    assert invoke(service, "source-rebaseline")["drift"] == []
    # the manifest and INDEX were not rewritten: the bytes are the ones the journal recorded
    assert (root / MANIFEST).read_bytes() == before[MANIFEST] and (root / "INDEX").read_bytes() == before["INDEX"]
    # this plan's own marker went with its journal, preserved first
    assert not (root / MARKER).exists()
    assert any(entry["stage"] == "before-clear" and entry["path"] == MARKER for entry in read_history(root))


def test_journal_left_in_phase_written_without_a_marker_is_finished_by_the_resume(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    killed_apply(tmp_path, root, plan, "journal-written")
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "written" and journal["plan_digest"] == plan["plan_digest"]
    assert not (root / MARKER).exists()
    assert not list((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))
    manifest_bytes = (root / MANIFEST).read_bytes()
    index_bytes = (root / "INDEX").read_bytes()

    dry = invoke(service, "source-rebaseline")
    assert dry["code"] == "PENDING_JOURNAL" and dry["journal"]["phase"] == "written"
    assert dry["drift"] == []  # the drift is already recorded; the dry run says so without planning
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    assert done["resumed_from_phase"] == "written" and done["index_rebuilt"] is False
    assert done["receipt"]["attempt_id"] == dispatch["event"]["payload"]["attempt_id"]
    assert (root / MANIFEST).read_bytes() == manifest_bytes and (root / "INDEX").read_bytes() == index_bytes
    assert not (root / JOURNAL).exists() and not (root / MARKER).exists()
    assert invoke(service, "describe")["code"] == "OK"
    assert invoke(service, "describe")["snapshot"]["needs_recovery"] is False
    stages = [(entry["stage"], entry["path"], entry["record"]["phase"]) for entry in read_history(root)]
    assert ("before-apply", JOURNAL, "written") in stages  # the interrupted journal is preserved, not lost


def test_resume_rebuilds_an_index_that_went_stale_after_the_journal_was_written(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    write(root / "output" / "late.md", "written by a lane after the apply stopped\n")
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    assert done["index_rebuilt"] is True
    index_bytes = (root / "INDEX").read_bytes()
    assert "output/late.md" in json.loads(index_bytes)["entries"]
    assert done["receipt"]["result"]["evidence"][1] == {"path": "INDEX", "digest": content_digest(index_bytes),
                                                        "readback_digest": content_digest(index_bytes), "kind": "readback"}
    assert done["receipt"]["result"]["evidence"][0]["digest"] == content_digest((root / MANIFEST).read_bytes())
    assert invoke(service, "describe")["code"] == "OK"
    assert repair_check(root)["findings"] == []


def test_resume_reuses_the_receipt_an_earlier_attempt_already_wrote_for_the_plan(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    stop_at(monkeypatch, "receipt-written")
    assert apply_rebaseline(service, plan)["code"] == "BLOCKED"
    monkeypatch.undo()
    receipts = sorted((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))
    assert len(receipts) == 1
    receipt_bytes = receipts[0].read_bytes()
    assert json.loads((root / JOURNAL).read_text(encoding="utf-8"))["phase"] == "needs_recovery"
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    assert receipts[0].read_bytes() == receipt_bytes  # the first receipt is evidence: never rewritten
    assert sorted(path.name for path in (root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json")) == [receipts[0].name]
    assert not (root / JOURNAL).exists() and not (root / MARKER).exists()


def test_failed_apply_before_the_evidence_re_runs_the_writes_from_its_journal(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    stop_at(monkeypatch, "index-written")
    assert apply_rebaseline(service, plan)["code"] == "BLOCKED"
    monkeypatch.undo()
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery" and "evidence" not in journal["receipt_context"]
    assert (root / MARKER).exists()
    manifest_bytes = (root / MANIFEST).read_bytes()
    # a brief edited again after the interruption is not what the approved plan re-records: refused, zero write
    before = snapshot(root)
    brief = root / "runtime/steps/step-1/BRIEF.yaml"
    drift_brief(root, "execute step v3")
    edited = snapshot(root)
    refused = resume(service, plan["plan_digest"])
    assert refused["code"] == "CAS_CONFLICT" and "runtime/steps/step-1/BRIEF.yaml" in refused["message"]
    assert snapshot(root) == edited
    brief.write_bytes(before["runtime/steps/step-1/BRIEF.yaml"])
    assert snapshot(root) == before
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    assert done["resumed_from_phase"] == "needs_recovery" and done["index_rebuilt"] is False
    assert (root / MANIFEST).read_bytes() == manifest_bytes  # the same bytes: the re-run is deterministic
    assert not (root / MARKER).exists()  # this plan's own marker went with its journal
    assert any(entry["stage"] == "before-clear" and entry["path"] == MARKER for entry in read_history(root))
    assert invoke(service, "describe")["code"] == "OK"
    assert invoke(service, "describe")["snapshot"]["needs_recovery"] is False


def test_journal_from_before_1_6_11_resumes_only_with_its_plan(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    facts = rebaseline._preflight_facts(root)
    source_event, attempt_id = repair_module._repair_receipt_source(facts)
    # the journal shape 1.6.10 wrote at phase prepared: no sources_after / drift on record
    journal = {"schema": "mutation-journal", "version": "v1", "phase": "prepared", "root": str(root),
               "operation": "source-rebaseline", "plan_digest": plan["plan_digest"], "before_digest": plan["manifest_digest_before"],
               "previous_journal_digest": None, "previous_recovery_digest": None,
               "receipt_context": {"source_digest": content_digest(source_event), "attempt_id": attempt_id,
                                   "actor": dict(source_event.get("actor", {})), "plan_digest": plan["plan_digest"],
                                   "write_set": plan["write_set"]}}
    write(root / JOURNAL, canonicalize(journal) + "\n")
    journal_bytes = (root / JOURNAL).read_bytes()
    assert invoke(service, "source-rebaseline")["code"] == "PENDING_JOURNAL"
    refused = resume(service, plan["plan_digest"])
    assert refused["code"] == "SCHEMA_INVALID" and "predates" in refused["message"]
    assert (root / JOURNAL).read_bytes() == journal_bytes and not (root / MARKER).exists()
    done = resume(service, plan["plan_digest"], plan=plan)
    assert done["code"] == "OK", done
    assert done["resumed_from_phase"] == "prepared" and invoke(service, "describe")["code"] == "OK"
    assert len(list((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))) == 1


def test_resume_leaves_another_writes_marker_for_repair_apply(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    foreign = {"schema": "recovery", "version": "v1", "needs_recovery": True, "error": "seeded by another writer", "operation": "repair-apply"}
    write(root / MARKER, json.dumps(foreign) + "\n")
    done = resume(service, plan["plan_digest"])
    assert done["code"] == "OK", done
    assert json.loads((root / MARKER).read_text(encoding="utf-8")) == foreign
    assert invoke(service, "describe")["snapshot"]["needs_recovery"] is True
    # with the journal gone, repair-apply clears the marker through the ordinary path
    cleared = repair_apply(service, root)
    assert cleared["code"] == "OK", cleared
    assert not (root / MARKER).exists()
    assert invoke(service, "describe")["snapshot"]["needs_recovery"] is False


# --- E: a task without a dispatch attempt records one receipt per apply

def test_task_without_dispatch_records_one_receipt_per_reindex_apply(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)  # PENDING, never dispatched: no attempt id on any receipt
    write(root / "runtime" / "evidence" / "a.txt")
    first = reindex(service, root, name="reindex-1")
    assert first["code"] == "OK", first
    base = first["receipt"]["receipt_id"]
    assert base.startswith("receipt-reindex-apply-") and base.count("-") == 3
    assert "attempt_id" not in first["receipt"]
    write(root / "runtime" / "evidence" / "b.txt")
    assert any(item.startswith("INDEX_DRIFT") for item in repair_check(root)["findings"])
    second = reindex(service, root, name="reindex-2")
    assert second["code"] == "OK", second
    assert second["receipt"]["receipt_id"] == f"{base}-2" and "attempt_id" not in second["receipt"]
    receipts = root / "runtime" / "receipts"
    assert (receipts / f"{base}.json").is_file() and (receipts / f"{base}-2.json").is_file()
    assert not (root / MARKER).exists() and not (root / JOURNAL).exists()
    assert repair_check(root)["findings"] == []
    assert invoke(service, "describe")["code"] == "OK"
    assert readback_runtime(root)["needs_recovery"] is False
