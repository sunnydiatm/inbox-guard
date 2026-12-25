"""Checks the Gmail client's rule for new mail on the mailbox's own history.

The client leaves out a message if INBOX was added to it, as that should mean that the
user moved it there. If Gmail notes that for ordinary deliveries too, or leaves some of
them out, the app would miss new mail without an error. The report has only the labels
below and whole numbers.

This lets the client itself list the new mail, and then reads the whole history. Each
message that came to the inbox has to be on the client's list, unless the history shows
a reason. The whole history comes second, so that it has everything that the client saw.
What arrived after the client's reading is left out.

How a move by the user is told from an ordinary delivery: the history also shows what
was taken away. A rescue takes away SPAM or TRASH. Undoing an archive adds INBOX after
it was taken away. What remains is unexplained: a few can still be moves, such as out of
the archive or by a snooze, so a few give no answer. Many, or some in the same record as
the delivery, mean that Gmail writes them itself.
"""

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from inbox_guard.gmail import Gmail, _left
from inbox_guard.google_http import TIMEOUT_SECONDS, GoogleError, Problem
from inbox_guard.google_sign_in import access_token
from inbox_guard.sender_check import ask_gmail, items_in, recent_ids

INBOX = "INBOX"
MAX_PAGES = 20  # of 500 records
MAX_SECONDS = 300  # for everything together
STARTS = 5  # messages whose history id is tried, as Gmail forgets old history

ENOUGH = 10  # deliveries needed for any answer
SAME_RECORD = 3  # missed ones with INBOX put on in the delivery's record settle it


class History(StrEnum):
    TOO_OLD = "starting points that were too old for Gmail (404)"
    RECORDS = "history records read"
    CUT_OFF = "readings that ended early at this script's limit"
    ADDED = "messages added"
    IN_INBOX = "added, with INBOX among the labels"
    NOT_IN_INBOX = "added, with labels but without INBOX"
    NO_LABELS = "added, without any list of labels"
    SAME = "added, and INBOX was put on in the same record"
    LATER = "added, and INBOX was put on in a later record"
    EARLIER = "added, and INBOX was put on in an earlier record"
    EXPLAINED = "of those three: taken out of spam, trash or the archive"
    UNEXPLAINED = "of those three: unexplained"
    MOVED = "messages that weren't added here, but INBOX was put on them"
    UNNAMED = "entries that don't say which label was put on, so it may be INBOX"


class Client(StrEnum):
    """What the client does with each message that came in."""

    LISTED = "listed by the client"
    MISSED = "came to the inbox, but MISSED BY THE CLIENT without a known reason"
    MAYBE = "not listed, and Gmail doesn't say clearly if it came to the inbox"
    EXCUSED = "not listed for a known reason: moved by the user, archived or deleted"
    NO_INBOX = "not listed, and added without INBOX, as when a filter archives mail"
    RESCUED = "LISTED BY THE CLIENT, though it was taken out of spam or trash"
    SENT = "sent by the user, so left out"
    LATE = "arrived after the client's reading, so left out"


class Answer(StrEnum):
    FITS = "The client's rule fits: it lists all new mail that this can judge."
    DROPS = "THE RULE WOULD DROP ORDINARY MAIL: the client misses new mail."
    UNCLEAR = "There is too little to tell, or some are unclear. See the numbers above."


@dataclass
class _Window:
    """What one reading of the history found. The numbers are places of records."""

    counts: Counter[History] = field(default_factory=Counter)
    # Kept out of the repr, as these are message ids.
    added: dict[str, tuple[int, History]] = field(default_factory=dict, repr=False)
    put_in: dict[str, list[int]] = field(default_factory=dict, repr=False)
    taken_out: dict[str, int] = field(default_factory=dict, repr=False)  # of the inbox
    rescued: dict[str, int] = field(default_factory=dict, repr=False)  # spam or trash
    binned: dict[str, int] = field(default_factory=dict, repr=False)  # or deleted
    sent: set[str] = field(default_factory=set, repr=False)
    elsewhere: set[str] = field(default_factory=set, repr=False)  # spam, trash, drafts
    record_ids: dict[int, int] = field(default_factory=dict, repr=False)


class _Recorder(Gmail):
    """The real client, which also keeps what its listing of new mail is made from."""

    def __init__(self):
        super().__init__()
        self.window = _Window()

    def new_mail(self, start: str, end: float) -> tuple[set[str], int]:
        """What the client lists, by its own rule, and the last record it can know."""
        self.window = _Window()
        ids, newest = self._delivered_since(start, end)
        return set(ids), int(newest)

    def _pages(self, path: str, query: dict, end: float):
        for number, page in enumerate(super()._pages(path, query, end), start=1):
            _add_page(self.window, page)
            yield page
            if number == MAX_PAGES and "nextPageToken" in page:
                self.window.counts[History.CUT_OFF] = 1
                return


def check_history(messages: int) -> str:
    """The report, on the history since about the oldest of the newest messages."""
    end = time.monotonic() + MAX_SECONDS
    token = access_token(_left(end, TIMEOUT_SECONDS)).value
    client = _Recorder()
    everything, asked, listed, newest = _Window(), _Window(), set(), 0
    too_old = 0
    for start in _starts(token, messages, end):
        try:
            found = client.new_mail(start, end)
            everything = _read(token, start, end)
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:
                raise
            too_old += 1
            continue
        asked, (listed, newest) = client.window, found
        break
    columns = [_count(window, everything) for window in (everything, asked)]
    for column in columns:
        column[History.TOO_OLD] = too_old
    compared, same_record = _compare(everything, asked, listed, newest)
    moved = columns[0][History.MOVED]
    # A rescue after the end isn't seen, so mail could look unexplained.
    whole = not any(column[History.CUT_OFF] for column in columns)
    return "\n".join(
        [
            "The history of the mailbox. The second column is what Gmail gives if",
            "it is asked for the inbox only, as the client does.",
            "",
            f"{'all':>6} {'asked':>6}",
            *(f"{columns[0][x]:6d} {columns[1][x]:6d}  {x}" for x in History),
            "",
            "What the client does with the messages added. The answer goes by this.",
            "",
            *(f"{compared[x]:6d}  {x}" for x in Client),
            "",
            _answer(compared, same_record, moved) if whole else Answer.UNCLEAR,
        ]
    )


def _starts(token: str, messages: int, end: float) -> list[str]:
    """History ids to start from, the oldest first.

    A message's id is that of its last change, which may be recent. So this asks a few.
    """
    ids = recent_ids(token, messages, end=end)
    last = len(ids) - 1
    places = {last * n // (STARTS - 1) for n in range(STARTS)} if ids else set()
    found = set()
    for place in places:
        try:
            path = f"messages/{ids[place]}"
            data = ask_gmail(path, {"format": "minimal"}, token, end)
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:  # deleted just now
                raise
            continue
        found.add(_number(data.get("historyId")))
    return [str(value) for value in sorted(found)]


def _read(token: str, start: str, end: float) -> _Window:
    """The whole history, with what explains why a message isn't in the inbox."""
    query = {
        "startHistoryId": start,
        "historyTypes": [
            "messageAdded",
            "labelAdded",
            "labelRemoved",
            "messageDeleted",
        ],
        "maxResults": 500,
    }
    window = _Window()
    for _ in range(MAX_PAGES):
        page = ask_gmail("history", query, token, end)
        _add_page(window, page)
        following = page.get("nextPageToken")
        if following is None:
            return window
        if not isinstance(following, str) or following == query.get("pageToken"):
            raise GoogleError(Problem.UNREADABLE)
        query["pageToken"] = following
    window.counts[History.CUT_OFF] = 1
    return window


def _add_page(window: _Window, page: dict) -> None:
    for record in items_in(page, "history"):
        _add_record(window, record)


def _add_record(window: _Window, record: dict) -> None:
    place = window.counts[History.RECORDS]
    window.counts[History.RECORDS] += 1
    if "id" in record:
        window.record_ids[place] = _number(record["id"])
    for item in items_in(record, "messagesAdded"):
        message = item.get("message")
        kind = History.NO_LABELS
        if isinstance(message, dict) and "labelIds" in message:
            labels = _labels(message)
            kind = History.IN_INBOX if INBOX in labels else History.NOT_IN_INBOX
            if "SENT" in labels:
                window.sent.add(_id(item))
            elif INBOX not in labels and labels & {"SPAM", "TRASH", "DRAFT"}:
                window.elsewhere.add(_id(item))
        window.added.setdefault(_id(item), (place, kind))
    for item in items_in(record, "labelsAdded"):
        # These are the labels that were added, not all of the message's. If they are
        # missing, the client takes it for INBOX.
        if "labelIds" not in item:
            window.counts[History.UNNAMED] += 1
        if "labelIds" not in item or INBOX in _labels(item):
            window.put_in.setdefault(_id(item), []).append(place)
        if _labels(item) & {"SPAM", "TRASH"}:
            window.binned.setdefault(_id(item), place)
    for item in items_in(record, "messagesDeleted"):
        window.binned.setdefault(_id(item), place)
    for item in items_in(record, "labelsRemoved"):
        labels = _labels(item)
        if labels & {"SPAM", "TRASH"}:
            window.rescued.setdefault(_id(item), place)
        if INBOX in labels:
            window.taken_out.setdefault(_id(item), place)


def _number(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch("[0-9]{1,20}", value):
        raise GoogleError(Problem.UNREADABLE)
    return int(value)


def _id(item: dict) -> str:
    message = item.get("message")
    value = message.get("id") if isinstance(message, dict) else None
    if not isinstance(value, str):
        raise GoogleError(Problem.UNREADABLE)
    return value


def _labels(data: dict) -> set[str]:
    labels = data.get("labelIds", [])
    if not isinstance(labels, list) or not all(isinstance(i, str) for i in labels):
        raise GoogleError(Problem.UNREADABLE)
    return set(labels)


def _count(window: _Window, everything: _Window) -> Counter[History]:
    """Only `everything` has what was taken away, so it explains both readings."""
    counts = Counter(window.counts)
    counts[History.ADDED] = len(window.added)
    counts[History.MOVED] = len(window.put_in.keys() - window.added.keys())
    for message_id, (place, kind) in window.added.items():
        counts[kind] += 1
        entries = window.put_in.get(message_id)
        if not entries:
            continue
        if place in entries:
            when = History.SAME
        else:
            when = History.LATER if max(entries) > place else History.EARLIER
        counts[when] += 1
        explained = _explained(message_id, everything)
        counts[History.EXPLAINED if explained else History.UNEXPLAINED] += 1
    return counts


def _in_own_record(message_id: str, window: _Window) -> bool:
    """Whether INBOX was put on in the record of the delivery, before a user could."""
    place, _ = window.added.get(message_id, (None, None))
    return place in window.put_in.get(message_id, [])


def _explained(message_id: str, everything: _Window) -> bool:
    """Whether the first INBOX entry is a move by the user."""
    if _in_own_record(message_id, everything):
        return False
    entries = everything.put_in.get(message_id)
    first = min(entries) if entries else None
    out = everything.taken_out.get(message_id)
    # Ordinary mail is archived after it came in, so only this order is an undo.
    if first is not None and out is not None and out < first:
        return True
    rescue = everything.rescued.get(message_id)
    if rescue is None:
        return False
    # An entry from before it left the inbox isn't the rescue.
    left = (out, everything.binned.get(message_id))
    return first is None or not any(x and first < x <= rescue for x in left)


def _compare(
    everything: _Window, asked: _Window, listed: set[str], newest: int
) -> tuple[Counter[Client], int]:
    """What the client does, and how many missed ones have an entry in their record."""
    counts: Counter[Client] = Counter()
    same_record = 0
    for message_id, (place, kind) in (asked.added | everything.added).items():
        gone = message_id in everything.taken_out or message_id in everything.binned
        entry = message_id in everything.put_in or message_id in asked.put_in
        rescue = everything.rescued.get(message_id)
        arrived = everything.record_ids.get(place, 0)
        if message_id in everything.sent | asked.sent:
            what = Client.SENT
        elif message_id in listed:
            # The client couldn't know of a rescue after its reading.
            known = everything.record_ids.get(rescue, 0) <= newest
            rescued = rescue is not None and known
            what = Client.RESCUED if rescued else Client.LISTED
        elif message_id in everything.elsewhere and not entry:
            continue
        elif message_id not in asked.added and arrived > newest:
            what = Client.LATE
        elif entry:
            # The client would have left it out, even if it is gone by now.
            explained = _explained(message_id, everything)
            what = Client.EXCUSED if explained else Client.MISSED
        elif gone:
            what = Client.EXCUSED
        elif kind is History.IN_INBOX:
            what = Client.MISSED
        elif kind is History.NO_LABELS or message_id in asked.added:
            # In the second case Gmail gave it for the inbox, but without that label.
            what = Client.MAYBE
        else:
            what = Client.NO_INBOX
        counts[what] += 1
        if what is Client.MISSED:
            windows = (everything, asked)
            same_record += any(_in_own_record(message_id, w) for w in windows)
    return counts, same_record


def _answer(counts: Counter[Client], same_record: int, moved: int) -> Answer:
    """`moved` is how many messages got INBOX without having been added here."""
    missed = counts[Client.MISSED]
    judged = counts[Client.LISTED] + missed
    if judged < ENOUGH:
        return Answer.UNCLEAR
    if same_record >= SAME_RECORD or missed * 2 >= judged:
        return Answer.DROPS
    if missed or counts[Client.MAYBE] or counts[Client.RESCUED]:
        return Answer.UNCLEAR
    # Each of these is usual, but many could be new mail that Gmail notes differently.
    usual = (counts[x] for x in (Client.NO_INBOX, Client.LATE, Client.EXCUSED))
    if max(moved, *usual) >= counts[Client.LISTED]:
        return Answer.UNCLEAR
    return Answer.FITS
