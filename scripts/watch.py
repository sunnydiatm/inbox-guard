"""Checks new Gmail every few minutes in watch-only mode: it decides, and moves nothing.

Usage: uv run python scripts/watch.py            runs until Ctrl+C
       uv run python scripts/watch.py --once     checks once
       uv run python scripts/watch.py --summary  shows counts of what it decided
       uv run python scripts/watch.py --links    links to what it would have filtered

It shows only counts and fixed text, except with --links, which prints message ids.
"""

import sys

if __name__ == "__main__":
    # Ctrl+C can come at any time, even while something is imported. A traceback would
    # show where this folder is, so from here on there is none, in any thread. An
    # error's text could hold anything, so only its type is named.
    def show(kind, *_):
        stopped = issubclass(kind, KeyboardInterrupt)
        failed = f"It failed unexpectedly and has stopped: {kind.__name__}."
        print("Stopped." if stopped else f"{failed} Start it again.", file=sys.stderr)

    sys.excepthook = show
    sys.unraisablehook = lambda *_: None

    import threading  # only now, as Ctrl+C can come during this too

    threading.excepthook = lambda *_: None

import argparse
import logging
import sqlite3
import time
from collections import Counter
from contextlib import suppress
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard.database import Database, Record, State, WrongVersion
from inbox_guard.gmail_mailbox import GmailMailbox
from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.google_sign_in import access_token
from inbox_guard.guard import ODD_ID, Guard, Outage
from inbox_guard.local_model import ModelError, require_model
from inbox_guard.local_model import Problem as ModelProblem
from inbox_guard.summary import (
    AFTER_GAP,
    COLUMNS,
    GAP_NOTE,
    WAITING,
    links,
    outcome,
    summary,
)

MINUTES = 5  # between two rounds
MAX_MINUTES = 30  # after repeated failures
STEP_SECONDS = 10
PROGRESS_EVERY = 10  # emails

WATCH_ONLY = "Watch-only mode: this records decisions and moves no email."
MOVING_IS_ON = (
    "Moving mail is switched on, but this version can only watch, so it doesn't run."
)
DATABASE_FAILED = (
    "The app's folder or its database can't be used. Check that the disk isn't full, "
    "and that you can open the folder."
)
WRONG_VERSION = (
    "The database is from another version of this app. If you have a newer version, "
    "use that one. Otherwise stop all copies of the app and delete the database. That "
    "deletes all decisions so far, your lists and the undo history:\n"
    "rm ~/Library/Application\\ Support/inbox-guard/inbox-guard.sqlite3*"
)
AGAIN = "Fix this first, then start it again."
# The text of NOT_SIGNED_IN has the command already.
NEEDS_SIGN_IN = {
    Problem.REVOKED,
    Problem.LACKS_ACCESS,
    Problem.TOKEN_FILE,
    Problem.WRONG_SCOPE,
}


def say(text: str) -> None:
    print(text, flush=True)


def say_now(text: str) -> None:
    say(f"{datetime.now():%b %d %H:%M}  {text}")


class CountingGuard(Guard):
    """Shows how far a round is, as counts."""

    def check_mail(self) -> Counter[str]:
        self.outcomes: Counter[str] = Counter()
        return super().check_mail()

    def _try(self, record: Record) -> Outage | None:
        outage = super()._try(record)
        record = self._database.get(record.id)
        self.outcomes[outcome(record.verdict, record.reason, record.never_move)] += 1
        if self.outcomes.total() % PROGRESS_EVERY == 0:
            say_now(f"Done in this round: {self.done()}. Waiting: {self.waiting()}.")
        return outage

    def done(self) -> int:
        return self.outcomes.total() - self.outcomes[WAITING]

    def waiting(self) -> int:
        """All that wait, also those that this round didn't get to."""
        with suppress(sqlite3.Error):
            unfinished = self._database.unfinished()
            return sum(record.state is State.WAITING for record in unfinished)
        return 0  # the outage of the database is shown anyway


def wait(seconds: float) -> None:
    """Goes by two clocks. Only the first goes on while the Mac sleeps, so that a round
    starts soon after it wakes. The second is there in case the first is set back."""
    clock, awake = time.time(), time.monotonic()
    while max(time.time() - clock, time.monotonic() - awake) < seconds:
        time.sleep(STEP_SECONDS)


def database_text(error: Exception) -> str:
    return WRONG_VERSION if isinstance(error, WrongVersion) else DATABASE_FAILED


def model_text(error: ModelError) -> str:
    text = f"The local model can't be used: {error}."
    if str(error) == ModelProblem.UNREACHABLE:
        text += " Check that Ollama is open."
    return text


def gmail_text(problem: Problem) -> str:
    text = f"Gmail can't be used: {problem}."
    if problem in NEEDS_SIGN_IN:
        text += " To sign in, run: uv run python scripts/sign_in.py"
    return text


def why(outage: str, mailbox: GmailMailbox) -> str:
    if outage == Outage.MAILBOX and mailbox.last_problem:
        return gmail_text(mailbox.last_problem)
    if outage == Outage.MODEL:
        try:
            require_model()
        except ModelError as error:
            return model_text(error)
        return (
            "The local model is installed, but it failed or took too long. "
            "If this goes on, quit Ollama and open it again."
        )
    if outage == Outage.OTHER_GUARD:
        return "Another copy of this program is checking right now."
    if outage == Outage.DATABASE:
        return DATABASE_FAILED
    return f"Stopped early: {outage}."


def one_round(guard: CountingGuard, mailbox: GmailMailbox, once: bool) -> str | None:
    """Returns the outage that ended it early, if there was one."""
    mailbox.last_problem = None
    seen = guard.check_mail()
    counts = guard.outcomes
    outage = next((o for o in Outage if seen[o]), None)
    if guard.done():
        parts = [
            f"{label.capitalize()}: {counts[what]}."
            for what, label in COLUMNS.items()
            if what != AFTER_GAP or counts[what]
        ]
        say_now(f"Done: {guard.done()}. {' '.join(parts)}")
        if counts[AFTER_GAP]:
            say_now(GAP_NOTE)
    elif not outage and not counts:
        say_now("No new email.")
    if outage != Outage.OTHER_GUARD and (waiting := guard.waiting()):
        then = "start" if once else "round"
        say_now(f"Waiting to be checked: {waiting}. The next {then} tries again.")
    if seen[ODD_ID]:
        say_now(f"{seen[ODD_ID]} {ODD_ID}.")
    if outage:
        say_now(why(outage, mailbox))
    return outage


def watch(once: bool) -> int:
    say(WATCH_ONLY)
    try:
        require_model()
    except ModelError as error:
        say(f"Not started. {model_text(error)}")
        say(AGAIN)
        return 1
    try:
        database = Database()
    except (OSError, sqlite3.Error) as error:
        say(f"Not started. {database_text(error)}")
        say(AGAIN)
        return 1
    try:
        if database.moving_is_on():
            say(f"Not started. {MOVING_IS_ON}")
            return 1
        try:
            access_token()
        except GoogleError as error:
            say(f"Not started. {gmail_text(error.problem)}")
            say(AGAIN)
            return 1
        if not once:
            say(f"It checks every {MINUTES} minutes. Stop it with Ctrl+C.")
        return _rounds(database, once)
    finally:
        database.close()


def _rounds(database: Database, once: bool) -> int:
    mailbox = GmailMailbox()
    guard = CountingGuard(mailbox, database)
    failures = 0
    first = database.cursor() is None
    while True:
        if database.moving_is_on():
            say(f"Stopped. {MOVING_IS_ON}")
            return 1
        outage = one_round(guard, mailbox, once)
        if first and not outage:
            say_now(
                "The first start worked. Only email that arrives from now on counts."
            )
        if once:
            if outage:
                say("Run this again later.")
            return 1 if outage else 0
        # Another copy that is checking isn't a failure.
        failed = outage and outage != Outage.OTHER_GUARD
        first = first and failed  # another copy has made the first start itself
        failures = failures + 1 if failed else 0
        minutes = min(MINUTES * 2 ** max(0, failures - 1), MAX_MINUTES)
        if failed:
            say_now(f"Leave this open. It tries again in {minutes} minutes.")
        elif outage:
            say_now(
                "One copy is enough, so you can close this window. If you leave it "
                f"open, it tries again in {minutes} minutes."
            )
        wait(minutes * 60)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Checks new Gmail in watch-only mode. It moves nothing."
    )
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--once", action="store_true", help="check once, then stop")
    choice.add_argument(
        "--summary", action="store_true", help="show counts of what was decided"
    )
    choice.add_argument(
        "--links",
        action="store_true",
        help="show a Gmail link to each email that would have been filtered",
    )
    options = parser.parse_args(arguments)
    # The guard's messages hold ids. Without this, Python would print its warnings.
    logging.getLogger("inbox_guard").addHandler(logging.NullHandler())
    try:
        if options.summary or options.links:
            say(WATCH_ONLY)
            say(links() if options.links else summary())
            if options.summary:
                say("Outages aren't saved. The window where it runs shows them.")
            return 0
        return watch(options.once)
    except sqlite3.Error as error:
        say(database_text(error))
        say("Then run this again.")
        return 1
    except KeyboardInterrupt:
        say("\nStopped. Start it again at any time, and it goes on from here.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
