#!/usr/bin/env python3
"""Guarded local fast-forward upgrade helper for the task-framework skill.

This program deliberately has no network, package, service, database, or secret
handling.  It only compares two clean worktrees in one repository and, with an
explicit ``apply``, fast-forwards the target's checked-out branch locally.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_VERSION = "1.0"
SKILL_RELATIVE = Path("skills/task-framework")
DEFAULT_SOURCE = Path(__file__).resolve().parents[3]


class UpgradeError(RuntimeError):
    """A user-actionable fail-closed validation error."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def run_git(repo: Path, *args: str, check: bool = True) -> str:
    """Run one explicitly selected local git query/action."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        env=env,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        capture_output=True,
        check=False,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or "git command failed"
        raise UpgradeError(
            "git-command-failed",
            f"git {' '.join(args)} failed (exit {result.returncode}): {detail}",
            {"command": ["git", *args], "exit_code": result.returncode},
        )
    return result.stdout


def clean_path(value: str | None, *, option: str) -> Path:
    if not value:
        raise UpgradeError("missing-option", f"{option} is required")
    path = Path(value).expanduser().resolve()
    if not path.exists() or not path.is_dir():
        raise UpgradeError("invalid-path", f"{option} must be an existing directory: {path}")
    return path


def repo_info(path: Path, role: str) -> dict[str, Any]:
    """Read and validate the basic shape of a non-bare worktree."""
    try:
        root = Path(run_git(path, "rev-parse", "--show-toplevel").strip()).resolve()
    except UpgradeError as exc:
        raise UpgradeError("wrong-repo", f"{role} is not a Git worktree: {path}", exc.details) from exc
    if run_git(path, "rev-parse", "--is-inside-work-tree").strip() != "true":
        raise UpgradeError("wrong-repo", f"{role} is not inside a Git worktree: {path}")
    if run_git(path, "rev-parse", "--is-bare-repository").strip() == "true":
        raise UpgradeError("bare-repo", f"{role} is bare; a worktree is required: {path}")
    common = Path(run_git(path, "rev-parse", "--git-common-dir").strip())
    if not common.is_absolute():
        common = (path / common).resolve()
    else:
        common = common.resolve()
    return {"repo_root": str(root), "worktree_path": str(path), "git_common_dir": str(common)}


def status_lines(path: Path) -> list[str]:
    raw = run_git(path, "status", "--porcelain=v1", "--untracked-files=all")
    return [line for line in raw.splitlines() if line]


def branch_and_commit(path: Path, role: str) -> tuple[str, str, str]:
    commit = run_git(path, "rev-parse", "--verify", "HEAD^{commit}").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise UpgradeError("missing-ref", f"{role} HEAD is not a resolvable commit")
    branch = run_git(path, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).strip()
    if not branch:
        branch = "(detached)"
    elif not re.fullmatch(r"[^\x00-\x00\s]+", branch):
        raise UpgradeError("invalid-ref", f"{role} branch name cannot be used safely: {branch!r}")
    return branch, commit, f"refs/heads/{branch}" if branch != "(detached)" else "HEAD"


def require_branch_ref(path: Path, branch: str, role: str) -> None:
    if branch == "(detached)":
        raise UpgradeError("missing-ref", f"{role} must have a checked-out branch, not detached HEAD")
    run_git(path, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")


def tree_manifest(repo: Path, commit: str) -> dict[str, Any]:
    raw = run_git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", str(SKILL_RELATIVE))
    entries: list[dict[str, Any]] = []
    for item in raw.split("\x00"):
        if not item:
            continue
        header, separator, path = item.partition("\t")
        if not separator:
            raise UpgradeError("tree-read-failed", f"cannot parse skill tree entry: {item!r}")
        fields = header.split()
        if len(fields) != 3 or fields[1] != "blob":
            raise UpgradeError("tree-read-failed", f"unexpected skill tree entry: {item!r}")
        mode, _kind, object_id = fields
        size = int(run_git(repo, "cat-file", "-s", object_id).strip())
        entries.append({"mode": mode, "object": object_id, "path": path, "size": size})
    entries.sort(key=lambda value: value["path"])
    digest = hashlib.sha256()
    for entry in entries:
        digest.update(
            f"{entry['mode']}\t{entry['object']}\t{entry['path']}\t{entry['size']}\n".encode(
                "utf-8", "surrogateescape"
            )
        )
    return {"root": str(SKILL_RELATIVE), "file_count": len(entries), "files": entries, "digest": digest.hexdigest()}


def relation(source: Path, source_commit: str, target_commit: str) -> dict[str, Any]:
    def is_ancestor(older: str, newer: str) -> bool:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", older, newer],
            cwd=str(source),
            env=env,
            capture_output=True,
            check=False,
        )
        if result.returncode not in (0, 1):
            raise UpgradeError("git-command-failed", "cannot determine HEAD relation", {"exit_code": result.returncode})
        return result.returncode == 0

    target_ancestor = is_ancestor(target_commit, source_commit)
    source_ancestor = is_ancestor(source_commit, target_commit)
    return {
        "target_head_is_source_ancestor": target_ancestor,
        "source_head_is_target_ancestor": source_ancestor,
        "equal": source_commit == target_commit,
        "status": "equal" if source_commit == target_commit else ("fast-forward" if target_ancestor else "non-fast-forward"),
    }


def diff_stats(repo: Path, target_commit: str, source_commit: str) -> dict[str, Any]:
    raw = run_git(repo, "diff", "--numstat", target_commit, source_commit)
    files = insertions = deletions = binary_files = 0
    for line in raw.splitlines():
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        files += 1
        if fields[0] == "-" or fields[1] == "-":
            binary_files += 1
        else:
            insertions += int(fields[0])
            deletions += int(fields[1])
    commits = int(run_git(repo, "rev-list", "--count", f"{target_commit}..{source_commit}").strip() or "0")
    shortstat = run_git(repo, "diff", "--shortstat", target_commit, source_commit).strip()
    return {"commits_to_apply": commits, "files_changed": files, "insertions": insertions, "deletions": deletions, "binary_files": binary_files, "shortstat": shortstat}


def build_manifest(args: argparse.Namespace, *, require_clean: bool = True) -> dict[str, Any]:
    source = clean_path(args.source_worktree, option="--source-worktree")
    target = clean_path(args.target_repo, option="--target-repo")
    task_root = clean_path(args.task_root, option="--task-root") if args.task_root else Path.cwd().resolve()
    source_info = repo_info(source, "source")
    target_info = repo_info(target, "target")
    if os.path.samefile(source, target):
        raise UpgradeError("same-worktree", "source and target must be different worktrees")
    if source_info["git_common_dir"] != target_info["git_common_dir"]:
        raise UpgradeError("wrong-repo", "source and target must be worktrees of the same repository")
    source_status = status_lines(source)
    target_status = status_lines(target)
    if require_clean and source_status:
        raise UpgradeError("dirty-source", "source worktree is dirty; commit or clean it before upgrading", {"status": source_status})
    if require_clean and target_status:
        raise UpgradeError("dirty-target", "target worktree is dirty; clean it before upgrading", {"status": target_status})
    source_branch, source_commit, source_ref = branch_and_commit(source, "source")
    target_branch, target_commit, target_ref = branch_and_commit(target, "target")
    require_branch_ref(source, source_branch, "source")
    require_branch_ref(target, target_branch, "target")
    source_tree = tree_manifest(source, source_commit)
    target_tree = tree_manifest(target, target_commit)
    head_relation = relation(source, source_commit, target_commit)
    return {
        "schema": "hermes-task-framework-upgrade/v1",
        "script_version": SCRIPT_VERSION,
        "source": {**source_info, "branch": source_branch, "ref": source_ref, "commit": source_commit, "dirty": bool(source_status), "status": source_status},
        "target": {**target_info, "branch": target_branch, "ref": target_ref, "commit": target_commit, "dirty": bool(target_status), "status": target_status},
        "task_root": str(task_root),
        "head_relation": head_relation,
        "skill_tree": {"source": source_tree, "target": target_tree, "equal": source_tree["digest"] == target_tree["digest"]},
        "diff": diff_stats(source, target_commit, source_commit),
    }


def plan(manifest: dict[str, Any]) -> dict[str, Any]:
    relation_data = manifest["head_relation"]
    target = manifest["target"]
    source = manifest["source"]
    allowed = relation_data["target_head_is_source_ancestor"]
    return {
        "mode": "dry-run",
        "action": "local fast-forward only",
        "allowed": allowed,
        "reason": None if allowed else "non-fast-forward: target HEAD is not an ancestor of source HEAD",
        "target_branch": target["branch"],
        "target_ref": target["ref"],
        "old_target_commit": target["commit"],
        "new_target_commit": source["commit"],
        "writes": [] if not allowed else ["target checked-out worktree and local branch only (on --apply)"],
        "remote_operations": [],
        "diff": manifest["diff"],
    }


def backup_paths(target: Path, target_branch: str) -> tuple[str, Path]:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", target_branch).strip("-") or "branch"
    base = f"refs/backup/task-framework-upgrade/{timestamp}-{slug}"
    index = 0
    while True:
        suffix = "" if index == 0 else f"-{index}"
        ref = base + suffix
        exists = subprocess.run(["git", "show-ref", "--verify", "--quiet", ref], cwd=str(target), check=False).returncode == 0
        if not exists:
            git_path = Path(run_git(target, "rev-parse", "--git-path", "task-framework-upgrade-backups").strip())
            if not git_path.is_absolute():
                git_path = (target / git_path).resolve()
            manifest_path = git_path / (ref.rsplit("/", 1)[-1] + ".json")
            if not manifest_path.exists():
                return ref, manifest_path
        index += 1


def apply_upgrade(args: argparse.Namespace) -> dict[str, Any]:
    manifest = build_manifest(args, require_clean=True)
    if not manifest["head_relation"]["target_head_is_source_ancestor"]:
        raise UpgradeError("non-fast-forward", "refusing apply: target HEAD is not an ancestor of source HEAD", {"manifest": manifest})
    target = Path(manifest["target"]["worktree_path"])
    source_commit = manifest["source"]["commit"]
    target_commit = manifest["target"]["commit"]
    ref, manifest_path = backup_paths(target, manifest["target"]["branch"])
    run_git(target, "update-ref", ref, target_commit, "")
    backup = {
        "schema": "hermes-task-framework-upgrade-backup/v1",
        "created_at": datetime.now(UTC).isoformat(),
        "backup_ref": ref,
        "target_branch": manifest["target"]["branch"],
        "target_commit_before_apply": target_commit,
        "source_commit_requested": source_commit,
        "target_repo": manifest["target"]["repo_root"],
        "restore": f"git -C {target} update-ref refs/heads/{manifest['target']['branch']} {ref} {source_commit}",
    }
    manifest_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with manifest_path.open("x", encoding="utf-8") as handle:
            json.dump(backup, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(manifest_path, 0o600)
    except Exception as exc:
        raise UpgradeError("backup-manifest-failed", f"backup ref created but manifest could not be written: {exc}", {"backup_ref": ref}) from exc
    if target_commit != source_commit:
        run_git(target, "merge", "--ff-only", "--no-edit", source_commit)
    result = build_manifest(args, require_clean=True)
    if result["target"]["commit"] != source_commit or not result["skill_tree"]["equal"]:
        raise UpgradeError("readback-mismatch", "apply readback did not match source", {"manifest": result, "backup_ref": ref})
    return {"manifest": result, "backup": backup, "backup_manifest": str(manifest_path), "plan": plan(manifest)}


def verify(args: argparse.Namespace) -> dict[str, Any]:
    manifest = build_manifest(args, require_clean=True)
    source = manifest["source"]
    target = manifest["target"]
    checks = {"target_branch_present": target["branch"] != "(detached)", "target_head_equals_source": target["commit"] == source["commit"], "target_clean": not target["dirty"], "skill_tree_digest_equal": manifest["skill_tree"]["equal"]}
    if not all(checks.values()):
        raise UpgradeError("verify-failed", "target readback does not match source", {"checks": checks, "manifest": manifest})
    return {"verified": True, "checks": checks, "manifest": manifest}


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Safely plan or locally fast-forward task-framework between clean worktrees.")
    parser.add_argument("--source-worktree", default=str(DEFAULT_SOURCE), help="clean source worktree (default: this repository)")
    parser.add_argument("--target-repo", required=True, help="clean, non-bare target worktree")
    parser.add_argument("--task-root", default=None, help="existing task root to record in JSON (default: current directory)")
    sub = parser.add_subparsers(dest="command", required=False)
    for name in ("preflight", "manifest", "dry-run", "apply", "verify"):
        sub.add_parser(name, help=f"{name} the guarded local upgrade")
    args = parser.parse_args(argv)
    if args.command is None:
        args.command = "dry-run"
    return args


def emit_error(exc: UpgradeError) -> int:
    payload = {"ok": False, "error": {"code": exc.code, "message": str(exc), **exc.details}}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 2


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv if argv is not None else sys.argv[1:])
        if args.command == "apply":
            print(json.dumps({"ok": True, **apply_upgrade(args)}, indent=2, sort_keys=True))
        elif args.command == "verify":
            print(json.dumps({"ok": True, **verify(args)}, indent=2, sort_keys=True))
        else:
            manifest = build_manifest(args, require_clean=True)
            output: dict[str, Any] = {"ok": True, "manifest": manifest}
            if args.command == "dry-run":
                output["plan"] = plan(manifest)
                if not output["plan"]["allowed"]:
                    output["ok"] = False
                    output["error"] = {"code": "non-fast-forward", "message": output["plan"]["reason"]}
            print(json.dumps(output, indent=2, sort_keys=True))
            return 0 if output["ok"] else 2
        return 0
    except UpgradeError as exc:
        return emit_error(exc)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return emit_error(UpgradeError("unexpected-failure", str(exc)))


if __name__ == "__main__":
    raise SystemExit(main())
