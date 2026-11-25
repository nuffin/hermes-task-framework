#!/usr/bin/env python3
"""
Unified task runner — single entry point for all phases.

Usage:
    ./run.py                    — auto: find first unchecked item & execute
    ./run.py phase<N>           — run specific phase
    ./run.py list               — show checklist status

Auto mode (no args):
    1. Read TASK.md checklist, find first unchecked item
    2. Ignore the literal optional template BREAK; stop at a concrete BREAK
    3. Execute Phase(s) until the next concrete BREAK or end of list
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parent
TASK_MD = TASK_DIR / "TASK.md"
SCRIPTS = TASK_DIR / "scripts"
# venv layout differs by platform; prefer the active interpreter, then the
# platform-specific local venv executable. No shell or `source` is required.
VENV_PY = TASK_DIR / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
PY = str(VENV_PY) if VENV_PY.exists() else sys.executable


# ── Phase runners ──

def run_script(name, label):
    path = os.path.join(SCRIPTS, name)
    if not os.path.exists(path):
        print(f"  ❌ Script not found: {path}")
        return False
    print(f"\n{'='*60}")
    print(f"  {label}")
    print(f"{'='*60}")
    return subprocess.run([PY, path], check=False, cwd=TASK_DIR).returncode == 0


def phase1():
    return run_script("gen_tts.py", "Phase 1: Text-to-Speech")


def phase2():
    return run_script("record_timeline.py", "Phase 2: Browser Recording")


def phase3():
    # Example: inline call with generate_timeline_chart
    cmd = [
        PY, "-c",
        ("import sys, os; "
        "sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), \"scripts\")); "
        "from utils.timeline import generate_timeline_chart; "
        "generate_timeline_chart('COMPOSITING.md', 'timeline-chart-xxxxxx/timeline_chart.txt', format='both')")
    ]
    print(f"\n{'='*60}")
    print("  Phase 3: Timeline Chart Preview")
    print(f"{'='*60}")
    return subprocess.run(cmd, check=False, cwd=TASK_DIR).returncode == 0


def _not_implemented(phase):
    """Return a side-effect-free result for phases outside this boundary."""
    return {
        "schema": "error-result",
        "version": "v1",
        "ok": False,
        "code": "NOT_IMPLEMENTED",
        "error_code": "NOT_IMPLEMENTED",
        "message": f"{phase} is not implemented; {phase} NOT_RUN",
        "details": {"phase": phase, "subprocess": False},
        "artifact_refs": [],
        "evidence": [f"{phase} NOT_RUN"],
        "write_set": [],
        "mutation_applied": False,
        "readback": False,
        "exit_code": 69,
    }


def phase4():
    """Phase 4 belongs to a later boundary and must never execute here."""
    return _not_implemented("Phase 4")


def phase5():
    result = _not_implemented("Phase 5")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return False


def phase6():
    result = _not_implemented("Phase 6")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return False


def phase7():
    result = _not_implemented("Phase 7")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return False


PHASES = {
    "phase1": phase1, "phase2": phase2, "phase3": phase3,
    "phase4": phase4, "phase5": phase5, "phase6": phase6, "phase7": phase7,
}


# ── TASK.md checklist helpers ──

def parse_checklist():
    with open(TASK_MD) as f:
        lines = f.readlines()
    items = []
    for i, line in enumerate(lines):
        m = re.match(r'^- \[([ x])\] (.+)', line)
        if m:
            items.append((i, m.group(2), m.group(1) == 'x'))
    return items, lines


def mark_done(line_idx, lines):
    """Legacy projection writes are prohibited; completion is a core event."""
    print(json.dumps({"schema": "error-result", "version": "v1", "ok": False, "code": "NOT_IMPLEMENTED", "message": "run.py cannot write TASK.md; use guarded completion API", "details": {}, "artifact_refs": [], "write_set": [], "mutation_applied": False, "readback": False, "exit_code": 69}))



def find_phase_num(text):
    m = re.search(r'Phase (\d+)', text)
    return int(m.group(1)) if m else None


def is_break(text):
    return text.strip().startswith("BREAK")


def is_template_break(text):
    return text.strip() == "BREAK: <optional — delete if no pause needed here>"


# ── Auto mode ──

def run_auto():
    """Refuse legacy auto execution before reading or writing projections."""
    return _not_implemented("legacy run-auto")


def cmd_list():
    items, _ = parse_checklist()
    for _, txt, chk in items:
        status = "✅" if chk else "⬜"
        print(f"  {status} {txt}")


def main():
    if len(sys.argv) >= 2:
        cmd = sys.argv[1].strip().lower()
        if cmd == "list":
            cmd_list()
            return 0
        if cmd == "phase4":
            result = phase4()
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return int(result["exit_code"])
        result = _not_implemented(f"legacy {cmd}")
        result["details"]["command"] = cmd
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return int(result["exit_code"])
    result = _not_implemented("legacy run-auto")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(result["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
