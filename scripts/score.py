"""Scores one named filter on the tuning set, and prints the report.

Usage: uv run python scripts/score.py <filter name> [--spam-at-most N] [--datasets DIR]

It can't score the final test set, on purpose. That is a separate step.
"""

import argparse
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard import datasets
from inbox_guard.decision import Decision
from inbox_guard.filters import FILTERS
from inbox_guard.scoring import report, score

PROGRESS_SECONDS = 10


def describe_run() -> str:
    """The date and the code that was used, so that a result can be repeated."""
    try:
        commit = _git("rev-parse", "--short", "HEAD")
        changes = "with" if _git("status", "--porcelain") else "no"
        code = f"commit {commit}, {changes} uncommitted changes"
    except (OSError, subprocess.CalledProcessError):
        code = "commit unknown"
    return f"Run: {date.today()}, {code}"


def _git(*arguments: str) -> str:
    command = ["git", "-C", str(datasets.REPO), *arguments]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def with_progress(
    filter_email: Callable[[bytes], Decision],
) -> Callable[[bytes], Decision]:
    """The same filter, which also prints how many emails it was given."""
    started = 0
    printed = time.monotonic()

    def filter_and_count(raw: bytes) -> Decision:
        nonlocal started, printed
        started += 1
        if time.monotonic() - printed >= PROGRESS_SECONDS:
            printed = time.monotonic()
            print(f"Scoring email {started:,}", file=sys.stderr, flush=True)
        return filter_email(raw)

    return filter_and_count


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise ValueError
    return number


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score a filter on the tuning set.")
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
    options = parser.parse_args(arguments)
    if options.filter not in FILTERS:
        print(
            f"Failed: unknown filter. Use one of: {', '.join(FILTERS)}", file=sys.stderr
        )
        return 1
    run = describe_run()  # first, as the code could change during a long run
    print("Reading the tuning set", file=sys.stderr, flush=True)
    try:
        result = score(
            datasets.load_tuning(options.datasets),
            with_progress(FILTERS[options.filter]),
            spam_at_most=options.spam_at_most,
        )
    except datasets.DatasetError as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    print(report(result, datasets.TUNING, options.filter))
    print(run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
