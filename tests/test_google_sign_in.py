import base64
import hashlib
import http.client
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from test_google_http import fails

from inbox_guard import google_http, google_sign_in
from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.google_sign_in import Scope, access_token, sign_in, sign_out
from scripts import sign_in as script

CLIENT_ID = "1-abc.apps.googleusercontent.com"
OPEN_BROWSER = google_sign_in._open_browser  # before the tests replace it
CODE, REFRESH, ACCESS = "4/SECRET-code", "1//SECRET-refresh", "ya29.SECRET-access"
CLIENT = {
    "installed": {
        "client_id": CLIENT_ID,
        "client_secret": "SECRET-client",
        # These must never be used.
        "auth_uri": "https://evil.example.com/auth",
        "token_uri": "https://evil.example.com/token",
    }
}


def granted(**changes):
    reply = {
        "access_token": ACCESS,
        "expires_in": 3599,
        "refresh_token": REFRESH,
        "scope": Scope.MESSAGES.value,
        "token_type": "Bearer",
    }
    return {name: v for name, v in (reply | changes).items() if v is not None}


def path(name):
    return google_sign_in.FOLDER / name


def write(name, data, mode=0o600):
    google_sign_in.FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = data if isinstance(data, bytes) else json.dumps(data).encode()
    path(name).write_bytes(content)
    path(name).chmod(mode)


def mode(file):
    return stat.S_IMODE(os.lstat(file).st_mode)


def visit(port, target, method="GET", host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, target, headers={"Host": host or f"127.0.0.1:{port}"})
    response = connection.getresponse()
    page = response.read().decode()
    connection.close()
    return response.status, page


class Browser:
    """Opens Google's page, where the user agrees, and comes back with the code."""

    def __init__(self):
        self.url = self.query = self.port = None
        self.pages = []
        self.failure = None
        self.act = lambda: self.come_back(code=CODE)

    def open(self, url):
        self.url = url
        self.query = {n: v[0] for n, v in parse_qs(urlsplit(url).query).items()}
        self.port = urlsplit(self.query["redirect_uri"]).port
        threading.Thread(target=self.run, daemon=True).start()
        return True

    def run(self):
        try:
            self.act()
        except Exception as failure:
            self.failure = failure

    def come_back(self, **query):
        target = "/?" + urlencode({"state": self.query["state"]} | query, doseq=True)
        self.pages.append(visit(self.port, target))


@pytest.fixture
def browser(monkeypatch):
    fake = Browser()
    monkeypatch.setattr(google_sign_in, "_open_browser", fake.open)
    monkeypatch.setattr(google_sign_in, "SIGN_IN_SECONDS", 5)
    yield fake
    assert fake.failure is None


@pytest.fixture
def signed_in(google):
    write("client_secret.json", CLIENT)
    write("token.json", {"scope": Scope.MESSAGES.value, "refresh_token": REFRESH})
    google.answers["/token"] = [(200, granted(refresh_token=None))]
    return google


# Signing in


def test_sign_in(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    sign_in()

    assert browser.url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    asked = browser.query
    assert asked["scope"] == "https://www.googleapis.com/auth/gmail.messages.readonly"
    assert asked["client_id"] == CLIENT_ID
    assert asked["response_type"] == "code"
    assert asked["redirect_uri"] == f"http://127.0.0.1:{browser.port}"
    assert len(asked["state"]) >= 43

    [form] = google.queries("/token")
    form = {name: value[0] for name, value in form.items()}
    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    assert (asked["code_challenge"], asked["code_challenge_method"]) == (
        challenge,
        "S256",
    )
    assert 43 <= len(form.pop("code_verifier")) <= 128
    assert form == {
        "client_id": CLIENT_ID,
        "client_secret": "SECRET-client",
        "code": CODE,
        "grant_type": "authorization_code",
        "redirect_uri": asked["redirect_uri"],
    }
    # Only what is needed is saved, and only for this user.
    saved = json.loads(path("token.json").read_bytes())
    assert saved == {"scope": asked["scope"], "refresh_token": REFRESH}
    assert mode(path("token.json")) == 0o600
    assert mode(google_sign_in.FOLDER) == 0o700
    assert sorted(os.listdir(google_sign_in.FOLDER)) == [
        "client_secret.json",
        "token.json",
    ]
    [(status, page)] = browser.pages
    assert status == 200
    assert google_sign_in.DONE in page
    assert "SECRET" not in page
    with pytest.raises(OSError):  # it no longer listens
        visit(browser.port, "/")


def test_every_sign_in_has_its_own_secrets(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    seen = []
    for _ in range(2):
        sign_in()
        seen.append((browser.query["state"], browser.query["code_challenge"]))
    assert seen[0][0] != seen[1][0]
    assert seen[0][1] != seen[1][1]


def test_only_the_two_reading_scopes_exist(google, browser):
    root = "https://www.googleapis.com/auth/"
    assert {*Scope} == {root + "gmail.messages.readonly", root + "gmail.readonly"}
    for other in (root + "gmail.modify", "https://mail.google.com/", ""):
        with pytest.raises(ValueError):
            sign_in(other)
    assert browser.url is None


def test_the_wider_scope_is_only_for_who_asks(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted(scope=Scope.WITH_SETTINGS.value))]
    sign_in(Scope.WITH_SETTINGS)
    assert browser.query["scope"] == Scope.WITH_SETTINGS.value
    assert access_token().value == ACCESS


@pytest.mark.parametrize(
    "scope",
    [
        None,
        "",
        7,
        Scope.WITH_SETTINGS.value,
        f"{Scope.MESSAGES.value} {Scope.WITH_SETTINGS.value}",
        f"{Scope.MESSAGES.value} https://www.googleapis.com/auth/gmail.modify",
        "https://mail.google.com/",
        Scope.MESSAGES.value.upper(),
    ],
)
def test_a_token_with_other_permissions_is_revoked_and_not_saved(
    google, browser, scope
):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted(scope=scope))]
    google.answers["/revoke"] = [(200, {})]
    fails(Problem.WRONG_SCOPE, sign_in)
    assert not path("token.json").exists()
    assert google.queries("/revoke") == [{"token": [REFRESH]}]


@pytest.mark.parametrize(
    "changes",
    [
        {"refresh_token": None},
        {"refresh_token": "a\r\nb"},
        {"access_token": None},
        {"access_token": "a b"},
        {"token_type": "mac"},
        {"token_type": None},
        {"expires_in": "3599"},
        {"expires_in": True},
        {"expires_in": 0},
        {"expires_in": 10**12},
    ],
)
def test_an_odd_token_reply_is_refused(google, browser, changes):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted(**changes))]
    fails(Problem.UNREADABLE, sign_in)
    assert not path("token.json").exists()


MORE = f"{Scope.MESSAGES.value} https://www.googleapis.com/auth/gmail.modify"


@pytest.mark.parametrize(
    ("changes", "problem", "revoked"),
    [
        # Revoking could end the old sign-in, which still works.
        ({"scope": Scope.WITH_SETTINGS.value}, Problem.WRONG_SCOPE, False),
        ({"token_type": "mac"}, Problem.UNREADABLE, False),
        # A token that may allow a change is worse than signing in again.
        ({"scope": MORE}, Problem.WRONG_SCOPE, True),
        ({"scope": None}, Problem.WRONG_SCOPE, True),
        ({"scope": ""}, Problem.WRONG_SCOPE, True),
        ({"scope": "  "}, Problem.WRONG_SCOPE, True),
        ({"scope": [Scope.MESSAGES.value]}, Problem.WRONG_SCOPE, True),
    ],
)
def test_an_unused_token_with_an_older_sign_in(
    signed_in, browser, changes, problem, revoked
):
    before = path("token.json").read_bytes()
    reply = granted(**({"refresh_token": "new"} | changes))
    signed_in.answers["/token"] = [(200, reply)]
    signed_in.answers["/revoke"] = [(200, {})]
    fails(problem, sign_in)
    assert signed_in.queries("/revoke") == ([{"token": ["new"]}] if revoked else [])
    assert path("token.json").read_bytes() == before


def test_a_damaged_older_sign_in_has_nothing_to_lose(signed_in, browser):
    write("token.json", b"SECRET")
    signed_in.answers["/token"] = [(200, granted(token_type="mac"))]
    signed_in.answers["/revoke"] = [(200, {})]
    fails(Problem.UNREADABLE, sign_in)
    assert signed_in.queries("/revoke") == [{"token": [REFRESH]}]


def test_a_failed_sign_in_keeps_the_old_token(signed_in, browser):
    before = path("token.json").read_bytes()
    signed_in.answers["/token"] = [(400, {"error": "invalid_grant"})]
    fails(Problem.SIGN_IN_FAILED, sign_in)
    assert path("token.json").read_bytes() == before


# The browser's answer


def test_other_requests_are_refused_and_the_wait_goes_on(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]

    def act():
        state = browser.query["state"]
        good = "/?" + urlencode({"state": state, "code": "wrong"})
        own = f"127.0.0.1:{browser.port}"
        idle = socket.create_connection(("127.0.0.1", browser.port))
        for target, method, host in (
            ("/?" + urlencode({"state": "SECRET", "code": "wrong"}), "GET", own),
            ("/?" + urlencode({"state": "é", "code": "wrong"}), "GET", own),
            ("/?" + urlencode({"state": [state] * 2, "code": 1}, True), "GET", own),
            ("/?code=wrong", "GET", own),
            ("/", "GET", own),
            ("/favicon.ico", "GET", own),
            ("/other" + good[1:], "GET", own),
            (good, "POST", own),
            (good, "SECRET", own),
            (good, "GET", f"evil.example.com:{browser.port}"),
            (good, "GET", f"localhost:{browser.port}"),
            (good + "&a=1" * 50, "GET", own),
        ):
            status, page = visit(browser.port, target, method, host)
            assert status == 400
            assert "SECRET" not in page
            assert "wrong" not in page
        browser.come_back(code=CODE)
        idle.close()

    browser.act = act
    sign_in()
    assert google.queries("/token")[0]["code"] == [CODE]


def test_a_wrong_state_alone_never_signs_in(google, browser, monkeypatch):
    write("client_secret.json", CLIENT)
    monkeypatch.setattr(google_sign_in, "SIGN_IN_SECONDS", 0.5)
    browser.act = lambda: visit(browser.port, f"/?state=wrong&code={CODE}")
    fails(Problem.TOO_LATE, sign_in)
    assert not google.requests


def test_only_one_answer_is_taken():
    server = google_sign_in._Listener("state")
    threading.Thread(target=server.serve_forever, args=[0.01], daemon=True).start()
    try:
        port = server.server_port
        assert visit(port, "/?state=state&code=first")[0] == 200
        assert visit(port, "/?state=state&code=second")[0] == 400
        assert server.answers.get(timeout=5) == "first"
        assert server.answers.empty()
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ({"error": "access_denied"}, Problem.DENIED),
        ({"error": "invalid_scope"}, Problem.SCOPE_REFUSED),
        ({"error": "admin_policy_enforced"}, Problem.ADMIN),
        ({"error": "SECRET"}, Problem.SIGN_IN_FAILED),
        ({"error": "access_denied", "code": CODE}, Problem.DENIED),
        ({"code": [CODE, CODE]}, Problem.SIGN_IN_FAILED),
        ({"code": ""}, Problem.SIGN_IN_FAILED),
        ({"code": "a b"}, Problem.SIGN_IN_FAILED),
        ({}, Problem.SIGN_IN_FAILED),
    ],
)
def test_an_answer_without_a_usable_code(google, browser, answer, problem):
    write("client_secret.json", CLIENT)
    browser.act = lambda: browser.come_back(**answer)
    fails(problem, sign_in)
    assert not google.requests


def test_no_browser(google, browser, monkeypatch):
    write("client_secret.json", CLIENT)
    monkeypatch.setattr(google_sign_in, "_open_browser", lambda _url: False)
    fails(Problem.NO_BROWSER, sign_in)


def test_opening_the_default_browser_on_a_mac(monkeypatch):
    """The address, which holds the state, isn't an argument that others can see."""
    seen = []

    def run(arguments, **options):
        seen.append((arguments, options["input"]))
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("BROWSER", "evil %s")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(webbrowser, "open", None)
    assert OPEN_BROWSER("https://example.com/?a=1") is True
    assert seen == [
        (["/usr/bin/osascript"], b'open location "https://example.com/?a=1"')
    ]


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize(
    "error", [OSError(), webbrowser.Error(), subprocess.TimeoutExpired("SECRET", 1)]
)
def test_a_browser_that_fails(monkeypatch, platform, error):
    def fail(*_, **__):
        raise error

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(webbrowser, "open", fail)
    assert OPEN_BROWSER("SECRET") is False


# The files


@pytest.mark.parametrize(
    "client",
    [
        b"SECRET",
        b"[" * 90_000,
        b" " * 200_000,
        [],
        {},
        {"web": CLIENT["installed"]},
        {"installed": []},
        {"installed": {"client_id": "evil.example.com"}},
        {"installed": {"client_id": CLIENT_ID + "\n"}},
        {"installed": {"client_id": CLIENT_ID, "client_secret": "a b"}},
    ],
)
def test_a_wrong_client_file(browser, client):
    write("client_secret.json", client)
    fails(Problem.CLIENT_FILE, sign_in)
    assert browser.url is None


def test_no_client_file(browser):
    fails(Problem.NO_CLIENT_FILE, sign_in)
    assert browser.url is None


def test_files_that_others_can_read_are_made_private(signed_in):
    for name in ("client_secret.json", "token.json"):
        path(name).chmod(0o644)
    google_sign_in.FOLDER.chmod(0o755)
    access_token()
    assert mode(google_sign_in.FOLDER) == 0o700
    for name in ("client_secret.json", "token.json"):
        assert mode(path(name)) == 0o600


def test_links_and_pipes_are_refused(signed_in, tmp_path):
    path("token.json").rename(tmp_path / "elsewhere")
    path("token.json").symlink_to(tmp_path / "elsewhere")
    fails(Problem.UNSAFE_FILE, access_token)
    path("token.json").unlink()
    os.mkfifo(path("token.json"))
    fails(Problem.UNSAFE_FILE, access_token)


def test_a_folder_that_is_a_link_is_refused(signed_in, tmp_path):
    google_sign_in.FOLDER.rename(tmp_path / "elsewhere")
    google_sign_in.FOLDER.symlink_to(tmp_path / "elsewhere")
    fails(Problem.UNSAFE_FILE, access_token)


def test_files_of_another_user_are_refused(signed_in, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: -5)
    fails(Problem.UNSAFE_FILE, access_token)


def test_a_failed_write_keeps_the_old_token(signed_in, monkeypatch):
    before = path("token.json").read_bytes()

    def fail(*_):
        raise OSError("SECRET")

    monkeypatch.setattr(os, "replace", fail)
    fails(Problem.FILE, google_sign_in._save_token, {"refresh_token": "new"})
    assert path("token.json").read_bytes() == before
    assert not path("token.json.new").exists()


def test_a_token_that_cannot_be_saved_is_revoked(google, browser, monkeypatch):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    google.answers["/revoke"] = [(200, {})]

    def fail(*_):
        raise OSError

    monkeypatch.setattr(os, "replace", fail)
    fails(Problem.FILE, sign_in)
    assert google.queries("/revoke") == [{"token": [REFRESH]}]


# Using and ending the sign-in


def test_refreshing(signed_in):
    before = path("token.json").read_bytes()
    token = access_token()
    assert token.value == ACCESS
    assert 3500 < token.expires_at - time.time() < 3600
    assert "SECRET" not in repr(token)
    [form] = signed_in.queries("/token")
    assert form == {
        "client_id": [CLIENT_ID],
        "client_secret": ["SECRET-client"],
        "grant_type": ["refresh_token"],
        "refresh_token": [REFRESH],
    }
    assert path("token.json").read_bytes() == before  # the access token isn't saved


def test_a_refreshed_token_with_more_permissions_is_refused(signed_in):
    more = f"{Scope.MESSAGES.value} https://www.googleapis.com/auth/gmail.send"
    signed_in.answers["/token"] = [(200, granted(scope=more))]
    fails(Problem.WRONG_SCOPE, access_token)


def test_a_refresh_without_a_scope_has_the_same_one(signed_in):
    signed_in.answers["/token"] = [(200, granted(scope=None))]
    assert access_token().value == ACCESS


@pytest.mark.parametrize("scope", [None, "", 7, Scope.WITH_SETTINGS.value])
def test_a_refresh_with_another_scope_is_refused(signed_in, scope):
    signed_in.answers["/token"] = [(200, granted() | {"scope": scope})]
    fails(Problem.WRONG_SCOPE, access_token)


@pytest.mark.parametrize(
    ("status", "data", "problem"),
    [
        (400, {"error": "invalid_grant"}, Problem.REVOKED),
        (401, {"error": "invalid_client"}, Problem.CLIENT_REFUSED),
        (401, {"error": "deleted_client"}, Problem.CLIENT_REFUSED),
        (400, {"error": "admin_policy_enforced"}, Problem.ADMIN),
        (400, {"error": "SECRET"}, Problem.REFUSED),
        (400, b"SECRET", Problem.REFUSED),
        (302, b"", Problem.REFUSED),
        (429, b"", Problem.BUSY),
        (503, b"SECRET", Problem.SERVER),
        (200, b"SECRET", Problem.UNREADABLE),
    ],
)
def test_a_refused_refresh(signed_in, status, data, problem):
    signed_in.answers["/token"] = [(status, data)]
    fails(problem, access_token)


def test_not_signed_in():
    fails(Problem.NOT_SIGNED_IN, access_token)


@pytest.mark.parametrize(
    "token",
    [
        b"SECRET",
        {},
        {"scope": Scope.MESSAGES.value},
        {"scope": Scope.MESSAGES.value, "refresh_token": "a b"},
        {"scope": ["x"], "refresh_token": REFRESH},
        {"scope": "https://mail.google.com/", "refresh_token": REFRESH},
    ],
)
def test_a_damaged_token_file(signed_in, token):
    write("token.json", token)
    fails(Problem.TOKEN_FILE, access_token)
    assert not signed_in.requests


@pytest.mark.parametrize(
    "answer", [(200, {}), (200, b""), (400, {"error": "invalid_token"})]
)
def test_sign_out(signed_in, answer):
    signed_in.answers["/revoke"] = [answer]
    assert sign_out() is True
    [(method, _, _, form, _)] = signed_in.requests
    assert (method, form) == ("POST", {"token": [REFRESH]})
    assert os.listdir(google_sign_in.FOLDER) == ["client_secret.json"]
    assert sign_out() is False


@pytest.mark.parametrize("answer", [(503, b"SECRET"), (400, {"error": "SECRET"})])
def test_sign_out_says_if_google_did_not_revoke(signed_in, answer):
    signed_in.answers["/revoke"] = [answer]
    fails(Problem.NOT_REVOKED, sign_out)
    assert not path("token.json").exists()


@pytest.mark.parametrize("name", ["token.json", "token.json.new"])
def test_sign_out_deletes_a_damaged_token(signed_in, name):
    """What was in it can't be revoked, so it may still be valid."""
    signed_in.answers["/revoke"] = [(200, {})]
    write(name, b'{"refresh_tok')
    fails(Problem.NOT_REVOKED, sign_out)
    assert os.listdir(google_sign_in.FOLDER) == ["client_secret.json"]


@pytest.mark.parametrize("bad", ["token.json", "token.json.new"])
@pytest.mark.parametrize("kind", ["link", "unreadable", "pipe"])
def test_sign_out_does_all_it_can_if_a_file_is_bad(signed_in, tmp_path, bad, kind):
    signed_in.answers["/revoke"] = [(200, {})]
    good = {"token.json": "token.json.new", "token.json.new": "token.json"}[bad]
    write(good, {"scope": Scope.MESSAGES.value, "refresh_token": REFRESH})
    path(bad).unlink(missing_ok=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"SECRET")
    if kind == "link":
        path(bad).symlink_to(elsewhere)
    elif kind == "pipe":
        os.mkfifo(path(bad))
    else:
        write(bad, b"SECRET", mode=0)
    fails(Problem.NOT_REVOKED, sign_out)
    assert signed_in.queries("/revoke") == [{"token": [REFRESH]}]
    assert os.listdir(google_sign_in.FOLDER) == ["client_secret.json"]
    assert elsewhere.read_bytes() == b"SECRET"


def test_sign_out_deletes_nothing_in_a_folder_that_is_a_link(signed_in, tmp_path):
    google_sign_in.FOLDER.rename(tmp_path / "elsewhere")
    google_sign_in.FOLDER.symlink_to(tmp_path / "elsewhere")
    fails(Problem.UNSAFE_FILE, sign_out)
    assert (tmp_path / "elsewhere" / "token.json").exists()


def test_sign_out_without_a_folder():
    assert sign_out() is False


def test_sign_out_revokes_a_token_that_a_crash_left(signed_in):
    signed_in.answers["/revoke"] = [(200, {})]
    left = {"scope": Scope.MESSAGES.value, "refresh_token": "left"}
    write("token.json.new", left)
    assert sign_out() is True
    revoked = [form["token"][0] for form in signed_in.queries("/revoke")]
    assert sorted(revoked) == [REFRESH, "left"]
    assert os.listdir(google_sign_in.FOLDER) == ["client_secret.json"]


def test_sign_out_without_a_network(signed_in, monkeypatch):
    def fail(*_):
        raise OSError

    monkeypatch.setattr(google_http, "_dial", fail)
    fails(Problem.NOT_REVOKED, sign_out)
    assert not path("token.json").exists()


# The script


def test_the_script_prints_no_secret(google, browser, capfd):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted()), (400, {"error": "SECRET"})]
    google.answers["/revoke"] = [(200, {})]
    assert script.main([]) == 0
    state = browser.query["state"]
    assert script.main([]) == 1
    assert script.main(["--sign-out"]) == 0
    assert script.main(["--sign-out"]) == 0
    printed = "".join(capfd.readouterr())
    for secret in ("SECRET", state, "http", CLIENT_ID):
        assert secret not in printed
    assert "Signed in." in printed
    assert "Signed out." in printed
    assert "You weren't signed in." in printed


def test_the_script_asks_for_the_wider_scope_only_with_the_option(monkeypatch):
    asked = []
    monkeypatch.setattr(script, "sign_in", asked.append)
    script.main([])
    script.main(["--with-settings"])
    assert asked == [Scope.MESSAGES, Scope.WITH_SETTINGS]


def test_the_script_stops_quietly(monkeypatch, capsys):
    def stop(_scope):
        raise KeyboardInterrupt

    monkeypatch.setattr(script, "sign_in", stop)
    assert script.main([]) == 1
    printed = capsys.readouterr().out
    assert "Stopped." in printed
    assert "may have\nbeen saved" in printed
    assert "--sign-out" in printed

    monkeypatch.setattr(script, "sign_out", lambda: stop(None))
    assert script.main(["--sign-out"]) == 1
    assert "You may still be signed in." in capsys.readouterr().out


def test_an_error_holds_only_its_fixed_text():
    error = GoogleError(Problem.REVOKED)
    assert error.args == (str(Problem.REVOKED),)
