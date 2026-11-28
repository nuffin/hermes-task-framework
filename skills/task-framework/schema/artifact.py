"""Read-only Phase 1 artifact-tree structural inspection.

The inspector deliberately performs no repair, projection, lock, cache, or other
writes.  It checks the ownership boundaries needed by the versioned schemas:
the task contract and step briefs are canonical, while Markdown/metadata/INDEX
are projections.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .core import SchemaError, canonical_digest, parse_document, parse_json
from scope import iter_scoped_paths

CANONICAL_NAMES = {"task-contract.yaml", "task-contract.yml", "task-contract.json"}
PROJECTION_NAMES = {"TASK.md", "metadata", "INDEX", "TODO.md", "LOG.md", "MEMORY.md"}
REQUIRED_ROOT = {"task-contract.yaml", "TASK.md", "metadata", "INDEX"}
REQUIRED_RUNTIME = {"runtime/state/events.jsonl"}
REQUIRED_STEP = {"BRIEF.yaml", "TODO.md", "LOG.md", "MEMORY.md"}


@dataclass(frozen=True)
class StructuralFinding:
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class ArtifactTreeReport:
    root: str
    valid: bool
    findings: tuple[StructuralFinding, ...]
    files: tuple[str, ...]
    contract_digest: str | None = None

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(f.code for f in self.findings)

    @property
    def structural_findings(self) -> tuple[StructuralFinding, ...]:
        return self.findings


class ArtifactTreeError(SchemaError):
    """Raised only for an unreadable/non-directory inspection root."""


def _finding(items: list[StructuralFinding], code: str, path: str, message: str) -> None:
    items.append(StructuralFinding(code, path, message))


def _regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def _regular_dir(path: Path) -> bool:
    return not path.is_symlink() and path.is_dir()


def _relative_files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in iter_scoped_paths(root) if p.is_symlink() or p.is_file())


def _read(root: Path, rel: str) -> str | None:
    path = root / rel
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _projection_reverse_write(rel: str, text: str) -> bool:
    if rel == "metadata":
        try:
            value = parse_json(text)
        except SchemaError:
            return True
        if isinstance(value, dict) and any(k in value for k in ("schema", "version", "execution_state", "acceptance_state", "epoch")):
            return True
    # A projection containing canonical contract assignments is an attempted
    # reverse write, not merely ordinary prose mentioning a task state.
    if rel.endswith(".md"):
        for key in ("schema", "task_id", "execution_state", "acceptance_state", "epoch"):
            if any(line.lstrip().startswith(f"{key}:") for line in text.splitlines()):
                return True
    return "reverse-write" in text.lower() or "reverse_write" in text.lower()


def inspect_artifact_tree(root: str | Path) -> ArtifactTreeReport:
    """Inspect *root* without changing it and return deterministic findings."""
    root = Path(root)
    if root.is_symlink() or not root.exists() or not root.is_dir():
        raise ArtifactTreeError(f"artifact root is not a directory: {root}")
    findings: list[StructuralFinding] = []
    files = _relative_files(root)
    for rel in files:
        candidate = root / rel
        if candidate.is_symlink():
            try:
                candidate.resolve().relative_to(root.resolve())
            except ValueError:
                _finding(findings, "SYMLINK_ESCAPE", rel, "symlink target escapes artifact root")
            else:
                if not rel == "input" and not rel.startswith("input/"):
                    _finding(findings, "SYMLINK_REFUSED", rel, "control or projection symlink is not accepted")
    canonical = [name for name in files if name in CANONICAL_NAMES]
    if len(canonical) != 1:
        code = "DUPLICATE_AUTHORITY" if len(canonical) > 1 else "MISSING_CONTRACT"
        _finding(findings, code, ".", "exactly one task-contract canonical source is required")
    if ".hermes-task.json" in files or ".todo-continuation.json" in files or any(
        p.startswith(("legacy/", "old-task/")) for p in files
    ):
        _finding(findings, "LEGACY_ARTIFACT", ".", "legacy task artifacts are not accepted by the Phase 1 tree")

    for name in REQUIRED_ROOT:
        if not _regular_file(root / name):
            _finding(findings, "MISSING_REQUIRED", name, f"missing required root artifact: {name}")
    for rel in REQUIRED_RUNTIME:
        if not _regular_file(root / rel):
            _finding(findings, "MISSING_REQUIRED", rel, f"missing required runtime artifact: {rel}")
    for rel in files:
        if rel in PROJECTION_NAMES or rel.endswith(("/TASK.md", "/TODO.md", "/LOG.md", "/MEMORY.md")):
            text = _read(root, rel) or ""
            if _projection_reverse_write(rel, text):
                _finding(findings, "PROJECTION_REVERSE_WRITE", rel, "projection appears to define canonical fields")

    step_dirs = sorted({str(Path(p).parent) for p in files if p.startswith("runtime/steps/") and "/" in p[14:]})
    for step in step_dirs:
        if step == "runtime/steps":
            continue
        for name in REQUIRED_STEP:
            rel = f"{step}/{name}"
            if not _regular_file(root / rel):
                _finding(findings, "MISSING_REQUIRED", rel, f"missing required step artifact: {name}")
        brief = root / f"{step}/BRIEF.yaml"
        if _regular_file(brief):
            try:
                brief_text = brief.read_text(encoding="utf-8")
                brief_format = "json" if brief_text.lstrip().startswith("{") else "yaml"
                parse_document(brief_text, "step-brief", format=brief_format, source_path=brief.name)
            except SchemaError as exc:
                _finding(findings, "INVALID_BRIEF", str(brief.relative_to(root)), str(exc))

    contract_digest = None
    contract = None
    contract_path = next((root / n for n in ("task-contract.yaml", "task-contract.yml", "task-contract.json") if _regular_file(root / n)), None)
    if contract_path:
        try:
            contract = parse_document(contract_path.read_text(encoding="utf-8"), "task-contract", source_path=contract_path.name)
            contract_digest = canonical_digest(contract)
        except SchemaError as exc:
            _finding(findings, "INVALID_CONTRACT", str(contract_path.relative_to(root)), str(exc))

    # Runtime handoff records are canonical data, not opaque fixture blobs.
    # Validate every record, bind it to the replay stream, and verify evidence
    # bytes before considering the artifact tree valid.
    from phase2.validator import content_digest
    events: list[dict] = []
    events_path = root / "runtime" / "state" / "events.jsonl"
    if _regular_file(events_path) and contract is not None:
        try:
            from phase2.runtime import _initial_state, _normalize_event, reduce_events
            for number, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    raise SchemaError(f"blank runtime event line {number}")
                parse_json(line)
                checked = parse_document(line, "runtime-event", format="json", source_path=f"events.jsonl:{number}")
                normalized = _normalize_event(checked)
                if normalized.get("source_digest") != checked.get("source_digest"):
                    raise SchemaError(f"event source_digest mismatch at line {number}")
                events.append(normalized)
            reduce_events(events, initial=_initial_state(contract["task_id"], int(contract.get("epoch", 0))))
        except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            _finding(findings, "INVALID_RUNTIME", "runtime/state/events.jsonl", str(exc))
    receipts_dir = root / "runtime" / "receipts"
    event_digests = {content_digest(event): event for event in events}
    if receipts_dir.is_symlink():
        _finding(findings, "SYMLINK_REFUSED", "runtime/receipts", "receipt directory symlink is not accepted")
    elif _regular_dir(receipts_dir) and contract is not None:
        try:
            from phase2.receipts import _check as check_receipt
            for path in sorted(receipts_dir.glob("*.json")):
                if path.is_symlink():
                    _finding(findings, "SYMLINK_REFUSED", str(path.relative_to(root)), "receipt symlink is not accepted")
                    continue
                if not path.is_file():
                    continue
                receipt = check_receipt(parse_json(path.read_text(encoding="utf-8")))
                source = event_digests.get(receipt.get("source_digest"))
                if source is None or receipt.get("task_id") != contract["task_id"]:
                    raise SchemaError(f"receipt is not bound to a replayed event: {path.name}")
        except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            _finding(findings, "INVALID_RECEIPT", "runtime/receipts", str(exc))
    for event in events:
        payload = event.get("payload") or {}
        evidence_values = list(event.get("evidence") or [])
        if isinstance(payload, dict):
            evidence_values.extend(payload.get("evidence") or [])
        for evidence in evidence_values:
            try:
                evidence_document = dict(evidence)
                evidence_document.setdefault("schema", "evidence")
                evidence_document.setdefault("version", "v1")
                checked = parse_document(json.dumps(evidence_document), "evidence", format="json", source_path="event.evidence")
                candidate = root / checked["path"]
                if candidate.is_symlink() or not candidate.is_file():
                    raise SchemaError(f"evidence path is not a regular file: {checked['path']}")
                digest = content_digest(candidate.read_bytes())
                if checked["digest"] != digest or checked["readback_digest"] != digest:
                    raise SchemaError(f"evidence digest mismatch: {checked['evidence_id']}")
            except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
                _finding(findings, "INVALID_EVIDENCE", "runtime/evidence", str(exc))

    index_path = root / "INDEX"
    if index_path.is_symlink():
        _finding(findings, "SYMLINK_REFUSED", "INDEX", "INDEX symlink is not accepted")
    elif _regular_file(index_path):
        try:
            index = parse_json(index_path.read_text(encoding="utf-8"))
            if not isinstance(index, dict):
                raise SchemaError("INDEX must be a JSON object")
            listed = index.get("entries")
            expected = sorted(p for p in files if p != "INDEX")
            if listed != expected:
                _finding(findings, "INDEX_DRIFT", "INDEX", "INDEX entries do not match the read-only artifact tree")
            if contract_digest is not None and index.get("contract_digest") != contract_digest:
                _finding(findings, "INDEX_DRIFT", "INDEX", "INDEX contract_digest differs from canonical contract")
        except (SchemaError, json.JSONDecodeError) as exc:
            _finding(findings, "INDEX_DRIFT", "INDEX", f"invalid INDEX: {exc}")

    return ArtifactTreeReport(str(root), not findings, tuple(findings), tuple(files), contract_digest)


# Short aliases make the additive API convenient without exposing a command.
parse_artifact_tree = inspect_artifact_tree
validate_artifact_tree = inspect_artifact_tree

__all__ = [
    "ArtifactTreeError", "ArtifactTreeReport", "StructuralFinding",
    "inspect_artifact_tree", "parse_artifact_tree", "validate_artifact_tree",
]
