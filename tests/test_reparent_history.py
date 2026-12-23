"""D2.2: history derived from verified trees; no standalone event publication."""
from copy import deepcopy
import json

import pytest

from test_reparent_check import ACTOR, attach, bootstrap, document, files, query
from test_reparent_binding import FIELDS
from phase2.mutation import MutationRejected, MutationService, _event
from phase2.reparent import _locked_binding
from phase2.runtime import (EventStore, MalformedEventError, RuntimeIntegrityError,
                            readback_runtime, reduce_events)
from phase2.validator import validate_document


def binding(contract):
    return {key: contract[key] for key in FIELDS if key in contract}


@pytest.mark.parametrize("operation", ["child-adopt", "child-move", "child-promote"])
@pytest.mark.parametrize("cross", [False, True])
def test_locked_event_keeps_exact_history(tmp_path, operation, cross):
    src = tmp_path / "src"
    dst = tmp_path / "dst" if cross else src
    src.mkdir()
    dst.mkdir(exist_ok=True)
    bootstrap(dst, "target")
    child = bootstrap(src, "item") if operation == "child-adopt" else attach(src, bootstrap(src, "old"))
    before = files(tmp_path)
    snapshot = readback_runtime(child)
    req = document(operation)
    args = dict(target_authorized_root=dst)
    report = query(child, src, req, **args)
    preview = report["event_preview"][0]
    assert "event" not in report and "payload" not in preview
    assert preview["old_binding"] == binding(snapshot["contract"])
    assert preview["new_binding"] == report["binding_preview"]
    preview["old_binding"]["depth"] = 99
    with _locked_binding(child, src, req, actor=ACTOR, **args) as prepared:
        event = prepared["event"]
        payload = event["payload"]
        assert event["event_type"] == "REPARENTED"
        assert event["task_id"] == "item" and event["epoch"] == snapshot["state"]["epoch"]
        assert payload["operation"] == operation and payload["request_id"] == req["request_id"]
        assert payload["reason"] == req["reason"]
        assert payload["old_binding"] == binding(snapshot["contract"])
        assert payload["new_binding"] == binding(prepared["contract"])
        assert bool(payload["old_binding"]) == (operation != "child-adopt")
        assert bool(payload["new_binding"]) == (operation != "child-promote")
        assert payload["from"]["root_relpath"] == child.relative_to(src).as_posix()
        assert payload["to"]["root_relpath"] == report["destination"]
        for side, point in (("old", "from"), ("new", "to")):
            edge = payload[side + "_binding"]
            assert payload[point]["parent_task_id"] == edge.get("parent_task_id")
            assert payload[side + "_parent_link_id"] == edge.get("parent_link_id")
        original = deepcopy(event)
        prepared["contract"]["parent_revision"] = 994
        prepared["report"]["event_preview"][0]["new_binding"]["depth"] = 5
        assert event == original
    decoded = validate_document("runtime-event", json.dumps(event))
    assert reduce_events([*snapshot["events"], decoded]) == dict(snapshot["state"], revision=2)
    with pytest.raises(RuntimeIntegrityError, match="transaction"):
        EventStore(child).append(event)
    with pytest.raises(MutationRejected):
        MutationService(child, authorized_root=src).transition("REPARENTED", payload, actor=ACTOR)
    assert files(tmp_path) == before


def test_already_in_place_retains_logical_origin(tmp_path):
    parent = bootstrap(tmp_path, "target")
    child = attach(tmp_path, bootstrap(tmp_path, "old"))
    current = parent / "subtasks" / child.name
    current.parent.mkdir(exist_ok=True)
    child.rename(current)
    before = files(tmp_path)
    with _locked_binding(current, tmp_path, document("child-move"), actor=ACTOR) as prepared:
        payload = prepared["event"]["payload"]
        assert payload["from"]["root_relpath"] == child.relative_to(tmp_path).as_posix()
        assert payload["to"]["root_relpath"] == current.relative_to(tmp_path).as_posix()
    assert files(tmp_path) == before


def test_subtree_manifest_and_root_only_distinction(tmp_path):
    src = tmp_path / "source"
    dst = tmp_path / "target"
    src.mkdir()
    dst.mkdir()
    child = bootstrap(src, "item")
    nested = attach(src, child, "nested")
    bootstrap(dst, "target")
    req = dict(document(), expected_child_revision=2, subtree_confirmation=1)
    with _locked_binding(child, src, req, actor=ACTOR, target_authorized_root=dst) as prepared:
        payload = prepared["event"]["payload"]
        assert payload["subtree"] == {"count": 1, "descendants": [{"task_id": "nested",
            "old_root_relpath": nested.relative_to(src).as_posix(),
            "new_root_relpath": "target/subtasks/" + nested.relative_to(src).as_posix()}]}
        broken = deepcopy(prepared["event"])
        broken["payload"]["subtree"]["descendants"][0]["new_root_relpath"] = "other/subtasks/invalid"
        with pytest.raises(ValueError):
            validate_document("runtime-event", broken)
    req = {k: v for k, v in req.items() if "parent" not in k}
    req["schema"] = "task-relocate-request"
    with _locked_binding(child, src, req, actor=ACTOR, target_authorized_root=dst) as prepared:
        assert "event" not in prepared
        assert prepared["report"]["event_preview"][0]["event_type"] == "SUBTREE_RELOCATED"


def test_readback_refuses_partial_install_and_keeps_original_prefix(tmp_path):
    child = bootstrap(tmp_path, "item")
    bootstrap(tmp_path, "target")
    log = child / "runtime/state/events.jsonl"
    prefix = log.read_bytes()
    with _locked_binding(child, tmp_path, document(), actor=ACTOR) as prepared:
        event = prepared["event"]
    assert log.read_bytes() == prefix
    # Fault injection in a temporary fixture only: an event without its contract.
    with log.open("ab") as out:
        out.write((json.dumps(event) + "\n").encode())
    assert log.read_bytes().startswith(prefix)
    assert EventStore(child).read_events()[-1] == event
    broken = files(tmp_path)
    with pytest.raises(RuntimeIntegrityError, match="contract binding"):
        readback_runtime(child, allow_stale_index=True)
    assert files(tmp_path) == broken


def test_nonzero_initial_epoch_and_invalid_actor(tmp_path):
    from test_child_create_integration import contract
    child = tmp_path / "item"
    MutationService(child, authorized_root=tmp_path).bootstrap(dict(contract("item"), epoch=4), actor=ACTOR)
    bootstrap(tmp_path, "target")
    before = files(tmp_path)
    req = dict(document(), expected_child_epoch=4)
    with pytest.raises(MutationRejected) as rejected:
        with _locked_binding(child, tmp_path, req, actor={}):
            pytest.fail("missing identity accepted")
    assert rejected.value.code == "IDENTITY_MISMATCH"
    with _locked_binding(child, tmp_path, req, actor=ACTOR) as prepared:
        assert prepared["event"]["epoch"] == 4
    assert files(tmp_path) == before


def test_tampering_and_discontinuous_history_are_rejected(tmp_path):
    child = attach(tmp_path, bootstrap(tmp_path, "original"))
    bootstrap(tmp_path, "target")
    with _locked_binding(child, tmp_path, document("child-move"), actor=ACTOR) as prepared:
        event = prepared["event"]
    events = readback_runtime(child)["events"]
    for side in ["old_binding", "new_binding"]:
        for key in FIELDS:
            bad = deepcopy(event)
            del bad["payload"][side][key]
            with pytest.raises(ValueError):
                validate_document("runtime-event", bad)
        for key, invalid in [("depth", True), ("unexpected", 1), ("parent_epoch", -1),
                             ("parent_root_relpath", "../parent"), ("parent_revision", 1.5)]:
            bad = deepcopy(event)
            bad["payload"][side][key] = invalid
            with pytest.raises(ValueError):
                validate_document("runtime-event", bad)
    for key, invalid in [("operation", "child-promote"), ("old_binding", None), ("new_binding", {}),
                         ("old_parent_link_id", "unrelated"), ("blockers", ["injected"]),
                         ("from", event["payload"]["to"]), ("request_id", "different")]:
        bad = deepcopy(event)
        bad["payload"][key] = invalid
        with pytest.raises(ValueError):
            validate_document("runtime-event", bad)
    for key in ("actor", "identity", "source_digest"):
        bad = deepcopy(event)
        del bad[key]
        with pytest.raises((ValueError, MalformedEventError)):
            reduce_events([*events, bad])
    bad = deepcopy(event)
    bad["payload"]["old_binding"]["parent_revision"] += 1
    with pytest.raises(MalformedEventError, match="source_digest"):
        reduce_events([*events, bad])
    # Recomputing a valid digest must not disguise a broken predecessor.
    forged = _event("item", 0, "REPARENTED", bad["payload"], ACTOR)
    with pytest.raises(RuntimeIntegrityError, match="binding"):
        reduce_events([*events, forged])
    second = deepcopy(event["payload"])
    second.update(operation="child-promote", request_id="req-2", new_binding={},
                  new_parent_link_id=None, to={"parent_task_id": None, "root_relpath": child.name})
    with pytest.raises(RuntimeIntegrityError, match="binding"):
        reduce_events([*events, event, _event("item", 0, "REPARENTED", second, ACTOR)])
    second.update(old_binding=event["payload"]["new_binding"], old_parent_link_id=event["payload"]["new_parent_link_id"])
    second["from"] = event["payload"]["to"]
    promoted = _event("item", 0, "REPARENTED", second, ACTOR)
    assert reduce_events([*events, event, promoted])["revision"] == 3
    # A promotion clears the predecessor; a stale move cannot resurrect it.
    stale = _event("item", 0, "REPARENTED", dict(second, request_id="req-3"), ACTOR)
    with pytest.raises(RuntimeIntegrityError, match="binding"):
        reduce_events([*events, event, promoted, stale])
