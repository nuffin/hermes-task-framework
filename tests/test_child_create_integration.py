from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationRejected, MutationService
from phase2.runtime import readback_child_binding
from phase2.validator import content_digest
from phase3.cli import build_parser
from phase3.identity import build_identity
from phase3.registry import COMMANDS
from phase3.service import GuardedMutationService, Phase3Error
from phase3 import TrustedChildCreateIntegration, VerifiedAuthorization


ACTOR = {"session_id": "session", "dispatch_id": "dispatch"}


def contract(task_id: str) -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": task_id, "description": task_id, "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "auto_complete": False,
        "execution_profile": "fast", "review_rounds": 0, "final_review": True,
        "steps": [], "metadata": {},
    }


def request(parent: str, child: str, revision: int, *, request_id: str | None = None,
            confirmation: dict | None = None, title: str | None = None) -> dict:
    child_value = contract(child)
    if title is not None:
        child_value["title"] = title
    value = {
        "schema": "child-create-request", "version": "v1",
        "request_id": request_id or f"request-{child}",
        "parent_task_id": parent, "expected_parent_epoch": 0,
        "expected_parent_revision": revision, "child_contract": child_value,
        "child_step_briefs": [],
    }
    if confirmation is not None:
        value["depth_confirmation"] = confirmation
    return value


def child_dir(root: Path) -> Path:
    return next((root / "subtasks").iterdir())


def test_event_receipt_and_contract_bind_the_same_identities(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)

    result = service.child_create(request("parent", "child", 1), actor=ACTOR)
    event = result["event"]
    receipt = result["receipt"]
    child = result["child"]["contract"]
    payload = event["payload"]

    assert event["event_type"] == "CHILD_CREATED"
    assert receipt["kind"] == "child-create"
    assert payload["parent"]["task_id"] == receipt["result"]["parent"]["task_id"] == "parent"
    assert payload["child"]["task_id"] == receipt["result"]["child"]["task_id"] == child["task_id"] == "child"
    assert child["parent_task_id"] == payload["parent"]["task_id"]
    assert child["parent_link_id"] == payload["parent_link_id"]
    assert child["parent_revision"] == payload["parent"]["revision_before"]
    assert receipt["source_digest"] == result["binding"]["parent_snapshot_id"]
    assert receipt["result"]["readback"]["binding_verified"] is True


def test_depth_guard_is_zero_write_then_authorized_nested_create_succeeds(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    first = service.child_create(request("parent", "child", 1), actor=ACTOR)
    child_root = child_dir(root)
    nested = MutationService(
        child_root,
        authorized_root=tmp_path,
        authorization_verifier=lambda value: value["authorized_input_id"] == "authorization-1",
    )
    before = sorted(str(path.relative_to(child_root)) for path in child_root.rglob("*"))

    with pytest.raises(MutationRejected) as failure:
        nested.child_create(request("child", "grandchild", 1), actor=ACTOR)
    assert failure.value.code == "CONFIRMATION_REQUIRED"
    assert not (child_root / "subtasks").exists()
    assert before == sorted(str(path.relative_to(child_root)) for path in child_root.rglob("*"))

    marker = {
        "schema": "child-depth-confirmation", "version": "v1",
        "kind": "explicit-current-confirmation", "confirmed": True,
        "confirmation_id": "confirmation-1", "authorized_input_id": "authorization-1",
        "parent_task_id": "child", "parent_epoch": 0, "parent_revision": 1,
        "confirmed_depth": 2,
    }
    result = nested.child_create(
        request("child", "grandchild", 1, confirmation=marker), actor=ACTOR
    )
    grandchild = result["child"]["contract"]
    assert grandchild["depth"] == 2
    assert grandchild["parent_task_id"] == "child"
    assert grandchild["parent_root_relpath"].endswith("/subtasks/" + child_root.name)
    assert next((child_root / "subtasks").iterdir()).is_dir()


def phase3_actor(root: Path, suffix: str) -> dict:
    return build_identity(
        root=root, session_id=f"session-{suffix}", dispatch_id=f"dispatch-{suffix}",
        provider="test-provider", model="test-model", explicit_authorized=True,
    )


def current_marker(parent_task_id: str = "child", *, parent_epoch: int = 0,
                   parent_revision: int = 1, confirmed_depth: int = 2) -> dict:
    return {
        "schema": "child-depth-confirmation", "version": "v1",
        "kind": "explicit-current-confirmation", "confirmed": True,
        "confirmation_id": "confirmation-1", "authorized_input_id": "authorization-1",
        "parent_task_id": parent_task_id, "parent_epoch": parent_epoch,
        "parent_revision": parent_revision, "confirmed_depth": confirmed_depth,
    }


def tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    }


def phase3_nested_service(root: Path, tmp_path: Path, verifier=None) -> GuardedMutationService:
    return GuardedMutationService(
        root, authorized_root=tmp_path, authorization_verifier=verifier,
    )


def test_phase3_injected_verifier_authorizes_exact_depth_two_marker(tmp_path):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    seen: list[dict] = []

    def verifier(value):
        seen.append(dict(value))
        return value == current_marker()

    nested = phase3_nested_service(child_root, tmp_path, verifier)
    child_actor = phase3_actor(child_root, "child")
    result = nested.child_create(
        request("child", "grandchild", 1, confirmation=current_marker()),
        actor=child_actor,
    )

    assert result["mutation_applied"] is True
    assert seen == [current_marker()]
    grandchild = result["child"]["contract"]
    assert grandchild["parent_task_id"] == current_marker()["parent_task_id"]
    assert grandchild["parent_epoch"] == current_marker()["parent_epoch"]
    assert grandchild["parent_revision"] == current_marker()["parent_revision"]
    assert grandchild["depth"] == current_marker()["confirmed_depth"]
    assert result["event"]["payload"]["depth_confirmation"] == current_marker()
    assert result["receipt"]["result"]["depth_confirmation"] == current_marker()


def test_trusted_integration_binds_source_and_exact_marker(tmp_path):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    seen: list[dict] = []

    def trusted_source(marker):
        seen.append(dict(marker))
        return VerifiedAuthorization(
            source="eir-task-orchestrator",
            authorized_input_id=marker["authorized_input_id"],
            marker=dict(marker),
        )

    integration = TrustedChildCreateIntegration(
        child_root,
        authorized_root=tmp_path,
        authorization_source="eir-task-orchestrator",
        authorization_verifier=trusted_source,
    )
    result = integration.child_create(
        request("child", "grandchild", 1, confirmation=current_marker()),
        actor=phase3_actor(child_root, "child"),
    )

    assert seen == [current_marker()]
    assert result["mutation_applied"] is True
    assert result["binding"]["binding_verified"] is True
    assert result["event"]["payload"]["depth_confirmation"] == seen[0]
    assert result["receipt"]["result"]["depth_confirmation"] == seen[0]


def test_trusted_integration_rejects_missing_or_unbound_authorization(tmp_path):
    root = tmp_path / "parent"
    with pytest.raises(ValueError, match="trusted authorization_verifier"):
        TrustedChildCreateIntegration(
            root,
            authorized_root=tmp_path,
            authorization_source="eir-task-orchestrator",
            authorization_verifier=None,
        )

    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    before = tree_bytes(child_root)

    def unbound_source(marker):
        return VerifiedAuthorization(
            source="different-source",
            authorized_input_id=marker["authorized_input_id"],
            marker=dict(marker),
        )

    integration = TrustedChildCreateIntegration(
        child_root,
        authorized_root=tmp_path,
        authorization_source="eir-task-orchestrator",
        authorization_verifier=unbound_source,
    )
    with pytest.raises(Phase3Error) as failure:
        integration.child_create(
            request("child", "grandchild", 1, confirmation=current_marker()),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == "AUTHORIZATION_REQUIRED"
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


def test_trusted_integration_rejects_source_marker_mismatch_without_writes(tmp_path):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    before = tree_bytes(child_root)

    def mismatched_source(marker):
        altered = dict(marker)
        altered["parent_revision"] += 1
        return VerifiedAuthorization(
            source="eir-task-orchestrator",
            authorized_input_id=marker["authorized_input_id"],
            marker=altered,
        )

    integration = TrustedChildCreateIntegration(
        child_root,
        authorized_root=tmp_path,
        authorization_source="eir-task-orchestrator",
        authorization_verifier=mismatched_source,
    )
    with pytest.raises(Phase3Error) as failure:
        integration.child_create(
            request("child", "grandchild", 1, confirmation=current_marker()),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == "AUTHORIZATION_REQUIRED"
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


@pytest.mark.parametrize("field,wrong_type", [
    ("confirmed", 1),
    ("parent_epoch", True),
    ("parent_revision", True),
    ("confirmed_depth", True),
])
def test_trusted_integration_rejects_bool_integer_marker_coercion_without_writes(
    tmp_path, field, wrong_type
):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    before = tree_bytes(child_root)

    def weakly_equal_source(marker):
        altered = dict(marker)
        altered[field] = wrong_type
        return VerifiedAuthorization(
            source="eir-task-orchestrator",
            authorized_input_id=marker["authorized_input_id"],
            marker=altered,
        )

    integration = TrustedChildCreateIntegration(
        child_root,
        authorized_root=tmp_path,
        authorization_source="eir-task-orchestrator",
        authorization_verifier=weakly_equal_source,
    )
    with pytest.raises(Phase3Error) as failure:
        integration.child_create(
            request("child", "grandchild", 1, confirmation=current_marker()),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == "AUTHORIZATION_REQUIRED"
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


@pytest.mark.parametrize("mutation", ["missing", "extra", "unsupported"])
def test_trusted_integration_rejects_non_exact_marker_shape_without_writes(tmp_path, mutation):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    before = tree_bytes(child_root)

    def malformed_source(marker):
        altered = dict(marker)
        if mutation == "missing":
            altered.pop("parent_revision")
        elif mutation == "extra":
            altered["unexpected"] = "value"
        else:
            altered["confirmation_id"] = object()
        return VerifiedAuthorization(
            source="eir-task-orchestrator",
            authorized_input_id=marker["authorized_input_id"],
            marker=altered,
        )

    integration = TrustedChildCreateIntegration(
        child_root,
        authorized_root=tmp_path,
        authorization_source="eir-task-orchestrator",
        authorization_verifier=malformed_source,
    )
    with pytest.raises(Phase3Error) as failure:
        integration.child_create(
            request("child", "grandchild", 1, confirmation=current_marker()),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == "AUTHORIZATION_REQUIRED"
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


@pytest.mark.parametrize("field,value", [
    ("parent_task_id", "other-parent"), ("parent_epoch", 1),
    ("parent_revision", 2), ("confirmed_depth", 3),
])
def test_phase3_marker_binding_mismatch_is_zero_write(tmp_path, field, value):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    nested = phase3_nested_service(child_root, tmp_path, lambda value: True)
    before = tree_bytes(child_root)
    marker = current_marker()
    marker[field] = value

    with pytest.raises(Phase3Error) as failure:
        nested.child_create(
            request("child", "grandchild", 1, confirmation=marker),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == "CONFIRMATION_STALE"
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


@pytest.mark.parametrize("verifier,code", [(None, "AUTHORIZATION_UNAVAILABLE"),
                                             (lambda value: False, "AUTHORIZATION_REQUIRED")])
def test_phase3_verifier_failure_is_zero_write(tmp_path, verifier, code):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    nested = phase3_nested_service(child_root, tmp_path, verifier)
    before = tree_bytes(child_root)

    with pytest.raises(Phase3Error) as failure:
        nested.child_create(
            request("child", "grandchild", 1, confirmation=current_marker()),
            actor=phase3_actor(child_root, "child"),
        )

    assert failure.value.code == code
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


def test_replay_changed_child_content_is_conflict(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.child_create(request("parent", "child", 1), actor=ACTOR)
    with pytest.raises(MutationRejected) as failure:
        service.child_create(
            request("parent", "child", 1, title="changed"), actor=ACTOR
        )
    assert failure.value.code == "REPLAY_CONFLICT"
    assert len(service.readback()["events"]) == 2


def test_subtasks_symlink_and_invalid_parent_fail_closed(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, root / "subtasks")
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child", 1), actor=ACTOR)
    assert failure.value.code in {"PATH_ESCAPE", "BLOCKED"}
    assert not any(outside.iterdir())

    missing = MutationService(tmp_path / "missing", authorized_root=tmp_path)
    with pytest.raises(Exception):
        missing.child_create(request("missing", "child", 0), actor=ACTOR)


def test_standalone_cli_remains_fail_closed_without_trusted_verifier(tmp_path):
    root = tmp_path / "parent"
    parent = phase3_nested_service(root, tmp_path)
    parent_actor = phase3_actor(root, "parent")
    parent.bootstrap(contract("parent"), actor=parent_actor)
    first = parent.child_create(request("parent", "child", 1), actor=parent_actor)
    child_root = Path(first["child"]["root"])
    request_path = tmp_path / "nested-request.json"
    request_path.write_text(
        json.dumps(request("child", "grandchild", 1, confirmation=current_marker())),
        encoding="utf-8",
    )
    before = tree_bytes(child_root)
    framework = ROOT / "skills" / "task-framework"
    completed = subprocess.run(
        [
            sys.executable, "-m", "phase3.cli", "--root", str(child_root),
            "--authorized-root", str(tmp_path), "--session-id", "cli-session",
            "--dispatch-id", "cli-dispatch", "--process-id", "cli-process",
            "--process-start-time", "cli-start", "--boot-generation", "cli-boot",
            "--provider", "cli-provider", "--model", "cli-model", "--resolver", "cli-resolver",
            "child-create", str(request_path),
        ],
        cwd=framework,
        env={**os.environ, "PYTHONPATH": str(framework)},
        capture_output=True,
        text=True,
        check=False,
    )

    payload = json.loads(completed.stdout)
    assert completed.returncode != 0
    assert payload["code"] == "AUTHORIZATION_UNAVAILABLE"
    assert payload["mutation_applied"] is False
    assert tree_bytes(child_root) == before
    assert not (child_root / "subtasks").exists()


def test_cli_registry_parity_includes_one_child_create_operation():
    parser = build_parser()
    choices = set(parser._subparsers._group_actions[0].choices)
    assert choices == {name for name, spec in COMMANDS.items() if spec.cli_available}
    assert "child-create" in choices
    assert "child-of-child-create" not in choices


def test_duplicate_child_identity_with_new_request_id_is_zero_write(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.child_create(request("parent", "child", 1), actor=ACTOR)
    before_events = (root / "runtime" / "state" / "events.jsonl").read_bytes()
    before_children = sorted(path.name for path in (root / "subtasks").iterdir())
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child", 2, request_id="request-new"), actor=ACTOR)
    assert failure.value.code == "CHILD_DESTINATION_CONFLICT"
    assert (root / "runtime" / "state" / "events.jsonl").read_bytes() == before_events
    assert sorted(path.name for path in (root / "subtasks").iterdir()) == before_children


def test_authorization_source_is_required_for_deeper_replay_and_write(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    service.child_create(request("parent", "child", 1), actor=ACTOR)
    child_root = child_dir(root)
    marker = {
        "schema": "child-depth-confirmation", "version": "v1",
        "kind": "explicit-current-confirmation", "confirmed": True,
        "confirmation_id": "confirmation-1", "authorized_input_id": "authorization-1",
        "parent_task_id": "child", "parent_epoch": 0, "parent_revision": 1,
        "confirmed_depth": 2,
    }
    nested = MutationService(child_root, authorized_root=tmp_path)
    with pytest.raises(MutationRejected) as failure:
        nested.child_create(request("child", "grandchild", 1, confirmation=marker), actor=ACTOR)
    assert failure.value.code == "AUTHORIZATION_UNAVAILABLE"
    assert not (child_root / "subtasks").exists()


def test_symlinked_authorized_root_parent_and_destination_are_refused(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    outside = tmp_path / "outside"
    outside.mkdir()
    authorized_link = tmp_path / "authorized-link"
    os.symlink(tmp_path, authorized_link)
    with pytest.raises(MutationRejected) as failure:
        MutationService(root, authorized_root=authorized_link).child_create(
            request("parent", "child", 1), actor=ACTOR
        )
    assert failure.value.code == "PATH_ESCAPE"
    parent_link = tmp_path / "parent-link"
    os.symlink(root, parent_link)
    with pytest.raises(Exception):
        MutationService(parent_link, authorized_root=tmp_path).child_create(
            request("parent", "child", 1), actor=ACTOR
        )
    link_id = "child-link-" + content_digest({
        "request_id": "request-child", "parent_task_id": "parent", "child_task_id": "child"
    })[:24]
    destination = root / "subtasks" / ("child-child-" + link_id[-6:])
    (root / "subtasks").mkdir()
    os.symlink(outside, destination)
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child", 1), actor=ACTOR)
    assert failure.value.code in {"PATH_ESCAPE", "BLOCKED"}
    assert not any(outside.iterdir())


def test_bidirectional_readback_rejects_child_tamper_and_receipt_tamper(tmp_path):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    result = service.child_create(request("parent", "child", 1), actor=ACTOR)
    child_root = child_dir(root)
    child_contract_path = child_root / "task-contract.yaml"
    child_contract = json.loads(json.dumps(result["child"]["contract"]))
    child_contract["parent_link_id"] = "tampered-link"
    child_contract_path.write_text("\n".join(f"{key}: {json.dumps(value)}" for key, value in child_contract.items()) + "\n", encoding="utf-8")
    with pytest.raises(Exception):
        readback_child_binding(root, child_root, result["event"], authorized_root=tmp_path)

    # A separately tampered receipt is also a blocked canonical readback, not a replay success.
    receipt_path = next(
        path for path in root.joinpath("runtime", "receipts").glob("*.json")
        if json.loads(path.read_text(encoding="utf-8")).get("kind") == "child-create"
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["result"]["readback"]["binding_verified"] = False
    receipt_path.write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "child", 1), actor=ACTOR)
    assert failure.value.code == "BLOCKED"


def test_multi_tree_journal_blocks_after_post_fact_failure(tmp_path, monkeypatch):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)
    import phase2.mutation as mutation_module
    monkeypatch.setattr(
        mutation_module,
        "readback_child_binding",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("injected readback failure")),
    )
    with pytest.raises(RuntimeError):
        service.child_create(request("parent", "child", 1), actor=ACTOR)
    journal = json.loads((root / ".child-create-journal.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery"
    assert (root / "needs_recovery.json").is_file()
    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "other", 1, request_id="other"), actor=ACTOR)
    assert failure.value.code == "BLOCKED"


def test_child_fact_failure_before_parent_event_preserves_journal_and_blocks(tmp_path, monkeypatch):
    root = tmp_path / "parent"
    service = MutationService(root, authorized_root=tmp_path)
    service.bootstrap(contract("parent"), actor=ACTOR)

    from phase2 import receipts as receipts_module

    original_write = receipts_module.ReceiptStore.write

    def fail_child_receipt(self, receipt):
        if self.root.parent.name == "subtasks":
            raise RuntimeError("injected child receipt failure")
        return original_write(self, receipt)

    monkeypatch.setattr(receipts_module.ReceiptStore, "write", fail_child_receipt)
    with pytest.raises(RuntimeError, match="injected child receipt failure"):
        service.child_create(request("parent", "child", 1), actor=ACTOR)

    child_root = child_dir(root)
    assert (child_root / "runtime" / "state" / "events.jsonl").read_bytes()
    assert (child_root / "needs_recovery.json").is_file()
    journal_path = root / ".child-create-journal.json"
    assert journal_path.is_file()
    assert json.loads(journal_path.read_text(encoding="utf-8"))["phase"] == "needs_recovery"
    assert (root / "needs_recovery.json").is_file()

    with pytest.raises(MutationRejected) as failure:
        service.child_create(request("parent", "other", 1, request_id="other"), actor=ACTOR)
    assert failure.value.code == "BLOCKED"
