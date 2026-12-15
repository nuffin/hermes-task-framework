#!/usr/bin/env python3
"""Build the generic ``tp-reindex-legacy-receipt`` fixture.

This generator reproduces the pre-attempt-id ``reindex-apply`` incident on a
synthetic task, using the guarded framework from this worktree, and writes the
same artifact subset the original real-task fixture carried:

* a dispatched task whose INDEX went stale after ``runtime/evidence/result.txt``
  was written outside the guarded writer;
* a guarded ``reindex-apply`` executed with a pre-attempt-id writer emulation:
  ``build_receipt`` drops the ``attempt_id`` keyword and records the invoking
  operator identity in ``result.actor`` (the top-level ``identity`` stays bound
  to the canonical DISPATCHED event actor, as the old writer did);
* the post-receipt readback is interrupted, so the writer leaves
  ``needs_recovery.json`` plus a ``needs_recovery``-phase journal and exactly
  one recovery-history entry (the written-phase journal, fresh chain: both
  ``previous_*`` digests null);
* the written-phase journal record persisted no ``receipt_context`` (the old
  writer had none), so the generator strips that key from both the preserved
  history record and the final journal and recomputes the history digests.

No real address, host, project or product name appears anywhere in the
output; the generator fails (exit 1) if any leak pattern is detected.

Usage (from the worktree root):

    python tests/tools/build_tp_reindex_legacy_fixture.py
"""
from __future__ import annotations

import base64
import copy
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

WORKTREE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WORKTREE / "skills" / "task-framework"))

from phase2.mutation import MutationService  # noqa: E402
import phase2.repair as repair_module  # noqa: E402
from phase2.repair import repair_fill_plan  # noqa: E402
from phase2.runtime import RuntimeIntegrityError  # noqa: E402
from phase2.validator import canonicalize, content_digest  # noqa: E402
from phase3.service import GuardedMutationService  # noqa: E402

FIXTURE_DIR = WORKTREE / "tests" / "fixtures" / "tp-reindex-legacy-receipt"
# The build must not run under a path whose components (for example
# ``.hermes`` or a profile name) would be baked into the journal, events,
# receipts and state projection of the generated fixture.
BUILD_TMP_BASE = Path.home() / ".cache" / "legacy-reindex-fixture-build"

IP_PATTERN = re.compile(r"\b([0-9]{1,3}\.){3}[0-9]{1,3}\b")
NAME_PATTERN = re.compile(
    r"token-platform|tx-[0-9]|aliyun|rds\.|xhalo|loadgen|47\.106|43\.136"
    r"|172\.16|polis|hermes",
    re.IGNORECASE,
)

HISTORY_RECORD_KEYS = [
    "before_digest", "operation", "phase", "plan_digest",
    "previous_journal_digest", "previous_recovery_digest",
    "root", "schema", "version",
]
JOURNAL_KEYS = [
    "before_digest", "error", "operation", "phase", "plan_digest",
    "previous_journal_digest", "previous_recovery_digest",
    "root", "schema", "version",
]
COPY_PATHS = [
    ".hermes-task.json", "INDEX", "TASK.md", "metadata", "task-contract.yaml",
    "needs_recovery.json", ".mutation-journal.json",
    ".mutation-recovery-history.jsonl", "runtime/INDEX.md",
    "runtime/state.yaml", "runtime/state/events.jsonl",
    "runtime/state/projection-manifest.json",
    "runtime/state/source-manifest.json",
]


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract(task_id: str = "legacy-reindex-fixture") -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": task_id,
        "title": "Legacy reindex fixture",
        "description": "generic fixture for the pre-attempt-id reindex-apply recovery test",
        "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0,
        "steps": ["collect-input", "write-output"],
    }


def task_manifest() -> dict:
    """Synthetic task-layer manifest, written after the incident.

    It is written only after the guarded ``reindex-apply`` has finished so the
    rebuilt INDEX and the projection manifest never reference the projection
    alias by name, and it carries no real name, host or product.
    """
    return {
        "affinity": "any", "claimed_by": None, "created_at": "",
        "dependencies": [], "outputs": {}, "priority": 2, "related": [],
        "required_by": [], "requires": [], "supersedes": [],
        "hash": "a1b2c3", "name": "legacy-reindex-fixture",
        "extensions": {"remote_execution": {
            "model": "test-model", "model_source": "explicit",
            "provider": "test-provider", "provider_source": "explicit",
        }},
    }


def steps() -> list[dict]:
    return [{
        "step_id": "collect-input", "title": "Collect input",
        "objective": "collect generic input",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input/data.txt"], "outputs": ["output/result.txt"],
        "acceptance": ["output is readable"],
    }, {
        "step_id": "write-output", "title": "Write output",
        "objective": "write generic output",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input/data.txt"], "outputs": ["output/result.txt"],
        "acceptance": ["output is readable"],
    }]


def fail(reason: str, detail: object = None) -> None:
    print(f"BUILD FAILED: {reason}: {detail!r}", file=sys.stderr)
    sys.exit(1)


def _yaml_scalar(text: str, key: str) -> str:
    match = re.search(rf'^{key}:\s*"?([^"\n]*)"?', text, re.MULTILINE)
    if match is None:
        fail("SHAPE_MISMATCH", f"missing {key} in projection text")
    return match.group(1)


def main() -> None:
    BUILD_TMP_BASE.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="legacy-reindex-fixture-", dir=str(BUILD_TMP_BASE))
    root = Path(tmp) / "legacy-reindex-fixture"
    try:
        build_fixture(root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_fixture(root: Path) -> None:
    MutationService(root).bootstrap(contract(), steps=steps(), actor=actor("bootstrap"))
    service = GuardedMutationService(root)
    service.dispatch(actor=actor("dispatch"), result_id="dispatch")
    (root / "runtime" / "evidence").mkdir(parents=True, exist_ok=True)
    (root / "runtime" / "evidence" / "result.txt").write_text("result\n", encoding="utf-8")

    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = [entry for entry in index["entries"] if entry != "runtime/evidence/result.txt"]
    (root / "INDEX").write_text(json.dumps(index) + "\n", encoding="utf-8")

    # Emulate the pre-attempt-id writer: no attempt_id on the receipt, the
    # invoking operator recorded in result.actor, and an interruption right
    # after the legacy receipt is persisted.
    operator = dict(actor("legacy-seed"))
    operator["task_root"] = str(root)
    original_build_receipt = repair_module.build_receipt
    original_write = repair_module.ReceiptStore.write
    original_readback = repair_module._readback_runtime_unlocked
    receipt_written = False

    def old_build_receipt(**kwargs):
        kwargs.pop("attempt_id", None)
        result = dict(kwargs["result"])
        result["actor"] = copy.deepcopy(operator)
        kwargs["result"] = result
        return original_build_receipt(**kwargs)

    def old_write(store, receipt):
        nonlocal receipt_written
        assert "attempt_id" not in receipt
        value = original_write(store, receipt)
        receipt_written = True
        return value

    def interrupt_after_receipt(root_value, *args, **kwargs):
        if receipt_written:
            raise RuntimeIntegrityError("seeded pre-fix interruption after legacy receipt")
        return original_readback(root_value, *args, **kwargs)

    repair_module.build_receipt = old_build_receipt
    repair_module.ReceiptStore.write = old_write
    repair_module._readback_runtime_unlocked = interrupt_after_receipt
    try:
        plan = repair_fill_plan(root, operation="reindex-apply", authorized_root=Path(root.parent))
        if not plan.get("plan_digest"):
            fail("PLAN_EMPTY", plan.get("findings"))
        bound = dict(actor("legacy-seed"))
        bound["task_root"] = str(root)
        approval = {
            "approved": True, "plan_digest": plan["plan_digest"],
            "actor_identity_digest": content_digest(bound),
            "authorized_root": plan["authorized_root"], "scope": plan["scope"],
        }
        result = service.reindex_apply(
            plan=plan, plan_digest=plan["plan_digest"], approval=approval,
            actor=actor("legacy-seed"),
        )
        if result.get("code") != "BLOCKED":
            fail("UNEXPECTED_APPLY_CODE", result)
    finally:
        repair_module.build_receipt = original_build_receipt
        repair_module.ReceiptStore.write = original_write
        repair_module._readback_runtime_unlocked = original_readback

    # --- shape assertions on the incident ---
    if not (root / "needs_recovery.json").exists():
        fail("SHAPE_MISMATCH", "needs_recovery.json missing")
    journal_path = root / ".mutation-journal.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    if journal.get("phase") != "needs_recovery" or journal.get("operation") != "reindex-apply":
        fail("SHAPE_MISMATCH", journal)

    history_path = root / ".mutation-recovery-history.jsonl"
    lines = history_path.read_text(encoding="utf-8").splitlines()
    if len(lines) != 1:
        fail("SHAPE_MISMATCH", f"history has {len(lines)} lines")
    entry = json.loads(lines[0])
    if (entry.get("sequence") != 1 or entry.get("stage") != "before-failure-journal"
            or entry.get("path") != ".mutation-journal.json"):
        fail("SHAPE_MISMATCH", entry)
    record = entry["record"]
    if (record.get("phase") != "written" or record.get("operation") != "reindex-apply"
            or record.get("previous_journal_digest") is not None
            or record.get("previous_recovery_digest") is not None):
        fail("SHAPE_MISMATCH", record)

    receipt_names = sorted(p.name for p in (root / "runtime" / "receipts").glob("receipt-reindex-apply-*.json"))
    if len(receipt_names) != 1:
        fail("SHAPE_MISMATCH", receipt_names)
    legacy = json.loads((root / "runtime" / "receipts" / receipt_names[0]).read_text(encoding="utf-8"))
    if ("attempt_id" in legacy or legacy.get("result", {}).get("operation") != "reindex-apply"
            or legacy.get("result", {}).get("scope") != "canonical-index"):
        fail("SHAPE_MISMATCH", legacy)

    # The older writer that produced the incident persisted no receipt_context
    # in the written-phase journal, while the current writer does: strip the
    # key from the preserved history record and recompute its digests.
    record.pop("receipt_context", None)
    if sorted(record) != HISTORY_RECORD_KEYS:
        fail("SHAPE_MISMATCH", sorted(record))
    raw = (canonicalize(record) + "\n").encode("utf-8")
    entry["raw_base64"] = base64.b64encode(raw).decode("ascii")
    entry["raw_digest"] = content_digest(raw)
    entry["record_digest"] = content_digest(record)
    history_path.write_text(canonicalize(entry) + "\n", encoding="utf-8")

    # The final needs_recovery journal must match the old writer too: it kept
    # no receipt_context, only the durable failure facts.
    journal.pop("receipt_context", None)
    if sorted(journal) != JOURNAL_KEYS:
        fail("SHAPE_MISMATCH", sorted(journal))
    journal_path.write_text(canonicalize(journal) + "\n", encoding="utf-8")

    # The task-layer manifest is written only after the incident so that the
    # rebuilt INDEX and the projection manifest never reference it by name.
    (root / ".hermes-task.json").write_text(canonicalize(task_manifest()) + "\n", encoding="utf-8")

    # --- replace the fixture directory ---
    if FIXTURE_DIR.exists():
        shutil.rmtree(FIXTURE_DIR)
    FIXTURE_DIR.mkdir(parents=True)
    relatives = list(COPY_PATHS)
    relatives += [str(p.relative_to(root)) for p in sorted((root / "runtime" / "receipts").glob("*.json"))]
    relatives += [str(p.relative_to(root)) for p in sorted((root / "runtime" / "steps").glob("*/BRIEF.yaml"))]
    for relative in relatives:
        source = root / relative
        if not source.is_file():
            fail("SHAPE_MISMATCH", f"expected file missing: {relative}")
        target = FIXTURE_DIR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for directory in sorted({p for p in FIXTURE_DIR.rglob("*") if p.is_dir()} | {FIXTURE_DIR}):
        directory.chmod(0o755)
    for path in FIXTURE_DIR.rglob("*"):
        if path.is_file():
            path.chmod(0o644)
    file_count = sum(1 for p in FIXTURE_DIR.rglob("*") if p.is_file())

    # --- leak scan over the copied fixture ---
    for path in sorted(FIXTURE_DIR.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="strict")
        relative = str(path.relative_to(FIXTURE_DIR))
        ip_match = IP_PATTERN.search(text)
        name_match = NAME_PATTERN.search(text)
        if ip_match or name_match:
            fail("LEAK_DETECTED", f"{relative}: ip={ip_match.group(0) if ip_match else None} name={name_match.group(0) if name_match else None}")

    summary = {
        "task_id": _yaml_scalar((FIXTURE_DIR / "task-contract.yaml").read_text(encoding="utf-8"), "task_id"),
        "receipt": receipt_names[0],
        "attempt_id": _yaml_scalar((FIXTURE_DIR / "runtime" / "state.yaml").read_text(encoding="utf-8"), "attempt_id"),
        "plan_digest": journal["plan_digest"],
        "files": file_count,
    }
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
