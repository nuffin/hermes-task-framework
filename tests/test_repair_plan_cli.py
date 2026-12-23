"""Exercise serialized plans across independent CLI processes, not a service mock."""
from __future__ import annotations

import json
import selectors
from pathlib import Path
import subprocess
import sys

import pytest

FRAMEWORK = Path(__file__).resolve().parents[1] / "skills/task-framework"
sys.path.insert(0, str(FRAMEWORK))
from phase2.validator import content_digest
from test_guarded_repair_apply import actor, make_service, snapshot


def cli(root, *argv):
    return subprocess.run([sys.executable, "-m", "phase3.cli", "--root", str(root),
                           "--authorized-root", str(root.parent), *argv], cwd=FRAMEWORK,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("operation,scope", [("repair-apply", "task-root"),
                                             ("reindex-apply", "canonical-index")])
def test_cli_stdout_is_the_exact_guarded_plan(tmp_path, operation, scope):
    root = tmp_path / "task"
    service = make_service(root)
    (root / "output" / "new.txt").write_text("unindexed")
    before = snapshot(root)
    args = () if operation == "repair-apply" else ("--operation", operation)
    fill = cli(root, "repair-fill-plan", *args)
    assert fill.returncode == 0, fill.stderr
    path = tmp_path / "plan.json"
    path.write_text(fill.stdout)
    plan = json.loads(fill.stdout)
    digest = plan["plan_digest"]
    dry = cli(root, "repair-dry-run", "--plan", str(path), "--plan-digest", digest)
    assert dry.returncode == 0, dry.stdout
    assert json.loads(dry.stdout)["write_set"] == plan["write_set"]
    assert plan["mode"] == "PLAN" and plan["scope"] == scope and plan["operation"] == operation
    assert [item["path"] for item in plan["write_set"]] == ["INDEX"]
    assert snapshot(root) == before
    who = dict(actor("operator"), task_root=str(root))
    approval = dict(approved=True, plan_digest=digest, scope=scope,
                    actor_identity_digest=content_digest(who), authorized_root=str(root.parent))
    apply = service.repair_apply if operation == "repair-apply" else service.reindex_apply
    result = apply(plan=plan, plan_digest=digest, approval=approval, actor=who)
    assert result["code"] == "OK" and result["readback"]
    assert "output/new.txt" in json.loads((root / "INDEX").read_text())["entries"]


@pytest.mark.parametrize("operation", ["repair-apply", "reindex-apply"])
@pytest.mark.parametrize("decision", ["approved", "wrong_actor", "wrong_plan", "wrong_root", "wrong_scope", "refused", "eof"])
def test_external_approval_is_bound_to_one_live_cli_and_plan(tmp_path, operation, decision):
    root = tmp_path / "task"
    make_service(root)
    (root / "output" / "new.txt").write_text("unindexed")
    before = snapshot(root)
    fill = cli(root, "repair-fill-plan", "--operation", operation)
    assert fill.returncode == 0
    plan = json.loads(fill.stdout)
    path = tmp_path / "plan.json"
    path.write_text(fill.stdout)
    args = ["--plan", str(path), "--plan-digest", plan["plan_digest"]]
    assert cli(root, "repair-dry-run", *args).returncode == 0
    command = [sys.executable, "-m", "phase3.cli", "--root", str(root),
               "--authorized-root", str(tmp_path), operation, *args, "--approval", "-"]
    with subprocess.Popen(command, cwd=FRAMEWORK, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
        try:
            assert worker.stderr is not None
            with selectors.DefaultSelector() as selector:
                selector.register(worker.stderr, selectors.EVENT_READ)
                assert selector.select(15), "no approval request"
            request = json.loads(worker.stderr.readline())
            assert request["operation"] == operation and "approved" not in request
            assert request["root"] == str(root) and request["authorized_root"] == str(tmp_path)
            assert request["plan_digest"] == plan["plan_digest"] and request["scope"] == plan["scope"]
            assert worker.poll() is None and snapshot(root) == before
            # The test controller, not the CLI, decides on an isolated task.
            approval = {k: request[k] for k in ("plan_digest", "actor_identity_digest", "authorized_root", "scope")}
            approval["approved"] = decision != "refused"
            if decision == "wrong_actor":
                approval["actor_identity_digest"] = "0" * 64
            if decision == "wrong_plan":
                approval["plan_digest"] = "0" * 64
            if decision == "wrong_root":
                approval["authorized_root"] = str(tmp_path.parent)
            if decision == "wrong_scope":
                approval["scope"] = "task-root" if plan["scope"] == "canonical-index" else "canonical-index"
            out, err = worker.communicate("" if decision == "eof" else json.dumps(approval) + "\n", timeout=20)
        finally:
            if worker.poll() is None:
                worker.kill()
    result = json.loads(out)
    if decision == "approved":
        assert worker.returncode == 0 and result["readback"], (out, err)
        assert result["receipt"]["result"]["plan_digest"] == plan["plan_digest"]
        assert cli(root, "repair-check").returncode == 0
    else:
        assert worker.returncode != 0 and not result["mutation_applied"]
        assert snapshot(root) == before


def test_no_plan_scope_substitution_or_rehashed_extra_fields(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    before = snapshot(root)
    plan = json.loads(cli(root, "repair-fill-plan").stdout)
    path = tmp_path / "tampered.json"
    for delta in ({"scope": "canonical-index"}, {"operation": "invalid"}, {"unexpected": True}):
        candidate = {**plan, **delta}
        del candidate["plan_digest"]
        candidate["plan_digest"] = content_digest(candidate)
        path.write_text(json.dumps(candidate))
        result = cli(root, "repair-dry-run", "--plan", str(path), "--plan-digest", candidate["plan_digest"])
        assert result.returncode != 0 and json.loads(result.stdout)["code"] == "SCHEMA_INVALID"
    assert snapshot(root) == before
