"""The guard's mailbox, on top of the Gmail client. It can only read.

The client has no way to change anything, and the sign-in doesn't allow it either.
"""

from collections.abc import Callable

from inbox_guard.gmail import Gmail
from inbox_guard.gmail import MessageGone as GoneAtGmail
from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.mailbox import Listing, Mailbox, MailboxError, MessageGone

READ_ONLY = "the app can only read this mailbox"


class GmailMailbox(Mailbox):
    """Use one from a single thread."""

    def __init__(self) -> None:
        self._gmail = Gmail()
        # The guard only says that the mailbox failed. This is why, for the user.
        self.last_problem: Problem | None = None

    def delivered(self, cursor: str | None) -> Listing:
        """Unlike the interface says, it can list what has left the inbox since then."""
        return Listing(*self._ask(self._gmail.inbox_ids, cursor))

    def read(self, message_id: str) -> bytes:
        return self._ask(self._gmail.read, message_id)

    def labels(self, message_id: str) -> frozenset[str]:
        """Gmail's ids. INBOX, TRASH and SPAM are the same as their names. The app's
        own label isn't translated, because this version never creates it."""
        return self._ask(self._gmail.labels, message_id)

    def _write_labels(self, message_id: str, *, add: str, remove: str) -> None:
        raise MailboxError(READ_ONLY)

    def _ask(self, method: Callable, argument: str | None):
        try:
            return method(argument)
        except GoneAtGmail as error:
            failed = MessageGone(str(error.problem))
        except GoogleError as error:
            self.last_problem = error.problem
            failed = MailboxError(str(error.problem))
        raise failed
