"""Direct script entrypoint for the task-framework Phase 3 CLI."""
from __future__ import annotations

import sys
from pathlib import Path

FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FRAMEWORK_ROOT))

from phase3.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
