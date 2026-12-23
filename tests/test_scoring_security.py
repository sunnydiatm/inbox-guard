"""Attacks on scoring. All mail is made up."""

import traceback

import pytest

from inbox_guard import datasets
from inbox_guard.filters import FILTERS
from scripts import score as script


def stopped_by_hand(raw):
    try:
        raise ValueError(f"unreadable reply about {raw!r}")
    except ValueError:
        raise KeyboardInterrupt  # noqa: B904  Ctrl-C while the error is being handled


def stopped_by_a_library(raw):
    raise SystemExit(raw.decode())


@pytest.mark.parametrize("filter_email", [stopped_by_hand, stopped_by_a_library])
def test_a_stopped_run_does_not_show_the_email(filter_email, monkeypatch, capsys):
    # Python prints the error being handled too, and the text given to SystemExit.
    raw = b"Subject: SECRET\n\nSECRET"
    message = datasets.Message("1", raw, "good", "made-up", "old")
    monkeypatch.setattr(datasets, "load_tuning", lambda *args: iter([message]))
    monkeypatch.setitem(FILTERS, "stopped", filter_email)
    shown = ""
    try:
        assert script.main(["stopped"]) != 0
    except (KeyboardInterrupt, SystemExit) as stop:
        shown = "".join(traceback.format_exception(stop))
    out, err = capsys.readouterr()
    assert "SECRET" not in shown + out + err
    assert "**pass**" not in out
