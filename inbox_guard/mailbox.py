"""What the app can do to a mailbox: list, read, move out of the inbox, and undo that.

There is no function to delete, trash, send, forward or reply, and none that changes a
label of the caller's choice. The Gmail client implements the methods marked abstract.

Labels work as in Gmail. INBOX is one of them, and archiving means removing it. Here
they go by name, so a client has to translate the app's own label to its id and back. It
must check that this id isn't one of Gmail's own labels, such as TRASH.
"""

from abc import ABC, abstractmethod
from typing import NamedTuple, final

INBOX = "INBOX"
APP_LABEL = "Inbox guard"
TRASH, SPAM = "TRASH", "SPAM"  # only ever read
WRITABLE = frozenset({INBOX, APP_LABEL})  # to add or to remove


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
    cursor: str  # where the next listing goes on. Only the mailbox knows its meaning


class Mailbox(ABC):
    """Every method can raise MailboxError. A client needs a time limit on requests."""

    @abstractmethod
    def inbox_ids(self, cursor: str | None) -> Listing:
        """The messages that came into the inbox since the cursor.

        Without a cursor, or with one that is too old, it is everything in the inbox. An
        id may be listed again, but none may be missed.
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
        if add not in WRITABLE or remove not in WRITABLE:
            raise ForbiddenLabel("the app may not write this label")
        self._write_labels(message_id, add=add, remove=remove)

    @abstractmethod
    def _write_labels(self, message_id: str, *, add: str, remove: str) -> None:
        """Make both changes in one request. Only _change_labels may call this.

        Adding a label that is there, or removing one that isn't, does nothing. Raises
        MessageGone if the message was deleted.
        """
