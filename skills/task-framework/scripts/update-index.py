#!/usr/bin/env python3
# ruff: noqa: N999
"""
update-index.py — Update tasks/ root index files.

Regenerates both legacy human-facing indexes:
  1. tasks/README.md  — task-framework directory contract
  2. tasks/TASKS.md   — compatibility status/goal/checklist-count summary

Usage:
  python3 scripts/update-index.py                     # default: configured root or ~/studio/hermes/tasks
  python3 scripts/update-index.py --tasks-dir /path   # custom path
  python3 scripts/update-index.py --help              # print this usage and exit; no index file is touched

Any other argument is rejected with exit code 2 before anything is read or written.
"""

import argparse
import json
import os
import re
import sys

# ── config resolution (shared with manage_task.py) ──

def _read_config_yaml(config_path):
    if not config_path or not os.path.exists(str(config_path)):
        return {}
    from pathlib import Path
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


def _resolve_tasks_root() -> str:
    """Priority chain: env → profile config → global config → fallback."""
    # 1. Env var: HERMES_TASKS_ROOT (preferred) or HERMES_TASKS_DIR (legacy)
    env = os.environ.get("HERMES_TASKS_ROOT", "").strip()
    if not env:
        env = os.environ.get("HERMES_TASKS_DIR", "").strip()
    if env:
        return os.path.expanduser(env)

    # 2. Per-profile config
    from pathlib import Path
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

TASK_DIR_PATTERN = re.compile(r"^\d{8}-\d{6}\.[^/]+-[a-z0-9]{6}$")


def _allowed_task_dirs(tasks_root):
    """Yield only marked, direct task directories and direct archive children."""
    if os.path.islink(tasks_root) or not os.path.isdir(tasks_root):
        raise ValueError(f"task root must be a real directory: {tasks_root}")
    root = os.path.realpath(tasks_root)
    locations = [root]
    archive = os.path.join(root, "archive")
    if os.path.isdir(archive) and not os.path.islink(archive):
        locations.append(archive)
    for location in locations:
        for entry in sorted(os.scandir(location), key=lambda item: item.name):
            if (entry.is_symlink() or not entry.is_dir(follow_symlinks=False)
                    or not TASK_DIR_PATTERN.fullmatch(entry.name)):
                continue
            task_md = os.path.join(entry.path, "TASK.md")
            if os.path.islink(task_md) or not os.path.isfile(task_md):
                continue
            yield entry.path, os.path.relpath(entry.path, root)


def gather_tasks(tasks_root):
    """Return summaries for explicitly recognised task directories only."""
    results = []
    for d, relative_name in _allowed_task_dirs(tasks_root):
        if os.path.islink(d.rstrip('/')):
            raise ValueError(f'symlinked task directory refused: {d}')
        for input_name in ('TASK.md', '.hermes-task.json'):
            candidate = os.path.join(d, input_name)
            if os.path.islink(candidate):
                raise ValueError(f'symlinked index input refused: {candidate}')
        dirname = relative_name
        parts = os.path.basename(relative_name).split('.', 1)
        ts = parts[0]
        name = parts[1] if len(parts) > 1 else dirname

        task_md_path = os.path.join(d, "TASK.md")
        title = name
        status = "—"
        desc = ""
        checklist = []
        notes = []
        related_tasks = []
        related_tickets = []
        cluster_info = {"affinity": "", "claimed_by": ""}

        # Read .hermes-task.json for cluster fields
        meta_path = os.path.join(d, ".hermes-task.json")
        if os.path.exists(meta_path):
            try:
                with open(meta_path) as f:
                    meta = json.load(f)
                cluster_info["affinity"] = meta.get("affinity", "")
                cluster_info["claimed_by"] = meta.get("claimed_by", "") or ""
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid task metadata: {meta_path}: {exc}") from exc

        if os.path.exists(task_md_path):
            with open(task_md_path, encoding="utf-8") as handle:
                content = handle.read()

            # Title: # Task: <title> or first # heading
            m = re.search(r'^# Task:\s*(.+)$', content, re.MULTILINE)
            if m:
                title = m.group(1).strip()
            else:
                m = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
                if m:
                    title = m.group(1).strip()

            # Status: ## Status or ## 状态
            m = re.search(r'^## (?:Status|状态)\s*\n\s*(.+?)\s*$', content, re.MULTILINE)
            if m:
                status = m.group(1).strip()

            # Goal / Description: ## Goal or ## 目标 or ## 概述
            m = re.search(r'^## (?:Goal|目标|概述)\s*\n\s*(.+?)\s*$', content, re.MULTILINE)
            if m:
                desc = m.group(1).strip()

            # Checklist: ## Checklist or ## 步骤 or ## Checklist（步骤）
            in_cl = False
            for line in content.split('\n'):
                if line.startswith(('## Checklist', '## 步骤')):
                    in_cl = True
                    continue
                if in_cl:
                    if line.startswith('## '):
                        break
                    if line.strip().startswith('- ['):
                        checklist.append(line.strip())

            # Notes: ## Notes or ## 备注
            in_nt = False
            for line in content.split('\n'):
                if line.startswith(('## Notes', '## 备注')):
                    in_nt = True
                    continue
                if in_nt and line.startswith('## '):
                    break
                if in_nt and line.strip():
                    notes.append(line.strip())

            # Related Tasks: ## Related Tasks table
            in_rt = False
            header_skipped = False
            for line in content.split('\n'):
                if line.startswith('## Related Tasks'):
                    in_rt = True
                    header_skipped = False
                    continue
                if in_rt:
                    if line.startswith('## '):
                        break
                    if not line.strip():
                        continue
                    # Skip header row and separator row
                    striped = line.strip()
                    if striped.startswith('|') and '---' in striped:
                        header_skipped = True
                        continue
                    if striped.startswith('|') and header_skipped:
                        # Parse table row: | type | task_path | description |
                        cols = [c.strip() for c in striped.strip('|').split('|')]
                        if len(cols) >= 3:
                            rtype = cols[0].strip()
                            task_path = cols[1].strip().strip('`')
                            rdesc = cols[2].strip()
                            related_tasks.append({
                                'type': rtype,
                                'task_path': task_path,
                                'description': rdesc
                            })

            # Related Tickets: ## Related Tickets table
            in_rti = False
            header_skipped_rti = False
            for line in content.split('\n'):
                if line.startswith('## Related Tickets'):
                    in_rti = True
                    header_skipped_rti = False
                    continue
                if in_rti:
                    if line.startswith('## '):
                        break
                    if not line.strip():
                        continue
                    striped = line.strip()
                    if striped.startswith('|') and '---' in striped:
                        header_skipped_rti = True
                        continue
                    if striped.startswith('|') and header_skipped_rti:
                        cols = [c.strip() for c in striped.strip('|').split('|')]
                        if len(cols) >= 2:
                            ticket_id = cols[0].strip().strip('`').lstrip('#')
                            rdesc_ti = cols[1].strip()
                            related_tickets.append({
                                'ticket_id': ticket_id,
                                'description': rdesc_ti
                            })

        results.append((dirname, ts, name, title, status, desc, checklist, notes, related_tasks, related_tickets, cluster_info))
    return results

def gen_readme(tasks):
    """Generate README.md as the task-framework directory contract."""
    return (
        "# Task Framework Directory\n\n"
        "This root is owned by task-framework.\n\n"
        "```text\n"
        "README.md       directory and file responsibilities (this file)\n"
        "TASKS.md        generated task summary\n"
        "inbox/          task-framework source files and complete task briefs\n"
        "declined/       task-framework rejected input retained with evidence\n"
        "<timestamp>.../ recognised task directories\n"
        "archive/        optional completed task directories\n"
        "```\n\n"
        "`inbox/` accepts a source file or directory, including a complete task "
        "brief. It is task-framework input staging and is excluded from "
        "the generated task summary.\n\n"
        "Each recognised task directory contains TASK.md, a human-readable "
        "projection. Canonical status is task-contract plus replayed events; "
        "other root entries are ignored and "
        "are never read, created, moved, or deleted by this indexer.\n"
    )

def gen_tasks_md(tasks, tasks_root=None):
    """Generate a legacy summary; never treat its rows as canonical state."""
    tasks_root = tasks_root or TASKS_ROOT
    lines = ["# Tasks", "",
             "Generated compatibility summary. Canonical state is task-contract.yaml plus replayed runtime events; TASK.md is a projection.",
             "", "| Task directory | Status | Goal | Checklist |", "|---|---|---|---:|"]
    for dirname, ts, name, title, status, desc, checklist, notes, related_tasks, related_tickets, cluster_info in tasks:
        done = sum(1 for item in checklist if re.match(r"- \[[xX]\]", item))
        goal = (desc or title).replace('\n', ' ').strip()[:120]
        lines.append(f"| `{dirname}/` | {status.replace(chr(10), ' ').strip()} | {goal} | {done}/{len(checklist)} |")
        child_root = os.path.join(tasks_root, dirname, "subtasks")
        if os.path.isdir(child_root) and not os.path.islink(child_root):
            children = [entry.name for entry in os.scandir(child_root)
                        if (entry.is_dir(follow_symlinks=False) and not entry.is_symlink()
                            and TASK_DIR_PATTERN.fullmatch(entry.name)
                            and os.path.isfile(os.path.join(entry.path, "TASK.md")))]
            if children:
                lines.append(f"| Subtasks: {', '.join(sorted(children))} | | | |")
    lines.append("")
    return '\n'.join(lines)

def _write_index_atomically(tasks_root, name, content):
    """Replace a regular root index without following symlinks or hardlinks."""
    import stat
    import tempfile
    root = os.path.realpath(tasks_root)
    if os.path.islink(tasks_root) or not os.path.isdir(root):
        raise ValueError(f"task root must be a real directory: {tasks_root}")
    if name not in {"README.md", "TASKS.md"}:
        raise ValueError(f"refusing to write non-owned index: {name}")
    path = os.path.join(root, name)
    if os.path.lexists(path):
        mode = os.lstat(path).st_mode
        if not stat.S_ISREG(mode) or os.lstat(path).st_nlink != 1:
            raise ValueError(f'index target must be a regular unlinked file: {path}')
    descriptor, temporary = tempfile.mkstemp(prefix='.task-index-', dir=root)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o644)
        # rename replaces a raced symlink itself; never opens its target for writing.
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def write_readme(tasks_root):
    tasks = gather_tasks(tasks_root)
    content = gen_readme(tasks)
    path = _write_index_atomically(tasks_root, 'README.md', content)
    return path, len(content)

def write_tasks_md(tasks_root):
    tasks = gather_tasks(tasks_root)
    content = gen_tasks_md(tasks, tasks_root)
    path = _write_index_atomically(tasks_root, 'TASKS.md', content)
    return path, len(content)

def refresh_collection(tasks_root, lease_fd, *, sync_writer=False):
    """Refresh both views from one scan under the collection's writer lease."""
    from pathlib import Path
    import stat
    root = Path(tasks_root).absolute()
    if any(p.is_symlink() for p in (root, *root.parents)) or not root.is_dir():
        raise ValueError("unsafe task collection")
    if lease_fd is None:
        if os.name == 'posix':
            raise ValueError("missing collection lease")
        return _refresh_views(root)
    import fcntl
    # The synchronization script owns a lease beside the collection. A
    # canonical task mutation owns the lease inside it. Neither caller may
    # create the other's lock (especially not in a temporary Git checkout).
    held, other = (root.parent, root) if sync_writer else (root, root.parent)
    name = '.task-framework-runtime.lock'
    lock = (held / name).lstat()
    if not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1 or not os.path.samestat(lock, os.fstat(lease_fd)):
        raise ValueError("collection lease mismatch")
    try:
        adjacent = (other / name).lstat()
    except FileNotFoundError:
        return _refresh_views(root)
    if not stat.S_ISREG(adjacent.st_mode) or adjacent.st_nlink != 1:
        raise ValueError("unsafe adjacent writer lock")
    fd = os.open(other / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not os.path.samestat(adjacent, info) or info.st_nlink != 1:
            raise ValueError("unsafe adjacent writer lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("task writer lock busy") from exc
        if not os.path.samestat(info, (other / name).lstat()):
            raise ValueError("writer lease changed")
        return _refresh_views(root)
    finally:
        os.close(fd)


def _refresh_views(root):
    import stat
    tasks = gather_tasks(str(root))
    results = []
    for name, content in (("README.md", gen_readme(tasks)), ("TASKS.md", gen_tasks_md(tasks, str(root)))):
        path = _write_index_atomically(str(root), name, content)
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stream.read() != content.encode():
                raise ValueError("root index readback mismatch")
        results.append((path, len(content)))
    return results, len(tasks)


def _build_parser():
    """Command line: no arguments regenerates both indexes; every other token must be a known flag."""
    parser = argparse.ArgumentParser(
        prog="update-index.py",
        description=(
            "Regenerate the tasks/ root index files README.md and TASKS.md. Both are legacy "
            "human-facing projections; canonical state is task-contract.yaml plus replayed events."
        ),
    )
    parser.add_argument(
        "--tasks-dir",
        help=(
            "tasks root to re-index (default: HERMES_TASKS_ROOT or HERMES_TASKS_DIR, then the "
            "profile or global tasks.data_dir, then ~/studio/hermes/tasks)"
        ),
    )
    return parser

def main(argv=None):
    # Parsing comes first: --help exits 0 and an unknown argument exits 2 before any lock or write.
    args = _build_parser().parse_args(argv)
    tasks_root = os.path.abspath(args.tasks_dir) if args.tasks_dir else TASKS_ROOT

    if not os.path.isdir(tasks_root):
        print(f"Error: tasks root not found: {tasks_root}", file=sys.stderr)
        sys.exit(1)

    from task_write_lock import task_writer_lock
    # Preserve the checkpoint-sync lease; refresh_collection also checks canonical writers.
    from pathlib import Path
    root = Path(tasks_root).absolute()
    if root.name == 'subtasks' or any(p.is_symlink() for p in (root, *root.parents)):
        _build_parser().error("expected a real top-level collection")
    try:
        with task_writer_lock(root) as lease:
            ((p1, s1), (p2, s2)), count = refresh_collection(tasks_root, lease, sync_writer=True)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print("Updated:")
    print(f"  {p1}  ({s1}B)")
    print(f"  {p2}  ({s2}B)")
    print(f"  Found {count} active tasks")

if __name__ == '__main__':
    sys.exit(main())
