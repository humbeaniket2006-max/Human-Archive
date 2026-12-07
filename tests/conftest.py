"""Shared test setup: tests never talk to real services, even when .env holds real keys."""
import pytest


@pytest.fixture(autouse=True)
def no_live_storage(monkeypatch):
    for k in ("SUPABASE_URL", "SUPABASE_SECRET_KEY", "SUPABASE_BUCKET"):
        monkeypatch.delenv(k, raising=False)
