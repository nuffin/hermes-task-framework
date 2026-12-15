"""Legacy repair-receipt attestation must chain to preserved before-apply digests at any sequence.

Earlier failed attempts leave extra ``before-apply`` pairs in the recovery history, so the
written-phase journal of the latest failure is not always sequence 4.  These tests start
from the exact EIR artifact, prepend an earlier failed attempt, and prove the chained
attestation still binds — and that a written record whose ``previous_*`` digests match no
preserved record is zero-write.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))
sys.path.insert(0, str(ROOT / "tests"))

from test_guarded_repair_apply import _copy_eir_legacy_fixture, apply, repair_check, repair_fill_plan, snapshot  # noqa: E402
from phase3.service import GuardedMutationService  # noqa: E402
from phase2.validator import canonicalize, content_digest  # noqa: E402

RECEIPT = "receipt-repair-apply-5f2179a85d9f23916907.json"


def _prepend_earlier_failure(root: Path) -> None:
    """Insert an older failed attempt before the artifact's own records (sequences shift by 2)."""
    path = root / ".mutation-recovery-history.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [(e["sequence"], e["stage"]) for e in entries] == [
        (1, "before-apply"), (2, "before-apply"), (3, "before-failure-marker"), (4, "before-failure-journal")]
    older = []
    for offset, template in enumerate(entries[:2]):
        record = dict(template["record"])
        record["error"] = "older failed attempt"
        raw = (canonicalize(record) + "\n").encode("utf-8")
        older.append({
            **template, "sequence": offset + 1, "record": record,
            "raw_base64": base64.b64encode(raw).decode("ascii"),
            "raw_digest": content_digest(raw), "record_digest": content_digest(record),
        })
    shifted = [{**e, "sequence": e["sequence"] + 2} for e in entries]
    path.write_text("\n".join(canonicalize(e) for e in older + shifted) + "\n", encoding="utf-8")


def _retarget_written_digest(root: Path, *, journal_digest: str | None = None) -> None:
    path = root / ".mutation-recovery-history.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    written = next(e for e in entries if e["stage"] == "before-failure-journal")
    if journal_digest is not None:
        written["record"]["previous_journal_digest"] = journal_digest
    raw = (canonicalize(written["record"]) + "\n").encode("utf-8")
    written["raw_base64"] = base64.b64encode(raw).decode("ascii")
    written["raw_digest"] = content_digest(raw)
    written["record_digest"] = content_digest(written["record"])
    path.write_text("\n".join(canonicalize(e) for e in entries) + "\n", encoding="utf-8")


def test_chained_attestation_binds_after_an_earlier_failed_attempt(tmp_path):
    root = _copy_eir_legacy_fixture(tmp_path)
    _prepend_earlier_failure(root)
    legacy_bytes = (root / "runtime" / "receipts" / RECEIPT).read_bytes()
    report = repair_check(root)
    assert report["source_valid"] is True
    plan = repair_fill_plan(root, report, authorized_root=root.parent)
    result = apply(GuardedMutationService(root), plan, name="eir-legacy-chain-shifted")
    assert result["code"] == "OK" and result["mutation_applied"] is True
    assert (root / "runtime" / "receipts" / RECEIPT).read_bytes() == legacy_bytes
    assert not (root / "needs_recovery.json").exists()
    assert not (root / ".mutation-journal.json").exists()
    assert repair_check(root)["findings"] == []


@pytest.mark.parametrize("variant", ["unpreserved-digest", "future-digest"])
def test_written_record_chained_to_unpreserved_or_later_record_is_zero_write(tmp_path, variant):
    root = _copy_eir_legacy_fixture(tmp_path)
    _prepend_earlier_failure(root)
    entries = [json.loads(line) for line in (root / ".mutation-recovery-history.jsonl").read_text(encoding="utf-8").splitlines()]
    if variant == "unpreserved-digest":
        # No preserved record has this raw digest.
        _retarget_written_digest(root, journal_digest="0" * 64)
    else:
        # A before-apply record preserved *after* the written journal cannot attest it:
        # append a late pair with fresh content whose digest the written record claims
        # as its predecessor (no earlier record carries that digest).
        late = []
        for template in entries[:2]:
            record = dict(template["record"]); record["error"] = "late record"
            raw = (canonicalize(record) + "\n").encode("utf-8")
            late.append({**template, "sequence": len(entries) + 1 + len(late), "record": record,
                         "raw_base64": base64.b64encode(raw).decode("ascii"),
                         "raw_digest": content_digest(raw), "record_digest": content_digest(record)})
        _retarget_written_digest(root, journal_digest=late[0]["raw_digest"])
        path = root / ".mutation-recovery-history.jsonl"
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        path.write_text("\n".join(canonicalize(e) for e in entries + late) + "\n", encoding="utf-8")
    before = snapshot(root)
    report = repair_check(root)
    assert report["source_valid"] is False
    assert any(item.startswith("INSPECT_BLOCKED: legacy receipt binding mismatch") for item in report["findings"])
    plan = repair_fill_plan(root, report, authorized_root=root.parent)
    assert plan["write_set"] == [] and plan["system_set"] == []
    assert snapshot(root) == before
