import pytest

from inbox_guard import local_model


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch):
    """Tests never reach a real Ollama. Nothing listens on this port."""
    monkeypatch.setattr(local_model, "PORT", 1)
