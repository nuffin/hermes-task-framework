"""Physical task discovery. A directory match never grants mutation authority."""
from collections import deque
from pathlib import Path
import re


def hash6(path: Path) -> str | None:
    match = re.search(r"-([a-z0-9]{6})\Z", path.name)
    return match.group(1) if match else None


def _marked(path: Path) -> bool:
    return any(not marker.is_symlink() and marker.is_file()
               for marker in (path / "TASK.md", path / ".hermes-task.json"))


def discover(root: Path, *, dated_only: bool = False):
    """Walk only real root tasks and their direct subtasks directories, breadth first."""
    root = root.absolute()
    if any(p.is_symlink() for p in (*reversed(root.parents), root)) or not root.is_dir():
        return
    pending = deque([root])
    seen = set()
    while pending:
        folder = pending.popleft()
        if folder.is_symlink() or not folder.is_dir():
            continue
        st = folder.stat()
        identity = (st.st_dev, st.st_ino)
        if identity in seen:
            continue
        seen.add(identity)
        for task in sorted(folder.iterdir(), reverse=True):
            if folder == root and dated_only and not task.name.startswith(("2", "child-")):
                continue
            if task.is_symlink() or not task.is_dir() or not _marked(task):
                continue
            yield task
            pending.append(task / "subtasks")


def hash_index(root: Path) -> dict[str, list[Path]]:
    result: dict[str, list[Path]] = {}
    for task in discover(root):
        key = hash6(task)
        if key:
            result.setdefault(key, []).append(task)
    return result


def lookup(index: dict[str, list[Path]], key: str, root: Path) -> Path | None:
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9]{6}", key):
        raise ValueError(f"invalid task hash: {key!r}")
    candidates = index.get(key, [])
    # Preserve compatibility with a stale top-level copy of a migrated child.
    nested = [p for p in candidates if p.parent != root.absolute()]
    matches = nested or candidates
    if len(matches) > 1:
        raise ValueError(f"ambiguous task hash {key!r}: {matches}")
    return matches[0] if matches else None
