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
    assert public == {"delivered", "read", "labels", "move_out_of_inbox", "put_back"}


def test_moving_and_putting_back_leave_other_labels_alone(mailbox):
    before = mailbox.labels("m1")
    mailbox.move_out_of_inbox("m1")
    assert mailbox.labels("m1") == {APP_LABEL, "UNREAD", "Work"}
    mailbox.put_back("m1")
    assert mailbox.labels("m1") == before


def test_only_two_labels_can_ever_be_written():
    assert sorted(WRITABLE) == [INBOX, APP_LABEL]


@pytest.mark.parametrize("label", [TRASH, SPAM, "trash", "UNREAD", "Work", "", None])
def test_any_other_label_is_refused(mailbox, label):
    for change in ({"add": label, "remove": INBOX}, {"add": INBOX, "remove": label}):
        with pytest.raises(ForbiddenLabel):
            mailbox._change_labels("m1", **change)
    assert mailbox.writes() == []


def test_the_fake_lists_only_deliveries(mailbox):
    mailbox.arrive_as_spam("old spam")
    mailbox.now += 1
    first = mailbox.delivered(None)
    assert first.ids == []
    mailbox.now += 1
    mailbox.arrive("m2")
    mailbox.arrive_as_spam("new spam")
    mailbox.user_adds("old spam", INBOX)
    mailbox.user_adds("m1", INBOX)
    mailbox.user_adds("new spam", INBOX)
    listing = mailbox.delivered(first.cursor)
    assert (listing.ids, listing.by_time) == (["m2"], False)
    mailbox.forget_history()
    listing = mailbox.delivered(first.cursor)
    assert (listing.ids, listing.by_time) == (["m2", "new spam"], True)
