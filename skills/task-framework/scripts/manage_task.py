#!/usr/bin/env python3
"""
task-framework 任务生命周期管理工具

管理 $HERMES_TASKS_ROOT 下的任务文件（默认，可通过 config.yaml 配置）。
不再使用镜像目录——所有文件直接存放在任务目录下。

配置优先级：
  1. HERMES_TASKS_ROOT 或 HERMES_TASKS_DIR 环境变量
  2. 当前 profile config.yaml: tasks.data_dir
  3. 全局 ~/.hermes/config.yaml: tasks.data_dir
  4. Fallback: ~/studio/hermes/tasks (legacy ~/.hermes/tasks is never populated)

Commands:
    create    创建新任务（目录 + hash + 元数据 + 模板 + 可选 inbox 移入；--parent 可创建受控子任务）
    accept    从 inbox 条目创建任务（文件/目录自动处理）
    decline   拒绝 inbox 条目，移到 declined/
    status    canonical Phase 3 event or legacy refusal; never direct projection write
    view      查看 README.md + TASK.md
    reset     legacy refusal; never clears output or rewrites status
    list      列出所有任务（直接扫描目录）
    reindex   Q-mode canonical read-only report; W/apply is NOT_IMPLEMENTED
    init      为任务创建目录 + TASK.md + MEMORY.md + CHANGELOG.md + .hermes-task.json
    export    将任务打包为可移植 tar.gz
    import    从 tar.gz 或 zip 恢复任务
    rebuild   按 hash 查找最近 tar.gz 或 zip 并导入
    ensure-all 全量注册所有现有任务
"""
import argparse
import glob
import json
import os
import re
import secrets
import shutil
import sys
from datetime import datetime
from pathlib import Path


def _phase3_service(task_dir):
    """Load the repository-local guarded API without importing legacy writers."""
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase3 import GuardedMutationService
    return GuardedMutationService(task_dir)


def _phase3_actor(*, model=None, provider=None, model_source=None,
                  provider_source=None, explicit_authorized=False):
    """Use the shared runtime identity/provenance adapter for every create path."""
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase3.identity import build_identity
    return build_identity(
        model=model,
        provider=provider,
        model_source=model_source,
        provider_source=provider_source,
        explicit_authorized=explicit_authorized,
    )


def _task_directory_name(task_id, hash6):
    """The framework's one directory-name rule (phase2.runtime.task_directory_name)."""
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase2.runtime import task_directory_name
    return task_directory_name(task_id, hash6)


_PHASE3_EXIT = 0


def _phase3_emit(result):
    global _PHASE3_EXIT
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase2.contracts import result_exit
    _PHASE3_EXIT = result_exit(result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    return bool(result.get("ok", True)) and not result.get("error_code")


def _legacy_bypass(command, message=None):
    """Return a structured refusal for writers outside the Phase 3 API."""
    return _phase3_emit({
        "schema": "error-result", "version": "v1", "ok": False,
        "code": "NOT_IMPLEMENTED", "error_code": "NOT_IMPLEMENTED",
        "message": message or f"legacy {command} writer is refused; use the guarded Phase 3 API (LEGACY_BYPASS)",
        "details": {"command": command, "legacy": True, "refusal": "LEGACY_BYPASS"},
        "artifact_refs": [], "evidence": [f"{command} NOT_RUN"],
        "write_set": [], "mutation_applied": False, "readback": False, "exit_code": 69,
    })


# ── config resolution ──

def _read_config_yaml(config_path):
    if not config_path or not os.path.exists(str(config_path)):
        return {}
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from schema.core import parse_yaml
    try:
        value = parse_yaml(Path(config_path).read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"invalid config metadata: {config_path}: {exc}") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"invalid config metadata: {config_path}: root must be an object")
    return value


MODEL_IDENTIFIER_PATTERN = re.compile(r"^[^\s\x00]{1,256}$")


def _model_from_config(config):
    value = config.get("model") if isinstance(config, dict) else None
    if isinstance(value, dict):
        value = value.get("default")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _provider_from_config(config):
    value = config.get("model") if isinstance(config, dict) else None
    if isinstance(value, dict):
        value = value.get("provider")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _resolve_value(candidates, field_name):
    for value, source in candidates:
        if value is None:
            continue
        value = str(value).strip()
        if not value:
            continue
        if not MODEL_IDENTIFIER_PATTERN.fullmatch(value):
            raise ValueError(f"{field_name} must be non-empty text without whitespace or NUL bytes")
        return value, source
    return None, None


def _resolve_creation_model(explicit_model=None, explicit_provider=None):
    """Capture the provider/model pair at creation; never infer it at dispatch."""
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    profile_config = _read_config_yaml(Path(hermes_home) / "config.yaml") if hermes_home else {}
    global_config = _read_config_yaml(Path.home() / ".hermes" / "config.yaml")
    model, model_source = _resolve_value([
        (explicit_model, "explicit"),
        (os.environ.get("HERMES_MODEL"), "launch_env"),
        (os.environ.get("HERMES_INFERENCE_MODEL"), "launch_env"),
        (_model_from_config(profile_config), "profile_config"),
        (_model_from_config(global_config), "global_config"),
    ], "model")
    provider, provider_source = _resolve_value([
        (explicit_provider, "explicit"),
        (os.environ.get("HERMES_TUI_PROVIDER"), "launch_env"),
        (os.environ.get("HERMES_INFERENCE_PROVIDER"), "launch_env"),
        (_provider_from_config(profile_config), "profile_config"),
        (_provider_from_config(global_config), "global_config"),
    ], "provider")
    return model, model_source, provider, provider_source


def _resolve_tasks_root() -> str:
    """Resolve the task root with ROOT as canonical and DIR as legacy fallback."""
    # 1. Canonical env var, then the legacy pip-package compatibility alias.
    env = os.environ.get("HERMES_TASKS_ROOT", "").strip()
    if not env:
        env = os.environ.get("HERMES_TASKS_DIR", "").strip()
    if env:
        return os.path.expanduser(env)

    # 2. Per-profile config
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    if hermes_home:
        cfg = _read_config_yaml(Path(hermes_home) / "config.yaml")
        tasks_cfg = cfg.get("tasks", {})
        if isinstance(tasks_cfg, dict):
            val = tasks_cfg.get("data_dir")
            if val and isinstance(val, str):
                return os.path.expanduser(val)

    # 3. Global config
    global_cfg_path = Path(os.path.expanduser("~/.hermes/config.yaml"))
    if hermes_home:
        profile_cfg_path = (Path(hermes_home) / "config.yaml").resolve()
    else:
        profile_cfg_path = None
    if profile_cfg_path is None or global_cfg_path.resolve() != profile_cfg_path.resolve():
        cfg = _read_config_yaml(global_cfg_path)
        tasks_cfg = cfg.get("tasks", {})
        if isinstance(tasks_cfg, dict):
            val = tasks_cfg.get("data_dir")
            if val and isinstance(val, str):
                return os.path.expanduser(val)

    # 4. Canonical fallback. Never populate the legacy ~/.hermes/tasks root.
    return os.path.expanduser("~/studio/hermes/tasks")


TASKS_ROOT = _resolve_tasks_root()


def _paths_within(root, path, path_module=os.path):
    """Case-aware containment, injectable with ntpath for Windows tests."""
    root = path_module.normcase(path_module.normpath(path_module.abspath(os.fspath(root))))
    path = path_module.normcase(path_module.normpath(path_module.abspath(os.fspath(path))))
    try:
        return path_module.commonpath([root, path]) == root
    except ValueError:  # different Windows drives (or incompatible path syntax)
        return False


def _is_within(root, path):
    """Case-aware real-path containment on the current filesystem."""
    return _paths_within(os.path.realpath(root), os.path.realpath(path))


def _hash6():
    """Generate a cryptographically-secure 6-char hex hash."""
    return secrets.token_hex(3)


# Legacy alias for backward compat
def hash6():
    return _hash6()


def _task_hash_from_dir(task_dir):
    return _directory_hash(Path(task_dir))


def _is_contained_task_dir(task_dir, root=None):
    """Return true only for a real, marked directory inside *root*."""
    root = os.path.realpath(root or TASKS_ROOT)
    path = os.path.abspath(task_dir)
    if os.path.islink(path) or not os.path.isdir(path):
        return False
    real = os.path.realpath(path)
    if not _is_within(root, real):
        return False
    return (os.path.isfile(os.path.join(path, ".hermes-task.json")) or
            os.path.isfile(os.path.join(path, "TASK.md")))


def _find_discovered_task_dirs():
    """Return root tasks and marked descendants, never arbitrary nested files."""
    return [str(path) for path in discover(Path(TASKS_ROOT), dated_only=True)]


def _find_task_dir_by_hash(h):
    matches = [Path(d) for d in _find_discovered_task_dirs() if _task_hash_from_dir(d) == h]
    task = _lookup_hash({h: matches}, h, Path(TASKS_ROOT))
    return str(task) if task else None


def _find_all_task_dirs():
    if not os.path.isdir(TASKS_ROOT):
        return []
    dirs = []
    for d in sorted(glob.glob(os.path.join(TASKS_ROOT, "2*")), reverse=True):
        if _is_contained_task_dir(d):
            dirs.append(d)
    return dirs


def _find_child_task_dirs(parent_dir):
    parent = os.path.abspath(parent_dir)
    children = os.path.join(parent, "subtasks")
    if os.path.islink(children) or not os.path.isdir(children):
        return []
    expected = os.path.realpath(children)
    result = []
    for entry in os.scandir(children):
        d = entry.path
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        real = os.path.realpath(d)
        contained = _is_within(expected, real) and os.path.normcase(real) != os.path.normcase(expected)
        if contained and _is_contained_task_dir(d) and os.path.normcase(os.path.dirname(real)) == os.path.normcase(expected):
            result.append(d)
    return sorted(result, reverse=True)


def _resolve_parent(parent):
    task_dir = _resolve_task_dir(parent)
    if not task_dir:
        raise ValueError(f"parent task not found: {parent}")
    root = os.path.realpath(TASKS_ROOT)
    real = os.path.realpath(task_dir)
    inside_root = _is_within(root, real)
    if not inside_root:
        raise ValueError("parent task must be inside the configured task root")
    relative_parts = os.path.relpath(real, root).split(os.sep)
    if "subtasks" in relative_parts:
        raise ValueError("nested subtasks may not create children of a child")
    if not os.path.isfile(os.path.join(task_dir, "TASK.md")):
        raise ValueError(f"invalid parent task: {parent}")
    return os.path.abspath(task_dir)


def _assert_child_containment(task_dir, parent_dir):
    expected = os.path.realpath(os.path.join(parent_dir, "subtasks"))
    actual = os.path.realpath(task_dir)
    if not _is_within(expected, actual) or os.path.normcase(actual) == os.path.normcase(expected):
        raise ValueError("subtask is outside its parent subtasks directory")


def _suggest_dir_name(h, task_dir=None):
    meta = {}
    meta_path = None
    if task_dir and os.path.isdir(task_dir):
        meta_path = os.path.join(task_dir, ".hermes-task.json")
    if meta_path and os.path.exists(meta_path):
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, json.JSONDecodeError, TypeError):
            meta = {}

    ts = meta.get('created_at', '')
    if not ts:
        ts = datetime.now().strftime('%Y%m%d-%H%M%S')
    else:
        try:
            dt = datetime.fromisoformat(ts)
            ts = dt.strftime('%Y%m%d-%H%M%S')
        except (TypeError, ValueError):
            ts = str(ts).replace(' ', '-').replace(':', '')[:15]

    name = meta.get('name', '')
    if not name:
        if task_dir:
            title = None
            task_md = os.path.join(task_dir, "TASK.md")
            if os.path.exists(task_md):
                with open(task_md, encoding="utf-8") as handle:
                    task_text = handle.read()
                m = re.search(r'^# Task:\s*(.+)', task_text, re.MULTILINE)
                if m:
                    title = m.group(1).strip()
            if title:
                name = re.sub(r'[^a-z0-9-]', '', title.lower().replace(' ', '-'))
        if not name:
            name = f'task-{h}'
    name = re.sub(rf'-{re.escape(h)}$', '', name)
    return f"{ts}.{name}-{h}"


def _ensure_task_files(task_dir, h):
    """Create real files directly in the task directory (no symlinks, no mirror)."""
    os.makedirs(task_dir, exist_ok=True)

    task_f = os.path.join(task_dir, "TASK.md")
    memory_f = os.path.join(task_dir, "MEMORY.md")
    changelog_f = os.path.join(task_dir, "CHANGELOG.md")
    meta_f = os.path.join(task_dir, ".hermes-task.json")

    if not os.path.exists(task_f):
        with open(task_f, 'w') as f:
            f.write("# Task: --\n\n## Status\n\nactive\n\n## Goal\n\n\n## Checklist\n\n")
        print(f"  Created: {task_f}")

    if not os.path.exists(memory_f):
        memory_tmpl = _load_template('MEMORY.md')
        with open(memory_f, 'w') as f:
            f.write(memory_tmpl or f"Task identity: {h}.\n")
        print(f"  Created: {memory_f}")

    if not os.path.exists(changelog_f):
        with open(changelog_f, 'w') as f:
            f.write(f"# CHANGELOG.md -- {h}\n\n")
        print(f"  Created: {changelog_f}")

    if not os.path.exists(meta_f):
        with open(meta_f, 'w') as f:
            json.dump({
                "hash": h,
                "name": "",
                "created_at": datetime.now().isoformat(timespec='seconds'),
                "outputs": {},
                "dependencies": [],
                "related": [],
                "supersedes": [],
                "affinity": "any",
                "claimed_by": None,
                "requires": [],
                "required_by": [],
                "priority": 2,
            }, f, indent=2, ensure_ascii=False)
        print(f"  Created: {meta_f}")

    # cache/ is task-owned, non-delivery state such as reproducible build
    # caches, programming pages, read-backs, and receipts.  It is deliberately
    # separate from output/, which task_reset --hard may clear.
    for d in ['input', 'output', 'cache']:
        dp = os.path.join(task_dir, d)
        os.makedirs(dp, exist_ok=True)

    return task_f, memory_f, changelog_f, meta_f


# ── safe file moves (cp + verify + rm, never raw mv) ──

def _safe_move_file(src, dst):
    """Copy file to dst, verify size match, then remove src.

    On verification failure: removes the partial copy, raises IOError,
    src is left untouched.
    On src removal failure: warns but does not raise (dst is verified good).
    """
    shutil.copy2(src, dst)
    src_size = os.path.getsize(src)
    dst_size = os.path.getsize(dst)
    if src_size != dst_size:
        os.remove(dst)
        raise OSError(f"Size mismatch: {src} ({src_size}) -> {dst} ({dst_size})")
    try:
        os.remove(src)
    except OSError as e:
        print(f"WARNING: dst verified but could not remove src {src}: {e}", file=sys.stderr)


def _safe_move_dir(src_dir, dst_dir):
    """Copy directory tree to dst, verify all files, then remove src.

    On verification failure: removes the partial copy (rmtree dst),
    raises IOError, src is left untouched.
    On src removal failure: warns but does not raise.
    """
    if os.path.exists(dst_dir):
        raise OSError(f"Destination already exists: {dst_dir}")
    shutil.copytree(src_dir, dst_dir)
    # Verify every file in src exists in dst with matching size
    for root, dirs, files in os.walk(src_dir):
        for f in files:
            src_f = os.path.join(root, f)
            rel = os.path.relpath(src_f, src_dir)
            dst_f = os.path.join(dst_dir, rel)
            if not os.path.exists(dst_f) or os.path.getsize(src_f) != os.path.getsize(dst_f):
                shutil.rmtree(dst_dir, ignore_errors=True)
                raise OSError(f"Verification failed: {src_f} -> {dst_f}")
    try:
        shutil.rmtree(src_dir)
    except OSError as e:
        print(f"WARNING: dst verified but could not remove src {src_dir}: {e}", file=sys.stderr)


def _rename_finished_legacy_child(child, parent):
    """Rename a finished legacy child using copy/verify/remove semantics."""
    basename = os.path.basename(child)
    if re.match(r'^\d{8}-\d{6}\.', basename):
        return child
    task_path = os.path.join(child, "TASK.md")
    if not os.path.isfile(task_path):
        return child
    with open(task_path, encoding="utf-8") as handle:
        task_text = handle.read()
    status_match = re.search(r'^## Status\s*\n\s*([^\s—]+)', task_text, re.MULTILINE)
    if not status_match or status_match.group(1).lower() not in {"completed", "done", "cancelled"}:
        return child
    h = _task_hash_from_dir(child)
    if not h:
        try:
            with open(os.path.join(child, ".hermes-task.json"), encoding="utf-8") as handle:
                h = json.load(handle).get("hash")
        except (OSError, json.JSONDecodeError):
            h = None
    if not h:
        return child
    destination = os.path.join(parent, "subtasks", _suggest_dir_name(h, child))
    if os.path.abspath(destination) == os.path.abspath(child):
        return child
    _safe_move_dir(child, destination)
    old_ref = os.path.relpath(child, parent)
    new_ref = os.path.relpath(destination, parent)
    # Replace references only in text artifacts owned by this parent; input
    # payloads are deliberately excluded from migration edits.
    for root, dirs, files in os.walk(parent, followlinks=False):
        dirs[:] = [d for d in dirs if d != "input" and not os.path.islink(os.path.join(root, d))]
        for filename in files:
            path = os.path.join(root, filename)
            try:
                with open(path, encoding="utf-8") as handle:
                    text = handle.read()
            except (OSError, UnicodeDecodeError):
                continue
            placeholder = "__HERMES_LEGACY_CHILD_REF__"
            replacement = text.replace(old_ref, placeholder).replace(
                os.path.basename(child), os.path.basename(destination)).replace(placeholder, new_ref)
            if replacement != text:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(replacement)
    return destination


# ── template / path helpers ──

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_TEMPLATE_DIR = os.path.join(_SCRIPT_DIR, '..', 'templates')


def _load_template(name):
    """Load a template file from templates/, return content or empty string."""
    path = os.path.join(_TEMPLATE_DIR, name)
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            return f.read()
    return ''


def _run_update_index():
    """Run update-index.py to regenerate README.md and TASKS.md."""
    import subprocess
    script = os.path.join(_SCRIPT_DIR, 'update-index.py')
    if os.path.exists(script):
        from task_write_lock import child_lease
        subprocess.run([sys.executable, script], check=True, capture_output=True, text=True,
                       **child_lease(TASKS_ROOT))


def _resolve_task_dir(hash_or_dir):
    """Resolve hash6, directory path, or task name to task directory path."""
    if re.match(r'^[a-z0-9]{6}$', hash_or_dir):
        d = _find_task_dir_by_hash(hash_or_dir)
        if d:
            return d
    abs_path = os.path.abspath(hash_or_dir)
    if _is_contained_task_dir(abs_path):
        return abs_path
    all_dirs = _find_discovered_task_dirs()
    exact = [d for d in all_dirs if os.path.basename(d) == hash_or_dir]
    if not exact:
        exact = [d for d in all_dirs
                 if os.path.basename(d).endswith(f"-{hash_or_dir}")]
    if not exact:
        exact = [d for d in all_dirs
                 if os.path.basename(d).lower().find(hash_or_dir.lower()) >= 0]
    if exact:
        return min(exact)
    return None


def _derive_name(inbox_item):
    """Derive a task name from an inbox item filename or directory name."""
    base = os.path.splitext(inbox_item)[0]
    base = re.sub(r'^\d{8}-', '', base)
    base = re.sub(r'[^a-z0-9-]', '', base.lower().replace(' ', '-'))
    return base.strip('-')


# ── commands ──────────────────────────────────────────────────────

def cmd_init(hash_or_dir):
    """Legacy initializer is fail-closed; it bypasses canonical bootstrap."""
    return _legacy_bypass("init")


def cmd_export(hash_or_dir):
    """Legacy archive export is outside the Phase 3 write contract."""
    return _legacy_bypass("export")
def _copytree_deref(src, dst, ignore=None):
    os.makedirs(dst, exist_ok=True)
    for item in os.listdir(src):
        if ignore and item in ignore:
            continue
        s = os.path.join(src, item)
        d = os.path.join(dst, item)
        if os.path.islink(s):
            # Do not dereference links: Windows may lack link privileges and
            # a link can otherwise export files outside the task directory.
            continue
        if os.path.isdir(s):
            _copytree_deref(s, d, ignore)
        else:
            shutil.copy2(s, d)


def cmd_import(archive_path):
    """Legacy archive import is fail-closed; it bypasses canonical bootstrap."""
    return _legacy_bypass("import")


def cmd_rebuild(hash_or_archive):
    """Legacy archive rebuild/import is fail-closed."""
    return _legacy_bypass("rebuild")
def _migrate_subtasks():
    """Legacy migration is fail-closed and never edits task metadata."""
    return _legacy_bypass("migrate-subtasks")


def cmd_reindex():
    """Default reindex is a read-only Q-mode traversal; migration is prohibited."""
    root = Path(TASKS_ROOT)
    framework_root = Path(__file__).resolve().parents[1]
    if str(framework_root) not in sys.path:
        sys.path.insert(0, str(framework_root))
    from phase2.runtime import PathSecurityError, _guarded_path
    try:
        # Guard the configured root before is_file/exists or scoped traversal.
        _guarded_path(root, allow_missing=True)
        if root.exists() and not root.is_dir():
            raise PathSecurityError(f"configured task root must be a directory: {root}")
    except PathSecurityError as exc:
        return _phase3_emit({
            "schema": "error-result", "version": "v1", "ok": False,
            "code": "TARGET_NOT_AUTHORIZED", "error_code": "TARGET_NOT_AUTHORIZED",
            "message": str(exc), "write_set": [], "mutation_applied": False,
            "readback": False, "exit_code": 1,
        })
    if (root / "task-contract.yaml").is_file():
        return _phase3_emit(_phase3_service(root).reindex(mode="Q"))
    from schema.artifact import inspect_artifact_tree
    from scope import iter_scoped_paths
    contracts = sorted(
        path for path in iter_scoped_paths(root)
        if not path.is_symlink() and path.is_file() and path.name == "task-contract.yaml"
    ) if root.exists() else []
    if not contracts:
        return _legacy_bypass("reindex")
    reports = []
    for contract in contracts:
        try:
            reports.append(inspect_artifact_tree(contract.parent))
        except (OSError, ValueError) as exc:
            reports.append({"root": str(contract.parent), "valid": False, "findings": [str(exc)]})
    def valid(report):
        return report.valid if hasattr(report, "valid") else bool(report.get("valid", False))
    result = {"schema": "runtime-result", "version": "v1", "ok": all(valid(r) for r in reports), "command": "reindex", "mode": "Q", "reports": [r.__dict__ if hasattr(r, "__dict__") else r for r in reports], "write_set": [], "mutation_applied": False, "readback": True, "exit_code": 0 if all(valid(r) for r in reports) else 1}
    return _phase3_emit(result)


def cmd_list(parent=None):
    """List root tasks, or direct children when a parent is supplied."""
    if parent:
        parent_dir = _resolve_parent(parent)
        for child in _find_child_task_dirs(parent_dir):
            print(os.path.basename(child))
        return True
    task_dirs = _find_all_task_dirs()
    if not task_dirs:
        print("No tasks found.")
        return True

    # Header
    print(f"{'Timestamp':<20} {'Name':<40} {'Hash':<8} {'Status':<12} {'Done':>6}")
    print(f"{'-'*20} {'-'*40} {'-'*8} {'-'*12} {'-'*6}")

    for d in task_dirs:
        name = os.path.basename(d)
        parts = name.split('.', 1)
        ts = parts[0]
        task_name = parts[1] if len(parts) > 1 else name
        h = _task_hash_from_dir(d) or '?'
        status = '?'
        done_count = 0
        total_count = 0
        task_md = os.path.join(d, "TASK.md")
        if os.path.exists(task_md):
            with open(task_md, encoding="utf-8") as handle:
                content = handle.read()
            m = re.search(r'## Status\s*\n\s*(\w+)', content)
            if m:
                status = m.group(1)
            for line in content.split('\n'):
                if line.strip().startswith('- [x]'):
                    done_count += 1
                elif line.strip().startswith('- [ ]'):
                    total_count += 1
            total_count += done_count
        print(f"{ts:<20} {task_name:<40} {h:<8} {status:<12} {done_count}/{total_count}")

    # Inbox and declined
    inbox_dir = os.path.join(TASKS_ROOT, "inbox")
    declined_dir = os.path.join(TASKS_ROOT, "declined")
    inbox_items = sorted(os.listdir(inbox_dir)) if os.path.isdir(inbox_dir) else []
    declined_items = sorted(os.listdir(declined_dir)) if os.path.isdir(declined_dir) else []
    if inbox_items:
        print(f"\n=== Inbox ({len(inbox_items)}) ===")
        for item in inbox_items:
            print(f"  {item}")
    if declined_items:
        print(f"\n=== Declined ({len(declined_items)}) ===")
        for item in declined_items:
            print(f"  {item}")
    return True


def cmd_ensure_all():
    return _legacy_bypass("ensure-all")


# ── create / accept / decline ─────────────────────────────────────

def _exact_name_matches(slug):
    matches = []
    for task_dir in _find_all_task_dirs():
        meta_path = os.path.join(task_dir, ".hermes-task.json")
        try:
            if os.path.exists(meta_path):
                with open(meta_path, encoding="utf-8") as handle:
                    meta = json.load(handle)
            else:
                meta = {}
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid task metadata: {meta_path}: {exc}") from exc
        if meta.get("name") == slug or re.search(rf"\.{re.escape(slug)}-[a-z0-9]{{6}}$", task_dir):
            matches.append(task_dir)
    return matches


def _load_structured_steps(steps_file):
    """Load explicit executable step briefs without deriving them from text."""
    if not steps_file:
        return None
    path = Path(steps_file).expanduser()
    if path.is_symlink():
        raise ValueError("structured steps file symlink is not accepted")
    try:
        framework_root = Path(__file__).resolve().parents[1]
        if str(framework_root) not in sys.path:
            sys.path.insert(0, str(framework_root))
        from schema.core import parse_json
        value = parse_json(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"structured steps file must contain valid JSON: {exc}") from exc
    if not isinstance(value, list) or not value:
        raise ValueError("structured steps file must contain a non-empty JSON array")
    required = ("step_id", "title", "objective", "execution_mode", "brief_role", "work_type", "assigned_level", "inputs", "outputs", "acceptance")
    for index, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise ValueError(f"structured step {index} must be an object")
        missing = [field for field in required if field not in entry]
        if missing:
            raise ValueError(f"structured step {index} is missing: {', '.join(missing)}")
    return value


def _legacy_cmd_create(name, from_inbox=None, description=None, allow_duplicate=False, parent=None, model=None, provider=None):
    """Legacy create implementation is retained only as a fail-closed entry."""
    return _legacy_bypass("legacy-create")
def cmd_create(name, from_inbox=None, description=None, allow_duplicate=False, parent=None, model=None, provider=None, steps_file=None, repository_policy=None):
    """Create through the canonical Phase 3 bootstrap and projection writer."""
    slug = re.sub(r"[^a-z0-9-]", "", name.lower().replace(" ", "-")).strip("-") or "task"
    try:
        structured_steps = _load_structured_steps(steps_file)
    except ValueError as exc:
        return _phase3_emit({"schema": "error-result", "version": "v1", "ok": False,
                             "code": "SCHEMA_INVALID", "error_code": "SCHEMA_INVALID",
                             "message": str(exc), "details": {"steps_file": str(steps_file)},
                             "artifact_refs": [], "evidence": [], "write_set": [],
                             "mutation_applied": False, "readback": False, "exit_code": 2})
    # Validate all refusal-producing inputs before touching the configured root.
    inbox_source = None
    if from_inbox:
        inbox_source = (Path(TASKS_ROOT) / "inbox" / from_inbox).resolve()
        try:
            inbox_source.relative_to(Path(TASKS_ROOT).resolve())
        except ValueError:
            return _legacy_bypass("create", "inbox source escapes authorized task root")
    root_path = Path(TASKS_ROOT)
    duplicates = _exact_name_matches(slug)
    if root_path.is_dir() and not duplicates:
        duplicates = [str(path) for path in root_path.iterdir() if path.is_dir() and f".{slug}-" in path.name]
    if duplicates and not allow_duplicate:
        return _phase3_emit({"schema": "error-result", "version": "v1", "ok": False,
                             "code": "CAS_CONFLICT", "error_code": "CAS_CONFLICT",
                             "message": f"Task with exact name already exists: {slug}",
                             "details": {"duplicates": duplicates}, "artifact_refs": [],
                             "write_set": [], "mutation_applied": False, "exit_code": 1})
    parent_dir = _resolve_parent(parent) if parent else None
    h = hash6()
    # Byte-identical to the former inline rule f"{ts}.{slug}-{h}": the top-level
    # task_id already ends in the hash, so only the slug enters the shared rule.
    directory = _task_directory_name(slug, h)
    task_dir = Path(parent_dir) / "subtasks" / directory if parent_dir else Path(TASKS_ROOT) / directory
    creation_model, model_source, creation_provider, provider_source = _resolve_creation_model(model, provider)
    metadata = {"legacy_name": slug, "legacy_hash": h, "model": creation_model, "provider": creation_provider, "model_source": model_source, "provider_source": provider_source}
    if parent_dir:
        parent_meta = Path(parent_dir) / ".hermes-task.json"
        if parent_meta.is_file():
            parent_value = json.loads(parent_meta.read_text(encoding="utf-8"))
            metadata["parent_hash"] = parent_value.get("hash")
        metadata.update({"parent_path": os.path.relpath(parent_dir, TASKS_ROOT), "is_subtask": True, "depth": 1})
    contract = {"schema": "task-contract", "version": "v1", "task_id": f"{slug}-{h}", "title": slug, "description": description or "", "execution_state": "PENDING", "acceptance_state": "PENDING", "epoch": 0, "steps": ([entry["step_id"] for entry in structured_steps] if structured_steps is not None else ["phase-1", "phase-2", "phase-3"]), "metadata": metadata}
    if parent_dir and metadata.get("parent_hash"):
        parent_contract_path = Path(parent_dir) / "task-contract.yaml"
        if parent_contract_path.is_file():
            from schema.core import parse_document
            parent_contract = parse_document(parent_contract_path.read_text(encoding="utf-8"), "task-contract")
            contract["parent_task_id"] = parent_contract["task_id"]
    auxiliary_files = {
        "README.md": f"# {slug}\n\nTask hash: {h}\n\n{description or ''}\n",
        "MEMORY.md": f"Task identity: {slug} ({h}).\n",
        "CHANGELOG.md": f"# CHANGELOG.md -- {h}\n",
    }
    try:
        creation_actor = _phase3_actor(
            model=creation_model,
            provider=creation_provider,
            model_source=model_source,
            provider_source=provider_source,
            explicit_authorized=bool(model or provider),
        )
    except (OSError, TypeError, ValueError) as exc:
        return _phase3_emit({"schema": "error-result", "version": "v1", "ok": False,
                             "code": "IDENTITY_MISMATCH", "error_code": "IDENTITY_MISMATCH",
                             "message": str(exc), "details": {"read_only": True},
                             "artifact_refs": [], "evidence": [], "write_set": [],
                             "mutation_applied": False, "readback": False, "exit_code": 2})
    from phase3 import Phase3Error
    try:
        result = _phase3_service(task_dir).bootstrap(
            contract, actor=creation_actor, steps=structured_steps,
            auxiliary_dirs=["input", "output/docs", "output/logs", "cache", "scripts", "tmp"],
            auxiliary_files=auxiliary_files, inbox_source=inbox_source,
            repository_policy=repository_policy,
        )
    except Phase3Error as exc:
        details = dict(exc.details)
        reason_code = None
        conflicting_paths = []
        if exc.code == "INVALID_BRIEF":
            match = re.search(r"INVALID_BRIEF:([A-Z0-9_]+)", str(exc))
            reason_code = match.group(1) if match else "BRIEF_VALIDATION_FAILED"
            conflicting_paths = re.findall(r"\$\.[A-Za-z0-9_.]+", str(exc))
            details.update({"reason_code": reason_code, "conflicting_paths": conflicting_paths})
        return _phase3_emit({"schema": "error-result", "version": "v1", "ok": False,
                             "code": exc.code, "error_code": exc.code,
                             "reason_code": reason_code, "conflicting_paths": conflicting_paths,
                             "message": str(exc), "details": details, "artifact_refs": [],
                             "evidence": [], "write_set": [], "mutation_applied": False,
                             "readback": False, "exit_code": exc.exit_code})
    if not result.get("readback"):
        return _phase3_emit(result)
    print(f"Created task:\n  hash={h}\n  dir={task_dir}")
    if result.get("repository"):
        print("  repository=" + json.dumps(result["repository"], ensure_ascii=False, sort_keys=True))
    return True


def cmd_accept(inbox_item, name=None):
    """Accept an inbox item: create task + move inbox file/dir into input/.

    If inbox_item is a directory, its contents are merged into input/.
    If name is not given, derive from the inbox item name.
    """
    return _legacy_bypass("accept")


def cmd_decline(inbox_item, reason=''):
    """Move an inbox item to declined/ with a DECLINED.md stub."""
    return _legacy_bypass("decline")


# ── status / view / reset ─────────────────────────────────────────

def cmd_status(hash_or_dir, new_status, reason=''):
    """Compatibility status forward; projection files are never edited here."""
    task_dir = _resolve_task_dir(hash_or_dir)
    if not task_dir:
        _legacy_bypass("status", f"Task not found: {hash_or_dir}")
        return False
    service = _phase3_service(task_dir)
    if not service.canonical:
        return _phase3_emit(service.legacy_refusal("status"))
    from phase3 import invoke
    try:
        status_actor = _phase3_actor()
    except (OSError, TypeError, ValueError) as exc:
        return _phase3_emit({"schema": "error-result", "version": "v1", "ok": False,
                             "code": "IDENTITY_MISMATCH", "error_code": "IDENTITY_MISMATCH",
                             "message": str(exc), "details": {"read_only": True},
                             "artifact_refs": [], "evidence": [], "write_set": [],
                             "mutation_applied": False, "readback": False, "exit_code": 2})
    result = invoke(service, "status", new_status=new_status, actor=status_actor, reason=reason)
    return _phase3_emit(result)


def cmd_view(hash_or_dir):
    """Locate task by hash/dir/name and print README.md + TASK.md."""
    task_dir = _resolve_task_dir(hash_or_dir)
    if not task_dir:
        print(f"Task not found: {hash_or_dir}")
        return False
    readme = os.path.join(task_dir, 'README.md')
    task_md = os.path.join(task_dir, 'TASK.md')
    if os.path.exists(readme):
        with open(readme, encoding="utf-8") as handle:
            print(handle.read())
        print("---")
    if os.path.exists(task_md):
        with open(task_md, encoding="utf-8") as handle:
            print(handle.read())
    children = _find_child_task_dirs(task_dir)
    if children:
        print("---\nSubtasks:")
        for child in children:
            print(f"  {os.path.relpath(child, TASKS_ROOT)}")
    return True


def cmd_reset(hash_or_dir, hard=True):
    """Fail closed: reset has no Phase 3 write-set yet."""
    task_dir = _resolve_task_dir(hash_or_dir)
    if not task_dir:
        return _legacy_bypass("reset", f"Task not found: {hash_or_dir}")
    return _phase3_emit(_phase3_service(task_dir).legacy_refusal("reset"))


def main():
    parser = argparse.ArgumentParser(
        description='Task lifecycle management',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
new commands:
  create <name> [--from-inbox <file-or-dir>] [--desc <text>] [--steps-file <json>] [--model <model>] [--provider <provider>]
  accept <inbox_item> [--name <task-name>]                     Accept inbox item into a new task
  decline <inbox_item> [--reason <text>]                       Move inbox item to declined/
  status <hash_or_dir> <status> [--reason <text>]             Update task status
  view <hash_or_dir>                                           Print README.md + TASK.md
  reset <hash_or_dir> [--no-hard]                              Reset task (clear output, checkboxes, status)
""")
    parser.add_argument('action', choices=[
        'init', 'export', 'import', 'rebuild',
        'reindex', 'list', 'ensure-all',
        'create', 'accept', 'decline', 'status', 'view', 'reset'
    ])
    parser.add_argument('args', nargs='*', default=[], help='positional args for the action')
    parser.add_argument('--from-inbox', dest='from_inbox', default=None,
                        help='(create) inbox file or directory to move into input/')
    parser.add_argument('--desc', dest='description', default=None,
                        help='(create) task goal / description text')
    parser.add_argument('--steps-file', dest='steps_file', default=None,
                        help='(create) JSON file containing complete structured step objects')
    parser.add_argument('--allow-duplicate', action='store_true', default=False,
                        help='(create) bypass exact-name duplicate prevention')
    parser.add_argument('--parent', dest='parent', default=None,
                        help='(create) create as a contained subtask of an existing task')
    parser.add_argument('--model', dest='model', default=None,
                        help='(create) persist the task creation model for remote dispatch')
    parser.add_argument('--provider', dest='provider', default=None,
                        help='(create) persist the task creation provider for remote dispatch')
    parser.add_argument('--repository-policy', dest='repository_policy',
                        default=os.environ.get('HERMES_REPOSITORY_BOOTSTRAP_POLICY'),
                        help='(create) existing-only or explicit authorization to create a new owning Git repository')
    parser.add_argument('--name', dest='task_name', default=None,
                        help='(accept) override auto-derived task name')
    parser.add_argument('--reason', dest='reason', default='',
                        help='(status/decline) reason text')
    parser.add_argument('--no-hard', dest='hard', action='store_false', default=True,
                        help='(reset) do NOT clear output/, only reset checkboxes + status')
    args = parser.parse_args()

    actions = {
        'init':       lambda: cmd_init(args.args[0]) if args.args else False,
        'export':     lambda: cmd_export(args.args[0]) if args.args else False,
        'import':     lambda: cmd_import(args.args[0]) if args.args else False,
        'rebuild':    lambda: cmd_rebuild(args.args[0]) if args.args else False,
        'reindex':    cmd_reindex,
        'list':       lambda: cmd_list(args.args[0] if args.args else None),

        'ensure-all': cmd_ensure_all,
        'create':     lambda: cmd_create(args.args[0], from_inbox=args.from_inbox, description=args.description, allow_duplicate=args.allow_duplicate, parent=args.parent, model=args.model, provider=args.provider, steps_file=args.steps_file, repository_policy=args.repository_policy) if args.args else False,
        'accept':     lambda: cmd_accept(args.args[0], name=args.task_name) if args.args else False,
        'decline':    lambda: cmd_decline(args.args[0], reason=args.reason) if args.args else False,
        'status':     lambda: cmd_status(args.args[0], args.args[1], reason=args.reason) if len(args.args) >= 2 else False,
        'view':       lambda: cmd_view(args.args[0]) if args.args else False,
        'reset':      lambda: cmd_reset(args.args[0], hard=args.hard) if args.args else False,
    }
    fn = actions.get(args.action)
    ok = fn() if fn else False
    sys.exit(_PHASE3_EXIT if not ok else 0)


# Canonical command functions participate even when called by task_api/importers.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from task_write_lock import guarded as _writer_guarded
from task_discovery import discover, hash6 as _directory_hash, lookup as _lookup_hash

# Refusals and Q-mode reads must return before the compatibility writer lease is
# even opened. Canonical Phase 3 mutations acquire their own lease after
# validation; wrapping those entrypoints here would create a lock for a request
# that is required to be zero-mutation.
_NO_OUTER_LEASE = {
    'cmd_reindex', 'cmd_list', 'cmd_view', 'cmd_status', 'cmd_reset',
    'cmd_init', 'cmd_export', 'cmd_import', 'cmd_rebuild', 'cmd_accept',
    'cmd_decline', 'cmd_ensure_all', '_legacy_cmd_create', 'cmd_create',
}
for _command_name, _command in list(globals().items()):
    if _command_name.startswith('cmd_') and callable(_command) and _command_name not in _NO_OUTER_LEASE:
        globals()[_command_name] = _writer_guarded(lambda: TASKS_ROOT)(_command)

if __name__ == '__main__':
    main()
