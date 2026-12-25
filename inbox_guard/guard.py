"""Judges new email, records each decision, and moves or puts back messages.

The order of the steps is what makes it safe. A try is counted before an email is read,
so that one that crashes the program can't do so for ever. A change is recorded before
it is made, so that the user can always undo it.

Errors are never logged with their text, because it could quote an email.
"""

import logging
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from functools import partial

from inbox_guard import local_model
from inbox_guard.database import Database, Record, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import first_sure
from inbox_guard.header_signals import check_headers
from inbox_guard.lists import check_lists
from inbox_guard.mailbox import (
    APP_LABEL,
    INBOX,
    SPAM,
    TRASH,
    Mailbox,
    MessageGone,
)

log = logging.getLogger(__name__)

# The first try can fail because of an outage. Each later one starts only after the
# mailbox and the model have both just answered, so its failure is the email's own.
MAX_TRIES = 3
GAVE_UP = Decision(Verdict.UNSURE, "it could not be checked")
GONE = Decision(Verdict.UNSURE, "it was deleted before it was checked")

# About as long as the longest text that the model gets, as a slow computer may manage
# only short ones.
_MADE_UP_TEXT = "Hello Bob, our meeting has moved to Tuesday at ten.\n" * 65


class Outage(StrEnum):
    """Why a round of check_mail() ended early. The emails wait for the next one."""

    MAILBOX = "the mailbox can't be reached"
    MODEL = "the local model can't be used"
    DATABASE = "the database can't be used"


class Undo(StrEnum):
    IN_INBOX = "it is in the inbox"
    LEFT_ALONE = "you have moved it yourself, so it stays where it is"
    GONE = "it no longer exists"
    NOT_MOVED = "the app has not moved this email"
    FAILED = "it did not work yet. Trying again is safe"


def model_works() -> bool:
    try:
        local_model.confidence(_MADE_UP_TEXT)
    except local_model.ModelError:
        return False
    return True


class Guard:
    def __init__(
        self,
        mailbox: Mailbox,
        database: Database,
        filter_email: Callable[[bytes], Decision] | None = None,
        model_works: Callable[[], bool] = model_works,
    ) -> None:
        self._mailbox = mailbox
        self._database = database
        self._filter = filter_email or self._all_steps
        self._model_works = model_works

    def _all_steps(self, raw: bytes) -> Decision:
        # This uses the form of the model step that raises. The other one would turn an
        # outage into "no opinion", which would be recorded as final.
        lists = partial(check_lists, self._database.lists())
        return first_sure(lists, check_headers, local_model.check_model)(raw)

    def check_mail(self) -> Counter[State | Outage]:
        """One round: settle what was interrupted, then judge what is new.

        Returns how many emails ended in which state, and the outage if there was one.
        """
        seen: Counter[State | Outage] = Counter()
        # If the mailbox can't be reached, no email is tried, so that none is blamed.
        if outage := self._list_new():
            return self._stopped(seen, outage)
        try:
            unfinished = self._database.unfinished()
        except Exception:
            return self._stopped(seen, Outage.DATABASE)
        for record in unfinished:
            try:
                if outage := self._handle(record):
                    return self._stopped(seen, outage)
            except Exception:
                self._after_error(record.id)
            with suppress(Exception):
                now = self._database.get(record.id)
                seen[now.state] += 1
                log.info("%s: %s, %s", now.id, now.verdict or "no verdict", now.state)
        return seen

    def _stopped(self, seen: Counter, outage: Outage) -> Counter:
        log.warning("stopped early: %s", outage)
        seen[outage] += 1
        return seen

    def _list_new(self) -> Outage | None:
        try:
            cursor = self._database.cursor()
        except Exception:
            return Outage.DATABASE
        try:
            listing = self._mailbox.inbox_ids(cursor)
        except Exception:
            return Outage.MAILBOX
        try:
            self._database.add_new(listing.ids, listing.cursor)
        except Exception:
            return Outage.DATABASE
        return None

    def _handle(self, record: Record) -> Outage | None:
        if record.state is not State.WAITING:
            self._finish_interrupted(record.id)
        elif record.tries >= MAX_TRIES:  # the program died during the last one
            self._database.leave(record.id, GAVE_UP)
        elif record.tries and (outage := self._find_outage()):
            return outage  # the rest are second tries too, so they also wait
        elif self._database.start_try(record.id):
            self._judge(record.id)
        return None

    def _find_outage(self) -> Outage | None:
        cursor = self._database.cursor()
        try:
            self._mailbox.inbox_ids(cursor)  # the ids come again in the next round
        except Exception:
            return Outage.MAILBOX
        return None if self._model_works() else Outage.MODEL

    def _judge(self, message_id: str) -> None:
        try:
            raw = self._mailbox.read(message_id)
        except MessageGone:
            self._database.leave(message_id, GONE)
            return
        decision = self._filter(raw)
        if decision.leaves_inbox and self._database.moving_is_on():
            self._move(message_id, decision)
        else:
            self._database.leave(message_id, decision)

    def _after_error(self, message_id: str) -> None:
        """Leave the email in the inbox for another try, or for good after the last."""
        with suppress(Exception):  # the database may be what failed
            record = self._database.get(message_id)
            if record.tries >= MAX_TRIES:
                self._database.leave(message_id, GAVE_UP)

    def _move(self, message_id: str, decision: Decision) -> None:
        with self._database.change_lock():
            # Judging takes a while, so the user may have moved it meanwhile. If the
            # app's label is on it, they put it back, or an earlier try did work.
            try:
                labels = self._mailbox.labels(message_id)
            except MessageGone:
                self._database.leave(message_id, decision)
                return
            if not _is_untouched(labels):
                before = self._database.get(message_id)
                if before.move_started_at and _is_moved(labels):
                    if self._database.start_move(message_id, decision):
                        self._database.set_state(message_id, State.MOVED)
                else:
                    self._database.leave(message_id, decision)
                return
            if not self._database.start_move(message_id, decision):
                return  # the user has just undone it
            try:
                self._mailbox.move_out_of_inbox(message_id)
            except Exception:
                self._settle_move(message_id, just_now=True)
            else:
                self._database.set_state(message_id, State.MOVED)

    def _finish_interrupted(self, message_id: str) -> None:
        with self._database.change_lock():
            state = self._database.get(message_id).state  # it may have changed
            if state is State.MOVING:
                self._settle_move(message_id, just_now=False)
            elif state is State.UNDOING:
                self._finish_undo(message_id)

    def _settle_move(self, message_id: str, *, just_now: bool) -> None:
        """Find out whether a move took effect. It is never repeated from here.

        If it failed just now, the email gets another try. If that was a while ago, the
        user may have put the email back themselves, so it stays in the inbox.
        """
        try:
            labels = self._mailbox.labels(message_id)
        except MessageGone:
            labels = frozenset()
        state = State.LEFT
        if _is_moved(labels):
            state = State.MOVED
        elif just_now and _is_untouched(labels):
            tries = self._database.get(message_id).tries
            state = State.WAITING if tries < MAX_TRIES else State.LEFT
        self._database.set_state(message_id, state)

    def undo(self, message_id: str) -> Undo:
        """Put back an email that the app moved. The app never filters it again.

        This also works after a move whose outcome isn't known, and again after an undo.
        If it fails halfway, check_mail() finishes it.
        """
        try:
            with self._database.change_lock():
                record = self._database.get(message_id)
                if record is None or not record.move_started_at:
                    return Undo.NOT_MOVED
                self._database.start_undo(message_id)
                return self._finish_undo(message_id)
        except Exception:
            log.warning("%s: undo failed", message_id)
            return Undo.FAILED

    def _finish_undo(self, message_id: str) -> Undo:
        try:
            labels = self._mailbox.labels(message_id)
            if APP_LABEL in labels and not labels & {TRASH, SPAM}:
                self._mailbox.put_back(message_id)
                result = Undo.IN_INBOX
            else:  # without the app's label, the user has dealt with it already
                result = Undo.IN_INBOX if INBOX in labels else Undo.LEFT_ALONE
        except MessageGone:
            result = Undo.GONE
        self._database.set_state(message_id, State.UNDONE)
        return result


def _is_untouched(labels: frozenset[str]) -> bool:
    return INBOX in labels and not labels & {APP_LABEL, TRASH, SPAM}


def _is_moved(labels: frozenset[str]) -> bool:
    return APP_LABEL in labels and INBOX not in labels
