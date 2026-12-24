"""The stale-INDEX failure names the paths it saw, a resumed apply re-runs its own
rebuild-index when one concurrent write lands inside the readback window, a writer
that keeps writing still fails closed with the paths in the marker, and the
contract's optional ``volatile_paths`` keeps self-updating files out of the INDEX.

Before this change a strict readback that ran into a concurrent writer (a queue
heartbeat rewritten every few seconds) failed with a bare ``INDEX entries are
stale`` — no paths, no retry — which is what left the 2026-12-23 resume in
``needs_recovery`` without naming the file that raced it.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

import phase2.source_rebaseline as rebaseline  # noqa: E402
from phase2.mutation import MutationService  # noqa: E402
from phase2.runtime import RuntimeIntegrityError, _validate_index_projection, readback_runtime  # noqa: E402
from phase2.validator import ValidationError, canonicalize, content_digest, validate_document  # noqa: E402
from phase3.service import GuardedMutationService, invoke  # noqa: E402
from test_scan_scope_and_source_rebaseline import actor, contract, make_service, steps  # noqa: E402
from test_source_rebaseline_resume_and_legacy_history import (  # noqa: E402
    JOURNAL, MARKER, interrupted_written, resume,
)


def make_service_with_volatile(root: Path, patterns: list[str]) -> GuardedMutationService:
    """A task whose contract declares ``volatile_paths``."""
    value = contract()
    value["volatile_paths"] = list(patterns)
    MutationService(root).bootstrap(value, steps=steps(), actor=actor("bootstrap"))
    return GuardedMutationService(root)


def beat(root: Path, text: str = "beat\n") -> Path:
    """One self-rewriting desk file: the queue-heartbeat stand-in."""
    path = root / "desk" / "heartbeat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def index_with(root: Path, extra: list[str]) -> None:
    """Rebuild the INDEX bytes by hand so ``extra`` is a listed, correctly digested entry."""
    index = json.loads((root / "INDEX").read_text(encoding="utf-8"))
    index["entries"] = sorted(set(index["entries"]) | set(extra))
    for name in extra:
        index["digests"][name] = content_digest((root / name).read_bytes())
    (root / "INDEX").write_text(canonicalize(index) + "\n", encoding="utf-8")


# --- A: the failure names the paths, in both stale-INDEX raisers

def test_validate_index_projection_names_the_missing_path(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    beat(root)
    contract_value = validate_document("task-contract", (root / "task-contract.yaml").read_text(encoding="utf-8"))
    with pytest.raises(RuntimeIntegrityError) as excinfo:
        _validate_index_projection(root, contract_value)
    assert "desk/heartbeat" in str(excinfo.value)
    assert "missing from INDEX" in str(excinfo.value)
    assert excinfo.value.index_stale_details["missing_from_index"] == ["desk/heartbeat"]


def test_readback_names_the_changed_digest(tmp_path):
    root = tmp_path / "task"
    make_service(root)
    beat(root, "beat-1\n")
    index_with(root, ["desk/heartbeat"])
    beat(root, "beat-2\n")  # same path, new bytes: the INDEX digest no longer matches
    with pytest.raises(RuntimeIntegrityError) as excinfo:
        readback_runtime(root)
    message = str(excinfo.value)
    assert message.startswith("INDEX entries are stale")
    assert "desk/heartbeat" in message and "digest mismatch" in message


# --- B: one concurrent write inside the readback window self-heals

def test_resume_self_heals_one_concurrent_write(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    heartbeat = beat(root, "beat-1\n")  # already on the tree before the resume starts
    real = rebaseline._readback_runtime_unlocked
    state = {"writes": 0}

    def one_write_inside_the_window(path, **kwargs):
        if state["writes"] == 0:
            state["writes"] += 1
            heartbeat.write_text("beat-2\n", encoding="utf-8")
        return real(path, **kwargs)

    monkeypatch.setattr(rebaseline, "_readback_runtime_unlocked", one_write_inside_the_window)
    result = resume(service, plan["plan_digest"])
    monkeypatch.undo()

    assert result["ok"] is True and result["readback"] is True and result["index_rebuilt"] is True
    assert not (root / MARKER).exists() and not (root / JOURNAL).exists()
    assert invoke(service, "describe")["code"] == "OK"


# --- C: a writer that keeps writing still fails closed, with the paths

def test_persistent_writer_fails_after_three_rounds_with_details(tmp_path, monkeypatch):
    root = tmp_path / "task"
    service = make_service(root)
    plan = interrupted_written(root, service, monkeypatch)
    heartbeat = beat(root, "beat-1\n")
    real = rebaseline._readback_runtime_unlocked
    state = {"writes": 0}

    def persistent_writer(path, **kwargs):
        state["writes"] += 1
        heartbeat.write_text(f"beat-{state['writes'] + 1}\n", encoding="utf-8")
        return real(path, **kwargs)

    monkeypatch.setattr(rebaseline, "_readback_runtime_unlocked", persistent_writer)
    result = resume(service, plan["plan_digest"])
    monkeypatch.undo()

    # The service answers BLOCKED with the stale paths named; fail-closed is
    # unchanged: the marker and journal are the outcome, the marker carries the
    # differing paths in its details, nothing was rolled back.
    assert result["ok"] is not True and result["code"] == "BLOCKED"
    assert "desk/heartbeat" in str(result.get("message"))
    assert state["writes"] == rebaseline._INDEX_RETRY_ROUNDS
    marker = json.loads((root / MARKER).read_text(encoding="utf-8"))
    assert marker["needs_recovery"] is True
    assert "desk/heartbeat" in marker["error"]
    assert "desk/heartbeat" in marker["details"]["index"]["digest_mismatch"]
    journal = json.loads((root / JOURNAL).read_text(encoding="utf-8"))
    assert journal["phase"] == "needs_recovery" and "desk/heartbeat" in journal["error"]


def test_retry_without_rebuild_rights_never_writes_the_index(tmp_path, monkeypatch):
    """A plan without rebuild-index: a digest mismatch fails at once, no INDEX rewrite."""
    root = tmp_path / "task"
    make_service(root)
    contract_value = validate_document("task-contract", (root / "task-contract.yaml").read_text(encoding="utf-8"))
    index_path = root / "INDEX"
    before = index_path.read_bytes()
    stale = RuntimeIntegrityError("INDEX entries are stale: digest mismatch: desk/heartbeat")
    stale.index_stale_details = {"missing_from_index": [], "in_index_not_on_tree": [], "digest_mismatch": ["desk/heartbeat"]}

    def always_stale(path, **kwargs):
        raise stale

    sleeps: list[float] = []
    monkeypatch.setattr(rebaseline, "_readback_runtime_unlocked", always_stale)
    monkeypatch.setattr(rebaseline.time, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(RuntimeIntegrityError):
        rebaseline._strict_readback_with_index_retry(root, contract_value, may_rebuild=False)
    assert sleeps == [] and index_path.read_bytes() == before

    # With rebuild-index in the write_set the same retry rewrites the INDEX each
    # round (the stub keeps it stale) and gives up after three rounds.
    attempts = {"n": 0}

    def always_stale_counting(path, **kwargs):
        attempts["n"] += 1
        raise RuntimeIntegrityError("INDEX entries are stale: missing from INDEX: desk/x")

    monkeypatch.setattr(rebaseline, "_readback_runtime_unlocked", always_stale_counting)
    with pytest.raises(RuntimeIntegrityError):
        rebaseline._strict_readback_with_index_retry(root, contract_value, may_rebuild=True)
    assert attempts["n"] == rebaseline._INDEX_RETRY_ROUNDS
    assert len(sleeps) == rebaseline._INDEX_RETRY_ROUNDS - 1
    monkeypatch.undo()
    assert invoke(GuardedMutationService(root), "describe")["code"] == "OK"


# --- D: volatile_paths keep self-updating files out of the INDEX

def test_declared_volatile_file_never_stales_the_index(tmp_path):
    root = tmp_path / "task"
    service = make_service_with_volatile(root, ["desk/heartbeat", "desk/queue.state/"])
    beat(root, "beat-1\n")
    ledger = root / "desk" / "queue.state" / "ledger"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("state\n", encoding="utf-8")
    assert invoke(service, "describe")["code"] == "OK"
    assert readback_runtime(root)["index_valid"] is True
    entries = json.loads((root / "INDEX").read_text(encoding="utf-8"))["entries"]
    assert not any(entry.startswith("desk/") for entry in entries)
    # A non-declared stray file still stales the INDEX, with its path named.
    stray = root / "desk" / "note.txt"
    stray.write_text("x\n", encoding="utf-8")
    with pytest.raises(RuntimeIntegrityError, match="desk/note.txt"):
        readback_runtime(root)


def test_malformed_volatile_globs_are_refused():
    base = contract()
    for bad in ([""], ["**"], ["INDEX"], ["/abs/path"], ["../up"], ["runtime/state/"],
                ["runtime/steps/step-1/BRIEF.yaml"], ["task-contract.yaml"], ["  desk/x"], [123], "desk/x"):
        value = {**base, "volatile_paths": bad}
        with pytest.raises(ValidationError):
            validate_document("task-contract", value)
    # Absent or empty keeps the old behaviour: valid.
    assert validate_document("task-contract", base).get("volatile_paths") is None
    ok = {**base, "volatile_paths": []}
    assert validate_document("task-contract", ok)["volatile_paths"] == []
