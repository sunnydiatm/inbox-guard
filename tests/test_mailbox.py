import inspect

import pytest

from inbox_guard.mailbox import (
    APP_LABEL,
    INBOX,
    SPAM,
    TRASH,
    WRITABLE,
    ForbiddenLabel,
    Mailbox,
)
from tests.fake_mailbox import FakeMailbox


@pytest.fixture
def mailbox():
    fake = FakeMailbox()
    fake.arrive("m1", labels=["UNREAD", "Work"])
    return fake


def test_the_interface_has_nothing_else():
    public = {name for name, _ in inspect.getmembers(Mailbox) if name[0] != "_"}
    assert public == {"inbox_ids", "read", "labels", "move_out_of_inbox", "put_back"}


def test_moving_and_putting_back_leave_other_labels_alone(mailbox):
    before = mailbox.labels("m1")
    mailbox.move_out_of_inbox("m1")
    assert mailbox.labels("m1") == {APP_LABEL, "UNREAD", "Work"}
    mailbox.put_back("m1")
    assert mailbox.labels("m1") == before


def test_only_two_labels_can_ever_be_written():
    assert {INBOX, APP_LABEL} == WRITABLE


@pytest.mark.parametrize("label", [TRASH, SPAM, "trash", "UNREAD", "Work", "", None])
def test_any_other_label_is_refused(mailbox, label):
    for change in ({"add": label, "remove": INBOX}, {"add": INBOX, "remove": label}):
        with pytest.raises(ForbiddenLabel):
            mailbox._change_labels("m1", **change)
    assert mailbox.writes() == []


def test_the_fake_lists_only_what_is_new_and_everything_after_a_lost_cursor(mailbox):
    first = mailbox.inbox_ids(None)
    mailbox.arrive("m2")
    assert first.ids == ["m1"]
    assert mailbox.inbox_ids(first.cursor).ids == ["m2"]
    mailbox.oldest_cursor = 2
    assert mailbox.inbox_ids(first.cursor).ids == ["m1", "m2"]
