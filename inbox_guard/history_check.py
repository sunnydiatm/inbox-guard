"""Checks the Gmail client's rule for new mail on the mailbox's own history.

The client leaves out a message if INBOX was added to it, as that should mean that the
user moved it there. If Gmail notes that for ordinary deliveries too, the app would miss
new mail without an error. The report has only the labels below and whole numbers.

How a move by the user is told from an ordinary delivery: the history also shows what
was taken away. A rescue takes away SPAM or TRASH. Undoing an archive adds INBOX after
it was taken away. Those are left out before judging. What remains is unexplained: a
few can still be moves, such as out of the archive or by a snooze, so a few that came
later give no answer. Many, or some in the same record as the delivery, mean that Gmail
writes them itself.
"""

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.google_sign_in import access_token
from inbox_guard.sender_check import ask_gmail, items_in, recent_ids

INBOX = "INBOX"
MAX_PAGES = 20  # of 500 records
MAX_SECONDS = 300  # for each of the two readings, looked at before each page
STARTS = 5  # messages whose history id is tried, as Gmail forgets old history

ENOUGH = 10  # deliveries needed for any answer
SAME_RECORD = 3  # unexplained entries in the delivery's own record that settle it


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
    JUDGED = "deliveries that the answer is based on"


class Answer(StrEnum):
    FITS = "The client's rule fits: Gmail doesn't put INBOX on ordinary new mail."
    DROPS = "THE RULE WOULD DROP ORDINARY MAIL: Gmail itself puts INBOX on new mail."
    UNCLEAR = "There is too little to tell. Look at the numbers above."


@dataclass
class _Window:
    """What one reading of the history found. The numbers are places of records."""

    counts: Counter[History] = field(default_factory=Counter)
    # Kept out of the repr, as these are message ids.
    added: dict[str, tuple[int, History]] = field(default_factory=dict, repr=False)
    put_in: dict[str, list[int]] = field(default_factory=dict, repr=False)
    taken_out: dict[str, int] = field(default_factory=dict, repr=False)  # of the inbox
    rescued: set[str] = field(default_factory=set, repr=False)  # from spam or trash


def check_history(messages: int) -> str:
    """The report, on the history since about the oldest of the newest messages."""
    token = access_token().value
    everything = asked = None
    too_old = 0
    for start in _starts(token, messages):
        try:
            everything = _read(token, start, as_the_client=False)
            asked = _read(token, start, as_the_client=True)
            break
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:
                raise
            too_old += 1
    if not everything or not asked:
        everything = asked = _Window()
    columns = [_count(window, everything) for window in (everything, asked)]
    for column in columns:
        column[History.TOO_OLD] = too_old
    lines = [
        "The history of the mailbox. The second column is what Gmail gives if it is",
        "asked for the inbox only, as the client does. The answer goes by that one.",
        "",
        f"{'all':>6} {'asked':>6}",
    ]
    # A rescue after the end isn't seen, so mail could look unexplained.
    whole = not any(column[History.CUT_OFF] for column in columns)
    lines += [f"{columns[0][x]:6d} {columns[1][x]:6d}  {x}" for x in History]
    return "\n".join([*lines, "", _answer(columns[1]) if whole else Answer.UNCLEAR])


def _starts(token: str, messages: int) -> list[str]:
    """History ids to start from, the oldest first.

    A message's id is that of its last change, which may be recent. So this asks a few.
    """
    ids = recent_ids(token, messages)
    last = len(ids) - 1
    places = {last * n // (STARTS - 1) for n in range(STARTS)} if ids else set()
    found = set()
    for place in places:
        try:
            data = ask_gmail(f"messages/{ids[place]}", {"format": "minimal"}, token)
        except GoogleError as error:
            if error.problem is not Problem.NOT_FOUND:  # deleted just now
                raise
            continue
        value = data.get("historyId")
        if not isinstance(value, str) or not re.fullmatch("[0-9]{1,20}", value):
            raise GoogleError(Problem.UNREADABLE)
        found.add(int(value))
    return [str(value) for value in sorted(found)]


def _read(token: str, start: str, *, as_the_client: bool) -> _Window:
    query = {
        "startHistoryId": start,
        "historyTypes": ["messageAdded", "labelAdded"],
        "maxResults": 500,
    }
    if as_the_client:
        query["labelId"] = INBOX
    else:
        query["historyTypes"].append("labelRemoved")
    window = _Window()
    deadline = time.monotonic() + MAX_SECONDS
    for _ in range(MAX_PAGES):
        if time.monotonic() > deadline:
            break
        page = ask_gmail("history", query, token)
        for record in items_in(page, "history"):
            _add_record(window, record)
        following = page.get("nextPageToken")
        if following is None:
            return window
        if not isinstance(following, str) or following == query.get("pageToken"):
            raise GoogleError(Problem.UNREADABLE)
        query["pageToken"] = following
    window.counts[History.CUT_OFF] = 1
    return window


def _add_record(window: _Window, record: dict) -> None:
    place = window.counts[History.RECORDS]
    window.counts[History.RECORDS] += 1
    for item in items_in(record, "messagesAdded"):
        message = item.get("message")
        kind = History.NO_LABELS
        if isinstance(message, dict) and "labelIds" in message:
            inside = INBOX in _labels(message)
            kind = History.IN_INBOX if inside else History.NOT_IN_INBOX
        window.added.setdefault(_id(item), (place, kind))
    for item in items_in(record, "labelsAdded"):
        # These are the labels that were added, not all of the message's. If they are
        # missing, the client takes it for INBOX.
        if "labelIds" not in item:
            window.counts[History.UNNAMED] += 1
        if "labelIds" not in item or INBOX in _labels(item):
            window.put_in.setdefault(_id(item), []).append(place)
    for item in items_in(record, "labelsRemoved"):
        labels = _labels(item)
        if labels & {"SPAM", "TRASH"}:
            window.rescued.add(_id(item))
        if INBOX in labels:
            window.taken_out.setdefault(_id(item), place)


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
            counts[History.JUDGED] += kind is not History.NOT_IN_INBOX
            continue
        if place in entries:
            when = History.SAME
        else:
            when = History.LATER if max(entries) > place else History.EARLIER
        counts[when] += 1
        if _explained(message_id, everything):
            counts[History.EXPLAINED] += 1
        else:
            counts[History.UNEXPLAINED] += 1
            counts[History.JUDGED] += 1
            counts[_SAME_UNEXPLAINED] += when is History.SAME
    return counts


_SAME_UNEXPLAINED = "same"  # used for the answer, and not shown


def _explained(message_id: str, everything: _Window) -> bool:
    if message_id in everything.rescued:
        return True
    out = everything.taken_out.get(message_id)
    entries = everything.put_in.get(message_id)
    # Ordinary mail is archived after it came in, so only this order is an undo.
    return out is not None and bool(entries) and out < min(entries)


def _answer(counts: Counter[History]) -> Answer:
    judged, unexplained = counts[History.JUDGED], counts[History.UNEXPLAINED]
    if judged < ENOUGH:
        return Answer.UNCLEAR
    if counts[_SAME_UNEXPLAINED] >= SAME_RECORD or unexplained * 2 >= judged:
        return Answer.DROPS
    # Mail without INBOX is dropped too. A lot of it would need another explanation.
    if unexplained or counts[History.NOT_IN_INBOX] > judged:
        return Answer.UNCLEAR
    return Answer.FITS
