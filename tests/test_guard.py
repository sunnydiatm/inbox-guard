import logging
import sqlite3
import threading

import pytest

from inbox_guard import database, guard, local_model
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.guard import (
    GAVE_UP,
    GONE,
    MAX_TRIES,
    MODEL_CHECKS,
    Guard,
    Outage,
    Undo,
)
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

    def __init__(self, old_email=None):
        self.mailbox = FakeMailbox()
        if old_email:
            self.mailbox.arrive("old", old_email)
            self.mailbox.now += 1
        self.filter = simple_filter
        self.model_works = True
        self.probes = 0
        self.start()
        self.guard.check_mail()  # the first start, which judges nothing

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

    def switch_moving_off(self):
        with self.db._db as connection:
            connection.execute("DELETE FROM settings WHERE name = ?", (MOVING,))

    def state(self, message_id="m1"):
        return self.db.get(message_id).state

    def labels(self, message_id="m1"):
        return self.mailbox.label_sets[message_id]


def list_everything_again(app):
    app.db.add_new([], "0:0")


@pytest.fixture
def watching():
    app = App()
    yield app
    app.db.close()


@pytest.fixture
def app(watching):
    watching.switch_moving_on()
    return watching


# What counts as new


def test_mail_from_before_the_first_start_is_never_judged():
    app = App(JUNK)
    app.switch_moving_on()
    assert app.guard.check_mail() == {}
    app.mailbox.now += 1
    app.mailbox.forget_history()
    app.mailbox.arrive("new", JUNK)
    assert app.guard.check_mail() == {State.LEFT: 1}  # after a gap, nothing is moved
    assert app.db.get("old") is None
    app.db.close()


@pytest.mark.parametrize("expired", [False, True])
def test_mail_the_user_puts_into_the_inbox_is_never_judged(app, expired):
    app.mailbox.arrive_as_spam("rescued", JUNK)
    app.mailbox.arrive("archived", JUNK)
    app.mailbox.user_removes("archived", INBOX)
    app.guard.check_mail()
    app.mailbox.now += 1
    app.guard.check_mail()
    for message_id in ("rescued", "archived"):
        app.mailbox.user_adds(message_id, INBOX)
    if expired:
        app.mailbox.forget_history()
    app.mailbox.arrive("new", JUNK)
    # After a gap in the history, nothing is moved.
    state = State.LEFT if expired else State.MOVED
    assert app.guard.check_mail() == {state: 1}
    assert app.labels("rescued") == app.labels("archived") == {INBOX}


@pytest.mark.parametrize("expired", [False, True])
def test_mail_rescued_between_two_rounds_is_never_moved(app, expired):
    app.mailbox.now += 1
    app.mailbox.arrive_as_spam("rescued", JUNK)
    app.mailbox.user_adds("rescued", INBOX)
    if expired:
        app.mailbox.forget_history()
        app.mailbox.fail("read")  # so that it needs a second try
    app.guard.check_mail()
    app.mailbox.arrive("m1", JUNK)
    app.guard.check_mail()
    assert app.labels("rescued") == {INBOX}
    assert app.state("m1") is State.MOVED
    if expired:
        record = app.db.get("rescued")
        assert (record.state, record.verdict) == (State.LEFT, "filter")
        assert not app.db.start_move("rescued", FILTERED) and not record.move_started_at
    else:
        assert app.db.get("rescued") is None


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
    list_everything_again(watching)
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
    app.guard.check_mail()
    assert app.state() is State.LEFT
    assert app.labels("m2") == {APP_LABEL}
    if method == "read":
        assert app.db.get("m1").reason == GONE.reason


def test_the_apps_own_filter_uses_the_lists_and_the_model_that_raises(monkeypatch):
    mailbox, db = FakeMailbox(), Database()
    Guard(mailbox, db).check_mail()
    db.add_address("blocked", "x@example.com")
    mailbox.arrive("m1", JUNK)
    mailbox.arrive("m2", b"Subject: hi\n\n" + b"a normal letter about the garden\n" * 5)
    seen = Guard(mailbox, db).check_mail()  # nothing listens on the model's port
    assert db.get("m1").reason == "on your block list"
    assert seen == {State.LEFT: 1, State.WAITING: 1, Outage.MODEL: 1}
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


def model_off(raw):
    raise local_model.ModelError(local_model.Problem.UNREACHABLE)


def test_a_model_outage_ends_the_round_and_costs_no_tries(app):
    app.filter, app.model_works = model_off, False
    for number in range(5):
        app.mailbox.arrive(f"m{number}", JUNK)
    assert app.guard.check_mail() == {State.WAITING: 1, Outage.MODEL: 1}
    assert app.probes == 1
    for _ in range(MAX_TRIES * 5):
        assert app.guard.check_mail()[Outage.MODEL] == 1
    assert {record.tries for record in app.db.unfinished()} == {0}
    app.filter, app.model_works = simple_filter, True
    assert app.guard.check_mail() == {State.MOVED: 5}


def test_an_email_that_fails_while_the_model_works_counts(app):
    app.filter = lambda raw: model_off(raw) if raw == BROKEN else simple_filter(raw)
    app.mailbox.arrive("m1", BROKEN)
    app.mailbox.arrive("m2", JUNK)
    assert app.guard.check_mail() == {State.WAITING: 1, State.MOVED: 1}
    assert app.db.get("m1").tries == 1


def test_many_emails_that_fail_in_the_model_hold_up_no_other_mail(app):
    app.filter = lambda raw: model_off(raw) if raw == BROKEN else simple_filter(raw)
    for number in range(8):
        app.mailbox.arrive(f"bad{number}", BROKEN)
    app.mailbox.arrive("m1", JUNK)
    seen = app.guard.check_mail()
    assert app.state("m1") is State.MOVED
    assert not set(seen) & set(Outage)
    rounds = 1
    while app.db.unfinished():
        app.guard.check_mail()
        rounds += 1
        assert app.probes <= rounds * MODEL_CHECKS and rounds < 10
    assert app.db.get("bad7").reason == GAVE_UP.reason


def test_an_email_that_takes_the_model_down_blocks_no_other(app):
    def breaks(raw):
        if raw == BROKEN:
            app.model_works = False
            model_off(raw)
        return simple_filter(raw)

    app.filter = breaks
    app.mailbox.arrive("bad", BROKEN)
    app.mailbox.arrive("m0", JUNK)
    for number in range(1, MAX_TRIES + 2):
        app.model_works = True  # it has restarted meanwhile
        assert app.guard.check_mail()[Outage.MODEL] == 1
        app.mailbox.arrive(f"m{number}", JUNK)
        assert number == 1 or app.state(f"m{number - 1}") is State.MOVED
    assert app.state("m0") is State.MOVED
    assert (app.db.get("bad").state, app.db.get("bad").tries) == (State.WAITING, 0)


def test_a_mailbox_outage_costs_no_tries(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.during["read"] = lambda: setattr(app.mailbox, "offline", True)
    assert app.guard.check_mail() == {State.WAITING: 1, Outage.MAILBOX: 1}
    for _ in range(MAX_TRIES * 2):
        assert app.guard.check_mail() == {Outage.MAILBOX: 1}
    assert app.db.get("m1").tries == 0
    app.mailbox.offline = False
    app.guard.check_mail()
    assert app.state() is State.MOVED


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("method", ["read", "labels"])
def test_an_outage_of_one_request_costs_no_tries(app, known, method):
    if known:
        app.mailbox.arrive("before", GOOD)
        app.guard.check_mail()
    for number in range(4):
        app.mailbox.arrive(f"m{number}", JUNK)
    app.mailbox.fail(method, times=10**4)
    for _ in range(MAX_TRIES * 5):
        assert app.guard.check_mail()[Outage.MAILBOX] == 1
    assert {record.tries for record in app.db.unfinished()} == {0}
    app.mailbox.failures.clear()
    assert app.guard.check_mail() == {State.MOVED: 4}


def test_known_emails_that_can_no_longer_be_read_are_no_outage(app, monkeypatch):
    for number in range(3):
        app.mailbox.arrive(f"known{number}", GOOD)
    app.guard.check_mail()
    read = app.mailbox.read

    def fail_on_most(message_id):
        if message_id != "known0":
            raise MailboxError("refused")
        return read(message_id)

    monkeypatch.setattr(app.mailbox, "read", fail_on_most)
    app.mailbox.arrive("m1", JUNK)
    assert app.guard.check_mail() == {State.WAITING: 1}
    assert app.db.get("m1").tries == 1


def test_an_email_that_can_never_be_read_ends_once_others_can(app, monkeypatch):
    read = app.mailbox.read

    def fail_on_one(message_id):
        if message_id == "bad":
            raise MailboxError("refused")
        return read(message_id)

    monkeypatch.setattr(app.mailbox, "read", fail_on_one)
    app.mailbox.arrive("bad", JUNK)
    for _ in range(MAX_TRIES * 2):  # nothing shows yet that it is about this email
        assert app.guard.check_mail() == {State.WAITING: 1, Outage.MAILBOX: 1}
    app.mailbox.arrive("m1", JUNK)
    for _ in range(MAX_TRIES + 1):
        app.guard.check_mail()
    assert app.state("m1") is State.MOVED
    assert app.db.get("bad").reason == GAVE_UP.reason
    assert app.guard.check_mail() == {}


def test_a_failed_move_is_not_tried_again(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write")
    settle(app, State.LEFT, {INBOX})
    assert len(app.mailbox.writes()) == 1


def test_a_failed_move_that_did_take_effect_is_recorded_as_moved(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", "after")
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({APP_LABEL}, State.MOVED)
    assert app.guard.undo("m1") is Undo.IN_INBOX
    assert app.labels() == {INBOX}


def time_out(app):
    """The request to move it fails, and Gmail does it only later."""
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", "late")
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.LEAVING)


def settle(app, state, labels):
    for _ in range(4):
        app.guard.check_mail()
    assert (app.state(), app.labels()) == (state, labels)
    assert app.guard.check_mail() == {}


def test_a_late_move_is_recorded_and_can_be_undone(app):
    time_out(app)
    app.mailbox.happen_late()
    settle(app, State.MOVED, {APP_LABEL})
    assert len(app.mailbox.writes()) == 1
    assert app.guard.undo("m1") is Undo.IN_INBOX


def test_a_late_move_is_put_back_if_moving_was_switched_off(app):
    time_out(app)
    app.switch_moving_off()
    app.mailbox.happen_late()
    settle(app, State.LEFT, {INBOX})


def test_a_late_move_that_the_user_reversed_is_not_repeated(app):
    time_out(app)
    app.mailbox.happen_late()
    app.mailbox.user_adds("m1", INBOX)
    app.mailbox.user_removes("m1", APP_LABEL)
    settle(app, State.LEFT, {INBOX})
    assert len(app.mailbox.writes()) == 1


def test_a_late_move_after_an_unknown_outcome_is_recorded(app):
    app.mailbox.arrive("m1", JUNK)
    app.mailbox.fail("write", "late")
    app.mailbox.during["write"] = lambda: app.mailbox.fail("labels")
    app.guard.check_mail()
    assert app.state() is State.MOVING
    app.guard.check_mail()
    assert (app.labels(), app.state()) == ({INBOX}, State.LEAVING)
    app.mailbox.happen_late()
    settle(app, State.MOVED, {APP_LABEL})


def test_an_undo_before_a_late_move_holds(app):
    time_out(app)
    assert app.guard.undo("m1") is Undo.IN_INBOX
    app.mailbox.happen_late()
    assert app.labels() == {APP_LABEL}
    settle(app, State.UNDONE, {INBOX})


def test_putting_back_a_late_move_survives_errors(app):
    time_out(app)
    app.guard.undo("m1")
    app.mailbox.happen_late()
    app.mailbox.fail("write")
    app.guard.check_mail()
    assert app.state() is State.RESTORED
    app.mailbox.fail("labels")
    settle(app, State.UNDONE, {INBOX})


def test_a_late_move_that_the_user_trashed_stays_in_the_trash(app):
    time_out(app)
    app.guard.undo("m1")
    app.mailbox.happen_late()
    app.mailbox.user_adds("m1", TRASH)
    settle(app, State.UNDONE, {APP_LABEL, TRASH})


def test_a_move_whose_outcome_is_unknown_is_settled_later(app):
    app.mailbox.arrive("m1", JUNK)

    def offline():
        app.mailbox.offline = True

    app.mailbox.during["write"] = offline
    app.guard.check_mail()
    assert app.state() is State.MOVING
    app.mailbox.offline = False
    settle(app, State.LEFT, {INBOX})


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


def test_a_locked_database_costs_no_tries(app, monkeypatch):
    monkeypatch.setattr(database, "LOCKED_SECONDS", 0)
    app.restart()
    other = sqlite3.connect(database.FOLDER / database.FILE)
    app.filter = lambda raw: other.execute("BEGIN IMMEDIATE") and FILTERED
    app.mailbox.arrive("m1", JUNK)
    for _ in range(MAX_TRIES + 2):
        assert app.guard.check_mail()[Outage.DATABASE] == 1
        other.rollback()
    other.close()
    app.filter = simple_filter
    app.guard.check_mail()
    assert (app.state(), app.db.get("m1").tries) == (State.MOVED, 1)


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
    list_everything_again(moved)
    moved.restart()
    moved.guard.check_mail()
    assert moved.labels() == {INBOX, "UNREAD"}
    moved.guard.check_mail()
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
        ({"Work"}, Undo.IN_INBOX, {INBOX, "Work"}),
        (set(), Undo.IN_INBOX, {INBOX}),
        ({APP_LABEL, TRASH}, Undo.LEFT_ALONE, {APP_LABEL, TRASH}),
        ({APP_LABEL, SPAM}, Undo.LEFT_ALONE, {APP_LABEL, SPAM}),
    ],
)
def test_undo_respects_what_the_user_did_meanwhile(moved, now, result, after):
    moved.mailbox.label_sets["m1"] = set(now)
    for _ in range(2):
        assert moved.guard.undo("m1") is result
        assert moved.labels() == after
    settle(moved, State.UNDONE, after)


def test_undo_does_nothing_if_it_is_in_the_inbox_already(moved):
    moved.mailbox.label_sets["m1"] = {INBOX}
    before = moved.mailbox.writes()
    assert moved.guard.undo("m1") is Undo.IN_INBOX
    assert moved.mailbox.writes() == before


def test_the_user_can_archive_it_again_after_an_undo(moved):
    moved.guard.undo("m1")
    moved.mailbox.user_removes("m1", INBOX)
    settle(moved, State.UNDONE, {"UNREAD"})


@pytest.mark.parametrize("method", ["labels", "write"])
def test_undo_of_a_deleted_email(moved, method):
    moved.mailbox.during[method] = lambda: moved.mailbox.delete_for_good("m1")
    assert moved.guard.undo("m1") is Undo.GONE
    moved.guard.check_mail()
    assert moved.state() is State.UNDONE


@pytest.mark.parametrize("method", ["labels", "write"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_an_undo_that_fails_is_finished_later(moved, method, when):
    moved.mailbox.fail(method, when)
    assert moved.guard.undo("m1") is Undo.FAILED
    settle(moved, State.UNDONE, {INBOX, "UNREAD"})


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
    settle(app, State.UNDONE, {INBOX})


def test_a_second_guard_stops_and_an_undo_does_not_wait(moved):
    seen = []

    def meanwhile(raw):
        db = Database()
        other = Guard(moved.mailbox, db, simple_filter, moved.probe)
        seen.extend([other.check_mail(), other.undo("m1")])
        db.close()
        return KEPT

    moved.filter = meanwhile
    moved.mailbox.arrive("m2", GOOD)
    assert moved.guard.check_mail() == {State.LEFT: 1}
    assert seen == [{Outage.OTHER_GUARD: 1}, Undo.IN_INBOX]


# Crashes

DATABASE_STEPS = ("add_new", "start_try", "leave", "start_move", "start_undo")
MAILBOX_STEPS = ("delivered", "read", "labels", "_write_labels")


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
        for _ in range(2):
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


@pytest.mark.parametrize("moving_on", [True, False])
def test_a_crash_at_any_step_of_settling_a_late_move(app, moving_on):
    def prepare(message_id):
        if not app.db.moving_is_on():
            app.switch_moving_on()
        app.mailbox.arrive(message_id, JUNK)
        app.mailbox.fail("write", "late")
        app.guard.check_mail()
        assert app.state(message_id) is State.LEAVING
        app.mailbox.happen_late()
        if not moving_on:
            app.switch_moving_off()

    def two_rounds(_):
        app.guard.check_mail()
        app.guard.check_mail()

    end = (State.MOVED, {APP_LABEL}) if moving_on else (State.LEFT, {INBOX})
    for message_id in crash_everywhere(app, two_rounds, prepare):
        two_rounds(message_id)
        assert (app.state(message_id), app.labels(message_id)) == end
        assert app.guard.undo(message_id) is Undo.IN_INBOX
        two_rounds(message_id)
        assert app.state(message_id) is State.UNDONE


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
        for _ in range(2):
            app.guard.check_mail()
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
    app.switch_moving_off()
    settle(app, State.LEFT, {INBOX})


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
    app.mailbox.fail("delivered", error=ValueError("SECRET"))
    app.guard.check_mail()
    assert "m1: filter, moved" in caplog.text
    assert "SECRET" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
    app.db.close()
    for file in database.FOLDER.iterdir():
        content = file.read_bytes()
        assert b"SECRET" not in content and b"example.com" not in content
