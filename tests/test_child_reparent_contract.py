"""Request validation is independent of placement hints and root authorization."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills/task-framework"))
from phase2.validator import ValidationError, validate_document


@pytest.fixture(params=("child-adopt", "child-move", "child-promote"))
def operation(request):
    return request.param


@pytest.fixture
def document(operation):
    path = ROOT / "tests/fixtures/phase1/valid-schemas" / f"{operation}-request.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_required_fields_and_aliases(operation, document):
    assert validate_document(operation, document) == document
    assert validate_document(document["schema"], document) == document
    for field in document:
        with pytest.raises(ValidationError):
            validate_document(operation, {k: v for k, v in document.items() if k != field})
    assert validate_document(operation, dict(document, subtree_confirmation=3))["subtree_confirmation"] == 3


def test_request_cannot_supply_locations_or_bindings(operation, document):
    extra = {"path": "/task", "destination": "../task", "authorized_root": "/",
             "source_parent_task_id": "parent", "parent_link_id": "link", "depth": 1,
             "parent_root_relpath": "abc", "subtree": [], "actor": {}}
    if operation == "child-promote":
        extra.update(target_parent_task_id="target", expected_target_parent_revision=1, expected_target_parent_epoch=1)
    if operation == "child-adopt":
        extra.update(expected_source_parent_revision=1, expected_source_parent_epoch=1)
    for key, value in extra.items():
        with pytest.raises(ValidationError):
            validate_document(operation, {**document, key: value})


def test_invalid_values(operation, document):
    for key, value in dict(document, subtree_confirmation=1).items():
        if isinstance(value, int):
            invalid = (True, -1, 1.25, "3", None)
        elif key == "reason":
            invalid = ("  ", None)
        elif key.endswith("_id"):
            invalid = (" ", "..", "/outside", "a/b", "a\\b", "a\x00b")
        else:
            invalid = ("wrong",)
        for bad in invalid:
            with pytest.raises(ValidationError):
                validate_document(operation, {**document, key: bad})
