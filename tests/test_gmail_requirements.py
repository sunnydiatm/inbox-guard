"""Tests of the Google sign-in and the Gmail client, written from the requirements.

Every address, message and secret here is made up. "SECRET" marks what must never show.
"""

import base64
import hashlib
import http.client
import json
import logging
import os
import random
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import traceback
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from inbox_guard import gmail, google_http, google_sign_in
from inbox_guard.gmail import Gmail, MessageGone
from inbox_guard.google_http import GoogleError, Problem, get_gmail, post_oauth
from inbox_guard.google_sign_in import Scope, access_token, sign_in, sign_out
from scripts import sign_in as script

REPO = Path(__file__).resolve().parent.parent
NARROW = "https://www.googleapis.com/auth/gmail.messages.readonly"
WIDE = "https://www.googleapis.com/auth/gmail.readonly"
CLIENT_ID = "9-test.apps.googleusercontent.com"
CLIENT_SECRET = "SECRET-client"
CODE, REFRESH, ACCESS = "4/SECRET-code", "1//SECRET-refresh", "ya29.SECRET-access"
BASE = "/gmail/v1/users/me/"
LIST, HISTORY = BASE + "messages", BASE + "history"
REAL_CONTEXT = google_http._context  # before the tests replace it
FIXED_TEXTS = {str(problem) for problem in Problem}


def folder():
    return google_sign_in.FOLDER


def write_files(token=True, scope=NARROW, **client):
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    installed = {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET} | client
    files = {"client_secret.json": {"installed": installed}}
    if token:
        files["token.json"] = {"scope": scope, "refresh_token": REFRESH}
    for name, data in files.items():
        (folder() / name).write_text(json.dumps(data))
        (folder() / name).chmod(0o600)


def grant(**changes):
    data = {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "expires_in": 3599,
        "token_type": "Bearer",
        "scope": NARROW,
    }
    return data | changes


def refused(reason):
    details = {"message": "SECRET", "errors": [{"reason": reason}]}
    return {"error": details | {"details": [{"reason": reason}]}}


def problem_of(function, *arguments):
    """What it fails with, after checking that the error gives nothing away."""
    with pytest.raises(GoogleError) as caught:
        function(*arguments)
    error = caught.value
    assert str(error) in FIXED_TEXTS
    shown = "".join(traceback.format_exception(error)) + repr(error)
    assert "SECRET" not in shown
    assert error.__cause__ is error.__context__ is None
    return error.problem


@pytest.fixture
def signed_in(google):
    write_files()
    google.answers["/token"] = [(200, grant())]
    return google


# 1 and 2. Signing in


class User:
    """The user's browser. `act` is what happens after Google's page has opened."""

    def __init__(self):
        self.urls, self.replies = [], []
        self.act = lambda: self.answer(code=CODE)

    def open(self, url):
        self.urls.append(url)
        threading.Thread(target=self.act, daemon=True).start()
        return True

    @property
    def query(self):
        return {n: v[0] for n, v in parse_qs(urlsplit(self.urls[-1]).query).items()}

    @property
    def port(self):
        return urlsplit(self.query["redirect_uri"]).port

    def answer(self, **query):
        self.get("/?" + urlencode({"state": self.query["state"]} | query, True))

    def get(self, target, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, target)
            reply = connection.getresponse()
            self.replies.append((reply.status, reply.read(), str(reply.headers)))
        except (OSError, http.client.HTTPException):
            pass  # the app has stopped listening
        finally:
            connection.close()


@pytest.fixture
def user(monkeypatch, google):
    browser = User()
    monkeypatch.setattr(google_sign_in, "_open_browser", browser.open)
    monkeypatch.setattr(google_sign_in, "SIGN_IN_SECONDS", 3)
    write_files(token=False)
    google.answers["/token"] = [(200, grant())]
    google.answers["/revoke"] = [(200, {})]
    return browser


def test_the_request_for_access(google, user):
    sign_in()
    url, query = urlsplit(user.urls[0]), user.query
    assert (url.scheme, url.netloc) == ("https", "accounts.google.com")
    assert query["scope"] == NARROW
    assert query["redirect_uri"] == f"http://127.0.0.1:{user.port}"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 32
    assert "include_granted_scopes" not in query  # it would add earlier permissions
    assert "SECRET" not in user.urls[0]
    [form] = google.queries("/token")
    digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    assert query["code_challenge"] == challenge
    assert 43 <= len(form["code_verifier"][0]) <= 128  # RFC 7636
    assert form["redirect_uri"] == [query["redirect_uri"]]


def test_no_other_scope_can_be_asked_for(user):
    assert {scope.value for scope in Scope} == {NARROW, WIDE}
    for scope in ("https://mail.google.com/", f"{NARROW} {WIDE}", "", None):
        with pytest.raises(ValueError):
            sign_in(scope)
    assert not user.urls


def test_the_wider_scope_is_the_users_choice(google, user):
    google.answers["/token"] = [(200, grant(scope=WIDE))]
    assert script.main(["--with-settings"]) == 0
    assert user.query["scope"] == WIDE


MODIFY = "https://www.googleapis.com/auth/gmail.modify"


@pytest.mark.parametrize("asked", [NARROW, WIDE])
@pytest.mark.parametrize(
    "given",
    ["", None, [NARROW], MODIFY, f"{NARROW} {MODIFY}", f"{NARROW} {WIDE}", "openid"]
    + [NARROW.upper(), NARROW + ",", "https://mail.google.com/", "other"],
)
def test_a_grant_of_anything_else_is_refused(google, user, asked, given):
    if given == "other":
        given = WIDE if asked == NARROW else NARROW
    google.answers["/token"] = [(200, grant(scope=given))]
    assert problem_of(sign_in, Scope(asked)) is Problem.WRONG_SCOPE
    assert not (folder() / "token.json").exists()
    assert google.queries("/revoke") == [{"token": [REFRESH]}]
    # The same when an existing sign-in is renewed.
    write_files(scope=asked)
    assert problem_of(access_token) is Problem.WRONG_SCOPE


def test_only_the_right_state_counts(google, user):
    def attack():
        state = user.query["state"]
        for query in (
            {"code": "4/evil"},
            {"code": "4/evil", "state": ""},
            {"code": "4/evil", "state": state[:-1]},
            {"code": "4/evil", "state": state.swapcase()},
            {"code": "4/evil", "state": [state, state]},
            {"code": "4/evil", "state": "\u00e9\u0000"},
            {"error": "access_denied", "state": "x"},
        ):
            user.get("/?" + urlencode(query, True))
        user.get("/?" + urlencode({"code": "4/evil", "state": state}), "POST")
        user.get("/other?" + urlencode({"code": "4/evil", "state": state}))
        user.answer(code=CODE)

    user.act = attack
    sign_in()
    assert [status for status, _, _ in user.replies] == [400] * 9 + [200]
    assert [form["code"] for form in google.queries("/token")] == [[CODE]]


def test_many_right_answers_at_once_count_once(google, user):
    threads = [
        threading.Thread(target=lambda n=n: user.answer(code=f"4/{n}"))
        for n in range(12)
    ]
    user.act = lambda: [thread.start() for thread in threads]
    sign_in()
    for thread in threads:
        thread.join(5)
    assert len(google.queries("/token")) == 1
    assert [status for status, _, _ in user.replies].count(200) == 1


def test_the_sign_in_ends_even_if_connections_stay_open(user, monkeypatch):
    monkeypatch.setattr(google_sign_in, "SIGN_IN_SECONDS", 0.6)
    held = []

    def drip():
        for _ in range(5):
            held.append(socket.create_connection(("127.0.0.1", user.port)))
        for _ in range(100):
            for connection in held:
                connection.sendall(b"G")
            time.sleep(0.02)

    def quiet():
        with suppress(OSError):
            drip()

    user.act = quiet
    start = time.monotonic()
    assert problem_of(sign_in) is Problem.TOO_LATE
    assert time.monotonic() - start < 3
    for connection in held:
        connection.close()


def test_the_listener_is_gone_afterwards_and_only_local(user):
    sign_in()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", user.port), timeout=1)
    server = google_sign_in._Listener("state")
    assert server.server_address[0] == "127.0.0.1"
    server.server_close()


def test_the_page_never_repeats_the_request(user):
    marks = {"error": "<script>SECRET</script>", "SECRET": "SECRET"}

    def act():
        user.get("/SECRET?" + urlencode(marks))
        user.get("/?" + urlencode(marks), "SECRET")
        user.answer(**marks)

    user.act = act
    assert problem_of(sign_in) is Problem.SIGN_IN_FAILED
    assert len(user.replies) == 3
    for _, body, headers in user.replies:
        assert b"SECRET" not in body
        assert "SECRET" not in headers


def test_nothing_secret_is_shown(google, user, capfd, caplog):
    """The whole life of a sign-in, and what fails in it."""
    caplog.set_level(logging.DEBUG)
    assert script.main([]) == 0
    google.answers[LIST] = [(200, {"messages": []})]
    mailbox = Gmail()
    mailbox.inbox_ids("-5")
    assert script.main(["--sign-out"]) == 0
    for status, data in (
        (400, {"error": "invalid_grant", "error_description": "SECRET"}),
        (500, b"SECRET"),
        (200, b'{"access_token": "SECRET'),
        (200, grant(token_type="SECRET")),
        (200, grant(refresh_token="SECRET \n")),
        (302, b"SECRET"),
    ):
        google.answers["/token"] = [(status, data)]
        assert script.main([]) == 1
    user.act = lambda: user.answer(error="SECRET")
    assert script.main([]) == 1
    printed = capfd.readouterr()
    query = user.query
    secrets = ["SECRET", query["state"], query["code_challenge"], "accounts.google"]
    for text in (printed.out, printed.err, caplog.text, repr(vars(mailbox))):
        assert not [secret for secret in secrets if secret in text]


# 3. The files


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.mark.parametrize("umask", [0o000, 0o022, 0o077])
def test_the_files_are_private_whatever_the_umask(google, user, umask):
    folder().chmod(0o755)
    (folder() / "client_secret.json").chmod(0o644)
    before = os.umask(umask)
    try:
        sign_in()
    finally:
        os.umask(before)
    assert mode(folder()) == 0o700
    assert {path.name for path in folder().iterdir()} == {
        "client_secret.json",
        "token.json",
    }
    assert {mode(path) for path in folder().iterdir()} == {0o600}


def test_the_token_appears_complete_and_private(user, monkeypatch):
    write_files()
    old = (folder() / "token.json").read_bytes()
    replace, seen = os.replace, []

    def watch(new, target):
        seen.append((mode(new), json.loads(Path(new).read_bytes())))
        assert Path(target).read_bytes() == old
        replace(new, target)

    monkeypatch.setattr(os, "replace", watch)
    sign_in()
    assert seen == [(0o600, {"scope": NARROW, "refresh_token": REFRESH})]


@pytest.mark.parametrize("step", ["open", "fsync", "replace"])
def test_a_crash_while_saving_keeps_the_old_token(user, monkeypatch, step):
    write_files()
    old = (folder() / "token.json").read_bytes()
    original = getattr(os, step)

    def fail(*arguments, **options):
        if step != "open" or str(arguments[0]).endswith(".new"):
            raise OSError("SECRET")
        return original(*arguments, **options)

    monkeypatch.setattr(os, step, fail)
    assert problem_of(sign_in) is Problem.FILE
    assert (folder() / "token.json").read_bytes() == old
    assert not list(folder().glob("*.new"))


def test_the_folder_is_in_the_home_folder_and_not_in_the_repo(tmp_path):
    code = "from inbox_guard import google_sign_in; print(google_sign_in.FOLDER)"
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env={"HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    found = Path(result.stdout.strip())
    assert found == tmp_path / "Library/Application Support/inbox-guard"
    assert not found.exists()  # importing creates nothing


def test_the_client_file_cannot_change_an_address(google, user, monkeypatch):
    evil = "https://evil.example.com/x"
    names = ("auth_uri", "token_uri", "revoke_uri", "redirect_uris", "api_endpoint")
    write_files(token=False, **dict.fromkeys(names, evil))
    hosts, dial = [], google_http._dial
    monkeypatch.setattr(
        google_http,
        "_dial",
        lambda host, limit: hosts.append(host) or dial(host, limit),
    )
    sign_in()
    access_token()
    sign_out()
    assert set(hosts) == {"oauth2.googleapis.com"}
    assert urlsplit(user.urls[0]).netloc == "accounts.google.com"
    assert "evil" not in user.urls[0]


@pytest.mark.skipif(os.getuid() == 0, reason="root can open everything")
@pytest.mark.parametrize("closed", ["parent", "file"])
def test_files_that_cannot_be_opened_give_a_fixed_error(closed):
    write_files()
    path = folder().parent if closed == "parent" else folder() / "token.json"
    before = mode(path)
    path.chmod(0)
    try:
        assert problem_of(access_token) is Problem.FILE
    finally:
        path.chmod(before)


# 4. Using the sign-in


def test_an_expired_token_is_renewed(signed_in, monkeypatch):
    signed_in.answers["/token"] = [
        (200, grant(access_token="first", expires_in=3600)),
        (200, grant(access_token="second", expires_in=3600)),
    ]
    signed_in.answers[LIST + "/a1"] = [(200, {"id": "a1", "labelIds": []})]
    mailbox, now = Gmail(), time.time()
    mailbox.labels("a1")
    mailbox.labels("a1")
    monkeypatch.setattr(gmail.time, "time", lambda: now + 3601)
    mailbox.labels("a1")
    used = [h["Authorization"] for *_, path, _, h in signed_in.requests if "a1" in path]
    assert used == ["Bearer first", "Bearer first", "Bearer second"]


@pytest.mark.parametrize(
    ("status", "data", "problem", "most"),
    [
        (401, refused("authError"), Problem.REVOKED, 2),
        (403, refused("accessNotConfigured"), Problem.API_OFF, 1),
        (403, refused("SERVICE_DISABLED"), Problem.API_OFF, 1),
        (403, refused("rateLimitExceeded"), Problem.BUSY, 4),
        (403, refused("userRateLimitExceeded"), Problem.BUSY, 4),
        (429, refused("rateLimitExceeded"), Problem.BUSY, 4),
        (429, b"SECRET", Problem.BUSY, 4),
        (500, refused("backendError"), Problem.SERVER, 4),
        (503, b"<html>SECRET", Problem.SERVER, 4),
        (403, b"SECRET", Problem.REFUSED, 1),
        (400, refused("SECRET"), Problem.REFUSED, 1),
    ],
)
def test_each_failure_has_its_message_and_an_end(
    signed_in, status, data, problem, most
):
    for path in (LIST, HISTORY, LIST + "/a1"):
        signed_in.answers[path] = [(status, data)]
    for call in (
        lambda: Gmail().inbox_ids(None),
        lambda: Gmail().inbox_ids("5-5"),
        lambda: Gmail().read("a1"),
    ):
        signed_in.requests.clear()
        assert problem_of(call) is problem
        assert len(signed_in.paths()) - signed_in.paths().count("/token") <= most


def test_the_other_messages(google, monkeypatch):
    write_files(token=False)
    assert problem_of(Gmail().inbox_ids, None) is Problem.NOT_SIGNED_IN
    write_files()
    google.answers["/token"] = [(400, {"error": "invalid_grant"})]
    assert problem_of(Gmail().inbox_ids, None) is Problem.REVOKED

    def offline(_host, _seconds):
        raise socket.gaierror(8, "SECRET")

    monkeypatch.setattr(google_http, "_dial", offline)
    assert problem_of(Gmail().inbox_ids, None) is Problem.UNREACHABLE


def test_a_short_failure_is_overcome(signed_in):
    good = (200, {"id": "a1", "labelIds": ["INBOX"]})
    busy = (429, refused("rateLimitExceeded"))
    signed_in.answers[LIST + "/a1"] = [(500, b""), busy, (401, b""), good]
    assert Gmail().labels("a1") == {"INBOX"}


def test_signing_out_revokes_and_deletes(signed_in):
    signed_in.answers["/revoke"] = [(200, {})]
    assert sign_out() is True
    assert signed_in.queries("/revoke") == [{"token": [REFRESH]}]
    assert [path.name for path in folder().iterdir()] == ["client_secret.json"]
    assert sign_out() is False
    assert problem_of(access_token) is Problem.NOT_SIGNED_IN


@pytest.mark.parametrize("status", [302, 400, 500])
def test_signing_out_deletes_even_if_google_fails(signed_in, status):
    signed_in.answers["/revoke"] = [(status, b"SECRET")]
    assert problem_of(sign_out) is Problem.NOT_REVOKED
    assert not (folder() / "token.json").exists()


# 5. The connection


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_not_followed(signed_in, status):
    signed_in.headers = {"Location": f"https://{google_http.GMAIL}{LIST}/other"}
    signed_in.answers[LIST + "/a1"] = [(status, b"")]
    assert problem_of(Gmail().read, "a1") is Problem.REFUSED
    assert LIST + "/other" not in signed_in.paths()


@pytest.mark.parametrize(
    "path",
    ["messages/a1/trash", "messages/send", "labels", "profile", "drafts", "threads/a1"]
    + ["settings/filters", "messages/a1/", "messages//", "../me/messages", "history/1"]
    + ["messages/a1?x=1#", "messages\r\nX: y", "messages/a1%2ftrash", ""],
)
def test_other_paths_are_refused(google, path):
    if path == "messages/send":  # only a read of a message with that id
        google.answers[LIST + "/send"] = [(200, {})]
        get_gmail(path, {"a": 1}, "TOKEN")
        assert google.requests[0][0] == "GET"
        return
    assert problem_of(get_gmail, path, {"a": 1}, "TOKEN") is Problem.NOT_ALLOWED
    assert not google.requests


def test_all_of_the_client_only_sends_get_to_gmail(signed_in):
    signed_in.answers[LIST] = [(200, {"messages": [{"id": "a1"}]})]
    message = {"id": "a1", "raw": "QQ", "historyId": "5", "labelIds": ["INBOX"]}
    signed_in.answers[LIST + "/a1"] = [(200, message)]
    mailbox = Gmail()
    mailbox.inbox_ids(mailbox.inbox_ids(None).cursor)
    mailbox.read("a1")
    mailbox.labels("a1")
    methods = {method for method, host, *_ in signed_in.requests if "gmail" in host}
    assert methods == {"GET"}
    assert {host for _, host, *_ in signed_in.requests} == {
        "gmail.googleapis.com",
        "oauth2.googleapis.com",
    }


class RawServer:
    """Speaks TLS as Google would, and then does whatever a test wants."""

    def __init__(self, certificate, speak):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(*certificate)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.speak = speak
        self.sent = 0
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            plain, _ = self.listener.accept()
            plain.settimeout(5)
            with self.context.wrap_socket(plain, server_side=True) as secure:
                secure.recv(65536)
                for part in self.speak():
                    secure.sendall(part)
                    self.sent += len(part)
        except OSError:  # the app has hung up
            pass
        finally:
            self.listener.close()


@pytest.fixture
def raw(monkeypatch, certificate, google):
    def start(speak):
        server = RawServer(certificate, speak)
        monkeypatch.setattr(
            google_http,
            "_dial",
            lambda _host, _seconds: socket.create_connection(
                ("127.0.0.1", server.port), 5
            ),
        )
        return server

    return start


OK = b"HTTP/1.1 200 OK\r\n"


def slowly(start, piece):
    yield start
    while True:
        time.sleep(0.02)
        yield piece


@pytest.mark.parametrize(
    ("start", "piece"),
    [
        (b"", b"H"),
        (OK, b"X: y\r\n"),
        (OK + b"X: ", b"y"),
        (OK + b"Content-Length: 100000\r\n\r\n", b" "),
        (OK + b"Transfer-Encoding: chunked\r\n\r\n", b"1\r\n \r\n"),
        (b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
        (b"HTTP/1.1 500 No\r\n\r\n", b" "),
    ],
)
def test_a_slow_reply_is_cut(raw, start, piece):
    raw(lambda: slowly(start, piece))
    begin = time.monotonic()
    call = (get_gmail, "messages", {}, "TOKEN", 10_000, 0.4)
    assert problem_of(*call) is Problem.UNREACHABLE
    assert time.monotonic() - begin < 2


def test_a_handshake_that_never_comes_is_cut(monkeypatch):
    listener = socket.create_server(("127.0.0.1", 0))
    address = listener.getsockname()
    monkeypatch.setattr(
        google_http,
        "_dial",
        lambda _host, _seconds: socket.create_connection(address, 5),
    )
    begin = time.monotonic()
    call = (get_gmail, "messages", {}, "TOKEN", 10_000, 0.4)
    assert problem_of(*call) is Problem.UNREACHABLE
    assert time.monotonic() - begin < 2
    listener.close()


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"SECRET\r\n\r\n",
        b"HTTP/1.1 SECRET\r\n\r\n",
        OK + b"SECRET: " + b"x" * 70_000 + b"\r\n\r\n{}",
        OK + b"SECRET: 1\r\n" * 200 + b"\r\n{}",
        OK + b"Transfer-Encoding: chunked\r\n\r\nSECRET\r\n{}",
        OK + b"Transfer-Encoding: chunked\r\n\r\nff\r\n{}",
        OK + b'Content-Length: 99\r\n\r\n{"id": "a1", "raw": "QQ',
        OK + b"Content-Length: 0\r\n\r\n{}",
        OK + b"Content-Encoding: gzip\r\n\r\n\x1f\x8bSECRET",
    ],
)
def test_a_broken_reply_is_a_fixed_error(raw, reply):
    raw(lambda: [reply])
    problem = problem_of(lambda: get_gmail("messages", {}, "TOKEN").json())
    assert problem in (Problem.UNREACHABLE, Problem.UNREADABLE)


@pytest.mark.parametrize(
    "head",
    [
        b"\r\n",
        b"Content-Length: 40000000\r\n\r\n",
        b"Content-Length: -1\r\n\r\n",
        b"Transfer-Encoding: chunked\r\n\r\n2625a00\r\n",
        b"Transfer-Encoding: chunked\r\n\r\n-1\r\n",
    ],
)
def test_a_huge_reply_is_not_read_to_its_end(raw, head):
    """The server offers 40 MB, and the limit is 0.1 MB."""
    server = raw(lambda: [OK + head, *[b" " * 100_000] * 400])
    call = (get_gmail, "messages", {}, "TOKEN", 100_000, 5)
    assert problem_of(*call) in (Problem.TOO_LONG, Problem.UNREACHABLE)
    time.sleep(0.1)
    assert server.sent < 10_000_000


def test_a_certificate_of_nobody_known_is_refused(google, monkeypatch):
    monkeypatch.setattr(google_http, "_context", REAL_CONTEXT)
    assert problem_of(get_gmail, "messages", {}, "TOKEN") is Problem.CERTIFICATE
    form = {"token": "SECRET"}
    assert problem_of(post_oauth, "/revoke", form) is Problem.CERTIFICATE
    assert not google.requests


# 6. Listing, against a mailbox that behaves as Google documents


class Mailbox:
    """A Gmail mailbox with a history. `before` runs ahead of each reply.

    The pages of one listing are fixed when it starts. Mail that arrives later isn't in
    them, although each page gives the newest history id.
    """

    def __init__(self, google):
        self.google = google
        self.messages = {}  # id: [labels, history id, time]
        self.records = []  # history id, kind, message id, labels that changed
        self.history_id = 1000
        self.forgotten = 0  # up to this history id
        self.page = 2
        self.listings = []  # what the page tokens stand for
        self.show_labels = True
        self.before = lambda path: None
        google.answers = self

    def get(self, path):
        """Called by the fake Google for each request, after noting it."""
        if path == "/token":
            return [(200, grant())]
        self.before(path)
        query = {n: v[0] for n, v in self.google.requests[-1][3].items()}
        if path == HISTORY:
            return [self.history(query)]
        if path == LIST:
            return [(200, self.list(query))]
        message_id = path.removeprefix(LIST + "/")
        if message_id not in self.messages:
            return [(404, refused("notFound"))]
        labels, history_id, _ = self.messages[message_id]
        data = {"id": message_id, "historyId": str(history_id), "raw": "QQ"}
        return [(200, data | {"labelIds": sorted(labels)})]

    def note(self, kind, message_id, changed=()):
        self.history_id += 7
        self.records.append((self.history_id, kind, message_id, list(changed)))
        if message_id in self.messages:
            self.messages[message_id][1] = self.history_id

    def deliver(self, message_id, *labels, at=None):
        labels = set(labels or ["INBOX", "UNREAD"])
        self.messages[message_id] = [labels, 0, at or time.time()]
        self.note("messagesAdded", message_id)

    def label(self, message_id, add=(), remove=()):
        labels = self.messages[message_id][0]
        labels |= set(add)
        labels -= set(remove)
        self.note("labelsAdded" if add else "labelsRemoved", message_id, add or remove)

    def delete(self, message_id):
        del self.messages[message_id]
        self.note("messagesDeleted", message_id)

    def cut(self, items, query, name):
        if "pageToken" in query:
            number, start = map(int, query["pageToken"].split("-"))
            items = self.listings[number]
        else:
            number, start = len(self.listings), 0
            self.listings.append(items)
        end = start + min(self.page, int(query["maxResults"]))
        more = {"nextPageToken": f"{number}-{end}"} if end < len(items) else {}
        found = {name: items[start:end]} if items[start:end] else {}
        return found | more

    def list(self, query):
        after = int(query["q"].removeprefix("after:")) if "q" in query else 0
        found = [
            (at, message_id)
            for message_id, (labels, _, at) in self.messages.items()
            if at >= after and ("labelIds" not in query or query["labelIds"] in labels)
        ]
        newest = [{"id": i, "threadId": i} for _, i in sorted(found, reverse=True)]
        return self.cut(newest, query, "messages")

    def history(self, query):
        start = int(query["startHistoryId"])
        if start < self.forgotten:
            return 404, refused("notFound")
        kinds = self.google.requests[-1][3]["historyTypes"]
        assert kinds == ["messageAdded", "labelAdded"]
        records = []
        for history_id, kind, message_id, changed in self.records:
            labels = self.messages.get(message_id, [set()])[0]
            if history_id <= start or "INBOX" not in labels:
                continue
            if kind not in ("messagesAdded", "labelsAdded"):
                continue
            message = {"id": message_id, "threadId": message_id}
            if self.show_labels:
                message["labelIds"] = sorted(labels)
            record = {"id": str(history_id), "messages": [{"id": message_id}]}
            change = {"message": message} | ({"labelIds": changed} if changed else {})
            records.append(record | {kind: [change]})
        page = self.cut(records, query, "history")
        return 200, page | {"historyId": str(self.history_id)}


@pytest.fixture
def mailbox(google):
    write_files()
    return Mailbox(google)


def test_the_first_listing_and_the_next(mailbox):
    mailbox.deliver("old")
    app = Gmail()
    ids, cursor, _ = app.inbox_ids(None)
    assert ids == []
    for number in range(7):
        mailbox.deliver(f"new{number}")
    mailbox.deliver("spam", "SPAM")
    mailbox.deliver("sent", "SENT")
    mailbox.label("old", add=["STARRED"])
    ids, cursor, _ = app.inbox_ids(cursor)
    assert sorted(ids) == [f"new{number}" for number in range(7)]
    mailbox.label("old", remove=["INBOX"])
    mailbox.label("old", add=["INBOX"])
    assert app.inbox_ids(cursor).ids == []


def test_an_empty_mailbox_and_its_first_mail(mailbox):
    app = Gmail()
    ids, cursor, _ = app.inbox_ids(None)
    assert ids == []
    ids, cursor, _ = app.inbox_ids(cursor)
    assert ids == []
    mailbox.deliver("first", at=time.time() + 2)
    ids, cursor, _ = app.inbox_ids(cursor)
    assert ids == ["first"]


def test_a_history_that_is_too_old(mailbox):
    mailbox.deliver("old", at=time.time() - 90_000)
    app = Gmail()
    cursor = app.inbox_ids(None).cursor
    names = [f"new{number}" for number in range(5)]
    for name in names:
        mailbox.deliver(name, at=time.time() + 1)
    mailbox.forgotten = mailbox.history_id
    ids, cursor, _ = app.inbox_ids(cursor)
    assert sorted(ids) == names
    mailbox.deliver("later", at=time.time() + 2)
    assert "later" in app.inbox_ids(cursor).ids


def test_a_too_old_history_and_a_clock_that_is_a_little_fast(mailbox, monkeypatch):
    """Google's time of arrival is then before the time of the last listing here."""
    now = time.time()
    mailbox.deliver("old", at=now - 200_000)
    app = Gmail()
    monkeypatch.setattr(gmail.time, "time", lambda: now - 100_000)
    cursor = app.inbox_ids(None).cursor
    monkeypatch.setattr(gmail.time, "time", lambda: now)
    cursor = app.inbox_ids(cursor).cursor
    mailbox.deliver("new", at=now - 600)
    mailbox.forgotten = mailbox.history_id
    assert app.inbox_ids(cursor).ids == ["new"]


def test_mail_that_arrives_during_a_listing(mailbox):
    """One more arrives before every single reply, also in the fallback."""
    mailbox.page = 1
    mailbox.deliver("old", at=time.time() - 90_000)
    app, listed, arrived = Gmail(), set(), []
    cursor = app.inbox_ids(None).cursor
    for forget in (False, True, False):
        if forget:
            mailbox.forgotten = mailbox.history_id

        def arrive(_path):
            if len(arrived) % 12 != 11:
                arrived.append(f"m{len(arrived)}")
                mailbox.deliver(arrived[-1], at=time.time() + 1)

        mailbox.before = arrive
        arrived.append(f"m{len(arrived)}")
        mailbox.deliver(arrived[-1], at=time.time() + 1)
        ids, cursor, _ = app.inbox_ids(cursor)
        listed |= set(ids)
    mailbox.before = lambda path: None
    listed |= set(app.inbox_ids(cursor).ids)
    assert listed == set(arrived)


def test_mail_that_arrives_during_the_first_listing(mailbox):
    """A message comes in, and the user stars the one before it, between two requests.

    The cursor must not be later than the message that came in.
    """
    mailbox.deliver("old", at=time.time() - 60)

    def arrive(path):
        if path == LIST + "/old":
            mailbox.before = lambda path: None
            mailbox.deliver("new", at=time.time() + 1)
            mailbox.label("old", add=["STARRED"])

    mailbox.before = arrive
    app = Gmail()
    cursor = app.inbox_ids(None).cursor
    assert app.inbox_ids(cursor).ids == ["new"]


def test_deleted_messages_do_not_break_it(mailbox):
    mailbox.deliver("old")
    app = Gmail()
    cursor = app.inbox_ids(None).cursor
    mailbox.deliver("gone")
    mailbox.deliver("kept")
    mailbox.show_labels = False

    def delete(path):
        if path == LIST + "/gone":
            mailbox.before = lambda path: None
            mailbox.delete("gone")

    mailbox.before = delete
    ids, cursor, _ = app.inbox_ids(cursor)
    assert ids == ["gone", "kept"]  # without labels, the request's filter decides
    assert problem_of(app.read, "gone") is Problem.NOT_FOUND
    mailbox.delete("kept")
    assert problem_of(app.read, "kept") is Problem.NOT_FOUND
    mailbox.deliver("next")
    assert app.inbox_ids(cursor).ids == ["next"]


@pytest.mark.parametrize("seed", range(6))
def test_nothing_is_missed_in_a_busy_mailbox(mailbox, seed):
    """Random events between and during listings, with a forgotten history sometimes."""
    chance = random.Random(seed)
    mailbox.page = 1
    mailbox.deliver("old", at=time.time() - 90_000)
    app, listed, delivered, moved = Gmail(), set(), set(), set()
    cursor = app.inbox_ids(None).cursor

    def event(_path=None):
        kind = chance.random()
        name = f"m{len(mailbox.records)}"
        if kind < 0.35:
            mailbox.deliver(name, at=time.time() + 1)
            delivered.add(name)
        elif kind < 0.45:
            mailbox.deliver(name, "SPAM", at=time.time() + 1)
        elif kind < 0.6:
            mailbox.label(chance.choice(list(mailbox.messages)), add=["STARRED"])
        elif kind < 0.65:
            mailbox.forgotten = mailbox.history_id
        elif kind < 0.7 and len(mailbox.messages) > 1:
            name = chance.choice([i for i in mailbox.messages if i != "old"])
            mailbox.delete(name)
            moved.add(name)

    for _ in range(12):
        mailbox.show_labels = chance.random() < 0.7
        mailbox.before = lambda path: None
        for _ in range(4):
            event()
        mailbox.before = event
        ids, cursor, _ = app.inbox_ids(cursor)
        listed |= set(ids)
    mailbox.before = lambda path: None
    listed |= set(app.inbox_ids(cursor).ids)
    assert delivered - moved <= listed
    assert listed <= delivered


# 7. Reading


def encoded(data, padded):
    text = base64.urlsafe_b64encode(data).decode()
    return text if padded else text.rstrip("=")


@pytest.mark.parametrize("padded", [True, False])
def test_reading_gives_the_exact_bytes(signed_in, padded):
    chance = random.Random(7)
    samples = [bytes(range(256)), b"\0", b"\xff\xfe\xfd", b"\r\n\r\n", b"a\rb\nc\r\n"]
    samples += [b"Subject: caf\xe9 \xff\r\n\r\n", "\u65e5\U0001f600".encode(), b" "]
    samples += [bytes([first, second]) for first in (0, 251) for second in (255, 62)]
    samples += [chance.randbytes(size) for size in [*range(1, 20), 1000, 70_001]]
    answers = [
        (200, {"id": "a1", "historyId": "5", "raw": encoded(data, padded)})
        for data in samples
    ]
    signed_in.answers[LIST + "/a1"] = [*answers, answers[-1]]
    app = Gmail()
    assert [app.read("a1") for _ in samples] == samples


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 410, 429, 500])
def test_only_a_404_for_the_message_means_gone(signed_in, status):
    signed_in.answers[LIST + "/a1"] = [(status, {})]
    with pytest.raises(GoogleError) as caught:
        Gmail().read("a1")
    assert isinstance(caught.value, MessageGone) == (status == 404)


def test_a_404_from_elsewhere_is_not_gone(signed_in):
    signed_in.answers["/token"] = [(404, refused("notFound"))]
    with pytest.raises(GoogleError) as caught:
        Gmail().read("a1")
    assert not isinstance(caught.value, MessageGone)
    signed_in.answers["/token"] = [(200, grant())]
    signed_in.answers[LIST] = [(404, refused("notFound"))]
    for cursor in (None, "-5"):
        with pytest.raises(GoogleError) as caught:
            Gmail().inbox_ids(cursor)
        assert not isinstance(caught.value, MessageGone)


# 8. Hostile replies

ODD = [None, True, -1, 1.5, 10**30, "", "SECRET \u00e9\ud800", "../SECRET", "a\r\nb"]
ODD += [[], ["SECRET"], [[]], {}, {"id": "SECRET/"}, [None], [{"id": ["SECRET"]}]]


def variants(data):
    """The same data with each value in turn missing or replaced."""
    items = data.items() if isinstance(data, dict) else enumerate(data)
    for key, value in list(items):
        copy = data.copy()
        del copy[key]
        yield copy
        inner = variants(value) if isinstance(value, dict | list) else ()
        for odd in [*ODD, *inner]:
            copy = data.copy()
            copy[key] = odd
            yield copy


def test_odd_replies_never_crash_or_leak(monkeypatch):
    """Every value of every reply, replaced in turn. The network is left out."""
    message = {"id": "a1", "historyId": "5", "raw": "QUJD", "labelIds": ["INBOX"]}
    added = {"messagesAdded": [{"message": {"id": "a1", "labelIds": ["INBOX"]}}]}
    good = {
        "messages/a1": message,
        "messages": {"messages": [{"id": "a1"}]},
        "history": {"history": [added], "historyId": "9"},
    }
    token = google_sign_in.AccessToken("TOKEN", time.time() + 9000)
    monkeypatch.setattr(gmail, "access_token", lambda _seconds: token)
    monkeypatch.setattr(gmail, "MAX_PAGES", 5)
    replies = {}

    def answer(path, *_):
        data = replies.get(path)
        if data is None:
            return google_http.Reply(404, b"{}")
        return google_http.Reply(200, json.dumps(data).encode())

    monkeypatch.setattr(gmail, "get_gmail", answer)
    calls = {
        "messages/a1": [lambda app: app.message("a1"), lambda app: app.inbox_ids(None)],
        "messages": [lambda app: app.inbox_ids(None), lambda app: app.inbox_ids("-5")],
        "history": [lambda app: app.inbox_ids("5-5")],
    }
    tried = 0
    for path, functions in calls.items():
        for data in [*variants(good[path]), *variants(good[path] | {"x": 1})]:
            for function in functions:
                replies.clear()
                replies.update(good | {path: data})
                tried += 1
                try:
                    result = function(Gmail())
                except GoogleError as error:
                    assert str(error) in FIXED_TEXTS
                    assert error.__cause__ is error.__context__ is None
                    continue
                if isinstance(result, gmail.Message):
                    assert result.id == "a1"
                    assert result.raw == b"ABC"
                    assert "ABC" not in repr(result)
                else:
                    assert set(result.ids) <= {"a1"}
                    Gmail().inbox_ids(result.cursor)  # it can be used again
    assert tried > 500


@pytest.mark.parametrize(
    "raw_value",
    ["QUJ", "QUJD=QUJD", "QUJD\n", "QU JD", "Q", "====", "QUJD+/", "QUJ\u00e9"],
)
def test_a_damaged_message_is_an_error_and_not_other_bytes(signed_in, raw_value):
    data = {"id": "a1", "historyId": "5", "raw": raw_value}
    signed_in.answers[LIST + "/a1"] = [(200, data)]
    if raw_value == "QUJ":  # two whole bytes, without the "=" at the end
        assert Gmail().read("a1") == b"AB"
        return
    assert problem_of(Gmail().read, "a1") is Problem.UNREADABLE


def test_deep_and_odd_json_is_refused(signed_in):
    for body in (b"[" * 200_000, b'{"id":' * 50_000, b"\xff\xfe", b"9" * 9000, b""):
        signed_in.answers[LIST + "/a1"] = [(200, body)]
        assert problem_of(Gmail().read, "a1") is Problem.UNREADABLE


def test_pages_without_an_end_stop(signed_in, monkeypatch):
    monkeypatch.setattr(gmail, "MAX_PAGES", 20)
    for path, cursor in ((HISTORY, "5-5"), (LIST, "-5")):
        pages = [
            (200, {"historyId": "9", "nextPageToken": f"p{number}"})
            for number in range(50)
        ]
        signed_in.requests.clear()
        # A history that is too long falls back to the list, which has no end either.
        signed_in.answers[LIST] = pages.copy()
        signed_in.answers[path] = pages
        assert problem_of(Gmail().inbox_ids, cursor) is Problem.TOO_LONG
        assert signed_in.paths().count(path) <= 21


@pytest.mark.parametrize("name", ["/", "a/b", "..", "a?b", "a%2f", "a b", "\u0661", ""])
def test_odd_ids_are_neither_listed_nor_sent(signed_in, name):
    signed_in.answers[LIST] = [(200, {"messages": [{"id": name}]})]
    assert problem_of(Gmail().inbox_ids, "-5") is Problem.UNREADABLE
    signed_in.requests.clear()
    assert problem_of(Gmail().read, name) is Problem.BAD_ID
    assert not signed_in.requests
