#!/usr/bin/env python3
"""Build the generic ``tp-dispatched-attempt-binding`` fixture.

This generator reproduces, on a synthetic task, the exact DISPATCHED event
shape that the guarded ``status`` transition (legacy status write
``active`` / ``in_progress``) produced before the dispatch_id binding fix:
``payload.dispatch_id`` is absent, while ``payload.attempt.dispatch_id``
carries the dispatch id of the invoking identity.  The framework's own
reader then refused that event with
``canonical DISPATCHED attempt dispatch_id mismatches event``, so every
guarded repair/reindex plan for such a task came back empty with an
``INSPECT_BLOCKED`` finding.

The task is built with the guarded framework from this worktree and then
its INDEX projection is drifted (the ``TASK.md`` digest is replaced), so the
canonical facts verify and only the derived projection is stale — the same
disposition as the real incident.

The generator emulates the pre-fix writer explicitly: the top-level
``payload.dispatch_id`` a DISPATCHED event may carry is stripped before the
event is built.  Before the fix that is a no-op (the writer never set it);
after the fix it keeps the fixture in the legacy shape, so the fixture is
reproducible on either side of the fix.

No real address, host, project or product name appears anywhere in the
output; the generator fails (exit 1) if any leak pattern is detected.

Usage (from the worktree root):

    python tests/tools/build_dispatched_attempt_binding_fixture.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

WORKTREE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WORKTREE / "skills" / "task-framework"))

import phase2.mutation as mutation_module  # noqa: E402
from phase2.mutation import MutationService  # noqa: E402
from phase2.repair import repair_check  # noqa: E402
from phase2.runtime import readback_runtime  # noqa: E402
from phase2.validator import content_digest  # noqa: E402
from phase3.service import GuardedMutationService  # noqa: E402

FIXTURE_DIR = WORKTREE / "tests" / "fixtures" / "tp-dispatched-attempt-binding"
# ``TP_FIXTURE_OUT`` redirects the output (a verification run of the
# generator must not replace the committed fixture).
if os.environ.get("TP_FIXTURE_OUT"):
    FIXTURE_DIR = Path(os.environ["TP_FIXTURE_OUT"]).expanduser().resolve()
# The build must not run under a path whose components (for example
# ``.hermes`` or a profile name) would be baked into the events, receipts
# and state projection of the generated fixture.
BUILD_TMP_BASE = Path.home() / ".cache" / "dispatched-binding-fixture-build"
TASK_ID = "dispatched-binding-fixture"
DISPATCH = "dispatch-status"

IP_PATTERN = re.compile(r"\b([0-9]{1,3}\.){3}[0-9]{1,3}\b")
NAME_PATTERN = re.compile(
    r"token-platform|tx-[0-9]|aliyun|rds\.|xhalo|loadgen|47\.106|43\.136"
    r"|172\.16|polis|hermes",
    re.IGNORECASE,
)


def actor(name: str) -> dict:
    return {
        "session_id": f"session-{name}", "dispatch_id": f"dispatch-{name}",
        "process_id": f"process-{name}", "process_start_time": f"start-{name}",
        "boot_generation": "boot-test", "provider": "openai-codex",
        "model": "gpt-6.2-astra", "resolver": "test-resolver",
        "budget_snapshot": {"tokens": 100}, "identity_source": "explicit",
    }


def contract() -> dict:
    return {
        "schema": "task-contract", "version": "v1", "task_id": TASK_ID,
        "title": "Dispatched attempt binding fixture",
        "description": "generic fixture for the legacy status DISPATCHED binding recovery test",
        "execution_state": "PENDING",
        "acceptance_state": "PENDING", "epoch": 0,
        "steps": ["run-step"],
    }


def steps() -> list[dict]:
    return [{
        "step_id": "run-step", "title": "Run step",
        "objective": "execute a generic step",
        "execution_mode": "FLAT",
        "brief_role": {"unit_kind": "deliverable", "terminal": True},
        "work_type": "code", "assigned_level": "L1",
        "inputs": ["input/data.txt"], "outputs": ["output/result.txt"],
        "acceptance": ["output is readable"],
    }]


def fail(reason: str, detail: object = None) -> None:
    print(f"BUILD FAILED: {reason}: {detail!r}", file=sys.stderr)
    sys.exit(1)


def read_events(root: Path) -> list[dict]:
    lines = (root / "runtime" / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def main() -> None:
    BUILD_TMP_BASE.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="dispatched-binding-fixture-", dir=str(BUILD_TMP_BASE))
    root = Path(tmp) / TASK_ID
    try:
        build_fixture(root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_fixture(root: Path) -> None:
    MutationService(root).bootstrap(contract(), steps=steps(), actor=actor("bootstrap"))
    service = GuardedMutationService(root)

    # Emulate the pre-fix writer: a DISPATCHED event never carries a
    # top-level payload.dispatch_id; the dispatch id lives only in the
    # nested attempt binding and in the event identity.
    original_event = mutation_module._event

    def legacy_event(task_id, epoch, kind, payload, actor_value, **kwargs):
        if kind == "DISPATCHED" and isinstance(payload, Mapping):
            payload = {key: value for key, value in payload.items() if key != "dispatch_id"}
        return original_event(task_id, epoch, kind, payload, actor_value, **kwargs)

    mutation_module._event = legacy_event
    try:
        result = service.status("active", actor=actor("status"))
    finally:
        mutation_module._event = original_event
    if result.get("code") not in {None, "OK"} and not result.get("event"):
        fail("STATUS_REJECTED", result)

    # --- shape assertions on the incident ---
    events = read_events(root)
    dispatched = [event for event in events if event.get("event_type") == "DISPATCHED"]
    if len(dispatched) != 1:
        fail("SHAPE_MISMATCH", f"{len(dispatched)} DISPATCHED events")
    event = dispatched[0]
    payload = event.get("payload") or {}
    attempt = payload.get("attempt") or {}
    if ("dispatch_id" in payload
            or attempt.get("dispatch_id") != DISPATCH
            or event.get("actor", {}).get("dispatch_id") != DISPATCH
            or payload.get("legacy_status") != "active"
            or not payload.get("attempt_id")
            or payload.get("attempt_id") != attempt.get("attempt_id")
            or attempt.get("task_id") != TASK_ID):
        fail("SHAPE_MISMATCH", {"payload_keys": sorted(payload), "attempt": attempt})
    attempt_id = payload["attempt_id"]
    readback = readback_runtime(root)
    state = readback["state"]
    if state.get("attempt_id") != attempt_id or "dispatch_id" in state or state.get("execution_state") != "RUNNING":
        fail("SHAPE_MISMATCH", state)
    receipts = sorted(path.name for path in (root / "runtime" / "receipts").glob("*.json"))
    if len(receipts) != 2:
        fail("SHAPE_MISMATCH", receipts)
    bound = [json.loads((root / "runtime" / "receipts" / name).read_text(encoding="utf-8")) for name in receipts]
    # A receipt binds its source event by the content digest of the whole
    # event document (the readback lookup key), not by the event's own
    # ``source_digest`` field.
    event_digest = content_digest(event)
    if not any(item.get("kind") == "execution" and item.get("attempt_id") == attempt_id and item.get("source_digest") == event_digest for item in bound):
        fail("SHAPE_MISMATCH", [(item.get("kind"), item.get("attempt_id"), item.get("source_digest")) for item in bound])

    # --- drift the INDEX projection only ---
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["digests"]["TASK.md"] = "0" * 64
    (root / "INDEX").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
    report = repair_check(root)
    codes = {item["code"] for item in report.get("findings_detail", [])}
    if report.get("source_valid") is not True or "INDEX_DRIFT" not in codes:
        fail("SHAPE_MISMATCH", {"source_valid": report.get("source_valid"), "codes": sorted(codes)})

    # --- replace the fixture directory ---
    if FIXTURE_DIR.exists():
        shutil.rmtree(FIXTURE_DIR)
    FIXTURE_DIR.mkdir(parents=True)
    copied: list[str] = []
    for source in sorted(path for path in root.rglob("*") if path.is_file()):
        relative = source.relative_to(root)
        # The task-local ``tmp/`` and ``cache/`` scratch directories hold a
        # process marker of the build run only; they are not task artifacts.
        if relative.parts[0] in {"tmp", "cache"}:
            continue
        if source.name.endswith(".lock") or source.name.startswith(".task-framework-runtime"):
            continue
        target = FIXTURE_DIR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(str(relative))
    for directory in sorted({p for p in FIXTURE_DIR.rglob("*") if p.is_dir()} | {FIXTURE_DIR}):
        directory.chmod(0o755)
    for path in FIXTURE_DIR.rglob("*"):
        if path.is_file():
            path.chmod(0o644)

    # --- leak scan over the copied fixture ---
    for path in sorted(FIXTURE_DIR.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="strict")
        ip_match = IP_PATTERN.search(text)
        name_match = NAME_PATTERN.search(text)
        if ip_match or name_match:
            fail("LEAK_DETECTED", f"{path.relative_to(FIXTURE_DIR)}: ip={ip_match.group(0) if ip_match else None} name={name_match.group(0) if name_match else None}")

    summary = {
        "task_id": TASK_ID,
        "attempt_id": attempt_id,
        "dispatch_id": DISPATCH,
        "source_digest": event["source_digest"],
        "receipts": receipts,
        "findings": sorted(codes),
        "files": len(copied),
    }
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
