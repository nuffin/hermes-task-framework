"""Black-box preflight against canonical trees, including refused and damaged roots."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_child_create_integration import ACTOR, child_dir, contract, request
from phase2.mutation import MutationService
from phase3 import GuardedMutationService, invoke

FRAMEWORK = Path(__file__).resolve().parents[1] / "skills/task-framework"


def bootstrap(root, name):
    path = root / name
    MutationService(path, authorized_root=root).bootstrap(contract(name), actor=ACTOR)
    return path


def files(root):
    return {str(p.relative_to(root)): (p.lstat().st_mtime_ns, os.readlink(p) if p.is_symlink()
            else p.read_bytes() if p.is_file() else None) for p in root.rglob("*")}


def query(child, root, doc, **kw):
    before = files(root.parent)
    reply = invoke(GuardedMutationService(child, authorized_root=root), "reparent-check", request=doc, **kw)
    assert files(root.parent) == before
    assert not reply["mutation_applied"] and reply["write_set"] == []
    return reply


def document(op="child-adopt", name="item", target="target"):
    doc = dict(schema=op + "-request", version="v1", request_id="req-1", reason="filing",
               child_task_id=name, expected_child_epoch=0, expected_child_revision=1)
    if op != "child-adopt":
        doc.update(expected_source_parent_epoch=0, expected_source_parent_revision=2)
    if op != "child-promote":
        doc.update(target_parent_task_id=target, expected_target_parent_epoch=0,
                   expected_target_parent_revision=1)
    return doc


def attach(root, parent, name="item"):
    service = MutationService(parent, authorized_root=root)
    service.child_create(request(parent.name, name, 1), actor=ACTOR)
    return child_dir(parent)


@pytest.mark.parametrize("op", ["child-adopt", "child-move", "child-promote"])
@pytest.mark.parametrize("cross", [False, True])
def test_read_only_placement(tmp_path, op, cross):
    root = tmp_path / "tasks"
    target_root = tmp_path / "work" if cross else root
    root.mkdir()
    target_root.mkdir(exist_ok=True)
    target = bootstrap(target_root, "target")
    child = bootstrap(root, "item") if op == "child-adopt" else attach(root, bootstrap(root, "parent"))
    result = query(child, root, document(op), target_authorized_root=target_root)
    assert result["ok"] and result["mode"] == "Q" and result["readback"], result
    assert result["checks"] == {f"P{i}": "PASS" for i in range(1, 10)}
    assert result["source"] == child.relative_to(root).as_posix()
    destination = target_root / child.name if op == "child-promote" else target / "subtasks" / child.name
    assert result["destination"] == destination.relative_to(target_root).as_posix()
    assert result["target_authorized_root"] == str(target_root)
    assert result["descendant_count"] == 0 and result["root_indexes_stale"]
    assert len(result["trees"]) == (3 if op == "child-move" else 2)
    assert not destination.exists()
    expected = {"child-adopt": ["REPARENTED", "CHILD_ATTACHED"],
                "child-move": ["REPARENTED", "CHILD_DETACHED", "CHILD_ATTACHED"],
                "child-promote": ["REPARENTED", "CHILD_DETACHED"]}
    assert [event["event_type"] for event in result["event_preview"]] == expected[op]
    assert [event["task_id"] for event in result["event_preview"]] == [t["task_id"] for t in result["trees"]]
    for event, tree in zip(result["event_preview"], result["trees"]):
        assert event["epoch"] == tree["epoch"]
        assert event["revision_after"] == tree["revision"] + 1
        assert event["revision_before"] == tree["revision"]


@pytest.mark.parametrize("reverse", [False, True])
def test_relocate_keeps_top_level_and_requires_distinct_root(tmp_path, reverse):
    source, destination = tmp_path / "global", tmp_path / "work"
    if reverse:
        source, destination = destination, source
    source.mkdir()
    destination.mkdir()
    child = bootstrap(source, "item")
    doc = json.loads((FRAMEWORK.parents[1] / "tests/fixtures/phase1/valid-schemas/task-relocate-request.json").read_text())
    assert query(child, source, doc)["code"] == "REPARENT_PRECONDITION"
    result = query(child, source, doc, target_authorized_root=destination)
    assert result["ok"] and result["destination"] == child.name and result["target_depth"] == 0
    assert result["operation"] == "task-relocate" and len(result["trees"]) == 1
    assert [e["event_type"] for e in result["event_preview"]] == ["SUBTREE_RELOCATED"]
    forged = dict(doc, target_parent_task_id="forged")
    assert query(child, source, forged, target_authorized_root=destination)["code"] == "SCHEMA_INVALID"
    (destination / child.name).mkdir()
    assert query(child, source, doc, target_authorized_root=destination)["code"] == "CHILD_DESTINATION_CONFLICT"


def test_subtree_preflight_reports_count_before_confirmation(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    parent = bootstrap(root, "item")
    nested = attach(root, parent, "nested")
    bootstrap(root, "target")
    doc = dict(document(), expected_child_revision=2)
    missing = query(parent, root, doc)
    assert missing["code"] == "CONFIRMATION_REQUIRED" and missing["details"]["descendant_count"] == 1
    assert query(parent, root, dict(doc, subtree_confirmation=2))["code"] == "CONFIRMATION_STALE"
    doc["subtree_confirmation"] = 1
    ok = query(parent, root, doc)
    assert ok["ok"] and ok["descendant_count"] == 1 and len(ok["trees"]) == 3
    assert ok["event_preview"][-1]["event_type"] == "SUBTREE_RELOCATED"
    assert ok["event_preview"][-1]["task_id"] == "nested"
    assert query(parent, root, dict(doc, target_parent_task_id="nested"))["code"] == "REPARENT_CYCLE"
    (nested / ".reparent-journal.json").write_text("{}")
    assert query(parent, root, doc)["code"] == "BLOCKED"


@pytest.mark.parametrize("change,code", [({"expected_child_revision": 0}, "CAS_CONFLICT"),
    ({"expected_target_parent_revision": 0}, "CAS_CONFLICT"), ({"expected_child_epoch": 2}, "EPOCH_CONFLICT"),
    ({"target_parent_task_id": "item"}, "REPARENT_CYCLE"), ({"child_task_id": "other"}, "REPARENT_PRECONDITION"),
    ({"path": "../task"}, "SCHEMA_INVALID")])
def test_refusals_are_zero_write(tmp_path, change, code):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    bootstrap(root, "target")
    result = query(child, root, {**document(), **change})
    assert result["code"] == code, result


def test_explicit_root_does_not_authorize_external_parent(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    outside = bootstrap(tmp_path, "target")
    assert query(child, root, document(), target_parent=outside)["code"] == "TARGET_NOT_AUTHORIZED"
    alias = root / "alias"
    alias.symlink_to(outside)
    assert query(child, root, document(), target_parent=alias)["code"] == "TARGET_NOT_AUTHORIZED"
    parent = bootstrap(root, "target")
    (parent / "subtasks" / child.name).mkdir(parents=True)
    assert query(child, root, document())["code"] == "CHILD_DESTINATION_CONFLICT"


def test_cli_duplicate_keys_and_invalid_projection_never_write(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    bootstrap(root, "target")
    path = tmp_path / "request.json"
    cmd = [sys.executable, "-m", "phase3.cli", "--root", str(child), "--authorized-root", str(root),
           "reparent-check", str(path)]
    for code in ("OK", "SCHEMA_INVALID", "BLOCKED"):
        raw = json.dumps(document())
        if code == "SCHEMA_INVALID":
            raw = '{"child_task_id":"forged",' + raw[1:]
        if code == "BLOCKED":
            (child / "INDEX").write_text("broken")
        path.write_text(raw)
        before = files(tmp_path)
        result = subprocess.run(cmd, cwd=FRAMEWORK, capture_output=True, text=True, timeout=15)
        assert (result.returncode == 0) == (code == "OK"), result.stderr
        assert json.loads(result.stdout)["code"] == code
        assert files(tmp_path) == before


def test_closed_target_is_not_reopened_by_preflight(tmp_path):
    from test_e_core_cli_contracts import actor, complete_to_ordinary_review, contract as target_doc, step_entries

    root = tmp_path / "tasks"
    root.mkdir()
    item = bootstrap(root, "item")
    target = GuardedMutationService(root / "target", authorized_root=root)
    target.bootstrap(target_doc(), steps=step_entries(), actor=actor("bootstrap"))
    values = complete_to_ordinary_review(target)
    target.final_review("ACCEPTED", actor=actor("final"), final_artifact_path="runtime/evidence/final.txt",
                        final_artifact_digest=values["digest"], final_artifact_readback_digest=values["digest"],
                        scope=["step-1"], review_receipt_id=values["receipt"]["receipt_id"],
                        reviewer_identity=actor("final"), result_id="final")
    before = target.core.readback()["state"]
    assert (before["execution_state"], before["acceptance_state"]) == ("SUCCEEDED", "ACCEPTED")
    doc = dict(document(target="cli-task"), expected_target_parent_revision=before["revision"])
    result = query(item, root, doc)
    assert result["ok"]
    assert result["event_preview"][-1]["event_type"] == "CHILD_ATTACHED"
    assert result["event_preview"][-1]["execution_state"] == "SUCCEEDED"
    assert result["event_preview"][-1]["acceptance_state"] == "ACCEPTED"
    assert target.core.readback()["state"] == before


def test_in_place_adoption_and_identity_collision(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    item = bootstrap(root, "item")
    target = bootstrap(root, "target")
    location = target / "subtasks" / item.name
    location.parent.mkdir(exist_ok=True)
    item.rename(location)
    result = query(location, root, document())
    assert result["ok"] and result["already_in_place"] and result["transport"] == "in-place"
    another = bootstrap(root, "item")
    alias = target / "subtasks" / "another-name"
    location.rename(alias)
    assert query(another, root, document())["code"] == "CHILD_DESTINATION_CONFLICT"


@pytest.mark.parametrize("op", ["child-move", "child-promote"])
def test_prepositioned_leaf_requires_old_edge_and_absent_old_location(tmp_path, op):
    from phase2.runtime import PathSecurityError, readback_child_binding, readback_runtime
    root = tmp_path / "tasks"
    root.mkdir()
    old = bootstrap(root, "old")
    target = bootstrap(root, "target")
    original = attach(root, old)
    current = (target / "subtasks" if op == "child-move" else root) / original.name
    current.parent.mkdir(exist_ok=True)
    original.rename(current)
    event = readback_runtime(old)["events"][-1]
    with pytest.raises(PathSecurityError):
        readback_child_binding(old, current, event, authorized_root=root)
    report = query(current, root, document(op))
    assert report["ok"] and report["transport"] == "in-place", report
    assert report["previous_location"] == original.relative_to(root).as_posix()
    original.mkdir()
    assert query(current, root, document(op))["code"] == "CHILD_DESTINATION_CONFLICT"


def test_different_mount_preview_performs_no_transfer(tmp_path):
    # Only inspect the target device. No files or locks may be created there.
    other = Path("/dev/shm")
    if not other.is_dir() or other.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("requires a separate Linux mount")
    root = tmp_path / "tasks"
    root.mkdir()
    child = attach(root, bootstrap(root, "source"))
    destination = other / child.name
    assert not os.path.lexists(destination)
    result = query(child, root, document("child-promote"), target_authorized_root=other)
    assert result["transport"] == "copy-verify-publish" and not os.path.lexists(destination)


def test_required_targets_do_not_grant_generic_write_authority(tmp_path):
    from phase2.validator import ValidationError, validate_typed_target
    from phase3.registry import validate_phase3_target
    root = tmp_path / "tasks"
    root.mkdir()
    child = attach(root, bootstrap(root, "source"))
    target = bootstrap(root, "target")
    result = query(child, root, document("child-move"))
    assert {x["path"] for x in result["required_targets"]} == {
        str(child), str(child.parent.parent), str(target), str(target / "subtasks" / child.name)}
    for typed in result["required_targets"]:
        assert (typed["target_type"], typed["operation"], typed["capability"], typed["scope"]) == (
            "directory", "reparent", "task.write", "task-subtasks")
        for validate in (validate_typed_target, validate_phase3_target):
            with pytest.raises(ValidationError):
                validate(typed)


def test_cross_mount_external_hardlink_is_reported_not_split(tmp_path):
    other = Path("/dev/shm")
    if not other.is_dir() or other.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("requires a separate Linux mount")
    root = tmp_path / "tasks"
    root.mkdir()
    child = attach(root, bootstrap(root, "source"))
    outside = tmp_path / "alias"
    os.link(child / "TASK.md", outside)
    doc = document("child-promote")
    result = query(child, root, doc, target_authorized_root=other)
    assert result["code"] == "BLOCKED"
    assert result["details"]["hardlinks"] == [{"paths": ["TASK.md"], "external_count": 1}]
    assert query(child, root, doc)["ok"]
    assert os.path.samefile(child / "TASK.md", outside)


def test_bad_source_is_structured_cli_failure(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    path = tmp_path / "request.json"
    path.write_text(json.dumps(document()))
    alias = root / "alias"
    alias.symlink_to(child)
    before = files(tmp_path)
    result = subprocess.run([sys.executable, "-m", "phase3.cli", "--root", str(alias),
                             "--authorized-root", str(root), "reparent-check", str(path)],
                            cwd=FRAMEWORK, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert json.loads(result.stdout)["code"] == "TARGET_NOT_AUTHORIZED"
    assert before == files(tmp_path)


def test_misdirected_link_cannot_be_silently_retargeted(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    bootstrap(root, "target")
    (root / "shared").write_text("read only")
    (child / "link").symlink_to("../shared")
    result = query(child, root, document())
    assert result["code"] == "BLOCKED"
    assert result["details"]["links"][0]["action"] == "rewrite"


def test_noncanonical_or_unsafe_descendants_refuse(tmp_path):
    root = tmp_path / "tasks"
    root.mkdir()
    child = bootstrap(root, "item")
    bootstrap(root, "target")
    folder = child / "subtasks"
    folder.mkdir(exist_ok=True)
    (folder / "legacy").mkdir()
    assert query(child, root, document())["code"] == "LEGACY_ONLY"
    (folder / "legacy").rmdir()
    (folder / "linked").symlink_to(root)
    assert query(child, root, document())["code"] == "TARGET_NOT_AUTHORIZED"


@pytest.mark.parametrize("case", ["reparent-check", "child-adopt", "child-move", "child-promote",
                                  "task-relocate", "target", "ancestor", "late"])
def test_placement_source_drift(tmp_path, case, monkeypatch):
    import test_scan_scope_and_source_rebaseline as sb
    from phase2 import placement
    root, dst = tmp_path / "tasks", tmp_path / "other"
    root.mkdir()
    dst.mkdir()
    command = "child-adopt" if case in ("target", "ancestor", "late") else case
    op = "child-adopt" if command == "reparent-check" else command
    kw = {} if command == "reparent-check" else {"actor": sb.actor("placement-review")}
    doc = document(op)
    if op == "task-relocate":
        doc = json.loads((FRAMEWORK.parents[1] / "tests/fixtures/phase1/valid-schemas/task-relocate-request.json").read_text())
        kw["target_authorized_root"] = dst
    if op in ("child-move", "child-promote"):
        parent = bootstrap(root, "parent")
        req = request("parent", "item", 1)
        req.update(child_contract=sb.contract("item"), child_step_briefs=sb.steps())
        MutationService(parent, authorized_root=root).child_create(req, actor=ACTOR)
        child = child_dir(parent)
    else:
        child = root / "item"
        MutationService(child, authorized_root=root).bootstrap(sb.contract("item"), steps=sb.steps(), actor=ACTOR)
    changed = child
    if case in ("target", "ancestor"):
        changed = root / ("holder" if case == "ancestor" else "target")
        MutationService(changed, authorized_root=root).bootstrap(sb.contract(changed.name), steps=sb.steps(), actor=ACTOR)
        if case == "ancestor":
            attach(root, changed, "target")
    elif op in ("child-adopt", "child-move"):
        bootstrap(root, "target")
    service = GuardedMutationService(child, authorized_root=root)
    assert query(child, root, doc, **{k: v for k, v in kw.items() if k != "actor"})["ok"]
    rel = "runtime/steps/step-1/BRIEF.yaml"
    old = json.loads((changed / "runtime/state/source-manifest.json").read_text())["sources"][rel]
    before = {}
    def inject():
        sb.drift_brief(changed)
        before.update(files(tmp_path))
    if case == "late":
        original = placement._prepare
        def late(*args):
            inject()
            return original(*args)
        monkeypatch.setattr(placement, "_prepare", late)
    else:
        inject()
    result = invoke(service, command, request=doc, **kw)
    assert before and files(tmp_path) == before
    assert result["code"] == "BLOCKED" and result["mutation_applied"] is False and result["write_set"] == []
    d = result["details"]
    assert d.get("reason") == "SOURCE_DRIFT" and d["drift_root"] == str(changed), result
    assert d["checks"]["P2"] == "FAIL" and d["operation"] == op and d["preflight_command"] == "reparent-check"
    assert d["command"] == d["next_command"] == "source-rebaseline" and "source-rebaseline" in d["hint"]
    entry, = d["source_drift"]
    assert entry["path"] == rel and entry["recorded_digest"] == old
    assert old != entry["current_digest"] == sb.content_digest((changed / rel).read_bytes())
