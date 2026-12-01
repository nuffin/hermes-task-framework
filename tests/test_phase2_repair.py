from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.repair import (
    NOT_IMPLEMENTED,
    reindex,
    repair_apply,
    repair_check,
    repair_dry_run,
    repair_fill_plan,
)
from phase2.runtime import bootstrap_task


def make_contract():
    return {"schema": "task-contract", "version": "v1", "task_id": "repair-task", "title": "Repair", "description": "x", "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "steps": ["s1"]}


def step_entries():
    return [{"step_id": "s1", "title": "Execute repair step",
             "objective": "execute the repair step",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["repair contract"],
             "outputs": ["repair result"],
             "acceptance": ["repair result is readable"]}]


def snapshot(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


def test_check_plan_dry_run_and_query_are_read_only(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, make_contract(), steps=step_entries())
    before = snapshot(root)
    report = repair_check(root)
    plan = repair_fill_plan(root, report)
    assert report["valid"] is True
    assert plan["read_only"] is True
    assert repair_dry_run(root, plan, plan["plan_digest"])["mutation_applied"] is False
    query = reindex(root)
    assert query["mode"] == "Q" and query["mutation_applied"] is False
    assert snapshot(root) == before


def test_apply_and_w_mode_fail_closed_without_writes(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, make_contract(), steps=step_entries())
    before = snapshot(root)
    assert repair_apply(root)["code"] == NOT_IMPLEMENTED
    assert reindex(root, mode="W")["code"] == NOT_IMPLEMENTED
    assert snapshot(root) == before


def test_bad_plan_digest_is_noop(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, make_contract(), steps=step_entries())
    plan = repair_fill_plan(root)
    before = snapshot(root)
    result = repair_dry_run(root, plan, "bad")
    assert result["code"] == "DIGEST_MISMATCH" and result["mutation_applied"] is False
    assert snapshot(root) == before


def test_explicit_approved_apply_is_validated_but_not_implemented(tmp_path):
    root = tmp_path / "task"
    bootstrap_task(root, make_contract(), steps=step_entries())
    plan = repair_fill_plan(root)
    before = snapshot(root)
    result = repair_apply(root, plan=plan, plan_digest=plan["plan_digest"], approval={"approved": True, "plan_digest": plan["plan_digest"]})
    assert result["code"] == NOT_IMPLEMENTED
    assert result["mutation_applied"] is False
    assert result["readback"] is True
    assert snapshot(root) == before
