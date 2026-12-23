"""Opt-in external text references. Neither entry point runs during placement."""
import os
from pathlib import Path
import re
import stat
import tempfile

from .mutation import MutationRejected
from .repair import _approval_ok
from .runtime import assert_safe_path, file_read_lock, readback_runtime
from .transfer import _flush
from .validator import content_digest


def _mapping(service, receipt_id):
    snapshot = readback_runtime(service.root)
    matches = [r for r in snapshot["receipts"] if r["receipt_id"] == receipt_id
               and r["kind"] in {"reparent", "subtree-relocate"} and "old_location" in r["result"]]
    if len(matches) != 1:
        raise ValueError("expected one verified placement receipt")
    receipt = matches[0]
    result = receipt["result"]
    if result["new_location"] != str(service.root) or result["old_location"] == result["new_location"]:
        raise ValueError("not a current path-changing placement")
    return result["old_location"], result["new_location"], receipt["digest"]


def _read(path, root):
    assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("external target must be a single-link regular file")
        return stream.read(), stat.S_IMODE(info.st_mode)


def _scan(service, external_root, receipt_id):
    root = Path(external_root)
    if not root.is_absolute() or ".." in root.parts or not assert_safe_path(root, allow_missing=False).is_dir():
        raise ValueError("an explicit absolute external directory is required")
    old, new, digest = _mapping(service, receipt_id)
    if (root.is_relative_to(service.authorized_root) or service.authorized_root.is_relative_to(root)
            or root.is_relative_to(old) or Path(old).is_relative_to(root) or ".git" in root.parts
            or any((parent / "task-contract.yaml").exists() for parent in (root, *root.parents))):
        raise MutationRejected("TARGET_NOT_AUTHORIZED", "external scope overlaps task storage")
    pattern = re.compile(r"(?<![\w./-])" + re.escape(old) + r"(?=$|[/\s'\"`),;\]])")
    changes, skipped, replacements = [], [], {}
    pending = [root]
    while pending:
        directory = pending.pop()
        assert_safe_path(directory, root=root, allow_missing=False)
        for path in sorted(directory.iterdir()):
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            if path.name == ".git" or stat.S_ISLNK(info.st_mode):
                skipped.append(rel)
            elif stat.S_ISDIR(info.st_mode):
                if os.path.lexists(path / "task-contract.yaml"):
                    skipped.append(rel)
                else:
                    pending.append(path)
            elif (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8 * 1024 * 1024
                  or info.st_uid != os.geteuid() or info.st_mode & 0o6000 or os.listxattr(path, follow_symlinks=False)):
                skipped.append(rel)
            else:
                data, mode = _read(path, root)
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    skipped.append(rel)
                    continue
                if "\x00" in text:
                    skipped.append(rel)
                    continue
                updated, count = pattern.subn(lambda _: new, text)
                if count:
                    replacements[rel] = updated.encode()
                    changes.append(dict(file=rel, count=count, before=content_digest(data), mode=mode,
                                        after=content_digest(replacements[rel])))
    plan = dict(operation="reference-migrate", scope="external-references", root=str(service.root),
                authorized_root=str(service.authorized_root), external_root=str(root), receipt_digest=digest,
                old_location=old, new_location=new, changes=changes, skipped=skipped)
    plan["plan_digest"] = content_digest(plan)
    return plan, replacements


def preview(service, external_root, receipt_id):
    with file_read_lock(service.root):
        plan, _ = _scan(service, external_root, receipt_id)
    return dict(command="reference-migration-plan", mode="Q", ok=True, code="OK", plan=plan,
                exit_code=0, write_set=[], readback=True, mutation_applied=False)


def apply(service, external_root, receipt_id, plan, actor, approval):
    from phase3.service import error_result
    identity = service._identity(actor)
    with file_read_lock(service.root):
        current, outputs = _scan(service, external_root, receipt_id)
        if current != plan:
            raise MutationRejected("CAS_CONFLICT", "external references have changed; rescan")
        if not _approval_ok(approval, current["plan_digest"], identity, str(service.authorized_root), current["scope"]):
            raise MutationRejected("APPROVAL_REQUIRED", "need separate approval for the reference plan")
        root = Path(external_root)
        changed = []
        try:
            for row in current["changes"]:
                path = root / row["file"]
                assert_safe_path(path, root=root, allow_missing=False, require_regular=True)
                fd, temp = tempfile.mkstemp(prefix=".reference-", dir=path.parent)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(outputs[row["file"]])
                        stream.flush()
                        os.fchmod(stream.fileno(), row["mode"])
                        os.fsync(stream.fileno())
                    data, mode = _read(path, root)
                    if content_digest(data) != row["before"] or mode != row["mode"]:
                        raise RuntimeError("external reference changed during apply")
                    os.replace(temp, path)
                    changed.append(str(path))
                    _flush(path.parent)
                    if content_digest(_read(path, root)[0]) != row["after"]:
                        raise RuntimeError("reference readback mismatch")
                finally:
                    Path(temp).unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError) as exc:
            return error_result("RECOVERY_REQUIRED" if changed else "BLOCKED", str(exc),
                                mutation_applied=bool(changed), details={"changed": changed, "rescan": True})
    return dict(command="reference-migrate", mode="W", ok=True, code="OK", plan_digest=current["plan_digest"],
                exit_code=0, write_set=changed, readback=True, mutation_applied=bool(changed))
