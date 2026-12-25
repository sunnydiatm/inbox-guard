import re
import socket
import ssl
import sys

import pytest
from fake_google import GMAIL, OAUTH, FakeGoogle, make_certificate

from inbox_guard import (
    database,
    datasets,
    gmail,
    google_http,
    google_sign_in,
    local_model,
)
from scripts import score_final

# Programs that open a browser. "open" and "osascript" are the ones on a Mac.
BROWSERS = re.compile(
    r"(?:^|[\s/;&|'\"])(?:osascript|open|xdg-open|gio|gvfs-open|kde-open\d?|wslview|"
    r"sensible-browser|x-www-browser|www-browser|firefox|chromium|chromium-browser|"
    r"google-chrome(?:-stable)?|safari|Google Chrome)(?:$|[\s;&|'\"])",
    re.IGNORECASE,
)
STARTS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"}


def starts_a_browser(event, arguments):
    if event == "webbrowser.open":
        return True
    if event not in STARTS:
        return False
    words = []
    for value in arguments[:2]:  # the program, and its arguments or the command
        words += value if isinstance(value, list | tuple) else [value]
    texts = (w.decode(errors="replace") if isinstance(w, bytes) else w for w in words)
    return any(BROWSERS.search(str(text)) for text in texts)


def no_browser(event, arguments):
    """Python calls this before it starts any program, however a test does that.

    It can't be removed again, so a test can't switch it off by accident.
    """
    if starts_a_browser(event, arguments):
        raise AssertionError("a test tried to open a browser")


sys.addaudithook(no_browser)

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
def no_real_google(monkeypatch, tmp_path):
    """Tests never reach Google, open a browser or use the real sign-in files."""

    def refuse(*_):
        raise AssertionError("a test tried to reach Google or open a browser")

    monkeypatch.setattr(google_http, "_dial", refuse)
    monkeypatch.setattr(google_sign_in, "_open_browser", refuse)
    monkeypatch.setattr(google_sign_in, "FOLDER", tmp_path / "home" / "inbox-guard")
    monkeypatch.setattr(gmail, "WAITS_SECONDS", (0, 0, 0))


@pytest.fixture(scope="session")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("certificate")
    return make_certificate(folder, "google", [GMAIL, OAUTH])


@pytest.fixture
def google(monkeypatch, certificate):
    """A fake Google, which the app trusts and reaches in place of the real one."""
    fake = FakeGoogle(*certificate)
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.load_verify_locations(certificate[0])

    def dial(_host, _seconds):
        return socket.create_connection(("127.0.0.1", fake.port), timeout=5)

    monkeypatch.setattr(google_http, "_dial", dial)
    monkeypatch.setattr(google_http, "_context", lambda: trusting)
    yield fake
    fake.close()


@pytest.fixture(autouse=True)
def no_waiting_for_the_disk(monkeypatch):
    """Only a power cut needs it, and no test has one. It is most of the time."""
    safe = database.Database._survive_power_cuts

    def fast(self):
        safe(self)
        self._db.execute("PRAGMA synchronous = OFF")

    monkeypatch.setattr(database.Database, "_survive_power_cuts", fast)
