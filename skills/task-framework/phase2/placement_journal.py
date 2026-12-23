"""Collection journal: append-only transactions; never interpret a torn tail as success."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import stat

from schema import parse_json
from .runtime import RuntimeIntegrityError, assert_safe_path
from .validator import canonicalize, content_digest

NAME = ".reparent-journal.jsonl"
_owner: ContextVar[str | None] = ContextVar("placement_transaction", default=None)
FINAL = {"committed", "aborted"}
NEXT = {None: {"prepared"}, "prepared": {"publishing", "aborted"},
        "publishing": {"publishing", "published", "aborted"},
        "published": {"verified", "aborted"}, "verified": {"committed"}}


def append_line(path, row, *, create=False):
    assert_safe_path(path, require_regular=True, allow_missing=create)
    data = (canonicalize(row) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeIntegrityError("unsafe append target")
        if os.write(fd, data) != len(data):
            raise RuntimeIntegrityError("incomplete append")
        os.fsync(fd)
    finally:
        os.close(fd)
    if create:
        from .transfer import _flush
        _flush(path.parent)


def history(root):
    path = assert_safe_path(root / NAME, root=root, require_regular=True)
    if not path.exists():
        return {}, None
    if path.stat().st_nlink != 1:
        raise RuntimeIntegrityError("unsafe placement journal")
    records, tip = {}, None
    try:
        with path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    raise ValueError("torn tail")
                row = parse_json(line.decode())
                digest = row.pop("digest")
                if row["previous"] != tip or content_digest(row) != digest:
                    raise ValueError("invalid digest chain")
                tip = digest
                key = row["request_id"]
                if row["phase"] == "prepared":
                    plan = row["plan"]
                    if (key != plan["request"]["request_id"] or str(root) not in plan["roots"]
                            or content_digest(plan) != row["transaction"] or key in records):
                        raise ValueError("ambiguous placement")
                    records[key] = {"phase": None, "plan": plan, "transaction": row["transaction"]}
                entry = records[key]
                if row["transaction"] != entry["transaction"] or row["phase"] not in NEXT[entry["phase"]]:
                    raise ValueError("invalid transition")
                entry["phase"] = row["phase"]
                if row["phase"] == "publishing":
                    entry["identity"] = row["identity"]
                if row["phase"] == "verified":
                    entry["receipts"] = row["receipts"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeIntegrityError(f"invalid placement journal: {exc}") from exc
    return records, tip


def advance(root, plan, phase, **details):
    entries, tip = history(root)
    key = plan["request"]["request_id"]
    tx = content_digest(plan)
    current = entries.get(key, {})
    if (current and current["transaction"] != tx) or phase not in NEXT.get(current.get("phase"), set()):
        raise RuntimeIntegrityError("placement journal CAS mismatch")
    row = dict(previous=tip, request_id=key, transaction=tx, phase=phase, **details)
    if phase == "prepared":
        row["plan"] = plan
    row["digest"] = content_digest(row)
    append_line(root / NAME, row, create=True)
    if history(root)[1] != row["digest"]:
        raise RuntimeIntegrityError("journal readback mismatch")


@contextmanager
def owning(plan):
    token = _owner.set(content_digest(plan))
    try:
        yield
    finally:
        _owner.reset(token)


def fence(root, path):
    for record in history(root)[0].values():
        if record["phase"] in FINAL or record["transaction"] == _owner.get():
            continue
        for part in record["plan"]["parts"]:
            for endpoint in (part["before"], part["after"]):
                if path.is_relative_to(endpoint) or Path(endpoint).is_relative_to(path):
                    raise RuntimeIntegrityError("placement pending: guarded recovery required")
