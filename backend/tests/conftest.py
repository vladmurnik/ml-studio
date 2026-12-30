from __future__ import annotations

import os

import pytest

# Existing feature tests exercise pipeline/API behavior without managing sessions.
# Authentication tests enable the strict mode explicitly.
os.environ.setdefault("MLSTUDIO_AUTH_REQUIRED", "0")


@pytest.fixture(autouse=True)
def _auth_off_for_legacy_tests(monkeypatch):
    monkeypatch.setenv("MLSTUDIO_AUTH_REQUIRED", "0")
