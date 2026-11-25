"""Phase 2 validator leaf tests; Phase 1 fixtures remain read-only."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2 import (
    ValidationError,
    ValidationErrorCode,
    canonicalize,
    content_digest,
    validate_document,
    validate_policy,
    validate_typed_target,
)

FIXTURES = ROOT / "tests" / "fixtures" / "phase1" / "valid-schemas"
VALID = {
    "task": "task-contract.json",
    "step": "step-brief.json",
    "runtime": "runtime-state.json",
    "event": "runtime-event.json",
    "receipt": "receipt.json",
    "evidence": "evidence.json",
    "error": "error-result.json",
    "result": "error-result.json",
}


def test_valid_contracts_and_digest_are_deterministic():
    for schema, filename in VALID.items():
        value = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
        assert validate_document(schema, value)["version"] == "v1"
    value = {"nested": {"b": 2, "a": 1}, "items": [3, 1]}
    assert canonicalize(value) == '{"items":[3,1],"nested":{"a":1,"b":2}}'
    expected = hashlib.sha256(canonicalize(value).encode()).hexdigest()
    assert content_digest(value) == expected
    assert content_digest({"items": [3, 1], "nested": {"a": 1, "b": 2}}) == expected


def test_policy_defaults_and_allowed_values():
    assert validate_policy({}) == {
        "execution_profile": "fast",
        "review_rounds": 0,
        "final_review": True,
        "auto_complete": False,
    }
    assert validate_policy({"execution_profile": "strict", "review_rounds": 5})["final_review"] is True


@pytest.mark.parametrize(
    ("schema", "mutate", "code"),
    [
        ("task", lambda x: x.update(extra=True), ValidationErrorCode.UNKNOWN_FIELD),
        ("task", lambda x: x.update(epoch="0"), ValidationErrorCode.TYPE_ERROR),
        ("evidence", lambda x: x.update(path="../escape"), ValidationErrorCode.PATH_ERROR),
        ("task", lambda x: x.update(review_rounds=6), ValidationErrorCode.ROUND_ERROR),
        ("task", lambda x: x.update(execution_state="FAILED"), ValidationErrorCode.STATE_ERROR),
    ],
)

def test_contract_rejections_are_coded(schema, mutate, code):
    filename = VALID[schema]
    value = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
    mutate(value)
    with pytest.raises(ValidationError) as exc:
        validate_document(schema, value)
    assert exc.value.code == code.value


def test_duplicate_text_and_identity_rejections():
    with pytest.raises(ValidationError) as exc:
        validate_document("task", '{"schema":"task-contract","schema":"task-contract"}')
    assert exc.value.code == ValidationErrorCode.DUPLICATE_KEY.value
    dispatch = json.loads((FIXTURES.parent / "negative-yolo-identity.json").read_text())
    with pytest.raises(ValidationError) as exc:
        validate_document("dispatch", dispatch)
    assert exc.value.code == ValidationErrorCode.IDENTITY_ERROR.value or exc.value.code == ValidationErrorCode.INVALID_INPUT.value


def test_typed_target_authorization_fails_closed_without_side_effects():
    target = json.loads((FIXTURES / "typed-target.json").read_text())
    assert validate_typed_target(target)["target_type"] == "file"
    with pytest.raises(ValidationError) as exc:
        validate_typed_target(target, {})
    assert exc.value.code == ValidationErrorCode.TARGET_UNAUTHORIZED.value
    target["target_type"] = "external"
    with pytest.raises(ValidationError) as exc:
        validate_typed_target(target)
    assert exc.value.code == ValidationErrorCode.TARGET_UNAUTHORIZED.value
