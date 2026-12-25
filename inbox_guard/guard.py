"""Judges new email, records each decision, and moves or puts back messages.

The order of the steps is what makes it safe. A try is counted before an email is read,
so that one that crashes the program can't do so for ever. A change is recorded before
it is made, so that the user can always undo it.

Errors are never logged with their text, because it could quote an email.
"""

import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from functools import partial

from inbox_guard import local_model
from inbox_guard.database import Database, LockTimeout, Record, State
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import first_sure
from inbox_guard.header_signals import check_headers
from inbox_guard.lists import Lists, check_lists
from inbox_guard.mailbox import (
    APP_LABEL,
    INBOX,
    SPAM,
    TRASH,
    Mailbox,
    MailboxError,
    MessageGone,
    is_message_id,
)

log = logging.getLogger(__name__)

MAX_TRIES = 3  # for one email. A try that an outage spoiled doesn't count
GAVE_UP = Decision(Verdict.UNSURE, "it could not be checked")
GONE = Decision(Verdict.UNSURE, "it was deleted before it was checked")

# About as long as the longest text that the model gets, as a slow computer may manage
# only short ones.
_MADE_UP_TEXT = "Hello Bob, our meeting has moved to Tuesday at ten.\n" * 65


ODD_ID = "left out because of an odd id"


class Outage(StrEnum):
    """Why a round of check_mail() ended early. The emails wait for the next one."""

    OTHER_GUARD = "another guard is checking the mail right now"
    MAILBOX = "the mailbox can't be reached"
    MODEL = "the local model can't be used"
    DATABASE = "the database can't be used"


class Undo(StrEnum):
    IN_INBOX = "it is in the inbox"
    LEFT_ALONE = "it is in the trash or in spam, so it stays there"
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
        self._model_checked = False  # in this round
        self._lists = Lists()  # each round loads them

    def _all_steps(self, raw: bytes) -> Decision:
        # This uses the form of the model step that raises. The other one would turn an
        # outage into "no opinion", which would be recorded as final.
        lists = partial(check_lists, self._lists)
        return first_sure(lists, check_headers, local_model.check_model)(raw)

    def check_mail(self) -> Counter[str]:
        """One round: settle earlier changes, then judge what is new.

        Returns how many emails are now in which State, how many had an ODD_ID, and the
        Outage that ended the round early, if there was one.
        """
        seen: Counter[str] = Counter()
        try:
            with self._database.round_lock() as mine:
                outage = self._round(seen) if mine else Outage.OTHER_GUARD
        except Exception:  # those about one email don't get here
            outage = Outage.DATABASE
        if outage:
            log.warning("stopped early: %s", outage)
            seen[outage] += 1
        return seen

    def _round(self, seen: Counter[str]) -> Outage | None:
        if outage := self._list_new(seen):
            return outage
        for record in self._database.unfinished():
            if record.state is not State.WAITING:
                settled = False
                with suppress(Exception):  # a later round tries again
                    self._settle(record.id)
                    settled = True
                if not settled:
                    log.warning("%s: not settled yet", record.id)
                self._report(record.id, seen)
        # Loaded once, so that a broken list is an outage and not each email's fault.
        self._lists = self._database.lists()
        self._model_checked = False
        checked = False  # whether everything works, before the first second try
        done: set[str] = set()
        while record := self._next(done):
            if record.attempts:
                # New mail may have come in, and it goes before second tries.
                if outage := self._list_new(seen):
                    return outage
                record = self._next(done) or record
            first = record.attempts and not checked
            if first:
                if outage := self._outage():
                    return outage
                checked = True
            done.add(record.id)
            outage = self._try(record, all_worked=bool(first))
            self._report(record.id, seen)
            if outage:
                return outage
        return None

    def _next(self, done: set[str]) -> Record | None:
        for record in self._database.unfinished():
            if record.state is State.WAITING and record.id not in done:
                return record
        return None

    def _list_new(self, seen: Counter[str]) -> Outage | None:
        cursor = self._database.cursor()
        listing = None
        with suppress(Exception):
            listing = self._mailbox.delivered(cursor)
        if listing is None:
            return Outage.MAILBOX
        odd = self._database.add_new(
            listing.ids, listing.cursor, never_move=listing.by_time
        )
        if odd:
            log.warning("left out %d messages with an odd id", odd)
            seen[ODD_ID] += odd
        return None

    def _report(self, message_id: str, seen: Counter[str]) -> None:
        now = self._database.get(message_id)
        seen[now.state] += 1
        log.info("%s: %s, %s", now.id, now.verdict or "no verdict", now.state)

    # Judging

    def _try(self, record: Record, all_worked: bool) -> Outage | None:
        """Judge one email. An error leaves it for another try, or for good.

        An outage that an error reveals ends the round, and the try doesn't count. But
        an email could cause the outage itself, each time. So the try does count if
        everything had just worked.
        """
        if record.tries >= MAX_TRIES:  # the program died during the last one
            self._database.leave(record.id, GAVE_UP)
            return None
        if not self._database.start_try(record.id):
            return None  # the user has just undone it
        # The error is handled after the "except" blocks. Within one, Python would show
        # it along with any later error, and it can quote the email.
        failed = None
        try:
            self._judge(record)
        except MailboxError:
            failed = MailboxError
        except local_model.ModelError:
            failed = local_model.ModelError
        except (sqlite3.OperationalError, LockTimeout):  # it is locked, or read-only
            failed = LockTimeout
        except Exception:
            failed = Exception
        if not failed:
            return None
        outage = None
        if failed is MailboxError:
            # Without another email to read, nothing shows whose problem it is.
            known = self._known_email()
            outage = self._mailbox_outage(known) if known else Outage.MAILBOX
            all_worked = all_worked and known is not None
        elif failed is local_model.ModelError:
            outage = self._model_outage()
        elif failed is LockTimeout:
            outage, all_worked = Outage.DATABASE, False
        if outage and not all_worked:
            self._database.forget_try(record.id)
        elif record.tries + 1 >= MAX_TRIES:
            self._database.leave(record.id, GAVE_UP)
        return outage

    def _model_outage(self) -> Outage | None:
        """Asks the model at most once in a round, as each question can take a minute.

        After that, an error can't be told from an outage, so it is taken for one.
        """
        if self._model_checked:
            return Outage.MODEL
        self._model_checked = True
        return None if self._model_works() else Outage.MODEL

    def _known_email(self) -> str | None:
        """An email that could be read before, to find out if reading works now."""
        return self._database.last_judged(GAVE_UP.reason, GONE.reason)

    def _outage(self) -> Outage | None:
        if outage := self._mailbox_outage(self._known_email()):
            return outage
        # If the model was asked before in this round, it worked.
        return None if self._model_checked else self._model_outage()

    def _mailbox_outage(self, known: str | None) -> Outage | None:
        cursor = self._database.cursor()
        try:
            # The ids come again in the next round, as the cursor isn't saved.
            self._mailbox.delivered(cursor)
            if known:
                self._mailbox.read(known)
                self._mailbox.labels(known)
        except MessageGone:  # an answer too
            return None
        except Exception:
            return Outage.MAILBOX
        return None

    def _judge(self, record: Record) -> None:
        raw = None
        with suppress(MessageGone):
            raw = self._mailbox.read(record.id)
        decision = GONE if raw is None else self._filter(raw)
        if (
            decision.leaves_inbox
            and not record.never_move
            and self._database.moving_is_on()
        ):
            self._move(record.id, decision)
        else:
            self._database.leave(record.id, decision)

    def _move(self, message_id: str, decision: Decision) -> None:
        with self._database.change_lock():
            # Judging takes a while, so the user may have moved it meanwhile.
            labels = self._labels(message_id)
            # The switch too, so it is read again as late as possible.
            if not self._database.moving_is_on():
                self._database.leave(message_id, decision)
                return
            tried = self._database.get(message_id).move_started_at
            if tried and _is_moved(labels):  # an earlier try took effect late
                if self._database.start_move(message_id, decision):
                    self._database.set_state(message_id, State.MOVED)
                return
            if not _is_untouched(labels):
                self._database.leave(message_id, decision)
                return
            if not self._database.start_move(message_id, decision):
                return  # the user has just undone it
            moved = False
            with suppress(Exception):
                self._mailbox.move_out_of_inbox(message_id)
                moved = True
            if moved:
                self._database.set_state(message_id, State.MOVED)
            else:
                self._settle_move(message_id, just_now=True)

    def _labels(self, message_id: str) -> frozenset[str]:
        """None at all if the message was deleted."""
        with suppress(MessageGone):
            return self._mailbox.labels(message_id)
        return frozenset()

    # Settling changes. A request that failed can still take effect later. So an email
    # that the app tried to move is LEFT or UNDONE only after a later round has looked.

    def _settle(self, message_id: str) -> None:
        with self._database.change_lock():
            state = self._database.get(message_id).state  # it may have changed
            if state is State.MOVING:
                self._settle_move(message_id, just_now=False)
            elif state is State.UNDOING:
                self._put_back(message_id)
            elif state is State.LEAVING:
                self._look_again(message_id, State.LEFT)
            elif state is State.RESTORED:
                self._look_again(message_id, State.UNDONE)

    def _settle_move(self, message_id: str, *, just_now: bool) -> None:
        """Find out whether a move took effect. It is never repeated from here.

        If it failed just now, the email gets another try. If that was a while ago, the
        user may have put the email back themselves, so it stays in the inbox.
        """
        labels = self._labels(message_id)
        state = State.LEAVING
        if _is_moved(labels):
            state = State.MOVED
        elif (
            just_now
            and _is_untouched(labels)
            and self._database.get(message_id).tries < MAX_TRIES
        ):
            state = State.WAITING
        self._database.set_state(message_id, state)

    def _look_again(self, message_id: str, final: State) -> None:
        """If a move took effect late, record it or put the email back."""
        try:
            labels = self._mailbox.labels(message_id)
            if _is_moved(labels) and not labels & {TRASH, SPAM}:
                verdict = self._database.get(message_id).verdict
                if (
                    final is State.LEFT
                    and verdict == Verdict.FILTER
                    and self._database.moving_is_on()
                ):
                    self._database.set_state(message_id, State.MOVED)
                else:
                    self._mailbox.put_back(message_id)
                return  # without a new state, so the next round looks again
        except MessageGone:
            pass
        self._database.set_state(message_id, final)

    def undo(self, message_id: str) -> Undo:
        """Put back an email that the app moved. The app never filters it again.

        This also works after a move whose outcome isn't known, and again after an undo.
        If it fails halfway, check_mail() finishes it.
        """
        if not is_message_id(message_id):
            return Undo.NOT_MOVED
        with suppress(Exception), self._database.change_lock():
            record = self._database.get(message_id)
            if record is None or not record.move_started_at:
                return Undo.NOT_MOVED
            self._database.start_undo(message_id)
            return self._put_back(message_id)
        log.warning("%s: undo failed", message_id)
        return Undo.FAILED

    def _put_back(self, message_id: str) -> Undo:
        """The user asked for it, so where they moved it meanwhile doesn't matter."""
        result = Undo.IN_INBOX
        try:
            labels = self._mailbox.labels(message_id)
            if labels & {TRASH, SPAM}:
                result = Undo.LEFT_ALONE
            elif INBOX not in labels or APP_LABEL in labels:
                self._mailbox.put_back(message_id)
        except MessageGone:
            result = Undo.GONE
        self._database.set_state(message_id, State.RESTORED)
        return result


def _is_untouched(labels: frozenset[str]) -> bool:
    return INBOX in labels and not labels & {APP_LABEL, TRASH, SPAM}


def _is_moved(labels: frozenset[str]) -> bool:
    return APP_LABEL in labels and INBOX not in labels
