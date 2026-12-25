"""Checks new Gmail every few minutes in watch-only mode: it decides, and moves nothing.

Usage: uv run python scripts/watch.py            runs until Ctrl+C
       uv run python scripts/watch.py --once     checks once
       uv run python scripts/watch.py --summary  shows counts of what it decided
       uv run python scripts/watch.py --links    links to what it would have filtered

It shows only counts and fixed text, except with --links, which prints message ids.
"""

import argparse
import logging
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard.database import Database, State
from inbox_guard.decision import Verdict
from inbox_guard.gmail_mailbox import GmailMailbox
from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.google_sign_in import access_token
from inbox_guard.guard import ODD_ID, Guard, Outage
from inbox_guard.local_model import ModelError, require_model
from inbox_guard.summary import NOT_CHECKED, WAITING, links, outcome, summary

MINUTES = 5  # between two rounds
MAX_MINUTES = 30  # after repeated failures
STEP_SECONDS = 10
PROGRESS_EVERY = 10  # emails

WATCH_ONLY = "Watch-only mode: this records decisions and moves no email."
MOVING_IS_ON = (
    "Moving mail is switched on, but this version can only watch, so it doesn't run."
)
NEEDS_SIGN_IN = {
    Problem.NOT_SIGNED_IN,
    Problem.REVOKED,
    Problem.LACKS_ACCESS,
    Problem.TOKEN_FILE,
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

    def _report(self, message_id: str, seen: Counter[str]) -> None:
        super()._report(message_id, seen)
        record = self._database.get(message_id)
        self.outcomes[outcome(record.verdict, record.reason)] += 1
        done = self.outcomes.total()
        if done % PROGRESS_EVERY == 0:
            unfinished = self._database.unfinished()
            left = sum(record.state is State.WAITING for record in unfinished)
            say_now(f"{done} emails done in this round, {left} waiting.")


def wait(seconds: float) -> None:
    """Goes by two clocks. Only the first goes on while the Mac sleeps, so that a round
    starts soon after it wakes. The second is there in case the first is set back."""
    clock, awake = time.time(), time.monotonic()
    while max(time.time() - clock, time.monotonic() - awake) < seconds:
        time.sleep(STEP_SECONDS)


def why(outage: str, mailbox: GmailMailbox) -> str:
    if outage == Outage.MAILBOX and mailbox.last_problem:
        text = f"Gmail can't be used: {mailbox.last_problem}."
        if mailbox.last_problem in NEEDS_SIGN_IN:
            text += (
                " To sign in, run this in another window: "
                "uv run python scripts/sign_in.py"
            )
        return text
    if outage == Outage.MODEL:
        try:
            require_model()
        except ModelError as error:
            return f"The local model can't be used: {error}."
        return "The local model is installed, but it failed or took too long."
    return f"Stopped early: {outage}."


def one_round(guard: CountingGuard, mailbox: GmailMailbox) -> str | None:
    """Returns the outage that ended it early, if there was one."""
    mailbox.last_problem = None
    seen = guard.check_mail()
    counts = guard.outcomes
    outage = next((o for o in Outage if seen[o]), None)
    if counts.total() > counts[WAITING]:
        say_now(
            f"Checked: {counts.total() - counts[WAITING]}. "
            f"Would be filtered: {counts[Verdict.FILTER]}. "
            f"Would stay: {counts[Verdict.KEEP] + counts[Verdict.UNSURE]}. "
            f"Couldn't be checked: {counts[NOT_CHECKED]}."
        )
    elif not outage and not counts:
        say_now("No new email.")
    if counts[WAITING]:
        say_now(f"Failed for now: {counts[WAITING]}. This is tried again.")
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
        say(f"Not started. The local model can't be used: {error}.")
        say("Check that Ollama is open, then start this again.")
        return 1
    try:
        database = Database()
    except (OSError, sqlite3.Error):
        say("Not started. The app's folder or its database can't be used.")
        return 1
    try:
        if database.moving_is_on():
            say(f"Not started. {MOVING_IS_ON}")
            return 1
        try:
            access_token()
        except GoogleError as error:
            say(f"Not started. Gmail can't be used: {error}.")
            if error.problem in NEEDS_SIGN_IN:
                say("To sign in, run: uv run python scripts/sign_in.py")
            return 1
        if database.cursor() is None:
            say("This is the first start. Only email that arrives from now on counts.")
        if not once:
            say(f"It checks every {MINUTES} minutes. Stop it with Ctrl+C.")
        return _rounds(database, once)
    finally:
        database.close()


def _rounds(database: Database, once: bool) -> int:
    mailbox = GmailMailbox()
    guard = CountingGuard(mailbox, database)
    failures = 0
    while True:
        if database.moving_is_on():
            say(f"Stopped. {MOVING_IS_ON}")
            return 1
        outage = one_round(guard, mailbox)
        if once:
            return 1 if outage else 0
        # Another copy that is checking isn't a failure.
        failed = outage and outage != Outage.OTHER_GUARD
        failures = failures + 1 if failed else 0
        minutes = min(MINUTES * 2 ** max(0, failures - 1), MAX_MINUTES)
        if failed:
            say_now(f"It goes on by itself. Next try in {minutes} minutes.")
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
    except sqlite3.Error:
        say("The app's database can't be used right now. Try again.")
        return 1
    except KeyboardInterrupt:
        say("\nStopped. Start it again at any time, and it goes on from here.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
