"""Reads a Gmail inbox. Nothing here can change it.

Every method raises GoogleError, whose text is fixed. Email content is only ever in
`Message.raw`, which isn't part of its repr.
"""

import binascii
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import NamedTuple

from inbox_guard.google_http import (
    MAX_REPLY_BYTES,
    TIMEOUT_SECONDS,
    GoogleError,
    Problem,
    Reply,
    get_gmail,
)
from inbox_guard.google_sign_in import AccessToken, access_token

INBOX = "INBOX"
PAGE_SIZE = 500  # the most that Gmail allows
# How far a listing by time reaches back before the last one, as this computer's clock
# may be a little wrong.
OVERLAP_SECONDS = 3600
MAX_PAGES = 1000

# Google documents up to 70 MB for a received email, counted as it is sent. Base64 makes
# that a third longer.
MAX_MESSAGE_REPLY_BYTES = 100_000_000
MESSAGE_SECONDS = 300

# Before each new try. The limits are per minute, so together they last longer than one.
WAITS_SECONDS = (2, 10, 60)
REFRESH_EARLY_SECONDS = 60

_MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# A history id, or nothing if there was none to take, and a time in epoch seconds.
_CURSOR = re.compile(r"([0-9]{0,20})-([0-9]{1,12})")
_HISTORY_ID = re.compile(r"[0-9]{1,20}")
_PAGE_TOKEN = re.compile(r"[\x21-\x7e]{1,2048}")


@dataclass(frozen=True)
class Message:
    id: str
    raw: bytes = field(repr=False)  # exactly as Gmail gives it
    labels: frozenset[str]  # label ids, such as INBOX, not names
    history_id: str


class Listing(NamedTuple):
    ids: list[str]
    cursor: str  # where the next listing goes on. Only this module knows its meaning


class MessageGone(GoogleError):
    """The message has been deleted. Its problem is always NOT_FOUND."""


class Gmail:
    """The signed-in mailbox. Use one from a single thread."""

    def __init__(self):
        self._token: AccessToken | None = None

    def inbox_ids(self, cursor: str | None) -> Listing:
        """The messages that were delivered to the inbox since an earlier listing.

        Without a cursor there are none: mail that is already there doesn't count.
        Neither does mail that the user moves into the inbox, unless Gmail has forgotten
        the history since the cursor. Then it goes by the time of arrival. A message can
        be listed again, and it may have left the inbox since.
        """
        now = int(time.time())
        if cursor is None:
            return Listing([], f"{self._recent_history_id()}-{now}")
        known = isinstance(cursor, str) and _CURSOR.fullmatch(cursor)
        if not known:
            raise GoogleError(Problem.BAD_ID)
        history_id, after = known[1], int(known[2])
        # It never goes back to before the first start.
        next_after = max(after, now - OVERLAP_SECONDS)
        if history_id:
            try:
                ids, history_id = self._added_since(history_id)
                return Listing(ids, f"{history_id}-{next_after}")
            except GoogleError as error:
                if error.problem is not Problem.NOT_FOUND:
                    raise
        # The new history id comes first. Mail that arrives in between is then listed
        # twice, and the other way round it would be missed.
        history_id = self._recent_history_id()
        return Listing(self._arrived_after(after), f"{history_id}-{next_after}")

    def message(self, message_id: str) -> Message:
        """One message. Raises MessageGone if it was deleted."""
        data = self._message(message_id, "raw", MAX_MESSAGE_REPLY_BYTES)
        return Message(message_id, _decode(data), _labels(data), _history_id(data))

    def read(self, message_id: str) -> bytes:
        """The exact bytes of one message. Raises MessageGone if it was deleted."""
        return self.message(message_id).raw

    def labels(self, message_id: str) -> frozenset[str]:
        """The ids of its labels now. Raises MessageGone if it was deleted."""
        return _labels(self._message(message_id, "minimal"))

    def _added_since(self, history_id: str) -> tuple[list[str], str]:
        """The new messages, and the history id for the next time."""
        query = {
            "startHistoryId": history_id,
            "historyTypes": "messageAdded",
            "labelId": INBOX,
            "maxResults": PAGE_SIZE,
        }
        added, newest = {}, None
        for page in self._pages("history", query):
            for record in _items(page, "history"):
                for item in _items(record, "messagesAdded"):
                    message = item.get("message")
                    added[_message_id(message)] = message
            # The first page's, as mail can arrive while the others are read.
            newest = newest or _history_id(page)
        return [i for i, message in added.items() if self._in_inbox(message)], newest

    def _in_inbox(self, message: dict) -> bool:
        """Google says that its history may leave the labels out. Then this asks."""
        if "labelIds" in message:
            return INBOX in _labels(message)
        try:
            return INBOX in self.labels(message["id"])
        except MessageGone:
            return False

    def _arrived_after(self, seconds: int) -> list[str]:
        query = {"labelIds": INBOX, "q": f"after:{seconds}", "maxResults": PAGE_SIZE}
        pages = self._pages("messages", query)
        ids = [_message_id(item) for page in pages for item in _items(page, "messages")]
        return list(dict.fromkeys(ids))

    def _recent_history_id(self) -> str:
        """A history id from before now, or "" if there is no message to take it from.

        The mailbox's own one needs a wider permission, so this is the newest message's.
        """
        page = self._get("messages", {"maxResults": 5, "includeSpamTrash": "true"})
        for item in _items(page, "messages"):
            with suppress(MessageGone):  # just now, so the next one has to do
                return _history_id(self._message(_message_id(item), "minimal"))
        return ""

    def _message(
        self, message_id: str, form: str, max_bytes: int = MAX_REPLY_BYTES
    ) -> dict:
        _check_id(_MESSAGE_ID, message_id)
        path = f"messages/{message_id}"
        data = None
        try:
            data = self._get(path, {"format": form}, max_bytes, MESSAGE_SECONDS)
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:
                raise
        if data is None:
            raise MessageGone(Problem.NOT_FOUND)
        if data.get("id") != message_id:
            raise GoogleError(Problem.UNREADABLE)
        return data

    def _pages(self, path: str, query: dict):
        seen = set()
        for _ in range(MAX_PAGES):
            page = self._get(path, query)
            yield page
            token = page.get("nextPageToken")
            if token is None:
                return
            known = isinstance(token, str) and _PAGE_TOKEN.fullmatch(token)
            if not known or token in seen:
                raise GoogleError(Problem.UNREADABLE)
            seen.add(token)
            query = query | {"pageToken": token}
        raise GoogleError(Problem.TOO_LONG)

    def _get(
        self,
        path: str,
        query: dict,
        max_bytes: int = MAX_REPLY_BYTES,
        seconds: float = TIMEOUT_SECONDS,
    ) -> dict:
        waits = iter(WAITS_SECONDS)
        renewed = False
        while True:
            if not self._token or (
                time.time() > self._token.expires_at - REFRESH_EARLY_SECONDS
            ):
                self._token = access_token()
            reply = get_gmail(path, query, self._token.value, max_bytes, seconds)
            if reply.status == 200:
                return reply.json()
            problem = _problem(reply)
            if problem is Problem.REVOKED:
                self._token = None
                if not renewed:  # only the access token may have ended
                    renewed = True
                    continue
            wait = None
            if problem in (Problem.BUSY, Problem.SERVER):
                wait = next(waits, None)
            if wait is None:
                raise GoogleError(problem)
            time.sleep(wait)


def _problem(reply: Reply) -> Problem:
    if reply.status == 401:
        return Problem.REVOKED
    if reply.status == 404:
        return Problem.NOT_FOUND
    if reply.status == 429:
        return Problem.BUSY
    if reply.status >= 500:
        return Problem.SERVER
    reasons = reply.reasons() if reply.status == 403 else set()
    for words, problem in (
        ({"accessNotConfigured", "SERVICE_DISABLED"}, Problem.API_OFF),
        (
            {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"},
            Problem.LACKS_ACCESS,
        ),
        ({"domainPolicy"}, Problem.ADMIN),
        ({"dailyLimitExceeded"}, Problem.QUOTA),
        (
            {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"},
            Problem.BUSY,
        ),
    ):
        if reasons & words:
            return problem
    return Problem.REFUSED


# Reading replies. Anything that isn't as Google documents it is refused.


def _check_id(pattern: re.Pattern, value: object) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise GoogleError(Problem.BAD_ID)


def _items(data: dict, name: str) -> list[dict]:
    """A list of objects. Google leaves an empty one out."""
    items = data.get(name, [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise GoogleError(Problem.UNREADABLE)
    return items


def _message_id(item: object) -> str:
    value = item.get("id") if isinstance(item, dict) else None
    if not isinstance(value, str) or not _MESSAGE_ID.fullmatch(value):
        raise GoogleError(Problem.UNREADABLE)
    return value


def _history_id(data: dict) -> str:
    value = data.get("historyId")
    if not isinstance(value, str) or not _HISTORY_ID.fullmatch(value):
        raise GoogleError(Problem.UNREADABLE)
    return value


def _labels(data: dict) -> frozenset[str]:
    labels = data.get("labelIds", [])
    if not isinstance(labels, list) or not all(isinstance(i, str) for i in labels):
        raise GoogleError(Problem.UNREADABLE)
    return frozenset(labels)


def _decode(data: dict) -> bytes:
    """The bytes in `raw`, which is base64url, with or without the "=" at the end."""
    text, raw = data.get("raw"), None
    # A message is never empty. "+" and "/" belong to the other kind of base64.
    if isinstance(text, str) and text and not re.search(r"[+/]", text):
        text = text.rstrip("=")
        text += "=" * (-len(text) % 4)
        try:
            standard = text.encode("ascii").translate(bytes.maketrans(b"-_", b"+/"))
            raw = binascii.a2b_base64(standard, strict_mode=True)
        except ValueError:
            raw = None
    if not raw:
        raise GoogleError(Problem.UNREADABLE)
    return raw
