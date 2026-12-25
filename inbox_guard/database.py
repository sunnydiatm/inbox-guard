"""The app's memory: decisions with their undo history, the user's lists, and settings.

It is a SQLite file that only the user can read, outside the repo. A decision holds the
message id, verdict, fixed reason and times, never a subject, sender or body. The lists
hold addresses, because the user gives them.

Errors from SQLite are passed on. If the database can't be written, no email is moved.
"""

import fcntl
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import IO

from inbox_guard.decision import Decision
from inbox_guard.lists import Lists
from inbox_guard.mailbox import is_message_id
from inbox_guard.sender import normalise_address

FOLDER = Path("~/Library/Application Support/inbox-guard")
FILE = "inbox-guard.sqlite3"
CHANGE_LOCK = "inbox-guard.change.lock"
ROUND_LOCK = "inbox-guard.round.lock"
LOCKED_SECONDS = 5  # how long to wait for another program that holds a lock

MOVING = "moving mail"  # the name of the setting
MOVING_ON = "switched on by the user"  # the only value that ends watch-only

# Raise it with every change to the tables. The app refuses a file with another one.
VERSION = 1

_TABLES = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS messages (
    number INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'waiting'
        CHECK (state IN ('waiting', 'leaving', 'left', 'moving', 'moved', 'undoing',
            'restored', 'undone')),
    attempts INTEGER NOT NULL DEFAULT 0,
    tries INTEGER NOT NULL DEFAULT 0,
    never_move INTEGER NOT NULL DEFAULT 0,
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
PRAGMA user_version = {VERSION};
COMMIT;
"""


class State(StrEnum):
    WAITING = "waiting"  # not decided yet
    LEAVING = "leaving"  # like LEFT, but a move that failed may still take effect
    LEFT = "left"  # decided, and the app leaves it where it is
    MOVING = "moving"  # about to be moved, or just moved
    MOVED = "moved"
    UNDOING = "undoing"
    RESTORED = "restored"  # like UNDONE, but looked at once more in a later round
    UNDONE = "undone"  # the app never touches it again, unless the user asks


@dataclass(frozen=True)
class Record:
    id: str
    state: State
    attempts: int  # all of them
    tries: int  # without those that an outage spoiled
    never_move: int  # 1 if the user may have put it into the inbox
    verdict: str | None
    reason: str | None
    decided_at: str | None
    move_started_at: str | None  # set before the move, and never cleared
    undo_started_at: str | None


_RECORD = f"SELECT {', '.join(Record.__dataclass_fields__)} FROM messages"


class WrongVersion(sqlite3.DatabaseError):
    """The file was made by an older or a newer version of the app."""


class LockTimeout(Exception):
    """Another program is changing a message, and takes too long."""


class Database:
    """Use one for each thread or program."""

    def __init__(self, folder: Path | None = None) -> None:
        self._folder = (folder or FOLDER).expanduser()
        _refuse_link(self._folder)
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._folder.chmod(0o700)
        for name in (FILE, CHANGE_LOCK, ROUND_LOCK):
            _refuse_link(self._folder / name)
            (self._folder / name).touch(mode=0o600)
        # SQLite gives its side files the same permissions as the database.
        for path in self._folder.glob("inbox-guard.*"):
            _refuse_link(path)
            with suppress(FileNotFoundError):  # a side file can vanish at any time
                path.chmod(0o600)
        self._db = sqlite3.connect(self._folder / FILE, timeout=LOCKED_SECONDS)
        is_new = self._check_version()
        self._survive_power_cuts()
        if is_new:
            self._db.executescript(_TABLES)

    def close(self) -> None:
        self._db.close()

    def _check_version(self) -> bool:
        """Whether the file is still empty. This writes nothing."""
        self._db.execute("BEGIN")  # as another program may just be filling it
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        tables = self._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        self._db.rollback()
        is_new = version == tables == 0
        if version != VERSION and not is_new:
            raise WrongVersion("the database is from another version of the app")
        return is_new

    def _survive_power_cuts(self) -> None:
        """Make sure that a commit is on the disk before the app acts on it.

        In SQLite's standard mode, a commit deletes the journal without waiting for the
        disk. A power cut could bring the journal back, which undoes the commit. When it
        is cut to nothing instead, SQLite waits. On macOS that needs fullfsync as well.
        """
        for name, value, expected in (
            ("journal_mode", "TRUNCATE", "truncate"),
            ("synchronous", "FULL", 2),
            ("fullfsync", "ON", 1),
        ):
            self._db.execute(f"PRAGMA {name} = {value}")
            if self._db.execute(f"PRAGMA {name}").fetchone() != (expected,):
                raise sqlite3.OperationalError(f"{name} can't be set")

    @contextmanager
    def round_lock(self) -> Iterator[bool]:
        """False if another guard is in the middle of a round. It doesn't wait."""
        with open(self._folder / ROUND_LOCK, "rb") as file:
            yield _lock(file)

    @contextmanager
    def change_lock(self) -> Iterator[None]:
        """Held while a message is changed in the mailbox, so that an undo and a move
        can't mix. It ends by itself if the program dies. Raises LockTimeout."""
        with open(self._folder / CHANGE_LOCK, "rb") as file:
            end = time.monotonic() + LOCKED_SECONDS
            while not _lock(file):
                if time.monotonic() > end:
                    raise LockTimeout
                time.sleep(0.05)
            yield

    # Messages

    def add_new(
        self, ids: Iterable[str], cursor: str, *, never_move: bool = False
    ) -> int:
        """Remember new messages and the cursor together, so that none is forgotten.

        One that is known already doesn't change, so it is never judged again. This is
        the only way in for an id, so odd ones are left out here. Returns how many.
        """
        ids = list(ids)
        good = [message_id for message_id in ids if is_message_id(message_id)]
        with self._db:
            self._db.executemany(
                "INSERT INTO messages (id, never_move) VALUES (?, ?) "
                "ON CONFLICT (id) DO NOTHING",
                [(message_id, never_move) for message_id in good],
            )
            self._db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('cursor', ?)", (cursor,)
            )
        return len(ids) - len(good)

    def cursor(self) -> str | None:
        return self._setting("cursor")

    def get(self, message_id: str) -> Record | None:
        row = self._db.execute(f"{_RECORD} WHERE id = ?", (message_id,)).fetchone()
        return _record(row) if row else None

    def unfinished(self) -> list[Record]:
        """First the unsettled changes, then what was tried least, oldest first."""
        rows = self._db.execute(
            f"{_RECORD} WHERE state NOT IN ('left', 'moved', 'undone') "
            "ORDER BY state = 'waiting', attempts, number"
        )
        return [_record(row) for row in rows]

    def next_new(self) -> Record | None:
        """The oldest message that was never tried."""
        row = self._db.execute(
            f"{_RECORD} WHERE state = 'waiting' AND attempts = 0 ORDER BY number"
        ).fetchone()
        return _record(row) if row else None

    def last_judged(self, *not_judged: str) -> list[str]:
        """The newest messages that could be read. The reasons given say one wasn't."""
        marks = ", ".join("?" * len(not_judged))
        rows = self._db.execute(
            "SELECT id FROM messages WHERE verdict NOT NULL "
            f"AND reason NOT IN ({marks}) ORDER BY number DESC LIMIT 3",
            not_judged,
        )
        return [row[0] for row in rows]

    # These four change only a message that is still waiting.
    # They return whether it was.

    def start_try(self, message_id: str) -> bool:
        return self._update_waiting(
            message_id, "attempts = attempts + 1, tries = tries + 1"
        )

    def forget_try(self, message_id: str) -> bool:
        return self._update_waiting(message_id, "tries = tries - 1")

    def leave(self, message_id: str, decision: Decision) -> bool:
        return self._decide(message_id, State.LEFT, decision)

    def start_move(self, message_id: str, decision: Decision) -> bool:
        """This comes before the change in the mailbox, so that it can be undone."""
        return self._decide(
            message_id, State.MOVING, decision, ", move_started_at = :now"
        )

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

    def _decide(self, message_id, state: State, decision: Decision, more="") -> bool:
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


def _refuse_link(path: Path) -> None:
    if path.is_symlink():
        raise OSError("the app's folder or a file in it is a link to somewhere else")


def _lock(file: IO[bytes]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _record(row: tuple) -> Record:
    return Record(row[0], State(row[1]), *row[2:])


def _normal(address: str) -> str:
    normal = normalise_address(address)
    if normal is None:
        raise ValueError("this isn't an email address")
    return normal


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
