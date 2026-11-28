"""Fail-closed repository detection and explicit repository bootstrap policy."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

IGNORE_RULES = ("**/worktrees/", "**/repos/", "**/repositories/")
POLICIES = frozenset({"existing-only", "create-authorized"})


class RepositoryPolicyError(RuntimeError):
    """A repository disposition cannot be established under the supplied policy."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


@dataclass(frozen=True)
class RepositoryDisposition:
    policy: str | None
    detected: bool
    repository_root: Path | None
    created: bool
    ignore_path: Path | None
    ignore_rules: tuple[str, ...] = IGNORE_RULES

    def as_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy,
            "detected": self.detected,
            "repository_root": str(self.repository_root) if self.repository_root else None,
            "created": self.created,
            "ignore_path": str(self.ignore_path) if self.ignore_path else None,
            "ignore_rules": list(self.ignore_rules),
            "disposition": "created" if self.created else "existing" if self.detected else "blocked",
        }


def _reject_symlink_components(path: Path) -> None:
    raw = path.expanduser()
    current = Path(raw.anchor)
    for component in raw.parts[1:]:
        current /= component
        if current.is_symlink():
            raise RepositoryPolicyError(
                "TARGET_NOT_AUTHORIZED",
                f"repository path contains a symlink: {path}",
                details={"path": str(path), "reason": "symlink path component"},
            )


def _probe_path(task_root: Path) -> Path:
    path = task_root.expanduser()
    _reject_symlink_components(path)
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        raise RepositoryPolicyError(
            "TARGET_NOT_AUTHORIZED",
            f"repository probe is not a directory: {probe}",
            details={"path": str(path), "probe": str(probe)},
        )
    return probe


def detect_repository(task_root: str | Path) -> Path | None:
    """Find the owning Git repository for the canonical task root."""
    path = Path(task_root).expanduser()
    probe = _probe_path(path)
    try:
        output = subprocess.run(
            ["git", "-C", str(probe), "rev-parse", "--show-toplevel"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RepositoryPolicyError(
            "REPOSITORY_DETECTION_FAILED",
            f"Git repository detection failed for {path}: {exc}",
            details={"task_root": str(path), "probe": str(probe)},
        ) from exc
    if output.returncode != 0:
        return None
    value = output.stdout.strip()
    if not value:
        raise RepositoryPolicyError(
            "REPOSITORY_DETECTION_FAILED",
            f"Git returned an empty repository root for {path}",
            details={"task_root": str(path)},
        )
    repository_root = Path(value).resolve()
    try:
        path.resolve(strict=False).relative_to(repository_root)
    except ValueError as exc:
        raise RepositoryPolicyError(
            "REPOSITORY_DETECTION_FAILED",
            "detected repository does not own the canonical task root",
            details={"task_root": str(path), "repository_root": str(repository_root)},
        ) from exc
    return repository_root


def _ensure_regular_ignore_path(path: Path) -> None:
    _reject_symlink_components(path)
    if path.exists() and not path.is_file():
        raise RepositoryPolicyError(
            "TARGET_NOT_AUTHORIZED",
            f"repository ignore path is not a regular file: {path}",
            details={"path": str(path)},
        )


def _ensure_ignore_rules(repository_root: Path) -> Path:
    ignore_path = repository_root / ".gitignore"
    _ensure_regular_ignore_path(ignore_path)
    try:
        original = ignore_path.read_bytes() if ignore_path.exists() else b""
    except OSError as exc:
        raise RepositoryPolicyError(
            "REPOSITORY_IGNORE_UNREADABLE",
            f"cannot read repository ignore file: {ignore_path}: {exc}",
            details={"repository_root": str(repository_root), "ignore_path": str(ignore_path)},
        ) from exc

    lines = original.splitlines(keepends=True)
    seen: set[str] = set()
    output: list[bytes] = []
    for line in lines:
        text = line.rstrip(b"\r\n").decode("utf-8", errors="surrogateescape")
        if text in IGNORE_RULES:
            if text in seen:
                continue
            seen.add(text)
        output.append(line)
    missing = [rule for rule in IGNORE_RULES if rule not in seen]
    updated = b"".join(output)
    if missing:
        if updated and not updated.endswith((b"\n", b"\r")):
            updated += b"\n"
        updated += b"".join((rule.encode("ascii") + b"\n") for rule in missing)
    if updated != original:
        temporary = ignore_path.with_name(f".{ignore_path.name}.hermes-tmp-{os.getpid()}")
        try:
            temporary.write_bytes(updated)
            os.replace(temporary, ignore_path)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise RepositoryPolicyError(
                "REPOSITORY_IGNORE_UPDATE_FAILED",
                f"cannot update repository ignore file: {ignore_path}: {exc}",
                details={"repository_root": str(repository_root), "ignore_path": str(ignore_path)},
            ) from exc

    try:
        readback = ignore_path.read_bytes() if ignore_path.exists() else b""
    except OSError as exc:
        raise RepositoryPolicyError(
            "REPOSITORY_IGNORE_READBACK_FAILED",
            f"cannot read back repository ignore file: {ignore_path}: {exc}",
            details={"repository_root": str(repository_root), "ignore_path": str(ignore_path)},
        ) from exc
    counts = {
        rule: sum(line.rstrip(b"\r\n").decode("utf-8", errors="surrogateescape") == rule
                   for line in readback.splitlines(keepends=True))
        for rule in IGNORE_RULES
    }
    if any(count != 1 for count in counts.values()):
        raise RepositoryPolicyError(
            "REPOSITORY_IGNORE_READBACK_FAILED",
            "repository ignore rules failed exact readback",
            details={"ignore_path": str(ignore_path), "counts": counts, "required": list(IGNORE_RULES)},
        )
    return ignore_path


def prepare_repository(task_root: str | Path, *, policy: str | None = None) -> RepositoryDisposition:
    """Detect, authorize, initialize if explicitly permitted, and read back."""
    path = Path(task_root).expanduser()
    if policy is not None and policy not in POLICIES:
        raise RepositoryPolicyError(
            "REPOSITORY_POLICY_INVALID",
            f"unsupported repository bootstrap policy: {policy!r}",
            details={"policy": policy, "allowed": sorted(POLICIES)},
        )
    repository_root = detect_repository(path)
    if repository_root is None:
        if policy is None:
            raise RepositoryPolicyError(
                "REPOSITORY_POLICY_REQUIRED",
                "repository creation policy is required when the canonical task root is not inside Git",
                details={"task_root": str(path), "policy": None, "disposition": "unknown", "git_init": False},
            )
        if policy == "existing-only":
            raise RepositoryPolicyError(
                "REPOSITORY_REQUIRED",
                "existing-only repository policy forbids creating a repository",
                details={"task_root": str(path), "policy": policy, "disposition": "missing", "git_init": False},
            )
        _reject_symlink_components(path)
        path.mkdir(parents=True, exist_ok=True)
        try:
            result = subprocess.run(
                ["git", "-C", str(path), "init"],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RepositoryPolicyError(
                "REPOSITORY_BOOTSTRAP_FAILED",
                f"authorized repository bootstrap failed: {exc}",
                details={"task_root": str(path), "policy": policy, "git_init": True},
            ) from exc
        if result.returncode != 0:
            raise RepositoryPolicyError(
                "REPOSITORY_BOOTSTRAP_FAILED",
                result.stderr.strip() or "git init failed",
                details={"task_root": str(path), "policy": policy, "git_init": True, "stderr": result.stderr},
            )
        repository_root = detect_repository(path)
        if repository_root is None:
            raise RepositoryPolicyError(
                "REPOSITORY_BOOTSTRAP_READBACK_FAILED",
                "git init completed but repository detection failed on readback",
                details={"task_root": str(path), "policy": policy, "git_init": True},
            )
        created = True
    else:
        created = False
    ignore_path = _ensure_ignore_rules(repository_root)
    return RepositoryDisposition(policy, True, repository_root, created, ignore_path)


__all__ = [
    "IGNORE_RULES",
    "POLICIES",
    "RepositoryDisposition",
    "RepositoryPolicyError",
    "detect_repository",
    "prepare_repository",
]
