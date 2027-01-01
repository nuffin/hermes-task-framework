"""CLI smoke: every verb's argparse defaults must reach ``invoke``.

Before v1.7.4 the branch shared by ``dispatch`` / ``accept`` / ``continue``
always passed ``continues_from`` and ``new_root``; ``dispatch()`` and
``accept()`` take neither, so both verbs failed with ``SCHEMA_INVALID ...
unexpected keyword argument 'continues_from'`` before any service code ran.
The stand-in service binds every call against the real method's signature, so
a keyword the verb does not accept is a failure here, never a swallowed extra.
"""
from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "skills" / "task-framework"
sys.path.insert(0, str(FRAMEWORK))

from phase3 import GuardedMutationService
from phase3 import cli

OK = {"code": "OK", "ok": True, "exit_code": 0, "mutation_applied": False, "write_set": []}

# (verb, argv after the verb, service method the CLI must reach; None = no service call)
PLAN_APPROVAL = ["--plan", "{plan}", "--plan-digest", "d", "--approval", "{approval}"]
VERBS = [
    ("commands", [], None),
    ("contract", ["dispatch"], None),
    ("bootstrap", ["{contract}"], "bootstrap"),
    ("child-create", ["{request}"], "child_create"),
    ("child-create-resume", ["{request}"], "child_create_resume"),
    ("status", ["active"], "status"),
    ("reparent-check", ["{request}"], "reparent_check"),
    ("child-adopt", ["{request}"], "child_adopt"),
    ("child-move", ["{request}"], "child_move"),
    ("child-promote", ["{request}"], "child_promote"),
    ("task-relocate", ["{request}"], "task_relocate"),
    ("child-rename", ["{request}"], "child_rename"),
    ("reparent-recovery-plan", ["--action", "reparent-resume", "--request-id", "r1"], "reparent_recovery_plan"),
    ("reparent-resume", ["--request-id", "r1", *PLAN_APPROVAL], "reparent_resume"),
    ("reparent-rollback", ["--request-id", "r1", *PLAN_APPROVAL], "reparent_rollback"),
    ("reference-migration-plan", ["--external-root", "{root}", "--receipt-id", "rc1"], "reference_migration_plan"),
    ("reference-migrate", ["--external-root", "{root}", "--receipt-id", "rc1", *PLAN_APPROVAL], "reference_migrate"),
    ("describe", [], "describe"),
    ("symlink-check", [], "symlink_check"),
    ("completion-check", [], "completion_check"),
    ("reindex", [], "reindex"),
    ("repair-check", [], "repair"),
    ("repair-fill-plan", [], "repair"),
    ("repair-dry-run", ["--plan", "{plan}", "--plan-digest", "d"], "repair"),
    ("repair-apply", list(PLAN_APPROVAL), "repair_apply"),
    ("reindex-apply", list(PLAN_APPROVAL), "reindex_apply"),
    ("source-rebaseline", [], "source_rebaseline"),
    ("dispatch", [], "dispatch"),
    ("accept", [], "accept"),
    ("continue", ["--continues-from", "task-1", "--new-root", "{root}/next"], "continue_task"),
    ("abandon", [], "abandon"),
    ("reopen", ["--continues-from", "task-1"], "reopen"),
    ("execution-record", ["SUCCEEDED"], "execution_record"),
    ("review-record", ["ACCEPTED"], "review_record"),
    ("revision-request", ["step-1", "attempt-1", "brief-sha", "source-digest", "{}"], "revision_request"),
    ("final-review", ["ACCEPTED", "--final-artifact-path", "{root}/artifact", "--final-artifact-digest", "d",
                      "--final-artifact-readback-digest", "d", "--scope", "{}", "--review-receipt-id", "rc1",
                      "--reviewer-identity-json", "{}"], "final_review"),
    ("supersede", ["--supersedes", "task-1", "--successor-task-id", "task-2", "--successor-root", "{root}/s"], "supersede"),
    ("reconcile", ["{}"], "reconcile"),
]


class SignatureBoundService:
    """Zero-write stand-in: each verb binds its kwargs against the real signature."""

    def __init__(self, root, authorized_root=None):
        self.root = Path(root)
        self.authorized_root = Path(authorized_root) if authorized_root else self.root
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, name: str):
        signature = inspect.signature(getattr(GuardedMutationService, name))

        def verb(*args, **kwargs):
            signature.bind(self, *args, **kwargs)  # TypeError on a keyword the verb does not take
            self.calls.append((name, kwargs))
            return {"command": name, **OK}

        verb.__signature__ = signature  # the CLI's kwarg filter sees the real shape too
        return verb


@pytest.fixture
def services(monkeypatch):
    created = []

    def factory(root, authorized_root=None):
        created.append(SignatureBoundService(root, authorized_root))
        return created[-1]

    monkeypatch.setattr(cli, "GuardedMutationService", factory)
    return created


@pytest.fixture
def scene(tmp_path: Path) -> dict[str, str]:
    """The task root (empty) and the files some verbs read before ``invoke``."""
    root = tmp_path / "task"
    root.mkdir()
    files = {"contract": tmp_path / "contract.json", "request": tmp_path / "request.json",
             "plan": tmp_path / "plan.json", "approval": tmp_path / "approval.json"}
    files["contract"].write_text(json.dumps({"schema": "task-contract"}), encoding="utf-8")
    files["request"].write_text("{}", encoding="utf-8")
    files["plan"].write_text(json.dumps({"plan_digest": "d"}), encoding="utf-8")
    files["approval"].write_text("{}", encoding="utf-8")
    return {"root": str(root), **{key: str(value) for key, value in files.items()}}


def run(capsys, scene: dict[str, str], verb: str, *extra) -> dict:
    argv = [str(item) for item in extra]
    for key, value in scene.items():
        argv = [item.replace("{" + key + "}", value) for item in argv]
    code = cli.main(["--root", scene["root"], "--authorized-root", str(Path(scene["root"]).parent), verb, *argv])
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    result = json.loads(lines[-1])
    assert code == result.get("exit_code", 0)  # `contract` returns a bare document
    return result


@pytest.mark.parametrize("verb,extra,method", VERBS, ids=[verb for verb, _, _ in VERBS])
def test_every_cli_verb_reaches_invoke_with_arguments_it_accepts(verb, extra, method, services, scene, capsys):
    result = run(capsys, scene, verb, *extra)
    if method is None:
        assert services == [], f"{verb} must not build a service"
        return
    assert result["exit_code"] == 0 and result["code"] == "OK", result
    assert len(services) == 1 and [name for name, _ in services[0].calls] == [method], result


def test_continuation_arguments_reach_only_the_verbs_that_accept_them(services, scene, capsys):
    assert run(capsys, scene, "dispatch")["code"] == "OK"
    assert run(capsys, scene, "continue", "--continues-from", "task-1", "--new-root", scene["root"] + "/next")["code"] == "OK"
    assert run(capsys, scene, "reopen", "--continues-from", "task-1")["code"] == "OK"
    by_method = {name: kwargs for service in services for name, kwargs in service.calls}
    assert "continues_from" not in by_method["dispatch"] and "new_root" not in by_method["dispatch"]
    assert by_method["continue_task"]["continues_from"] == "task-1"
    assert by_method["continue_task"]["new_root"] == Path(scene["root"]) / "next"
    assert by_method["reopen"]["continues_from"] == "task-1"


def test_execution_record_without_evidence_id_names_required_keys_and_an_example(services, scene, capsys):
    # The sw3b shape: schema/version/task_id/epoch/step_id/attempt_id but no evidence_id.
    item = {"schema": "evidence", "version": "v1", "task_id": "task-1", "epoch": 0,
            "step_id": "step-1", "attempt_id": "attempt-1"}
    result = run(capsys, scene, "execution-record", "SUCCEEDED", "--evidence", json.dumps(item))
    assert result["code"] == "SCHEMA_INVALID" and result["exit_code"] == 2, result
    assert services[0].calls == [], "the refusal must happen before any service call"
    text = json.dumps(result, ensure_ascii=False)
    assert "missing evidence_id" in text
    for key in ("evidence_id", "task_id", "epoch", "kind", "path", "digest"):
        assert key in text, key
    assert "runtime/evidence/" in text and "readback" in text  # the redacted example


def test_execution_record_with_a_complete_item_still_reaches_the_service(services, scene, capsys):
    item = {"evidence_id": "e1", "task_id": "task-1", "step_id": "step-1", "epoch": 0, "kind": "readback",
            "path": "runtime/evidence/final.txt", "digest": "d" * 64, "readback_digest": "d" * 64}
    result = run(capsys, scene, "execution-record", "SUCCEEDED", "--evidence", json.dumps(item))
    assert result["code"] == "OK", result
    assert services[0].calls[0][1]["evidence"] == [item]
