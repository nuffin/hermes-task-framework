"""TF-G17 (audit tfa1): ``child-create-resume`` refused with ``REPLAY_CONFLICT``
and one generic sentence when the resume actor's stable fields (``model`` /
``provider``) were not the creating executor's -- from another model, another
provider, or no ``--model`` / ``--provider`` flags at all (config resolution).

Since 1.7.7 the refusal (every resume phase) names both fields on both sides
and the exact flags that present the original executor again.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService, _resume_executor_mismatch
from phase3 import cli

ORIGIN = {"session_id": "session-origin", "process_id": "424242",
          "process_start_time": "1798720652527949109", "boot_generation": "boot-origin",
          "identity_id": "identity-origin", "invocation_provenance_id": "session-origin",
          "provider": "provA", "model": "modelA", "resolver": "config-env"}
# Another process, another conversation, another boot: the same executor.
RESUME = {**ORIGIN, "session_id": "session-resume", "process_id": "987654",
          "process_start_time": "1800000000000000000", "boot_generation": "boot-resume",
          "identity_id": "identity-resume", "invocation_provenance_id": "session-resume"}
RERUN = "--model modelA --provider provA"


def contract(task_id: str) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id, "title": task_id,
            "description": task_id, "execution_state": "PENDING", "acceptance_state": "PENDING",
            "epoch": 0, "auto_complete": False, "execution_profile": "fast", "review_rounds": 0,
            "final_review": True, "steps": [], "metadata": {}}


def request() -> dict:
    return {"schema": "child-create-request", "version": "v1", "request_id": "request-child",
            "parent_task_id": "parent", "expected_parent_epoch": 0, "expected_parent_revision": 1,
            "child_contract": contract("child"), "child_step_briefs": []}


def tree_bytes(root: Path) -> dict:
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and not any(part in ("tmp", "cache") for part in path.relative_to(root).parts)}


def needs_recovery_scene(tmp_path: Path):
    """The production failure shape (``tests/test_child_create_resume.py::interrupted_scene``) under a full origin identity."""
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ORIGIN)
    value = request()

    def interrupted(self, *args, **kwargs):
        raise RuntimeError("simulated interrupted child-create commit")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(MutationService, "readback", interrupted)
    try:
        with pytest.raises(Exception):
            service.child_create(value, actor=ORIGIN)
    finally:
        monkeypatch.undo()
    journal = json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery"
    return root, service, value


@pytest.mark.parametrize("changed", [
    {"model": "modelB"},
    {"provider": "provB"},
    {"model": "config-model", "provider": "config-provider"},
    {"model": None, "provider": None},
])
def test_resume_names_both_fields_both_sides_and_the_rerun_flags_with_zero_writes(tmp_path, changed):
    root, service, value = needs_recovery_scene(tmp_path)
    before = tree_bytes(root)
    who = {**RESUME, **changed}

    with pytest.raises(MutationRejected) as info:
        service.child_create_resume(value, actor=who)

    failure = info.value
    assert failure.code == "REPLAY_CONFLICT"
    message = str(failure)
    assert "model/provider mismatch" in message
    assert "model=modelA" in message and "provider=provA" in message
    assert f"model={who['model']}" in message and f"provider={who['provider']}" in message
    assert RERUN in message and "child-create-resume" in message
    assert failure.details == {"event_model": "modelA", "event_provider": "provA",
                               "resume_model": who["model"], "resume_provider": who["provider"],
                               "next": f"child-create-resume <request.json> {RERUN}"}
    assert tree_bytes(root) == before
    assert (root / ".child-create-journal.json").is_file()

    # The refusal wrote nothing and blocked nothing: the original executor still resumes.
    result = service.child_create_resume(value, actor=RESUME)
    assert result.get("recovery", result).get("resumed", True) is not False
    assert not (root / ".child-create-journal.json").exists()
    assert not (root / "needs_recovery.json").exists()


def test_cli_resume_without_model_and_provider_flags_names_the_original_executor(tmp_path, capsys):
    root, service, value = needs_recovery_scene(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(value), encoding="utf-8")
    before = tree_bytes(root)

    rc = cli.main(["--root", str(root), "--authorized-root", str(tmp_path),
                   "--session-id", "s9", "--process-id", "p9", "--process-start-time", "9", "--boot-generation", "b9",
                   "child-create-resume", str(request_path)])
    result = json.loads(capsys.readouterr().out)

    assert rc == 2
    assert result["code"] == "REPLAY_CONFLICT"
    assert "model=modelA" in result["message"] and "provider=provA" in result["message"]
    assert RERUN in result["message"]
    assert result["details"]["next"] == f"child-create-resume <request.json> {RERUN}"
    assert tree_bytes(root) == before


def test_every_resume_phase_shares_the_named_refusal():
    failure = _resume_executor_mismatch({"model": "m1", "provider": "p1", "process_id": "x"},
                                        {"model": "m2", "provider": "p2"}, event_label="child CREATED event")
    assert failure.code == "REPLAY_CONFLICT"
    assert str(failure) == ("model/provider mismatch: the child CREATED event was written by model=m1 provider=p1, "
                            "this resume presents model=m2 provider=p2; "
                            "next: rerun child-create-resume <request.json> with --model m1 --provider p1")
    assert failure.details["event_model"] == "m1" and failure.details["resume_provider"] == "p2"
