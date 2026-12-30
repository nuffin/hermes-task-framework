"""Focused Phase 1 schema/fixture tests; legacy commands are intentionally untouched."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "phase1"
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from schema import (
    DuplicateKeyError,
    SchemaError,
    ValidationError,
    canonical_digest,
    canonical_json,
    inspect_artifact_tree,
    list_schemas,
    parse_document,
)

VALID_FILES = {
    "task-contract": "task-contract.json",
    "step-brief": "step-brief.json",
    "runtime-state": "runtime-state.json",
    "runtime-event": "runtime-event.json",
    "receipt": "receipt.json",
    "child-create-request": "child-create-request.json",
    "child-adopt-request": "child-adopt-request.json",
    "child-move-request": "child-move-request.json",
    "child-promote-request": "child-promote-request.json",
    "task-relocate-request": "task-relocate-request.json",
    "child-rename-request": "child-rename-request.json",
    "evidence": "evidence.json",
    "typed-target": "typed-target.json",
    "yolo-dispatch": "yolo-dispatch.json",
    "handoff-budget": "handoff-budget.json",
    "error-result": "error-result.json",
    "command-contract": "command-contract.json",
}


def _snapshot(path: Path) -> dict[str, str]:
    return {
        str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in path.rglob("*") if p.is_file()
    }


def test_every_registered_schema_has_valid_fixture():
    assert set(VALID_FILES) == {name.split("/", 1)[0] for name in list_schemas()}
    for schema_name, filename in VALID_FILES.items():
        text = (FIXTURES / "valid-schemas" / filename).read_text(encoding="utf-8")
        parsed = parse_document(text, schema_name, source_path=filename)
        assert parsed["schema"] == schema_name


def test_canonical_hash_vectors_are_stable():
    vectors = json.loads((FIXTURES / "canonical-hash-vectors.json").read_text())
    for vector in vectors["vectors"]:
        assert canonical_json(vector["value"]) == vector["canonical"]
        assert canonical_digest(vector["value"]) == vector["digest"]
    assert canonical_json({"b": 2, "a": 1}) == '{"a":1,"b":2}'


def test_task_contract_defaults_are_materialized():
    minimum = {
        "schema": "task-contract", "version": "v1", "task_id": "task-default",
        "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0,
    }
    parsed = parse_document(json.dumps(minimum), "task-contract", format="json")
    assert parsed["execution_profile"] == "fast"
    assert parsed["review_rounds"] == 0
    assert parsed["final_review"] is True
    assert parsed["auto_complete"] is False


@pytest.mark.parametrize("filename", [
    "negative-duplicate.json", "negative-duplicate.yaml", "negative-unknown.json",
    "negative-wrong-type.json", "negative-path.json", "negative-enum.json",
    "negative-state-pair.json", "negative-cli-claim.json", "negative-review-round.json",
    "negative-target-enum.json",
])
def test_negative_fixtures_reject(filename):
    path = FIXTURES / filename
    schema = "typed-target" if "path" in filename or "target-enum" in filename else (
        "command-contract" if "cli" in filename else (
            "yolo-dispatch" if "review-round" in filename else "task-contract"
        )
    )
    if filename == "negative-duplicate.yaml":
        with pytest.raises(DuplicateKeyError):
            parse_document(path.read_text(), schema, source_path=filename)
    else:
        with pytest.raises((SchemaError, ValidationError)):
            parse_document(path.read_text(), schema, source_path=filename)


def test_yolo_requires_distinct_process_session_and_dispatch_identities():
    path = FIXTURES / "negative-yolo-identity.json"
    with pytest.raises(ValidationError):
        parse_document(path.read_text(), "yolo-dispatch", source_path=path.name)


def test_command_contracts_are_planned_structural_records_not_cli_claims():
    cases = json.loads((FIXTURES / "command-contract-cases.json").read_text())
    assert cases["commands"]
    for case in cases["commands"]:
        assert case["planned"] is True
        assert case["cli_available"] is False
        assert case["write_paths"] == [] or case["mode"] == "P"
    parsed = parse_document(
        (FIXTURES / "valid-schemas" / "command-contract.json").read_text(),
        "command-contract",
        source_path="command-contract.json",
    )
    assert parsed["cli_available"] is False


def test_lifecycle_identity_repair_and_handoff_fixtures_cover_contract_edges():
    lifecycle = json.loads((FIXTURES / "lifecycle-cases.json").read_text())
    assert lifecycle["execution_profiles"] == ["fast", "standard", "strict"]
    assert lifecycle["review_rounds"] == list(range(6))
    assert lifecycle["defaults"] == {"execution_profile": "fast", "final_review": True, "auto_complete": False}
    assert lifecycle["state_pair"] == {"execution_state": "SUCCEEDED", "acceptance_state": "ACCEPTED"}
    identity = json.loads((FIXTURES / "identity-cases.json").read_text())
    assert identity["same_model_allowed"] and identity["identities_distinct"]
    assert len({(x["process_id"], x["session_id"], x["dispatch_id"]) for x in identity["dispatches"]}) == 2
    repair = json.loads((FIXTURES / "repair-reindex-handoff.json").read_text())
    assert repair["repair_modes"] == ["--check", "--fill-plan", "--dry-run", "--apply"]
    assert repair["q_writes"] is False and repair["w_requires_apply"] is True


@pytest.mark.parametrize("fixture,code", [
    ("artifact-missing-brief", "MISSING_REQUIRED"),
    ("artifact-missing-todo", "MISSING_REQUIRED"),
    ("artifact-missing-log", "MISSING_REQUIRED"),
    ("artifact-missing-memory", "MISSING_REQUIRED"),
    ("artifact-duplicate-authority", "DUPLICATE_AUTHORITY"),
    ("artifact-reverse-write", "PROJECTION_REVERSE_WRITE"),
    ("artifact-index-drift", "INDEX_DRIFT"),
    ("artifact-old-legacy", "LEGACY_ARTIFACT"),
])
def test_artifact_tree_structural_findings_are_read_only(tmp_path, fixture, code):
    source = FIXTURES / fixture
    target = tmp_path / fixture
    shutil.copytree(source, target)
    before = _snapshot(target)
    report = inspect_artifact_tree(target)
    after = _snapshot(target)
    assert not report.valid
    assert code in report.codes
    assert before == after
    assert report.root == str(target)
    assert not (ROOT / ".phase1-inspector-write").exists()


def test_valid_artifact_tree_and_noop_scope(tmp_path):
    target = tmp_path / "artifact-valid"
    shutil.copytree(FIXTURES / "artifact-valid", target)
    before = _snapshot(target)
    report = inspect_artifact_tree(target)
    assert report.valid, report.findings
    assert report.contract_digest
    assert _snapshot(target) == before
    assert all((target / f).is_file() for f in report.files)


def test_brief_admission_rejects_unlisted_combinations_before_runtime_writes():
    base = json.loads((FIXTURES / "valid-schemas" / "step-brief.json").read_text())
    base["brief_role"] = {"unit_kind": "deliverable", "terminal": False}
    with pytest.raises(ValidationError, match="INVALID_BRIEF:EXECUTION_COMBINATION"):
        parse_document(json.dumps(base), "step-brief", format="json")


def test_brief_admission_reports_work_type_role_conflicts():
    base = json.loads((FIXTURES / "valid-schemas" / "step-brief.json").read_text())
    base["work_type"] = "unsupported"
    with pytest.raises((ValidationError, SchemaError), match="WORK_TYPE"):
        parse_document(json.dumps(base), "step-brief", format="json")


def test_invalid_brief_result_requires_reason_code_and_conflicting_paths():
    result = {
        "schema": "error-result", "version": "v1", "ok": False,
        "code": "INVALID_BRIEF", "error_code": "INVALID_BRIEF",
        "reason_code": "WORK_TYPE_BRIEF_ROLE_UNSUPPORTED",
        "conflicting_paths": ["$.work_type", "$.brief_role"],
        "message": "brief is incompatible", "details": {}, "artifact_refs": [],
        "evidence": [], "write_set": [], "mutation_applied": False,
        "readback": False, "exit_code": 70,
    }
    assert parse_document(json.dumps(result), "error-result", format="json")["reason_code"] == "WORK_TYPE_BRIEF_ROLE_UNSUPPORTED"
    result.pop("conflicting_paths")
    with pytest.raises(ValidationError, match="conflicting_paths"):
        parse_document(json.dumps(result), "error-result", format="json")
