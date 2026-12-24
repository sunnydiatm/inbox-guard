"""Scores one named filter on the final test set. This can be done ONCE, ever.

Usage: uv run python scripts/score_final.py <filter name> --use-the-only-try
       [--spam-at-most N] [--datasets DIR]

Before the first email is scored, final-score.json in the repo records that the test set
has been used. Commit that file, alone. From then on, only the same run is accepted.

If the run is interrupted, give the same command again. It continues where it stopped,
because each result is saved in the datasets folder, without any email text. Nothing but
final-score.json may have changed in the repo since the start, whether it is committed
or not. Ollama and Python must stay the same version too. A finished run shows its
report again and scores nothing.

If the model fails on an email but still answers a made-up one clearly, the email is
tried again. After 3 tries it counts as an error. If the made-up one gets no clear
answer, or 3 emails in a row fail like this, the run stops and can be resumed.

The exit codes are those of score.py. 1 also means that the run was refused or stopped.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import date
from itertools import chain
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard import datasets, local_model
from inbox_guard.decision import Decision, Verdict
from inbox_guard.email_text import email_text
from inbox_guard.filters import FILTERS, uses_model
from inbox_guard.scoring import (
    InvalidDecision,
    is_safe_name,
    report,
    safe_type_name,
    score,
)
from scripts import score as tuning_script

RECORD = "final-score.json"  # in the repo
PROGRESS = "final-score-progress.jsonl"  # in the datasets folder
FINISHED = "final-score-report.json"  # next to it, once the run is finished
_ALL_BUT_RECORD = ("--", ".", f":(exclude){RECORD}")


# Asked to find out whether the model works. It is cut to the longest text that the
# model can get, as a slow computer may manage only short ones.
MADE_UP_EMAIL = email_text(
    b"From: "
    + b"Ana Martin for the walking group and the garden club of the old mill road, " * 5
    + b"\nSubject: "
    + b"Our meeting has moved to Tuesday at ten, and the walk is now on Friday. " * 9
    + b"\n\n"
    + b"Hello Bob, our meeting has moved to Tuesday at ten, because the hall is being "
    b"painted on Monday. Please bring the notes from last time and the list of names. "
    b"On Friday we walk along the river to the old mill, about two hours in all. If it "
    b"rains, we stay in the cafe next to the station and plan the summer trip. Carla "
    b"has the keys to the garden shed and will bring the tools back. See you there. "
    * 9
)
HEALTH_TRIES = 3  # with the made-up email
HEALTH_WAIT_SECONDS = 10  # between them, so that a model can finish restarting
MODEL_TRIES = 3  # for one email, as long as the model is healthy
FAILURES_IN_A_ROW = 3  # that many emails failing like this is an outage after all
MODEL_KINDS = {
    local_model.REPLY,
    local_model.NOT_SENT,
    local_model.UNCLEAR,
    local_model.CLEAR,
}
MODEL_ERROR = local_model.ModelError.__name__
OLLAMA_ADVICE = "Check Ollama, then give the same command again"
DISK_ADVICE = (
    "a file can't be written. Is the disk full? Make room, then give the same command "
    "again"
)


class Refused(Exception):
    """The run may not start or go on. The message is fixed text, never an email's."""


class Stopped(BaseException):
    """Ends the run at once. score() would count an Exception as the email's result."""


class Outcome(NamedTuple):
    """What came of one email. This is all that is saved about it, next to its id."""

    verdict: str | None
    error: str | None  # the type's name, if the filter failed on this email
    model: list[str]  # the kind of model answer, if the email got that far

    @property
    def is_valid(self) -> bool:
        """Whether this can have been saved by this script. May raise TypeError."""
        if self.error is None:
            result = self.verdict in [verdict.value for verdict in Verdict]
        else:
            result = self.verdict is None and is_safe_name(self.error)
        kinds = MODEL_KINDS.issuperset(self.model) and len(self.model) <= 1
        return result and type(self.model) is list and kinds


def _damaged(line: int) -> Refused:
    if line == 1:
        return Refused(
            f"line 1 of {PROGRESS} is damaged. It holds the same data as {RECORD}, on "
            "one line, so it can be restored from that"
        )
    return Refused(
        f"line {line:,} of {PROGRESS} is damaged. Remove it and all lines after it, "
        "then give the same command again. Those emails are then scored again"
    )


class Progress:
    """The outcomes so far, in a file. Its first line says which run they are from.

    While this is open, no other run can open it. Reading changes nothing in the file.
    """

    def __init__(self, folder: Path) -> None:
        self.run: dict | None = None
        self.outcomes: dict[str, Outcome] = {}
        try:
            # Unbuffered, so that nothing is left to be written after an error.
            self._file = (folder / PROGRESS).open("a+b", buffering=0)
        except OSError:
            raise Refused(
                "the datasets folder is missing or can't be written"
            ) from None
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.close()
            raise Refused("another final run is going on") from None
        self._finished = folder / FINISHED
        self._file.seek(0)
        data = self._file.read()
        # A crash can leave half a line at the end. That email is scored again.
        self._whole = data.rfind(b"\n") + 1
        try:
            self._read(data[: self._whole].split(b"\n")[:-1])
        except Refused:
            self.close()
            raise

    def _read(self, lines: list[bytes]) -> None:
        for number, line in enumerate(lines, 1):
            try:
                content = json.loads(line)
                if number == 1:
                    self.run = content
                    valid = type(content) is dict
                else:
                    message_id, *rest = content
                    outcome = Outcome(*rest)
                    valid = outcome.is_valid and message_id not in self.outcomes
                    self.outcomes[message_id] = outcome
            except (ValueError, TypeError, RecursionError):
                valid = False
            if not valid:
                raise _damaged(number)

    def refuse_unknown(self, ids: set[str]) -> None:
        for number, message_id in enumerate(self.outcomes, 2):
            if message_id not in ids:
                raise _damaged(number)

    def start(self, run: dict) -> None:
        self._file.truncate(0)
        self._write(run)
        _sync_folder(Path(self._file.name).parent)

    def resume(self) -> None:
        self._file.truncate(self._whole)

    def save(self, message_id: str, outcome: Outcome) -> None:
        self._write([message_id, *outcome])

    def finish(self, text: str) -> None:
        """Keep the report. Without it, a finished run is only put together again."""
        content = {"progress": self._fingerprint(), "report": text}
        with suppress(OSError):
            self._finished.write_text(json.dumps(content))

    def finished_report(self) -> str | None:
        """The report, if it was made from exactly the outcomes that are saved now."""
        with suppress(OSError, ValueError, TypeError, KeyError, RecursionError):
            content = json.loads(self._finished.read_text())
            if content["progress"] == self._fingerprint():
                return str(content["report"])
        return None

    def _fingerprint(self) -> str:
        self._file.seek(0)
        return hashlib.sha256(self._file.read()).hexdigest()

    def close(self) -> None:
        self._file.close()

    def _write(self, line: dict | list) -> None:
        data = json.dumps(line).encode() + b"\n"
        while data:  # one write may take only a part
            data = data[self._file.write(data) :]
        os.fsync(self._file.fileno())


def _sync_folder(folder: Path) -> None:
    """Without this, a new file's name can be lost in a power cut."""
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_record(run: dict) -> None:
    """All or nothing. The file is prepared in Git's own folder, which Git ignores."""
    git_folder = _git("rev-parse", "--absolute-git-dir")
    with NamedTemporaryFile("w", dir=git_folder, prefix="final-score-") as file:
        file.write(json.dumps(run, indent=2) + "\n")
        file.flush()
        os.fsync(file.fileno())
        used = _is_recorded_elsewhere()  # again, as reading the test set took a while
        try:
            if not used:
                os.link(file.name, datasets.REPO / RECORD)
        except FileExistsError:
            used = True
        except OSError as error:
            if error.errno in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise Refused(
                f"{RECORD} can't be written, because the disk that holds the repo "
                "doesn't allow hard links there. Use a checkout on another disk"
            ) from None
        if used:
            raise Refused("the final test set was just used by another run")
    _sync_folder(datasets.REPO)


def _git(*arguments: str) -> str:
    try:
        return tuning_script._git(*arguments)
    except (OSError, subprocess.CalledProcessError):
        raise Refused("Git can't tell which code this is") from None


def _is_recorded_elsewhere() -> bool:
    """Whether Git's history or another worktree of this clone has a record."""
    # Branches are shared between worktrees, so this sees all of them.
    if _git("log", "--all", "--full-history", "--format=%h", "--", RECORD):
        return True
    lines = _git("worktree", "list", "--porcelain", "-z").split("\0")
    folders = [
        line.removeprefix("worktree ") for line in lines if line[:9] == "worktree "
    ]
    return any((Path(folder) / RECORD).exists() for folder in folders)


def _refuse_other_version(name: str, before: object, now: str) -> None:
    if before != now:
        raise Refused(
            "the final test set was already used, and that run can only be resumed "
            f"with the same version of {name}. It was "
            f"{local_model.safe_version(before)} and is now "
            f"{local_model.safe_version(now)}"
        )


def _is_commit(commit: object) -> bool:
    pattern = "[0-9a-f]{40}|[0-9a-f]{64}"
    return isinstance(commit, str) and bool(re.fullmatch(pattern, commit))


def identify_run(options: argparse.Namespace, digest: str | None) -> tuple[dict, bool]:
    """What identifies the run, and whether it started earlier. Refuses any other.

    The caller sets or compares Ollama's version, as only a running Ollama knows it.
    """
    run = {
        "date": str(date.today()),
        "commit": _git("rev-parse", "HEAD"),
        "filter": options.filter,
        "spam_at_most": options.spam_at_most,
        "model": digest,
        "ollama": None,
        "python": platform.python_version(),
    }
    status = ("status", "--porcelain", "--untracked-files=normal")
    try:
        data = (datasets.REPO / RECORD).read_bytes()
    except FileNotFoundError:
        if _git(*status):
            raise Refused("there are uncommitted changes") from None
        if _is_recorded_elsewhere():
            raise Refused(
                f"the final test set was already used. {RECORD} is in Git's history or "
                "in another worktree"
            ) from None
        return run, False

    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        record = None
    if (
        type(record) is not dict
        or record.keys() != run.keys()
        or not _is_commit(record["commit"])
    ):
        raise Refused(f"{RECORD} is damaged. Restore it from Git or a backup")
    changed = [
        name
        for name in ("filter", "spam_at_most", "model")
        if record[name] != run[name]
    ]
    if changed:
        raise Refused(
            "the final test set was already used, and only the same run can be "
            f"resumed. Different from {RECORD}: {', '.join(changed)}"
        )
    _refuse_other_version("Python", record["python"], run["python"])
    if _git(*status, *_ALL_BUT_RECORD) or _git(
        "diff-tree",
        "-r",
        "--name-only",
        record["commit"],
        "HEAD",
        *_ALL_BUT_RECORD,
    ):
        raise Refused(
            "the final test set was already used. Only the same code can resume that "
            f"run, and something other than {RECORD} has changed since its commit"
        )
    return record, True


def _why_model_is_down(error: local_model.ModelError) -> str:
    """Gives a reason only from the fixed list. Any other text could quote an email."""
    known = error.args and type(error.args[0]) is local_model.Problem
    return "the local model can't be used" + (f" ({error.args[0]})" if known else "")


def check_health(version: str) -> bool:
    """Stop unless the model gives a clear answer to the made-up email.

    Returns False if it did so only after a while, as when it was just restarting. This
    counts no model answer.
    """
    for number in range(HEALTH_TRIES):
        if number:
            time.sleep(HEALTH_WAIT_SECONDS)
        try:
            now = local_model.ollama_version()
            if now != version:
                raise Stopped(
                    f"Ollama was {local_model.safe_version(version)} and is now "
                    f"{local_model.safe_version(now)}. The run needs the same version "
                    "throughout"
                )
            if local_model.confidence(MADE_UP_EMAIL) is not None:
                return number == 0
            why = "the local model gives no clear answer to a made-up email"
        except local_model.ModelError as error:
            why = _why_model_is_down(error)
    raise Stopped(f"{why}. {OLLAMA_ADVICE}")


class Resumable:
    """The same filter, which saves each outcome and doesn't judge an email twice."""

    def __init__(
        self,
        filter_email: Callable[[bytes], Decision],
        progress: Progress,
        version: str | None,
    ) -> None:
        self._filter, self._progress, self._version = filter_email, progress, version
        # Model failures that aren't saved yet. They are blamed on the emails only once
        # the model has answered a later one, or at the end.
        self._waiting: dict[str, Outcome] = {}

    def __call__(self, raw: bytes) -> Decision:
        message_id = datasets.message_id(raw)
        outcome = self._progress.outcomes.get(message_id)
        if not outcome:
            before = local_model.answers.copy()
            outcome = self._judge(raw)
            local_model.answers.clear()  # it also holds the tries that didn't count
            local_model.answers.update(before)
            self._save(message_id, outcome)
        local_model.answers.update(outcome.model)  # score() reads the difference
        if outcome.error:  # score() counts it by its type's name
            raise type(outcome.error, (Exception,), {})
        return Decision(Verdict(outcome.verdict), "")

    def finish(self) -> None:
        self._write(self._waiting)
        self._waiting = {}

    def _judge(self, raw: bytes) -> Outcome:
        always_healthy = True
        for _ in range(MODEL_TRIES):
            outcome = self._try(raw)
            failed = outcome.error == MODEL_ERROR
            if not failed and local_model.UNCLEAR not in outcome.model:
                return outcome
            healthy = check_health(self._version)
            if healthy and not failed:
                return outcome
            always_healthy &= healthy
        if not always_healthy:
            raise Stopped(f"the local model keeps going down. {OLLAMA_ADVICE}")
        return outcome

    def _try(self, raw: bytes) -> Outcome:
        verdict = error = None
        before = local_model.answers.copy()
        try:
            decision = self._filter(raw)
            if type(decision) is not Decision or type(decision.verdict) is not Verdict:
                raise InvalidDecision
            verdict = decision.verdict.value
        except local_model.ModelError:
            error = MODEL_ERROR
        except Exception as exception:
            error = safe_type_name(exception)
        kinds = list((local_model.answers - before).elements())
        return Outcome(verdict, error, kinds)

    def _save(self, message_id: str, outcome: Outcome) -> None:
        if outcome.error == MODEL_ERROR:
            self._waiting[message_id] = outcome
            if len(self._waiting) == FAILURES_IN_A_ROW:
                raise Stopped(
                    f"the local model failed on {FAILURES_IN_A_ROW} emails in a row. "
                    f"{OLLAMA_ADVICE}"
                )
            return
        if {local_model.CLEAR, local_model.UNCLEAR} & set(outcome.model):
            self.finish()  # the model has answered, so it wasn't down
        self._write({message_id: outcome})

    def _write(self, outcomes: dict[str, Outcome]) -> None:
        try:
            for message_id, outcome in outcomes.items():
                self._progress.save(message_id, outcome)
        except OSError:
            raise Stopped(DISK_ADVICE) from None


def score_once(options: argparse.Namespace, screen: tuning_script.Screen) -> None:
    if options.filter not in FILTERS:
        raise Refused(f"unknown filter. Use one of: {', '.join(FILTERS)}")
    filter_email = FILTERS[options.filter]
    has_model = uses_model(filter_email)
    if has_model and not isfinite(local_model.THRESHOLD):
        raise Refused("the model step has no threshold yet")
    progress = Progress(options.datasets)  # first, so that no other run can start now
    try:
        run, started = identify_run(options, local_model.DIGEST if has_model else None)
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
        if started and (text := progress.finished_report()):
            screen.show(text)
            return
        if has_model:
            local_model.require_model()
            version = local_model.ollama_version()
            if started:
                _refuse_other_version("Ollama", run["ollama"], version)
            run["ollama"] = version
            try:
                check_health(version)
            except Stopped as error:
                raise Refused(str(error)) from None

        screen.tell("Reading the final test set")
        load = datasets.load_final_test_set_to_score_once
        if progress.outcomes:
            progress.refuse_unknown({message.id for message in load(options.datasets)})
        messages = load(options.datasets)
        # The first message comes after all files were checked. A missing file must not
        # use up the only try.
        first = next(messages, None)
        if first is None:
            raise Refused("the final test set is empty")
        try:
            if started:
                progress.resume()
            else:
                progress.start(run)
                write_record(run)
        except OSError:
            raise Stopped(DISK_ADVICE) from None
        if started:
            screen.tell(f"Resuming, with {len(progress.outcomes):,} emails done")
        else:
            screen.tell(f"The only try has started. Commit {RECORD}, and only that")
        resumable = Resumable(filter_email, progress, run["ollama"])
        result = score(
            chain([first], messages),
            tuning_script.with_progress(resumable, screen),
            spam_at_most=options.spam_at_most,
        )
        resumable.finish()
        text = report(result, "FINAL TEST SET, scored once", options.filter)
        commit = run["commit"][:7]
        text += f"\nRun: {run['date']}, commit {commit}, no uncommitted changes"
        progress.finish(text)
        screen.show(text)
    finally:
        progress.close()


def run(options: argparse.Namespace, screen: tuning_script.Screen) -> int:
    def work() -> int:
        try:
            score_once(options, screen)
            return 0
        except Refused as error:
            screen.tell(f"Refused: {error}")
        except local_model.ModelError as error:  # from before the test set was read
            screen.tell(f"Refused: {_why_model_is_down(error)}")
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
