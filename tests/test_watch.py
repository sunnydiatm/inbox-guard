"""The whole app in watch-only mode, against a made-up Google, model and mail."""

import base64
import json
import re
import sqlite3
import threading

import pytest
from fake_google import GMAIL, OAUTH, error
from test_google_sign_in import ACCESS, CLIENT, REFRESH, granted, write
from test_local_model import INSTALLED, JUNK, WANTED, FakeOllama

from inbox_guard import database, google_http, google_sign_in, local_model
from inbox_guard.database import MOVING, MOVING_ON, Database, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.gmail_mailbox import GmailMailbox
from inbox_guard.google_http import Problem
from inbox_guard.google_sign_in import Scope
from inbox_guard.guard import GAVE_UP, MODEL_CHECKS, Guard, Outage
from inbox_guard.mailbox import MailboxError, MessageGone
from inbox_guard.summary import GAP_NOTE
from scripts import watch

ROOT = "/gmail/v1/users/me/"
TEXT = (
    b"SECRET made-up words, many enough for the model to have an opinion on them. " * 3
)
GOOD = b"From: SECRET Bob <bob@example.com>\r\nSubject: SECRET lunch\r\n\r\n" + TEXT
SPAM = GOOD.replace(b"lunch", b"prize")
REFRESH_REFUSED = [(400, {"error": "invalid_grant"})]


class Inbox:
    """Gmail with one old email. Give the fake Google its `answers`."""

    def __init__(self):
        self.mail = {"old": GOOD}
        self.delivered = []
        self.broken = {}  # answers to give instead, by path
        self.token = [(200, granted(refresh_token=None))]
        self.on_read = lambda message_id: None

    def arrive(self, message_id, raw=GOOD):
        self.mail[message_id] = raw
        self.delivered.append(message_id)

    def get(self, path):  # as in a dict of answers
        if path == "/token":
            return list(self.token)
        name = path.removeprefix(ROOT)
        if name in self.broken:
            return [self.broken[name]]
        if name == "messages":
            return [(200, {"messages": [{"id": list(self.mail)[-1]}]})]
        if name == "history":
            messages = [{"id": i, "labelIds": ["INBOX"]} for i in self.delivered]
            records = [{"id": "1", "messagesAdded": [{"message": m}]} for m in messages]
            return [(200, {"history": records, "historyId": "900"})]
        message_id = name.removeprefix("messages/")
        if message_id not in self.mail:
            return [(404, error("notFound"))]
        self.on_read(message_id)
        raw = base64.urlsafe_b64encode(self.mail[message_id]).decode()
        message = {"id": message_id, "raw": raw, "labelIds": ["INBOX"]}
        return [(200, message | {"historyId": "77", "snippet": "SECRET"})]


class Model(FakeOllama):
    """Finds the prizes to be junk."""

    @property
    def reply(self):
        text = json.dumps(self.requests[-1][1])
        return JUNK if "prize" in text.split("<email>")[-1] else WANTED

    @reply.setter
    def reply(self, _):
        pass


@pytest.fixture
def inbox(google):
    google.answers = Inbox()
    write("client_secret.json", CLIENT)
    write("token.json", {"scope": Scope.MESSAGES.value, "refresh_token": REFRESH})
    return google.answers


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(local_model, "PORT", fake.port)
    yield fake
    fake.close()


@pytest.fixture
def started(inbox, model, capsys):
    """After the first start, which judges nothing."""
    assert watch.main(["--once"]) == 0
    assert "The first start worked." in capsys.readouterr().out
    return inbox


@pytest.fixture
def rounds(monkeypatch):
    """Runs the program with something to do between its rounds, then Ctrl+C.

    Returns how many minutes it waited each time.
    """

    def run(*steps):
        todo, waited = iter(steps), []

        def wait(seconds):
            waited.append(seconds / 60)
            step = next(todo, None)
            if step is None:
                raise KeyboardInterrupt
            step()

        monkeypatch.setattr(watch, "wait", wait)
        assert watch.main([]) == 0
        return waited

    return run


def records():
    db = Database()
    try:
        rows = db._db.execute("SELECT id FROM messages ORDER BY number").fetchall()
        return {row[0]: db.get(row[0]) for row in rows}
    finally:
        db.close()


def verdicts():
    return {message_id: record.verdict for message_id, record in records().items()}


def switch_moving_on():
    db = Database()
    with db._db as connection:
        connection.execute("INSERT INTO settings VALUES (?, ?)", (MOVING, MOVING_ON))
    db.close()


def assert_only_reads(google):
    """Only GET goes to Gmail, and only the sign-in service gets a POST."""
    assert google.requests
    for method, host, path, _, _ in google.requests:
        assert (method, host) == ("GET", GMAIL) or (
            (method, host, path) == ("POST", OAUTH, "/token")
        )


def assert_private(output, *ids):
    for text in ("SECRET", "example.com", "prize", "lunch", REFRESH, ACCESS, *ids):
        assert text not in output


# Rounds


def test_it_decides_and_only_ever_reads(started, google, capsys, caplog):
    started.arrive("a1f00d", SPAM)
    started.arrive("b2f00d", GOOD)
    assert watch.main(["--once"]) == 0
    captured = capsys.readouterr()
    assert "moves no email" in captured.out
    line = "Done: 2. Would filter: 1. Keep: 0. Unsure: 1. Not checked: 0."
    assert line in captured.out
    assert verdicts() == {"a1f00d": "filter", "b2f00d": "unsure"}
    assert {record.state for record in records().values()} == {State.LEFT}
    assert_only_reads(google)
    assert captured.err == ""
    assert_private(captured.out, "a1f00d", "b2f00d")
    assert_private(caplog.text)


def test_mail_from_before_the_first_start_is_not_judged(started):
    assert watch.main(["--once"]) == 0
    assert records() == {}


def test_an_email_is_judged_once(started, model, rounds):
    started.arrive("a1", SPAM)
    assert rounds(lambda: None, lambda: started.arrive("a2")) == [5, 5, 5]
    assert len(model.questions()) == 2


def test_progress_is_shown_as_counts(started, capsys):
    for number in range(25):
        started.arrive(f"f00d{number}")
    assert watch.main(["--once"]) == 0
    output = capsys.readouterr().out
    assert "Done in this round: 10. Waiting: 15." in output
    assert "Done in this round: 20. Waiting: 5." in output
    assert "Done: 25." in output
    assert_private(output, "f00d")


def test_a_deleted_email(started, capsys):
    started.arrive("a1")
    del started.mail["a1"]
    assert watch.main(["--once"]) == 0
    assert (
        "Done: 1. Would filter: 0. Keep: 0. Unsure: 0. Not checked: 1."
        in capsys.readouterr().out
    )


# Moving is impossible


@pytest.mark.parametrize("method", ["move_out_of_inbox", "put_back"])
def test_the_mailbox_refuses_every_change(inbox, google, method):
    with pytest.raises(MailboxError):
        getattr(GmailMailbox(), method)("a1")
    assert google.requests == []


def test_nothing_moves_even_with_the_switch_on_and_no_check(started, model, google):
    switch_moving_on()
    started.arrive("a1", SPAM)
    db = Database()
    for _ in range(5):
        Guard(GmailMailbox(), db).check_mail()
    db.close()
    assert records()["a1"].state is State.LEFT
    assert_only_reads(google)


def test_it_does_not_start_with_moving_on(started, google, capsys):
    switch_moving_on()
    google.requests.clear()
    assert watch.main([]) == 1
    assert "Moving mail is switched on" in capsys.readouterr().out
    assert google.requests == []


def test_it_stops_if_moving_is_switched_on_later(started, monkeypatch, capsys):
    monkeypatch.setattr(watch, "wait", lambda _: switch_moving_on())
    assert watch.main([]) == 1
    assert "Stopped. Moving mail is switched on" in capsys.readouterr().out


# Starting


def test_no_start_without_the_model(inbox, google, capsys):
    assert watch.main([]) == 1  # nothing listens there
    output = capsys.readouterr().out
    assert str(local_model.Problem.UNREACHABLE) in output
    assert "Ollama is open" in output
    assert google.requests == []
    assert not (database.FOLDER / database.FILE).exists()


@pytest.mark.parametrize(
    ("models", "problem"),
    [([INSTALLED | {"digest": "other"}], "OTHER_VERSION"), ([], "NOT_INSTALLED")],
)
def test_no_start_without_the_right_model(inbox, model, capsys, models, problem):
    model.tags = {"models": models}
    assert watch.main([]) == 1
    output = capsys.readouterr().out
    assert local_model.Problem[problem] in output
    assert "Ollama is open" not in output


def test_no_start_without_a_sign_in(inbox, model, capsys):
    (google_sign_in.FOLDER / "token.json").unlink()
    assert watch.main([]) == 1
    assert capsys.readouterr().out.count("scripts/sign_in.py") == 1


def test_no_start_with_an_expired_sign_in(inbox, model, capsys):
    inbox.token = REFRESH_REFUSED
    assert watch.main([]) == 1
    output = capsys.readouterr().out
    assert str(Problem.REVOKED) in output and "scripts/sign_in.py" in output
    assert_private(output)


def test_the_wrong_permission(inbox, model, capsys):
    inbox.token = [(200, granted(scope="https://mail.google.com/"))]
    assert watch.main([]) == 1
    output = capsys.readouterr().out
    assert Problem.WRONG_SCOPE in output and "scripts/sign_in.py" in output


def test_the_first_start_is_announced_once_it_worked(inbox, model, rounds, capsys):
    inbox.broken["messages"] = (500, {})

    def recover():
        assert "first start" not in capsys.readouterr().out
        inbox.broken.clear()

    rounds(recover, lambda: None)
    assert capsys.readouterr().out.count("The first start worked.") == 1


def test_mail_after_a_gap_is_not_called_filtered(started, capsys):
    started.arrive("a1", SPAM)  # the newest, so a listing by time finds it
    started.broken["history"] = (404, error("notFound"))
    assert watch.main(["--once"]) == 0
    output = capsys.readouterr().out
    assert "Done: 1. Would filter: 0. After a gap: 1." in output
    assert GAP_NOTE in output


def test_no_start_if_the_folder_cannot_be_read(inbox, model, monkeypatch, capsys):
    closed = database.FOLDER.parent / "closed"
    closed.mkdir(mode=0)
    monkeypatch.setattr(database, "FOLDER", closed / "app")
    try:
        assert watch.main([]) == 1
    finally:
        closed.chmod(0o700)
    assert "Not started. The app's folder" in capsys.readouterr().out


def test_no_start_if_the_folder_is_a_link(inbox, model, tmp_path, capsys):
    database.FOLDER.symlink_to(tmp_path)
    assert watch.main([]) == 1
    assert "can't be used" in capsys.readouterr().out


# Outages


def test_the_sign_in_expires_and_comes_back(started, rounds, google, capsys):
    def expire():
        started.arrive("a1", SPAM)
        started.token = REFRESH_REFUSED
        started.broken["history"] = (401, error("authError"))

    def sign_in_again():
        assert records() == {}
        started.token = [(200, granted(refresh_token=None))]
        started.broken.clear()

    assert rounds(expire, sign_in_again) == [5, 5, 5]
    output = capsys.readouterr().out
    assert str(Problem.REVOKED) in output
    assert "uv run python scripts/sign_in.py" in output
    assert "It tries again in 5 minutes" in output
    assert verdicts() == {"a1": "filter"}
    assert_only_reads(google)
    assert_private(output)


def test_the_model_stops_and_comes_back(started, rounds, monkeypatch, capsys):
    port = local_model.PORT

    def stop():
        started.arrive("a1", SPAM)
        monkeypatch.setattr(local_model, "PORT", 1)

    def more():
        started.arrive("a2")

    def start():
        assert set(verdicts().values()) == {None}
        monkeypatch.setattr(local_model, "PORT", port)

    # It waits longer each time, and as usual again after the outage.
    waited = rounds(stop, more, more, more, more, start, more)
    assert waited == [5, 5, 10, 20, 30, 30, 5, 5]
    output = capsys.readouterr().out
    assert str(local_model.Problem.UNREACHABLE) in output
    assert "Waiting to be checked: 2. The next round tries again." in output
    assert verdicts() == {"a1": "filter", "a2": "unsure"}


def test_once_says_if_it_failed(started, capsys):
    started.broken["history"] = (500, {})
    assert watch.main(["--once"]) == 1
    assert str(Problem.SERVER) in capsys.readouterr().out


def test_a_broken_model_that_is_installed(started, model, capsys):
    started.arrive("a1")
    model.status = 500
    assert watch.main(["--once"]) == 1
    output = capsys.readouterr().out
    assert "quit Ollama and open it again" in output
    assert "The next start tries again." in output and "next round" not in output


def test_emails_that_fail_while_the_model_works(started, model, monkeypatch, capsys):
    """After some checks of the model, the rest wait without losing a try."""
    check = local_model.check_model

    def fails_on_spam(raw):
        if raw == SPAM:
            raise local_model.ModelError(local_model.Problem.REFUSED)
        return check(raw)

    monkeypatch.setattr(local_model, "check_model", fails_on_spam)
    for number in range(8):
        started.arrive(f"a{number}", SPAM)
    started.arrive("good")
    assert watch.main(["--once"]) == 0  # the good one is still judged
    output = capsys.readouterr().out
    assert "Done: 1. Would filter: 0. Keep: 0. Unsure: 1. Not checked: 0." in output
    assert "Waiting to be checked: 8." in output
    found = records()
    assert [found[f"a{n}"].tries for n in range(8)] == [1] * MODEL_CHECKS + [0] * 3
    assert watch.main(["--summary"]) == 0
    assert "Waiting to be checked: 8" in capsys.readouterr().out
    for _ in range(10):
        watch.main(["--once"])
    # Each is counted once, however often it was tried.
    output = capsys.readouterr().out
    assert sum(map(int, re.findall(r"Not checked: (\d+)", output))) == 8
    assert {record.verdict for record in records().values()} == {"unsure"}


def test_such_emails_do_not_hold_up_others(started, rounds, monkeypatch, capsys):
    check = local_model.check_model

    def fails_on_spam(raw):
        if raw == SPAM:
            raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        return check(raw)

    monkeypatch.setattr(local_model, "check_model", fails_on_spam)

    def arrive():
        for number in range(20):
            started.arrive(f"bad{number}", SPAM)
        started.arrive("good")

    def first_round_is_done():
        assert verdicts()["good"] == "unsure"

    waited = rounds(arrive, first_round_is_done, *[lambda: None] * 15)
    assert set(waited) == {5}
    output = capsys.readouterr().out
    assert "can't be used" not in output and "tries again in" not in output
    assert set(verdicts().values()) == {"unsure"}  # all are given up in the end


def test_another_program_that_takes_too_long(started, monkeypatch, capsys):
    monkeypatch.setattr(Guard, "_round", lambda *_: Outage.BUSY)
    assert watch.main(["--once"]) == 1
    assert Outage.BUSY in capsys.readouterr().out


class FakeTime:
    """The Mac sleeps during the second step: only the wall clock goes on."""

    def __init__(self, asleep):
        self.clock, self.awake, self.steps, self.asleep = 1e9, 0, 0, asleep

    def time(self):
        return self.clock

    def monotonic(self):
        return self.awake

    def sleep(self, seconds):
        self.steps += 1
        self.awake += seconds
        self.clock += seconds + (self.asleep if self.steps == 2 else 0)


@pytest.mark.parametrize(("asleep", "steps"), [(0, 30), (8 * 3600, 2), (-8 * 3600, 30)])
def test_a_round_starts_soon_after_the_mac_wakes(monkeypatch, asleep, steps):
    fake = FakeTime(asleep)
    monkeypatch.setattr(watch, "time", fake)
    watch.wait(300)
    assert fake.steps == steps


# Restarts and copies


def test_a_restart_in_the_middle_of_a_round(started, model, monkeypatch, capsys):
    for number in range(4):
        started.arrive(f"a{number}", SPAM)
    check, calls = local_model.check_model, []

    def interrupted(raw):
        calls.append(raw)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return check(raw)

    monkeypatch.setattr(local_model, "check_model", interrupted)
    assert watch.main([]) == 0
    assert "Stopped." in capsys.readouterr().out
    assert list(verdicts().values()) == ["filter", "filter", None, None]
    assert watch.main(["--once"]) == 0
    assert set(verdicts().values()) == {"filter"}
    assert len(calls) == 5  # the third was asked again, and no other


def test_two_copies_at_once(started, google, model, capsys):
    for number in range(8):
        started.arrive(f"a{number}", SPAM)
    both = threading.Barrier(2)

    def run():
        both.wait()
        watch.main(["--once"])

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(verdicts().values()) == {"filter"}
    assert len(verdicts()) == len(model.questions()) == 8
    assert_only_reads(google)


def test_a_second_copy_during_a_round(started, model, rounds, capsys):
    db = Database()
    with db.round_lock() as mine:
        assert mine
        # It isn't a failure, so it doesn't wait longer.
        assert rounds(lambda: None, lambda: None) == [5, 5, 5]
    db.close()
    assert "Another copy of this program" in (output := capsys.readouterr().out)
    assert "you can close this window" in output
    assert "Leave this open" not in output
    assert "first start" not in output


# The summary and the links


def fill():
    """Five emails: the third came after a gap, and one still waits."""
    db = Database()
    filtered = Decision(Verdict.FILTER, "looks like junk")
    db.add_new(["f00d1", "f00d2"], "1-1")
    db.add_new(["f00d3"], "1-1", never_move=True)
    db.add_new(["f00d4", "f00d5"], "1-1")
    db.leave("f00d1", filtered)
    db.leave("f00d2", GAVE_UP)
    db.leave("f00d3", filtered)
    db.leave("f00d4", Decision(Verdict.KEEP, "on your keep list"))
    with db._db as connection:
        for number, day in enumerate((1, 1, 2, 2), 1):
            connection.execute(
                "UPDATE messages SET decided_at = ? WHERE number = ?",
                (f"2026-12-0{day}T12:00:00+00:00", number),
            )
    db.close()


@pytest.fixture
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    watch.time.tzset()
    yield
    monkeypatch.undo()
    watch.time.tzset()


def test_the_summary(utc, capsys):
    fill()
    db = Database()
    with db.round_lock():  # the program is running
        assert watch.main(["--summary"]) == 0
    db.close()
    output = capsys.readouterr().out
    lines = [line.split() for line in output.splitlines()]
    assert ["2026-12-01", "1", "0", "0", "0", "1"] in lines
    assert ["2026-12-02", "0", "1", "1", "0", "0"] in lines
    assert ["all", "1", "1", "1", "0", "1"] in lines
    assert "1  would filter: looks like junk" in output
    assert "1  after a gap: looks like junk" in output
    assert GAP_NOTE in output
    assert "Waiting to be checked: 1" in output
    assert "f00d" not in output


def test_the_links(utc, capsys):
    fill()
    assert watch.main(["--links"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        watch.WATCH_ONLY,
        "2026-12-01 12:00  looks like junk",
        "https://mail.google.com/mail/u/0/#all/f00d1",
        "2026-12-02 12:00  looks like junk (after a gap, so it would stay in the "
        "inbox)",
        "https://mail.google.com/mail/u/0/#all/f00d3",
    ]


@pytest.mark.parametrize("option", ["--summary", "--links"])
def test_before_the_first_start(option, capsys):
    assert watch.main([option]) == 0
    assert re.search("Nothing is recorded|No email", capsys.readouterr().out)
    assert not database.FOLDER.exists()


@pytest.mark.parametrize("option", ["--summary", "--links"])
def test_a_damaged_database(option, capsys):
    database.FOLDER.mkdir()
    (database.FOLDER / database.FILE).write_bytes(b"SECRET" * 1000)
    assert watch.main([option]) == 1
    assert "SECRET" not in capsys.readouterr().out


@pytest.mark.parametrize("arguments", [[], ["--summary"], ["--links"]])
def test_a_database_from_another_version(started, arguments, capsys):
    db = sqlite3.connect(database.FOLDER / database.FILE)
    db.execute("PRAGMA user_version = 99")
    db.close()
    assert watch.main(arguments) == 1
    output = capsys.readouterr().out
    assert "another version of this app" in output
    assert "deletes all decisions so far" in output
    assert "inbox-guard.sqlite3*" in output


def test_the_summary_while_the_database_is_made(capsys):
    database.FOLDER.mkdir()
    (database.FOLDER / database.FILE).touch()
    assert watch.main(["--summary"]) == 0
    assert "Nothing is recorded yet." in capsys.readouterr().out


def test_an_outage_of_the_database(started, monkeypatch, capsys):
    started.arrive("a1")

    def broken(*_, **__):
        raise sqlite3.OperationalError("SECRET")

    monkeypatch.setattr(Database, "add_new", broken)
    assert watch.main(["--once"]) == 1
    output = capsys.readouterr().out
    assert "disk isn't full" in output
    assert_private(output)


# The adapter


def test_the_adapter(inbox, google):
    mailbox = GmailMailbox()
    listing = mailbox.delivered(None)
    assert (listing.ids, listing.by_time) == ([], False)
    inbox.arrive("a1")
    assert mailbox.delivered(listing.cursor).ids == ["a1"]
    assert mailbox.read("a1") == GOOD
    assert mailbox.labels("a1") == {"INBOX"}
    inbox.broken["history"] = (404, error("notFound"))
    assert mailbox.delivered(listing.cursor).by_time


def test_the_adapter_translates_errors(inbox, monkeypatch):
    mailbox = GmailMailbox()
    with pytest.raises(MessageGone) as gone:
        mailbox.read("a9")
    assert mailbox.last_problem is None  # an answer, and no outage

    def refuse(*_):
        raise google_http.GoogleError(Problem.UNREACHABLE)

    monkeypatch.setattr(google_http, "_dial", refuse)
    with pytest.raises(MailboxError) as failed:
        mailbox.labels("a1")
    assert mailbox.last_problem is Problem.UNREACHABLE
    for caught, problem in ((gone, "NOT_FOUND"), (failed, "UNREACHABLE")):
        assert str(caught.value) == Problem[problem]
        assert caught.value.__cause__ is caught.value.__context__ is None
