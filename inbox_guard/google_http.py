"""The only code that sends anything to Google, over HTTPS.

It can send three kinds of GET request to Gmail, and ask Google's sign-in service for a
token or to revoke one. `_check` refuses everything else, so nothing in the app can
change a mailbox. Errors are fixed text: they never hold a token, an address or any of
an email.
"""

import http.client
import json
import re
import socket
import ssl
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from urllib.parse import urlencode

# The only addresses there are. Nothing can set another one: no option, no environment
# variable, and not the client file from Google, which holds addresses too.
# http.client uses no proxy and follows no redirect.
GMAIL = "gmail.googleapis.com"
OAUTH = "oauth2.googleapis.com"

GMAIL_PATH = "/gmail/v1/users/me/"
_GMAIL_TARGET = re.compile(
    re.escape(GMAIL_PATH) + r"(messages|messages/[A-Za-z0-9_-]{1,64}|history)"
    r"\?[A-Za-z0-9_.~%&=+-]*"
)
_OAUTH_TARGETS = ("/token", "/revoke")
# The characters that a token may have (RFC 6750). Anything else could break a header.
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{1,4096}")

IDLE_SECONDS = 30  # without a single byte, and for connecting
TIMEOUT_SECONDS = 60  # for a whole request, counted from when it has connected
MAX_REPLY_BYTES = 2_000_000
MAX_ERROR_BYTES = 100_000


class Problem(StrEnum):
    """Every text that a GoogleError can have."""

    # Signing in
    NO_CLIENT_FILE = (
        "client_secret.json is missing. The README says how to create it and where to "
        "save it"
    )
    CLIENT_FILE = (
        "client_secret.json can't be used. Download it again, from a client of the "
        'type "Desktop app"'
    )
    CLIENT_REFUSED = (
        "Google doesn't accept client_secret.json. The client may have been deleted. "
        "Create a new one and download its file"
    )
    NO_BROWSER = "the browser can't be opened"
    NO_LISTENER = "the sign-in can't listen for the browser's answer"
    TOO_LATE = (
        "the sign-in took too long. Try again. If Google's page said that the scope is "
        "invalid, add --with-settings"
    )
    DENIED = "access was not granted"
    SCOPE_REFUSED = (
        "Google doesn't offer this permission to the app. Try again with "
        "--with-settings"
    )
    SIGN_IN_FAILED = "Google refused the sign-in. Try again"
    WRONG_SCOPE = (
        "Google granted another permission than the one asked for, so it isn't used. "
        "Sign in again and tick the box for reading email"
    )
    # Files
    UNSAFE_FILE = (
        "the app's folder, or a sign-in file in it, is a link, isn't a normal file or "
        "belongs to another user"
    )
    FILE = "the app's folder, or a sign-in file in it, can't be read or written"
    TOKEN_FILE = "token.json is damaged. Sign in again"
    # Using the sign-in
    NOT_SIGNED_IN = "not signed in to Gmail. Run: uv run python scripts/sign_in.py"
    REVOKED = (
        "Gmail access has expired or was revoked. Sign in again. While the Google "
        'project is in "Testing", this happens every 7 days'
    )
    NOT_REVOKED = (
        "the sign-in was deleted from this computer, but not revoked at Google. Remove "
        "the app's access at https://myaccount.google.com/connections"
    )
    # Requests
    UNREACHABLE = "Google can't be reached, or took too long"
    CERTIFICATE = (
        "the connection to Google isn't safe: its certificate can't be verified"
    )
    NO_TIME_LIMIT = "the time limit for Google can't be set"
    TOO_LONG = "Google's reply is too long"
    UNREADABLE = "Google's reply can't be read"
    API_OFF = (
        "the Gmail API isn't turned on in the Google project. Turn it on, and wait a "
        "few minutes"
    )
    LACKS_ACCESS = "the sign-in doesn't allow this. Sign in again"
    ADMIN = "the account's administrator doesn't allow Gmail apps"
    BUSY = "Gmail's rate limit is reached. Try again in a few minutes"
    QUOTA = "Gmail's daily limit is reached. Try again tomorrow"
    SERVER = "Google has a problem of its own. Try again later"
    NOT_FOUND = "Gmail doesn't have this any more"
    REFUSED = "Google refused the request"
    BAD_ID = "this isn't a Gmail id"
    NOT_ALLOWED = "the app may not send this request"


class GoogleError(Exception):
    """Something about Google or the sign-in failed. `problem` says what."""

    def __init__(self, problem: Problem):
        super().__init__(str(problem))
        self.problem = problem


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes = field(repr=False)

    def json(self) -> dict:
        """The reply's JSON object. Raises GoogleError if it isn't one."""
        data = None
        with suppress(ValueError, RecursionError):
            data = json.loads(self.body)
        if not isinstance(data, dict):
            raise GoogleError(Problem.UNREADABLE)
        return data

    def reasons(self) -> set[str]:
        """Google's code words for an error. Only compare them, and never show them."""
        error = None
        with suppress(GoogleError):
            error = self.json().get("error")
        if isinstance(error, str):  # the sign-in service
            return {error}
        found = set()
        if isinstance(error, dict):  # Gmail
            for name in ("errors", "details"):
                items = error.get(name)
                for item in items if isinstance(items, list) else ():
                    if isinstance(item, dict) and isinstance(item.get("reason"), str):
                        found.add(item["reason"])
        return found


def get_gmail(
    path: str,
    query: dict,
    token: str,
    max_bytes: int = MAX_REPLY_BYTES,
    seconds: float = TIMEOUT_SECONDS,
) -> Reply:
    """Read something from the mailbox. `path` is what comes after GMAIL_PATH."""
    if not TOKEN.fullmatch(token):
        raise GoogleError(Problem.NOT_ALLOWED)
    target = f"{GMAIL_PATH}{path}?{urlencode(query, doseq=True)}"
    headers = {"Authorization": f"Bearer {token}"}
    return _send(GMAIL, "GET", target, headers, None, max_bytes, seconds)


def post_oauth(path: str, form: dict[str, str]) -> Reply:
    """Ask Google's sign-in service for something. Secrets go in the body only."""
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    body = urlencode(form).encode()
    return _send(OAUTH, "POST", path, headers, body, MAX_REPLY_BYTES, TIMEOUT_SECONDS)


def _check(host: str, method: str, target: str, body: bytes | None) -> None:
    """Refuse every request that isn't on this short list. Every request comes here."""
    reads_mail = (
        host == GMAIL
        and method == "GET"
        and body is None
        and _GMAIL_TARGET.fullmatch(target)
    )
    signs_in = host == OAUTH and method == "POST" and target in _OAUTH_TARGETS
    if not (reads_mail or signs_in):
        raise GoogleError(Problem.NOT_ALLOWED)


def _send(
    host: str,
    method: str,
    target: str,
    headers: dict[str, str],
    body: bytes | None,
    max_bytes: int,
    seconds: float,
) -> Reply:
    _check(host, method, target, body)
    # Errors are raised after the "except" blocks. Within one, Python would attach the
    # original error, which can hold the reply or the request.
    problem = reply = None
    connection = http.client.HTTPSConnection(host, context=_context())
    # The socket's own timeout starts again with every byte. This one doesn't.
    deadline, late = None, threading.Event()
    try:
        # The handshake comes after the deadline has started, as it can be slow too.
        connection.sock = _context().wrap_socket(
            _dial(host), server_hostname=host, do_handshake_on_connect=False
        )
        deadline = threading.Timer(seconds, _cut, [connection.sock, late])
        deadline.daemon = True
        deadline.start()
        connection.sock.do_handshake()
        connection.request(method, target, body, headers)
        response = connection.getresponse()
        if response.status == 200:
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                problem = Problem.TOO_LONG
        else:
            data = response.read(MAX_ERROR_BYTES)
        reply = Reply(response.status, data)
    except ssl.SSLCertVerificationError:
        problem = Problem.CERTIFICATE
    except (OSError, ValueError, http.client.HTTPException):
        problem = Problem.UNREACHABLE
    except RuntimeError:  # there is no room for another thread
        problem = Problem.NO_TIME_LIMIT
    finally:
        if deadline:
            deadline.cancel()
        connection.close()
    if late.is_set():  # what was read may be only a part
        problem = Problem.UNREACHABLE
    if problem:
        raise GoogleError(problem)
    return reply


def _dial(host: str) -> socket.socket:
    return socket.create_connection((host, 443), timeout=IDLE_SECONDS)


@cache
def _context() -> ssl.SSLContext:
    """Checks the certificate and the host name.

    ssl.create_default_context() does too, but it can also write the connection's keys
    to a file that an environment variable names.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_default_certs()
    return context


def _cut(sock: ssl.SSLSocket, late: threading.Event) -> None:
    """End a request that takes too long, whatever it is waiting for."""
    late.set()
    with suppress(OSError):  # it may have just ended by itself
        # Not sock.shutdown(), which would also switch the encryption off, so that the
        # rest of the reply could be read as if it were plain text.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
