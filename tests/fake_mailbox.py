"""A mailbox in memory that behaves like Gmail where it matters, failures included."""

from inbox_guard.mailbox import (
    INBOX,
    SPAM,
    TRASH,
    Listing,
    Mailbox,
    MailboxError,
    MessageGone,
)


class FakeMailbox(Mailbox):
    def __init__(self):
        self.messages: dict[str, bytes] = {}
        self.label_sets: dict[str, set[str]] = {}
        self.arrivals: list[str] = []  # the history. A cursor is a place in it
        self.oldest_cursor = 0
        self.calls: list[tuple] = []
        self.offline = False
        # Errors to raise next, by method: ("before" or "after" its effect, the error).
        self.failures: dict[str, list[tuple[str, BaseException]]] = {}
        self.during: dict[str, object] = {}  # what the user does just before a method

    # What happens outside the app

    def arrive(self, message_id, raw=b"Subject: hi\n\nhello\n", labels=()):
        self.messages[message_id] = raw
        self.label_sets[message_id] = {INBOX, *labels}
        self.arrivals.append(message_id)

    def user_adds(self, message_id, label):
        self.label_sets[message_id].add(label)
        if label in (TRASH, SPAM):
            self.label_sets[message_id].discard(INBOX)
        if label == INBOX:
            self.arrivals.append(message_id)

    def user_removes(self, message_id, label):
        self.label_sets[message_id].discard(label)

    def delete_for_good(self, message_id):
        del self.messages[message_id], self.label_sets[message_id]

    def fail(self, method, when="before", error=None, times=1):
        error = error or MailboxError("no network")
        self.failures.setdefault(method, []).extend([(when, error)] * times)

    # The interface

    def inbox_ids(self, cursor):
        def list_ids():
            start = int(cursor) if cursor else 0
            if cursor and start >= self.oldest_cursor:
                ids = self.arrivals[start:]
            else:
                ids = list(self.label_sets)
            ids = [i for i in ids if INBOX in self.label_sets.get(i, ())]
            return Listing(ids, str(len(self.arrivals)))

        return self._request("inbox_ids", (cursor,), list_ids)

    def read(self, message_id):
        return self._request(
            "read", (message_id,), lambda: self._find(self.messages, message_id)
        )

    def labels(self, message_id):
        return self._request(
            "labels",
            (message_id,),
            lambda: frozenset(self._find(self.label_sets, message_id)),
        )

    def _write_labels(self, message_id, *, add, remove):
        def write():
            labels = self._find(self.label_sets, message_id)
            labels.discard(remove)
            labels.add(add)

        self._request("write", (message_id, add, remove), write)

    def _find(self, where, message_id):
        if message_id not in where:
            raise MessageGone("the message no longer exists")
        return where[message_id]

    def _request(self, method, args, effect):
        if user := self.during.pop(method, None):
            user()
        self.calls.append((method, *args))
        if self.offline:
            raise MailboxError("no network")
        planned = self.failures.get(method)
        when, error = planned.pop(0) if planned else (None, None)
        if when == "before":
            raise error
        result = effect()
        if when == "after":
            raise error
        return result

    def writes(self):
        return [call[1:] for call in self.calls if call[0] == "write"]
