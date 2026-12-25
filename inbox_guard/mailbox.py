"""What the app can do to a mailbox: list, read, move out of the inbox, and undo that.

There is no function to delete, trash, send, forward or reply, and none that changes a
label of the caller's choice. The Gmail client implements the methods marked abstract.

Labels work as in Gmail. INBOX is one of them, and archiving means removing it. Here
they go by name, so a client has to translate the app's own label to its id and back. It
must check that this id isn't one of Gmail's own labels, such as TRASH.
"""

import re
from abc import ABC, abstractmethod
from typing import NamedTuple, final

INBOX = "INBOX"
APP_LABEL = "Inbox guard"
TRASH, SPAM = "TRASH", "SPAM"  # only ever read
WRITABLE = (INBOX, APP_LABEL)  # to add or to remove

_MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class MailboxError(Exception):
    """A request failed. It may still have taken effect.

    Its text has to be fixed. It must never quote an email or a server's reply.
    """


class MessageGone(MailboxError):
    """The message no longer exists."""


class ForbiddenLabel(Exception):
    """The code asked for a label that the app must never write."""


class Listing(NamedTuple):
    ids: list[str]
    cursor: str  # where the next listing goes on. Only the mailbox knows its form
    by_time: (
        bool  # found by when they arrived, as the history didn't go back far enough
    )


def is_message_id(value: object) -> bool:
    """Whether it is safe in a log and in the address of a request."""
    return type(value) is str and _MESSAGE_ID.fullmatch(value) is not None


class Mailbox(ABC):
    """Every method can raise MailboxError. A client needs a time limit on requests."""

    def __init_subclass__(cls, **options) -> None:
        """Refuse a client that replaces the methods that guard the labels."""
        super().__init_subclass__(**options)
        for name in ("move_out_of_inbox", "put_back", "_change_labels"):
            if getattr(cls, name) is not getattr(Mailbox, name):
                raise TypeError(f"a mailbox may not replace {name}")

    @abstractmethod
    def delivered(self, cursor: str | None) -> Listing:
        """The messages delivered to the inbox since the cursor that are still there.

        One that the user put into the inbox isn't listed, for example from spam or the
        archive, or when a snooze ends. In Gmail's history, "messageAdded" is a
        delivery. One that also has a "labelAdded" for INBOX was put there.

        Without a cursor there are no ids, only a cursor for now. If the history no
        longer goes back to the cursor, it is what is in the inbox and arrived since the
        cursor's time, so a cursor holds a time too. That can include what the user put
        there, so by_time is then true. An id may be listed again.
        """

    @abstractmethod
    def read(self, message_id: str) -> bytes:
        """The whole message as it was sent. Raises MessageGone if it was deleted."""

    @abstractmethod
    def labels(self, message_id: str) -> frozenset[str]:
        """The message's labels now. Raises MessageGone if it was deleted."""

    @final
    def move_out_of_inbox(self, message_id: str) -> None:
        self._change_labels(message_id, add=APP_LABEL, remove=INBOX)

    @final
    def put_back(self, message_id: str) -> None:
        self._change_labels(message_id, add=INBOX, remove=APP_LABEL)

    @final
    def _change_labels(self, message_id: str, *, add: str, remove: str) -> None:
        self._write_labels(message_id, add=_own(add), remove=_own(remove))

    @abstractmethod
    def _write_labels(self, message_id: str, *, add: str, remove: str) -> None:
        """Make both changes in one request. Only _change_labels may call this.

        Adding a label that is there, or removing one that isn't, does nothing. The user
        may have deleted the app's label from Gmail altogether. Removing it then does
        nothing either, and adding it creates it again. Raises MessageGone if the
        message was deleted.
        """


def _own(label: object) -> str:
    """The app's own constant, never the caller's object, which could pose as it."""
    for own in WRITABLE:
        if type(label) is str and label == own:
            return own
    raise ForbiddenLabel("the app may not write this label")
