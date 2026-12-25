"""Attacks on the watch-only app that once worked."""

import pytest
from fake_google import error
from test_watch import SPAM, inbox, model, records, rounds, started  # noqa: F401

from inbox_guard import database, local_model
from inbox_guard.database import MOVING, MOVING_ON, Database
from scripts import watch


def test_mail_that_arrives_during_an_outage_at_the_first_start(
    inbox,  # noqa: F811
    model,  # noqa: F811
    rounds,  # noqa: F811
    capsys,
):
    """The program said "from now on", so this email has to be judged, or the user has
    to hear when it really started."""
    inbox.broken["messages"] = (403, error("accessNotConfigured"))

    def recover():
        inbox.arrive("a1", SPAM)
        inbox.broken.clear()
        # Gmail's history starts at the newest message, so it doesn't list this one.
        inbox.delivered.clear()

    rounds(recover, lambda: None)
    output = capsys.readouterr().out
    promised = output.index("from now on")
    failed = output.index("Gmail can't be used")
    assert "a1" in records() or promised > failed


@pytest.fixture
def switched_on_during_a_round(started, monkeypatch, capsys):  # noqa: F811
    started.arrive("a1", SPAM)
    check = local_model.check_model

    def switch(on):
        db = Database()
        with db._db as connection:
            connection.execute("DELETE FROM settings WHERE name = ?", (MOVING,))
            if on:
                values = (MOVING, MOVING_ON)
                connection.execute("INSERT INTO settings VALUES (?, ?)", values)
        db.close()

    def check_and_switch(raw):
        switch(True)
        return check(raw)

    monkeypatch.setattr(local_model, "check_model", check_and_switch)
    watch.main(["--once"])
    monkeypatch.setattr(local_model, "check_model", check)
    return switch


def test_the_summary_after_moving_was_switched_on(switched_on_during_a_round, capsys):
    capsys.readouterr()
    # The mailbox refused the move, so the email stays in the inbox.
    assert records()["a1"].verdict == "filter"
    watch.main(["--summary"])
    output = capsys.readouterr().out
    assert "1  would filter: " in output
    assert "Waiting to be checked: 0" in output


def test_no_second_judgement_after_moving_was_switched_on(
    switched_on_during_a_round,
    model,  # noqa: F811
    capsys,
):
    switched_on_during_a_round(False)
    capsys.readouterr()
    watch.main(["--once"])
    assert "No new email." in capsys.readouterr().out  # it isn't counted again either
    assert len(model.questions()) == 1


@pytest.mark.parametrize("option", ["--summary", "--links"])
def test_a_folder_that_cannot_be_read_is_not_an_empty_one(
    started,  # noqa: F811
    option,
    capsys,
):
    started.arrive("a1", SPAM)
    watch.main(["--once"])
    capsys.readouterr()
    database.FOLDER.chmod(0)
    try:
        assert watch.main([option]) == 1
    finally:
        database.FOLDER.chmod(0o700)
    output = capsys.readouterr().out
    assert "The app's folder or its database can't be used." in output
