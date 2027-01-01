"""Exit-code contract of the Phase 3 CLI (audit tfa1: TF-G5 and TF-G13).

TF-G5: ``repair-check`` wrote ``exit_code: 1`` and ``valid: false`` into its
report, but the process exited 0, so every ``repair-check && <writer>`` guard
took an unrecoverable task for a healthy one.  ``result_exit`` now passes the
report's own ``exit_code`` through when the report carries no ``code``.

TF-G13: ``CAS_CONFLICT`` was classified with the internal errors (exit 70); a
stale expected epoch / revision / root is an invalid request against the
current state, like ``EPOCH_CONFLICT`` and ``REPLAY_CONFLICT`` (exit 2).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

from phase2.contracts import EXIT_DOMAIN, EXIT_INTERNAL, EXIT_INVALID_REQUEST, EXIT_SUCCESS, exit_code_for, result_exit
from phase3 import COMMANDS, command_contract, cli
from phase3.service import Phase3Error, error_result
from test_child_create_resume import interrupted_scene

CLI = ROOT / "skills" / "task-framework" / "scripts" / "cli.py"
VOLATILE = ("tmp", "cache")


def contract(task_id: str) -> dict:
    return {"schema": "task-contract", "version": "v1", "task_id": task_id, "title": task_id,
            "description": "exit codes", "execution_state": "PENDING", "acceptance_state": "PENDING",
            "epoch": 0, "auto_complete": False, "execution_profile": "fast", "review_rounds": 0,
            "final_review": False, "steps": [],
            "metadata": {"risk": "low", "allow_final_review_skip": True}}


def tree_bytes(root: Path) -> dict:
    """Every byte of the task tree outside the volatile ``tmp/`` and ``cache/`` directories."""
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and not any(part in VOLATILE for part in path.relative_to(root).parts)}


def process(root: Path, authorized: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CLI), "--root", str(root), "--authorized-root", str(authorized), *args],
                          capture_output=True, text=True, check=False,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


def shell_status(root: Path, authorized: Path, *args: str) -> str:
    """``cli.py ... <verb> > /dev/null; echo rc=$?`` run by bash: the status a guard would see."""
    prefix = " ".join(shlex.quote(part) for part in (sys.executable, str(CLI), "--root", str(root), "--authorized-root", str(authorized), *args))
    completed = subprocess.run(["bash", "-c", prefix + " > /dev/null; echo rc=$?"], capture_output=True, text=True, check=False)
    return completed.stdout.strip()


def shell_guard(root: Path, authorized: Path, *args: str) -> str:
    """``cli.py ... <verb> > /dev/null && echo GUARD-PASSED`` run by bash."""
    prefix = " ".join(shlex.quote(part) for part in (sys.executable, str(CLI), "--root", str(root), "--authorized-root", str(authorized), *args))
    completed = subprocess.run(["bash", "-c", prefix + " > /dev/null && echo GUARD-PASSED"], capture_output=True, text=True, check=False)
    return completed.stdout


def bootstrapped(tmp_path: Path, task_id: str = "exit-code") -> tuple[Path, Path]:
    root = tmp_path / task_id
    contract_path = tmp_path / f"{task_id}.json"
    contract_path.write_text(json.dumps(contract(task_id)), encoding="utf-8")
    first = process(root, tmp_path, "bootstrap", str(contract_path), "--repository-policy", "create-authorized")
    assert first.returncode == 0, first.stdout + first.stderr
    return root, contract_path


# --- 1. TF-G5: repair-check process exit code -----------------------------------

def test_repair_check_exits_nonzero_on_a_needs_recovery_tree(tmp_path):
    root, _, _ = interrupted_scene(tmp_path)

    completed = process(root, tmp_path, "repair-check")
    report = json.loads(completed.stdout)

    assert report["valid"] is False
    assert report["exit_code"] == 1
    assert any(item["code"] == "CHILD_JOURNAL_PRESENT" for item in report["findings_detail"])
    assert completed.returncode == 1


def test_repair_check_shell_status_and_guard_fail_closed_on_a_needs_recovery_tree(tmp_path):
    root, _, _ = interrupted_scene(tmp_path)

    assert shell_status(root, tmp_path, "repair-check") == "rc=1"
    assert "GUARD-PASSED" not in shell_guard(root, tmp_path, "repair-check")


def test_repair_check_exits_zero_on_a_healthy_tree_and_its_guard_passes(tmp_path):
    root, _ = bootstrapped(tmp_path)

    completed = process(root, tmp_path, "repair-check")
    report = json.loads(completed.stdout)

    assert report["valid"] is True
    assert report["exit_code"] == 0
    assert completed.returncode == 0
    assert shell_status(root, tmp_path, "repair-check") == "rc=0"
    assert shell_guard(root, tmp_path, "repair-check") == "GUARD-PASSED\n"


def test_repair_check_exits_nonzero_for_a_missing_root(tmp_path):
    completed = process(tmp_path / "missing", tmp_path, "repair-check")
    report = json.loads(completed.stdout)

    assert report["valid"] is False
    assert report["findings_detail"][0]["code"] == "INSPECT_BLOCKED"
    assert completed.returncode == 1


def test_repair_check_exits_nonzero_under_a_crafted_child_committed_journal(tmp_path):
    """The audit's crafted dead-end journal (phase ``child_committed``) is reported, and the report is a non-zero exit."""
    root, _ = bootstrapped(tmp_path)
    (root / ".child-create-journal.json").write_text(json.dumps({
        "schema": "child-create-journal", "version": "v1", "operation": "child-create", "phase": "child_committed",
        "parent_root": str(root), "child_root": str(root / "subtasks" / "x"), "parent_task_id": "exit-code",
        "child_task_id": "exit-code-child", "request_digest": "x", "parent_link_id": "l",
        "expected_parent_epoch": 0, "expected_parent_revision": 1}), encoding="utf-8")

    completed = process(root, tmp_path, "repair-check")
    report = json.loads(completed.stdout)

    assert report["valid"] is False
    assert any(item["code"] == "CHILD_JOURNAL_PRESENT" for item in report["findings_detail"])
    assert completed.returncode == 1


def test_in_process_repair_check_exit_follows_the_report(tmp_path):
    root, _ = bootstrapped(tmp_path)
    assert cli.main(["--root", str(root), "--authorized-root", str(tmp_path), "repair-check"]) == 0
    (root / "stray.md").write_text("stale INDEX\n", encoding="utf-8")
    assert cli.main(["--root", str(root), "--authorized-root", str(tmp_path), "repair-check"]) == 1


def test_result_exit_passes_through_the_exit_code_of_a_report_without_a_code():
    """A Q report (no ``ok``, no ``code``) is successful only while its own ``exit_code`` is 0."""
    assert result_exit({"valid": True, "exit_code": 0, "mutation_applied": False, "readback": True}) == EXIT_SUCCESS
    assert result_exit({"valid": False, "exit_code": 1, "mutation_applied": False, "readback": True}) == 1
    assert result_exit({"valid": False, "exit_code": 0}) == EXIT_SUCCESS  # the report decides, not the valid flag
    assert result_exit({"findings": []}) == EXIT_SUCCESS  # no exit_code at all: a plain query payload


def test_result_exit_keeps_every_other_contract():
    assert result_exit({"ok": True, "exit_code": 1}) == EXIT_SUCCESS  # ok wins over a stray exit_code
    assert result_exit({"error_code": None, "mutation_applied": True}) == EXIT_SUCCESS
    assert result_exit(error_result("BLOCKED", "x")) == EXIT_DOMAIN
    assert result_exit(error_result("REPLAY_IDEMPOTENT", "x")) == EXIT_SUCCESS
    assert result_exit(error_result("CAS_CONFLICT", "x", exit_code=1)) == EXIT_INVALID_REQUEST
    assert result_exit(error_result("INTERNAL_ERROR", "x")) == EXIT_INTERNAL
    assert result_exit(error_result("LEGACY_ONLY", "x")) == 69


# --- 2. TF-G13: CAS_CONFLICT exit code -------------------------------------------

def test_cas_conflict_is_an_invalid_request_not_an_internal_error():
    assert exit_code_for("CAS_CONFLICT") == EXIT_INVALID_REQUEST
    assert exit_code_for("CAS_CONFLICT") == exit_code_for("EPOCH_CONFLICT") == exit_code_for("REPLAY_CONFLICT")
    assert exit_code_for("CAS_CONFLICT") != EXIT_INTERNAL
    assert Phase3Error("CAS_CONFLICT", "task root is not empty").exit_code == EXIT_INVALID_REQUEST
    # A caller-supplied exit code never overrides the class.
    assert Phase3Error("CAS_CONFLICT", "x", exit_code=1).exit_code == EXIT_INVALID_REQUEST
    assert error_result("CAS_CONFLICT", "x", exit_code=1)["exit_code"] == EXIT_INVALID_REQUEST
    # The internal class keeps its own members.
    assert exit_code_for("RECOVERY") == exit_code_for("INTERNAL_ERROR") == EXIT_INTERNAL


def test_cli_bootstrap_twice_exits_2_with_cas_conflict_and_writes_nothing(tmp_path):
    root, contract_path = bootstrapped(tmp_path)
    before = tree_bytes(root)

    completed = process(root, tmp_path, "bootstrap", str(contract_path), "--repository-policy", "create-authorized")
    result = json.loads(completed.stdout)

    assert completed.returncode == 2
    assert result["code"] == "CAS_CONFLICT"
    assert result["message"] == "task root is not empty"
    assert result["exit_code"] == 2
    assert result["mutation_applied"] is False
    assert tree_bytes(root) == before


def test_cli_bootstrap_twice_is_2_at_the_shell_level(tmp_path):
    root, contract_path = bootstrapped(tmp_path)
    assert shell_status(root, tmp_path, "bootstrap", str(contract_path), "--repository-policy", "create-authorized") == "rc=2"


def test_registry_exit_code_contract_is_unchanged():
    codes = command_contract("bootstrap")["exit_codes"]
    assert codes == {"success": 0, "domain": 13, "blocked": 13, "error": 70,
                     "invalid_request": 2, "internal": 70, "not_implemented": 69}
    assert "CAS_CONFLICT" in COMMANDS["bootstrap"].errors
