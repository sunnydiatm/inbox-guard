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
        self.arrived: dict[str, int] = {}  # when, like Gmail's internalDate
        self.now = 0
        # The history: ids and what happened. A cursor is a place in it and a time.
        self.history: list[tuple[str, str]] = []
        self.history_starts = 0  # what was before this place is forgotten
        self.late: list = []  # changes whose request failed and that are still to come
        self.calls: list[tuple] = []
        self.offline = False
        # Errors to raise next, by method: ("before" or "after" its effect, the error).
        # With "late", the effect comes when happen_late() is called.
        self.failures: dict[str, list[tuple[str, BaseException]]] = {}
        self.during: dict[str, object] = {}  # what the user does just before a method

    # What happens outside the app

    def arrive(self, message_id, raw=b"Subject: hi\n\nhello\n", labels=()):
        self._add(message_id, raw, {INBOX, *labels})

    def arrive_as_spam(self, message_id, raw=b"Subject: hi\n\nhello\n"):
        self._add(message_id, raw, {SPAM})

    def _add(self, message_id, raw, labels):
        self.now += 1
        self.messages[message_id] = raw
        self.label_sets[message_id] = labels
        self.arrived[message_id] = self.now
        self.history.append((message_id, "added"))

    def forget_history(self):
        self.now += 1
        self.history.append(("", "something else"))
        self.history_starts = len(self.history)

    def happen_late(self):
        while self.late:
            self.late.pop(0)()

    def user_adds(self, message_id, label):
        self.label_sets[message_id].add(label)
        if label in (TRASH, SPAM):
            self.label_sets[message_id].discard(INBOX)
        if label == INBOX:
            self.label_sets[message_id] -= {TRASH, SPAM}
            self.history.append((message_id, "put into the inbox"))

    def user_removes(self, message_id, label):
        self.label_sets[message_id].discard(label)

    def delete_for_good(self, message_id):
        del self.messages[message_id], self.label_sets[message_id]

    def fail(self, method, when="before", error=None, times=1):
        error = error or MailboxError("no network")
        self.failures.setdefault(method, []).extend([(when, error)] * times)

    # The interface

    def delivered(self, cursor):
        def list_ids():
            now = f"{len(self.history)}:{self.now}"
            if cursor is None:
                return Listing([], now, False)
            place, time = map(int, cursor.split(":"))
            if place >= self.history_starts:
                new = self.history[place:]
                put_in = {i for i, what in new if what != "added"}
                ids = [i for i, what in new if what == "added" and i not in put_in]
            else:
                ids = [i for i, arrived in self.arrived.items() if arrived >= time]
            ids = [i for i in ids if INBOX in self.label_sets.get(i, ())]
            return Listing(ids, now, place < self.history_starts)

        return self._request("delivered", (cursor,), list_ids)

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
        if when == "late":
            self.late.append(effect)
        if when in ("before", "late"):
            raise error
        result = effect()
        if when == "after":
            raise error
        return result

    def writes(self):
        return [call[1:] for call in self.calls if call[0] == "write"]
