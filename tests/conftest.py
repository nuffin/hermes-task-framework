from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def authorized_repository_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep legacy direct service fixtures explicit without weakening production defaults."""
    monkeypatch.setenv("HERMES_REPOSITORY_BOOTSTRAP_POLICY", "create-authorized")