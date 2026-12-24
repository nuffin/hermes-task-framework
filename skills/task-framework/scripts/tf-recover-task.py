#!/usr/bin/env python3
"""Guarded recovery driver for one task root: dry run by default, apply with the literal ``apply``.

    python3 scripts/tf-recover-task.py <task-root> <authorized-root> [apply] [--expect-plan-digest <64 lowercase hex>]

Dry run (read-only): the same ``repair-check`` path as ``scripts/cli.py`` —
``phase2.repair.repair_check`` called directly; the service's ``repair("check")`` is
the same function plus a command envelope — every finding classified with the
guarded-recovery table, and — when ``source_valid`` — a ``repair_fill_plan`` plan
with its ``plan_digest`` and an approval template.  Before the classification the
dry run and the apply share one read-only gate: a journal whose ``operation``
belongs to another guarded writer (``source-rebaseline``) is refused as
``PENDING_FOREIGN_JOURNAL`` (exit 2, no plan, no approval template) — that journal
is its own writer's to finish, and the apply-path ``RECOVERY_REQUIRED`` refusal
carrying the same message routes the same way.  The dry run writes nothing anywhere:
the plan lives in process memory only.  stdout carries exactly one JSON document;
the Chinese summary goes to stderr.  The task's identity is built with every identity
environment variable of this process removed, ``HERMES_MODEL_RESOLVER_ALLOWLIST``
included: a script-path resolver recorded in ``runtime/state.yaml`` is therefore never
executed by this driver (such a task is refused, exit 2).

Apply: check and plan are recomputed in the same process, the approval is built exactly
as the guarded service validates it (``_approval_ok``), the actor is the task's own
dispatch identity from ``runtime/state.yaml`` — never the current process, and refused
(``IDENTITY_UNAVAILABLE``) when ``provider`` or ``model`` is missing there rather than
filled from this machine's config — and the service's ``repair("apply")`` runs once.
Success requires the full readback verification plus a path-level before/after
comparison of the whole scoped tree; a partial write is never reported as success.  The
verification calls ``repair-check`` and ``describe`` through the service, and the
framework's own ``_read`` then writes its advisory active-process marker file under the
task's ``tmp/`` directory; ``tmp/`` is outside every digest, so that file is expected
and is not an unexpected write.

Exit codes: 0 ok (dry run planned, or apply verified; ``nothing-to-do`` when the task
is already healthy), 2 refused or blocked (nothing written; also an unclassified
exception raised before any write, reported as one JSON error document naming the
exception type, without a traceback), 1 apply ran but the verification is incomplete
(also an unclassified exception after a write), 3 usage error.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Mapping

FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRAMEWORK_ROOT))

from phase2.mutation import MutationRejected  # noqa: E402
from phase2.repository import RepositoryPolicyError  # noqa: E402
from phase2.repair import _JOURNAL, _RECOVERY, _RECOVERY_HISTORY, _foreign_journal_refusal, repair_check, repair_fill_plan  # noqa: E402
from phase2.runtime import PathSecurityError, RuntimeIntegrityError, assert_safe_path  # noqa: E402
from phase2.validator import content_digest  # noqa: E402
from phase3.cli import _actor  # noqa: E402
from phase3.service import GuardedMutationService, Phase3Error, invoke  # noqa: E402
from schema.core import parse_yaml  # noqa: E402
from symlink_policy import audit_task  # noqa: E402

EXIT_OK = 0
EXIT_VERIFY_FAILED = 1
EXIT_REFUSED = 2
EXIT_USAGE = 3

# A file the INDEX covers that was modified within this window means a writer
# is still active in the task tree: recovery during a write is what left this
# tool's subjects in recovery in the first place, so the precheck refuses until
# the writers stop or the caller confirms explicitly.
RECENT_WRITES_WINDOW_S = 30

# Finding codes of `repair-check` that the classifier table routes to guarded `repair-apply`.
REPAIRABLE_CODES = frozenset({"INDEX_DRIFT", "PROJECTION_MANIFEST_DRIFT", "RECOVERY_PRESENT", "JOURNAL_PRESENT"})
# `RECOVERY_REQUIRED` is what `repair-check` records when a marker/journal does not read as a
# validated v1 record (source_valid false): no manual path exists.
SOURCE_INVALID_CODES = frozenset({"RECOVERY_REQUIRED"})
# Message shapes of a legacy-format task: an in-place rebuild, not a recovery.
LEGACY_MESSAGES = ("$.execution_mode", "unknown field(s)", "invalid evidence binding")
# "canonical event stream is empty" surfaces as a plan with system writes but no receipt.
REQUIRED_IDENTITY_FIELDS = ("session_id", "process_id", "process_start_time", "boot_generation")
OPTIONAL_IDENTITY_FIELDS = ("provider", "model", "resolver", "dispatch_id")
# provider/model must come from the task itself: a missing one is a refusal, never this machine's config.
PROVENANCE_IDENTITY_FIELDS = ("provider", "model")
# Environment `build_identity` falls back to; scrubbed while the task's own identity is built.
# `HERMES_MODEL_RESOLVER_ALLOWLIST` is scrubbed as well: a script-path resolver recorded in the
# task's state.yaml must never run merely because this process happens to allowlist it.
IDENTITY_ENV_KEYS = (
    "HERMES_SESSION_ID", "HERMES_DISPATCH_ID", "HERMES_PROCESS_ID", "HERMES_PROCESS_START_TIME",
    "HERMES_BOOT_GENERATION", "HERMES_MODEL_RESOLVER", "HERMES_RUNTIME_MODEL", "HERMES_CURRENT_MODEL",
    "HERMES_MODEL", "HERMES_INFERENCE_MODEL", "HERMES_RUNTIME_PROVIDER", "HERMES_CURRENT_PROVIDER",
    "HERMES_INFERENCE_PROVIDER", "HERMES_HOME", "HERMES_MODEL_RESOLVER_ALLOWLIST",
)

ROUTE_REPAIR = "guarded-repair-apply"
ROUTE_SOURCE_INVALID = "source-invalid-no-manual-path"
ROUTE_LEGACY = "legacy-in-place-rebuild"
ROUTE_FRAMEWORK_FIX = "framework-fix-with-exact-fixture"
ROUTE_EVENT_STREAM = "event-stream-empty-blocked"
ROUTE_NOT_AUTHORIZED = "not-authorized"
ROUTE_STALE_PLAN = "plan-stale-rerun-dry-run"
ROUTE_RECENT_WRITES = "recent-writes-stop-writers"
ROUTE_FOREIGN_JOURNAL = "foreign-journal-open"

ROUTE_TEXT = {
    ROUTE_REPAIR: "可修：走受保护 repair-apply（本工具带 apply 执行）。",
    ROUTE_SOURCE_INVALID: (
        "source_valid 为假：没有手工恢复路径。不要手改或删除 needs_recovery.json、.mutation-journal.json、"
        "回执或 .mutation-recovery-history.jsonl；下一步用 describe 和 source-rebaseline 只读复查。"
    ),
    ROUTE_LEGACY: "不是恢复：任务格式早于简报模式，需要原地重建（task-legacy-upgrade-repair）；该写入器未实现时停下报告。",
    ROUTE_FRAMEWORK_FIX: "不在可修范围：需要框架修复，附本任务的精确工件样本；绝不手工清理。",
    ROUTE_EVENT_STREAM: "规范事件流为空：没有可绑定回执的源事件；阻断，报告，不做任何写入。",
    ROUTE_NOT_AUTHORIZED: "任务目录不在授权根之内，或路径上有符号链接；拒绝，零写入。",
    ROUTE_STALE_PLAN: "任务在演练之后被改动，计划摘要已过期；重新演练，再带新的摘要执行。",
    ROUTE_RECENT_WRITES: (
        "任务树里还有别的写入者在改 INDEX 收录的文件（队列守护、心跳、簿记）；先停掉它们，"
        "或确认无碍后带 --quiet-confirmed 再跑。恢复与任何 apply 期间，其它写入者必须停。"
    ),
    ROUTE_FOREIGN_JOURNAL: (
        "日志属于另一个受保护写手（如 source-rebaseline）；按消息里的续写命令续写，"
        "不要手清标记、日志或恢复历史。"
    ),
}

HINT_SOURCE_INVALID = (
    "只读复查：python3 scripts/cli.py --root <任务目录> --authorized-root <授权根> describe；"
    "describe 报 SOURCE_DRIFT 时：python3 scripts/cli.py --root <任务目录> --authorized-root <授权根> "
    "source-rebaseline（不带 --apply，只读）。"
)
HINT_EVENT_STREAM = "只读复查 describe 与 repair-check，把发现项代码原样报告；不要手工补事件或回执。"
HINT_LEGACY = "停下报告；不要用旧分支的运行时去跑当前任务，也不要把它当成升级操作。"
HINT_FRAMEWORK_FIX = "停下报告：带上发现项代码与本任务的精确工件样本，走框架修复流程。"


class Refusal(Exception):
    """A closed refusal: nothing has been written."""

    def __init__(self, code: str, message: str, route: str, hint: str = "", finding: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.route = route
        self.hint = hint
        self.finding = dict(finding) if finding else None

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "route": self.route,
                "route_text": ROUTE_TEXT.get(self.route, self.route), "next_command_hint": self.hint,
                "finding": self.finding}


class _Parser(argparse.ArgumentParser):
    """argparse that answers a usage error with exit code 3 and a Chinese message."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        print(f"用法错误：{message}", file=sys.stderr)
        self.exit(EXIT_USAGE)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = _Parser(prog="tf-recover-task.py", description="任务框架受保护恢复驱动：默认演练（只读），带 apply 才执行。")
    parser.add_argument("task_root", help="任务目录（必须位于授权根之内）")
    parser.add_argument("authorized_root", help="授权根（任务根目录，例如 tasks/）")
    parser.add_argument("mode", nargs="?", choices=["apply"], help="写成字面量 apply 才执行；省略为演练")
    parser.add_argument("--expect-plan-digest", default=None, help="演练记下的 plan_digest（64 位小写十六进制）；执行时重新算出的摘要必须等于它")
    parser.add_argument("--quiet-confirmed", action="store_true",
                        help="预检发现最近 30 秒内有 INDEX 收录文件被改过时，仍显式确认继续；不带则拒绝（零写入）")
    args = parser.parse_args(argv)
    if args.expect_plan_digest is not None:
        if args.mode != "apply":
            parser.error("--expect-plan-digest 只能和 apply 一起用")
        if re.fullmatch(r"[0-9a-f]{64}", args.expect_plan_digest) is None:
            parser.error("--expect-plan-digest 必须是 64 位小写十六进制")
    return args


def _read_bytes(path: Path, root: Path) -> bytes | None:
    """Read one control file under the repo's path rule; None when absent."""
    assert_safe_path(path, root=root, allow_missing=True, require_regular=True)
    if not path.exists():
        return None
    assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
    return path.read_bytes()


def _authorize(task_raw: Path, authorized_raw: Path) -> tuple[Path, Path]:
    """The task root must be a real directory inside the authorized root, judged by the repo's own path rule."""
    try:
        assert_safe_path(authorized_raw, allow_missing=False)
        assert_safe_path(task_raw, root=authorized_raw, allow_missing=False)
    except PathSecurityError as exc:
        raise Refusal("TARGET_NOT_AUTHORIZED", f"任务目录必须位于授权根之内，且两级路径上都不能有符号链接：{exc}", ROUTE_NOT_AUTHORIZED) from exc
    if not authorized_raw.is_dir():
        raise Refusal("TARGET_NOT_AUTHORIZED", "授权根必须是真实目录。", ROUTE_NOT_AUTHORIZED)
    if not task_raw.is_dir():
        raise Refusal("TARGET_NOT_AUTHORIZED", "任务目录必须是真实目录。", ROUTE_NOT_AUTHORIZED)
    return task_raw.resolve(), authorized_raw.resolve()


def _symlink_audit(task: Path) -> dict[str, Any]:
    """Informational whole-tree link audit: the repo's one implementation (``symlink_policy.audit_task``,
    which ``scripts/task_symlink_policy.py::inspect_task`` wraps without the progress switch)."""
    report = audit_task(task, progress=None)
    return {"ok": bool(report["ok"]), "counts": dict(report["counts"]), "scanned": int(report["scanned"]),
            "rejected_paths": [entry["path"] for entry in report["rejected"]]}


def _recent_writer_precheck(task: Path) -> list[str]:
    """INDEX 收录的文件里，最近 RECENT_WRITES_WINDOW_S 秒内被改过的相对路径。

    只读：只 stat，不读内容。INDEX 缺失或不可读时返回空表（那一列交给 repair-check
    与 describe 去判），预检本身绝不阻塞在一个更深的损坏上。
    """
    raw = _read_bytes(task / "INDEX", task)
    if raw is None:
        return []
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    entries = value.get("entries") if isinstance(value, Mapping) else None
    if not isinstance(entries, list):
        return []
    now = time.time()
    recent: list[str] = []
    for relative in entries:
        if not isinstance(relative, str):
            continue
        try:
            info = (task / relative).stat()
        except OSError:
            continue
        if now - info.st_mtime <= RECENT_WRITES_WINDOW_S:
            recent.append(relative)
    return sorted(recent)


@contextmanager
def _scrubbed_environment():
    """Drop the identity environment so the task's own identity cannot be mixed with this process's."""
    saved = {key: os.environ.pop(key) for key in IDENTITY_ENV_KEYS if key in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def _dispatch_identity(task: Path) -> tuple[dict[str, Any], str]:
    """The task's own dispatch identity from runtime/state.yaml: attempt.actor, else identity."""
    state_path = task / "runtime" / "state.yaml"
    try:
        raw = _read_bytes(state_path, task)
        state = parse_yaml(raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise Refusal("IDENTITY_UNAVAILABLE", f"读不到任务的 runtime/state.yaml：{exc}", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX) from exc
    if not isinstance(state, dict):
        raise Refusal("IDENTITY_UNAVAILABLE", "任务的 runtime/state.yaml 不是一个对象。", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX)
    attempt = state.get("attempt")
    actor = attempt.get("actor") if isinstance(attempt, dict) else None
    source = "runtime/state.yaml:attempt.actor"
    if not isinstance(actor, dict):
        actor = state.get("identity")
        source = "runtime/state.yaml:identity"
    if not isinstance(actor, dict):
        raise Refusal("IDENTITY_UNAVAILABLE", "任务的 runtime/state.yaml 里没有派发身份（attempt.actor / identity）。", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX)
    fields = {key: actor.get(key) for key in (*REQUIRED_IDENTITY_FIELDS, *OPTIONAL_IDENTITY_FIELDS)}
    missing = [key for key in REQUIRED_IDENTITY_FIELDS if not isinstance(fields.get(key), str) or not fields[key]]
    if missing:
        raise Refusal("IDENTITY_UNAVAILABLE", "任务的派发身份缺少字段：" + "、".join(missing), ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX)
    missing_provenance = [key for key in PROVENANCE_IDENTITY_FIELDS if not isinstance(fields.get(key), str) or not fields[key]]
    if missing_provenance:
        raise Refusal("IDENTITY_UNAVAILABLE", "任务的派发身份缺少 " + "、".join(missing_provenance)
                      + "；不从本机配置回退，拒绝。", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX)
    return fields, source


def _build_actor(task: Path, fields: Mapping[str, Any]) -> dict[str, Any]:
    """Build the identity with phase3.cli._actor from the task's fields only."""
    args = argparse.Namespace(
        root=task, session_id=fields["session_id"], dispatch_id=fields.get("dispatch_id"),
        process_id=fields["process_id"], process_start_time=fields["process_start_time"],
        boot_generation=fields["boot_generation"], provider=fields.get("provider"),
        model=fields.get("model"), resolver=fields.get("resolver"),
    )
    try:
        with _scrubbed_environment():
            actor = _actor(args)
    except (TypeError, ValueError, OSError) as exc:
        raise Refusal("IDENTITY_UNAVAILABLE", f"按任务自身的派发身份构造身份失败：{exc}", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX) from exc
    for key in (*REQUIRED_IDENTITY_FIELDS, *PROVENANCE_IDENTITY_FIELDS):
        if actor.get(key) != fields[key]:
            raise Refusal("IDENTITY_MISMATCH", f"构造出的身份 {key} 与任务记录不一致，拒绝。", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX)
    return dict(actor)


def _route_for_phase3_error(code: str) -> str:
    """Route a service identity error by its code: a construction failure is a path
    question (``TARGET_NOT_AUTHORIZED``); an ``IDENTITY_*`` failure is a fixture
    question — the task's recorded identity is the thing to fix, never a path."""
    if code == "TARGET_NOT_AUTHORIZED":
        return ROUTE_NOT_AUTHORIZED
    return ROUTE_FRAMEWORK_FIX


def _route_for_finding(finding: Mapping[str, Any]) -> str | None:
    code = finding.get("code")
    message = str(finding.get("message", ""))
    if code in REPAIRABLE_CODES:
        return ROUTE_REPAIR
    if code in SOURCE_INVALID_CODES:
        return ROUTE_SOURCE_INVALID
    if any(marker in message for marker in LEGACY_MESSAGES):
        return ROUTE_LEGACY
    return ROUTE_FRAMEWORK_FIX


def _classify(findings: list[Mapping[str, Any]], source_valid: bool) -> tuple[list[dict[str, Any]], Refusal | None]:
    """Classify every finding with the table; return the first closed refusal, if any."""
    classification: list[dict[str, Any]] = []
    refusal: Refusal | None = None
    for finding in findings:
        route = _route_for_finding(finding) or ROUTE_FRAMEWORK_FIX
        classification.append({**finding, "route": route, "route_text": ROUTE_TEXT[route], "repairable": route == ROUTE_REPAIR})
        if refusal is None and route in {ROUTE_LEGACY, ROUTE_FRAMEWORK_FIX}:
            hint = HINT_LEGACY if route == ROUTE_LEGACY else HINT_FRAMEWORK_FIX
            refusal = Refusal(str(finding.get("code")), f"发现项不在可修范围：{finding.get('code')}: {finding.get('message')}", route, hint, finding)
        if refusal is None and route == ROUTE_SOURCE_INVALID:
            refusal = Refusal(str(finding.get("code")), f"source_valid 为假：{finding.get('code')}: {finding.get('message')}", route, HINT_SOURCE_INVALID, finding)
    if refusal is None and not source_valid:
        refusal = Refusal("RECOVERY_REQUIRED", "source_valid 为假：恢复事实不完整，不出任何写入计划。", ROUTE_SOURCE_INVALID, HINT_SOURCE_INVALID)
    return classification, refusal


def _foreign_journal_gate(task: Path) -> Refusal | None:
    """``repair-apply``/``reindex-apply`` never take over another guarded write's open journal.

    The framework's own refusal (``phase2.repair._foreign_journal_refusal``) is the single
    judgment: a journal whose ``operation`` belongs to another guarded writer (``source-
    rebaseline`` today) is that writer's own to finish; journals without an ``operation`` —
    the seeded and pre-1.6 shapes — keep the ordinary classification.  Read-only; the dry
    run and the apply share it, before any plan is built.
    """
    try:
        refusal = _foreign_journal_refusal(task)
    except PathSecurityError as exc:
        raise Refusal("PATH_ESCAPE", f"恢复日志路径未通过仓库链接规矩：{exc}", ROUTE_NOT_AUTHORIZED) from exc
    if refusal is None:
        return None
    message = str(refusal.get("message", ""))
    finding = {"code": "PENDING_FOREIGN_JOURNAL", "path": _JOURNAL, "message": message,
               "journal": refusal.get("journal")}
    return Refusal("PENDING_FOREIGN_JOURNAL", message, ROUTE_FOREIGN_JOURNAL,
                   str(refusal.get("next_command", "")), finding)


def _approval_template(plan: Mapping[str, Any], service_actor: Mapping[str, Any]) -> dict[str, Any]:
    """Exactly the keys `_approval_ok` requires, bound to the plan and the task's identity."""
    return {
        "approved": True,
        "plan_digest": plan["plan_digest"],
        "actor_identity_digest": content_digest(dict(service_actor)),
        "authorized_root": plan["authorized_root"],
        "scope": plan["scope"],
    }


def _stat_tree(task: Path, paths: Iterable[str]) -> dict[str, tuple[int, int]]:
    """size and mtime_ns of every scoped file the check report listed; no content is read."""
    values: dict[str, tuple[int, int]] = {}
    for relative in paths:
        try:
            info = (task / relative).stat()
        except OSError:
            continue
        values[relative] = (info.st_size, info.st_mtime_ns)
    return values


def _is_new_receipt(path: str) -> bool:
    return path.startswith("runtime/receipts/") and path.endswith(".json")


def _tree_diff(before: Mapping[str, tuple[int, int]], after: Mapping[str, tuple[int, int]], allowed_changed: Iterable[str]) -> dict[str, Any]:
    """Path-level before/after comparison of the whole scoped tree.

    Only the plan's declared write set may change, nothing may disappear, and the only
    additions are new receipts.  Markers, the recovery history, lock files and ``tmp/`` are not
    in the check report's file list (the framework's own scope rule), so they are verified by
    their own checks and never appear here.
    """
    allowed = set(allowed_changed)
    removed = sorted(set(before) - set(after))
    added = sorted(set(after) - set(before))
    changed = sorted(path for path in set(before) & set(after) if before[path] != after[path])
    added_unexpected = [path for path in added if not _is_new_receipt(path)]
    changed_unexpected = [path for path in changed if path not in allowed]
    return {
        "files_before": len(before), "files_after": len(after), "allowed_changed": sorted(allowed),
        "removed": removed, "added": added, "changed": changed,
        "added_unexpected": added_unexpected, "changed_unexpected": changed_unexpected,
        "ok": not removed and not added_unexpected and not changed_unexpected,
    }


def _snapshot_before(task: Path, scoped_paths: Iterable[str]) -> dict[str, Any]:
    receipts_dir = task / "runtime" / "receipts"
    receipts: dict[str, str] = {}
    if receipts_dir.is_dir():
        for path in sorted(receipts_dir.glob("*.json")):
            raw = _read_bytes(path, task)
            if raw is not None:
                receipts[path.name] = content_digest(raw)
    return {
        "markers": {name: _read_bytes(task / name, task) for name in (_RECOVERY, _JOURNAL)},
        "history": _read_bytes(task / _RECOVERY_HISTORY, task) or b"",
        "receipts": receipts,
        "tree": _stat_tree(task, scoped_paths),
    }


def _tree_touched(task: Path, before: Mapping[str, Any]) -> bool:
    """Did the apply write any recovery fact? The journal/history always change first."""
    for name in (_RECOVERY, _JOURNAL):
        if _read_bytes(task / name, task) != before["markers"][name]:
            return True
    if (_read_bytes(task / _RECOVERY_HISTORY, task) or b"") != before["history"]:
        return True
    receipts_dir = task / "runtime" / "receipts"
    names = {path.name for path in receipts_dir.glob("*.json")} if receipts_dir.is_dir() else set()
    return bool(names - set(before["receipts"]))


def _history_check(before_bytes: bytes, after_bytes: bytes, markers_before: Mapping[str, bytes | None]) -> dict[str, Any]:
    """The history must grow by exactly the pre-apply marker/journal bytes appended as before-apply."""
    before_lines = before_bytes.splitlines() if before_bytes else []
    after_lines = after_bytes.splitlines() if after_bytes else []
    prefix_ok = after_bytes.startswith(before_bytes)
    new_lines = after_lines[len(before_lines):] if prefix_ok else []
    entries: list[dict[str, Any]] = []
    for line in new_lines:
        try:
            value = json.loads(line)
        except (TypeError, ValueError):
            entries.append({"stage": None, "path": None})
            continue
        entries.append(value if isinstance(value, dict) else {"stage": None, "path": None})
    before_apply = [entry for entry in entries if entry.get("stage") == "before-apply"]
    before_clear = [entry for entry in entries if entry.get("stage") == "before-clear"]
    unknown = len(entries) - len(before_apply) - len(before_clear)

    def _decoded(entry: Mapping[str, Any]) -> bytes:
        try:
            return base64.b64decode(str(entry.get("raw_base64", "")), validate=True)
        except (ValueError, TypeError):
            return b""

    appended_old = all(
        isinstance(entry.get("path"), str)
        and markers_before.get(str(entry["path"])) is not None
        and _decoded(entry) == markers_before[str(entry["path"])]
        for entry in before_apply
    ) and all(
        entry.get("path") == _JOURNAL and content_digest(_decoded(entry)) == entry.get("raw_digest")
        for entry in before_clear
    )
    present = {name for name, raw in markers_before.items() if raw is not None}
    appended_paths = {str(entry["path"]) for entry in before_apply if isinstance(entry.get("path"), str)}
    if present:
        ok = prefix_ok and bool(new_lines) and unknown == 0 and appended_old and appended_paths == present
    else:
        ok = prefix_ok and not new_lines  # nothing to preserve: the history must be untouched
    return {"before_lines": len(before_lines), "after_lines": len(after_lines), "prefix_unchanged": prefix_ok,
            "markers_present_before": sorted(present), "appended_before_apply": sorted(appended_paths),
            "appended_before_clear": len(before_clear), "unknown_lines": unknown, "appended_old_content": appended_old, "ok": ok}


def _verify(service: GuardedMutationService, task: Path, before: Mapping[str, Any], result: Mapping[str, Any],
             allowed_changed: Iterable[str] = ()) -> dict[str, Any]:
    verification: dict[str, Any] = {}
    verification["service_ok_and_readback"] = result.get("ok") is True and result.get("readback") is True
    verification["markers_gone"] = all(_read_bytes(task / name, task) is None for name in (_RECOVERY, _JOURNAL))
    verification["history"] = _history_check(before["history"], _read_bytes(task / _RECOVERY_HISTORY, task) or b"", before["markers"])
    changed = [name for name, digest in before["receipts"].items()
               if (lambda raw: raw is None or content_digest(raw) != digest)(_read_bytes(task / "runtime" / "receipts" / name, task))]
    verification["receipts_checked"] = len(before["receipts"])
    verification["receipts_unchanged"] = not changed
    verification["receipts_changed"] = changed
    recheck = invoke(service, "repair-check")
    verification["repair_check_findings"] = list(recheck.get("findings_detail", []))
    verification["repair_check_clean"] = recheck.get("findings_detail") == [] and recheck.get("valid") is True
    # Path-level comparison of the two check reports' file lists: markers, the recovery history, lock
    # files and tmp/ are excluded by the framework itself and are covered by their own checks.
    verification["tree_diff"] = _tree_diff(before.get("tree") or {}, _stat_tree(task, recheck.get("files") or []), allowed_changed)
    described = invoke(service, "describe")
    verification["describe_readback"] = described.get("readback") is True and described.get("code") == "OK"
    verification["describe_code"] = described.get("code")
    # The only additions allowed are new receipts, and they must be exactly the receipt the
    # result names (a replay names the original receipt and must add nothing).
    receipt = result.get("receipt") if isinstance(result.get("receipt"), Mapping) else None
    expected_new: set[str] = set()
    if result.get("replayed") is not True and receipt is not None:
        path = f"runtime/receipts/{receipt.get('receipt_id')}.json"
        # A receipt that was already on disk under that exact name is reused, not added:
        # finishing an interrupted apply against a pre-attempt-id receipt keeps the base
        # name (phase2.repair._plan_receipt_path / _apply_plan) and writes no new file.
        if path.rsplit("/", 1)[-1] not in (before.get("receipts") or {}):
            expected_new = {path}
    verification["expected_new_receipts"] = sorted(expected_new)
    verification["receipt_added_matches"] = set(verification["tree_diff"]["added"]) == expected_new
    verification["all_passed"] = all(verification[key] for key in (
        "service_ok_and_readback", "markers_gone", "receipts_unchanged", "repair_check_clean", "describe_readback",
    )) and verification["history"]["ok"] and verification["tree_diff"]["ok"] and verification["receipt_added_matches"]
    return verification


def _result_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("ok", "code", "mode", "command", "exit_code", "message", "plan_digest", "write_set", "system_set",
            "mutation_applied", "readback", "replayed", "snapshot_id", "recovery_cleared", "recovery_history_digest",
            "pre_digest", "post_digest", "receipt", "evidence", "exception")
    return {key: result[key] for key in keys if key in result}


def _refusal_for_result(result: Mapping[str, Any]) -> Refusal:
    code = str(result.get("code", "BLOCKED"))
    message = str(result.get("message", ""))
    if "canonical event stream is empty" in message:
        return Refusal(code, "规范事件流为空：没有可绑定回执的源事件。", ROUTE_EVENT_STREAM, HINT_EVENT_STREAM)
    if code == "CAS_CONFLICT":
        return Refusal(code, "任务在演练之后被改动（CAS 冲突），计划摘要已过期：" + message, ROUTE_STALE_PLAN, "重新演练，再带新的 plan_digest 执行。")
    if code == "RECOVERY_REQUIRED" and "never take over another guarded write's journal" in message:
        # The framework refused to take over another guarded writer's open journal:
        # not a source-invalid state; the same foreign-journal route as the dry run.
        return Refusal(code, "服务拒绝：" + message, ROUTE_FOREIGN_JOURNAL)
    if code in {"RECOVERY_REQUIRED", "SCHEMA_INVALID", "NOT_IMPLEMENTED"}:
        return Refusal(code, "服务拒绝：" + message, ROUTE_SOURCE_INVALID, HINT_SOURCE_INVALID)
    return Refusal(code, "服务拒绝：" + message, ROUTE_NOT_AUTHORIZED)


def _summary_lines(output: Mapping[str, Any]) -> list[str]:
    lines = [f"tf-recover-task {'执行' if output['mode'] == 'apply' else '演练'}｜任务：{output.get('task_root')}｜授权根：{output.get('authorized_root')}"]
    check = output.get("check") or {}
    findings = check.get("findings") or []
    if findings:
        counts: dict[str, int] = {}
        for finding in findings:
            counts[str(finding.get("code"))] = counts.get(str(finding.get("code")), 0) + 1
        lines.append("发现项 " + "、".join(f"{code}×{count}" for code, count in sorted(counts.items())) + f"；source_valid={'真' if check.get('source_valid') else '假'}")
    elif check:
        lines.append("没有发现项；source_valid=" + ('真' if check.get('source_valid') else '假'))
    audit = output.get("symlink_audit")
    if audit and not audit.get("ok"):
        lines.append("警告：任务树内有被仓库链接规矩拒绝的符号链接 " + "、".join(audit.get("rejected_paths", [])) + "（见 symlink-check）")
    recent = output.get("recent_writes") or []
    if recent:
        confirmed = "已带 --quiet-confirmed 确认" if output.get("recent_writes_confirmed") else "未确认（已拒绝）"
        lines.append(f"预检：最近 {output.get('recent_writes_window_s')} 秒内有 {len(recent)} 个 INDEX 收录文件被改过（{confirmed}）。")
    plan = output.get("plan")
    if plan:
        lines.append(f"计划：写入 {len(plan.get('write_set', []))} 项、系统写入 {len(plan.get('system_set', []))} 项；plan_digest={output.get('plan_digest')}")
    refusal = output.get("refusal")
    if refusal:
        lines.append(f"拒绝 [{refusal['code']}] {refusal['message']}")
        lines.append("该找哪类工作：" + refusal["route_text"])
        if refusal.get("next_command_hint"):
            lines.append("下一步：" + refusal["next_command_hint"])
    apply = output.get("apply")
    if apply:
        verification = apply.get("verification") or {}
        failed = [key for key, value in verification.items()
                  if key != "all_passed" and (value is False or (isinstance(value, dict) and value.get("ok") is False))]
        lines.append("核对：" + ("全部通过" if verification.get("all_passed") else "未全过：" + "、".join(failed)))
        lines.append("提醒：核对时调用的 describe 会让框架在任务 tmp/ 目录下写一个建议性的活动进程标记文件；tmp/ 不进任何摘要，属正常现象。")
    error = output.get("error")
    if error:
        lines.append(f"未归类异常（{error.get('exception_type')}）：{error.get('message')}")
    lines.append(f"结论：{output.get('decision')}；退出码 {output.get('exit_code')}。")
    return lines


def _finish(output: dict[str, Any], decision: str, exit_code: int, refusal: Refusal | None = None) -> int:
    output["decision"] = decision
    output["exit_code"] = exit_code
    output["ok"] = exit_code == EXIT_OK
    output["refusal"] = refusal.as_dict() if refusal else None
    print(json.dumps(output, ensure_ascii=False, sort_keys=True, indent=2, default=str))
    for line in _summary_lines(output):
        print(line, file=sys.stderr)
    return exit_code


class _Progress:
    """What the apply path has done so far; the outer guard needs it to tell exit 2 from exit 1."""

    def __init__(self) -> None:
        self.task: Path | None = None
        self.before: Mapping[str, Any] | None = None
        self.apply_called = False


def _unclassified(output: dict[str, Any], exc: BaseException, progress: _Progress) -> int:
    """An exception no branch classified: exit 2 with one JSON error document and no traceback.

    Once the apply was called the tree decides: any recovery fact written means exit 1 (the
    apply ran, the verification is incomplete); a provably untouched tree is still exit 2.
    """
    written = False
    if progress.apply_called:
        written = True
        if progress.task is not None and progress.before is not None:
            try:
                written = _tree_touched(progress.task, progress.before)
            except Exception:  # noqa: BLE001 - zero writes cannot be proven after apply: treat as written
                written = True
    output["error"] = {"kind": "unclassified-exception-after-write" if written else "unclassified-exception",
                       "exception_type": type(exc).__name__, "message": str(exc)}
    if written:
        output["mutation_applied"] = True
        return _finish(output, "verify-failed", EXIT_VERIFY_FAILED)
    return _finish(output, "refused", EXIT_REFUSED)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output: dict[str, Any] = {
        "tool": "tf-recover-task", "schema": "tf-recover-task-report", "version": "v1",
        "mode": "apply" if args.mode == "apply" else "dry-run",
        "mutation_applied": False, "plan": None, "plan_digest": None, "approval_template": None, "apply": None,
        "error": None,
    }
    progress = _Progress()
    try:
        return _run(args, output, progress)
    except Refusal as refusal:  # every branch handles its own; this is the net
        return _finish(output, "refused", EXIT_REFUSED, refusal)
    except Exception as exc:  # noqa: BLE001 - the unclassified-exception guard
        return _unclassified(output, exc, progress)


def _run(args: argparse.Namespace, output: dict[str, Any], progress: _Progress) -> int:
    try:
        task, authorized = _authorize(Path(args.task_root).expanduser(), Path(args.authorized_root).expanduser())
    except Refusal as refusal:
        return _finish(output, "refused", EXIT_REFUSED, refusal)
    output["task_root"], output["authorized_root"] = str(task), str(authorized)
    progress.task = task
    try:
        output["symlink_audit"] = _symlink_audit(task)
    except (OSError, RuntimeError, ValueError) as exc:
        return _finish(output, "refused", EXIT_REFUSED, Refusal("PATH_ESCAPE", f"任务树符号链接审计失败：{exc}", ROUTE_NOT_AUTHORIZED))
    try:
        service = GuardedMutationService(task, authorized_root=authorized)
    except Phase3Error as exc:
        return _finish(output, "refused", EXIT_REFUSED, Refusal(exc.code, str(exc), ROUTE_NOT_AUTHORIZED))

    # Precheck before the dry run and before the apply: while another writer is
    # touching INDEXed files, planning or repairing races that exact writer (the
    # 2026-12-23 resume failure was a heartbeat written inside the readback
    # window).  Read-only; refuses with zero writes unless --quiet-confirmed.
    recent = _recent_writer_precheck(task)
    output["recent_writes_window_s"] = RECENT_WRITES_WINDOW_S
    output["recent_writes"] = recent
    output["recent_writes_confirmed"] = bool(args.quiet_confirmed)
    if recent and not args.quiet_confirmed:
        named = "、".join(recent[:20]) + (f"（另 {len(recent) - 20} 个）" if len(recent) > 20 else "")
        return _finish(output, "refused", EXIT_REFUSED, Refusal(
            "RECENT_WRITES",
            f"任务树内有 INDEX 收录的文件在最近 {RECENT_WRITES_WINDOW_S} 秒内被改过：{named}。"
            "先停掉任务树里的其它写入者，或确认后带 --quiet-confirmed 重跑。",
            ROUTE_RECENT_WRITES))

    # The check the `repair-check` CLI path runs (`GuardedMutationService.repair("check")` is this same
    # `repair_check(root)` plus command/exit_code).  Its exact report feeds the plan, so the plan's
    # `source_report_digest` is the one the apply CAS compares against a fresh check.
    report = repair_check(task)
    findings = list(report.get("findings_detail", []))
    output["check"] = {key: report.get(key) for key in ("valid", "source_valid", "snapshot_id", "root_digest", "contract_digest", "canonical_snapshot_digest")}
    output["check"]["findings"] = findings
    # The dry run and the apply share this gate: an open journal of another guarded writer
    # is that writer's own to finish — no classification, no plan, no approval template.
    foreign = _foreign_journal_gate(task)
    if foreign is not None:
        output["classification"] = []
        return _finish(output, "refused", EXIT_REFUSED, foreign)
    classification, refusal = _classify(findings, bool(report.get("source_valid")))
    output["classification"] = classification
    if refusal:
        return _finish(output, "refused", EXIT_REFUSED, refusal)
    if not findings:
        return _finish(output, "nothing-to-do", EXIT_OK)

    try:
        fields, identity_source = _dispatch_identity(task)
        service_actor = service._identity(_build_actor(task, fields))
    except Refusal as refusal:
        return _finish(output, "refused", EXIT_REFUSED, refusal)
    except Phase3Error as exc:
        route = _route_for_phase3_error(str(exc.code))
        hint = HINT_FRAMEWORK_FIX if route == ROUTE_FRAMEWORK_FIX else ""
        return _finish(output, "refused", EXIT_REFUSED, Refusal(exc.code, str(exc), route, hint))
    output["actor"] = {key: service_actor.get(key) for key in (*REQUIRED_IDENTITY_FIELDS, *OPTIONAL_IDENTITY_FIELDS, "identity_source", "task_root", "identity_id")}
    output["actor"]["source"] = identity_source

    try:
        plan = repair_fill_plan(task, report, authorized_root=authorized)
    except (OSError, RuntimeIntegrityError, ValueError, TypeError, KeyError) as exc:
        return _finish(output, "refused", EXIT_REFUSED, Refusal("BLOCKED", f"出计划失败：{exc}", ROUTE_FRAMEWORK_FIX, HINT_FRAMEWORK_FIX))
    if plan.get("plan_digest") is None or plan.get("ok") is False:
        return _finish(output, "refused", EXIT_REFUSED, Refusal(str(plan.get("code", "BLOCKED")), str(plan.get("message", "计划不可用")), ROUTE_NOT_AUTHORIZED))
    output["plan"], output["plan_digest"] = plan, plan["plan_digest"]
    if (plan["write_set"] or plan["system_set"]) and not any(item["action"] == "record-receipt" for item in plan["system_set"]):
        return _finish(output, "refused", EXIT_REFUSED, Refusal("EVENT_STREAM_EMPTY", "规范事件流为空：计划有写入但没有可记录的回执源事件。", ROUTE_EVENT_STREAM, HINT_EVENT_STREAM))
    if not plan["write_set"] and not plan["system_set"]:
        return _finish(output, "nothing-to-do", EXIT_OK)
    approval = _approval_template(plan, service_actor)
    output["approval_template"] = approval
    if args.mode != "apply":
        return _finish(output, "plan-ready", EXIT_OK)

    if args.expect_plan_digest is not None and args.expect_plan_digest != plan["plan_digest"]:
        return _finish(output, "refused", EXIT_REFUSED, Refusal("PLAN_DIGEST_MISMATCH", "--expect-plan-digest 与重新算出的 plan_digest 不一致，一个字不写。", ROUTE_STALE_PLAN, "重新演练，记下新的摘要再执行。"))

    allowed_changed = [str(item["path"]) for item in plan["write_set"]]
    before = _snapshot_before(task, report.get("files") or [])
    progress.before = before
    progress.apply_called = True
    try:
        result = service.repair("apply", plan=plan, plan_digest=plan["plan_digest"], approval=approval, actor=service_actor)
    except (Phase3Error, MutationRejected, RepositoryPolicyError, RuntimeIntegrityError, PathSecurityError, OSError, ValueError, KeyError, TypeError) as exc:
        result = {"ok": False, "code": getattr(exc, "code", "BLOCKED"), "message": str(exc), "mutation_applied": False,
                  "readback": False, "exception": type(exc).__name__}
    if result.get("ok") is not True:
        touched = _tree_touched(task, before)
        if touched:
            verification = _verify(service, task, before, result, allowed_changed)
            output["apply"] = {"result": _result_summary(result), "approval": approval, "verification": verification}
            output["mutation_applied"] = touched
            # The caller of a half-written apply also needs the class of work to go to next.
            return _finish(output, "verify-failed", EXIT_VERIFY_FAILED, _refusal_for_result(result))
        return _finish(output, "refused", EXIT_REFUSED, _refusal_for_result(result))

    verification = _verify(service, task, before, result, allowed_changed)
    output["apply"] = {"result": _result_summary(result), "approval": approval, "verification": verification,
                       "expected_plan_digest": args.expect_plan_digest}
    # Measured, not the service's claim: a service that reports a write it never made
    # (ok/readback true over an untouched tree) is reported as nothing written.
    output["mutation_applied"] = _tree_touched(task, before)
    # A verified replay (another recoverer already wrote exactly this plan) is its own
    # decision: the task is healthy, but this process wrote nothing.
    decision = "replayed" if result.get("replayed") is True else "applied"
    return _finish(output, decision if verification["all_passed"] else "verify-failed", EXIT_OK if verification["all_passed"] else EXIT_VERIFY_FAILED)


if __name__ == "__main__":
    raise SystemExit(main())
