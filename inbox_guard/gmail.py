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
    MAX_SMALL_REPLY_BYTES,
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

# For everything that one call does, with its waits and new tries. The guard runs every
# few minutes, so a call that takes longer had better fail and be made again.
LISTING_SECONDS = 120  # and for the labels of one message
MESSAGE_SECONDS = 180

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
    # Whether this goes by the time of arrival, as Gmail didn't have the history. Then
    # it can hold mail that the user moved into the inbox, so none of it may be moved.
    by_time: bool


class MessageGone(GoogleError):
    """The message has been deleted. Its problem is always NOT_FOUND."""


class Gmail:
    """The signed-in mailbox. Use one from a single thread."""

    def __init__(self):
        self._token: AccessToken | None = None

    def inbox_ids(self, cursor: str | None) -> Listing:
        """The messages that were delivered to the inbox since an earlier listing.

        Without a cursor there are none: mail that is already there doesn't count.
        Neither does mail that somebody moved into the inbox, for example out of spam.
        Only a listing by time can't tell, and it says so in `by_time`. A message can be
        listed again, and it may have left the inbox since.

        The caller has to save the cursor only together with the ids, never decide twice
        on an id, and drop the cursor if another account signs in. It also has to limit
        how often it tries one message: a very large one on a slow line fails each time.
        """
        end = time.monotonic() + LISTING_SECONDS
        now = int(time.time())
        if cursor is None:
            return Listing([], _cursor(self._recent_history_id(end), now), False)
        known = isinstance(cursor, str) and _CURSOR.fullmatch(cursor)
        if not known:
            raise GoogleError(Problem.BAD_ID)
        history_id, after = known[1], int(known[2])
        if after > now:  # the clock was wrong, then or now
            after = now - OVERLAP_SECONDS
        # Otherwise it never goes back to before the first start.
        next_after = max(after, now - OVERLAP_SECONDS)
        if history_id:
            try:
                ids, history_id = self._delivered_since(history_id, end)
                return Listing(ids, _cursor(history_id, next_after), False)
            except GoogleError as error:
                # A history that is too long would be so again every time.
                if error.problem not in (Problem.NOT_FOUND, Problem.TOO_LONG):
                    raise
        # The new history id comes first. Mail that arrives in between is then listed
        # twice, and the other way round it would be missed.
        history_id = self._recent_history_id(end)
        ids = self._arrived_after(after, end)
        return Listing(ids, _cursor(history_id, next_after), True)

    def message(self, message_id: str) -> Message:
        """One message. Raises MessageGone if it was deleted."""
        end = time.monotonic() + MESSAGE_SECONDS
        data = self._message(message_id, "raw", end, MAX_MESSAGE_REPLY_BYTES)
        return Message(message_id, _decode(data), _labels(data), _history_id(data))

    def read(self, message_id: str) -> bytes:
        """The exact bytes of one message. Raises MessageGone if it was deleted."""
        return self.message(message_id).raw

    def labels(self, message_id: str) -> frozenset[str]:
        """The ids of its labels now. Raises MessageGone if it was deleted."""
        end = time.monotonic() + LISTING_SECONDS
        return _labels(self._message(message_id, "minimal", end))

    def _delivered_since(self, history_id: str, end: float) -> tuple[list[str], str]:
        """The new messages, and the history id for the next time."""
        query = {
            "startHistoryId": history_id,
            "historyTypes": ["messageAdded", "labelAdded"],
            "labelId": INBOX,
            "maxResults": PAGE_SIZE,
        }
        added, moved, newest = {}, set(), None
        for page in self._pages("history", query, end):
            for record in _items(page, "history"):
                for item in _items(record, "messagesAdded"):
                    message = item.get("message")
                    message_id = _message_id(message)
                    # Google says that the labels may be left out here. The request asks
                    # only for mail in the inbox, so then that has to do.
                    if "labelIds" not in message or INBOX in _labels(message):
                        added[message_id] = None
                for item in _items(record, "labelsAdded"):
                    message_id = _message_id(item.get("message"))
                    # These are the labels that were added. If they are missing, it may
                    # have been INBOX, and then the email has to stay there.
                    if "labelIds" not in item or INBOX in _labels(item):
                        moved.add(message_id)
            # The first page's, as mail can arrive while the others are read.
            newest = newest or _history_id(page)
        # The labels above can be today's, so mail that was delivered to spam and then
        # moved looks as if it was delivered to the inbox.
        return [i for i in added if i not in moved], newest

    def _arrived_after(self, seconds: int, end: float) -> list[str]:
        query = {"labelIds": INBOX, "maxResults": PAGE_SIZE}
        if seconds:
            query["q"] = f"after:{seconds}"
        pages = self._pages("messages", query, end)
        ids = [_message_id(item) for page in pages for item in _items(page, "messages")]
        return list(dict.fromkeys(ids))

    def _recent_history_id(self, end: float) -> str | None:
        """A history id that is older than all mail from now on.

        It is None if the mailbox is empty, and "" if there is none that is surely old
        enough. The mailbox's own one needs a wider permission, so this is the newest
        message's. If another message arrives meanwhile, this one's can already be too
        new, and so is the other one's.
        """
        newest = self._newest(end)
        if newest is None:
            return None
        with suppress(MessageGone):
            history_id = _history_id(self._message(newest, "minimal", end))
            if self._newest(end) == newest:
                return history_id
        return ""

    def _newest(self, end: float) -> str | None:
        query = {"maxResults": 1, "includeSpamTrash": "true"}
        items = _items(self._get("messages", query, end), "messages")
        return _message_id(items[0]) if items else None

    def _message(
        self,
        message_id: str,
        form: str,
        end: float,
        max_bytes: int = MAX_SMALL_REPLY_BYTES,
    ) -> dict:
        _check_id(_MESSAGE_ID, message_id)
        path = f"messages/{message_id}"
        data = None
        try:
            data = self._get(path, {"format": form}, end, max_bytes)
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:
                raise
        if data is None:
            raise MessageGone(Problem.NOT_FOUND)
        if data.get("id") != message_id:
            raise GoogleError(Problem.UNREADABLE)
        return data

    def _pages(self, path: str, query: dict, end: float):
        seen = set()
        for _ in range(MAX_PAGES):
            page = self._get(path, query, end)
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
        self, path: str, query: dict, end: float, max_bytes: int = MAX_REPLY_BYTES
    ) -> dict:
        """One reply. `end` is when the whole call has to be done, as time.monotonic().

        Only a reply that may be large can take all of the time that is left.
        """
        longest = MESSAGE_SECONDS if max_bytes > MAX_REPLY_BYTES else TIMEOUT_SECONDS
        waits = iter(WAITS_SECONDS)
        renewed = False
        while True:
            if not self._token or (
                time.time() > self._token.expires_at - REFRESH_EARLY_SECONDS
            ):
                self._token = access_token(_left(end, TIMEOUT_SECONDS))
            seconds = _left(end, longest)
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
            if wait is None or time.monotonic() + wait >= end:
                raise GoogleError(problem)
            time.sleep(wait)


def _cursor(history_id: str | None, after: int) -> str:
    """All mail in a mailbox that was empty is new, so then the time doesn't matter.

    That helps if this computer's clock is ahead of Google's.
    """
    return f"{history_id or ''}-{0 if history_id is None else after}"


def _left(end: float, longest: float) -> float:
    """The time limit for the next request."""
    left = end - time.monotonic()
    if left <= 0:
        raise GoogleError(Problem.UNREACHABLE)
    return min(left, longest)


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
    text, raw, problem = data.get("raw"), None, Problem.UNREADABLE
    # A message is never empty. "+" and "/" belong to the other kind of base64.
    if isinstance(text, str) and text and not re.search(r"[+/]", text):
        try:
            text = text.rstrip("=")
            text += "=" * (-len(text) % 4)
            standard = text.encode("ascii").translate(bytes.maketrans(b"-_", b"+/"))
            raw = binascii.a2b_base64(standard, strict_mode=True)
        except ValueError:
            raw = None
        except MemoryError:
            problem = Problem.TOO_LONG
    if not raw:
        raise GoogleError(problem)
    return raw
