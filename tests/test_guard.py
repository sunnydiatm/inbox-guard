import logging
import sqlite3
import threading

import pytest

from inbox_guard import database, guard, local_model
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.guard import GAVE_UP, GONE, MAX_TRIES, Guard, Outage, Undo
from inbox_guard.mailbox import APP_LABEL, INBOX, SPAM, TRASH, MailboxError
from tests.fake_mailbox import FakeMailbox

JUNK = b"From: x@example.com\nSubject: SECRET junk\n\nSECRET\n"
GOOD = b"From: y@example.com\nSubject: SECRET hello\n\nSECRET\n"
BROKEN = b"broken SECRET"
FILTERED = Decision(Verdict.FILTER, "looks like junk")
KEPT = Decision(Verdict.KEEP, "looks good")


class Crash(BaseException):
    """The program dies here. Nothing in the app may catch it."""


def simple_filter(raw):
    if raw == BROKEN:
        raise ValueError(f"can't read {raw!r}")
    return FILTERED if raw == JUNK else KEPT


class App:
    """The guard with its database, which can be restarted."""

    def __init__(self):
        self.mailbox = FakeMailbox()
        self.filter = simple_filter
        self.model_works = True
        self.probes = 0
        self.start()

    def start(self):
        self.db = Database()
        self.guard = Guard(
            self.mailbox, self.db, lambda raw: self.filter(raw), self.probe
        )

    def restart(self):
        self.db.close()
        self.start()

    def probe(self):
        self.probes += 1
        return self.model_works

    def switch_moving_on(self):
        with self.db._db as connection:
            connection.execute(
                "INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON)
            )

    def state(self, message_id="m1"):
        return self.db.get(message_id).state

    def labels(self, message_id="m1"):
        return self.mailbox.label_sets[message_id]


@pytest.fixture
def watching():
    app = App()
    yield app
    app.db.close()


@pytest.fixture
def app(watching):
    watching.switch_moving_on()
    return watching


# Judging and moving


def test_watch_only_records_and_moves_nothing(watching):
    watching.mailbox.arrive("m1", JUNK)
    watching.guard.check_mail()
    record = watching.db.get("m1")
    assert (record.verdict, record.reason) == ("filter", FILTERED.reason)
    assert record.state is State.LEFT
    assert record.decided_at and not record.move_started_at
    assert watching.mailbox.writes() == []
    assert watching.guard.undo("m1") is Undo.NOT_MOVED


def test_only_a_clear_filter_is_moved(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.arrive("m2", GOOD)
    seen = app.guard.check_mail()
    assert app.labels("m1") == {APP_LABEL}
    assert app.labels("m2") == {INBOX}
    assert seen == {State.MOVED: 1, State.LEFT: 1}
    assert app.guard.check_mail() == {}


def test_an_email_judged_in_watch_only_is_not_moved_later(watching):
    watching.mailbox.arrive("m1", JUNK)
    watching.guard.check_mail()
    watching.switch_moving_on()
    watching.mailbox.oldest_cursor = 99  # everything is listed again
    watching.guard.check_mail()
    assert watching.labels() == {INBOX}


@pytest.mark.parametrize("label", [TRASH, SPAM, None, APP_LABEL])
def test_an_email_the_user_moved_while_it_was_judged_is_left_alone(app, label):
    app.mailbox.arrive("m1", JUNK)

    def user():
        app.mailbox.user_adds("m1", label or "Work")
        if label is None:
            app.mailbox.user_removes("m1", INBOX)

    app.mailbox.during["labels"] = user
    app.guard.check_mail()
    assert app.mailbox.writes() == []
    assert app.state() is State.LEFT


@pytest.mark.parametrize("method", ["read", "labels", "write"])
def test_an_email_deleted_meanwhile_is_settled(app, method):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.arrive("m2", JUNK)
    app.mailbox.during[method] = lambda: app.mailbox.delete_for_good("m1")
    app.guard.check_mail()
    assert app.state() is State.LEFT
    assert app.labels("m2") == {APP_LABEL}
    if method == "read":
        assert app.db.get("m1").reason == GONE.reason


def test_the_apps_own_filter_uses_the_lists_and_the_model_that_raises(monkeypatch):
    mailbox, db = FakeMailbox(), Database()
    db.add_address("blocked", "x@example.com")
    mailbox.arrive("m1", JUNK)
    mailbox.arrive("m2", b"Subject: hi\n\n" + b"a normal letter about the garden\n" * 5)
    seen = Guard(mailbox, db).check_mail()  # nothing listens on the model's port
    assert db.get("m1").reason == "on your block list"
    assert seen == {State.LEFT: 1, State.WAITING: 1}
    assert not guard.model_works()
    monkeypatch.setattr(local_model, "confidence", lambda text: None)
    assert guard.model_works()
    Guard(mailbox, db).check_mail()
    assert db.get("m2").reason == "no step was sure"
    db.close()


# Errors


def test_an_error_on_one_email_does_not_stop_the_others_and_ends(app):
    app.mailbox.arrive("m1", BROKEN)
    app.mailbox.arrive("m2", JUNK)
    for number in range(1, MAX_TRIES + 1):
        app.guard.check_mail()
        assert app.db.get("m1").tries == number
        assert app.labels("m2") == {APP_LABEL}
    record = app.db.get("m1")
    assert (record.state, record.reason) == (State.LEFT, GAVE_UP.reason)
    assert app.labels("m1") == {INBOX}
    app.guard.check_mail()
    assert app.mailbox.calls.count(("read", "m1")) == MAX_TRIES


def test_a_model_outage_is_never_a_final_decision(app):
    def off(raw):
        raise local_model.ModelError(local_model.Problem.UNREACHABLE)

    app.filter, app.model_works = off, False
    for number in range(3):
        app.mailbox.arrive(f"m{number}", JUNK)
    app.guard.check_mail()
    for _ in range(MAX_TRIES * 3):
        assert app.guard.check_mail() == {Outage.MODEL: 1}
    assert {record.tries for record in app.db.unfinished()} == {1}
    app.filter, app.model_works = simple_filter, True
    assert app.guard.check_mail() == {State.MOVED: 3}


def test_an_email_that_always_breaks_the_model_ends_and_blocks_no_other(app):
    def breaks(raw):
        if raw == BROKEN:
            app.model_works = False
            raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        return simple_filter(raw)

    app.filter = breaks
    app.mailbox.arrive("bad", BROKEN)
    for number in range(MAX_TRIES):
        app.model_works = True  # it has restarted meanwhile
        app.mailbox.arrive(f"m{number}", JUNK)
        app.guard.check_mail()
        assert app.state(f"m{number}") is State.MOVED
    assert app.db.get("bad").reason == GAVE_UP.reason


def test_a_mailbox_outage_costs_no_tries(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("read")
    app.guard.check_mail()
    app.mailbox.offline = True
    for _ in range(MAX_TRIES * 2):
        assert app.guard.check_mail() == {Outage.MAILBOX: 1}
    assert app.db.get("m1").tries == 1
    app.mailbox.offline = False
    app.guard.check_mail()
    assert app.state() is State.MOVED


def test_an_outage_that_begins_during_a_round_is_noticed(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("read")
    app.guard.check_mail()
    app.mailbox.arrive("m2", GOOD)
    app.mailbox.during["read"] = lambda: setattr(app.mailbox, "offline", True)
    seen = app.guard.check_mail()
    assert seen == {State.WAITING: 1, Outage.MAILBOX: 1}
    assert app.db.get("m1").tries == 1


def test_a_failed_move_that_did_not_take_effect_is_tried_again(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write")
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.WAITING)
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({APP_LABEL}, State.MOVED)


def test_a_move_that_always_fails_ends_in_the_inbox(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", times=99)
    for _ in range(MAX_TRIES + 2):
        app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.LEFT)
    assert len(app.mailbox.writes()) == MAX_TRIES


def test_a_failed_move_that_did_take_effect_is_recorded_as_moved(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", "after")
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({APP_LABEL}, State.MOVED)
    assert app.guard.undo("m1") is Undo.IN_INBOX
    assert app.labels() == {INBOX}


def test_a_move_that_takes_effect_late_can_be_undone(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write")
    app.guard.check_mail()
    app.mailbox.label_sets["m1"] = {APP_LABEL}
    app.guard.check_mail()
    assert app.state() is State.MOVED
    assert len(app.mailbox.writes()) == 1
    assert app.guard.undo("m1") is Undo.IN_INBOX


def test_a_move_whose_outcome_is_unknown_is_settled_later(app):
    app.mailbox.arrive("m1", JUNK)

    def offline():
        app.mailbox.offline = True

    app.mailbox.during["write"] = offline
    app.guard.check_mail()
    assert app.state() is State.MOVING
    app.mailbox.offline = False
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.LEFT)


def test_a_locked_database_moves_nothing(app, monkeypatch):
    monkeypatch.setattr(database, "LOCKED_SECONDS", 0)
    app.restart()
    app.mailbox.arrive("m1", JUNK)
    other = sqlite3.connect(database.FOLDER / database.FILE)
    other.execute("BEGIN IMMEDIATE")
    assert app.guard.check_mail() == {Outage.DATABASE: 1}
    other.rollback()

    def lock_and_filter(raw):
        other.execute("BEGIN IMMEDIATE")
        return FILTERED

    app.filter = lock_and_filter
    app.guard.check_mail()
    assert app.mailbox.writes() == []
    other.close()
    app.filter = simple_filter
    app.guard.check_mail()
    assert app.state() is State.MOVED


def test_a_database_that_is_locked_after_the_move_is_settled_later(app, monkeypatch):
    app.mailbox.arrive("m1", JUNK)

    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(app.db, "set_state", locked)
        app.guard.check_mail()
        assert (app.labels(), app.state()) == ({APP_LABEL}, State.MOVING)
    app.guard.check_mail()
    assert app.state() is State.MOVED


# Undo


@pytest.fixture
def moved(app):
    app.mailbox.arrive("m1", JUNK, labels=["UNREAD"])
    app.guard.check_mail()
    assert app.labels() == {APP_LABEL, "UNREAD"}
    return app


def test_undo_puts_it_back_for_good(moved):
    for _ in range(2):
        assert moved.guard.undo("m1") is Undo.IN_INBOX
        assert moved.labels() == {INBOX, "UNREAD"}
    assert len(moved.mailbox.writes()) == 2
    moved.mailbox.oldest_cursor = 99  # everything is listed again
    moved.restart()
    moved.guard.check_mail()
    assert moved.labels() == {INBOX, "UNREAD"}
    record = moved.db.get("m1")
    assert record.state is State.UNDONE
    assert record.move_started_at and record.undo_started_at


def test_only_what_the_app_moved_can_be_undone(app):
    app.mailbox.arrive("m1", GOOD)
    app.guard.check_mail()
    app.mailbox.user_adds("m1", APP_LABEL)
    app.mailbox.user_removes("m1", INBOX)
    assert app.guard.undo("m1") is Undo.NOT_MOVED
    assert app.guard.undo("unknown") is Undo.NOT_MOVED
    assert app.mailbox.writes() == []


@pytest.mark.parametrize(
    "now, result, after",
    [
        ({APP_LABEL, "Work"}, Undo.IN_INBOX, {INBOX, "Work"}),
        ({APP_LABEL, INBOX}, Undo.IN_INBOX, {INBOX}),
        ({INBOX}, Undo.IN_INBOX, {INBOX}),
        ({"Work"}, Undo.LEFT_ALONE, {"Work"}),
        ({APP_LABEL, TRASH}, Undo.LEFT_ALONE, {APP_LABEL, TRASH}),
        ({APP_LABEL, SPAM}, Undo.LEFT_ALONE, {APP_LABEL, SPAM}),
    ],
)
def test_undo_respects_what_the_user_did_meanwhile(moved, now, result, after):
    moved.mailbox.label_sets["m1"] = set(now)
    for _ in range(2):
        assert moved.guard.undo("m1") is result
        assert moved.labels() == after
    assert moved.state() is State.UNDONE


@pytest.mark.parametrize("method", ["labels", "write"])
def test_undo_of_a_deleted_email(moved, method):
    moved.mailbox.during[method] = lambda: moved.mailbox.delete_for_good("m1")
    assert moved.guard.undo("m1") is Undo.GONE
    assert moved.state() is State.UNDONE


@pytest.mark.parametrize("method", ["labels", "write"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_an_undo_that_fails_is_finished_later(moved, method, when):
    moved.mailbox.fail(method, when)
    assert moved.guard.undo("m1") is Undo.FAILED
    moved.guard.check_mail()
    assert (moved.labels(), moved.state()) == ({INBOX, "UNREAD"}, State.UNDONE)


def test_an_undo_during_the_next_try_wins(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write")
    app.guard.check_mail()
    app.mailbox.during["read"] = lambda: app.guard.undo("m1")
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.UNDONE)


def test_an_undo_waits_for_a_move_that_is_under_way(app):
    app.mailbox.arrive("m1", JUNK)
    results, threads = [], []

    def undo():
        db = Database()
        results.append(Guard(app.mailbox, db).undo("m1"))
        db.close()

    def start_undo():
        threads.append(threading.Thread(target=undo))
        threads[0].start()
        threads[0].join(0.2)
        assert threads[0].is_alive()

    app.mailbox.during["write"] = start_undo
    app.guard.check_mail()
    threads[0].join(10)
    assert results == [Undo.IN_INBOX]
    assert (app.labels(), app.state()) == ({INBOX}, State.UNDONE)


# Crashes

DATABASE_STEPS = ("add_new", "start_try", "leave", "start_move", "start_undo")
MAILBOX_STEPS = ("inbox_ids", "read", "labels", "_write_labels")


def crash_at(app, step, monkeypatch):
    """Die at the given point. Each method has one before and one after its effect."""
    points = iter(range(10**6))

    def wrap(owner, name):
        original = getattr(owner, name)

        def wrapped(*args, **kwargs):
            if next(points) == step:
                raise Crash
            result = original(*args, **kwargs)
            if next(points) == step:
                raise Crash
            return result

        monkeypatch.setattr(owner, name, wrapped)

    for name in (*DATABASE_STEPS, "set_state"):
        wrap(app.db, name)
    for name in MAILBOX_STEPS:
        wrap(app.mailbox, name)
    wrap(app, "filter")


def crash_everywhere(app, action, prepare):
    """Run the action once for each point, with a fresh message, and yield after it."""
    for step in range(100):
        message_id = f"m{step}"
        prepare(message_id)
        with pytest.MonkeyPatch.context() as patch:
            crash_at(app, step, patch)
            try:
                action(message_id)
            except Crash:
                pass
            else:
                assert step >= 10  # it did pass a good number of points
                return
        app.restart()
        yield message_id
    raise AssertionError("it never got to the end")


def test_a_crash_at_any_step_of_a_move(app):
    ends = set()
    for message_id in crash_everywhere(
        app,
        lambda _: app.guard.check_mail(),
        lambda message_id: app.mailbox.arrive(message_id, JUNK),
    ):
        # Whatever has been moved can be undone, even before the next round.
        record = app.db.get(message_id)
        if INBOX not in app.labels(message_id):
            assert record.move_started_at
        app.guard.check_mail()
        state, labels = app.state(message_id), app.labels(message_id)
        assert (state, labels) in (
            (State.MOVED, {APP_LABEL}),
            (State.LEFT, {INBOX}),
        )
        ends.add(state)
        if state is State.MOVED:
            assert app.guard.undo(message_id) is Undo.IN_INBOX
        app.guard.check_mail()
        assert app.labels(message_id) == {INBOX}
    assert ends == {State.MOVED, State.LEFT}


def test_an_undo_right_after_a_crash_at_any_step_of_a_move(app):
    for message_id in crash_everywhere(
        app,
        lambda _: app.guard.check_mail(),
        lambda message_id: app.mailbox.arrive(message_id, JUNK),
    ):
        was_moved = INBOX not in app.labels(message_id)
        result = app.guard.undo(message_id)
        assert result is Undo.IN_INBOX if was_moved else result is not Undo.FAILED
        assert app.labels(message_id) == {INBOX}
        app.guard.check_mail()
        if result is Undo.IN_INBOX:
            assert app.labels(message_id) == {INBOX}


def test_a_crash_at_any_step_of_an_undo(app):
    def prepare(message_id):
        app.mailbox.arrive(message_id, JUNK, labels=["UNREAD"])
        app.guard.check_mail()
        assert app.state(message_id) is State.MOVED

    def undo_and_check(message_id):
        app.guard.undo(message_id)
        app.guard.check_mail()

    for message_id in crash_everywhere(app, undo_and_check, prepare):
        app.guard.check_mail()
        if app.state(message_id) is State.MOVED:  # it died before it was recorded
            assert app.guard.undo(message_id) is Undo.IN_INBOX
        assert app.state(message_id) is State.UNDONE
        assert app.labels(message_id) == {INBOX, "UNREAD"}


def test_an_email_that_always_crashes_the_program_is_given_up(app):
    def crash(raw):
        raise Crash

    app.filter = crash
    app.mailbox.arrive("m1", BROKEN)
    for _ in range(MAX_TRIES):
        with pytest.raises(Crash):
            app.guard.check_mail()
        app.restart()
    app.guard.check_mail()
    assert app.db.get("m1").reason == GAVE_UP.reason
    assert app.labels() == {INBOX}


def test_an_interrupted_move_is_not_repeated_in_watch_only(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", error=Crash())
    with pytest.raises(Crash):
        app.guard.check_mail()
    app.restart()
    app.db._db.execute("DELETE FROM settings WHERE name = ?", (MOVING,))
    app.db._db.commit()
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.LEFT)


# Privacy


def test_no_log_or_decision_holds_email_text(app, caplog):
    caplog.set_level(logging.DEBUG)
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.arrive("m2", BROKEN)
    app.mailbox.arrive("m3", GOOD)
    app.mailbox.fail("labels", error=MailboxError("SECRET"))
    for _ in range(MAX_TRIES + 1):
        app.guard.check_mail()
    app.mailbox.fail("write", error=MailboxError("SECRET"))
    assert app.guard.undo("m1") is Undo.FAILED
    app.mailbox.fail("inbox_ids", error=ValueError("SECRET"))
    app.guard.check_mail()
    assert "m1: filter, moved" in caplog.text
    assert "SECRET" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
    app.db.close()
    for file in database.FOLDER.iterdir():
        content = file.read_bytes()
        assert b"SECRET" not in content and b"example.com" not in content
