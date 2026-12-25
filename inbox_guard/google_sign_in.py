"""Signs in to Google with the browser, and keeps what that gives in two private files.

The app can only ask for permission to read email. A sign-in that allows anything more
is refused, so Google itself stops every change to the mailbox. Nothing here prints or
logs. Errors are fixed text, and no repr holds a token.
"""

import base64
import hashlib
import json
import os
import queue
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from inbox_guard.google_http import (
    TIMEOUT_SECONDS,
    TOKEN,
    GoogleError,
    Problem,
    Reply,
    post_oauth,
)

FOLDER = Path.home() / "Library/Application Support/inbox-guard"
CLIENT_FILE = "client_secret.json"
TOKEN_FILE = "token.json"
NEW_TOKEN_FILE = "token.json.new"  # only while it is being written
MAX_FILE_BYTES = 100_000

SIGN_IN_PAGE = "https://accounts.google.com/o/oauth2/v2/auth"
SIGN_IN_SECONDS = 300
# For connections from the browser. Any program or website can open some.
CONNECTION_SECONDS = 10
MAX_CONNECTIONS = 20

_CLIENT_ID = re.compile(r"[A-Za-z0-9._-]{1,200}\.apps\.googleusercontent\.com")
_CODE = re.compile(r"[\x21-\x7e]{1,4096}")


class Scope(StrEnum):
    """The only permissions that the app can ask for. Neither can change anything."""

    MESSAGES = "https://www.googleapis.com/auth/gmail.messages.readonly"
    WITH_SETTINGS = "https://www.googleapis.com/auth/gmail.readonly"


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    expires_at: float  # as time.time(), which goes on while the computer sleeps


def sign_in(scope: Scope = Scope.MESSAGES) -> None:
    """Let the user grant access in the browser, and save it. Raises GoogleError."""
    scope = Scope(scope)  # raises ValueError for any other
    client = _client()
    verifier = secrets.token_urlsafe(64)
    code, redirect = _ask_in_browser(client["client_id"], scope, verifier)
    form = client | {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect,
    }
    data = {}
    try:
        reply = post_oauth("/token", form)
        if reply.status != 200:
            raise GoogleError(_token_problem(reply, Problem.SIGN_IN_FAILED))
        data = reply.json()
        _check_granted(data, scope)
        _access_token(data)
        refresh = data.get("refresh_token")
        if not _is_token(refresh):
            raise GoogleError(Problem.UNREADABLE)
        _save_token({"scope": scope.value, "refresh_token": refresh})
    except BaseException:  # also Ctrl+C
        _discard(data)
        raise


def _discard(data: dict) -> None:
    """Revoke a new token that won't be used, unless that could do harm.

    Revoking may end every sign-in of this app and account at Google, also the one that
    is saved and works. So then it is only done for a token that allows more than
    reading, or doesn't say what it allows.
    """
    tokens = [data.get(name) for name in ("refresh_token", "access_token")]
    unused = next(filter(_is_token, tokens), None)
    if unused is None:
        return
    granted = data.get("scope")
    scopes = set(granted.split()) if isinstance(granted, str) else set()
    if scopes and scopes <= set(Scope):  # it can only read
        try:
            works = _saved_token() is not None
        except GoogleError as error:
            works = error.problem is not Problem.TOKEN_FILE  # that means damaged
        if works:
            return
    _revoke(unused)


def access_token(seconds: float = TIMEOUT_SECONDS) -> AccessToken:
    """A new access token. It is kept in memory only. Raises GoogleError.

    This reads the files every time, so a running app notices a new sign-in.
    """
    saved = _saved_token()
    if saved is None:
        raise GoogleError(Problem.NOT_SIGNED_IN)
    scope, refresh = saved
    form = _client() | {"grant_type": "refresh_token", "refresh_token": refresh}
    reply = post_oauth("/token", form, seconds)
    if reply.status != 200:
        raise GoogleError(_token_problem(reply, Problem.REVOKED))
    data = reply.json()
    if "scope" in data:  # without it, the scope is unchanged (RFC 6749, section 5.1)
        _check_granted(data, scope)
    return _access_token(data)


def sign_out() -> bool:
    """Revoke the access at Google and delete the token. False if there was none.

    Both files are deleted, even if one can't be read. If not every token was revoked,
    this raises GoogleError afterwards, with what the user can do about it.
    """
    problem = None
    try:
        _secure_folder()
    except FileNotFoundError:
        return False
    except OSError:
        problem = Problem.FILE
    if problem:
        raise GoogleError(problem)
    tokens, unread = set(), False
    for name in (TOKEN_FILE, NEW_TOKEN_FILE):  # the second one is left from a crash
        try:
            if saved := _saved_token(name):
                tokens.add(saved[1])
        except GoogleError:  # damaged, a link or not readable
            unread = True
    revoked = [_revoke(token) for token in tokens]
    _delete_token()
    if unread or not all(revoked):
        raise GoogleError(Problem.NOT_REVOKED)
    return bool(tokens)


# Google's replies


def _is_token(value: object) -> bool:
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def _check_granted(data: dict, scope: Scope) -> None:
    granted = data.get("scope")
    if not isinstance(granted, str) or set(granted.split()) != {scope.value}:
        raise GoogleError(Problem.WRONG_SCOPE)


def _access_token(data: dict) -> AccessToken:
    value, kind, seconds = (
        data.get(name) for name in ("access_token", "token_type", "expires_in")
    )
    if (
        not _is_token(value)
        or not isinstance(kind, str)
        or kind.lower() != "bearer"
        or type(seconds) is not int
        or not 0 < seconds <= 86_400
    ):
        raise GoogleError(Problem.UNREADABLE)
    return AccessToken(value, time.time() + seconds)


def _token_problem(reply: Reply, not_valid: Problem) -> Problem:
    """What a refused request for a token means. `not_valid` is for a refused grant."""
    reasons = reply.reasons()
    if reply.status >= 500:
        return Problem.SERVER
    if reply.status == 429:
        return Problem.BUSY
    if reasons & {"invalid_client", "deleted_client", "unauthorized_client"}:
        return Problem.CLIENT_REFUSED
    if "admin_policy_enforced" in reasons:
        return Problem.ADMIN
    if "invalid_grant" in reasons:
        return not_valid
    return Problem.REFUSED


def _revoke(token: str) -> bool:
    """Whether the token is certainly no longer valid."""
    try:
        reply = post_oauth("/revoke", {"token": token})
    except GoogleError:
        return False
    # Google says "invalid_token" for one that has expired or was revoked before.
    return reply.status == 200 or "invalid_token" in reply.reasons()


# The browser


def _ask_in_browser(client_id: str, scope: Scope, verifier: str) -> tuple[str, str]:
    """The code from Google, and the address it was sent to."""
    state = secrets.token_urlsafe(32)
    try:
        server = _Listener(state)
    except OSError:
        server = None
    if server is None:
        raise GoogleError(Problem.NO_LISTENER)
    started = False
    try:
        redirect = f"http://127.0.0.1:{server.server_port}"
        run = threading.Thread(target=server.serve_forever, args=[0.1], daemon=True)
        with suppress(RuntimeError):  # there is no room for another thread
            run.start()
            started = True
        if not started:
            raise GoogleError(Problem.NO_LISTENER)
        challenge = hashlib.sha256(verifier.encode()).digest()
        query = {
            "client_id": client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": scope.value,
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(challenge).decode().rstrip("="),
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        if not _open_browser(f"{SIGN_IN_PAGE}?{urlencode(query)}"):
            raise GoogleError(Problem.NO_BROWSER)
        answer = None
        with suppress(queue.Empty):
            answer = server.answers.get(timeout=SIGN_IN_SECONDS)
    finally:
        if started:  # otherwise this would wait for ever
            server.shutdown()
        server.server_close()
    if answer is None:
        raise GoogleError(Problem.TOO_LATE)
    if isinstance(answer, Problem):
        raise GoogleError(answer)
    return answer, redirect


def _open_browser(url: str) -> bool:
    try:
        if sys.platform != "darwin":
            return webbrowser.open(url)
        # The default browser. Python's own way would start the program that the
        # BROWSER variable names, with the address where other programs can see it.
        done = subprocess.run(
            ["/usr/bin/osascript"],
            input=f'open location "{url}"'.encode(),  # urlencode() leaves no quote
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError, webbrowser.Error):
        return False


class _Listener(ThreadingHTTPServer):
    """Waits for the browser to come back from Google, on this computer only.

    It takes one answer. Anything without the right state isn't from this sign-in, for
    example a request from another website. It is refused, and the wait goes on. So does
    a connection without a request, which browsers open in advance.

    Known limit: a program that keeps opening connections very fast can push out a slow
    one from the browser. Then the sign-in fails, but nothing leaks.
    """

    daemon_threads = True
    # No other program may listen on the same port.
    allow_reuse_address = False
    allow_reuse_port = False

    def __init__(self, state: str):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.state = state
        self.answers: queue.Queue[str | Problem] = queue.Queue(1)
        self._lock = threading.Lock()
        self._answered = False
        self._open: dict[socket.socket, float] = {}  # and when each one started

    def is_first(self) -> bool:
        with self._lock:
            first, self._answered = not self._answered, True
        return first

    def process_request(self, request, address):
        with self._lock:
            self._open[request] = time.monotonic()
            # The oldest have to go, as the browser's is a new one.
            too_many = list(self._open)[:-MAX_CONNECTIONS]
        self._end(too_many)
        super().process_request(request, address)

    def service_actions(self):  # the server calls this all the time
        latest = time.monotonic() - self.RequestHandlerClass.timeout
        with self._lock:
            late = [sock for sock, start in self._open.items() if start < latest]
        self._end(late)

    def shutdown_request(self, request):
        with self._lock:
            self._open.pop(request, None)
        super().shutdown_request(request)

    def _end(self, connections: list[socket.socket]) -> None:
        """Their own threads then notice it, and close them."""
        for sock in connections:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def handle_error(self, *_):  # the original prints a traceback
        pass


DONE = "Your browser is done. Go back to the terminal to see if the sign-in worked."
NOT_PART = "This isn't part of the sign-in."


class _Handler(BaseHTTPRequestHandler):
    server: _Listener
    timeout = CONNECTION_SECONDS  # for each wait, and in the server for all together

    def do_GET(self):
        answer = self._answer()
        if answer is None or not self.server.is_first():
            self._page(400, NOT_PART)
            return
        try:
            self._page(200, DONE)
        finally:
            self.server.answers.put_nowait(answer)

    def _answer(self) -> str | Problem | None:
        """The code or what went wrong, or None if this isn't Google's answer."""
        if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
            return None
        try:
            url = urlsplit(self.path)
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=20)
        except ValueError:
            return None
        state, code, error = (query.get(n, []) for n in ("state", "code", "error"))
        if (
            url.path != "/"
            or len(state) != 1
            or not secrets.compare_digest(state[0].encode(), self.server.state.encode())
        ):
            return None
        if len(code) == 1 and not error and _CODE.fullmatch(code[0]):
            return code[0]
        return {
            "access_denied": Problem.DENIED,
            "invalid_scope": Problem.SCOPE_REFUSED,
            "admin_policy_enforced": Problem.ADMIN,
        }.get(error[0] if len(error) == 1 else "", Problem.SIGN_IN_FAILED)

    def _page(self, status: int, text: str) -> None:
        body = (
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            f"<title>Inbox guard</title><p>{text}</p></html>"
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, *_, **__):  # the original repeats parts of the request
        self.request_version = "HTTP/1.1"
        self._page(400, NOT_PART)

    def version_string(self) -> str:
        return "inbox-guard"

    def log_message(self, *_):  # the original prints the address, with the code
        pass


# The files


def _client() -> dict[str, str]:
    """The app's id at Google, and its secret. The file's addresses aren't used."""
    data = _read(CLIENT_FILE, Problem.CLIENT_FILE)
    if data is None:
        raise GoogleError(Problem.NO_CLIENT_FILE)
    installed = data.get("installed")  # what Google calls a desktop app
    if not isinstance(installed, dict):
        raise GoogleError(Problem.CLIENT_FILE)
    client_id, secret = installed.get("client_id"), installed.get("client_secret")
    if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id):
        raise GoogleError(Problem.CLIENT_FILE)
    if secret is None:  # Google calls it optional
        return {"client_id": client_id}
    if not _is_token(secret):
        raise GoogleError(Problem.CLIENT_FILE)
    return {"client_id": client_id, "client_secret": secret}


def _saved_token(name: str = TOKEN_FILE) -> tuple[Scope, str] | None:
    data = _read(name, Problem.TOKEN_FILE)
    if data is None:
        return None
    scope, refresh = data.get("scope"), data.get("refresh_token")
    if scope not in list(Scope) or not _is_token(refresh):
        raise GoogleError(Problem.TOKEN_FILE)
    return Scope(scope), refresh


def _secure_folder() -> None:
    """Make the folder private. Raises FileNotFoundError if there is none."""
    info = os.lstat(FOLDER)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise GoogleError(Problem.UNSAFE_FILE)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(FOLDER, 0o700)


def _read(name: str, damaged: Problem) -> dict | None:
    """A file's JSON object, or None if there is no file. Makes the file private."""
    problem = data = None
    try:
        _secure_folder()
        # A link isn't followed, and a pipe can't make this wait.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with open(os.open(FOLDER / name, flags), "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise GoogleError(Problem.UNSAFE_FILE)
            if stat.S_IMODE(info.st_mode) & 0o077:  # a browser saves files like this
                os.fchmod(file.fileno(), 0o600)
            content = file.read(MAX_FILE_BYTES + 1)
        if len(content) <= MAX_FILE_BYTES:
            data = json.loads(content)
    except FileNotFoundError:
        return None
    except OSError:
        # Not Path.is_symlink(), which can raise an error with the path in it.
        link = os.path.islink(FOLDER / name)
        problem = Problem.UNSAFE_FILE if link else Problem.FILE
    except (ValueError, RecursionError):
        problem = damaged
    if not problem and not isinstance(data, dict):
        problem = damaged
    if problem:
        raise GoogleError(problem)
    return data


def _save_token(data: dict[str, str]) -> None:
    """Write the token in one step, so that there is never half a file."""
    failed = False
    new = FOLDER / NEW_TOKEN_FILE
    try:
        FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
        _secure_folder()
        new.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open(os.open(new, flags, 0o600), "wb") as file:
            os.fchmod(file.fileno(), 0o600)  # the umask may have taken more away
            file.write(json.dumps(data).encode())
            file.flush()
            os.fsync(file.fileno())
        os.replace(new, FOLDER / TOKEN_FILE)
    except BaseException as error:  # also Ctrl+C
        with suppress(OSError):
            new.unlink(missing_ok=True)
        if not isinstance(error, OSError):
            raise
        failed = True
    if failed:
        raise GoogleError(Problem.FILE)


def _delete_token() -> None:
    failed = False
    for name in (TOKEN_FILE, NEW_TOKEN_FILE):
        try:
            (FOLDER / name).unlink(missing_ok=True)
        except OSError:
            failed = True
    if failed:
        raise GoogleError(Problem.FILE)
