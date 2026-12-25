"""Tests of labelling and undo, written from the task's requirements.

Most of them run random histories. At any step of the app, a history can add an error, a
crash, something the user does in Gmail, or a second copy of the app. The simulated
mailbox checks the rules at every write, and each history ends with a check that all is
settled and can be undone. A failing history names its seed, and gives the same result
each time.
"""

import ast
import fcntl
import logging
import multiprocessing
import os
import random
import sqlite3
import stat
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from inbox_guard import database, local_model
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.guard import GAVE_UP, MAX_TRIES, Guard, Outage, Undo
from inbox_guard.local_model import ModelError, Problem
from inbox_guard.mailbox import (
    APP_LABEL,
    INBOX,
    SPAM,
    TRASH,
    Listing,
    Mailbox,
    MailboxError,
    MessageGone,
)

REPO = Path(__file__).parent.parent
SECRET = "Zanzibar"  # in the subject, sender and body of every made-up email


def email(kind):
    return (
        f"From: {SECRET} <{SECRET}@example.com>\nSubject: {SECRET} {kind}\n\n"
        f"{SECRET} {kind}\n"
    ).encode()


JUNK, GOOD, ODD, BROKEN = map(email, ("junk", "good", "odd", "broken"))
VERDICTS = {
    JUNK: Decision(Verdict.FILTER, "looks like junk"),
    GOOD: Decision(Verdict.KEEP, "looks good"),
    ODD: Decision(Verdict.UNSURE, "no step was sure"),
}


class Crash(BaseException):
    """The program dies here."""


def switch_moving(folder, on):
    db = sqlite3.connect(folder / database.FILE, timeout=30)
    with db:
        db.execute("DELETE FROM settings WHERE name = ?", (MOVING,))
        if on:
            db.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON))
    db.close()


def look_up(folder, message_id):
    """What another program sees in the database, so only what is really saved."""
    db = sqlite3.connect(folder / database.FILE, timeout=30)
    try:
        return db.execute(
            "SELECT state, verdict, move_started_at, undo_started_at FROM messages "
            "WHERE id = ?",
            (message_id,),
        ).fetchone()
    finally:
        db.close()


# The simulated world


class World:
    """Gmail, its user, the model, and what the app must and must not have done."""

    def __init__(self, folder, seed=0):
        self.folder = folder
        self.random = random.Random(seed)
        self.raw, self.labels, self.original = {}, {}, {}
        self.arrivals = []
        self.put_in = set()  # by the user, so these aren't deliveries
        self.last_read = {}  # the labels, as the app last read them
        self.touched = set()  # the user changed these in Gmail
        self.asked_undo = set()
        self.sent_moves = Counter()  # requests, also those that failed
        self.moved = Counter()  # requests that took effect
        self.problems = []  # rules that the app broke
        self.late = []  # requests that failed, but take effect later
        self.judged = None
        self.causes = defaultdict(set)  # what went wrong with an email
        self.model_up = True
        self.moving_on = False
        self.chance = dict.fromkeys(("error", "crash", "user", "copy"), 0.0)
        self.allow_late = False
        self.nested = False
        self.may_move = JUNK  # how an email starts that the app may move

    # The user, in Gmail

    def arrive(self, raw):
        message_id = f"m{len(self.raw)}"
        self.raw[message_id] = raw
        self.original[message_id] = frozenset({INBOX, "UNREAD"})
        self.labels[message_id] = set(self.original[message_id])
        self.arrivals.append(message_id)

    def user_acts(self):
        if not self.labels:
            return
        message_id = self.random.choice(list(self.labels))
        labels = self.labels[message_id]
        action = self.random.choice(
            ["archive", "trash", "spam", "back", "clean", "work", "delete"]
        )
        self.touched.add(message_id)
        if action == "archive":
            labels.discard(INBOX)
        elif action in ("trash", "spam"):
            labels.add(TRASH if action == "trash" else SPAM)
            labels.discard(INBOX)
        elif action == "back":
            labels -= {TRASH, SPAM}
            labels.add(INBOX)
            self.put_in.add(message_id)
        elif action == "clean":
            labels.discard(APP_LABEL)
        elif action == "work":
            labels.add("Work")
        else:
            del self.labels[message_id]

    def switch(self, on):
        self.moving_on = on
        switch_moving(self.folder, on)

    # What can happen at any step of the app

    def step(self, what, message_id=None, *, may_fail=True):
        while self.late and self.random.random() < 0.3:
            self.late.pop(0)()
        if self._happens("user"):
            self.user_acts()
        if self._happens("copy") and not self.nested and self._lock_is_free():
            self.nested = True
            try:
                self.other_copy()
            finally:
                self.nested = False
        if self._happens("crash"):
            self.causes[message_id].add("crash")
            raise Crash(what)
        if may_fail and self._happens("error"):
            self.causes[message_id].add("error")
            text = f"{what} {SECRET}"
            raise self.random.choice(
                [MailboxError(text), OSError(text), ValueError(text)]
            )

    def _happens(self, kind):
        return self.random.random() < self.chance[kind]

    def _lock_is_free(self):
        with open(self.folder / database.CHANGE_LOCK, "rb") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
        return True

    # The app

    def open(self):
        db = SteppedDatabase(self)
        return db, Guard(SimulatedGmail(self), db, self.judge, lambda: self.model_up)

    def judge(self, raw):
        message_id = next(i for i, own in self.raw.items() if own is raw)
        self.step("filter", message_id, may_fail=False)
        self.judged = message_id  # the next step reads the setting, without an id
        if not self.model_up:
            self.causes[message_id].add("outage")
            raise ModelError(Problem.UNREACHABLE)
        if raw.startswith(BROKEN):
            self.causes[message_id].add("broken")
            raise ValueError(f"can't read {raw!r}")
        return VERDICTS[raw[: raw.rindex(b"\n") + 1]]

    def other_copy(self):
        """A second program that starts, does one thing, and ends or dies."""
        self.run_app(self.random.choice(["check", "undo"]))

    def run_app(self, what):
        db = None
        try:
            db, app = self.open()
            if what == "check":
                app.check_mail()
            elif self.raw:
                self.undo(app, self.random.choice(list(self.raw)))
        except Crash:
            pass
        finally:
            if db:
                db.close()

    def undo(self, app, message_id):
        self.asked_undo.add(message_id)
        return app.undo(message_id)

    # The rules at each write

    def rule(self, holds, text):
        """The app catches errors, so a broken rule is noted down and not raised."""
        if not holds:
            self.problems.append(text)

    def check_write(self, message_id, add, remove):
        saved = look_up(self.folder, message_id)
        state, verdict, move_started, undo_started = saved or (None,) * 4
        self.rule(move_started, f"{message_id}: a write without a record")
        # The user may act right after the app looked, but it does have to look.
        seen = self.last_read.pop(message_id, frozenset())
        needed = remove in seen or (add == INBOX and INBOX not in seen)
        self.rule(needed, f"{message_id}: {remove} was gone already")
        dealt_with = {TRASH, SPAM} | ({APP_LABEL} if add == APP_LABEL else set())
        self.rule(not seen & dealt_with, f"{message_id}: the user had moved it")
        if add == APP_LABEL:
            self.rule(remove == INBOX, f"removed {remove}")
            self.rule((state, verdict) == ("moving", "filter"), f"{state}, {verdict}")
            self.rule(self.raw[message_id].startswith(self.may_move), "moved good mail")
            self.rule(self.moving_on, f"{message_id}: moved in watch-only mode")
            self.rule(not undo_started, f"{message_id}: moved again after an undo")
            self.rule(not self.sent_moves[message_id], f"{message_id}: moved twice")
        else:
            self.rule((add, remove) == (INBOX, APP_LABEL), f"{add}, {remove}")
            if state == "leaving":  # the move took effect late
                self.rule(not self.moving_on, "put back a move that should stay")
            else:
                asked = undo_started and message_id in self.asked_undo
                self.rule(asked, "put back without being asked")
                self.rule(state in ("undoing", "restored"), f"put back in {state}")

    def write(self, message_id, add, remove):
        self.check_write(message_id, add, remove)
        if add == APP_LABEL:
            self.sent_moves[message_id] += 1

        def effect():
            if message_id not in self.labels:
                raise MessageGone("it no longer exists")
            self.labels[message_id].discard(remove)
            self.labels[message_id].add(add)
            if add == APP_LABEL:
                self.moved[message_id] += 1

        return effect


class SimulatedGmail(Mailbox):
    def __init__(self, world):
        self.world = world

    def delivered(self, cursor):
        self.world.step("list")
        now = str(len(self.world.arrivals))
        by_time = self.world.random.random() < 0.1  # the cursor was too old
        ids = [
            i
            for i in dict.fromkeys(self.world.arrivals[int(cursor or now) :])
            if INBOX in self.world.labels.get(i, ())
            and (by_time or i not in self.world.put_in)
        ]
        listing = Listing(ids, now, by_time)
        self.world.step("listed")
        return listing

    def read(self, message_id):
        self.world.step("read", message_id)
        if message_id not in self.world.labels:
            raise MessageGone("it no longer exists")
        return self.world.raw[message_id]

    def labels(self, message_id):
        self.world.step("labels", message_id)
        if message_id not in self.world.labels:
            raise MessageGone("it no longer exists")
        found = frozenset(self.world.labels[message_id])
        self.world.last_read[message_id] = found
        self.world.step("labels read", message_id)
        return found

    def _write_labels(self, message_id, *, add, remove):
        effect = self.world.write(message_id, add, remove)
        self.world.step("write", message_id)
        if self.world.allow_late and self.world._happens("error"):

            def later():
                if message_id in self.world.labels:
                    effect()

            self.world.late.append(later)
            raise MailboxError(f"timed out {SECRET}")
        effect()
        self.world.step("written", message_id)


class SteppedDatabase(Database):
    """The app's database, with a step before and after each of its methods."""

    def __init__(self, world):
        self.world = world
        super().__init__(world.folder)
        # Only a power cut needs it, and these tests have none. It is most of the time.
        self._db.execute("PRAGMA synchronous = OFF")


def _stepped(name):
    method = getattr(Database, name)

    def with_steps(self, *args, **options):
        first = args[0] if args and isinstance(args[0], str) else None
        if name == "moving_is_on":
            first = self.world.judged
        self.world.step(f"before {name}", first, may_fail=False)
        if name != "moving_is_on" and self.world._happens("error"):
            self.world.causes[first].add("error")
            raise sqlite3.OperationalError(f"database is locked {SECRET}")
        result = method(self, *args, **options)
        self.world.step(f"after {name}", first, may_fail=False)
        return result

    return with_steps


for _name in (
    "add_new",
    "cursor",
    "get",
    "unfinished",
    "start_try",
    "leave",
    "start_move",
    "start_undo",
    "set_state",
    "moving_is_on",
    "forget_try",
    "next_new",
    "last_judged",
    "lists",
):
    setattr(SteppedDatabase, _name, _stepped(_name))


@pytest.fixture
def open_umask():
    """The worst case for file permissions."""
    before = os.umask(0)
    yield
    os.umask(before)


def check_files(folder):
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for file in folder.iterdir():
        assert stat.S_IMODE(file.stat().st_mode) == 0o600, file.name
        assert SECRET.encode() not in file.read_bytes(), file.name


def settle(world):
    """Everything works again. A few rounds later, nothing may be left open."""
    world.chance = dict.fromkeys(world.chance, 0.0)
    world.model_up = True
    while world.late:
        world.late.pop(0)()
    db, app = world.open()
    for _ in range(MAX_TRIES + 2):
        app.check_mail()
    records = {message_id: db.get(message_id) for message_id in world.raw}
    return db, app, {i: record for i, record in records.items() if record}


def check_settled(world, app, records, *, strict):
    for message_id, record in records.items():
        assert record.state in (State.LEFT, State.MOVED, State.UNDONE), message_id
        if world.moved[message_id]:
            assert record.move_started_at, f"{message_id}: moved without a record"
        if record.reason == GAVE_UP.reason:
            why = world.causes[message_id] - {"outage"}
            assert why, f"{message_id}: a model outage became final"
        labels = world.labels.get(message_id)
        if message_id in world.touched or not strict:
            continue
        original = world.original[message_id]
        if record.state is State.MOVED:
            assert labels == original - {INBOX} | {APP_LABEL}, message_id
        else:
            assert labels == original, f"{message_id}: {record}"


def check_undo(world, app, message_id):
    """Undo twice, and compare with what the user would expect."""
    before = frozenset(world.labels.get(message_id, ()))
    # After a crash, the app can't know whether its request was sent.
    may_have_moved = look_up(world.folder, message_id)[2]
    results = [world.undo(app, message_id) for _ in range(2)]
    after = frozenset(world.labels.get(message_id, ()))
    if not may_have_moved:
        assert not world.sent_moves[message_id]
        assert after == before
        assert results[0] is not Undo.FAILED
    elif message_id not in world.labels:
        assert results == [Undo.GONE] * 2
    elif before & {TRASH, SPAM}:
        assert after == before  # what the user did since stays
    else:
        assert results == [Undo.IN_INBOX] * 2
        assert after == before - {APP_LABEL} | {INBOX}
        if message_id not in world.touched:
            assert after == world.original[message_id]


def run_history(tmp_path, seed, chances, *, late=False, length=25):
    world = World(tmp_path / "app", seed)
    world.allow_late = late
    world.run_app("check")  # the first start, which judges nothing
    world.switch(True)
    for _ in range(length):
        world.chance.update(chances)
        action = world.random.choices(
            ["arrive", "check", "undo", "user", "model", "setting"],
            [6, 8, 3, 3 if chances["user"] else 0, 1, 1],
        )[0]
        if action == "arrive":
            kind = world.random.choice([JUNK, JUNK, JUNK, GOOD, ODD, BROKEN])
            # Each is its own object, so that the judge knows which one it got.
            world.arrive(kind + str(len(world.raw)).encode())
        elif action == "user":
            world.user_acts()
        elif action == "model":
            world.model_up = not world.model_up
        elif action == "setting":
            world.switch(not world.moving_on)
        else:
            world.run_app(action)
        check_files(world.folder)
    db, app, records = settle(world)
    try:
        assert all(
            message_id in records
            for message_id, labels in world.labels.items()
            if INBOX in labels and message_id not in world.put_in
        ), "an email in the inbox was missed"
        check_settled(world, app, records, strict=not late)
        for message_id in records:
            check_undo(world, app, message_id)
        # Nothing that was undone is filtered again, also if all of it is listed again.
        undone = {i: set(labels) for i, labels in world.labels.items()}
        world.switch(True)
        world.arrivals += list(world.labels)
        for _ in range(MAX_TRIES + 1):
            app.check_mail()
        for message_id, record in records.items():
            if message_id in world.labels:
                assert world.labels[message_id] == undone[message_id], record
        assert world.problems == []
    finally:
        db.close()
    return world


HISTORIES = {
    "failures": {"error": 0.04, "crash": 0.0, "user": 0.0, "copy": 0.0},
    "crashes": {"error": 0.0, "crash": 0.05, "user": 0.0, "copy": 0.0},
    "user": {"error": 0.0, "crash": 0.0, "user": 0.06, "copy": 0.0},
    "two copies": {"error": 0.0, "crash": 0.0, "user": 0.0, "copy": 0.1},
    "everything": {"error": 0.03, "crash": 0.02, "user": 0.03, "copy": 0.05},
}


@pytest.mark.parametrize("late", [False, True], ids=["", "late writes"])
@pytest.mark.parametrize("kind", HISTORIES)
def test_random_histories(tmp_path, kind, late, caplog, open_umask):
    if late and not HISTORIES[kind]["error"]:
        pytest.skip("only a failed write can take effect late")
    caplog.set_level(logging.DEBUG)
    total = Counter()
    for seed in range(int(os.environ.get("HISTORIES", "40"))):
        try:
            world = run_history(tmp_path / str(seed), seed, HISTORIES[kind], late=late)
        except AssertionError as error:
            raise AssertionError(
                f"{kind}, late={late}, seed {seed}: {error}"
            ) from error
        total["moved"] += sum(world.moved.values())
        total["asked"] += len(world.asked_undo)
    assert total["moved"] and total["asked"]  # the histories did test something
    assert SECRET not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


# The interface and the setting


def test_no_code_goes_around_the_label_check():
    """Only mailbox.py may use the functions that take a label."""
    for file in (REPO / "inbox_guard").glob("*.py"):
        used = {
            node.attr
            for node in ast.walk(ast.parse(file.read_text()))
            if isinstance(node, ast.Attribute)
        }
        assert not used & {"trash", "batchDelete", "sendmail", "send_message"}
        if file.name != "mailbox.py":
            assert not used & {"_write_labels", "_change_labels"}, file.name


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path / "app")
    made.run_app("check")  # the first start, which judges nothing
    yield made
    assert made.problems == []


def test_only_the_exact_setting_moves_anything(world):
    values = [None, "", 0, 1, "1", "on", "yes", "true", MOVING, MOVING_ON.encode()]
    values += [MOVING_ON[:-1], MOVING_ON + "\0", "\ufeff" + MOVING_ON, MOVING_ON * 2]
    values += [MOVING_ON.title(), MOVING_ON.replace(" ", "\u00a0")]
    db = sqlite3.connect(world.folder / database.FILE)
    for value in values:
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (MOVING, value))
        world.arrive(JUNK)
        world.run_app("check")
    with db:
        db.execute("DELETE FROM settings WHERE name = ?", (MOVING,))
        for name in (MOVING.upper(), MOVING + " "):
            db.execute("INSERT INTO settings VALUES (?, ?)", (name, MOVING_ON))
    db.close()
    world.arrive(JUNK)
    world.run_app("check")
    assert not world.sent_moves
    assert all(INBOX in labels for labels in world.labels.values())
    assert look_up(world.folder, "m0")[:2] == ("left", "filter")


def test_nothing_moves_after_the_user_switches_moving_off(world):
    """The app reads the setting before it waits for the lock and asks for the labels,
    and either can take long. The world checks the setting at the write itself."""
    world.switch(True)
    world.arrive(JUNK)
    db, app = world.open()
    read_labels = app._mailbox.labels

    def slow_labels(message_id):
        world.switch(False)
        return read_labels(message_id)

    app._mailbox.labels = slow_labels
    app.check_mail()
    db.close()
    broken, world.problems = world.problems, []
    assert broken == []
    assert world.labels["m0"] == world.original["m0"]


# What the user did by hand


def test_undo_never_touches_what_the_app_did_not_move(world):
    """Not even if the user gave it the app's label and archived it."""
    for raw in (JUNK, GOOD):  # watch-only mode
        world.arrive(raw)
    world.run_app("check")
    db, app = world.open()
    for message_id in ("m0", "m1", "unknown"):
        if message_id in world.labels:
            world.labels[message_id] = {APP_LABEL, "Work"}
        before = db.get(message_id)
        assert world.undo(app, message_id) is Undo.NOT_MOVED
        assert db.get(message_id) == before
    db.close()
    assert set(map(frozenset, world.labels.values())) == {
        frozenset([APP_LABEL, "Work"])
    }


@pytest.mark.parametrize("step", ["written", "before set_state"])
def test_an_email_put_back_by_hand_after_a_crash_is_not_moved_again(world, step):
    world.switch(True)
    world.arrive(JUNK)
    normal_step = world.step

    def crash(what, *args, **options):
        if what == step:
            raise Crash
        normal_step(what, *args, **options)

    world.step = crash
    world.run_app("check")
    world.step = normal_step
    assert world.labels["m0"] == {APP_LABEL, "UNREAD"}
    world.labels["m0"] = {INBOX, "UNREAD"}
    world.arrivals.append("m0")
    for _ in range(MAX_TRIES):
        world.run_app("check")
    assert world.moved["m0"] == 1
    assert world.labels["m0"] == {INBOX, "UNREAD"}


# Outages


def test_a_model_that_keeps_going_down_is_never_a_final_decision(world):
    """It is up when a round starts, and down when the email's turn comes.

    It is still down when the app checks it. If it were up again by then, the app
    couldn't tell this from an email that breaks the model. The try would count, and
    after 3 of them the email would stay in the inbox for good.
    """
    world.switch(True)
    world.arrive(JUNK)
    db, app = world.open()
    judge = app._filter

    def goes_down(raw):
        world.model_up = False
        return judge(raw)

    app._filter = goes_down
    for _ in range(MAX_TRIES + 2):
        world.model_up = True
        assert app.check_mail()[Outage.MODEL] == 1
    app._filter = judge
    world.model_up = True
    app.check_mail()
    record = db.get("m0")
    db.close()
    assert record.reason != GAVE_UP.reason
    assert record.state is State.MOVED


# The app's own filter, with a model that is slow, down or replies with nonsense

BODY = f"{SECRET} says hello to everybody who reads this made-up letter today. " * 3
SENDER = f"From: {SECRET}@example.com\n"
ODD_EMAILS = {
    "nothing at all": b"",
    "only a line end": b"\r\n",
    "no headers": f"\n{BODY}".encode(),
    "no From": f"Subject: {SECRET}\n\n{BODY}".encode(),
    "no Subject": f"{SENDER}\n{BODY}".encode(),
    "empty body": f"{SENDER}Subject: {SECRET}\n\n".encode(),
    "unknown charset": (
        f"{SENDER}Content-Type: text/plain; charset=made-up\n\n{BODY}".encode()
    ),
    "null in charset": (
        f'{SENDER}Content-Type: text/plain; charset="a\0b"\n\n{BODY}'.encode()
    ),
    "broken encoded word": f"{SENDER}Subject: =?x?b?{SECRET}?=\n\n{BODY}".encode(),
    "broken base64": f"{SENDER}Content-Transfer-Encoding: base64\n\n%{BODY}".encode(),
    "wrong bytes": SENDER.encode() + b"Subject: \xff\xfe\x80\n\n\xc3\x28" * 40,
    "no end to its parts": (
        f"{SENDER}Content-Type: multipart/mixed; boundary=x\n\n--x\n\n{BODY}".encode()
    ),
}
CLEAR_JUNK = {
    "logprobs": [
        {
            "token": local_model.JUNK,
            "top_logprobs": [
                {"token": local_model.JUNK, "logprob": -0.01},
                {"token": local_model.WANTED, "logprob": -9.0},
            ],
        }
    ]
}


class Ollama:
    """Stands in for the request, so no socket is opened."""

    def __init__(self):
        self.reply = CLEAR_JUNK

    def __call__(self, method, path, body=None):
        if isinstance(self.reply, Problem):
            raise ModelError(self.reply)
        if path == "/api/tags":
            model = {"name": local_model.MODEL, "digest": local_model.DIGEST}
            return {"models": [model]}
        return self.reply


@pytest.fixture
def ollama(monkeypatch):
    fake = Ollama()
    monkeypatch.setattr(local_model, "_request", fake)
    return fake


@pytest.fixture
def real_filter(world, ollama):
    world.switch(True)
    db = Database(world.folder)
    yield db, Guard(SimulatedGmail(world), db)
    db.close()


def test_odd_emails_end_without_harm(world, real_filter, caplog):
    caplog.set_level(logging.DEBUG)
    world.may_move = b""  # any of these
    db, app = real_filter
    for raw in ODD_EMAILS.values():
        world.arrive(raw)
    world.arrive(f"{SENDER}Subject: x\n\n{BODY}".encode())
    last = f"m{len(ODD_EMAILS)}"
    assert Outage.MODEL not in app.check_mail()
    assert db.get(last).state is State.MOVED  # none of them held up the last one
    for _ in range(MAX_TRIES):
        app.check_mail()
    assert db.unfinished() == []
    for message_id in world.raw:
        check_undo(world, app, message_id)
        assert world.labels[message_id] == world.original[message_id]
    assert SECRET not in caplog.text
    check_files(world.folder)


@pytest.mark.parametrize(
    "reply",
    [
        Problem.UNREACHABLE,  # also what a slow model gives
        Problem.UNREADABLE,
        Problem.OTHER_VERSION,
        {},
        {"error": SECRET},
        {"logprobs": SECRET},
        {"logprobs": [{"token": local_model.JUNK, "top_logprobs": []}]},
        {
            "logprobs": [
                {
                    "token": local_model.JUNK,
                    "top_logprobs": [
                        {"token": local_model.JUNK, "logprob": float("nan")}
                    ],
                }
            ]
        },
    ],
    ids=str,
)
def test_a_model_that_is_down_slow_or_talks_nonsense(
    world, real_filter, ollama, reply, caplog
):
    caplog.set_level(logging.DEBUG)
    raw = JUNK + BODY.encode()
    db, app = real_filter
    ollama.reply = reply
    for _ in range(3):
        world.arrive(raw)
    for _ in range(MAX_TRIES + 3):
        seen = app.check_mail()
    assert seen[Outage.MODEL] == 1
    assert {record.state for record in db.unfinished()} == {State.WAITING}
    assert len(db.unfinished()) == 3
    assert not world.sent_moves
    ollama.reply = CLEAR_JUNK
    app.check_mail()
    assert {db.get(i).state for i in world.raw} == {State.MOVED}
    assert SECRET not in caplog.text


# Two copies of the app, as real threads and real programs


def test_many_copies_can_start_at_the_same_moment(tmp_path):
    problems = []

    def start(folder, together):
        try:
            together.wait()
            db = Database(folder)
            db.add_new(["m1", f"t{threading.get_ident()}"], "1")
            db.close()
        except Exception as error:
            problems.append(repr(error))

    for turn in range(10):
        together = threading.Barrier(6)
        threads = [
            threading.Thread(target=start, args=(tmp_path / str(turn), together))
            for _ in range(6)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        db = Database(tmp_path / str(turn))
        assert len(db.unfinished()) == 7
        db.close()
    assert problems == []


class SharedGmail(Mailbox):
    """A mailbox in a file, so that several programs can use it."""

    def __init__(self, file, folder):
        self.db = sqlite3.connect(file, timeout=30, isolation_level=None)
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS mail (number INTEGER PRIMARY KEY, id UNIQUE, "
            "raw, inbox INTEGER DEFAULT 1, app INTEGER DEFAULT 0, "
            "moves INTEGER DEFAULT 0);"
            "CREATE TABLE IF NOT EXISTS problems (text)"
        )
        self.folder = folder

    def delivered(self, cursor):
        rows = self.db.execute(
            "SELECT number, id FROM mail WHERE inbox AND number > ? ORDER BY number",
            (int(cursor or 0),),
        ).fetchall()
        cursor = str(rows[-1][0] if rows else cursor or 0)
        return Listing([row[1] for row in rows], cursor, False)

    def read(self, message_id):
        return self.db.execute(
            "SELECT raw FROM mail WHERE id = ?", (message_id,)
        ).fetchone()[0]

    def labels(self, message_id):
        inbox, app = self.db.execute(
            "SELECT inbox, app FROM mail WHERE id = ?", (message_id,)
        ).fetchone()
        return frozenset([INBOX] * inbox + [APP_LABEL] * app)

    def _write_labels(self, message_id, *, add, remove):
        state, verdict, move_started, undo_started = look_up(self.folder, message_id)
        moving = add == APP_LABEL
        wanted = ("moving", "filter") if moving else ("undoing", "filter")
        if (state, verdict) != wanted or not move_started or moving and undo_started:
            self.problem(f"{message_id}: wrote {add} in state {state}, {verdict}")
        time.sleep(random.random() / 200)  # a kill can hit here
        self.db.execute(
            "UPDATE mail SET inbox = ?, app = ?, moves = moves + ? WHERE id = ?",
            (not moving, moving, moving, message_id),
        )
        time.sleep(random.random() / 200)  # or here

    def problem(self, text):
        self.db.execute("INSERT INTO problems VALUES (?)", (text,))


def judge_simply(raw):
    time.sleep(random.random() / 500)
    return VERDICTS[raw]


def app_program(file, folder):
    """A copy of the app that checks mail and undoes at random until it is killed."""
    gmail = SharedGmail(file, folder)
    try:
        db = Database(folder)
        app = Guard(gmail, db, judge_simply, lambda: True)
        while True:
            app.check_mail()
            count = gmail.db.execute("SELECT count(*) FROM mail").fetchone()[0]
            number = random.randrange(count) if count else 0
            if number % 5:  # some are left alone, so that a few stay moved
                app.undo(f"m{number}")
    except Exception as error:
        gmail.problem(f"a copy stopped: {error!r}")


def test_programs_that_run_together_and_are_killed_at_any_moment(tmp_path):
    file, folder = tmp_path / "gmail.sqlite3", tmp_path / "app"
    Database(folder).close()
    switch_moving(folder, True)
    gmail = SharedGmail(file, folder)
    spawn = multiprocessing.get_context("spawn")

    def start():
        program = spawn.Process(target=app_program, args=(file, folder), daemon=True)
        program.start()
        return program

    programs = [start() for _ in range(3)]
    kills = 0
    try:
        end = time.monotonic() + float(os.environ.get("KILL_SECONDS", "10"))
        while time.monotonic() < end:
            for _ in range(3):
                number = gmail.db.execute("SELECT count(*) FROM mail").fetchone()[0]
                raw = JUNK if random.random() < 0.8 else GOOD
                gmail.db.execute(
                    "INSERT INTO mail (id, raw) VALUES (?, ?)", (f"m{number}", raw)
                )
            time.sleep(0.2 + random.random() / 2)
            which = random.randrange(3)
            programs[which].kill()
            programs[which].join()
            kills += 1
            programs[which] = start()
    finally:
        for program in programs:
            program.kill()
            program.join()
    db = Database(folder)
    app = Guard(gmail, db, VERDICTS.get, lambda: True)
    for _ in range(MAX_TRIES + 2):
        app.check_mail()
    problems = gmail.db.execute("SELECT text FROM problems").fetchall()
    mail = gmail.db.execute("SELECT id, raw, inbox, app, moves FROM mail").fetchall()
    seen = Counter()
    for message_id, raw, inbox, labelled, moves in mail:
        record = db.get(message_id)
        seen[record.state] += 1
        assert (inbox, labelled) == ((0, 1) if record.state == "moved" else (1, 0))
        assert moves <= (raw == JUNK)  # at most once, and never a good one
        app.undo(message_id)
        assert gmail.labels(message_id) == {INBOX}
    integrity = db._db.execute("PRAGMA integrity_check").fetchone()
    db.close()
    gmail.db.close()
    assert problems == []
    assert integrity == ("ok",)
    assert set(seen) <= {State.MOVED, State.LEFT, State.UNDONE}
    assert seen[State.MOVED] and seen[State.UNDONE] and kills > 5, (seen, kills)
