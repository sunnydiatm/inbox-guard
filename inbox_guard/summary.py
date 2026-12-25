"""What the guard has decided so far, for the user to read. It works while it runs.

It only reads the database. The summary holds counts and fixed text. Only the list of
links says which emails it is about, and it holds nothing of them but their ids.
"""

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from typing import NamedTuple

from inbox_guard import database
from inbox_guard.decision import Verdict
from inbox_guard.guard import GAVE_UP, GONE

# Google doesn't document this form. docs/DECISIONS.md says what is known about it.
LINK = "https://mail.google.com/mail/u/0/#all/"

NOTHING_YET = "Nothing is recorded yet."
AFTER_GAP = "after a gap"
NOT_CHECKED = "not checked"
WAITING = "waiting"
GAP_NOTE = (
    '"After a gap": these look unwanted, but would stay in the inbox. Gmail\'s history '
    "had a gap or didn't reach back far enough, so they may not be new."
)
COLUMNS = {
    Verdict.FILTER: "would filter",
    AFTER_GAP: AFTER_GAP,
    Verdict.KEEP: "keep",
    Verdict.UNSURE: "unsure",
    NOT_CHECKED: NOT_CHECKED,
}


class Row(NamedTuple):
    id: str
    verdict: str | None
    reason: str | None
    decided_at: str | None
    never_move: int

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.decided_at).astimezone()


def outcome(verdict: str | None, reason: str | None, never_move: int) -> str:
    """One of COLUMNS, or WAITING if there is no decision yet."""
    if verdict is None:
        return WAITING
    if reason in (GAVE_UP.reason, GONE.reason):
        return NOT_CHECKED
    if verdict == Verdict.FILTER and never_move:
        return AFTER_GAP
    return Verdict(verdict)


def _rows() -> list[Row]:
    """All messages, oldest first. Raises sqlite3.Error."""
    path = database.FOLDER.expanduser() / database.FILE
    readable = True
    try:
        path.stat()  # path.exists() is also false if the folder can't be read
    except FileNotFoundError:
        return []
    except OSError:
        readable = False
    if not readable:
        raise sqlite3.OperationalError("the app's folder can't be read")
    # This way SQLite doesn't create the file.
    address = f"{path.absolute().as_uri()}?mode=rw"
    wait = database.LOCKED_SECONDS
    with closing(sqlite3.connect(address, uri=True, timeout=wait)) as db:
        db.execute("BEGIN")  # as the program may just be filling a new file
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            return []
        if version != database.VERSION:
            raise database.WrongVersion("the database is from another version")
        columns = ", ".join(Row._fields)
        rows = db.execute(f"SELECT {columns} FROM messages ORDER BY number")
        return [Row(*row) for row in rows]


def summary() -> str:
    """Counts only. Raises sqlite3.Error."""
    rows = _rows()
    if not rows:
        return NOTHING_YET
    days: dict[str, Counter[str]] = {}
    reasons: Counter[tuple[str, str]] = Counter()
    waiting = 0
    for row in rows:
        what = outcome(row.verdict, row.reason, row.never_move)
        if what == WAITING:
            waiting += 1
            continue
        days.setdefault(f"{row.when:%Y-%m-%d}", Counter())[what] += 1
        reasons[what, row.reason] += 1
    lines = []
    if days:
        lines.append("day       " + "".join(f"{c:>14}" for c in COLUMNS.values()))
        for day, counts in [*sorted(days.items()), ("all", sum_of(days.values()))]:
            lines.append(f"{day:10}" + "".join(f"{counts[c]:>14}" for c in COLUMNS))
        lines += ["", "Reasons:"]
        for (what, reason), count in reasons.most_common():
            lines.append(f"{count:>6}  {COLUMNS[what]}: {reason}")
        lines.append("")
    if any(what == AFTER_GAP for what, _ in reasons):
        lines.append(GAP_NOTE)
    lines.append(f"Waiting to be checked: {waiting}")
    return "\n".join(lines)


def sum_of(counters) -> Counter[str]:
    return sum(counters, Counter())


def links() -> str:
    """A link to each email with the verdict "filter", oldest first, with the time of
    the decision and its reason. Raises sqlite3.Error."""
    lines = []
    for row in _rows():
        if row.verdict == Verdict.FILTER:
            gap = " (after a gap, so it would stay in the inbox)" * bool(row.never_move)
            lines += [f"{row.when:%Y-%m-%d %H:%M}  {row.reason}{gap}", LINK + row.id]
    return "\n".join(lines) or "No email would have been filtered so far."
