"""The public caller must never mistake an appended event for a safe retry."""
import pytest

from test_guarded_repair_apply import apply, make_service
from test_phase3_core import _instrument_mutation_order, actor
from phase2.repair import repair_fill_plan
from phase3.service import invoke
from phase2.contracts import result_exit
from phase2.runtime import readback_runtime


@pytest.mark.parametrize("point", ["receipt", "index", "readback", "cleanup", "service"])
def test_after_append_requires_guarded_recovery(tmp_path, monkeypatch, point):
    root = tmp_path / "task"
    service = make_service(root)
    events = root / "runtime/state/events.jsonl"
    before = events.read_bytes()
    with monkeypatch.context() as fault:
        if point == "service":
            original = service._read

            def fail_after_commit(*args, **kwargs):
                if events.read_bytes() != before:
                    raise OSError("injected service readback failure")
                return original(*args, **kwargs)

            fault.setattr(service, "_read", fail_after_commit)
        else:
            _instrument_mutation_order(service, fault, failure=point)
        result = invoke(service, "status", new_status="in_progress", actor=actor(), reason="R7")
    after = events.read_bytes()
    assert after.startswith(before) and len(after.splitlines()) == len(before.splitlines()) + 1
    assert result["code"] == "RECOVERY_REQUIRED", result
    assert result_exit(result) != 0 and result["mutation_applied"] is True
    assert result["details"]["event_appended"] is True and not result["readback"]
    assert (root / ".mutation-journal.json").exists() and (root / "needs_recovery.json").exists()
    retry = invoke(service, "status", new_status="in_progress", actor=actor(), reason="R7")
    assert not retry["mutation_applied"] and events.read_bytes() == after
    plan = repair_fill_plan(root, authorized_root=tmp_path)
    repaired = apply(service, plan)
    assert repaired["ok"] and repaired["recovery_cleared"], repaired
    assert readback_runtime(root)["state"]["execution_state"] == "RUNNING"
    assert service.core.events.read_events()[-1]["event_type"] == "DISPATCHED"
    assert events.read_bytes() == after
