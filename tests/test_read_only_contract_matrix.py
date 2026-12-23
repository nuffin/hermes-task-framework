from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase3 import COMMANDS, command_contract

READ_ONLY_COMMANDS = (
    "completion-check",
    "describe",
    "reparent-check",
    "repair-check",
    "repair-fill-plan",
    "repair-dry-run",
    "reindex",
)


def test_read_only_contract_matrix_is_fail_closed():
    for name in READ_ONLY_COMMANDS:
        spec = COMMANDS[name]
        contract = command_contract(name)
        assert spec.mode == "Q"
        assert contract["mode"] == "Q"
        assert contract["write_paths"] == []
        assert contract["event_type"] == ""
        assert contract["receipt_kind"] == ""
        assert contract["lock"] is False
        assert contract["cas"] is False
        assert contract["mutation_applied"] is False
        assert contract["readback"] is True
        assert contract["legacy"] == "forward"
        assert contract["exit_codes"]["success"] == 0
        assert contract["exit_codes"]["blocked"] != 0
        assert contract["exit_codes"]["error"] != 0
        assert contract["output"]["readback"] is True
