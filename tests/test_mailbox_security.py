"""Attacks on the guard, its database and the mailbox interface. Made-up mail only."""

import logging
import os
import random
import sqlite3
import stat
import threading
import traceback

import pytest

from inbox_guard import database
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.guard import ODD_ID, Guard, Outage, Undo
from inbox_guard.mailbox import (
    APP_LABEL,
    INBOX,
    TRASH,
    ForbiddenLabel,
    Listing,
    MailboxError,
)
from tests.fake_mailbox import FakeMailbox

FILTERED = Decision(Verdict.FILTER, "looks like junk")
SECRET = "SECRETWORD"


@pytest.fixture
def db():
    opened = Database()
    opened.add_new([], "0:0")  # as after the first start
    yield opened
    opened.close()


def switch_on(db, value=MOVING_ON):
    with db._db:
        db._db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (MOVING, value))


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


# 1. Labels


class Posing(str):
    """Text that says TRASH, but claims to be equal to INBOX."""

    def __hash__(self):
        return hash(INBOX)

    def __eq__(self, other):
        return True


@pytest.mark.parametrize(
    "label",
    [Posing(TRASH), "INB\u041eX", "inbox", "INBOX ", "Inbox guard\u200b", ("INBOX",)],
)
def test_a_posing_label_is_refused(label):
    mailbox = FakeMailbox()
    mailbox.arrive("m1")
    for change in (
        {"add": label, "remove": INBOX},
        {"add": APP_LABEL, "remove": label},
    ):
        try:
            mailbox._change_labels("m1", **change)
        except (ForbiddenLabel, TypeError):
            continue
        written = {str.__str__(w) for call in mailbox.writes() for w in call[1:]}
        assert written <= {INBOX, APP_LABEL}


def test_a_client_cannot_replace_the_label_check():
    class Mixin:
        def _change_labels(self, message_id, *, add, remove):
            self._write_labels(message_id, add=TRASH, remove=INBOX)

    with pytest.raises(TypeError):

        class Mixed(Mixin, FakeMailbox):
            pass

    with pytest.raises(TypeError):

        class Client(FakeMailbox):
            def move_out_of_inbox(self, message_id):
                self._write_labels(message_id, add=TRASH, remove=INBOX)


@pytest.mark.parametrize("bad", ["m1/trash", "../m1", "m1?x=1", "m1\nfake: moved", ""])
def test_an_odd_message_id_never_reaches_a_request_or_a_log(db, caplog, bad):
    caplog.set_level(logging.INFO)
    switch_on(db)
    mailbox = FakeMailbox()
    mailbox.arrive(bad)
    Guard(mailbox, db, lambda _: FILTERED, lambda: True).check_mail()
    assert {call[0] for call in mailbox.calls} == {"delivered"}
    assert Guard(mailbox, db).undo(bad) is Undo.NOT_MOVED
    assert "fake: moved" not in caplog.text


# 2. Watch-only


@pytest.mark.parametrize(
    "schema",
    [
        "CREATE TABLE settings (name TEXT, value TEXT COLLATE NOCASE)",
        "CREATE TABLE settings (name TEXT COLLATE NOCASE, value BLOB)",
        "CREATE TABLE settings (other TEXT)",
        "CREATE VIEW settings AS SELECT 1 AS name, 2 AS value",
    ],
)
def test_a_replaced_table_does_not_switch_moving_on(tmp_path, schema):
    folder = tmp_path / "app"
    folder.mkdir()
    other = sqlite3.connect(folder / database.FILE)
    other.execute(schema)
    other.execute(f"PRAGMA user_version = {database.VERSION}")
    if "value" in schema and "TABLE" in schema:
        other.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON.upper()))
    other.commit()
    other.close()
    db = Database()
    assert not db.moving_is_on()
    db.close()


def test_a_damaged_database_moves_nothing(tmp_path):
    db = Database()
    switch_on(db)
    db.add_new([f"m{i}" for i in range(150)], "0:0")
    with db._db:  # so that a round has little to do
        db._db.execute("UPDATE messages SET state = 'left' WHERE number > 3")
    db.close()
    path = tmp_path / "app" / database.FILE
    good = path.read_bytes()
    for start in range(0, len(good), 2048):
        path.write_bytes(good[:start] + b"\xa5" * 700 + good[start + 700 :])
        mailbox = FakeMailbox()
        mailbox.arrive("m1")
        try:
            db = Database()
        except sqlite3.Error:
            continue
        Guard(mailbox, db, lambda _: FILTERED, lambda: True).check_mail()
        if mailbox.writes():  # then the user can still undo it
            assert db.get("m1").move_started_at
        db.close()


def test_watch_only_switched_on_just_before_the_move_is_respected(db):
    switch_on(db)
    mailbox = FakeMailbox()
    mailbox.arrive("m1")
    mailbox.during["labels"] = lambda: switch_on(db, "off")
    Guard(mailbox, db, lambda _: FILTERED, lambda: True).check_mail()
    assert mailbox.writes() == []


# 3. Email content

HOSTILE = [
    b"",
    b"\x00" * 50,
    b"From: SECRETWORD@example.com\nSubject: SECRETWORD\n\nSECRETWORD " * 40,
    b"Subject: =?utf-8?b?SECRETWORD\xff?=\nContent-Type: multipart/mixed\n\nSECRETWORD",
    b"Content-Type: text/html; charset=SECRETWORD\n\n<script>SECRETWORD</script>"
    + b"<b>made up words</b>" * 90,
    b'From: "SECRETWORD" <\'; DROP TABLE messages; --@example.com>\n\nSECRETWORD',
    b"Content-Type: multipart/mixed; boundary=a\n\n"
    + b"--a\nContent-Type: message/rfc822\n\n" * 300
    + b"SECRETWORD",
]


def test_no_email_text_is_kept_by_the_real_steps(db, tmp_path, caplog, capfd, recwarn):
    caplog.set_level(1)
    switch_on(db)
    db.add_address("blocked", "blocked@example.com")
    mailbox = FakeMailbox()
    for number, raw in enumerate(HOSTILE):
        mailbox.arrive(f"m{number}", raw)
    guard = Guard(mailbox, db, model_works=lambda: True)
    for _ in range(10):
        guard.check_mail()
    assert db.unfinished() == []
    kept = "".join(
        file.read_bytes().decode("latin-1") for file in (tmp_path / "app").iterdir()
    )
    kept += (
        caplog.text + "".join(capfd.readouterr()) + str([w.message for w in recwarn])
    )
    kept += (
        repr(guard) + repr(db) + repr([db.get(f"m{i}") for i in range(len(HOSTILE))])
    )
    assert SECRET not in kept


def test_a_stop_during_error_handling_shows_no_email_text(db, monkeypatch):
    """Ctrl-C while the guard handles a step's error, such as while the database is
    locked. Python prints the original error along with it."""

    def broken(raw):
        raise ValueError(f"can't read {raw!r}")

    mailbox = FakeMailbox()
    mailbox.arrive("m1", b"Subject: SECRETWORD\n\n")
    get = db.get

    def stopped(message_id):
        monkeypatch.setattr(db, "get", get)
        raise KeyboardInterrupt

    monkeypatch.setattr(db, "get", stopped)
    with pytest.raises(KeyboardInterrupt) as caught:
        Guard(mailbox, db, broken, lambda: True).check_mail()
    shown = "".join(traceback.format_exception(caught.value))
    assert SECRET not in shown


# 4. Files


@pytest.mark.parametrize("mask", [0, 0o022, 0o077, 0o277, 0o777])
def test_an_odd_umask(tmp_path, mask):
    old = os.umask(mask)
    try:
        folder = tmp_path / "app"
        Database(folder).close()
    finally:
        os.umask(old)
    assert mode(folder) == 0o700
    assert {mode(file) for file in folder.iterdir()} == {0o600}


@pytest.mark.parametrize(
    "name", [database.FILE, database.CHANGE_LOCK, database.ROUND_LOCK]
)
def test_a_symlink_in_place_of_a_file_is_refused(tmp_path, name):
    folder = tmp_path / "app"
    folder.mkdir()
    target = tmp_path / "elsewhere"
    target.touch()
    target.chmod(0o644)
    (folder / name).symlink_to(target)
    with pytest.raises((OSError, sqlite3.Error)):
        Database(folder).close()
    assert target.read_bytes() == b""
    assert mode(target) == 0o644


def test_a_symlink_in_place_of_a_side_file_is_refused(tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / (database.FILE + "-journal")).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        Database(folder)


def test_a_symlink_in_place_of_the_folder_is_refused(tmp_path):
    target = tmp_path / "shared"
    target.mkdir()
    target.chmod(0o755)
    (tmp_path / "app").symlink_to(target)
    with pytest.raises(OSError):
        Database(tmp_path / "app").close()
    assert mode(target) == 0o755


# 5. Stopping the guard


def test_ids_and_addresses_are_not_sql(db):
    evil = "x'); DROP TABLE messages; --"
    assert db.add_new([evil], evil) == 1
    assert db.get(evil) is None
    assert db.cursor() == evil
    with pytest.raises(ValueError):
        db.add_address("blocked", evil)
    db.add_address("blocked", "a'--@example.com")
    assert db.lists().blocked == {"a'--@example.com"}


@pytest.mark.parametrize("bad", ["m\udcff", None, ["m"], "m" * 65])
def test_one_odd_id_does_not_block_all_others(db, bad):
    mailbox = FakeMailbox()
    mailbox.arrive("good")
    mailbox.delivered = lambda cursor: Listing([bad, "good"], "1", False)
    seen = Guard(mailbox, db, lambda _: FILTERED, lambda: True).check_mail()
    assert seen[ODD_ID] == 1
    assert db.get("good") is not None


def test_a_flood_of_broken_emails_costs_few_model_checks(db):
    probes = []

    def broken(raw):
        raise ValueError

    mailbox = FakeMailbox()
    for number in range(40):
        mailbox.arrive(f"m{number}")
    guard = Guard(mailbox, db, broken, lambda: probes.append(1) or True)
    for _ in range(4):
        guard.check_mail()
    assert db.unfinished() == []
    assert len(probes) <= 4


def test_new_mail_is_judged_during_a_flood_of_second_tries(db):
    """The list is made once a round, so new mail waits until all retries are done."""
    order = []

    def judge(raw):
        order.append(raw)
        if raw != b"good":
            raise ValueError
        return FILTERED

    mailbox = FakeMailbox()
    for number in range(15):
        mailbox.arrive(f"m{number}", b"bad")
    guard = Guard(mailbox, db, judge, lambda: True)
    guard.check_mail()
    order.clear()
    mailbox.during["read"] = lambda: mailbox.arrive("good", b"good")
    guard.check_mail()
    guard.check_mail()
    assert order.index(b"good") < 10


def test_one_bad_address_in_the_database_does_not_give_up_all_mail(db):
    db._db.execute("INSERT INTO addresses VALUES ('kept', 'not an address')")
    db._db.commit()
    mailbox = FakeMailbox()
    mailbox.arrive("m1")
    guard = Guard(mailbox, db, model_works=lambda: True)
    seen = [guard.check_mail() for _ in range(4)]
    assert any(Outage.DATABASE in round_ for round_ in seen)
    assert db.get("m1").state is State.WAITING


def test_a_mailbox_that_limits_reading_costs_no_email_its_check(db):
    """A flood can use up Gmail's quota. Listing can still work then."""
    mailbox = FakeMailbox()
    mailbox.arrive("m1")
    mailbox.fail("read", error=MailboxError("too many requests"), times=3)
    guard = Guard(mailbox, db, lambda _: FILTERED, lambda: True)
    for _ in range(4):
        guard.check_mail()
    assert db.get("m1").verdict == "filter"


def test_mail_found_by_time_is_never_moved(tmp_path):
    """Random rounds with gaps in the history, errors and crashes."""

    class Crash(BaseException):
        pass

    for seed in range(15):
        rnd = random.Random(seed)
        folder = tmp_path / str(seed)
        db, mailbox, rescued = Database(folder), FakeMailbox(), set()
        switch_on(db)
        guard = Guard(mailbox, db, lambda _: FILTERED, lambda: True)
        guard.check_mail()
        for step in range(15):
            for number in range(rnd.randint(0, 3)):
                message_id = f"m{step}-{number}"
                if rnd.random() < 0.5:
                    mailbox.arrive_as_spam(message_id)
                    mailbox.user_adds(message_id, INBOX)
                    rescued.add(message_id)
                else:
                    mailbox.arrive(message_id)
            if rnd.random() < 0.5:
                mailbox.forget_history()
            if rescued and rnd.random() < 0.3:
                mailbox.user_adds(rnd.choice(sorted(rescued)), INBOX)
            method = rnd.choice(["read", "labels", "write"])
            if rnd.random() < 0.4:
                mailbox.fail(method, times=2)
            elif rnd.random() < 0.6:
                mailbox.fail(method, rnd.choice(["before", "after"]), Crash())
            try:
                guard.check_mail()
            except Crash:
                db.close()
                db = Database(folder)
                guard = Guard(mailbox, db, lambda _: FILTERED, lambda: True)
        db.close()
        assert not {write[0] for write in mailbox.writes()} & rescued


# 6. Undo


def test_a_stuck_program_does_not_block_an_undo_for_ever(db, tmp_path, monkeypatch):
    monkeypatch.setattr(database, "LOCKED_SECONDS", 0.2)
    folder = tmp_path / "app"
    other = Database(folder)
    guard_result = []

    def undo():
        mine = Database(folder)
        guard_result.append(Guard(FakeMailbox(), mine, None, None).undo("m1"))
        mine.close()

    with other.change_lock():
        thread = threading.Thread(target=undo, daemon=True)
        thread.start()
        thread.join(3)
        answered = bool(guard_result)
    thread.join(5)
    other.close()
    assert answered
    assert guard_result == [Undo.FAILED]


def test_a_stuck_program_costs_no_email_its_tries(db, tmp_path, monkeypatch):
    monkeypatch.setattr(database, "LOCKED_SECONDS", 0)
    switch_on(db)
    mailbox = FakeMailbox()
    mailbox.arrive("m1")
    guard = Guard(mailbox, db, lambda _: FILTERED, lambda: True)
    other = Database(tmp_path / "app")
    with other.change_lock():
        for _ in range(5):
            assert guard.check_mail()[Outage.BUSY] == 1
    other.close()
    assert db.get("m1").tries == 0
    guard.check_mail()
    assert mailbox.label_sets["m1"] == {APP_LABEL}


def test_a_database_deleted_while_running_moves_nothing(db, tmp_path):
    switch_on(db)
    mailbox = FakeMailbox()
    guard = Guard(mailbox, db, lambda _: FILTERED, lambda: True)
    guard.check_mail()
    mailbox.arrive("m1")
    (tmp_path / "app" / database.FILE).unlink()
    guard.check_mail()
    assert mailbox.writes() == []
