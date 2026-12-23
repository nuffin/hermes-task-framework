"""Exercise public operations in new processes, not in-process CLI substitutes."""
import json
from pathlib import Path
import subprocess
import sys

from test_reparent_check import FRAMEWORK, bootstrap, document, files
from test_placement_transaction import apply
from test_e_core_cli_contracts import actor
from phase2.runtime import readback_runtime
from phase2.validator import content_digest
from phase3 import GuardedMutationService, invoke


def cli(root, task, *args, code=0):
    command = [sys.executable, "-m", "phase3.cli", "--root", str(task), "--authorized-root", str(root), *args]
    result = subprocess.run(command, cwd=FRAMEWORK, capture_output=True, text=True, timeout=30)
    assert result.returncode == code, (command, result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_public_round_trip(tmp_path, monkeypatch):
    from scripts import task_ref
    root = tmp_path / "tasks"
    root.mkdir()
    monkeypatch.setattr(task_ref, "TASKS_ROOT", str(root))
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(root))
    a, b, child = [bootstrap(root, name) for name in ("target", "next", "20261222-100001.item-fff111")]
    current = child
    req = tmp_path / "request.json"
    for doc, dest in [(document(name=child.name), a / "subtasks" / child.name),
                      (dict(document("child-move", child.name, "next"), expected_child_revision=2,
                            request_id="move"), b / "subtasks" / child.name),
                      (dict(document("child-promote", child.name), request_id="promote",
                            expected_child_revision=3), child)]:
        req.write_text(json.dumps(doc))
        preview = cli(root, current, "reparent-check", str(req))
        assert not preview["mutation_applied"]
        result = cli(root, current, str(doc["schema"]).removesuffix("-request"), str(req))
        assert result["ok"] and result["destination"] == str(dest)
        assert cli(root, dest, "describe")["readback"]
        check = cli(root, dest, "completion-check", code=13)
        assert not check["eligible"] and check["exit_code"] == 13
        assert Path(task_ref.resolve_ref("ref:fff111")) == dest
        snap = readback_runtime(dest)
        assert result["receipts"][0] in snap["receipts"]
        assert snap["events"][-1]["payload"]["new_binding"] == preview["binding_preview"]
        current = dest


def test_external_scope_and_cas(tmp_path):
    tasks, docs = tmp_path / "tasks", tmp_path / "external"
    tasks.mkdir(); docs.mkdir()
    child = bootstrap(tasks, "item")
    parent = bootstrap(tasks, "target")
    dest = parent / "subtasks/item"
    note = docs / "links.md"
    note.write_text(f"{child}/output\n{child}-other\n")
    other = tmp_path / "outside"
    other.write_text(str(child))
    (docs / "outside").symlink_to(other)
    original = files(docs)
    receipt = apply(child, tasks, document())["receipts"][0]
    assert files(docs) == original
    service = GuardedMutationService(dest, authorized_root=tasks)
    args = dict(external_root=docs, receipt_id=receipt["receipt_id"])
    plan = invoke(service, "reference-migration-plan", **args)["plan"]
    assert files(docs) == original and len(plan["changes"]) == 1
    assert cli(tasks, dest, "reference-migration-plan", "--external-root", str(docs),
               "--receipt-id", receipt["receipt_id"])["plan"] == plan
    identity = dict(actor("update"), task_root=str(dest))
    approval = dict(approved=True, plan_digest=plan["plan_digest"], authorized_root=str(tasks),
                    actor_identity_digest=content_digest(identity), scope=plan["scope"])
    def update(allow):
        return invoke(service, "reference-migrate", actor=identity, approval=allow, plan=plan, **args)
    assert not update(None)["ok"] and files(docs) == original
    note.write_text("unreviewed")
    assert not update(approval)["ok"] and note.read_text() == "unreviewed"
    note.write_bytes(original["links.md"][1])
    assert update(approval)["ok"]
    assert note.read_text() == f"{dest}/output\n{child}-other\n"
    assert other.read_text() == str(child)
    assert not invoke(service, "reference-migration-plan", external_root=tmp_path,
                      receipt_id=receipt["receipt_id"])["ok"]

def test_plan_file_inside_task_is_refused(tmp_path):
    child = bootstrap(tmp_path, "item")
    file = child / "stored.json"
    file.write_text("{}")
    before = files(tmp_path)
    result = cli(tmp_path, child, "repair-dry-run", "--plan", str(file), "--plan-digest", "0" * 64, code=2)
    assert "outside" in result["message"]
    assert files(tmp_path) == before

def test_killed_after_first_event_live_cli_resume(tmp_path):
    import selectors
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    target = bootstrap(tasks, "target")
    child = bootstrap(tasks, "item")
    moved = target / "subtasks/item"
    request = tmp_path / "request.json"
    request.write_text(json.dumps(document()))
    program = """
import os, sys
from phase2 import placement_journal
from phase3.cli import main
real = placement_journal.append_line
def crash(path, row, **kwargs):
    real(path, row, **kwargs)
    if path.name == 'events.jsonl':
        os._exit(86)
placement_journal.append_line = crash
main()
"""
    base = ["--root", str(child), "--authorized-root", str(tasks)]
    process = subprocess.run([sys.executable, "-c", program, *base, "child-adopt", str(request)],
                             cwd=FRAMEWORK, text=True, capture_output=True, timeout=20)
    assert process.returncode == 86, process.stderr
    stream = moved / "runtime/state/events.jsonl"
    prefix = stream.read_bytes()
    assert len(prefix.splitlines()) == 2
    plan = cli(tasks, child, "reparent-recovery-plan", "--request-id", "req-1", "--action", "reparent-resume")["plan"]
    stored = tmp_path / "recovery.json"
    stored.write_text(json.dumps(plan))
    command = [sys.executable, "-m", "phase3.cli", *base, "reparent-resume", "--request-id", "req-1",
               "--plan", str(stored), "--plan-digest", plan["plan_digest"], "--approval", "-"]
    with subprocess.Popen(command, cwd=FRAMEWORK, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
        try:
            assert worker.stderr is not None
            with selectors.DefaultSelector() as events:
                events.register(worker.stderr, selectors.EVENT_READ)
                assert events.select(10)
                question = json.loads(worker.stderr.readline())
            assert question["plan_digest"] == plan["plan_digest"] and question["operation"] == "reparent-resume"
            decision = {k: question[k] for k in ("actor_identity_digest", "authorized_root", "plan_digest", "scope")}
            out, err = worker.communicate(json.dumps(dict(decision, approved=True)) + "\n", timeout=20)
            assert worker.returncode == 0 and json.loads(out)["readback"], (out, err)
        finally:
            if worker.poll() is None:
                worker.kill()
    assert stream.read_bytes() == prefix
    assert readback_runtime(moved)["contract"]["parent_task_id"] == "target"
    assert readback_runtime(target)["events"][-1]["event_type"] == "CHILD_ATTACHED"

def test_legacy_projection_and_parent_view_follow_current_edge(tmp_path, monkeypatch):
    from test_child_create_integration import ACTOR, contract
    from phase2.mutation import MutationService
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    names = ["20261222-110001.parent-aaa111", "20261222-110002.next-bbb222", "20261222-110003.item-ccc333"]
    a, b, child = [tmp_path / name for name in names]
    for path in (a, b, child):
        doc = contract(path.name)
        doc["metadata"] = dict(legacy_hash=path.name[-6:], legacy_name=path.name)
        MutationService(path, authorized_root=tmp_path).bootstrap(doc, actor=ACTOR)
    def view(path):
        result = subprocess.run([sys.executable, str(FRAMEWORK / "scripts/task_api.py"), "describe", path.name[-6:]],
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    current = child
    for req, target in [(document(name=child.name, target=a.name), a),
                        (dict(document("child-move", child.name, b.name), request_id="move", expected_child_revision=2), b),
                        (dict(document("child-promote", child.name), request_id="top", expected_child_revision=3), None)]:
        response = apply(current, tmp_path, req)
        assert response["ok"], response
        current = Path(response["destination"])
        legacy = json.loads((current / ".hermes-task.json").read_text())
        assert legacy["hash"] == "ccc333" and legacy["is_subtask"] is bool(target)
        assert legacy["depth"] == int(bool(target))
        assert legacy.get("parent_hash") == (target.name[-6:] if target else None)
        assert legacy.get("parent_path") == (target.name if target else None)
        assert view(current)["canonical"]["contract"]["task_id"] == child.name
        for parent in (a, b):
            children = view(parent)["children"]
            if target == parent:
                assert children[0]["canonical"] is True and children[0]["path"] == str(current)
            else:
                assert children == []

def test_compat_status_refusal_matches_public_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_TASKS_ROOT", str(tmp_path))
    child = bootstrap(tmp_path, "20261222-100001.item-fff111")
    before = files(tmp_path)
    canonical = cli(tmp_path, child, "status", "completed", code=13)
    proc = subprocess.run([sys.executable, str(FRAMEWORK / "scripts/manage_task.py"), "status", "fff111", "completed"],
                          capture_output=True, text=True, cwd=FRAMEWORK, timeout=20)
    assert proc.returncode == 13 and json.loads(proc.stdout) == canonical, (proc.stdout, proc.stderr)
    assert files(tmp_path) == before

def decide(root, child, command, reply):
    import selectors
    args = [sys.executable, "-m", "phase3.cli", "--root", str(child), "--authorized-root", str(root), *command]
    with subprocess.Popen(args, cwd=FRAMEWORK, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
        try:
            assert worker.stderr is not None
            with selectors.DefaultSelector() as events:
                events.register(worker.stderr, selectors.EVENT_READ)
                assert events.select(10)
                line = worker.stderr.readline()
                assert line.startswith("{"), line
                question = json.loads(line)
            decision = {k: question[k] for k in ("actor_identity_digest", "authorized_root", "plan_digest", "scope")}
            decision.update(reply(question))
            out, err = worker.communicate(json.dumps(decision) + "\n", timeout=20)
            assert out, err
            return worker.returncode, json.loads(out)
        finally:
            if worker.poll() is None:
                worker.kill()


def test_external_depth_question_and_answer(tmp_path):
    from test_reparent_check import attach
    root = tmp_path / "tasks"
    root.mkdir()
    target = attach(root, bootstrap(root, "parent"), "target")
    child = bootstrap(root, "item")
    attach(root, child, "leaf")
    marker = dict(schema="child-depth-confirmation", version="v1", confirmed=True,
                  kind="explicit-current-confirmation", parent_task_id="target", parent_epoch=0,
                  parent_revision=1, confirmed_depth=2, confirmation_id="both", authorized_input_id="external")
    doc = dict(document(), expected_child_revision=2, subtree_confirmation=1, depth_confirmation=marker)
    request = tmp_path / "request.json"
    request.write_text(json.dumps(doc))
    cmd = ["child-adopt", str(request), "--depth-approval", "-"]
    def reply(question, answer):
        assert question["confirmation_question"] == dict(parent_task_id="target", target_depth=2, descendant_count=1)
        assert question["depth_confirmation"] == marker and question["request_digest"] == content_digest(doc)
        return dict(approved=True, answer=answer)
    before = files(root)
    code, result = decide(root, child, cmd, lambda q: reply(q, "数量可以"))
    assert code != 0 and not result["mutation_applied"] and files(root) == before
    code, result = decide(root, child, cmd, lambda q: reply(q, "都同意"))
    assert code == 0 and result["ok"], result
    assert result["receipts"][0]["result"]["confirmations"] == dict(subtree_confirmation=1, depth_confirmation=marker)
    assert readback_runtime(target / "subtasks/item")["contract"]["depth"] == 2


def test_external_cli_approved_text_only(tmp_path):
    root, docs = tmp_path / "tasks", tmp_path / "docs"
    root.mkdir(); docs.mkdir()
    child = bootstrap(root, "item")
    parent = bootstrap(root, "target")
    dest = parent / "subtasks/item"
    note = docs / "reference.md"
    note.write_text(str(child))
    rid = apply(child, root, document())["receipts"][0]["receipt_id"]
    options = ["--receipt-id", rid, "--external-root", str(docs)]
    plan = cli(root, dest, "reference-migration-plan", *options)["plan"]
    stored = tmp_path / "plan.json"
    stored.write_text(json.dumps(plan))
    cmd = ["reference-migrate", *options, "--plan", str(stored), "--plan-digest", plan["plan_digest"], "--approval", "-"]
    code, result = decide(root, dest, cmd, lambda q: dict(approved=False))
    assert code != 0 and not result["mutation_applied"] and note.read_text() == str(child)
    code, result = decide(root, dest, cmd, lambda q: dict(approved=q["plan_digest"] == plan["plan_digest"]))
    assert code == 0 and result["write_set"] == [str(note)] and note.read_text() == str(dest)

def test_placement_contract_discloses_retry_and_approval(tmp_path):
    for op in ("child-adopt", "child-move", "child-promote", "task-relocate"):
        contract = cli(tmp_path, tmp_path / "item", "contract", op)
        assert "request_id" in contract["idempotency"]
    for op in ("reference-migrate", "reparent-resume", "reparent-rollback"):
        assert "APPROVAL_REQUIRED" in cli(tmp_path, tmp_path / "item", "contract", op)["errors"]
