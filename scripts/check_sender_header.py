"""Counts how Gmail writes its sender check on real mail. It shows no text from any.

Usage: uv run python scripts/check_sender_header.py
       uv run python scripts/check_sender_header.py --messages 500
       uv run python scripts/check_sender_header.py --test 3
       uv run python scripts/check_sender_header.py --history

It needs the sign-in of scripts/sign_in.py, and only reads. The output is fixed labels
and whole numbers, and nothing is saved. --test counts only the emails in
docs/SENDER_TESTS.md. --history checks something else: whether the Gmail client's rule
for new mail fits what Gmail writes in the mailbox's history.
"""

import sys

if __name__ == "__main__":
    # Before the other imports, as Ctrl+C can come while something is imported. A
    # traceback would show where this folder is.
    def show_failure(kind: type[BaseException], *_: object) -> None:
        stopped = issubclass(kind, KeyboardInterrupt)
        text = "Stopped." if stopped else f"Failed unexpectedly: {kind.__name__}"
        print(text, file=sys.stderr)

    sys.excepthook = show_failure
    sys.unraisablehook = lambda *_: None

import argparse
import re
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard.gmail import Gmail
from inbox_guard.google_http import GoogleError
from inbox_guard.history_check import check_history
from inbox_guard.sender_check import (
    DEFAULT_MESSAGES,
    MAX_MESSAGES,
    TESTS,
    Counts,
    Reading,
    count_messages,
)

SHARING = (
    "Look at these numbers before you share them. They show no text from any email,\n"
    "but they say a little about your mailbox, such as how much is from Gmail users."
)


def number_of_messages(text: str) -> int:
    if not re.fullmatch("[0-9]{1,9}", text) or not 1 <= int(text) <= MAX_MESSAGES:
        raise argparse.ArgumentTypeError(f"it has to be from 1 to {MAX_MESSAGES}")
    return int(text)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Counts how Gmail writes its sender check. Shows no email"
    )
    parser.add_argument(
        "--messages",
        type=number_of_messages,
        default=DEFAULT_MESSAGES,
        metavar="N",
        help="how many of the newest messages to read, with spam and trash: 1 to "
        f"{MAX_MESSAGES}. The default is {DEFAULT_MESSAGES}",
    )
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument(
        "--test",
        choices=["all", *map(str, TESTS)],
        help="count only the test emails, or one of them, by the mark in the subject",
    )
    choice.add_argument(
        "--history",
        action="store_true",
        help="check the client's rule for new mail instead, on the history since about "
        "the oldest of those messages",
    )
    options = parser.parse_args(arguments)
    counts = Counts()
    problem = None
    print("Reading. This can take a few minutes. Stop with Ctrl+C.", flush=True)
    try:
        if options.history:
            print(f"\n{check_history(options.messages)}\n\n{SHARING}")
            return 0
        if not count_messages(Gmail(), counts, options.messages, options.test):
            problem = "Stopped at the time limit. The counts are of what was read."
    except GoogleError as error:
        problem = f"Failed: {error}"
    except KeyboardInterrupt:
        problem = "Stopped."
    except Exception:  # whose text or traceback may hold a part of an email
        problem = "Failed: an unexpected error"
    if counts.all:
        print("Messages with each trait. One message can have several.\n")
        print(counts.report(zeros=not options.test))
        print(f"\n{SHARING}")
    if problem:
        print(f"\n{problem}")
        return 1
    if not counts.all[Reading.COUNTED]:
        print("\nNo messages were counted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
