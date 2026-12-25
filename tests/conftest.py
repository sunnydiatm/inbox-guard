import pytest

from inbox_guard import database, datasets, local_model
from scripts import score_final

REAL_FILES = {file.name for file in datasets.FILES}


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch):
    """Tests never reach a real Ollama. Nothing listens on this port."""
    monkeypatch.setattr(local_model, "PORT", 1)
    monkeypatch.setattr(score_final, "HEALTH_WAIT_SECONDS", 0)


@pytest.fixture(autouse=True)
def no_real_final_test_set(monkeypatch):
    """Tests never read the real final test set, wherever its files are.

    Tests that start another program have to replace the list of files themselves.
    """
    load = datasets._load

    def load_unless_real(split, root, files, *rest):
        real = REAL_FILES & {file.name for file in files}
        if split == datasets.TEST and any((root / name).exists() for name in real):
            raise AssertionError("a test asked for the real final test set")
        return load(split, root, files, *rest)

    monkeypatch.setattr(datasets, "_load", load_unless_real)


@pytest.fixture(autouse=True)
def no_real_database(monkeypatch, tmp_path):
    """Tests never open the app's real database in the home folder."""
    monkeypatch.setattr(database, "FOLDER", tmp_path / "app")


@pytest.fixture(autouse=True)
def no_waiting_for_the_disk(monkeypatch):
    """Only a power cut needs it, and no test has one. It is most of the time."""
    safe = database.Database._survive_power_cuts

    def fast(self):
        safe(self)
        self._db.execute("PRAGMA synchronous = OFF")

    monkeypatch.setattr(database.Database, "_survive_power_cuts", fast)
