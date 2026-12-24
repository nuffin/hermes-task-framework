"""``runtime/volatile-paths.json``: a live task declares the files that change on
their own, and the guarded ``reindex-apply`` reaches and keeps a clean INDEX.

The contract's own ``volatile_paths`` field is a canonical source pinned by
``runtime/state/source-manifest.json``, so a list fixed at bootstrap can live
there but a contract edited later is source drift no guarded command re-records.
The declaration file below ``runtime/`` is an ordinary INDEX-covered file (the
same shape as ``runtime/scan-exclusions.json``): declaring stales the INDEX once
and the existing guarded ``reindex-apply`` rebuilds it, dropping the declared
paths; from then on the declared files can be rewritten freely and ``describe``
stays ``OK``.  Nothing is weakened for tasks without a declaration.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

from phase2.mutation import MutationService  # noqa: E402
from phase2.repair import _files  # noqa: E402
from phase2.runtime import PathSecurityError, RuntimeIntegrityError, readback_runtime  # noqa: E402
from phase2.validator import ValidationError, canonicalize, content_digest, validate_document  # noqa: E402
from phase3.service import GuardedMutationService, invoke  # noqa: E402
from test_scan_scope_and_source_rebaseline import actor, contract, make_service, steps  # noqa: E402

DECLARATION = "runtime/volatile-paths.json"


def write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def declare(root: Path, *patterns: str) -> Path:
    """Write the task's volatile declaration exactly as a task operator would."""
    path = root / DECLARATION
    write(path, json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": list(patterns)}))
    return path


def desk_files(root: Path) -> tuple[Path, Path, Path]:
    """The three self-rewriting files the audit desk's queue daemon owns."""
    events = root / "desk" / "queue-events.log"
    heartbeat = root / "desk" / "queue.heartbeat"
    state = root / "desk" / "queue.state" / "stdwebfix1"
    write(events, "event-0\n")
    write(heartbeat, "beat-0\n")
    write(state, "state-0\n")
    return events, heartbeat, state


def reindex_plan(service: GuardedMutationService) -> dict:
    plan = invoke(service, "repair-fill-plan", operation="reindex-apply")
    assert plan.get("operation") == "reindex-apply" and plan.get("plan_digest")
    return plan


def reindex_apply(service: GuardedMutationService, plan: dict, name: str = "reindex") -> dict:
    bound = service._identity(actor(name))
    approval = {"approved": True, "plan_digest": plan["plan_digest"],
                "actor_identity_digest": content_digest(bound),
                "authorized_root": str(service.authorized_root), "scope": plan["scope"]}
    return invoke(service, "reindex-apply", plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=bound)


def reindexed(service: GuardedMutationService) -> dict:
    """One guarded reindex-apply through the plan the framework itself builds."""
    plan = reindex_plan(service)
    applied = reindex_apply(service, plan)
    assert applied.get("code") == "OK" and applied.get("mutation_applied") is True, applied
    return applied


def index_entries(root: Path) -> list[str]:
    return json.loads((root / "INDEX").read_text(encoding="utf-8"))["entries"]


# --- A: no declaration keeps the old behaviour exactly

def test_without_a_declaration_a_self_updating_file_still_stales_the_index(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    assert invoke(service, "describe")["code"] == "OK"
    events, heartbeat, state = desk_files(root)
    blocked = invoke(service, "describe")
    assert blocked["code"] == "BLOCKED" and "desk/queue.heartbeat" in str(blocked.get("message"))
    with pytest.raises(RuntimeIntegrityError, match="desk/queue.heartbeat"):
        readback_runtime(root)
    assert "volatile_paths" not in [item for item in index_entries(root) if item == DECLARATION]


# --- B: the declaration plus guarded reindex-apply reaches and stays clean

def test_declared_volatile_paths_reach_and_stay_clean(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    events, heartbeat, state = desk_files(root)
    declare(root, "desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/")

    # The declaration is itself an INDEX-covered file: it stales the INDEX once.
    assert invoke(service, "describe")["code"] == "BLOCKED"

    applied = reindexed(service)
    assert applied["readback"] is True
    assert [a["path"] for a in applied["write_set"]] == ["INDEX"]
    receipts = sorted(p.name for p in (root / "runtime" / "receipts").glob("receipt-reindex-apply-*.json"))
    assert len(receipts) == 1

    describe = invoke(service, "describe")
    assert describe["code"] == "OK"
    snapshot = describe["snapshot"]
    assert snapshot["volatile_paths"] == ["desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/"]
    assert readback_runtime(root)["index_valid"] is True

    # The declaration itself stays INDEX-covered (留痕) and the declared files left it.
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    assert DECLARATION in index["entries"]
    assert index["digests"][DECLARATION] == content_digest((root / DECLARATION).read_bytes())
    assert not any(entry.startswith("desk/") for entry in index["entries"])

    # The daemon keeps rewriting its files: describe stays OK every time.
    for round_ in range(6):
        write(events, f"event-{round_}\n")
        write(heartbeat, f"beat-{round_}\n")
        write(state, f"state-{round_}\n")
        assert invoke(service, "describe")["code"] == "OK"


def test_an_undeclared_file_still_stales_the_index_with_its_path(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    desk_files(root)
    declare(root, "desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/")
    reindexed(service)
    write(root / "desk" / "note.txt", "not declared\n")
    with pytest.raises(RuntimeIntegrityError, match="desk/note.txt"):
        readback_runtime(root)
    blocked = invoke(service, "describe")
    assert blocked["code"] == "BLOCKED" and "desk/note.txt" in str(blocked.get("message"))


def test_a_rewrite_between_the_plan_and_the_apply_does_not_break_the_guarded_apply(tmp_path):
    """The writer keeps writing: the repair plan's root digest ignores the declared file."""
    root = tmp_path / "task"
    service = make_service(root)
    events, heartbeat, state = desk_files(root)
    declare(root, "desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/")
    plan = reindex_plan(service)
    write(heartbeat, "beat-written-between-plan-and-apply\n")  # the queue daemon, mid-flight
    write(state, "state-written-between-plan-and-apply\n")
    applied = reindex_apply(service, plan)
    assert applied.get("code") == "OK" and applied.get("mutation_applied") is True, applied
    assert invoke(service, "describe")["code"] == "OK"


def test_repair_report_and_its_root_digest_leave_declared_files_out(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    desk_files(root)
    declare(root, "desk/queue.state/")
    report = invoke(service, "repair-check")
    files = report.get("files") or _files(root)
    assert "desk/queue.state/stdwebfix1" not in files
    assert "desk/queue.heartbeat" in files  # not declared: still listed and digested
    before = report["root_digest"]
    write(root / "desk" / "queue.state" / "stdwebfix1", "rewritten\n")
    assert invoke(service, "repair-check")["root_digest"] == before


# --- C: changing the declaration later is still a guarded change

def test_editing_the_declaration_on_a_live_task_is_a_guarded_change(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    assert invoke(service, "describe")["code"] == "OK"
    write(root / "desk" / "queue.state" / "stdwebfix1", "state-0\n")
    declare(root, "desk/queue.state/")
    assert invoke(service, "describe")["code"] == "BLOCKED"
    reindexed(service)
    assert invoke(service, "describe")["code"] == "OK"
    # A second edit of the declaration stales the INDEX again until the next guarded reindex.
    write(root / "desk" / "queue.heartbeat", "beat-0\n")
    declare(root, "desk/queue.state/", "desk/queue.heartbeat")
    assert invoke(service, "describe")["code"] == "BLOCKED"
    reindexed(service)
    assert invoke(service, "describe")["code"] == "OK"
    assert invoke(service, "describe")["snapshot"]["volatile_paths"] == ["desk/queue.state/", "desk/queue.heartbeat"]
    assert not any(entry.startswith("desk/") for entry in index_entries(root))


# --- D: a malformed or over-reaching declaration refuses the traversal

@pytest.mark.parametrize("raw", [
    "{not json",
    json.dumps({"schema": "task-volatile-paths", "version": "v2", "paths": []}),
    json.dumps({"schema": "other-schema", "version": "v1", "paths": []}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": [], "extra": True}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": "desk/x"}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": [123]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["**"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["INDEX"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["runtime/state/"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["runtime/*"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["../up"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["/abs/path"]}),
    json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": [" desk/x"]}),
])
def test_a_malformed_declaration_refuses_the_traversal(tmp_path, raw):
    root = tmp_path / "task"
    service = make_service(root)
    write(root / DECLARATION, raw)
    with pytest.raises(PathSecurityError):
        readback_runtime(root)
    blocked = invoke(service, "describe")
    assert blocked["code"] == "BLOCKED"
    assert "volatile paths declaration" in str(blocked.get("message"))


def test_the_declarations_own_files_can_never_be_declared_volatile(tmp_path):
    from schema.core import volatile_path_error
    for glob in (DECLARATION, "runtime/scan-exclusions.json", "runtime/*", "INDEX", "runtime/state/",
                 "runtime/steps/", "task-contract.yaml", "**", "../up", "/abs/path"):
        assert volatile_path_error(glob) is not None, glob
    assert volatile_path_error("desk/queue.state/") is None
    # Both carriers apply the same rules: the contract field and the declaration file.
    for glob in (DECLARATION, "runtime/scan-exclusions.json", "runtime/*"):
        with pytest.raises(ValidationError):
            validate_document("task-contract", {**contract(), "volatile_paths": [glob]})
    root = tmp_path / "task"
    make_service(root)
    write(root / DECLARATION, json.dumps({"schema": "task-volatile-paths", "version": "v1",
                                          "paths": ["runtime/scan-exclusions.json"]}))
    with pytest.raises(PathSecurityError):
        readback_runtime(root)


# --- E: the contract field fixed at bootstrap still works, and the two combine

def test_contract_field_and_declaration_combine(tmp_path):
    root = tmp_path / "task"
    value = contract()
    value["volatile_paths"] = ["desk/static.log"]
    MutationService(root).bootstrap(value, steps=steps(), actor=actor("bootstrap"))
    service = GuardedMutationService(root)
    write(root / "desk" / "static.log", "static\n")
    write(root / "desk" / "queue.state" / "stdwebfix1", "state-0\n")
    declare(root, "desk/queue.state/")
    reindexed(service)
    describe = invoke(service, "describe")
    assert describe["code"] == "OK"
    assert describe["snapshot"]["volatile_paths"] == ["desk/static.log", "desk/queue.state/"]
    assert not any(entry.startswith("desk/") for entry in index_entries(root))
    write(root / "desk" / "static.log", "static-2\n")
    write(root / "desk" / "queue.state" / "stdwebfix1", "state-2\n")
    assert invoke(service, "describe")["code"] == "OK"


def test_a_symlinked_declaration_is_refused(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    outside = tmp_path / "outside.json"
    write(outside, json.dumps({"schema": "task-volatile-paths", "version": "v1", "paths": ["desk/x"]}))
    (root / "runtime" / "volatile-paths.json").symlink_to(outside)
    with pytest.raises(PathSecurityError):
        readback_runtime(root)
    assert invoke(service, "describe")["code"] == "BLOCKED"


# --- F: a guarded mutation still leaves the declared files out of the INDEX it refreshes

def test_a_guarded_mutation_keeps_the_declared_files_out_of_the_index(tmp_path):
    root = tmp_path / "task"
    service = make_service(root)
    desk_files(root)
    declare(root, "desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/")
    reindexed(service)
    dispatched = service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    assert dispatched["mutation_applied"] is True
    assert not any(entry.startswith("desk/") for entry in index_entries(root))
    assert DECLARATION in index_entries(root)
    assert invoke(service, "describe")["code"] == "OK"
    # The mutation rewrote the INDEX without the volatile entries and still names them as declared.
    snapshot = readback_runtime(root)
    assert snapshot["index_valid"] is True and snapshot["volatile_paths"][-1] == "desk/queue.state/"
