"""The only code that sends anything to Google, over HTTPS.

It can send three kinds of GET request to Gmail, and ask Google's sign-in service for a
token or to revoke one. `_check` refuses everything else, so nothing in the app can
change a mailbox. Errors are fixed text: they never hold a token, an address or any of
an email.
"""

import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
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

# Only looking up the address of a host has no limit here, but the system's own.
CONNECT_SECONDS = 30  # for all addresses of the host together
IDLE_SECONDS = 30  # without a single byte
TIMEOUT_SECONDS = 60  # for a whole request, with connecting
MAX_REPLY_BYTES = 2_000_000  # for a list, as one entry can hold many messages
MAX_SMALL_REPLY_BYTES = 100_000  # for a token, one message's labels or an error


class Problem(StrEnum):
    """Every text that a GoogleError can have."""

    # Signing in
    NO_CLIENT_FILE = (
        "client_secret.json is missing. The README says how to create it and where to "
        "save it"
    )
    CLIENT_FILE = (
        "client_secret.json can't be used. Create a new client of the type "
        '"Desktop app", and save the file that Google offers right then'
    )
    CLIENT_REFUSED = (
        "Google doesn't accept client_secret.json. The client may have been deleted. "
        "Create a new one, and save the file that Google offers right then"
    )
    NO_BROWSER = "the browser can't be opened"
    NO_LISTENER = "the sign-in can't listen for the browser's answer"
    TOO_LATE = "the sign-in in the browser wasn't finished in time. Try again"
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
        "the sign-in files were deleted, but the access may still be valid. Remove it "
        "at https://myaccount.google.com/connections"
    )
    # Requests
    UNREACHABLE = "Google can't be reached, or took too long"
    CERTIFICATE = (
        "the connection to Google isn't safe: its certificate can't be verified"
    )
    NO_CERTIFICATES = (
        "the connection to Google can't be checked, because Python finds no "
        "certificates. If Python came from python.org, open its folder in Applications "
        'and run "Install Certificates.command"'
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
        data, problem = None, Problem.UNREADABLE
        try:
            data = json.loads(self.body)
        except (ValueError, RecursionError):
            pass
        except MemoryError:
            problem = Problem.TOO_LONG
        if not isinstance(data, dict):
            raise GoogleError(problem)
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


def post_oauth(
    path: str, form: dict[str, str], seconds: float = TIMEOUT_SECONDS
) -> Reply:
    """Ask Google's sign-in service for something. Secrets go in the body only."""
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    body = urlencode(form).encode()
    return _send(OAUTH, "POST", path, headers, body, MAX_SMALL_REPLY_BYTES, seconds)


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
    end = time.monotonic() + seconds
    context = _context()
    connection = http.client.HTTPSConnection(host, context=context)
    # The socket's own timeout starts again with every byte. This one doesn't.
    deadline, late = None, threading.Event()
    try:
        # The handshake comes after the deadline has started, as it can be slow too.
        connection.sock = context.wrap_socket(
            _dial(host, min(seconds, CONNECT_SECONDS)),
            server_hostname=host,
            do_handshake_on_connect=False,
        )
        left = max(0, end - time.monotonic())
        deadline = threading.Timer(left, _cut, [connection.sock, late])
        deadline.daemon = True
        deadline.start()
        connection.sock.do_handshake()
        connection.request(method, target, body, headers)
        response = connection.getresponse()
        if response.status == 200:
            data = _read(response, max_bytes + 1)
            if len(data) > max_bytes:
                problem = Problem.TOO_LONG
        else:
            data = _read(response, MAX_SMALL_REPLY_BYTES)
        reply = Reply(response.status, data)
    except ssl.SSLCertVerificationError:
        problem = Problem.CERTIFICATE
    except (OSError, ValueError, http.client.HTTPException):
        problem = Problem.UNREACHABLE
    except MemoryError:
        problem = Problem.TOO_LONG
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


def _read(response: http.client.HTTPResponse, most: int) -> bytes:
    """The reply's body, up to about this many bytes.

    response.read(most) can go on without an end, if a reply in chunks gives a negative
    size for one. read1() never gives more than what has just arrived.
    """
    data = bytearray()
    while len(data) < most:
        part = response.read1(min(most - len(data), 65_536))
        if not part:
            break
        data += part
    return bytes(data)


def _dial(host: str, seconds: float) -> socket.socket:
    """Connect to the first address that answers. All of them share the time."""
    end = time.monotonic() + seconds
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for tried, (family, kind, protocol, _, address) in enumerate(addresses):
        left = end - time.monotonic()
        if left <= 0:
            break
        sock = None
        try:
            sock = socket.socket(family, kind, protocol)
            # A part each, so that a dead first address leaves time for the others.
            sock.settimeout(left / (len(addresses) - tried))
            sock.connect(address)
            sock.settimeout(IDLE_SECONDS)
            return sock
        except OSError:
            if sock:
                sock.close()
    raise OSError("no address answered")


@cache
def _context() -> ssl.SSLContext:
    """Checks the certificate and the host name, whatever the environment says.

    With ssl.create_default_context(), environment variables could name other
    certificates to trust, and a file to write the connection's keys to. This uses only
    the places that were built into Python's OpenSSL.
    """
    places = ssl.get_default_verify_paths()
    file, folder = places.openssl_cafile, places.openssl_capath
    file = file if os.path.isfile(file) else None
    folder = folder if os.path.isdir(folder) else None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    loaded = False
    if file or folder:
        with suppress(OSError):  # which includes what OpenSSL can't read
            context.load_verify_locations(file, folder)
            loaded = True
    if not loaded:
        raise GoogleError(Problem.NO_CERTIFICATES)
    return context


def _cut(sock: ssl.SSLSocket, late: threading.Event) -> None:
    """End a request that takes too long, whatever it is waiting for."""
    late.set()
    with suppress(OSError):  # it may have just ended by itself
        # Not sock.shutdown(), which would also switch the encryption off, so that the
        # rest of the reply could be read as if it were plain text.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
