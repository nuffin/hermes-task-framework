"""Root-level ``subtasks`` is out of the parent's canonical scope, and a drifted
source manifest is re-recorded through the guarded ``source-rebaseline`` command."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

import scope  # noqa: E402
import phase2.source_rebaseline as source_rebaseline  # noqa: E402
from phase2.mutation import MutationService  # noqa: E402
from phase2.repair import _files, _root_digest, repair_fill_plan  # noqa: E402
from phase2.runtime import PathSecurityError, _index_value, _read_contract, readback_runtime  # noqa: E402
from phase2.validator import canonicalize, content_digest  # noqa: E403
from phase3.registry import command_contract, get_command, list_commands  # noqa: E402
from phase3.service import GuardedMutationService, _snapshot_files, invoke  # noqa: E402
from symlink_policy import audit_task, list_task_links  # noqa: E402


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract(task_id: str = "scope-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Scope task", "description": "scope test", "execution_state": "PENDING",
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


def write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def names(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in scope.iter_scoped_paths(root)}


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and not p.name.endswith(".lock")}


def drift_brief(root: Path, replacement: str = "execute step v2") -> None:
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    brief.write_text(brief.read_text(encoding="utf-8").replace("execute step", replacement), encoding="utf-8")


def approval_for(service: GuardedMutationService, plan: dict, name: str = "rebaseline") -> tuple[dict, dict]:
    bound = service._identity(actor(name))
    approval = {"approved": True, "plan_digest": plan["plan_digest"],
                "actor_identity_digest": content_digest(bound),
                "authorized_root": str(service.authorized_root), "scope": plan["scope"]}
    return approval, bound


def apply_rebaseline(service: GuardedMutationService, plan: dict) -> dict:
    approval, bound = approval_for(service, plan)
    return invoke(service, "source-rebaseline", apply=True, plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)


# --- requirement 1: the parent's scope stops at its root-level subtasks directory

def test_root_subtasks_pruned_only_at_root(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    write(root / "subtasks" / "child" / "runtime" / "x.txt")
    write(root / "subtasks" / "child" / "task-contract.yaml", "child\n")
    write(root / "output" / "subtasks" / "keep.txt")  # the same name deeper down stays in scope
    write(root / "runtime" / "work" / "f.txt")
    write(root / "output" / "a.txt")

    found = names(root)
    assert not any(name.startswith("subtasks/") for name in found)
    assert {"output/subtasks/keep.txt", "runtime/work/f.txt", "output/a.txt"} <= found

    snap = _snapshot_files(root)
    assert not any(name.startswith("subtasks/") for name in snap)
    assert "output/subtasks/keep.txt" in snap
    files = _files(root)
    assert not any(name.startswith("subtasks/") for name in files)
    assert "output/subtasks/keep.txt" in files
    without_child = {name: content_digest((root / name).read_bytes()) for name in files}
    assert _root_digest(root, files) == content_digest(without_child)

    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "output" / "link").symlink_to(outside)
    (root / "subtasks" / "child" / "link").symlink_to(outside)
    report = audit_task(root)
    assert [entry["path"] for entry in report["symlinks"]] == ["output/link"]
    assert report["ok"] is False  # the parent's own link is still rejected by the audit


def test_index_bytes_are_unchanged_by_the_root_prune(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    write(root / "subtasks" / "child" / "runtime" / "x.txt", "child\n")
    write(root / "subtasks" / "child" / "output" / "y.txt", "child output\n")
    write(root / "output" / "a.txt")
    (root / "INDEX").write_text(canonicalize(_index_value(root, _read_contract(root))) + "\n", encoding="utf-8")
    contract_value = _read_contract(root)

    pruned = canonicalize(_index_value(root, contract_value))
    saved = scope.ROOT_PRUNED_DIR_NAMES
    scope.ROOT_PRUNED_DIR_NAMES = frozenset()  # the pre-change walk: descend into subtasks and filter afterwards
    try:
        unpruned = canonicalize(_index_value(root, contract_value))
    finally:
        scope.ROOT_PRUNED_DIR_NAMES = saved
    assert pruned == unpruned
    assert "subtasks/child/runtime/x.txt" not in json.loads(pruned)["entries"]
    assert readback_runtime(root)["index_valid"] is True
    assert service_describe_ok(root)


def service_describe_ok(root: Path) -> bool:
    return invoke(GuardedMutationService(root), "describe")["code"] == "OK"


def test_parent_traversal_does_not_grow_with_the_subtasks_tree(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    for index in range(50):
        write(root / "output" / f"f{index}.txt")
    baseline = len(list(scope.iter_scoped_paths(root)))
    assert not (root / "subtasks").exists()
    for count in (20, 400):
        for index in range(count):
            write(root / "subtasks" / f"child-{index}" / "runtime" / "x.txt")
    assert len(list(scope.iter_scoped_paths(root))) == baseline
    assert len(_snapshot_files(root)) == len(_files(root))
    assert not any(name.startswith("subtasks/") for name in _snapshot_files(root))

def test_root_subtasks_link_is_not_pruned_and_is_still_audited(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    outside = tmp_path / "outside"
    write(outside / "secret.txt", "secret\n")
    (root / "subtasks").symlink_to(outside)  # the parent's own entry, pointing out of the task

    found = names(root)
    assert "subtasks" in found  # a link of the pruned name is not a directory: it is not pruned
    assert not any(name.startswith("subtasks/") for name in found)  # and it is never descended into
    report = audit_task(root)
    assert report["ok"] is False
    assert [entry["path"] for entry in report["rejected"]] == ["subtasks"]
    assert [entry["path"] for entry in list_task_links(root)] == ["subtasks"]
    assert invoke(service, "symlink-check")["code"] == "PATH_ESCAPE"
    # Detection only: no file is read through the link, so no digest or INDEX entry changes.
    assert "subtasks" not in _snapshot_files(root) and "subtasks" not in _files(root)
    assert "subtasks" not in _index_value(root, _read_contract(root))["entries"]
    assert service_describe_ok(root)


# --- requirement 2: a drifted source manifest is re-recorded by a guarded command

def test_describe_refusal_names_the_drifted_file_and_the_command(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    manifest = json.loads((root / "runtime/state/source-manifest.json").read_text(encoding="utf-8"))
    result = invoke(service, "describe")
    assert result["code"] == "BLOCKED"
    details = result["details"]
    assert details["reason"] == "SOURCE_DRIFT"
    assert details["next_command"] == "source-rebaseline"
    assert "source-rebaseline" in details["hint"]
    assert [item["path"] for item in details["source_drift"]] == ["runtime/steps/step-1/BRIEF.yaml"]
    entry = details["source_drift"][0]
    assert entry["recorded_digest"] == manifest["sources"]["runtime/steps/step-1/BRIEF.yaml"]
    assert entry["current_digest"] == content_digest(brief.read_bytes())
    assert entry["recorded_digest"] != entry["current_digest"]
    assert entry["modified"] and entry["bytes"] == brief.stat().st_size
    assert details["refused"] == []


def test_dry_run_lists_the_drift_and_writes_nothing(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    before = snapshot(root)
    result = invoke(service, "source-rebaseline")
    assert result["code"] == "OK" and result["mode"] == "Q" and result["exit_code"] == 0
    assert result["mutation_applied"] is False and result["drift_detected"] is True
    assert [item["path"] for item in result["drift"]] == ["runtime/steps/step-1/BRIEF.yaml"]
    assert [item["path"] for item in result["write_set"]] == ["runtime/state/source-manifest.json", "INDEX"]
    assert result["approval_template"]["plan_digest"] == result["plan_digest"]
    assert snapshot(root) == before
    assert invoke(service, "describe")["code"] == "BLOCKED"  # the dry run repaired nothing


def test_dry_run_says_so_when_nothing_drifted(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    result = invoke(service, "source-rebaseline")
    assert result["code"] == "OK" and result["drift"] == [] and result["drift_detected"] is False
    assert "no canonical source drift" in result["message"]
    assert result["write_set"] == [] and result["approval_template"] is None


def test_contract_drift_is_refused_with_the_reason(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    path = root / "task-contract.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("Scope task", "Scope task 2"), encoding="utf-8")
    result = invoke(service, "source-rebaseline")
    assert result["code"] == "BLOCKED" and result["exit_code"] == 1
    assert [item["path"] for item in result["refused"]] == ["task-contract.yaml"]
    assert result["drift"] == [] and result["write_set"] == []
    assert "step briefs only" in result["message"] and "owner" in result["message"]
    blocked = invoke(service, "describe")
    assert [item["path"] for item in blocked["details"]["refused"]] == ["task-contract.yaml"]
    manifest_bytes = (root / "runtime/state/source-manifest.json").read_bytes()
    plan = result["plan"]
    applied = apply_rebaseline(service, plan) if plan else {"code": "no-plan"}
    assert applied["code"] != "OK" and applied.get("mutation_applied") is False
    assert (root / "runtime/state/source-manifest.json").read_bytes() == manifest_bytes


def test_apply_rerecords_the_manifest_and_describe_passes(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    dispatch = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    assert dispatch["mutation_applied"] is True
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    result = apply_rebaseline(service, plan)
    assert result["code"] == "OK" and result["mode"] == "W"
    assert result["mutation_applied"] is True and result["readback"] is True
    assert result["receipt"]["kind"] == "repair"
    assert result["receipt"]["attempt_id"] == dispatch["event"]["payload"]["attempt_id"]
    assert result["receipt"]["result"]["operation"] == "source-rebaseline"
    assert result["receipt"]["result"]["writer"]["pid"] == os.getpid()  # the approval record is written by the applying process
    assert result["receipt"]["result"]["approval"]["approved"] is True
    assert result["receipt"]["result"]["approval"]["plan_digest"] == plan["plan_digest"]
    assert result["writer"]["pid"] == os.getpid()
    receipt_path = root / "runtime" / "receipts" / f"{result['receipt']['receipt_id']}.json"
    assert receipt_path.is_file()
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["result"]["writer"]["pid"] == os.getpid()
    assert result["receipt"]["receipt_id"].startswith("receipt-source-rebaseline-")

    manifest = json.loads((root / "runtime/state/source-manifest.json").read_text(encoding="utf-8"))
    brief_digest = content_digest((root / "runtime/steps/step-1/BRIEF.yaml").read_bytes())
    assert manifest["sources"]["runtime/steps/step-1/BRIEF.yaml"] == brief_digest
    assert result["post_digest"] == manifest["manifest_digest"]
    assert result["pre_digest"] != result["post_digest"]
    assert not (root / ".mutation-journal.json").exists() and not (root / "needs_recovery.json").exists()
    described = invoke(service, "describe")
    assert described["code"] == "OK"
    assert described["snapshot"]["index_valid"] is True and described["snapshot"]["needs_recovery"] is False
    assert readback_runtime(root)["snapshot_id"] == result["snapshot_id"]
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    assert "runtime/state/source-manifest.json" in index["entries"]
    assert result["receipt"]["receipt_id"] + ".json" not in index["entries"]
    assert invoke(service, "source-rebaseline")["drift"] == []
    # A second apply of the same plan has nothing left to record and writes nothing.
    assert apply_rebaseline(service, plan)["mutation_applied"] is False


def test_apply_requires_an_approved_current_plan(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    bound = service._identity(actor("rebaseline"))
    manifest_bytes = (root / "runtime/state/source-manifest.json").read_bytes()
    missing = invoke(service, "source-rebaseline", apply=True, actor=bound)
    assert missing["code"] == "SCHEMA_INVALID"
    plan = invoke(service, "source-rebaseline")["plan"]
    approval, bound = approval_for(service, plan)
    unapproved = dict(approval, approved=False)
    refused = invoke(service, "source-rebaseline", apply=True, plan=plan, plan_digest=plan["plan_digest"], approval=unapproved, actor=bound)
    assert refused["code"] == "TARGET_NOT_AUTHORIZED" and refused.get("mutation_applied") is False
    tampered = invoke(service, "source-rebaseline", apply=True, plan=plan, plan_digest="0" * 64, approval=approval, actor=bound)
    assert tampered["code"] == "DIGEST_MISMATCH"
    drift_brief(root, "execute step v3")  # the approved plan no longer describes the tree
    stale = invoke(service, "source-rebaseline", apply=True, plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)
    assert stale["code"] == "CAS_CONFLICT"
    assert [item["current_digest"] for item in stale["drift"]] == [content_digest((root / "runtime/steps/step-1/BRIEF.yaml").read_bytes())]
    assert (root / "runtime/state/source-manifest.json").read_bytes() == manifest_bytes
    assert not (root / ".mutation-journal.json").exists() and not (root / "needs_recovery.json").exists()

def test_index_stays_valid_when_a_mutation_follows_a_rebaseline(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    assert apply_rebaseline(service, invoke(service, "source-rebaseline")["plan"])["code"] == "OK"
    receipts = sorted(p.name for p in (root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))
    assert receipts  # the re-record receipt is on disk: every later INDEX rewrite must keep leaving it out
    dispatched = invoke(service, "dispatch", actor=actor("after-rebaseline"), result_id="after-rebaseline")
    # A success result carries no ``code`` at all; every refusal routed through
    # ``invoke`` does.  Before the fix this dispatch answered BLOCKED "INDEX
    # entries are stale" because the re-record receipt had entered INDEX.
    assert "code" not in dispatched and dispatched["mutation_applied"] is True and dispatched["readback"] is True, dispatched
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    assert not [entry for entry in index["entries"] if "receipt-source-rebaseline-" in entry]
    assert readback_runtime(root)["index_valid"] is True
    described = invoke(service, "describe")
    assert described["code"] == "OK" and described["snapshot"]["index_valid"] is True

def test_mutation_on_a_drifted_source_names_the_drift_and_leaves_no_recovery(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    brief = root / "runtime" / "steps" / "step-1" / "BRIEF.yaml"
    manifest = json.loads((root / "runtime/state/source-manifest.json").read_text(encoding="utf-8"))
    events = (root / "runtime/state/events.jsonl").read_bytes()
    receipts = sorted(p.name for p in (root / "runtime" / "receipts").iterdir())
    refused = invoke(service, "dispatch", actor=actor("drifted"), result_id="drifted")
    assert refused["code"] == "BLOCKED" and refused["mutation_applied"] is False
    details = refused["details"]
    assert details["reason"] == "SOURCE_DRIFT" and details["next_command"] == "source-rebaseline"
    assert [item["path"] for item in details["source_drift"]] == ["runtime/steps/step-1/BRIEF.yaml"]
    entry = details["source_drift"][0]
    assert entry["recorded_digest"] == manifest["sources"]["runtime/steps/step-1/BRIEF.yaml"]
    assert entry["current_digest"] == content_digest(brief.read_bytes())
    assert "source-rebaseline" in details["hint"]
    # Nothing was written: no event, no receipt, no recovery marker, no journal.
    assert (root / "runtime/state/events.jsonl").read_bytes() == events
    assert sorted(p.name for p in (root / "runtime" / "receipts").iterdir()) == receipts
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert not (root / ".mutation-recovery-history.jsonl").exists()
    # so the guarded re-record runs at once instead of RECOVERY_REQUIRED
    applied = apply_rebaseline(service, invoke(service, "source-rebaseline")["plan"])
    assert applied["code"] == "OK", applied
    assert invoke(service, "describe")["code"] == "OK"

def test_child_create_on_a_drifted_source_names_the_drift_and_leaves_no_recovery(tmp_path):
    # The child-create writer reads the parent through Phase 2's own
    # ``_mutation_readback``, not through ``_mutation_read``: it is the original
    # pain point of requirement 2 and must answer exactly like dispatch.
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    request = {"schema": "child-create-request", "version": "v1", "request_id": "request-child",
               "parent_task_id": "scope-task", "expected_parent_epoch": 0, "expected_parent_revision": 1,
               "child_contract": {**contract("scope-task-child"), "steps": []}, "child_step_briefs": []}
    refused = invoke(service, "child-create", request=request, actor=actor("creator"))
    assert refused["code"] == "BLOCKED" and refused["mutation_applied"] is False
    details = refused["details"]
    assert details["reason"] == "SOURCE_DRIFT" and details["next_command"] == "source-rebaseline"
    assert [item["path"] for item in details["source_drift"]] == ["runtime/steps/step-1/BRIEF.yaml"]
    assert "source-rebaseline" in details["hint"]
    assert not (root / "needs_recovery.json").exists() and not (root / ".mutation-journal.json").exists()
    assert not (root / "subtasks").exists()
    # once re-recorded, the same request creates the child
    assert apply_rebaseline(service, invoke(service, "source-rebaseline")["plan"])["code"] == "OK"
    created = invoke(service, "child-create", request=request, actor=actor("creator"))
    assert "code" not in created and created["mutation_applied"] is True, created


INTERRUPTED_APPLY = textwrap.dedent("""
    import json, os, sys
    from pathlib import Path
    framework, root, plan_path, stage = sys.argv[1:5]
    sys.path.insert(0, framework)
    import phase2.source_rebaseline as module
    from phase3.service import GuardedMutationService
    root = Path(root)
    service = GuardedMutationService(root)
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    actor = {"session_id": "session-kill", "dispatch_id": "dispatch-kill", "process_id": "process-kill",
             "process_start_time": "start-kill", "boot_generation": "boot-test", "provider": "openai-codex",
             "model": "gpt-6.2-astra", "resolver": "test-resolver", "budget_snapshot": {"tokens": 100},
             "identity_source": "explicit", "task_root": str(root)}
    approval = {"approved": True, "plan_digest": plan["plan_digest"], "actor_identity_digest": __import__("phase2.validator", fromlist=["content_digest"]).content_digest(actor),
                "authorized_root": str(service.authorized_root), "scope": plan["scope"]}
    def checkpoint(current):
        if current == stage:
            os._exit(137)
    module._checkpoint = checkpoint
    print(json.dumps(module.source_rebaseline(root, apply=True, plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=actor)))
""")


@pytest.mark.parametrize("stage", ["journal-prepared", "manifest-written"])
def test_interrupted_apply_leaves_no_half_written_manifest(tmp_path, stage):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    plan = invoke(service, "source-rebaseline")["plan"]
    old_manifest = (root / "runtime/state/source-manifest.json").read_bytes()
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    script = tmp_path / "interrupted.py"
    script.write_text(INTERRUPTED_APPLY, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"}}
    proc = subprocess.run([sys.executable, str(script), str(ROOT / "skills" / "task-framework"), str(root), str(plan_path), stage],
                          capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 137, proc.stderr[-2000:]

    manifest_bytes = (root / "runtime/state/source-manifest.json").read_bytes()
    json.loads(manifest_bytes)  # complete bytes: never a half-written file
    journal = json.loads((root / ".mutation-journal.json").read_text(encoding="utf-8"))
    assert journal["operation"] == "source-rebaseline" and journal["phase"] == "prepared"
    assert not (root / "needs_recovery.json").exists()
    assert not list((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))
    assert invoke(service, "describe")["code"] == "BLOCKED"
    if stage == "journal-prepared":
        assert manifest_bytes == old_manifest
        assert invoke(service, "describe")["details"]["reason"] == "SOURCE_DRIFT"
        # The same plan resumes: the interrupted journal is preserved, not lost.
        resumed = apply_rebaseline(service, plan)
        assert resumed["code"] == "OK" and resumed["mutation_applied"] is True
        history = (root / ".mutation-recovery-history.jsonl").read_text(encoding="utf-8").splitlines()
        assert any(json.loads(line)["path"] == ".mutation-journal.json" and json.loads(line)["record"]["phase"] == "prepared" for line in history)
    else:
        assert manifest_bytes != old_manifest
        assert invoke(GuardedMutationService(root), "source-rebaseline")["drift"] == []
        assert invoke(service, "describe")["code"] == "BLOCKED"  # INDEX is stale until the guarded repair completes the interrupted apply
        repair_plan = repair_fill_plan(root, authorized_root=root.parent)
        assert [item["path"] for item in repair_plan["write_set"]] == ["INDEX"]
        bound = actor("repair")
        bound["task_root"] = str(root)
        # repair-apply never takes over this command's journal: it names the
        # resume command and writes nothing (the journal stays open, no marker).
        refused = invoke(service, "repair-apply", plan=repair_plan, plan_digest=repair_plan["plan_digest"],
                         approval={"approved": True, "plan_digest": repair_plan["plan_digest"], "actor_identity_digest": content_digest(bound),
                                   "authorized_root": str(service.authorized_root), "scope": repair_plan["scope"]}, actor=bound)
        assert refused["code"] == "RECOVERY_REQUIRED", refused
        assert f"source-rebaseline --apply --plan-digest {plan['plan_digest']}" in refused["message"]
        assert json.loads((root / ".mutation-journal.json").read_text(encoding="utf-8"))["operation"] == "source-rebaseline"
        assert not (root / "needs_recovery.json").exists()
        # The same plan resumes: the manifest is already the new one, so the
        # interrupted apply finishes from its journal instead of planning again.
        resumed = apply_rebaseline(service, plan)
        assert resumed["code"] == "OK", resumed
        assert resumed["mutation_applied"] is True and resumed["resumed_from_phase"] == "prepared"
        assert invoke(service, "describe")["code"] == "OK"
        assert not (root / ".mutation-journal.json").exists()
        assert len(list((root / "runtime" / "receipts").glob("receipt-source-rebaseline-*.json"))) == 1


def test_open_recovery_facts_of_another_write_are_not_overwritten(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    drift_brief(root)
    write(root / ".mutation-journal.json", json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root), "operation": "repair-apply"}) + "\n")
    plan = invoke(service, "source-rebaseline")["plan"]
    result = apply_rebaseline(service, plan)
    assert result["code"] == "RECOVERY_REQUIRED" and result.get("mutation_applied") is False
    assert json.loads((root / ".mutation-journal.json").read_text(encoding="utf-8"))["operation"] == "repair-apply"


def test_command_is_registered_and_reachable_from_the_cli(tmp_path, capsys):
    root = tmp_path / "task"
    service = make_service(root)
    assert "source-rebaseline" in list_commands()
    spec = command_contract("source-rebaseline")
    assert spec["mode"] == "W" and spec["implementation"] == "IMPLEMENTED" and spec["cli_available"] is True
    assert spec["canonical_event"] is False and spec["receipt_kind"] == "repair"
    assert get_command("source-rebaseline").args == ("task", "apply", "plan", "plan-digest", "approval", "actor")  # the CLI passes the actor like every other W command
    assert "runtime/state/source-manifest.json" in spec["write_paths"] and "task-contract.yaml" not in spec["write_paths"]
    from phase3.cli import main as cli_main
    drift_brief(root)
    assert cli_main(["--root", str(root), "source-rebaseline"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert [item["path"] for item in dry["drift"]] == ["runtime/steps/step-1/BRIEF.yaml"]
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(dry["plan"]), encoding="utf-8")
    bound = actor("cli")
    approval_path = tmp_path / "approval.json"
    approval_path.write_text(json.dumps({"approved": True, "plan_digest": dry["plan_digest"], "actor_identity_digest": "0" * 64,
                                         "authorized_root": str(service.authorized_root), "scope": dry["plan"]["scope"]}), encoding="utf-8")
    argv = ["--root", str(root), "--session-id", bound["session_id"], "--process-id", bound["process_id"],
            "--process-start-time", bound["process_start_time"], "--boot-generation", bound["boot_generation"],
            "source-rebaseline", "--apply", "--plan", str(plan_path), "--plan-digest", dry["plan_digest"], "--approval", str(approval_path)]
    assert cli_main(argv) != 0  # an approval for another actor is refused before any write
    refused = json.loads(capsys.readouterr().out)
    assert refused["code"] == "TARGET_NOT_AUTHORIZED"
    assert invoke(service, "describe")["code"] == "BLOCKED"


# --- requirement 3: a task declares runtime/ workspaces that take no part in traversal or digests

def test_runtime_scan_exclusions_are_empty_by_default_and_remove_declared_dirs(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    write(root / "runtime" / "workspace" / "draft" / "x.txt")
    write(root / "runtime" / "pr-checkout" / "y.txt")
    write(root / "runtime" / "notes.txt")
    before = names(root)
    assert {"runtime/workspace/draft/x.txt", "runtime/pr-checkout/y.txt", "runtime/notes.txt"} <= before
    assert scope.read_scan_exclusions(root) == frozenset()  # no declaration: behaviour unchanged

    def declare(names_list) -> None:
        write(root / "runtime" / "scan-exclusions.json",
              json.dumps({"schema": "task-scan-exclusions", "version": "v1", "runtime_dirs": names_list}) + "\n")

    declare(["workspace", "pr-checkout"])
    after = names(root)
    assert after == (before - {"runtime/workspace", "runtime/workspace/draft", "runtime/workspace/draft/x.txt",
                               "runtime/pr-checkout", "runtime/pr-checkout/y.txt"}) | {"runtime/scan-exclusions.json"}
    snap = _snapshot_files(root)
    assert not any(name.startswith(("runtime/workspace/", "runtime/pr-checkout/")) for name in snap)
    assert {"runtime/scan-exclusions.json", "runtime/notes.txt"} <= set(snap)
    assert not any(name.startswith("runtime/workspace/") for name in _files(root))

    (root / "runtime" / "linkdir").symlink_to(tmp_path)  # a link of a declared name is not a workspace: it stays in scope
    declare(["workspace", "linkdir"])
    assert "runtime/linkdir" in names(root)

    for bad in (["state"], ["steps/x"], ["../x"], [""], "scratch", [" scratch"], ["scratch "], ["a\u0000b"]):
        declare(bad)
        with pytest.raises(PathSecurityError):
            scope.read_scan_exclusions(root)
    write(root / "runtime" / "scan-exclusions.json", "{not json")
    with pytest.raises(PathSecurityError):
        names(root)

def test_scan_exclusions_declaration_must_be_a_regular_file(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    write(root / "runtime" / "scratch" / "x.txt")
    declaration = root / "runtime" / "scan-exclusions.json"
    document = {"schema": "task-scan-exclusions", "version": "v1", "runtime_dirs": ["scratch"]}
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(document) + "\n", encoding="utf-8")
    declaration.symlink_to(outside)  # a link in place of the declaration is never followed
    with pytest.raises(PathSecurityError):
        scope.read_scan_exclusions(root)
    with pytest.raises(PathSecurityError):
        names(root)  # refused by every traversal: nothing below scratch/ is hidden
    declaration.unlink()
    declaration.mkdir()
    with pytest.raises(PathSecurityError):
        scope.read_scan_exclusions(root)  # nor is a directory of that name
