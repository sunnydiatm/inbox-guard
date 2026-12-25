"""Runs in its own process, so that it can be killed for real. Made-up mail only."""

import fcntl
import json
import os
import signal
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from inbox_guard import database, guard
from inbox_guard.database import Database
from inbox_guard.decision import Decision, Verdict
from inbox_guard.guard import Guard
from inbox_guard.mailbox import INBOX, Listing, Mailbox, MessageGone

FILTERED = Decision(Verdict.FILTER, "looks like junk")


class FileMailbox(Mailbox):
    """Keeps its labels in a file, so that they outlive the program."""

    def __init__(self, path, delay=0.0):
        self.path, self.delay = Path(path), delay

    @contextmanager
    def _state(self):
        with open(str(self.path) + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(self.path.read_text())
            yield state
            new = Path(str(self.path) + ".new")
            new.write_text(json.dumps(state))
            new.replace(self.path)

    def delivered(self, cursor):
        with self._state() as state:
            ids = [i for i, m in state.items() if INBOX in m["labels"]]
            return Listing(ids, "1", False)

    def read(self, message_id):
        return b"Subject: made up\n\nhello\n"

    def labels(self, message_id):
        time.sleep(self.delay)
        with self._state() as state:
            if message_id not in state:
                raise MessageGone("gone")
            return frozenset(state[message_id]["labels"])

    def _write_labels(self, message_id, *, add, remove):
        with self._state() as state:
            message = state[message_id]
            message["labels"] = sorted({*message["labels"], add} - {remove})
            message["writes"].append([add, remove])
        time.sleep(self.delay)


def kill_at_line(number):
    """SIGKILL just before the given executed line of the guard or the database."""
    files = {guard.__file__, database.__file__}
    left = [number]

    def trace(frame, event, arg):
        if frame.f_code.co_filename not in files:
            return None
        if event in ("line", "return"):
            left[0] -= 1
            if left[0] == 0:
                os.kill(os.getpid(), signal.SIGKILL)
        return trace

    sys.settrace(trace)


def main():
    action, folder, mailbox, number, delay = sys.argv[1:]
    db = Database(Path(folder))
    db._db.execute("PRAGMA synchronous = OFF")  # only a power cut needs it
    app = Guard(
        FileMailbox(mailbox, float(delay)), db, lambda _: FILTERED, lambda: True
    )
    if int(number):
        kill_at_line(int(number))
    if action == "check":
        app.check_mail()
    else:
        for message_id in action.split(","):
            app.undo(message_id)
    sys.settrace(None)
    print("done")


if __name__ == "__main__":
    main()
