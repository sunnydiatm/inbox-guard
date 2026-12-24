"""Scores one named filter on the tuning set, and prints the report.

Usage: uv run python scripts/score.py <filter name> [--spam-at-most N] [--datasets DIR]

It can't score the final test set, on purpose. That is a separate step.

Exit code 0 means that the scoring finished, not that the filter passed. Read the report
for that. 1 means that it failed, 2 that the arguments were wrong, and 130 Ctrl-C.
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout, suppress
from datetime import date
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard import datasets
from inbox_guard.decision import Decision
from inbox_guard.filters import FILTERS
from inbox_guard.scoring import report, safe_type_name, score

PROGRESS_SECONDS = 10


class Screen:
    """The script's own way to the screen while everything else is silenced."""

    def __init__(self, out: int, err: int) -> None:
        self._out, self._err = out, err

    def show(self, text: str) -> None:
        os.write(self._out, f"{text}\n".encode())

    def tell(self, text: str) -> None:
        # The terminal may be gone. Raised while scoring, that would look like an error
        # of the filter on that email.
        with suppress(OSError):
            os.write(self._err, f"{text}\n".encode())


@contextmanager
def silence() -> Iterator[Screen]:
    """Drop whatever the filter prints, logs or warns, as it could quote an email.

    This works on the process's output itself, so it also covers threads, errors that
    Python reports on its own, libraries and other programs that the filter starts.
    """
    out, err = os.dup(1), os.dup(2)
    with open(os.devnull, "w", encoding="utf-8", errors="replace") as nowhere:
        os.dup2(nowhere.fileno(), 1)
        os.dup2(nowhere.fileno(), 2)
        try:
            with redirect_stdout(nowhere), redirect_stderr(nowhere):
                yield Screen(out, err)
        finally:
            for stream in (sys.__stdout__, sys.__stderr__):
                stream.flush()  # or text waiting there would show up later
            os.dup2(out, 1)
            os.dup2(err, 2)
            os.close(out)
            os.close(err)


def describe_run() -> str:
    """The date and the code that was used, so that a result can be repeated."""
    try:
        commit = _git("rev-parse", "--short", "HEAD")
        changes = (
            "with"
            if _git("status", "--porcelain", "--untracked-files=normal")
            else "no"
        )
        code = f"commit {commit}, {changes} uncommitted changes"
    except (OSError, subprocess.CalledProcessError):
        code = "commit unknown"
    return f"Run: {date.today()}, {code}"


def _git(*arguments: str) -> str:
    command = ["git", "-C", str(datasets.REPO), *arguments]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def with_progress(
    filter_email: Callable[[bytes], Decision], screen: Screen
) -> Callable[[bytes], Decision]:
    """The same filter, which also prints how many emails it was given."""
    started = 0
    printed = time.monotonic()

    def filter_and_count(raw: bytes) -> Decision:
        nonlocal started, printed
        started += 1
        if time.monotonic() - printed >= PROGRESS_SECONDS:
            printed = time.monotonic()
            screen.tell(f"Scoring email {started:,}")
        return filter_email(raw)

    return filter_and_count


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise ValueError
    return number


def with_fixed_errors(work: Callable[[], int], screen: Screen) -> int:
    """Do the work. However it ends, only a fixed line says why."""
    try:
        return work()
    except KeyboardInterrupt:
        screen.tell("Stopped by Ctrl-C")
        return 130
    except datasets.DatasetError as error:
        screen.tell(f"Failed: {error}")
    except BaseException as error:  # its text, or one it came from, may quote an email
        screen.tell(f"Failed: {safe_type_name(error)}")
    return 1


def run(options: argparse.Namespace, screen: Screen) -> int:
    """Score and report."""

    def work() -> int:
        if options.filter not in FILTERS:
            screen.tell(f"Failed: unknown filter. Use one of: {', '.join(FILTERS)}")
            return 1
        code = describe_run()  # first, as the code could change during a long run
        screen.tell("Reading the tuning set")
        result = score(
            datasets.load_tuning(options.datasets),
            with_progress(FILTERS[options.filter], screen),
            spam_at_most=options.spam_at_most,
        )
        screen.show(report(result, datasets.TUNING, options.filter))
        screen.show(code)
        return 0

    return with_fixed_errors(work, screen)


def scoring_parser(description: str) -> argparse.ArgumentParser:
    """The options that both scoring scripts have."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("filter", help=f"one of: {', '.join(FILTERS)}")
    parser.add_argument(
        "--spam-at-most",
        type=_positive,
        metavar="N",
        help="score only a sample of the spam, with this many from each source",
    )
    parser.add_argument(
        "--datasets",
        type=Path,
        default=datasets.DATASETS,
        metavar="DIR",
        help="the folder that holds the downloaded datasets",
    )
    return parser


def read_options(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = scoring_parser("Score a filter on the tuning set.")
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    options = read_options(arguments)
    with silence() as screen:
        return run(options, screen)


def run_as_program(
    options: argparse.Namespace, run: Callable[[argparse.Namespace, Screen], int]
) -> NoReturn:
    """Like main, but the process ends while it is still silenced.

    So nothing the filter left behind can print on the way out, and neither can a
    traceback, which could quote an email.
    """
    with silence() as screen:
        code = 1

        def stop(*_) -> NoReturn:
            """Ends at once on Ctrl-C, so there is no time for a second one."""
            try:
                screen.tell("Stopped by Ctrl-C")
            finally:
                os._exit(130)

        try:
            signal.signal(signal.SIGINT, stop)
            code = run(options, screen)
        finally:
            os._exit(code)


if __name__ == "__main__":
    run_as_program(read_options(), run)
