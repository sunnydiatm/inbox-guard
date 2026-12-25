"""Kills the program for real at many lines of a move and of an undo."""

import itertools
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.guard import Guard, Undo
from inbox_guard.mailbox import APP_LABEL, INBOX
from tests.mailbox_worker import FILTERED, FileMailbox

WORKER = Path(__file__).with_name("mailbox_worker.py")
STRIDE = 37  # killing at each line takes minutes


class Setup:
    def __init__(self, path, ids=("m1",)):
        self.folder, self.file = path / "app", path / "mailbox.json"
        mail = {i: {"labels": [INBOX, "UNREAD"], "writes": []} for i in ids}
        self.file.parent.mkdir(exist_ok=True)
        self.file.write_text(json.dumps(mail))
        db = Database(self.folder)
        with db._db:
            db._db.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON))
        db.close()

    def start(self, action="check", number=0, delay=0.0):
        command = [sys.executable, WORKER, action, self.folder, self.file]
        return subprocess.Popen(
            [*map(str, command), str(number), str(delay)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(WORKER.parent.parent)},
        )

    def run(self, *args):
        process = self.start(*args)
        out, err = process.communicate(timeout=60)
        assert process.returncode in (0, -signal.SIGKILL), err.decode()
        return process.returncode == 0

    def mail(self):
        return json.loads(self.file.read_text())

    def open(self):
        db = Database(self.folder)
        mailbox = FileMailbox(self.file)
        return db, Guard(mailbox, db, lambda _: FILTERED, lambda: True)


def every_kill(tmp_path, action, prepare=lambda setup: None):
    for number in itertools.count(1, STRIDE):
        setup = Setup(tmp_path / str(number))
        prepare(setup)
        finished = setup.run(action, number)
        yield number, setup
        if finished:
            assert number > 20  # the kills did hit the steps
            return


def is_back(setup):
    return set(setup.mail()["m1"]["labels"]) == {INBOX, "UNREAD"}


@pytest.mark.parametrize("round_first", [True, False])
def test_kill_during_the_lines_of_a_move(tmp_path, round_first):
    for number, setup in every_kill(tmp_path, "check"):
        db, guard = setup.open()
        if round_first:
            guard.check_mail()
            state = db.get("m1").state
            moved = APP_LABEL in setup.mail()["m1"]["labels"]
            assert (state is State.MOVED) == moved, number
        guard.undo("m1")
        assert is_back(setup), number
        guard.check_mail()
        if db.get("m1").state is State.UNDONE:
            assert is_back(setup), number
        db.close()


def test_kill_during_the_lines_of_an_undo(tmp_path):
    for number, setup in every_kill(tmp_path, "m1", lambda s: s.run("check", 0)):
        db, guard = setup.open()
        started = db.get("m1").undo_started_at
        guard.check_mail()
        assert is_back(setup) == bool(started), number
        assert guard.undo("m1") is Undo.IN_INBOX, number
        assert is_back(setup), number
        db.close()


def test_copies_and_undos_at_once_with_kills(tmp_path):
    ids = [f"m{i}" for i in range(25)]
    undone = ids[::3]
    setup = Setup(tmp_path, ids)
    for delay in (0.1, 0.25, 0.4):
        copies = [setup.start("check", 0, 0.004) for _ in range(3)]
        undo = setup.start(",".join(undone), 0, 0.002)
        time.sleep(delay)
        copies[0].kill()
        for process in (*copies, undo):
            _, err = process.communicate(timeout=60)
            assert process.returncode in (0, -signal.SIGKILL), err.decode()
    db, guard = setup.open()
    guard.check_mail()
    for message_id, message in setup.mail().items():
        moves = message["writes"].count([APP_LABEL, INBOX])
        assert moves <= 1, message_id
        assert {tuple(w) for w in message["writes"]} <= {
            (APP_LABEL, INBOX),
            (INBOX, APP_LABEL),
        }
        record = db.get(message_id)
        moved = APP_LABEL in message["labels"]
        assert moved == (record.state is State.MOVED), message_id
        if moves:
            assert guard.undo(message_id) is Undo.IN_INBOX
        assert set(setup.mail()[message_id]["labels"]) == {INBOX, "UNREAD"}
    db.close()
