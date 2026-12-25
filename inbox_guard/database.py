"""The app's memory: decisions with their undo history, the user's lists, and settings.

It is a SQLite file that only the user can read, outside the repo. A decision holds the
message id, verdict, fixed reason and times, never a subject, sender or body. The lists
hold addresses, because the user gives them.

Errors from SQLite are passed on. If the database can't be written, no email is moved.
"""

import fcntl
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from inbox_guard.decision import Decision
from inbox_guard.lists import Lists
from inbox_guard.sender import normalise_address

FOLDER = Path("~/Library/Application Support/inbox-guard")
FILE = "inbox-guard.sqlite3"
LOCK = "inbox-guard.lock"
LOCKED_SECONDS = 5  # how long to wait for another program that is writing

MOVING = "moving mail"  # the name of the setting
MOVING_ON = "switched on by the user"  # the only value that ends watch-only

_TABLES = """
CREATE TABLE IF NOT EXISTS messages (
    number INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'waiting'
        CHECK (state IN ('waiting', 'left', 'moving', 'moved', 'undoing', 'undone')),
    tries INTEGER NOT NULL DEFAULT 0,
    verdict TEXT CHECK (verdict IN ('keep', 'filter', 'unsure')),
    reason TEXT,
    decided_at TEXT,
    move_started_at TEXT,
    undo_started_at TEXT
);
CREATE TABLE IF NOT EXISTS addresses (
    list TEXT NOT NULL CHECK (list IN ('blocked', 'kept', 'written_to')),
    address TEXT NOT NULL,
    PRIMARY KEY (list, address)
);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT);
"""


class State(StrEnum):
    WAITING = "waiting"  # not decided yet
    LEFT = "left"  # decided, and the app leaves it where it is
    MOVING = "moving"  # about to be moved, or just moved
    MOVED = "moved"
    UNDOING = "undoing"
    UNDONE = "undone"  # the app never touches it again, unless the user asks


@dataclass(frozen=True)
class Record:
    id: str
    state: State
    tries: int
    verdict: str | None
    reason: str | None
    decided_at: str | None
    move_started_at: str | None  # set before the first try, and never cleared
    undo_started_at: str | None


_RECORD = f"SELECT {', '.join(Record.__dataclass_fields__)} FROM messages"


class Database:
    """Use one for each thread or program."""

    def __init__(self, folder: Path | None = None) -> None:
        self._folder = (folder or FOLDER).expanduser()
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._folder.chmod(0o700)
        for name in (FILE, LOCK):
            (self._folder / name).touch(mode=0o600)
        # SQLite gives its side files the same permissions as the database.
        for path in self._folder.glob("inbox-guard.*"):
            with suppress(FileNotFoundError):  # a side file can vanish at any time
                path.chmod(0o600)
        self._db = sqlite3.connect(self._folder / FILE, timeout=LOCKED_SECONDS)
        # macOS otherwise reports a write as done before it is safe from a power cut.
        self._db.execute("PRAGMA fullfsync = ON")
        self._db.executescript(_TABLES)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def change_lock(self) -> Iterator[None]:
        """Held while a message is changed in the mailbox, so that an undo and a move
        can't mix. It ends by itself if the program dies."""
        with open(self._folder / LOCK, "rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    # Messages

    def add_new(self, ids: Iterable[str], cursor: str) -> None:
        """Remember new messages and the cursor together, so that none is skipped.

        One that is known already doesn't change, so it is never judged again.
        """
        with self._db:
            self._db.executemany(
                "INSERT INTO messages (id) VALUES (?) ON CONFLICT (id) DO NOTHING",
                [(message_id,) for message_id in ids],
            )
            self._db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('cursor', ?)", (cursor,)
            )

    def cursor(self) -> str | None:
        return self._setting("cursor")

    def get(self, message_id: str) -> Record | None:
        row = self._db.execute(f"{_RECORD} WHERE id = ?", (message_id,)).fetchone()
        return _record(row) if row else None

    def unfinished(self) -> list[Record]:
        """First the interrupted changes, then what was tried least, oldest first."""
        rows = self._db.execute(
            f"{_RECORD} WHERE state IN ('waiting', 'moving', 'undoing') "
            "ORDER BY state = 'waiting', tries, number"
        )
        return [_record(row) for row in rows]

    # These three change only a message that is still waiting.
    # They return whether it was.

    def start_try(self, message_id: str) -> bool:
        return self._update_waiting(message_id, "tries = tries + 1")

    def leave(self, message_id: str, decision: Decision) -> bool:
        return self._decide(message_id, State.LEFT, decision, "")

    def start_move(self, message_id: str, decision: Decision) -> bool:
        started = ", move_started_at = coalesce(move_started_at, :now)"
        return self._decide(message_id, State.MOVING, decision, started)

    def start_undo(self, message_id: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE messages SET state = 'undoing', "
                "undo_started_at = coalesce(undo_started_at, ?) WHERE id = ?",
                (_now(), message_id),
            )

    def set_state(self, message_id: str, state: State) -> None:
        with self._db:
            self._db.execute(
                "UPDATE messages SET state = ? WHERE id = ?", (state, message_id)
            )

    def _decide(self, message_id, state: State, decision: Decision, more: str) -> bool:
        return self._update_waiting(
            message_id,
            "state = :state, verdict = :verdict, reason = :reason, decided_at = :now"
            + more,
            state=state,
            verdict=decision.verdict,
            reason=decision.reason,
            now=_now(),
        )

    def _update_waiting(self, message_id: str, changes: str, **values: str) -> bool:
        with self._db:
            done = self._db.execute(
                f"UPDATE messages SET {changes} WHERE id = :id AND state = 'waiting'",
                {"id": message_id, **values},
            )
        return done.rowcount == 1

    # Lists

    def add_address(self, name: str, address: str) -> None:
        """The name is "blocked", "kept" or "written_to"."""
        with self._db:
            self._db.execute(
                "INSERT INTO addresses VALUES (?, ?) ON CONFLICT DO NOTHING",
                (name, _normal(address)),
            )

    def remove_address(self, name: str, address: str) -> None:
        with self._db:
            self._db.execute(
                "DELETE FROM addresses WHERE list = ? AND address = ?",
                (name, _normal(address)),
            )

    def lists(self) -> Lists:
        found: dict[str, list[str]] = {"blocked": [], "kept": [], "written_to": []}
        for name, address in self._db.execute("SELECT list, address FROM addresses"):
            found[name].append(address)
        return Lists(**found)

    # Settings

    def moving_is_on(self) -> bool:
        """False, which is watch-only, unless the setting is there and exactly right."""
        try:
            return self._setting(MOVING) == MOVING_ON
        except sqlite3.Error:
            return False

    def _setting(self, name: str) -> str | None:
        row = self._db.execute(
            "SELECT value FROM settings WHERE name = ?", (name,)
        ).fetchone()
        return row[0] if row else None


def _record(row: tuple) -> Record:
    return Record(row[0], State(row[1]), *row[2:])


def _normal(address: str) -> str:
    normal = normalise_address(address)
    if normal is None:
        raise ValueError("this isn't an email address")
    return normal


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
