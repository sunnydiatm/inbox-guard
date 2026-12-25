# ruff: noqa: F811
"""Attacks on the Google sign-in and the Gmail client. Everything here is made up."""

import base64
import json
import os
import socket
import subprocess
import threading
import time

import pytest
from test_google_sign_in import (
    CLIENT,
    CODE,
    REFRESH,
    browser,  # noqa: F401
    granted,
    mode,
    path,
    visit,
    write,
)

from inbox_guard import google_http, google_sign_in
from inbox_guard.gmail import Gmail
from inbox_guard.google_http import GoogleError, Problem, get_gmail
from inbox_guard.google_sign_in import access_token, sign_in, sign_out

LIST = "/gmail/v1/users/me/messages"
REAL_CONTEXT = google_http._context


@pytest.fixture
def real_context(monkeypatch):
    REAL_CONTEXT.cache_clear()
    monkeypatch.setattr(google_http, "_context", REAL_CONTEXT)
    yield
    REAL_CONTEXT.cache_clear()


@pytest.mark.parametrize("name", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_an_environment_variable_adds_no_trusted_certificate(
    google, real_context, certificate, monkeypatch, tmp_path, name
):
    value = certificate[0]
    if name == "SSL_CERT_DIR":
        digest = subprocess.run(
            ["openssl", "x509", "-hash", "-noout", "-in", str(certificate[0])],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        (tmp_path / f"{digest}.0").write_bytes(certificate[0].read_bytes())
        value = tmp_path
    monkeypatch.setenv(name, str(value))
    write("client_secret.json", CLIENT)
    write(
        "token.json",
        {"scope": google_sign_in.Scope.MESSAGES.value, "refresh_token": REFRESH},
    )
    google.answers["/token"] = [(200, granted(refresh_token=None))]
    with pytest.raises(GoogleError) as caught:
        access_token()
    assert caught.value.problem in (Problem.CERTIFICATE, Problem.NO_CERTIFICATES)
    assert not google.requests, "the refresh token and client secret went out"


@pytest.mark.parametrize("umask", [0o000, 0o277, 0o777])
def test_an_odd_umask(google, browser, umask):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    before = os.umask(umask)
    try:
        sign_in()
    finally:
        os.umask(before)
    assert mode(path("token.json")) == 0o600
    google.answers["/token"] = [(200, granted(refresh_token=None))]
    access_token()


def test_ctrl_c_while_saving_leaves_no_token(google, browser, monkeypatch):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    google.answers["/revoke"] = [(200, {})]

    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(google_sign_in.os, "fsync", stop)
    with pytest.raises(KeyboardInterrupt):
        sign_in()
    assert not path("token.json.new").exists()
    assert google.queries("/revoke") == [{"token": [REFRESH]}]


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("after", [False, True])
def test_ctrl_c_around_the_last_step(google, browser, monkeypatch, old, after):
    """Afterwards the new sign-in is either saved as a whole or not there at all."""
    write("client_secret.json", CLIENT)
    scope = google_sign_in.Scope.MESSAGES.value
    if old:
        write("token.json", {"scope": scope, "refresh_token": "old"})
    google.answers["/token"] = [(200, granted())]
    google.answers["/revoke"] = [(200, {})]
    replace = os.replace

    def stop(*arguments):
        if after:
            replace(*arguments)
        raise KeyboardInterrupt

    monkeypatch.setattr(google_sign_in.os, "replace", stop)
    with pytest.raises(KeyboardInterrupt):
        sign_in()
    assert not path("token.json.new").exists()
    saved = google_sign_in._saved_token()
    expected = REFRESH if after else "old" if old else None
    assert (saved and saved[1]) == expected
    # What isn't saved is revoked, unless that could end the older sign-in.
    revoked = [] if after or old else [{"token": [REFRESH]}]
    assert google.queries("/revoke") == revoked


def test_sign_out_with_a_folder_in_the_way(google):
    scope = google_sign_in.Scope.MESSAGES.value
    write("token.json", {"scope": scope, "refresh_token": REFRESH})
    path("token.json.new").mkdir()
    google.answers["/revoke"] = [(200, {})]
    with pytest.raises(GoogleError) as caught:
        sign_out()
    assert caught.value.problem is Problem.FILE
    assert google.queries("/revoke") == [{"token": [REFRESH]}]
    assert not path("token.json").exists()


def test_sign_out_after_a_crash_does_not_claim_there_was_no_sign_in(google):
    write(
        "token.json.new",
        {"scope": google_sign_in.Scope.MESSAGES.value, "refresh_token": REFRESH},
    )
    google.answers["/revoke"] = [(200, {})]
    assert sign_out() is True
    assert google.queries("/revoke") == [{"token": [REFRESH]}]


def test_no_room_for_the_listener_thread_does_not_hang(browser, monkeypatch):
    write("client_secret.json", CLIENT)

    def fail(_self):
        raise RuntimeError("can't start new thread")

    def run():
        try:
            sign_in()
        except BaseException as error:
            result.append(error)

    result = []
    outer = threading.Thread(target=run, daemon=True)
    start = threading.Thread.start
    monkeypatch.setattr(
        threading.Thread,
        "start",
        lambda self: start(self) if self is outer else fail(self),
    )
    outer.start()
    outer.join(3)
    assert result and isinstance(result[0], GoogleError)


def test_nobody_else_can_take_the_port():
    server = google_sign_in._Listener("state")
    try:
        for option in (None, socket.SO_REUSEADDR, socket.SO_REUSEPORT):
            with socket.socket() as thief:
                if option:
                    thief.setsockopt(socket.SOL_SOCKET, option, 1)
                with pytest.raises(OSError):
                    thief.bind(("127.0.0.1", server.server_port))
        with socket.socket() as wide:  # allowed by macOS, but must not get anything
            wide.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                wide.bind(("0.0.0.0", server.server_port))
                wide.listen()
            except OSError:
                return
            threading.Thread(target=server.serve_forever, daemon=True).start()
            assert visit(server.server_port, "/")[0] == 400
            server.shutdown()
    finally:
        server.server_close()


def raw(port, data):
    with socket.create_connection(("127.0.0.1", port), 3) as s:
        s.sendall(data)
        out = b""
        try:
            while part := s.recv(4096):
                out += part
        except OSError:
            pass
        return out


def test_hostile_requests_with_the_right_state_but_another_host(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    replies = []

    def act():
        p, state = browser.port, browser.query["state"].encode()
        good = b"Host: 127.0.0.1:%d\r\n" % p
        q = b"/?code=EVIL&state=" + state
        for request in (
            b"GET " + q + b"\r\n\r\n",
            b"GET " + q + b" HTTP/1.1\r\n\r\n",
            b"GET " + q + b" HTTP/1.1\r\nHost: evil.example\r\n\r\n",
            b"GET " + q + b" HTTP/1.1\r\nHost: evil.example\r\n" + good + b"\r\n",
            b"GET " + q + b" HTTP/1.1\r\n" + good + good + b"\r\n",
            b"GET " + q + b" HTTP/1.1\r\nHost: 127.0.0.1:%d.evil\r\n\r\n" % p,
            b"GET " + q + b" HTTP/1.1\r\nHost: localhost:%d\r\n\r\n" % p,
            b"POST " + q + b" HTTP/1.1\r\n" + good + b"\r\n",
            b"HEAD " + q + b" HTTP/1.1\r\n" + good + b"\r\n",
            b"GET " + q + b"&state=x HTTP/1.1\r\n" + good + b"\r\n",
            b"GET /x" + q[1:] + b" HTTP/1.1\r\n" + good + b"\r\n",
            b"GET /?code=EVIL&state= HTTP/1.1\r\n" + good + b"\r\n",
            b"GET /?code=EVIL&state=%ff%C3%A9 HTTP/1.1\r\n" + good + b"\r\n",
            b"GET //[/?x HTTP/1.1\r\n" + good + b"\r\n",
            b"\xff\x00 SECRET\r\n\r\n",
            b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n",
        ):
            replies.append(raw(p, request))
        browser.come_back(code=CODE)

    browser.act = act
    sign_in()
    assert google.queries("/token")[0]["code"] == [CODE]
    for reply in replies:
        assert b"200" not in reply.split(b"\r\n")[0]
        assert b"EVIL" not in reply and b"SECRET" not in reply


def test_many_idle_and_slow_connections_do_not_block_the_sign_in(google, browser):
    write("client_secret.json", CLIENT)
    google.answers["/token"] = [(200, granted())]
    held = []

    def act():
        for i in range(150):
            s = socket.create_connection(("127.0.0.1", browser.port), 3)
            s.sendall(b"GET /?state=x" if i % 2 else b"")
            held.append(s)
        browser.come_back(code=CODE)

    browser.act = act
    start = time.monotonic()
    sign_in()
    assert time.monotonic() - start < 4
    for s in held:
        s.close()


# Replies


def test_a_reply_that_is_cut_off_is_never_a_message(google, monkeypatch):
    body = json.dumps(
        {
            "id": "a1",
            "raw": base64.urlsafe_b64encode(b"x" * 3000).decode(),
            "historyId": "1",
        }
    ).encode()
    google.headers = {"Content-Length": str(len(body) + 500)}
    google.answers[LIST] = [(200, body[:-300])]
    with pytest.raises(GoogleError):
        get_gmail("messages", {}, "TOKEN").json()


@pytest.mark.parametrize(
    "raw",
    [
        b"\x00",
        b"\r",
        b"a\r\rb\n\n",
        bytes(range(256)) * 5,
        b"\xff\xfe" * 7,
        b"X: =?utf-8?B?" + b"A" * 99999 + b"?=\r\n\r\n",
        b'"}]\\u0000\\',
        b"=" * 9,
        "Subject: \u202e\ud7ff\r\n".encode(),
    ],
)
def test_bytes_round_trip(google, raw):
    box = Gmail()
    box._token = google_sign_in.AccessToken("T", time.time() + 3000)
    google.answers[LIST + "/a1"] = [
        (
            200,
            {
                "id": "a1",
                "historyId": "1",
                "labelIds": ["INBOX"],
                "raw": base64.urlsafe_b64encode(raw).decode(),
            },
        )
    ]
    assert box.read("a1") == raw


@pytest.mark.parametrize(
    "text",
    [
        "QUJD\n",
        "QU JD",
        "QUJD=QUJD",
        "QUJDQ",
        "QQ==QQ==",
        "\ud800",
        "ＱＵＪＤ",
        "====",
        "QUJD\x00",
    ],
)
def test_odd_base64_is_refused_without_a_trace(google, text):
    box = Gmail()
    box._token = google_sign_in.AccessToken("T", time.time() + 3000)
    google.answers[LIST + "/a1"] = [(200, {"id": "a1", "historyId": "1", "raw": text})]
    with pytest.raises(GoogleError) as caught:
        box.message("a1")
    assert caught.value.__context__ is None


def test_only_so_many_connections_stay_open(monkeypatch):
    server = google_sign_in._Listener("state")
    threading.Thread(target=server.serve_forever, args=[0.01], daemon=True).start()
    held = []
    try:
        for _ in range(60):
            held.append(socket.create_connection(("127.0.0.1", server.server_port), 3))
        assert visit(server.server_port, "/?state=state&code=good")[0] == 200
        end = time.monotonic() + 3
        while len(server._open) > google_sign_in.MAX_CONNECTIONS:
            assert time.monotonic() < end
            time.sleep(0.02)
    finally:
        server.shutdown()
        server.server_close()
        for sock in held:
            sock.close()


def test_a_slow_request_cannot_hold_a_connection_for_long(monkeypatch):
    monkeypatch.setattr(google_sign_in._Handler, "timeout", 0.5)
    server = google_sign_in._Listener("state")
    threading.Thread(target=server.serve_forever, args=[0.01], daemon=True).start()
    try:
        with socket.create_connection(("127.0.0.1", server.server_port), 3) as slow:
            for _ in range(15):  # 3 seconds, six times the limit
                slow.sendall(b"x")
                time.sleep(0.2)
            slow.setblocking(False)
            try:
                closed = slow.recv(10) is not None
            except BlockingIOError:
                closed = False
            except OSError:
                closed = True
        assert closed
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        server.shutdown()
        server.server_close()
