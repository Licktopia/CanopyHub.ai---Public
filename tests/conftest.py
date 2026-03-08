"""
Pytest configuration and shared fixtures.

Fixtures defined here are available to all test modules automatically.
"""

import pytest

from shared.config import settings


@pytest.fixture(autouse=True)
def _redirect_retrieval_rank_log(tmp_path, monkeypatch):
    """
    Redirect the retrieval rank log to a per-test temp file.

    Prevents test runs from polluting data/logs/retrieval_rank.jsonl with
    synthetic fixture data. Each test gets its own isolated log file that
    is discarded when the test completes.
    """
    monkeypatch.setattr(settings, "retrieval_rank_log_path", str(tmp_path / "retrieval_rank.jsonl"))
