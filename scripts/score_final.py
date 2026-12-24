"""Scores one named filter on the final test set. This can be done ONCE, ever.

Usage: uv run python scripts/score_final.py <filter name> --use-the-only-try
       [--spam-at-most N] [--datasets DIR]

Before the first email is scored, final-score.json in the repo records that the test set
has been used. Commit that file. From then on, only the same run is accepted.

If the run is interrupted, give the same command again. It continues where it stopped,
because each result is saved in the datasets folder, without any email text. Nothing but
final-score.json may have changed in the repo since the start, whether it is committed
or not. A finished run shows its report again and scores nothing.

The exit codes are those of score.py. 1 also means that the run was refused or stopped.
"""

import argparse
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from itertools import chain
from math import isfinite
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard import datasets, local_model
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS, uses_model
from inbox_guard.scoring import InvalidDecision, report, safe_type_name, score
from scripts import score as tuning_script

RECORD = "final-score.json"  # in the repo
PROGRESS = "final-score-progress.jsonl"  # in the datasets folder
_ALL_BUT_RECORD = ("--", ".", f":(exclude){RECORD}")


class Refused(Exception):
    """The run may not start or go on. The message is fixed text, never an email's."""


class Stopped(BaseException):
    """Ends the run at once. score() would count an Exception as the email's result."""


class Outcome(NamedTuple):
    """What came of one email. This is all that is saved about it, next to its id."""

    verdict: str | None
    error: str | None  # the type's name, if the filter failed on this email
    model: list[str]  # the kind of model answer, if the email got that far


class Progress:
    """The outcomes so far, in a file. Its first line says which run they are from."""

    def __init__(self, folder: Path) -> None:
        self.run: dict | None = None
        self.outcomes: dict[str, Outcome] = {}
        try:
            self._file = (folder / PROGRESS).open("a+b")
        except OSError:
            raise Refused(
                "the datasets folder is missing or can't be written"
            ) from None
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("another final run is going on") from None
        self._file.seek(0)
        data = self._file.read()
        # A crash can leave half a line at the end. That email is scored again.
        whole = data[: data.rfind(b"\n") + 1]
        self._file.truncate(len(whole))
        try:
            first, *rest = [json.loads(line) for line in whole.splitlines()] or [None]
            self.run = first
            for message_id, verdict, error, model in rest:
                if error is None:
                    Verdict(verdict)  # raises unless it is a real one
                self.outcomes[message_id] = Outcome(verdict, error, model)
        except (ValueError, TypeError):
            raise Refused(f"{PROGRESS} is damaged") from None

    def start(self, run: dict) -> None:
        self._file.truncate(0)
        self._write(run)
        _sync_folder(Path(self._file.name).parent)

    def save(self, message_id: str, outcome: Outcome) -> None:
        self._write([message_id, *outcome])

    def close(self) -> None:
        self._file.close()

    def _write(self, line: dict | list) -> None:
        self._file.write(json.dumps(line).encode() + b"\n")
        self._file.flush()
        os.fsync(self._file.fileno())


def _sync_folder(folder: Path) -> None:
    """Without this, a new file's name can be lost in a power cut."""
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_record(run: dict) -> None:
    with (datasets.REPO / RECORD).open("x") as file:
        file.write(json.dumps(run, indent=2) + "\n")
        file.flush()
        os.fsync(file.fileno())
    _sync_folder(datasets.REPO)


def _git(*arguments: str) -> str:
    try:
        return tuning_script._git(*arguments)
    except (OSError, subprocess.CalledProcessError):
        raise Refused("Git can't tell which code this is") from None


def identify_run(options: argparse.Namespace, digest: str | None) -> tuple[dict, bool]:
    """What identifies the run, and whether it started earlier. Refuses any other."""
    run = {
        "date": str(date.today()),
        "commit": _git("rev-parse", "HEAD"),
        "filter": options.filter,
        "spam_at_most": options.spam_at_most,
        "model": digest,
    }
    status = ("status", "--porcelain", "--untracked-files=normal")
    try:
        text = (datasets.REPO / RECORD).read_text()
    except FileNotFoundError:
        if _git(*status):
            raise Refused("there are uncommitted changes") from None
        # Branches are shared between worktrees, so this also sees another one's record.
        if _git("log", "--all", "--full-history", "--format=%h", "--", RECORD):
            raise Refused(
                f"the final test set was already used. {RECORD} is in Git's history"
            ) from None
        return run, False

    try:
        record = json.loads(text)
        same = record == run | {"date": record["date"], "commit": record["commit"]}
    except (ValueError, TypeError, KeyError):
        raise Refused(f"{RECORD} is damaged") from None
    if not same:
        raise Refused(
            f"the final test set was already used. {RECORD} names another filter, "
            "other options or another model"
        )
    if _git(*status, *_ALL_BUT_RECORD) or _git(
        "diff-tree", "-r", "--name-only", record["commit"], "HEAD", *_ALL_BUT_RECORD
    ):
        raise Refused(
            "the final test set was already used. Only the same code can resume that "
            f"run, and something other than {RECORD} has changed since its commit"
        )
    return record, True


def resumable(
    filter_email: Callable[[bytes], Decision], progress: Progress
) -> Callable[[bytes], Decision]:
    """The same filter, which saves each outcome and doesn't judge an email twice."""

    def judge(raw: bytes) -> Outcome:
        verdict = error = None
        before = local_model.answers.copy()
        try:
            decision = filter_email(raw)
            if type(decision) is not Decision or type(decision.verdict) is not Verdict:
                raise InvalidDecision
            verdict = decision.verdict.value
        except local_model.ModelError:
            raise Stopped(
                "the local model can't be used. Check Ollama, then give the same "
                "command again to resume"
            ) from None
        except Exception as exception:
            error = safe_type_name(exception)
        kinds = list((local_model.answers - before).elements())
        return Outcome(verdict, error, kinds)

    def judge_or_look_up(raw: bytes) -> Decision:
        message_id = datasets.message_id(raw)
        outcome = progress.outcomes.get(message_id)
        if outcome:
            local_model.answers.update(outcome.model)  # score() reads the difference
        else:
            outcome = judge(raw)
            try:
                progress.save(message_id, outcome)
            except OSError:
                raise Stopped(
                    "the progress can't be saved. Is the disk full?"
                ) from None
        if outcome.error:  # score() counts it by its type's name
            raise type(outcome.error, (Exception,), {})
        return Decision(Verdict(outcome.verdict), "")

    return judge_or_look_up


def score_once(options: argparse.Namespace, screen: tuning_script.Screen) -> None:
    if options.filter not in FILTERS:
        raise Refused(f"unknown filter. Use one of: {', '.join(FILTERS)}")
    filter_email = FILTERS[options.filter]
    has_model = uses_model(filter_email)
    if has_model and not isfinite(local_model.THRESHOLD):
        raise Refused("the model step has no threshold yet")
    run, started = identify_run(options, local_model.DIGEST if has_model else None)
    progress = Progress(options.datasets)
    try:
        if started and progress.run != run:
            raise Refused(
                "the final test set was already used, and the progress of that run "
                "isn't in this datasets folder. Use the folder it was started with"
            )
        if not started and progress.outcomes:
            raise Refused(
                "the final test set was already used from another checkout. "
                f"Resume there, or bring its {RECORD} here"
            )
        if has_model:
            local_model.require_model()

        screen.tell("Reading the final test set")
        messages = datasets.load_final_test_set_to_score_once(options.datasets)
        # The first message comes after all files were checked. A missing file must not
        # use up the only try.
        first = next(messages, None)
        if first is None:
            raise Refused("the final test set is empty")
        if started:
            screen.tell(f"Resuming, with {len(progress.outcomes):,} emails done")
        else:
            progress.start(run)
            write_record(run)
            screen.tell(f"The only try has started. Commit {RECORD}")
        result = score(
            chain([first], messages),
            tuning_script.with_progress(resumable(filter_email, progress), screen),
            spam_at_most=options.spam_at_most,
        )
    finally:
        progress.close()
    screen.show(report(result, "FINAL TEST SET, scored once", options.filter))
    commit = run["commit"][:7]
    screen.show(f"Run: {run['date']}, commit {commit}, no uncommitted changes")


def run(options: argparse.Namespace, screen: tuning_script.Screen) -> int:
    def work() -> int:
        try:
            score_once(options, screen)
            return 0
        except (Refused, local_model.ModelError) as error:
            # Such a ModelError is from before the test set was read.
            screen.tell(f"Refused: {error}")
        except Stopped as error:
            screen.tell(f"Stopped: {error}")
        return 1

    return tuning_script.with_fixed_errors(work, screen)


def read_options(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = tuning_script.scoring_parser(
        "Score a filter on the final test set. This can be done only once, ever."
    )
    parser.allow_abbrev = False
    parser.add_argument(
        "--use-the-only-try",
        action="store_true",
        required=True,
        help="confirms that the finished filter is to be scored now",
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    options = read_options(arguments)
    with tuning_script.silence() as screen:
        return run(options, screen)


if __name__ == "__main__":
    tuning_script.run_as_program(read_options(), run)
