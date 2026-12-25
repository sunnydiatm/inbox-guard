import socket
import ssl
import time

import pytest
from fake_google import GMAIL, OAUTH, FakeGoogle, error, make_certificate

from inbox_guard import google_http
from inbox_guard.google_http import GoogleError, Problem, get_gmail, post_oauth

LIST = "/gmail/v1/users/me/messages"
REAL_CONTEXT, REAL_DIAL = google_http._context, google_http._dial


def fails(problem, function, *arguments, **options):
    """It raises exactly this problem, with nothing else attached."""
    with pytest.raises(GoogleError) as caught:
        function(*arguments, **options)
    assert caught.value.problem is problem
    assert str(caught.value) == str(problem)
    assert caught.value.__cause__ is caught.value.__context__ is None


def test_gmail_gets_a_get_with_the_token_in_a_header(google):
    google.answers[LIST] = [(200, {"messages": []})]
    reply = get_gmail("messages", {"labelIds": "INBOX"}, "TOKEN")
    assert reply.json() == {"messages": []}
    [(method, host, path, query, headers)] = google.requests
    assert (method, host, path) == ("GET", GMAIL, LIST)
    assert query == {"labelIds": ["INBOX"]}
    assert headers["Authorization"] == "Bearer TOKEN"


def test_secrets_go_in_the_body_of_a_post(google):
    google.answers["/token"] = [(200, {})]
    post_oauth("/token", {"code": "4/a b&c"})
    [(method, host, path, form, _)] = google.requests
    assert (method, host, path) == ("POST", OAUTH, "/token")
    assert form == {"code": ["4/a b&c"]}


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "HEAD", "get"])
def test_only_get_goes_to_gmail(google, method):
    target = f"{LIST}?maxResults=1"
    sent = (GMAIL, method, target, {}, None, 100, 1)
    fails(Problem.NOT_ALLOWED, google_http._send, *sent)
    assert not google.requests


@pytest.mark.parametrize(
    ("host", "method", "target", "body"),
    [
        (GMAIL, "GET", f"{LIST}?a=1", b"body"),
        (GMAIL, "GET", f"{LIST}/1/modify?a=1", None),
        (GMAIL, "GET", f"{LIST}/../labels?a=1", None),
        (GMAIL, "GET", f"{LIST}/%2e%2e?a=1", None),
        (GMAIL, "GET", f"{LIST}?a=1 HTTP/1.1\r\nX: y", None),
        (GMAIL, "GET", f"{LIST}?a=1\n", None),
        (GMAIL, "GET", "/gmail/v1/users/ana@example.com/messages?a=1", None),
        (GMAIL, "GET", "/gmail/v1/users/me/settings/filters?", None),
        (GMAIL, "POST", "/token", b""),
        (OAUTH, "GET", "/token", None),
        (OAUTH, "POST", "/other", b""),
        (OAUTH, "GET", f"{LIST}?a=1", None),
        ("example.com", "GET", f"{LIST}?a=1", None),
        ("accounts.google.com", "POST", "/token", b""),
    ],
)
def test_every_other_request_is_refused(google, host, method, target, body):
    sent = (host, method, target, {}, body, 100, 1)
    fails(Problem.NOT_ALLOWED, google_http._send, *sent)
    assert not google.requests


@pytest.mark.parametrize("token", ["", "a b", "a\r\nX: y", "é", "a" * 5000])
def test_an_odd_token_is_not_sent(google, token):
    fails(Problem.NOT_ALLOWED, get_gmail, "messages", {}, token)
    assert not google.requests


def test_a_redirect_is_not_followed(google):
    google.headers = {"Location": f"https://{GMAIL}{LIST}/1?format=raw"}
    google.answers[LIST] = [(302, b"")]
    assert get_gmail("messages", {}, "TOKEN").status == 302
    assert google.paths() == [LIST]


def test_proxy_settings_are_ignored(google, monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    google.answers[LIST] = [(200, {})]
    assert get_gmail("messages", {}, "TOKEN").status == 200


def test_the_real_context_checks_certificates_and_writes_no_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys"))
    REAL_CONTEXT.cache_clear()
    context = REAL_CONTEXT()
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname
    assert not context.keylog_filename


def test_an_unknown_certificate_is_refused(google, monkeypatch):
    monkeypatch.setattr(google_http, "_context", REAL_CONTEXT)
    fails(Problem.CERTIFICATE, get_gmail, "messages", {}, "TOKEN")
    assert not google.requests


def test_a_certificate_for_another_host_is_refused(google, monkeypatch, tmp_path):
    cert, key = make_certificate(tmp_path, "other", ["example.com"])
    other = FakeGoogle(cert, key)
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.load_verify_locations(cert)
    monkeypatch.setattr(google_http, "_context", lambda: trusting)
    google.port = other.port
    try:
        fails(Problem.CERTIFICATE, get_gmail, "messages", {}, "TOKEN")
        assert not other.requests
    finally:
        other.close()


def test_no_network(monkeypatch):
    def fail(*_):
        raise OSError("SECRET")

    monkeypatch.setattr(google_http, "_dial", fail)
    fails(Problem.UNREACHABLE, get_gmail, "messages", {}, "TOKEN")


def test_a_reply_that_never_ends_is_cut(google):
    google.answers[LIST] = [(200, {})]
    google.drip = True
    start = time.monotonic()
    fails(Problem.UNREACHABLE, get_gmail, "messages", {}, "TOKEN", seconds=0.3)
    assert time.monotonic() - start < 3


def test_a_reply_has_a_largest_size(google):
    google.answers[LIST] = [(200, b"x" * 100), (200, b"x" * 101)]
    assert get_gmail("messages", {}, "TOKEN", max_bytes=100).status == 200
    fails(Problem.TOO_LONG, get_gmail, "messages", {}, "TOKEN", max_bytes=100)


@pytest.mark.parametrize(
    "body", [b"", b"SECRET", b"[]", b"\xff", b"[" * 200_000, b"1" * 9000, b"null"]
)
def test_a_reply_that_is_not_an_object_is_refused(google, body):
    google.answers[LIST] = [(200, body)]
    reply = get_gmail("messages", {}, "TOKEN")
    fails(Problem.UNREADABLE, reply.json)
    assert reply.reasons() == set()


@pytest.mark.parametrize(
    "data", [{}, {"error": 1}, {"error": {"errors": 1}}, {"error": {"errors": [1]}}]
)
def test_an_odd_error_has_no_reasons(google, data):
    google.answers[LIST] = [(403, data)]
    assert get_gmail("messages", {}, "TOKEN").reasons() == set()


def test_reasons_come_from_both_lists(google):
    google.answers[LIST] = [(403, error("a", details=["b"]))]
    reply = get_gmail("messages", {}, "TOKEN")
    assert reply.reasons() == {"a", "b"}
    assert "SECRET" not in repr(reply)


def test_all_addresses_share_the_time_for_connecting(monkeypatch):
    """Addresses that never answer leave time for one that does."""
    limits = []

    class Socket:
        def __init__(self, *_):
            pass

        def settimeout(self, seconds):
            limits.append(seconds)

        def connect(self, address):
            if address == "dead":
                time.sleep(limits[-1])
                raise TimeoutError("SECRET")

        def close(self):
            pass

    def answers(*addresses):
        found = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", a) for a in addresses]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)

    monkeypatch.setattr(socket, "socket", Socket)
    answers("dead", "dead", "good")
    REAL_DIAL(GMAIL, 0.6)
    assert limits[0] == pytest.approx(0.2, abs=0.05)
    assert limits[-1] == google_http.IDLE_SECONDS
    answers(*["dead"] * 5)
    start = time.monotonic()
    with pytest.raises(OSError):
        REAL_DIAL(GMAIL, 0.5)
    assert time.monotonic() - start < 1


def test_connecting_counts_for_the_time_limit(google, monkeypatch):
    dial, asked = google_http._dial, []

    def slow(host, seconds):
        asked.append(seconds)
        time.sleep(0.3)
        return dial(host, seconds)

    monkeypatch.setattr(google_http, "_dial", slow)
    google.answers[LIST] = [(200, {})]
    fails(Problem.UNREACHABLE, get_gmail, "messages", {}, "TOKEN", seconds=0.2)
    get_gmail("messages", {}, "TOKEN")
    assert asked == [0.2, google_http.CONNECT_SECONDS]


def test_no_memory_for_a_reply(google, monkeypatch):
    def full(*_):
        raise MemoryError("SECRET")

    google.answers[LIST] = [(200, {})]
    reply = get_gmail("messages", {}, "TOKEN")
    monkeypatch.setattr(google_http.json, "loads", full)
    fails(Problem.TOO_LONG, reply.json)
    monkeypatch.setattr(google_http.http.client.HTTPResponse, "read1", full)
    fails(Problem.TOO_LONG, get_gmail, "messages", {}, "TOKEN")


@pytest.mark.parametrize("content", [None, b"", b"SECRET"])
def test_without_the_systems_certificates_nothing_is_sent(
    google, monkeypatch, tmp_path, certificate, content
):
    """It never falls back to the ones that the environment names."""
    file = tmp_path / "cert.pem"
    if content is not None:
        file.write_bytes(content)
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    places = ssl.DefaultVerifyPaths("", "", "", str(file), "", str(tmp_path / "none"))
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: places)
    REAL_CONTEXT.cache_clear()
    monkeypatch.setattr(google_http, "_context", REAL_CONTEXT)
    fails(Problem.NO_CERTIFICATES, get_gmail, "messages", {}, "TOKEN")
    assert not google.requests


def test_the_system_has_certificates():
    REAL_CONTEXT.cache_clear()
    assert REAL_CONTEXT().verify_mode is ssl.CERT_REQUIRED
