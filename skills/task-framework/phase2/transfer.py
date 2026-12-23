"""Private Linux transfer primitives; not a task writer or a user-facing API.

The caller owns the source and destination leases and must exclude outside
writers. A verified stage is disposable until a journaled publisher takes it.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from typing import Iterator

from scripts.relocate_relative_symlinks import scan
from .runtime import assert_safe_path


class TransferError(RuntimeError):
    """The source or the copy cannot be proven safe to publish."""


@dataclass(frozen=True)
class Inventory:
    digest: str
    entries: int
    bytes_unique: int


def _file_digest(path: Path, expected: os.stat_result) -> str:
    digest = sha256()
    # O_NONBLOCK avoids hanging if a path becomes a FIFO between lstat/open.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        actual = os.fstat(handle.fileno())
        if not stat.S_ISREG(actual.st_mode) or not os.path.samestat(expected, actual):
            raise TransferError(f"file replaced during scan: {path}")
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        final = os.fstat(handle.fileno())
        if (final.st_size, final.st_ctime_ns) != (expected.st_size, expected.st_ctime_ns):
            raise TransferError(f"file changed during scan: {path}")
    return digest.hexdigest()


def inventory(root: Path) -> Inventory:
    """Hash physical content, metadata, symlink text and relative hard-link groups.

    Include non-indexed files. Never hash a symlink target. Device and inode
    numbers are local to each side and must not appear in the portable digest.
    """
    root = assert_safe_path(root, allow_missing=False)
    if not root.is_dir():
        raise TransferError("source is not a task directory")
    device = root.stat().st_dev
    todo = [root]
    entries = {}
    seen = set()
    files = {}
    groups = defaultdict(list)
    size = 0
    while todo:
        path = todo.pop()
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        key = (info.st_dev, info.st_ino)
        if info.st_dev != device:
            raise TransferError(f"nested mount requires separate transfer: {relative}")
        if stat.S_ISDIR(info.st_mode):
            if key in seen:
                raise TransferError(f"repeated directory: {relative}")
            seen.add(key)
            todo.extend(path.iterdir())
            payload = None
        elif stat.S_ISREG(info.st_mode):
            groups[key].append(relative)
            if key not in files:
                files[key] = (_file_digest(path, info), info.st_nlink)
                size += info.st_size
            payload = files[key][0]
        elif stat.S_ISLNK(info.st_mode):
            if info.st_nlink != 1:
                raise TransferError(f"multiply linked symlink: {relative}")
            payload = os.readlink(path)
        else:
            raise TransferError(f"special file cannot be staged: {relative}")
        attrs = {name: sha256(os.getxattr(path, name, follow_symlinks=False)).hexdigest()
                 for name in os.listxattr(path, follow_symlinks=False)}
        entries[relative] = (info.st_mode, info.st_uid, info.st_gid, info.st_mtime_ns, attrs, payload)
    hardlinks = []
    for key, members in groups.items():
        if len(members) != files[key][1]:
            raise TransferError(f"external hard link or changed group: {members[0]}")
        if len(members) > 1:
            hardlinks.append(sorted(members))
    encoded = json.dumps([entries, sorted(hardlinks)], sort_keys=True, ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
    return Inventory(sha256(encoded).hexdigest(), len(entries), size)


def _copy_archive(source: Path, stage: Path) -> None:
    # GNU cp preserves hard links, ACLs and extended attributes. The separate
    # inventory check also covers attributes cp -a can silently fail to copy.
    subprocess.run(["/usr/bin/cp", "--archive", "--no-dereference", "--one-file-system",
                    "--no-target-directory", "--", str(source), str(stage)], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _rename_noreplace(source: Path, destination: Path) -> None:
    """One atomic Linux rename. Never degrade to a check followed by replace."""
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise TransferError("atomic no-replace rename unavailable") from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), no_replace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _flush(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class VerifiedStage:
    source: Path
    destination: Path
    path: Path
    manifest: Inventory
    directory_identity: tuple[int, int]


def publish_stage(verified: VerifiedStage, destination: Path, *, expected_digest: str) -> None:
    """Publish only a verified private payload on the destination filesystem.

    The caller must journal intent first. A failure after rename may have
    published: recover by checking both paths, never repeat blindly.
    """
    if not isinstance(verified, VerifiedStage):
        raise TransferError("a verified stage is required")
    stage = assert_safe_path(verified.path, allow_missing=False)
    destination = assert_safe_path(destination)
    directory = stage.parent.stat()
    if (destination != verified.destination or expected_digest != verified.manifest.digest
            or verified.directory_identity != (directory.st_dev, directory.st_ino)):
        raise TransferError("stage binding changed")
    if (stage.name != "payload" or stage.parent.parent != destination.parent
            or not stage.parent.name.startswith(".reparent-")
            or stat.S_IMODE(stage.parent.stat().st_mode) != 0o700
            or stage.parent.stat().st_uid != os.geteuid() or ".." in destination.parts
            or ".." in stage.parts or destination == stage.parent):
        raise TransferError("not a private stage for this destination")
    if inventory(stage).digest != expected_digest:
        raise TransferError("stage changed before publication")
    def failed(error):
        raise error
    for folder, _, names in os.walk(stage, topdown=False, onerror=failed, followlinks=False):
        for name in names:
            entry = Path(folder) / name
            if stat.S_ISREG(entry.lstat().st_mode):
                _flush(entry)
        _flush(Path(folder))
    _flush(stage.parent)
    if inventory(verified.source) != verified.manifest:
        raise TransferError("source changed since staging")
    _require_stable_links(verified.source, destination)
    _rename_noreplace(stage, destination)
    _flush(destination.parent)
    _flush(stage.parent)
    if inventory(destination).digest != expected_digest:
        raise TransferError("published tree differs from staged manifest")


def _require_stable_links(source: Path, destination: Path) -> None:
    if any(row["action"] != "keep" for row in scan(source, destination)):
        raise TransferError("link target changes or requires manual review")


@contextmanager
def staged_copy(source: Path, destination: Path, *, expected_digest: str) -> Iterator[VerifiedStage]:
    """Copy into a fresh private container on the destination filesystem.

    No source cleanup, publication, task mutations, or cross-device rename
    fallback here. Cleanup is limited to the newly allocated private container.
    """
    source = assert_safe_path(source, allow_missing=False)
    destination = assert_safe_path(destination)
    if (source.is_relative_to(destination) or destination.is_relative_to(source)
            or ".." in source.parts or ".." in destination.parts):
        raise TransferError("source and destination must be disjoint")
    if not destination.parent.is_dir() or os.path.lexists(destination):
        raise TransferError("missing destination parent or occupied destination")
    original = inventory(source)
    if original.digest != expected_digest:
        raise TransferError("source changed before copy")
    _require_stable_links(source, destination)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".reparent-") as directory:
        stage = Path(directory) / "payload"
        _copy_archive(source, stage)
        if inventory(stage) != original:
            raise TransferError("copy differs from source manifest")
        if inventory(source) != original:
            raise TransferError("source changed during copy")
        if os.path.lexists(destination):
            raise TransferError("destination appeared during copy")
        info = stage.parent.stat()
        yield VerifiedStage(source, destination, stage, original, (info.st_dev, info.st_ino))
