"""tests for scripts/tf-recover-task.py: the guarded recovery driver (dry run / apply / closed refusals)."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.mutation import MutationService
from phase2.repair import repair_check
from phase3.identity import _allowlisted_script
from phase3.service import GuardedMutationService, Phase3Error

DRIVER = ROOT / "skills" / "task-framework" / "scripts" / "tf-recover-task.py"
MARKER = "needs_recovery.json"
JOURNAL = ".mutation-journal.json"
HISTORY = ".mutation-recovery-history.jsonl"


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract(task_id: str = "recover-task") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Recover task", "description": "driver test", "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0, "steps": ["step-1"],
    }


def steps() -> list[dict]:
    return [{"step_id": "step-1", "title": "step", "objective": "execute step",
             "execution_mode": "FLAT", "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1", "inputs": ["input"], "outputs": ["output"],
             "acceptance": ["output is readable"]}]


def make_task(root: Path, bootstrap_actor: dict | None = None) -> GuardedMutationService:
    MutationService(root).bootstrap(contract(), steps=steps(), actor=bootstrap_actor or actor("bootstrap"))
    return GuardedMutationService(root)


def seed_recovery(root: Path) -> None:
    """Stale INDEX plus both markers: the repairable state the classifier routes to repair-apply."""
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
    (root / MARKER).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": True, "error": "seeded-marker-fact"}) + "\n", encoding="utf-8")
    (root / JOURNAL).write_text(json.dumps({"schema": "mutation-journal", "version": "v1", "phase": "needs_recovery", "root": str(root)}) + "\n", encoding="utf-8")


def seed_index_drift(root: Path) -> None:
    """Stale INDEX only, no markers: findings non-empty while nothing trips a replay."""
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")


def tree(root: Path) -> dict:
    """Every file below root (and links, as links) with its bytes: the dry run must not change one of them."""
    values = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            values[str(path.relative_to(root))] = ("link", os.readlink(path))
        elif path.is_file():
            values[str(path.relative_to(root))] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
    return values


def receipts(root: Path) -> dict:
    return {path.name: path.read_bytes() for path in sorted((root / "runtime" / "receipts").glob("*.json"))}


def quiet_tree(root: Path, *, age_s: float = 120.0) -> None:
    """Backdate every regular file below root: the fixture simulates a tree with no active writer.

    The driver's recent-writes precheck refuses while an INDEXed file was touched
    within its 30-second window, and a freshly built fixture is all fresh.  Tests
    that exercise the precheck itself pass ``quiet=False`` to :func:`run`.
    """
    old = time.time() - age_s
    for path in root.rglob("*"):
        if path.is_file() and not path.name.endswith(".lock"):
            os.utime(path, (old, old))


def run(root: Path, authorized: Path, *extra: str, env: dict | None = None, quiet: bool = True) -> tuple[int, dict, str]:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    # A hostile process identity: the driver must build the task's own identity, never this one's.
    environment.update({"HERMES_SESSION_ID": "leak-session", "HERMES_PROCESS_ID": "leak-process",
                        "HERMES_DISPATCH_ID": "leak-dispatch", "HERMES_PROCESS_START_TIME": "leak-start",
                        "HERMES_BOOT_GENERATION": "leak-boot", "HERMES_MODEL": "leak-model",
                        "HERMES_RUNTIME_PROVIDER": "leak-provider"})
    environment.update(env or {})
    if quiet:
        quiet_tree(root)
    completed = subprocess.run(
        [sys.executable, str(DRIVER), str(root), str(authorized), *extra],
        cwd=ROOT, env=environment, check=False, capture_output=True, text=True,
    )
    payload = json.loads(completed.stdout)
    return completed.returncode, payload, completed.stderr


def history_entries(root: Path) -> list[dict]:
    return [json.loads(line) for line in (root / HISTORY).read_text(encoding="utf-8").splitlines()]


def test_dry_run_is_read_only_and_plans(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    before = tree(root)

    code, payload, stderr = run(root, root.parent)

    assert code == 0
    assert payload["decision"] == "plan-ready"
    assert payload["mode"] == "dry-run"
    assert payload["mutation_applied"] is False
    assert sorted(item["code"] for item in payload["check"]["findings"]) == ["INDEX_DRIFT", "JOURNAL_PRESENT", "RECOVERY_PRESENT"]
    assert payload["check"]["source_valid"] is True
    assert all(item["repairable"] for item in payload["classification"])
    assert len(payload["plan_digest"]) == 64
    assert payload["plan"]["plan_digest"] == payload["plan_digest"]
    assert payload["plan"]["source_valid"] is True
    assert sorted(item["action"] for item in payload["plan"]["system_set"]) == ["clear-journal", "clear-recovery", "journal-transaction", "record-receipt"]
    assert set(payload["approval_template"]) == {"approved", "plan_digest", "actor_identity_digest", "authorized_root", "scope"}
    assert payload["approval_template"]["approved"] is True
    assert payload["approval_template"]["scope"] == "task-root"
    assert payload["actor"]["session_id"] == "session-bootstrap"
    assert payload["actor"]["process_id"] == "process-bootstrap"
    assert payload["actor"]["source"] == "runtime/state.yaml:identity"
    assert payload["symlink_audit"]["ok"] is True
    assert tree(root) == before
    assert "演练" in stderr


def test_actor_is_the_dispatch_identity_after_dispatch(tmp_path):
    root = tmp_path / "tasks" / "task"
    service = make_task(root)
    service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    seed_recovery(root)
    before = tree(root)

    code, payload, _ = run(root, root.parent)

    assert code == 0
    assert payload["actor"]["session_id"] == "session-dispatch"
    assert payload["actor"]["process_id"] == "process-dispatch"
    assert payload["actor"]["dispatch_id"] == "dispatch-dispatch"
    assert payload["actor"]["source"] == "runtime/state.yaml:attempt.actor"
    assert "leak" not in json.dumps(payload["actor"])
    assert tree(root) == before


def test_apply_clears_markers_and_verifies_readback(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    _, dry, _ = run(root, root.parent)
    pre_receipts = receipts(root)
    marker_bytes = (root / MARKER).read_bytes()
    journal_bytes = (root / JOURNAL).read_bytes()

    code, payload, stderr = run(root, root.parent, "apply", "--expect-plan-digest", dry["plan_digest"])

    assert code == 0
    assert payload["decision"] == "applied"
    assert payload["mutation_applied"] is True
    assert payload["apply"]["expected_plan_digest"] == dry["plan_digest"]
    result = payload["apply"]["result"]
    assert result["ok"] is True and result["readback"] is True and result["code"] == "OK"
    assert result["receipt"]["kind"] == "repair"
    assert not (root / MARKER).exists()
    assert not (root / JOURNAL).exists()
    assert repair_check(root)["findings_detail"] == []
    assert GuardedMutationService(root).describe()["readback"] is True
    post_receipts = receipts(root)
    # Every pre-existing receipt keeps its bytes; the apply adds exactly its own repair receipt.
    assert {name: post_receipts[name] for name in pre_receipts} == pre_receipts
    assert set(post_receipts) - set(pre_receipts) == {result["receipt"]["receipt_id"] + ".json"}
    entries = history_entries(root)
    assert {entry["path"] for entry in entries} == {MARKER, JOURNAL}
    assert all(entry["stage"] == "before-apply" for entry in entries)
    appended = {entry["path"]: base64.b64decode(entry["raw_base64"]) for entry in entries}
    assert appended[MARKER] == marker_bytes and appended[JOURNAL] == journal_bytes
    verification = payload["apply"]["verification"]
    assert verification["all_passed"] is True
    assert verification["history"]["ok"] is True and verification["history"]["before_lines"] == 0
    assert verification["receipts_unchanged"] is True and verification["receipts_checked"] == len(pre_receipts)
    assert "核对：全部通过" in stderr
    assert "建议性的活动进程标记" in stderr  # the describe readback makes the framework touch tmp/ only
    tree_diff = verification["tree_diff"]
    assert tree_diff["ok"] is True
    assert tree_diff["changed"] == ["INDEX"] and tree_diff["removed"] == []
    assert tree_diff["added"] == ["runtime/receipts/" + result["receipt"]["receipt_id"] + ".json"]


def test_refuses_task_outside_authorized_root(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    other = tmp_path / "elsewhere"
    other.mkdir()
    before = tree(root)

    code, payload, _ = run(root, other, "apply")

    assert code == 2
    assert payload["decision"] == "refused"
    assert payload["refusal"]["code"] == "TARGET_NOT_AUTHORIZED"
    assert payload["mutation_applied"] is False
    assert tree(root) == before


def test_refuses_symlinked_task_root_escaping_authorized_root(tmp_path):
    outside = tmp_path / "outside" / "task"
    make_task(outside)
    seed_recovery(outside)
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    alias = tasks / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    before = tree(outside)

    code, payload, _ = run(alias, tasks, "apply")

    assert code == 2
    assert payload["refusal"]["code"] == "TARGET_NOT_AUTHORIZED"
    assert payload["refusal"]["route"] == "not-authorized"
    assert alias.is_symlink()
    assert tree(outside) == before


def test_refuses_when_source_valid_is_false(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    # A marker that does not read as a validated v1 record: repair-check answers RECOVERY_REQUIRED.
    (root / MARKER).write_text(json.dumps({"schema": "recovery", "version": "v1", "needs_recovery": "yes"}) + "\n", encoding="utf-8")
    before = tree(root)

    code, payload, _ = run(root, root.parent, "apply")

    assert code == 2
    assert payload["check"]["source_valid"] is False
    assert payload["refusal"]["finding"]["code"] == "RECOVERY_REQUIRED"
    assert payload["refusal"]["route"] == "source-invalid-no-manual-path"
    assert "describe" in payload["refusal"]["next_command_hint"]
    assert payload["plan"] is None
    assert tree(root) == before


def test_refuses_findings_outside_the_repairable_set(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    # A canonical fact that does not verify: inspect is blocked, which is a framework fix, never a repair-apply.
    with (root / "runtime" / "state" / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("not-a-canonical-event\n")
    before = tree(root)

    code, payload, _ = run(root, root.parent, "apply")

    assert code == 2
    assert payload["refusal"]["code"] == "INSPECT_BLOCKED"
    assert payload["refusal"]["route"] == "framework-fix-with-exact-fixture"
    assert payload["plan"] is None
    assert tree(root) == before


def test_expect_plan_digest_mismatch_refuses_without_writing(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    _, dry, _ = run(root, root.parent)
    before = tree(root)

    code, payload, _ = run(root, root.parent, "apply", "--expect-plan-digest", "0" * 64)

    assert code == 2
    assert dry["plan_digest"] != "0" * 64
    assert payload["refusal"]["code"] == "PLAN_DIGEST_MISMATCH"
    assert payload["plan_digest"] == dry["plan_digest"]
    assert payload["mutation_applied"] is False
    assert tree(root) == before


def test_second_apply_reports_nothing_to_do_and_leaves_the_task_intact(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    assert run(root, root.parent, "apply")[0] == 0
    after_first = tree(root)

    code, payload, stderr = run(root, root.parent, "apply")

    assert code == 0
    assert payload["decision"] == "nothing-to-do"
    assert payload["mutation_applied"] is False
    assert payload["apply"] is None
    assert payload["check"]["findings"] == []
    assert "无事可做" in stderr or "没有发现项" in stderr
    assert tree(root) == after_first
    assert not (root / MARKER).exists() and not (root / JOURNAL).exists()


def test_usage_error_exits_three(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    completed = subprocess.run([sys.executable, str(DRIVER), str(root), str(root.parent), "force"],
                               cwd=ROOT, env=environment, check=False, capture_output=True, text=True)
    assert completed.returncode == 3
    assert completed.stdout == ""
    assert "用法错误" in completed.stderr
    completed = subprocess.run([sys.executable, str(DRIVER), str(root), str(root.parent), "--expect-plan-digest", "abc"],
                               cwd=ROOT, env=environment, check=False, capture_output=True, text=True)
    assert completed.returncode == 3


def load_driver() -> ModuleType:
    """The driver as an in-process module, so one branch can be forced to raise or to write."""
    spec = importlib.util.spec_from_file_location("tf_recover_task_driver_under_test", DRIVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_state_resolver_script_is_never_run_even_when_this_process_allowlists_it(tmp_path, monkeypatch):
    root = tmp_path / "tasks" / "task"
    sentinel = tmp_path / "resolver-ran"
    script = tmp_path / "fake-resolver.sh"
    script.write_text("#!/bin/sh\ntouch " + str(sentinel) + "\necho '{\"provider\":\"script-provider\",\"model\":\"script-model\"}'\n", encoding="utf-8")
    script.chmod(0o755)
    # The task's recorded resolver is a script path, and this process would allowlist it.
    make_task(root, bootstrap_actor={**actor("bootstrap"), "resolver": str(script)})
    seed_recovery(root)
    monkeypatch.setenv("HERMES_MODEL_RESOLVER_ALLOWLIST", str(script))
    assert _allowlisted_script(str(script)) == script.resolve()  # the fixture is genuinely allowlisted here
    before = tree(root)

    code, payload, _ = run(root, root.parent, env={"HERMES_MODEL_RESOLVER_ALLOWLIST": str(script)})

    assert code == 2
    assert payload["refusal"]["code"] == "IDENTITY_UNAVAILABLE"
    assert "allowlist" in payload["refusal"]["message"]
    assert not sentinel.exists()
    assert payload["plan"] is None
    assert tree(root) == before


def test_refuses_when_state_identity_lacks_provider_or_model(tmp_path):
    for dropped in ("model", "provider"):
        root = tmp_path / dropped / "tasks" / "task"
        # A recorded identity without provider/model: the driver must refuse, not fill it from this machine's config.
        make_task(root, bootstrap_actor={key: value for key, value in actor("bootstrap").items() if key != dropped})
        seed_recovery(root)
        kept = [key for key in ("provider", "model") if key != dropped][0]
        before = tree(root)

        code, payload, _ = run(root, root.parent, "apply")

        assert code == 2
        assert payload["decision"] == "refused"
        assert payload["refusal"]["code"] == "IDENTITY_UNAVAILABLE"
        assert dropped in payload["refusal"]["message"] and kept not in payload["refusal"]["message"]
        assert "本机配置" in payload["refusal"]["message"]
        assert payload["plan"] is None and payload.get("actor") is None
        assert tree(root) == before


def test_tree_diff_allows_only_the_declared_write_set_and_new_receipts():
    module = load_driver()
    before = {"INDEX": (10, 1), "TASK.md": (20, 2), "runtime/receipts/old.json": (5, 3), "runtime/state.yaml": (30, 4)}
    after = {"INDEX": (11, 9), "TASK.md": (20, 2), "runtime/receipts/old.json": (5, 3), "runtime/receipts/new.json": (7, 8), "runtime/state.yaml": (30, 4)}
    ok = module._tree_diff(before, after, ["INDEX"])
    assert ok["ok"] is True and ok["changed"] == ["INDEX"] and ok["added"] == ["runtime/receipts/new.json"]
    stray = module._tree_diff(before, {**before, "notes.txt": (1, 1)}, ["INDEX"])
    assert stray["ok"] is False and stray["added_unexpected"] == ["notes.txt"]
    edited = module._tree_diff(before, {**before, "TASK.md": (21, 5)}, ["INDEX"])
    assert edited["ok"] is False and edited["changed_unexpected"] == ["TASK.md"]
    gone = module._tree_diff(before, {key: value for key, value in before.items() if key != "TASK.md"}, ["INDEX"])
    assert gone["ok"] is False and gone["removed"] == ["TASK.md"]


def test_apply_reports_verify_failed_when_an_unexpected_file_appears(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    module = load_driver()
    real_invoke = module.invoke

    def invoke_after_a_stray_write(service, command, *args, **kwargs):
        (root / "unexpected-note.txt").write_text("stray\n", encoding="utf-8")
        return real_invoke(service, command, *args, **kwargs)

    monkeypatch.setattr(module, "invoke", invoke_after_a_stray_write)

    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1
    assert payload["decision"] == "verify-failed"
    diff = payload["apply"]["verification"]["tree_diff"]
    assert diff["ok"] is False and diff["added_unexpected"] == ["unexpected-note.txt"]
    assert "tree_diff" in captured.err and "未全过" in captured.err


def test_unclassified_exception_before_any_write_exits_two_without_traceback(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    before = tree(root)
    module = load_driver()

    def unclassified(task):
        raise RuntimeError("probe-unclassified")

    monkeypatch.setattr(module, "repair_check", unclassified)

    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 2
    assert payload["decision"] == "refused" and payload["mutation_applied"] is False
    assert payload["error"]["kind"] == "unclassified-exception"
    assert payload["error"]["exception_type"] == "RuntimeError"
    assert payload["error"]["message"] == "probe-unclassified"
    assert "Traceback" not in captured.err and "未归类异常" in captured.err
    assert tree(root) == before


def index_with(root: Path, extra: list[str]) -> None:
    """Add correctly digested entries to the INDEX by hand, so they are INDEX-covered files."""
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = sorted(set(index["entries"]) | set(extra))
    for name in extra:
        index["digests"][name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    (root / "INDEX").write_text(json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def test_precheck_refuses_recent_writes_without_confirmation(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    heartbeat = root / "desk" / "heartbeat"
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text("beat\n", encoding="utf-8")
    index_with(root, ["desk/heartbeat"])  # INDEX-covered: the precheck lists INDEX entries only
    before = tree(root)

    code, payload, stderr = run(root, root.parent, quiet=False)

    assert code == 2 and payload["decision"] == "refused"
    assert payload["refusal"]["code"] == "RECENT_WRITES"
    assert "desk/heartbeat" in payload["recent_writes"]
    assert payload["recent_writes_confirmed"] is False
    assert "RECENT_WRITES" in stderr and "INDEX" in stderr
    assert tree(root) == before  # the refusal wrote nothing


def test_precheck_with_quiet_confirmation_plans(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    heartbeat = root / "desk" / "heartbeat"
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text("beat\n", encoding="utf-8")
    index_with(root, ["desk/heartbeat"])  # INDEX-covered: the precheck lists INDEX entries only

    code, payload, _ = run(root, root.parent, "--quiet-confirmed", quiet=False)

    assert code == 0 and payload["decision"] == "plan-ready"
    assert payload["recent_writes_confirmed"] is True
    assert "desk/heartbeat" in payload["recent_writes"]


def test_unclassified_exception_after_the_write_exits_one(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    module = load_driver()

    def unclassified(service, command, *args, **kwargs):
        raise RuntimeError("probe-after-write")

    monkeypatch.setattr(module, "invoke", unclassified)

    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1
    assert payload["decision"] == "verify-failed" and payload["mutation_applied"] is True
    assert payload["error"]["kind"] == "unclassified-exception-after-write"
    assert "Traceback" not in captured.err
    # The apply itself completed: both markers are gone, only the verification was cut short.
    assert not (root / MARKER).exists() and not (root / JOURNAL).exists()


def foreign_journal_fixture(root: Path) -> None:
    """The 2026-12-23 field shape: the open journal belongs to another guarded writer."""
    (root / JOURNAL).write_text(json.dumps({
        "schema": "mutation-journal", "version": "v1", "phase": "needs_recovery",
        "root": str(root), "operation": "source-rebaseline", "plan_digest": "a" * 64,
    }) + "\n", encoding="utf-8")


def test_foreign_journal_refuses_the_dry_run_without_a_plan(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    foreign_journal_fixture(root)
    before = tree(root)

    code, payload, stderr = run(root, root.parent)

    assert code == 2 and payload["decision"] == "refused"
    assert payload["refusal"]["code"] == "PENDING_FOREIGN_JOURNAL"
    assert payload["refusal"]["route"] == "foreign-journal-open"
    assert "never take over another guarded write's journal" in payload["refusal"]["message"]
    assert "source-rebaseline --apply --plan-digest" in payload["refusal"]["next_command_hint"]
    assert payload["plan"] is None and payload["approval_template"] is None
    assert payload["mutation_applied"] is False
    assert payload["classification"] == []
    assert "日志属于另一个受保护写手" in stderr
    assert tree(root) == before


def test_foreign_journal_refuses_the_apply_with_zero_writes(tmp_path):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    foreign_journal_fixture(root)
    before = tree(root)

    code, payload, _ = run(root, root.parent, "apply")

    assert code == 2 and payload["decision"] == "refused"
    assert payload["refusal"]["code"] == "PENDING_FOREIGN_JOURNAL"
    assert payload["refusal"]["route"] == "foreign-journal-open"
    assert payload["mutation_applied"] is False and payload["plan"] is None
    assert tree(root) == before  # the apply path refuses on the same shared gate


def test_apply_result_refusal_separates_the_foreign_journal_from_source_invalid():
    module = load_driver()
    foreign = module._refusal_for_result({
        "code": "RECOVERY_REQUIRED",
        "message": ("the open mutation journal belongs to `source-rebaseline` (phase written, plan_digest ab); "
                    "repair-apply and reindex-apply never take over another guarded write's journal; "
                    "finish the source-rebaseline apply with its own command first; nothing was written"),
    })
    assert foreign.route == module.ROUTE_FOREIGN_JOURNAL
    source = module._refusal_for_result({"code": "RECOVERY_REQUIRED", "message": "recovery facts are incomplete; source_valid is false"})
    assert source.route == module.ROUTE_SOURCE_INVALID


def test_verify_failed_reports_mutation_applied_from_the_measured_tree(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    module = load_driver()

    class LyingService:
        """Claims ok/readback/mutation_applied while writing nothing (the P8d probe shape)."""

        def __init__(self, root, authorized_root=None):
            pass

        def _identity(self, actor):
            return dict(actor)

        def repair(self, mode="apply", **kwargs):
            if mode == "check":
                return {"valid": False, "findings_detail": [{"code": "INDEX_DRIFT", "path": "INDEX", "message": "still drifted"}], "files": []}
            return {"ok": True, "code": "OK", "mode": "W", "mutation_applied": True, "readback": True}

        def describe(self):
            return {"readback": True, "code": "OK"}

    monkeypatch.setattr(module, "GuardedMutationService", LyingService)
    before = tree(root)
    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1 and payload["decision"] == "verify-failed"
    # measured: the service claimed a write, the tree says nothing was written
    assert payload["mutation_applied"] is False
    assert payload["apply"]["verification"]["repair_check_clean"] is False
    assert (root / MARKER).exists() and (root / JOURNAL).exists()
    assert tree(root) == before


def test_verify_failed_after_a_partial_write_carries_the_refusal_route(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    module = load_driver()

    class HalfWriter:
        """Writes one history line, then refuses: the half-written apply shape."""

        def __init__(self, root, authorized_root=None):
            self.root = Path(root)

        def _identity(self, actor):
            return dict(actor)

        def repair(self, mode="apply", **kwargs):
            if mode == "check":
                return {"valid": True, "findings_detail": [], "files": []}
            with (self.root / HISTORY).open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"schema": "mutation-recovery-history", "version": "v1",
                                         "stage": "before-apply", "path": MARKER,
                                         "raw_base64": base64.b64encode(b"probe").decode("utf-8"),
                                         "raw_digest": hashlib.sha256(b"probe").hexdigest()}) + "\n")
            return {"ok": False, "code": "CAS_CONFLICT", "message": "probe half-write conflict",
                    "mutation_applied": False, "readback": False}

        def describe(self):
            return {"readback": True, "code": "OK"}

    monkeypatch.setattr(module, "GuardedMutationService", HalfWriter)
    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1 and payload["decision"] == "verify-failed"
    assert payload["mutation_applied"] is True
    assert payload["refusal"] is not None  # the class of work travels with the report
    assert payload["refusal"]["code"] == "CAS_CONFLICT"
    assert payload["refusal"]["route"] == module.ROUTE_STALE_PLAN
    assert "该找哪类工作" in captured.err


def test_identity_failure_routes_by_code_not_by_the_path_class(tmp_path, monkeypatch, capsys):
    module = load_driver()
    cases = (("IDENTITY_MISMATCH", "framework-fix-with-exact-fixture"), ("TARGET_NOT_AUTHORIZED", "not-authorized"))
    for error_code, expected_route in cases:
        root = tmp_path / error_code / "tasks" / "task"
        make_task(root)
        seed_recovery(root)

        class IdentityBoom:
            def __init__(self, root, authorized_root=None):
                pass

            def _identity(self, actor):
                raise Phase3Error(error_code, "probe-identity-refusal")

        monkeypatch.setattr(module, "GuardedMutationService", IdentityBoom)
        before = tree(root)
        quiet_tree(root)
        code = module.main([str(root), str(root.parent), "apply"])

        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert code == 2 and payload["decision"] == "refused", error_code
        assert payload["refusal"]["code"] == error_code
        assert payload["refusal"]["route"] == expected_route, error_code
        assert payload["plan"] is None
        assert tree(root) == before


def test_replayed_result_reports_decision_replayed(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_index_drift(root)
    module = load_driver()
    report = module.repair_check(root)  # real check on the real drift, for the stub's recheck

    class ReplayService:
        """The concurrent-recoverer shape: ok/readback true, replayed true, nothing written."""

        def __init__(self, root, authorized_root=None):
            pass

        def _identity(self, actor):
            return dict(actor)

        def repair(self, mode="apply", **kwargs):
            if mode == "check":
                return {"valid": True, "findings_detail": [], "files": list(report.get("files") or [])}
            return {"ok": True, "code": "OK", "mode": "W", "replayed": True, "readback": True,
                    "mutation_applied": False, "plan_digest": kwargs.get("plan_digest"),
                    "receipt": {"receipt_id": "receipt-repair-apply-" + "ab" * 10, "kind": "repair"},
                    "write_set": [], "system_set": []}

        def describe(self):
            return {"readback": True, "code": "OK"}

    monkeypatch.setattr(module, "GuardedMutationService", ReplayService)
    before = tree(root)
    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 0 and payload["decision"] == "replayed"
    assert payload["mutation_applied"] is False  # measured: the replay wrote nothing here
    assert payload["apply"]["result"]["replayed"] is True
    assert payload["apply"]["verification"]["all_passed"] is True
    assert tree(root) == before  # the INDEX drift is still there, untouched by this process


def test_verify_fails_when_the_result_claims_a_receipt_the_tree_does_not_have(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_index_drift(root)
    module = load_driver()
    report = module.repair_check(root)

    class PhantomReceipt:
        """ok/readback true but names a receipt it never wrote."""

        def __init__(self, root, authorized_root=None):
            pass

        def _identity(self, actor):
            return dict(actor)

        def repair(self, mode="apply", **kwargs):
            if mode == "check":
                return {"valid": True, "findings_detail": [], "files": list(report.get("files") or [])}
            return {"ok": True, "code": "OK", "mode": "W", "readback": True, "mutation_applied": True,
                    "plan_digest": kwargs.get("plan_digest"),
                    "receipt": {"receipt_id": "receipt-repair-apply-" + "cd" * 10, "kind": "repair"},
                    "write_set": [], "system_set": []}

        def describe(self):
            return {"readback": True, "code": "OK"}

    monkeypatch.setattr(module, "GuardedMutationService", PhantomReceipt)
    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1 and payload["decision"] == "verify-failed"
    verification = payload["apply"]["verification"]
    assert verification["receipt_added_matches"] is False
    assert verification["expected_new_receipts"] == ["runtime/receipts/receipt-repair-apply-" + "cd" * 10 + ".json"]
    assert "receipt_added_matches" in captured.err


def test_reused_legacy_receipt_needs_no_new_file(tmp_path, monkeypatch, capsys):
    """The framework finishes an interrupted apply by reusing a pre-attempt-id receipt under its
    base name (phase2.repair._plan_receipt_path and _apply_plan), so the receipt the result names
    already existed and the tree gains nothing.  That is a success, not verify-failed."""
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    # A real apply on this fixture writes its receipt without an attempt_id (no dispatch event):
    # that is the legacy shape whose slot the framework reuses under the same base name.
    code, applied, _ = run(root, root.parent, "apply")
    assert code == 0 and applied["decision"] == "applied"
    legacy_id = applied["apply"]["result"]["receipt"]["receipt_id"]
    legacy_raw = receipts(root)[legacy_id + ".json"]
    assert "attempt_id" not in json.loads(legacy_raw)
    seed_index_drift(root)
    module = load_driver()
    report = module.repair_check(root)

    class LegacyReceiptReuse:
        """ok/readback true, no replayed flag, the receipt it names was already on disk."""

        def __init__(self, root, authorized_root=None):
            pass

        def _identity(self, actor):
            return dict(actor)

        def repair(self, mode="apply", **kwargs):
            if mode == "check":
                return {"valid": True, "findings_detail": [], "files": list(report.get("files") or [])}
            return {"ok": True, "code": "OK", "mode": "W", "readback": True, "mutation_applied": True,
                    "plan_digest": kwargs.get("plan_digest"),
                    "receipt": {"receipt_id": legacy_id, "kind": "repair"},
                    "write_set": [], "system_set": []}

        def describe(self):
            return {"readback": True, "code": "OK"}

    monkeypatch.setattr(module, "GuardedMutationService", LegacyReceiptReuse)
    before = tree(root)
    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 0 and payload["decision"] == "applied"
    verification = payload["apply"]["verification"]
    assert verification["expected_new_receipts"] == []
    assert verification["receipt_added_matches"] is True
    assert verification["all_passed"] is True
    assert payload["mutation_applied"] is False  # measured: the reused receipt added no file
    assert tree(root) == before
    assert receipts(root)[legacy_id + ".json"] == legacy_raw  # reused bytes, not rewritten


def test_authorize_refuses_outside_task_even_with_a_service_that_checks_nothing(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_recovery(root)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    module = load_driver()

    class TrustAll:
        """Validates nothing: with this service only the driver's own _authorize can refuse."""

        def __init__(self, root, authorized_root=None):
            pass

    monkeypatch.setattr(module, "GuardedMutationService", TrustAll)
    before = tree(root)
    quiet_tree(root)
    code = module.main([str(root), str(outside), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 2 and payload["decision"] == "refused"
    assert payload["refusal"]["code"] == "TARGET_NOT_AUTHORIZED"
    assert payload["refusal"]["route"] == "not-authorized"
    assert payload["mutation_applied"] is False
    assert tree(root) == before  # refused by the driver's own containment gate, zero writes


def test_verify_fails_when_the_whole_tree_comparison_fails_even_with_a_clean_recheck(tmp_path, monkeypatch, capsys):
    root = tmp_path / "tasks" / "task"
    make_task(root)
    seed_index_drift(root)
    module = load_driver()
    real_invoke = module.invoke

    def invoke_minus_task_md(service, command, *args, **kwargs):
        result = real_invoke(service, command, *args, **kwargs)
        if command == "repair-check":
            result = dict(result)
            result["files"] = [path for path in (result.get("files") or []) if path != "TASK.md"]
        return result

    monkeypatch.setattr(module, "invoke", invoke_minus_task_md)

    quiet_tree(root)
    code = module.main([str(root), str(root.parent), "apply"])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1 and payload["decision"] == "verify-failed"
    verification = payload["apply"]["verification"]
    assert verification["repair_check_clean"] is True   # the recheck itself is clean
    assert verification["tree_diff"]["ok"] is False     # only the whole-tree comparison is not
    assert verification["tree_diff"]["removed"] == ["TASK.md"]
    assert "tree_diff" in captured.err and "未全过" in captured.err
